"""A vacancy checked before it goes to hh: no network, nothing saved.

Problems block a draft on hh; warnings are for the human to decide. Discrimination is the same rule the criteria
cards use (recruiter.core.scorecard.forbidden_topic): hh refuses vacancies that limit candidates by age, sex,
family status and other circumstances not about the work (Russian law 1032-1, as hh's own API description says),
and a sentence that does is named with its topic. A salary range must be a range; HTML is limited to what hh shows.
"""
from __future__ import annotations

import re

from recruiter.core.scorecard import forbidden_topic

MAX_NAME = 100
MIN_DESCRIPTION = 200          # hh refuses a shorter description
MAX_DESCRIPTION = 10000
CURRENCIES = ("RUR", "USD", "EUR", "KZT", "BYR", "UZS", "AZN", "GEL", "KGS")
HH_TAGS = {"p", "br", "ul", "ol", "li", "strong", "b", "em", "i", "u"}
TAG = re.compile(r"</?\s*([a-zA-Z][a-zA-Z0-9]*)")
SENTENCE = re.compile(r"[^.!?\n]+[.!?]?")


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()


def check(fields: dict) -> dict:
    """{"ok", "problems", "warnings"} for a vacancy: name, description (text or hh's HTML), area_id,
    professional_role_id, salary {from, to, currency, gross}."""
    if not isinstance(fields, dict):
        return {"ok": False, "problems": ["the vacancy must be an object of fields"], "warnings": []}
    problems, warnings = [], []
    name = str(fields.get("name") or "").strip()
    description = str(fields.get("description") or "")
    plain = _text(description)
    if not name:
        problems.append("name is required")
    elif len(name) > MAX_NAME:
        problems.append(f"name: up to {MAX_NAME} characters")
    if len(plain) < MIN_DESCRIPTION:
        problems.append(f"description: at least {MIN_DESCRIPTION} characters of text (hh refuses a shorter one)")
    if len(description) > MAX_DESCRIPTION:
        problems.append(f"description: up to {MAX_DESCRIPTION} characters")
    for key in ("area_id", "professional_role_id"):
        if not str(fields.get(key) or "").strip():
            problems.append(f"{key} is required (see hh_dictionaries / the areas of hh)")
    for where, text in [("name", name)] + [("description", s.strip()) for s in SENTENCE.findall(plain) if s.strip()]:
        topic = forbidden_topic(text)
        if topic:
            problems.append(f"{where}: «{text[:120]}» limits candidates by {topic} — not allowed in a vacancy")
    salary = fields.get("salary")
    if salary not in (None, {}):
        if not isinstance(salary, dict):
            problems.append("salary must be {from, to, currency, gross}")
        else:
            low, high = salary.get("from"), salary.get("to")
            for label, v in (("from", low), ("to", high)):
                if v is not None and (not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0):
                    problems.append(f"salary.{label} must be a positive number")
            if isinstance(low, (int, float)) and isinstance(high, (int, float)) and low > high:
                problems.append("salary: «from» is above «to»")
            if low is None and high is None:
                problems.append("salary: give «from», «to» or both")
            if salary.get("currency", "RUR") not in CURRENCIES:
                problems.append(f"salary.currency must be one of {', '.join(CURRENCIES)}")
            if "gross" not in salary:
                warnings.append("salary: say whether it is before tax (gross: true) or after (false)")
    else:
        warnings.append("no salary range: vacancies with one get more responses on hh")
    other = sorted({t.lower() for t in TAG.findall(description)} - HH_TAGS)
    if other:
        warnings.append(f"hh shows only {', '.join(sorted(HH_TAGS))}; it drops: {', '.join(other)}")
    return {"ok": not problems, "problems": problems, "warnings": warnings}
