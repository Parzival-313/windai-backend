"""Rate limits count each visitor separately behind Render's proxy, and only there."""

from collections.abc import Iterator

import pytest
from starlette.requests import Request

from app.core.config import get_settings
from app.core.rate_limit import client_ip


def _request(header: str | None) -> Request:
    headers = [(b"cf-connecting-ip", header.encode())] if header is not None else []
    return Request({"type": "http", "headers": headers, "client": ("10.0.0.1", 1234)})


@pytest.fixture
def on_render(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("RENDER", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def test_on_render_each_visitor_has_its_own_address(on_render: None) -> None:
    assert client_ip(_request("203.0.113.7")) == "203.0.113.7"
    assert client_ip(_request(None)) == "10.0.0.1"
    assert client_ip(_request(" ")) == "10.0.0.1"


def test_elsewhere_the_header_is_ignored() -> None:
    assert client_ip(_request("203.0.113.7")) == "10.0.0.1"
