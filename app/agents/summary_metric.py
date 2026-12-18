"""Deterministic score (0-1) for a screening summary. No LLM judge, no DSPy import.

Used offline by `scripts/optimize_summary.py` (DSPy) to compare prompts, and unit-tested here. The
weights are fixed so that a before/after comparison is meaningful:

    numbers match 0.40  every number in the text is in the payload (Bengali digits normalised)
    required numbers 0.25  mean wind speed, physics AEP, corrected AEP, CF low and high all appear
    framing 0.15        says baseline and upper-range; never claims bankable / P50 / P90
    disclaimer 0.10     says the results are demo screening data / not bankable
    extrapolation 0.10  if ml_yield.extrapolating is true the text must warn about it
"""

import contextlib
import re
from typing import Any

WEIGHTS = {"numbers": 0.40, "required": 0.25, "framing": 0.15, "disclaimer": 0.10, "extrap": 0.10}

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_NUMBER = re.compile(r"\d[\d,]*\.?\d*")

_BASELINE = ("baseline", "conservative", "lower", "ভিত্তি", "রক্ষণশীল", "নিম্ন")
_UPPER = ("upper", "upper-range", "scenario", "ঊর্ধ্ব", "উচ্চ", "সর্বোচ্চ")
_FORBIDDEN = re.compile(
    r"\bp\s?50\b|\bp\s?90\b|\bguarantee[sd]?\b|\bis bankable\b|\bare bankable\b", re.IGNORECASE
)
_DISCLAIMER = ("not bankable", "ব্যাংকযোগ্য নয়", "ব্যাংকেবল নয়", "ব্যাংক-যোগ্য নয়")
_EXTRAP = ("extrapolat", "outside the", "বহির্", "এক্সট্রাপোল", "প্রশিক্ষণ")


def _numbers(value: Any) -> set[float]:
    found: set[float] = set()
    if isinstance(value, bool):
        return found
    if isinstance(value, int | float):
        found.add(float(value))
    elif isinstance(value, dict):
        for v in value.values():
            found |= _numbers(v)
    elif isinstance(value, list | tuple):
        for v in value:
            found |= _numbers(v)
    elif isinstance(value, str):
        for m in _NUMBER.findall(value.translate(_BN_DIGITS)):
            with contextlib.suppress(ValueError):
                found.add(float(m.replace(",", "")))
    return found


def _close(x: float, allowed: set[float]) -> bool:
    for a in allowed:
        if abs(x - a) <= max(0.0051, 0.005 * abs(a)):
            return True
        for digits in (0, 1, 2, 3):  # the text may round a payload number
            if abs(x - round(a, digits)) < 1e-9:
                return True
        if abs(x - a * 100) <= max(0.051, 0.005 * abs(a * 100)):  # a fraction shown as percent
            return True
    return False


def text_numbers(text: str) -> list[float]:
    out = []
    for m in _NUMBER.findall(text.translate(_BN_DIGITS)):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            continue
    return out


def required_values(payload: dict[str, Any]) -> list[float]:
    ml, ph, res = payload["ml_yield"], payload["physics_yield"], payload["resource"]
    return [
        res["mean_ws_ms"],
        ph["physics_aep_mwh"],
        ml["corrected_aep_mwh"],
        ml["range_cf"]["low"],
        ml["range_cf"]["high"],
    ]


def score_summary(summary: str, payload: dict[str, Any]) -> dict[str, float]:
    """Per-part scores in [0, 1] and the weighted `total`."""
    text = summary.translate(_BN_DIGITS)
    lowered = text.lower()
    allowed = _numbers(payload)
    nums = [n for n in text_numbers(text) if not (1990 <= n <= 2100)]
    numbers = 1.0 if not nums else sum(_close(n, allowed) for n in nums) / len(nums)
    if not nums:
        numbers = 0.0  # a summary with no numbers at all is not a screening summary
    req = required_values(payload)
    present = sum(any(_close(n, {r}) for n in nums) for r in req) / len(req)
    framing = 0.0
    if any(w in lowered or w in summary for w in _BASELINE):
        framing += 0.5
    if any(w in lowered or w in summary for w in _UPPER):
        framing += 0.5
    if _FORBIDDEN.search(lowered):
        framing = 0.0
    disclaimer = 1.0 if any(d in lowered or d in summary for d in _DISCLAIMER) else 0.0
    if payload["ml_yield"].get("extrapolating"):
        extrap = 1.0 if any(w in lowered or w in summary for w in _EXTRAP) else 0.0
    else:
        extrap = 1.0
    parts = {
        "numbers": numbers,
        "required": present,
        "framing": framing,
        "disclaimer": disclaimer,
        "extrap": extrap,
    }
    parts["total"] = round(sum(WEIGHTS[k] * parts[k] for k in WEIGHTS), 6)
    return parts
