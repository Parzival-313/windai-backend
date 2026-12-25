"""The app says AI: no user-facing source, prompt or AI document may say "ML"."""

import re
from pathlib import Path

from app.core.wording import NAMING_RULE
from app.services import chat_agents, chat_service

ROOT = Path(__file__).resolve().parents[1]
BANNED = re.compile(r"\bML\b|machine[- ]learning", re.IGNORECASE)


def test_server_text_and_ai_documents_say_ai():
    hits = []
    for path in [*(ROOT / "app").rglob("*.py"), *(ROOT / "rag_docs").glob("*.md")]:
        if path.name == "wording.py":  # the rule itself has to name the banned words
            continue
        text = path.read_text(encoding="utf-8")
        hits += [
            f"{path.name}: {m.group()}"
            for m in BANNED.finditer(text)
            if m.group() != "ml"  # lower-case `ml` is a field, module or URL name
        ]
    assert hits == []


def test_chat_prompts_carry_the_naming_rule():
    assert NAMING_RULE in chat_service.SYSTEM_PROMPT
    for agent in chat_agents.AGENTS.values():
        plan = chat_agents.Plan(agents=(agent,), routed_by="rules")
        assert NAMING_RULE.strip() in chat_agents.system_prompt(plan)
