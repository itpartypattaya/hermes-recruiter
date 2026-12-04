"""A source document as the model sees it: one text, cut into numbered elements.

An element is one place of the source: one job of a resume, one education, the skills. The text starts every
element with a header line "[e3] …", and the code keeps where each element starts and ends. A fact of a
candidate summary names its element, and its company, period and quotes must all be found inside that element
(recruiter.core.grounding.locate_within): a company of one job and a period of another are not one fact.

The text is the snapshot an assessment is bound to: its sha256 goes into the task, and an answer is checked
against the same text.

A resume from hh.ru is rendered without what is not a selection criterion and that the model need not see:
names, contacts, photo, age and birth date, gender, citizenship, recommenders. Location, relocation, the
permission to work, the salary expectation, experience, education, skills and languages stay.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

# The label the code puts at the start of every element; it is not part of the document.
MARKER = re.compile(r"(?m)^\[e\d+\] ")


@dataclass(frozen=True)
class Element:
    id: str
    label: str
    start: int
    end: int


@dataclass(frozen=True)
class Source:
    role: str                  # resume | vacancy | resume_a | resume_b
    ref: str                   # the document id shown to the model, e.g. "hh-resume:<id>"
    text: str
    elements: tuple[Element, ...]
    kind: str = "resume"       # resume | vacancy

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @property
    def version(self) -> str:
        return self.digest[:16]

    @property
    def structured(self) -> bool:
        """Cut into places (jobs, sections). A plain text is one element, and "inside one element" then proves
        nothing: the checks of a fact ask for one continuous quote instead."""
        return len(self.elements) > 1

    def element(self, element_id: str) -> Element | None:
        for e in self.elements:
            if e.id == element_id:
                return e
        return None

    def element_at(self, offset: int) -> Element | None:
        for e in self.elements:
            if e.start <= offset < e.end:
                return e
        return None

    def as_comparison(self) -> dict:
        """The source in the shape recruiter.assess.comparison works with."""
        return {"document_id": self.ref, "version_id": self.version, "text": self.text, "document_type": self.kind}


def from_blocks(role: str, ref: str, blocks: list[tuple[str, str]], kind: str = "resume") -> Source:
    """A source from (label, body) blocks, one element each; empty blocks are skipped."""
    parts, elements, pos = [], [], 0
    for label, body in blocks:
        label, body = _clean(label), (body or "").strip()
        if not label and not body:
            continue
        eid = f"e{len(elements) + 1}"
        chunk = f"[{eid}] {label}".rstrip() + ("\n" + body if body else "")
        if parts:
            pos += 2                                     # the blank line between elements
        elements.append(Element(id=eid, label=label, start=pos, end=pos + len(chunk)))
        parts.append(chunk)
        pos += len(chunk)
    return Source(role=role, ref=ref, text="\n\n".join(parts), elements=tuple(elements), kind=kind)


def from_text(role: str, ref: str, text: str, kind: str = "resume") -> Source:
    """A plain text (a vacancy, a resume file) as one element. Facts about it are held to one continuous quote
    (recruiter.assess.summary); pass structured blocks (from_blocks) when the structure is known."""
    return from_blocks(role, ref, [("Текст", text)], kind)


def _clean(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _name(obj) -> str:
    return _clean(obj.get("name")) if isinstance(obj, dict) else _clean(obj)


def _names(items) -> str:
    return ", ".join(n for n in (_name(i) for i in items or []) if n)


def _month(value) -> str:
    """'2019-02-01' → '2019-02'; anything else as it is."""
    value = _clean(value)
    m = re.fullmatch(r"(\d{4})-(\d{2})(-\d{2})?", value)
    return f"{m.group(1)}-{m.group(2)}" if m else value


def _years(months) -> str:
    if not isinstance(months, int) or months <= 0:
        return ""
    y, m = divmod(months, 12)
    parts = []
    if y:
        parts.append(f"{y} {_plural(y, 'год', 'года', 'лет')}")
    if m:
        parts.append(f"{m} {_plural(m, 'месяц', 'месяца', 'месяцев')}")
    return " ".join(parts)


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _lines(*pairs) -> str:
    return "\n".join(f"{k}: {v}" for k, v in pairs if v)


def from_hh_resume(resume: dict, role: str = "resume") -> Source:
    """GET /resumes/{id} of hh.ru as a source. Missing sections give no element; nothing here comes from the
    model, so a fact quoted from these lines is a fact of the resume."""
    blocks = []
    salary = resume.get("salary") or {}
    relocation = resume.get("relocation") or {}
    reloc = _name(relocation.get("type"))
    if reloc and relocation.get("area"):
        reloc += f" ({_names(relocation.get('area'))})"
    blocks.append(("Желаемая должность и условия", _lines(
        ("Должность", _clean(resume.get("title"))),
        ("Город", _name(resume.get("area"))),
        ("Переезд", reloc),
        ("Командировки", _name(resume.get("business_trip_readiness"))),
        ("Разрешение на работу", _names(resume.get("work_ticket"))),
        ("Зарплата", f"{salary.get('amount')} {salary.get('currency') or ''}".strip() if salary.get("amount") else ""),
        ("Занятость", _names(resume.get("employments")) or _name(resume.get("employment"))),
        ("График", _names(resume.get("schedules")) or _name(resume.get("schedule"))),
        ("Общий стаж", _years((resume.get("total_experience") or {}).get("months"))),
    )))
    for job in resume.get("experience") or []:
        company = _clean(job.get("company")) or "компания не указана"
        where = _name(job.get("area"))
        period = f"{_month(job.get('start')) or '?'} — {_month(job.get('end')) or 'по настоящее время'}"
        blocks.append((f"Опыт работы: {company}" + (f", {where}" if where else ""), "\n".join(filter(None, [
            _lines(("Период", period), ("Должность", _clean(job.get("position"))),
                   ("Отрасль", _names(job.get("industries")) or _name(job.get("industry")))),
            (job.get("description") or "").strip(),
        ]))))
    education = resume.get("education") or {}
    level = _name(education.get("level"))
    for item in education.get("primary") or []:
        blocks.append((f"Образование ({level})" if level else "Образование", ", ".join(filter(None, [
            _clean(item.get("name")), _clean(item.get("organization")), _clean(item.get("result")),
            str(item.get("year") or "")]))))
    for title, key in (("Курсы", "additional"), ("Тесты и экзамены", "attestation")):
        for item in education.get(key) or []:
            blocks.append((title, ", ".join(filter(None, [
                _clean(item.get("name")), _clean(item.get("organization")), _clean(item.get("result")),
                str(item.get("year") or "")]))))
    blocks.append(("Ключевые навыки", ", ".join(_clean(s) for s in resume.get("skill_set") or [] if _clean(s))))
    languages = [f"{_name(lang)} — {_name(lang.get('level'))}" for lang in resume.get("language") or []
                 if isinstance(lang, dict)]
    blocks.append(("Языки", "; ".join(languages)))
    licences = ", ".join(_clean(d.get("id")) for d in resume.get("driver_license_types") or [] if isinstance(d, dict))
    blocks.append(("Водительские права", licences + ("; есть автомобиль" if licences and resume.get("has_vehicle")
                                                     else "")))
    blocks.append(("О себе", (resume.get("skills") or "").strip()))
    blocks = [(label, body) for label, body in blocks if body.strip()]
    return from_blocks(role, f"hh-resume:{resume.get('id', '')}", blocks, "resume")
