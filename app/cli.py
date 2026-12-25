"""Operator CLI. Run inside the api container:

    docker compose exec api python -m app.cli create-admin
    docker compose exec api python -m app.cli create-admin --reset-password
    docker compose exec api python -m app.cli seed-sites
    docker compose exec api python -m app.cli ingest-docs
    docker compose exec api python -m app.cli demand-backtest
    docker compose exec api python -m app.cli seal-tomorrow

`argparse` is the stdlib equivalent of Go's `flag` package (with subcommands).
Passwords are only ever read interactively (`getpass`, no echo) — never from flags,
which would end up in shell history.
"""

import argparse
import getpass
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from app.core import security
from app.core.errors import AppError
from app.db.session import get_sessionmaker
from app.services import auth_service, rag_service, site_service

Prompt = Callable[[str], str]


def _read_new_password(getpass_fn: Prompt) -> str:
    first = getpass_fn(f"Password (min {security.PASSWORD_MIN_LENGTH} characters): ")
    second = getpass_fn("Repeat password: ")
    if first != second:
        raise AppError("Passwords do not match.", code="PASSWORD_MISMATCH")
    return first


def demand_backtest_cmd() -> int:
    from app.services import demand_proof, demand_service

    result = demand_service.backtest()
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    (demand_service.DATA / "demand_backtest.json").write_text(text + "\n", encoding="utf-8")
    print(f"{result['days']} days: {result['methods']['plan']}")
    proof = demand_proof.compute()
    text = json.dumps(proof, ensure_ascii=False, separators=(",", ":"))
    demand_proof.FILE.write_text(text + "\n", encoding="utf-8")
    print(f"{proof['days']} days with wind: {proof['methods']['both']}")
    return 0


def seal_tomorrow_cmd() -> int:
    from app.services import sealed_service

    made = sealed_service.seal()
    print(f"Sealed {made['day']} at {made['madeAt']}, sha256 {made['sha256']}")
    return 0


def create_admin(
    *,
    reset_password: bool,
    email: str | None = None,
    input_fn: Prompt | None = None,
    getpass_fn: Prompt | None = None,
    out: Callable[[str], None] = print,
) -> int:
    # Resolved at call time (not as default values) so tests can swap them in.
    input_fn = input_fn or input
    getpass_fn = getpass_fn or getpass.getpass
    with get_sessionmaker()() as db:
        existing = auth_service.user_count(db)

        if reset_password:
            if existing == 0:
                out("No admin user exists yet. Run `create-admin` without --reset-password.")
                return 1
            user = auth_service.reset_password(db, _read_new_password(getpass_fn))
            out(f"Password reset for {user.email}. All refresh tokens were revoked.")
            return 0

        if existing > 0:
            out("An admin user already exists. Use --reset-password to change its password.")
            return 1

        email = email or input_fn("Admin email: ")
        user = auth_service.create_admin(db, email, _read_new_password(getpass_fn))
        out(f"Admin created: {user.email}")
        return 0


def seed_sites(*, out: Callable[[str], None] = print) -> int:
    """Seed the 10 Bangladesh reference sites for the admin (safe to run again).

    Writes to the database in DATABASE_URL (Neon if it is set in .env).
    """
    with get_sessionmaker()() as db:
        admin = auth_service.single_admin(db)
        if admin is None:
            out("No admin user exists yet. Run `create-admin` first.")
            return 1
        results = site_service.seed_bd_sites(db, admin)
        created_count = 0
        skipped_count = 0
        for site, created in results:
            if created:
                created_count += 1
                out(
                    f"Created {site.name} ({site.id}): {site.turbine_class_id}, "
                    f"radius {site.radius_m} m, "
                    f"{site.layout_info['placed']}/{site.turbine_count} turbines placed."
                )
            else:
                skipped_count += 1
                out(f"Already exists: {site.name} ({site.id}). Nothing changed.")
        out(
            f"Seed complete: {created_count} created, {skipped_count} already existed "
            f"(total {len(results)} BD sites)."
        )
        return 0


def ingest_docs_cmd(
    *,
    docs_dir: Path | None = None,
    out: Callable[[str], None] = print,
) -> int:
    """Chunk, embed (Gemini 768-d), and ingest `rag_docs/*.md` into pgvector (`doc_chunks`)."""
    with get_sessionmaker()() as db:
        summary = rag_service.ingest_docs(db, docs_dir=docs_dir)
    out(
        f"Ingest complete: {summary.chunks_ingested} chunks ingested from "
        f"{summary.files_processed} markdown files."
    )
    return 0


def load_graph_cmd(*, out: Callable[[str], None] = print) -> int:
    """Load sites, turbines, turbine classes and reference sites from Postgres into Neo4j.

    Idempotent (MERGE). Needs NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD; without them it stops
    with GRAPH_UNAVAILABLE instead of doing anything.
    """
    from app.graph import loader

    with get_sessionmaker()() as db:
        counts = loader.load_graph(db)
    out(f"Graph load complete: {counts}")
    return 0


def set_role_cmd(email: str, role: str, *, out: Callable[[str], None] = print) -> int:
    """Give an existing user a role. admin and super_admin can edit and publish /docs."""
    with get_sessionmaker()() as db:
        user = auth_service.set_role(db, email, role)
        out(f"{user.email} is now {user.role}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="AEOLUS operator CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_admin = sub.add_parser("create-admin", help="Create the single admin user")
    p_admin.add_argument(
        "--reset-password", action="store_true", help="Set a new password for the existing admin"
    )
    p_admin.add_argument("--email", help="Admin email (otherwise prompted)")

    sub.add_parser(
        "seed-sites", help="Seed the 10 Bangladesh reference sites for the admin (idempotent)"
    )

    sub.add_parser("load-graph", help="Load sites/turbines/reference data into Neo4j (idempotent)")

    p_role = sub.add_parser("set-role", help="Give a user the role user, admin or super_admin")
    p_role.add_argument("email")
    p_role.add_argument("role", choices=("user", "admin", "super_admin"))

    sub.add_parser(
        "demand-backtest", help="Repeat the one-year demand-response test and save its result"
    )
    sub.add_parser("seal-tomorrow", help="Write tomorrow's demand forecast down, before the day")

    p_ingest = sub.add_parser(
        "ingest-docs", help="Embed rag_docs/*.md into PostgreSQL pgvector (doc_chunks)"
    )
    p_ingest.add_argument(
        "--dir",
        type=Path,
        default=None,
        help="Optional directory of markdown files (defaults to rag_docs/)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "create-admin":
            return create_admin(reset_password=args.reset_password, email=args.email)
        if args.command == "seed-sites":
            return seed_sites()
        if args.command == "load-graph":
            return load_graph_cmd()
        if args.command == "set-role":
            return set_role_cmd(args.email, args.role)
        if args.command == "demand-backtest":
            return demand_backtest_cmd()
        if args.command == "seal-tomorrow":
            return seal_tomorrow_cmd()
        if args.command == "ingest-docs":
            return ingest_docs_cmd(docs_dir=args.dir)
    except AppError as exc:
        print(f"Error: {exc.message}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nAborted.", file=sys.stderr)
        return 130
    return 2  # unreachable: argparse rejects unknown commands


if __name__ == "__main__":
    raise SystemExit(main())
