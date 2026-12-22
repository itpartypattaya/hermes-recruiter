"""The resume a client version is made from: an hh resume (structured) or a file (plain text).

What the model reads holds no name, age, contacts or salary: the header of the client version is built by the
program from the hh fields and the level, never from the model. Every place of work of an hh resume is a block
with an id (j1, j2, …) and its own text: the model refers to a block, and the program puts in the position, the
period and the company of that block and checks the numbers of its bullet points against that block's text only.
A file has no such structure: its jobs come from the model and are checked against the file text (see checks).
Contacts are removed from every text before the model sees it.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from recruiter.assess.source import _clean, _month, _name, _names, _safe, _safe_company, _years
from recruiter.cv import contacts as C
from recruiter.cv.extract import FileText

MONTHS = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь",
          "декабрь")

CURRENCY = {"RUR": "₽", "RUB": "₽", "USD": "$", "EUR": "€"}


@dataclass(frozen=True)
class Job:
    id: str
    company: str
    position: str
    period: str
    area: str
    industry: str
    description: str

    @property
    def text(self) -> str:
        """What the job's bullet points are checked against: its position, industry and description."""
        return "\n".join(x for x in (self.position, self.industry, self.description) if x)


@dataclass(frozen=True)
class CvSource:
    kind: str                                   # hh | file
    ref: str                                    # hh-resume:<id> | file:<sha256>
    digest: str
    text: str                                   # what the model reads (no name, age, contacts, salary)
    name: str = ""                              # «Имя Фамилия» (hh)
    names: tuple[str, ...] = ()                 # first, last, middle name: never in a blind version
    age: int | None = None
    birth: str = ""
    role: str = ""
    meta: tuple[str, ...] = ()                  # city, employment, work format, relocation, trips (no age)
    jobs: tuple[Job, ...] = ()
    education: tuple[str, ...] = ()
    courses: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    about: str = ""
    known_contacts: tuple[str, ...] = ()        # the candidate's contacts hh gives: never in any version
    salary: str = ""                            # the amount hh gives: not in a client version
    currency: str = ""                          # of the salary: «₽», «$», or hh's code («KZT»)
    exams: tuple[str, ...] = ()                 # these three: printed at L0 only
    certificates: tuple[str, ...] = ()
    driving: tuple[str, ...] = ()
    original: str = field(default="", repr=False)   # a file's text as read (contacts in place), for L0 only

    @property
    def structured(self) -> bool:
        return self.kind == "hh"


def period(start, end) -> str:
    def month(value) -> str:
        m = re.fullmatch(r"(\d{4})-(\d{2})", _month(value))
        return f"{MONTHS[int(m.group(2)) - 1].capitalize()} {m.group(1)}" if m and 1 <= int(m.group(2)) <= 12 else ""
    return f"{month(start) or 'Не указано'} — {month(end) or 'по настоящее время'}"


def _contact_values(resume: dict) -> list[str]:
    out = []
    for c in resume.get("contact") or []:
        if not isinstance(c, dict):
            continue
        value = c.get("contact_value") if c.get("contact_value") is not None else c.get("value")
        if isinstance(value, dict):
            value = value.get("formatted") or value.get("number")
        if value:
            out.append(str(value))
    out += [str(s.get("url")) for s in resume.get("site") or [] if isinstance(s, dict) and s.get("url")]
    return out


def _redact(text: str) -> str:
    return C.redact(text)[0]


def from_hh(resume: dict) -> CvSource:
    first, last, middle = (_clean(resume.get(k)) for k in ("first_name", "last_name", "middle_name"))
    area = _name(resume.get("area"))
    relocation = _name((resume.get("relocation") or {}).get("type"))
    employment = (_names(resume.get("employment_form")) or _names(resume.get("employments"))
                  or _name(resume.get("employment")))
    meta = tuple(x for x in (area, employment, _names(resume.get("work_format")), relocation,
                             _name(resume.get("business_trip_readiness"))) if x)
    jobs = []
    for n, job in enumerate(resume.get("experience") or [], 1):
        if not isinstance(job, dict):
            continue
        industry = _names(job.get("industries")) or _name(job.get("industry"))
        description = _redact((job.get("description") or "").strip())
        jobs.append(Job(f"j{n}", _safe_company(job.get("company")) or "Компания не указана", _safe(job.get("position")),
                        period(job.get("start"), job.get("end")), _name(job.get("area")), industry, description))
    education = resume.get("education") or {}
    level = _name(education.get("level"))

    def items(key):
        return tuple(", ".join(x for x in (_safe(i.get("name")), _safe(i.get("organization")),
                                           _safe(i.get("result")), _clean(i.get("year"))) if x)
                     for i in education.get(key) or [] if isinstance(i, dict))
    primary = items("primary")
    courses = items("additional")
    attestation = items("attestation")
    languages = tuple(f"{_name(lang)} — {_name(lang.get('level'))}" for lang in resume.get("language") or []
                      if isinstance(lang, dict))
    skills = tuple(_safe(s) for s in resume.get("skill_set") or [] if _safe(s))
    about = _redact((resume.get("skills") or "").strip())
    salary = resume.get("salary") or {}
    certificates = tuple(", ".join(x for x in (_safe(c.get("title")), _clean(c.get("achieved_at"))[:4]) if x)
                         for c in resume.get("certificate") or [] if isinstance(c, dict) and _safe(c.get("title")))
    licence = ", ".join(_clean(t.get("id")) for t in resume.get("driver_license_types") or [] if isinstance(t, dict))
    driving = tuple(x for x in (f"Права категорий {licence}" if licence else "",
                                "Есть личный автомобиль" if resume.get("has_vehicle") is True else "") if x)
    role = _safe(resume.get("title"))
    blocks = [("Желаемая должность", role), ("Город", area),
              ("Общий стаж", _years((resume.get("total_experience") or {}).get("months")))]
    lines = [f"{k}: {v}" for k, v in blocks if v]
    for j in jobs:
        lines += ["", f"[{j.id}] Место работы", f"Компания: {j.company}", f"Период: {j.period}"]
        lines += [x for x in (f"Должность: {j.position}" if j.position else None,
                              f"Отрасль: {j.industry}" if j.industry else None,
                              f"Описание:\n{j.description}" if j.description else None) if x]
    if primary:
        lines += ["", f"Образование ({level}):" if level else "Образование:"] + [f"- {x}" for x in primary]
    for title, group in (("Курсы", courses), ("Тесты и экзамены", attestation)):
        if group:
            lines += ["", f"{title}:"] + [f"- {x}" for x in group]
    if languages:
        lines += ["", "Языки: " + "; ".join(languages)]
    if skills:
        lines += ["", "Ключевые навыки: " + ", ".join(skills)]
    if about:
        lines += ["", "О себе:", about]
    text = "\n".join(lines).strip()
    body = {"resume": resume.get("id"), "text": text, "names": [first, last, middle], "age": resume.get("age"),
            "meta": meta, "role": role, "education": primary}
    digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return CvSource(
        "hh", f"hh-resume:{resume.get('id', '')}", digest, text, name=" ".join(x for x in (first, last) if x),
        names=tuple(x for x in (first, last, middle) if x), age=resume.get("age") if isinstance(resume.get("age"), int)
        else None, birth=_clean(resume.get("birth_date")), role=role, meta=meta,
        jobs=tuple(jobs), education=primary, courses=courses, languages=languages, skills=skills,
        about=about, known_contacts=tuple(_contact_values(resume)),
        salary=str(salary.get("amount")) if salary.get("amount") else "",
        currency=CURRENCY.get(_clean(salary.get("currency")), _clean(salary.get("currency"))),
        exams=attestation, certificates=certificates, driving=driving)


def from_file(f: FileText) -> CvSource:
    return CvSource("file", f"file:{f.digest[:24]}", f.digest, _redact(f.text), original=f.text)
