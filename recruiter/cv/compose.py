"""The Markdown of a client version (the shape recruiter.cv.render prints), built by the program.

L0 (cleanup) needs no model: an hh resume is printed from its fields without contacts and photo, a file as its
text without contacts. L1–L3 take the wording from the model's draft (recruiter.cv.contract) and the facts from
the resume: for hh the header, every position, period and company and the education; at L2/L3 the header names
«Кандидат A» and holds no age; at L3 each employer is the draft's description of it.
"""
from __future__ import annotations

import re

from recruiter.assess.source import _plural
from recruiter.cv import contacts as C
from recruiter.cv.contract import Draft, employer_in, without_employers
from recruiter.cv.source import CvSource

FULL_LEVELS = ("L1",)          # the levels that keep the name and the age


def age_text(age: int | None) -> str:
    return f"{age} {_plural(age, 'год', 'года', 'лет')}" if age else ""


def _section(title: str, items) -> list[str]:
    items = [x for x in items if x]
    return ["", f"## {title}"] + [f"- {x}" for x in items] if items else []


def _lines(text: str) -> list[str]:
    """A description as bullet points: one per line or sentence-ish line of the source."""
    out = []
    for line in text.splitlines():
        line = re.sub(r"^\s*[-*•]\s*", "", line).strip()
        if line:
            out.append(f"- {line}")
    return out


def cleanup(source: CvSource) -> str:
    """L0: the resume as it is, without the candidate's contacts (and, for hh, without the photo)."""
    if not source.structured:
        text = re.sub(r"[ \t]*" + re.escape(C.MARKER) + r"[ \t]*[,;·|]?", " ", source.text)
        lines = [line.strip() for line in text.splitlines()]
        first = next((n for n, line in enumerate(lines) if line), 0)
        head = lines[first] if lines else "Резюме кандидата"
        return "\n".join([f"# {head}", ""] + [line or "" for line in lines[first + 1:]]) + "\n"
    out = [f"# {source.name or 'Кандидат'}"]
    if source.role:
        out.append(source.role)
    meta = " · ".join(x for x in (source.meta[:1] + ((age_text(source.age),) if source.age else ()) + source.meta[1:])
                      if x)
    if meta:
        out.append(meta)
    if source.salary:
        out.append(f"Желаемая зарплата: {source.salary} {source.currency}".rstrip())
    if source.jobs:
        out += ["", "## Опыт работы"]
        for job in source.jobs:
            out += ["", f"### {job.position or 'Должность не указана'}", f"{job.period} · {job.company}"]
            out += _lines(job.description)
    out += _section("Образование", source.education) + _section("Курсы", source.courses)
    out += _section("Тесты и экзамены", source.exams) + _section("Сертификаты", source.certificates)
    out += _section("Языки", source.languages) + _section("Права и автомобиль", source.driving)
    if source.skills:
        out += ["", "## Ключевые навыки", ", ".join(source.skills)]
    if source.about:
        out += ["", "## О себе"] + [line for line in source.about.splitlines() if line.strip()]
    return "\n".join(out) + "\n"


def client(source: CvSource, draft: Draft, level: str, alias: str = "A") -> str:
    """L1–L3."""
    full = level in FULL_LEVELS
    if source.structured:
        name = source.name if full and source.name else f"Кандидат {alias}"
        role = without_employers(source.role, [j.company for j in source.jobs]) if level == "L3" else source.role
        meta = " · ".join(x for x in (source.meta[:1] + ((age_text(source.age),) if full and source.age else ())
                                      + source.meta[1:]) if x)
    else:
        name = draft.name if full and draft.name else f"Кандидат {alias}"
        role, meta = draft.role, draft.meta
    out = [f"# {name}"] + [x for x in (role, meta) if x]
    out += ["", "## Профессиональный профиль", draft.profile]
    out += _section("Ключевые компетенции", draft.competencies)
    out += ["", "## Опыт работы"]
    jobs = draft.jobs
    employers = [j.company for j in (source.jobs if source.structured else draft.jobs)] if level == "L3" else []
    if source.structured:
        by_ref = {j.ref: j for j in draft.jobs}
        jobs = [by_ref[j.id] for j in source.jobs if j.id in by_ref]
        facts = {j.id: j for j in source.jobs}
    for dj in jobs:
        if source.structured:
            job = facts[dj.ref]
            title, period, company = job.position or "Должность не указана", job.period, job.company
        else:
            title, period, company = dj.title, dj.period, dj.company
        title = without_employers(title, employers) or "Должность не указана"
        employer = dj.generalized if level == "L3" else company
        out += ["", f"### {title}", f"{period} · {employer}"]
        if dj.duties:
            out += ["Что делал:"] + [f"- {x}" for x in dj.duties]
        if dj.results:
            out += ["Результаты:"] + [f"- {x}" for x in dj.results]
    if source.structured:
        education, courses = source.education, source.courses
        if level == "L3":                    # a corporate course names the employer: left out, and the human told
            named = [x for x in education + courses if any(employer_in(x, j.company) for j in source.jobs)]
            education = tuple(x for x in education if x not in named)
            courses = tuple(x for x in courses if x not in named)
            if named:
                draft.warnings.append(f"{len(named)} education or course line(s) naming an employer left out at L3")
        out += _section("Образование", education) + _section("Дополнительное обучение", courses)
        out += _section("Языки", source.languages)
    else:
        out += _section("Образование", draft.education) + _section("Дополнительное обучение", draft.courses)
        out += _section("Языки", draft.languages)
    return "\n".join(out) + "\n"
