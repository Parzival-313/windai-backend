"""OFFLINE prompt optimisation of the AI site summary with DSPy (never part of the API runtime).

What it does
  1. Builds one example per (seeded BD site, language) from the REAL services (no invented data).
  2. Splits the SITES (not rows) into train and held-out, so no site appears in both.
  3. Scores the current prompt on the held-out set with `app.agents.summary_metric` (fixed weights).
  4. Runs DSPy BootstrapFewShot on the train set, scores the compiled program on the held-out set.
  5. Writes `app/data/prompts/summary_optimized.json` ONLY if the held-out score improved, and
     always writes `app/data/prompts/summary_optimization_results.json` with before/after.

Run (needs GROQ_API_KEY, a migrated database with the seeded BD sites, internet):
    uv run --with dspy python scripts/optimize_summary.py --email you@example.com

Not run in this repository's CI: it needs your Groq key and database. Do not claim DSPy on a
submission form until the results file shows a held-out improvement.
"""

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT_DIR = ROOT / "app" / "data" / "prompts"
HELD_OUT_SITES = 4
SLEEP_BETWEEN_CALLS_S = 2.0  # Groq free tier is rate limited


def build_examples(email: str) -> tuple[list[dict], list[dict]]:
    from sqlalchemy import select

    from app.db.session import get_sessionmaker
    from app.models.user import User
    from app.services import (
        ml_service,
        resource_service,
        site_service,
        summary_service,
        turbine_service,
        yield_service,
    )

    train: list[dict] = []
    held: list[dict] = []
    with get_sessionmaker()() as db:
        user = db.scalar(select(User).where(User.email == email))
        if user is None:
            raise SystemExit(f"No user with email {email}")
        sites = sorted(site_service.list_sites(db, user), key=lambda s: s.name)
        if len(sites) < HELD_OUT_SITES + 2:
            raise SystemExit("Run `python -m app.cli seed-sites` first (need the 10 BD sites).")
        artifact = ml_service.load_ml_correction()
        for idx, site in enumerate(sites):
            lat, lon = site_service.point_lat_lon(site.center)
            resource = resource_service.get_resource_for_coords(lat, lon, site_id=site.id)
            phys = yield_service.compute_site_yield(db, site)
            ml = ml_service.compute_site_yield_ml(db, site)
            cls = turbine_service.get_class(db, site.turbine_class_id)
            warnings = summary_service.build_summary_warnings(
                physics_yield=phys,
                ml_yield=ml,
                training_ws_min_ms=artifact.training_ws_min_ms,
                training_ws_max_ms=artifact.training_ws_max_ms,
            )
            for language in ("en", "bn"):
                payload = summary_service.build_summary_payload(
                    site_id=site.id,
                    site_name=site.name,
                    lat=lat,
                    lon=lon,
                    radius_m=site.radius_m,
                    turbine_class_id=cls.id,
                    turbine_class_name=cls.name,
                    hub_h_m=cls.hub_h_m,
                    rotor_d_m=cls.rotor_d_m,
                    resource=resource,
                    physics_yield=phys,
                    ml_yield=ml,
                    training_ws_min_ms=artifact.training_ws_min_ms,
                    training_ws_max_ms=artifact.training_ws_max_ms,
                    warnings=warnings,
                    language=language,
                )
                (held if idx >= len(sites) - HELD_OUT_SITES else train).append(payload)
    return train, held


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--email", required=True, help="Owner of the seeded BD sites")
    parser.add_argument("--max-demos", type=int, default=3)
    args = parser.parse_args()

    import dspy

    from app.agents.summary_metric import score_summary
    from app.core.config import get_settings
    from app.services import chat_service

    settings = get_settings()
    if settings.groq_api_key is None:
        raise SystemExit("GROQ_API_KEY is not set.")
    model = chat_service.get_models()[0]
    lm = dspy.LM(f"groq/{model}", api_key=settings.groq_api_key.get_secret_value(), temperature=0.2)
    dspy.configure(lm=lm)

    class SiteSummary(dspy.Signature):
        """Write a screening-level wind-site summary using ONLY the numbers in metrics_json.
        State that the physics yield is the lower, conservative baseline and the ML-corrected
        yield an upper-range scenario (cite the capacity-factor range). Warn if
        ml_yield.extrapolating is true. State that results are demo screening data, not bankable."""

        metrics_json: str = dspy.InputField()
        language: str = dspy.InputField(desc="'en' or 'bn'")
        summary: str = dspy.OutputField()

    def to_example(payload: dict) -> "dspy.Example":
        return dspy.Example(
            metrics_json=json.dumps(payload, ensure_ascii=False),
            language=payload["language"],
            payload=payload,
        ).with_inputs("metrics_json", "language")

    def metric(example: "dspy.Example", pred: "dspy.Prediction", trace=None) -> float:
        return score_summary(pred.summary, example.payload)["total"]

    train_p, held_p = build_examples(args.email)
    train = [to_example(p) for p in train_p]
    held = [to_example(p) for p in held_p]
    print(f"train examples: {len(train)}  held-out examples: {len(held)} (split by site)")

    def evaluate(program: "dspy.Module") -> float:
        scores = []
        for ex in held:
            pred = program(metrics_json=ex.metrics_json, language=ex.language)
            scores.append(metric(ex, pred))
            time.sleep(SLEEP_BETWEEN_CALLS_S)
        return sum(scores) / len(scores)

    baseline_program = dspy.ChainOfThought(SiteSummary)
    before = evaluate(baseline_program)
    print(f"held-out score BEFORE: {before:.4f}")

    optimizer = dspy.BootstrapFewShot(metric=metric, max_bootstrapped_demos=args.max_demos)
    compiled = optimizer.compile(dspy.ChainOfThought(SiteSummary), trainset=train)
    after = evaluate(compiled)
    print(f"held-out score AFTER:  {after:.4f}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    improved = after > before
    results = {
        "model": model,
        "held_out_examples": len(held),
        "train_examples": len(train),
        "before": round(before, 6),
        "after": round(after, 6),
        "improved": improved,
        "note": "Held-out sites never appear in the train set. Small dataset: treat with care.",
    }
    (OUT_DIR / "summary_optimization_results.json").write_text(json.dumps(results, indent=2))
    if not improved:
        print("No held-out improvement: summary_optimized.json NOT written. Keep the old prompt.")
        return 1
    demos = [
        {"metrics_json": d.get("metrics_json"), "summary": d.get("summary")}
        for d in getattr(compiled.predict, "demos", [])
    ]
    (OUT_DIR / "summary_optimized.json").write_text(
        json.dumps(
            {
                "instructions": compiled.predict.signature.instructions,
                "demos": demos[: args.max_demos],
                "results": results,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    print(f"Wrote {OUT_DIR / 'summary_optimized.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
