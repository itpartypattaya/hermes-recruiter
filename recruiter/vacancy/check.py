"""A vacancy checked before it goes to hh: no network, nothing saved.

Problems block a draft on hh; warnings are for the human to decide. Discrimination is the same rule the criteria
cards use (recruiter.core.scorecard.forbidden_topic): hh refuses vacancies that limit candidates by age, sex,
family status and other circumstances not about the work (Russian law 1032-1, as hh's own API description says),
and a sentence that does is named with its topic. A salary range must be a range of whole numbers, before or after
tax; HTML is limited to what hh shows.
"""
from __future__ import annotations

import html as _html
import re

from recruiter.core.scorecard import forbidden_topic

MAX_NAME = 100
MIN_DESCRIPTION = 200          # hh refuses a shorter description
MAX_DESCRIPTION = 10000
MAX_SKILLS, MAX_SKILL = 30, 100    # hh's key_skills: up to 30, each up to 100 characters
CURRENCIES = ("RUR", "USD", "EUR", "KZT", "BYR", "UZS", "AZN", "GEL", "KGS")
HH_TAGS = {"p", "br", "ul", "ol", "li", "strong", "b", "em", "i", "u"}
TAG = re.compile(r"</?\s*([a-zA-Z][a-zA-Z0-9]*)(?:\s[^<>]*)?/?\s*>")
# a whole tag only: «оклад < 100 000 … опыт > 3 лет» inside HTML is text, and hh keeps it (escaped, seen live 05.12)
MARKUP = re.compile(r"</?\s*[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*)?/?\s*>")
SENTENCE = re.compile(r"[^.!?\n]+[.!?]?")


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(MARKUP.sub(" ", html or ""))).strip()


def check(fields: dict) -> dict:
    """{"ok", "problems", "warnings"} for a vacancy: name, description (text or hh's HTML), area_id,
    professional_role_id, salary {from, to, currency, gross}; optional key_skills [..], experience_id,
    employment_form_id, work_format_ids [..]."""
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
            problems.append(f"{key} is required (use known hh ids or ask the user)")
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
                if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v <= 0):
                    problems.append(f"salary.{label} must be a positive whole number (hh takes no fractions)")
            if isinstance(low, (int, float)) and isinstance(high, (int, float)) and low > high:
                problems.append("salary: «from» is above «to»")
            if low is None and high is None:
                problems.append("salary: give «from», «to» or both")
            if salary.get("currency", "RUR") not in CURRENCIES:
                problems.append(f"salary.currency must be one of {', '.join(CURRENCIES)}")
            if not isinstance(salary.get("gross"), bool):        # hh requires it in salary_range
                problems.append("salary.gross must be true (before tax) or false (after tax)")
    else:
        warnings.append("no salary range: vacancies with one get more responses on hh")
    skills = fields.get("key_skills")
    if skills is not None:
        if not isinstance(skills, list) or not all(isinstance(x, str) and x.strip() for x in skills):
            problems.append("key_skills must be a list of skill names")
        elif len(skills) > MAX_SKILLS or any(len(x.strip()) > MAX_SKILL for x in skills):
            problems.append(f"key_skills: up to {MAX_SKILLS}, each up to {MAX_SKILL} characters")
    formats = fields.get("work_format_ids")
    if formats is not None and (not isinstance(formats, list) or not all(isinstance(x, str) and x for x in formats)):
        problems.append("work_format_ids must be a list of hh ids")
    for key in ("experience_id", "employment_form_id"):
        if fields.get(key) is not None and not isinstance(fields[key], str):
            problems.append(f"{key} must be an hh id (a string)")
    other = sorted({t.lower() for t in TAG.findall(description)} - HH_TAGS)
    if other:
        warnings.append(f"hh shows only {', '.join(sorted(HH_TAGS))}; it drops: {', '.join(other)}")
    return {"ok": not problems, "problems": problems, "warnings": warnings}
