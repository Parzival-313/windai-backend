"""Wording shared by every AI prompt, so all answers name things the same way."""

# Field names keep the short code `ml` (API contract), so models must be told how to say it.
NAMING_RULE = (
    "- Say 'AI-corrected' or 'AI upper-range' for the corrected yield. Some data field names "
    "contain `ml`; never show that code and never write 'ML' or 'machine learning'.\n"
)
