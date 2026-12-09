"""P7 tests: rag_docs, chunking, Gemini embeddings client, pgvector search, CLI, and chat RAG."""

import json
import math
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import func, select

from app import cli
from app.api.routers import chat as chat_router
from app.core.config import get_settings
from app.core.errors import FieldValidationError
from app.models.doc_chunk import EMBEDDING_DIM, DocChunk
from app.services import rag_service

SEARCH_URL = "/api/v1/docs/search"
CHAT_URL = "/api/v1/chat"
STREAM_URL = "/api/v1/chat/stream"


def _basis_vec(
    axis: int, second_axis: int | None = None, second_weight: float = 0.0
) -> list[float]:
    vec = [0.0] * EMBEDDING_DIM
    vec[axis] = 1.0
    if second_axis is not None:
        vec[second_axis] = second_weight
    return vec


def _chunk(text: str | None, *, reasoning: str | None = None):
    delta = SimpleNamespace(content=text, reasoning=reasoning, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], x_groq=None)


class _AsyncStream:
    def __init__(self, chunks: list):
        self._chunks = list(chunks)
        self.closed = False

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk

    async def close(self):
        self.closed = True


@pytest.fixture
def gemini_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    get_settings.cache_clear()
    yield "test-gemini-key"
    get_settings.cache_clear()


# --- rag_docs content checks ----------------------------------------------------------


def test_rag_docs_present_and_cover_traps_and_caveats():
    docs_dir = rag_service.DEFAULT_RAG_DOCS_DIR
    files = sorted(docs_dir.glob("*.md"))
    assert 8 <= len(files) <= 10
    for path in files:
        assert path.read_text(encoding="utf-8").strip()

    notes = (docs_dir / "05_data_notes_and_caveats.md").read_text(encoding="utf-8")
    for required in (
        "Trap 1",
        "Trap 2",
        "Trap 3",
        "alta_wind_energy_57294",
        "manzana_wind_57484",
        "ocotillo_express_57514",
        "pryor_mountain_wind_59757",
        "solano_wind_7526",
        "windy_flats_wind_57159",
        "upper-range scenario",
        "sirajganj",
        "extrapolating",
        "demo screening data, not bankable",
    ):
        assert required in notes


# --- chunking & normalization ---------------------------------------------------------


def test_chunk_markdown_splits_sections_and_long_paragraphs():
    assert rag_service.chunk_markdown("   \n\n  ") == []

    sample = "# Title\n\nShort intro.\n\n## Details\n\n" + ("windspeed " * 140)
    chunks = rag_service.chunk_markdown(sample, max_chars=300, overlap_chars=40)
    assert len(chunks) >= 5
    assert all(chunk.strip() for chunk in chunks)
    assert all(len(chunk) <= 300 for chunk in chunks)


def test_normalize_embedding_l2_normalizes_and_validates():
    raw = [3.0, 4.0] + [0.0] * (EMBEDDING_DIM - 2)
    normed = rag_service.normalize_embedding(raw)
    assert len(normed) == EMBEDDING_DIM
    assert math.isclose(normed[0], 0.6, rel_tol=1e-6)
    assert math.isclose(normed[1], 0.8, rel_tol=1e-6)
    assert math.isclose(sum(v * v for v in normed), 1.0, rel_tol=1e-6)

    with pytest.raises(rag_service.RagUnavailableError) as exc_dim:
        rag_service.normalize_embedding([1.0, 2.0])
    assert exc_dim.value.status_code == 502

    with pytest.raises(rag_service.RagUnavailableError) as exc_zero:
        rag_service.normalize_embedding([0.0] * EMBEDDING_DIM)
    assert exc_zero.value.status_code == 502


# --- Gemini REST client (mocked httpx) ------------------------------------------------


def test_embed_text_and_documents_via_mock_transport(gemini_key):
    seen_requests: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append((str(request.url), request.headers["x-goog-api-key"], body))
        if str(request.url).endswith(":embedContent"):
            return httpx.Response(
                200,
                json={"embedding": {"values": [3.0, 4.0] + [0.0] * (EMBEDDING_DIM - 2)}},
            )
        requests = body["requests"]
        return httpx.Response(
            200,
            json={
                "embeddings": [
                    {"values": [float(idx + 1)] + [0.0] * (EMBEDDING_DIM - 1)}
                    for idx, _ in enumerate(requests)
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as http_client:
        vec = rag_service.embed_text("Why is ML higher?", client=http_client)
        assert len(vec) == EMBEDDING_DIM
        assert math.isclose(vec[0], 0.6, rel_tol=1e-6)
        assert math.isclose(vec[1], 0.8, rel_tol=1e-6)

        docs = rag_service.embed_documents(
            ["doc a", "doc b", "doc c"], batch_size=2, client=http_client
        )
        assert len(docs) == 3
        assert all(math.isclose(v[0], 1.0, rel_tol=1e-6) for v in docs)

    assert len(seen_requests) == 3
    url0, key0, body0 = seen_requests[0]
    assert url0 == rag_service.GEMINI_EMBED_URL
    assert key0 == gemini_key
    assert body0["outputDimensionality"] == 768
    assert body0["taskType"] == "RETRIEVAL_QUERY"

    url1, key1, body1 = seen_requests[1]
    assert url1 == rag_service.GEMINI_BATCH_EMBED_URL
    assert key1 == gemini_key
    assert len(body1["requests"]) == 2
    assert body1["requests"][0]["outputDimensionality"] == 768
    assert body1["requests"][0]["taskType"] == "RETRIEVAL_DOCUMENT"


def test_embed_text_errors_map_cleanly(monkeypatch):
    get_settings.cache_clear()
    with pytest.raises(rag_service.RagUnavailableError) as missing_exc:
        rag_service.embed_text("hello")
    assert missing_exc.value.status_code == 503
    assert missing_exc.value.code == "RAG_UNAVAILABLE"

    monkeypatch.setenv("GEMINI_API_KEY", "bad-key")
    get_settings.cache_clear()
    try:
        for http_status, expected_status in [(401, 502), (429, 503), (503, 503)]:
            transport = httpx.MockTransport(
                lambda _req, s=http_status: httpx.Response(s, json={"error": "failed"})
            )
            with httpx.Client(transport=transport) as http_client:
                with pytest.raises(rag_service.RagUnavailableError) as api_exc:
                    rag_service.embed_text("hello", client=http_client)
                assert api_exc.value.status_code == expected_status
    finally:
        get_settings.cache_clear()


# --- Ingest, pgvector search ranking, and CLI -----------------------------------------


def test_ingest_and_pgvector_search_ranking(db, tmp_path: Path):
    (tmp_path / "a_traps.md").write_text(
        "# Traps\n\nTrap 1 says BD has no real labels.", encoding="utf-8"
    )
    (tmp_path / "b_physics.md").write_text(
        "# Physics\n\nWeibull integral with air density scaling.", encoding="utf-8"
    )
    (tmp_path / "c_sirajganj.md").write_text(
        "# Sirajganj\n\nSirajganj is below training minimum wind speed.", encoding="utf-8"
    )

    def fake_embed_docs(texts):
        out = []
        for text in texts:
            if "Trap 1" in text:
                out.append(_basis_vec(0))
            elif "Weibull" in text:
                out.append(_basis_vec(1))
            else:
                out.append(_basis_vec(0, second_axis=1, second_weight=0.5))
        return out

    summary1 = rag_service.ingest_docs(db, docs_dir=tmp_path, embed_fn=fake_embed_docs)
    assert summary1.files_processed == 3
    assert summary1.chunks_ingested == 3

    # Re-ingesting replaces stale chunks idempotently.
    (tmp_path / "c_sirajganj.md").unlink()
    summary2 = rag_service.ingest_docs(db, docs_dir=tmp_path, embed_fn=fake_embed_docs)
    assert summary2.files_processed == 2
    assert summary2.chunks_ingested == 2
    assert db.scalar(select(func.count(DocChunk.id))) == 2

    # Add a third chunk to verify top-k cosine similarity ranking.
    db.add(
        DocChunk(
            source="c_mixed.md",
            chunk_index=0,
            content="Mixed caveat chunk.",
            embedding=rag_service.normalize_embedding(
                _basis_vec(0, second_axis=1, second_weight=0.5)
            ),
        )
    )
    db.commit()

    hits = rag_service.search_docs(
        db, "What is Trap 1?", limit=2, embed_fn=lambda _q: _basis_vec(0)
    )
    assert [h.source for h in hits] == ["a_traps.md", "c_mixed.md"]
    assert hits[0].score == pytest.approx(1.0, abs=1e-5)
    assert hits[0].score > hits[1].score > 0.0

    with pytest.raises(FieldValidationError):
        rag_service.search_docs(db, "   ", embed_fn=lambda _q: _basis_vec(0))


def test_cli_ingest_docs_and_missing_key(db, tmp_path: Path, monkeypatch):
    (tmp_path / "doc.md").write_text("# Doc\n\nHello AEOLUS.", encoding="utf-8")

    # Missing GEMINI_API_KEY fails cleanly with exit code 1.
    get_settings.cache_clear()
    assert cli.main(["ingest-docs", "--dir", str(tmp_path)]) == 1

    # Mocked embed_documents succeeds via CLI and persists into DB.
    monkeypatch.setattr(
        rag_service,
        "embed_documents",
        lambda texts: [_basis_vec(i % EMBEDDING_DIM) for i, _ in enumerate(texts)],
    )
    rc = cli.main(["ingest-docs", "--dir", str(tmp_path)])
    assert rc == 0
    rows = db.scalars(select(DocChunk)).all()
    assert len(rows) == 1
    assert rows[0].source == "doc.md"


# --- GET /api/v1/docs/search endpoint -------------------------------------------------


def test_docs_search_requires_auth_and_validates_query(client, db, auth_headers):
    assert client.get(SEARCH_URL, params={"q": "trap"}).status_code == 401

    assert client.get(SEARCH_URL, headers=auth_headers).status_code == 422
    r_blank = client.get(SEARCH_URL, params={"q": "   "}, headers=auth_headers)
    assert r_blank.status_code == 422
    assert r_blank.json()["error"]["code"] == "VALIDATION_ERROR"


def test_docs_search_without_gemini_key_is_503(client, db, auth_headers):
    get_settings.cache_clear()
    r = client.get(SEARCH_URL, params={"q": "traps"}, headers=auth_headers)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "RAG_UNAVAILABLE"


def test_docs_search_returns_ranked_hits_via_mocked_gemini(
    client, db, auth_headers, gemini_key, monkeypatch
):
    db.add_all(
        [
            DocChunk(
                source="05_data_notes_and_caveats.md",
                chunk_index=0,
                content="Trap 2: region column is corrupted.",
                embedding=rag_service.normalize_embedding(_basis_vec(0)),
            ),
            DocChunk(
                source="03_physics_yield_methodology.md",
                chunk_index=0,
                content="Physics AEP integrates power curve and Weibull PDF.",
                embedding=rag_service.normalize_embedding(_basis_vec(1)),
            ),
        ]
    )
    db.commit()

    monkeypatch.setattr(rag_service, "embed_text", lambda _q: _basis_vec(0))

    r = client.get(SEARCH_URL, params={"q": "region column", "limit": 2}, headers=auth_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["query"] == "region column"
    assert body["count"] == 2
    assert body["results"][0]["source"] == "05_data_notes_and_caveats.md"
    assert "Trap 2" in body["results"][0]["content"]
    assert body["results"][0]["score"] == pytest.approx(1.0, abs=1e-5)
    assert body["results"][1]["source"] == "03_physics_yield_methodology.md"
    assert body["results"][0]["score"] > body["results"][1]["score"]


# --- Chat RAG prompt injection & graceful degradation ---------------------------------


def test_chat_and_stream_inject_top_4_rag_chunks_with_sources(
    client, db, auth_headers, gemini_key, monkeypatch
):
    for i in range(5):
        db.add(
            DocChunk(
                source=f"doc_{i}.md",
                chunk_index=0,
                content=f"Chunk body {i} about AEOLUS methodology.",
                embedding=rag_service.normalize_embedding(
                    _basis_vec(0, second_axis=1, second_weight=i * 0.4)
                ),
            )
        )
    db.commit()

    monkeypatch.setattr(rag_service, "embed_text", lambda _q: _basis_vec(0))

    sync_calls: list[dict] = []

    def sync_create(*, model, messages, stream, **kwargs):
        sync_calls.append({"model": model, "messages": messages, **kwargs})
        return iter([_chunk("See doc_0.md.")])

    monkeypatch.setattr(
        chat_router,
        "_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=sync_create))
        ),
    )

    r_sync = client.post(
        CHAT_URL,
        json={"messages": [{"role": "user", "content": "Explain the methodology"}]},
        headers=auth_headers,
    )
    assert r_sync.status_code == 200
    sys_prompt = sync_calls[0]["messages"][0]["content"]
    assert "Relevant AEOLUS documentation" in sys_prompt
    for i in range(4):
        assert f"Source: doc_{i}.md" in sys_prompt
        assert f"Chunk body {i} about AEOLUS methodology." in sys_prompt
    assert "Source: doc_4.md" not in sys_prompt

    async_calls: list[dict] = []

    async def async_create(*, model, messages, stream, **kwargs):
        async_calls.append({"model": model, "messages": messages, **kwargs})
        return _AsyncStream([_chunk("Streamed with doc_0.md.")])

    monkeypatch.setattr(
        chat_router,
        "_async_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=async_create))
        ),
    )

    r_stream = client.post(
        STREAM_URL,
        json={"messages": [{"role": "user", "content": "Explain the methodology"}]},
        headers=auth_headers,
    )
    assert r_stream.status_code == 200
    stream_sys_prompt = async_calls[0]["messages"][0]["content"]
    assert "Source: doc_0.md" in stream_sys_prompt
    assert "Source: doc_4.md" not in stream_sys_prompt


def test_chat_degrades_gracefully_when_rag_unavailable(
    client, db, auth_headers, gemini_key, monkeypatch
):
    db.add(
        DocChunk(
            source="doc_0.md",
            chunk_index=0,
            content="Chunk body 0.",
            embedding=rag_service.normalize_embedding(_basis_vec(0)),
        )
    )
    db.commit()

    def failing_embed(_q: str):
        raise rag_service.RagUnavailableError("Gemini quota exceeded")

    monkeypatch.setattr(rag_service, "embed_text", failing_embed)

    calls: list[dict] = []

    def sync_create(*, model, messages, stream, **kwargs):
        calls.append({"messages": messages})
        return iter([_chunk("Still works without RAG.")])

    monkeypatch.setattr(
        chat_router,
        "_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=sync_create))
        ),
    )

    r = client.post(
        CHAT_URL,
        json={"messages": [{"role": "user", "content": "Hello"}]},
        headers=auth_headers,
    )
    assert r.status_code == 200
    assert r.text == "Still works without RAG."
    assert "Relevant AEOLUS documentation" not in calls[0]["messages"][0]["content"]
