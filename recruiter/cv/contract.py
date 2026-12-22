"""The model's answer for a client version, and every check the program makes before a file exists.

The model writes only wording: the profile, the competencies, the bullet points of each place of work (and, for
a file, the header lines and the places themselves). Everything else is the program's: the header of an hh
resume, the position, period and company of each hh job, the education and languages of an hh resume.

Checks (a failed one goes back to the model with the reasons, then to the human):
- the shape: the task id, every hh job exactly once by its id, lengths;
- facts: every number of a bullet point, with the word after it («12 человек», «30 %», «4 млн ₽»), is in the
  text of that place of work; a number of the profile or the competencies is somewhere in the resume; for a
  file, the company of each job is in the file and its years and numbers in the part of the file around it;
- the level: no contact of the candidate at all; L1+ no salary; L2+ no name and no age; L3 no employer's name —
  each employer described by a phrase whose words come from that job's own text; for a file, L2/L3 hide what
  the human listed. The same level checks run again on the finished file (recruiter.cv.service).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import NamedTuple

from recruiter.assess import Rejected
from recruiter.core import grounding
from recruiter.cv import contacts as C
from recruiter.cv.source import CvSource


WORD = re.compile(r"[0-9a-zа-яё]+", re.IGNORECASE)
# Stems of words every resume line or criterion may carry ("Опыт работы:", "Должность:", "Период:").
NO_SIGNAL = {"опыт", "работ", "есть", "налич", "должн", "перио", "более", "менее"}


def stems(text: str) -> set[str]:
    """Crude stems: the first five letters of words of three letters or more (or with a digit)."""
    words = (w.lower().replace("ё", "е") for w in WORD.findall(text or ""))
    return {w[:5] for w in words if len(w) >= 3 or any(ch.isdigit() for ch in w)} - NO_SIGNAL


LEVELS = ("L0", "L1", "L2", "L3")
MAX = {"profile": 1500, "item": 300, "competency": 90, "line": 200, "generalized": 90, "items": 12, "jobs": 20}
NUMBER = re.compile(r"(?<![\w.,])\d+(?:[  ]\d{3}(?!\d))*(?:[.,]\d+)?")
UNIT = re.compile(r"\s*(%|₽|\$|€|[A-Za-zА-Яа-яЁё]+\.?)")
SAME_UNIT = (("проц", "%"), ("руб", "₽"), ("rub", "₽"), ("rur", "₽"), ("тыс", "тыс"), ("миллиа", "млрд"),
             ("милл", "млн"), ("долл", "$"), ("usd", "$"), ("евро", "€"), ("eur", "€"), ("чел", "чело"))
SCALES = ("тыс", "млн", "млрд")
CURRENCIES = ("₽", "$", "€")
UP = re.compile(r"(?<![а-я])(рост|вырос|увелич|повыс|повыш|прирост|улучш)")
DOWN = re.compile(r"(?<![а-я])(паден|упал|сниж|снизи|сокращ|сократ|уменьш|потер|отток|спад)")
# the candidate's own pay: «желаемая зарплата 120 000», «Зарплата: 120 000»; «расчёт оклада 120 000 ₽» is a duty
SALARY = re.compile(r"(?i)(?:(?:желаем|ожидаем|ожидани|претензи)\w*[ \t]+(?:по[ \t]+|к[ \t]+)?"
                    r"(?:зарплат|заработн\w*[ \t]+плат|оклад|доход|компенсац)\w*|"
                    r"(?<![\w])(?:зарплат|заработн\w*[ \t]+плат\w*|оклад|доход)\w*[ \t]*[:—-])\D{0,15}\d")
# pay next to an amount of money: «оклад 120 000 ₽», «доход от 150 тыс.»; «оклад для 120 сотрудников» is not
PAY_AMOUNT = re.compile(r"(?i)(зарплат|заработн|оклад|доход|компенсац|ожидани)\w*\D{0,20}"
                        r"(?:\d{1,3}(?:[  ]\d{3})+|\d{4,}|\d+[ \t]*(?:тыс|т\.р|k\b|к\b|₽|руб|\$|€))")
# at L2/L3 an age or a birth date in any wording; «10-летний опыт» is experience, not an age
AGE_WORDS = re.compile(r"(?i)(возраст\w*\D{0,12}\d{2}|"
                       r"(?<!\d)(?:1[6-9]|[2-7]\d)[ \t]*-?[ \t]*летн\w*(?!\w)(?![ \t]+(?:опыт|стаж|работ|практик))|"
                       r"дата[ \t]+рождения|родил(?:ся|ась)|(?<!\w)род\.|\d{4}[ \t]*г\.?[ \t]*р\.?)")
# words that only say «an organisation»; a size («крупный»), a reach («федеральный») or a trade («дистрибьютор»)
# is a claim and must be in the job's own text
GENERIC = {"компан", "сеть", "сети", "групп", "холди", "предп", "орган", "фирма", "фирмы", "для", "под", "при", "без",
           "или"}
AGE = re.compile(r"(?i)(\d{2})\s*(год|года|лет)\b")


@dataclass
class DraftJob:
    ref: str = ""                # an hh job id (j1…)
    title: str = ""              # a file: from the model
    company: str = ""
    period: str = ""
    duties: list[str] = field(default_factory=list)
    results: list[str] = field(default_factory=list)
    generalized: str = ""        # L3: the employer described without its name


@dataclass
class Draft:
    profile: str
    competencies: list[str]
    jobs: list[DraftJob]
    name: str = ""               # a file only
    role: str = ""
    meta: str = ""
    education: list[str] = field(default_factory=list)
    courses: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().replace("ё", "е")).strip()


def _number(raw: str) -> str:
    return re.sub(r"[  ]", "", raw).replace(",", ".")


def _word(text: str, end: int) -> tuple[str, int]:
    """The unit right after a position, normalised («процентов» → «%», «рублей» → «₽», «человек» → «чело»)."""
    m = UNIT.match(text, end)
    if not m:
        return "", end
    word = m.group(1).lower().replace("ё", "е")
    for prefix, unit in SAME_UNIT:
        if word.startswith(prefix):
            return unit, m.end()
    return (word if word in ("%", "₽", "$", "€") else word.rstrip(".")[:4]), m.end()


class Claim(NamedTuple):
    number: str
    unit: str = ""
    currency: str = ""        # after a scale: «4 млн ₽» → unit «млн», currency «₽»
    direction: str = ""       # up | down: «рост … на 30 %», «падение … на 30 %»

    def __str__(self) -> str:
        return " ".join(x for x in (self.number, self.unit, self.currency) if x)


def _direction(text: str, start: int) -> str:
    before = _norm(re.split(r"[.,;:!?()\n]", text[max(0, start - 45):start])[-1])    # the same clause only
    up, down = [m.end() for m in UP.finditer(before)], [m.end() for m in DOWN.finditer(before)]
    if not up and not down:
        return ""
    return "up" if max(up, default=-1) > max(down, default=-1) else "down"


def claims(text: str) -> list[Claim]:
    """Every number of a text with what makes it a fact: «4 млн ₽» → 4 млн ₽, «рост на 30%» → 30 % up."""
    out = []
    for m in NUMBER.finditer(text):
        unit, end = _word(text, m.end())
        currency = _word(text, end)[0] if unit in SCALES else ""
        out.append(Claim(_number(m.group()), unit, currency if currency in CURRENCIES else "",
                         _direction(text, m.start())))
    return out


def supported(claim: Claim, base: str) -> bool:
    """The same number with the same unit and currency is in the base, and not with the opposite direction."""
    return any(b.number == claim.number and (not claim.unit or b.unit == claim.unit)
               and (not claim.currency or b.currency == claim.currency)
               and not (claim.direction and b.direction and claim.direction != b.direction)
               for b in claims(base))


def contains(text: str, needle: str) -> bool:
    """A word or phrase, case and ё aside, as whole words."""
    needle = _norm(needle)
    return bool(needle) and re.search(r"(?<![0-9a-zа-я])" + re.escape(needle) + r"(?![0-9a-zа-я])", _norm(text)) \
        is not None


def names_in(text: str, name: str) -> bool:
    """A name in any case form — «Алексей» also as «Алексея», «Примеров» as «Примерова» — written as a name, with
    a capital (or in capitals): the word «примеров» in «университет примеров» is not the surname."""
    word = name.strip().replace("ё", "е").replace("Ё", "Е")
    if not word or " " in word:
        return bool(word) and contains(text, word)
    if len(word) > 5:
        stem, ending = word[:-1], ENDING
    elif len(word) >= 4 and word[-1].lower() in "аяйь":
        stem, ending = word[:-1], SHORT_ENDING
    else:
        stem, ending = word, ENDING
    stem = stem[:1].upper() + stem[1:].lower()
    body = text.replace("ё", "е").replace("Ё", "Е")
    return any(re.search(r"(?<![0-9A-Za-zА-Яа-я])" + re.escape(s) + ending, body) for s in (stem, stem.upper()))


ENDING = r"[A-Za-zА-Яа-я]{0,3}(?![0-9A-Za-zА-Яа-я])"     # a case ending, not another word: «Вектора», not «Векторизация»
SHORT_ENDING = r"(?:а|я|е|и|ы|у|ю|ой|ей|ем|ом|ь|й)?(?![0-9A-Za-zА-Яа-я])"


def _word_stem(word: str) -> str:
    return word[:max(3, len(word) - 2)] if len(word) > 4 else word


def core_name(company: str) -> str:
    """«ООО «Рестософт-Пример»» → «Рестософт-Пример»: the part that names the employer."""
    name = re.sub(r"(?i)^\s*(ооо|оао|зао|пао|ао|ип|нко|ано|фгуп|муп|гуп|llc|ltd|inc|gmbh)\b\.?\s*", "", company)
    return name.strip(" «»\"'“”„")


# ── the shape ────────────────────────────────────────────────────────────────

def _str(data: dict, key: str, limit: int, errors: list, required: bool = False) -> str:
    value = data.get(key, "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        errors.append(f"{key} must be a string")
        return ""
    value = value.strip()
    if required and not value:
        errors.append(f"{key} is required")
    if len(value) > limit:
        errors.append(f"{key} is over {limit} characters")
    return value


def _list(data: dict, key: str, limit: int, errors: list, top: int = MAX["items"]) -> list[str]:
    value = data.get(key) or []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        errors.append(f"{key} must be a list of strings")
        return []
    items = [x.strip() for x in value if x.strip()]
    if len(items) > top:
        errors.append(f"{key}: at most {top} items")
    if any(len(x) > limit for x in items):
        errors.append(f"{key}: an item is over {limit} characters")
    return items


def parse(answer, task_id: str, source: CvSource, level: str) -> Draft:
    if isinstance(answer, str):
        text = answer.strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        try:
            answer = json.loads(text)
        except ValueError:
            raise Rejected("invalid_output", ["the answer is not JSON: reply with the JSON object only"]) from None
    if not isinstance(answer, dict):
        raise Rejected("invalid_output", ["the answer must be one JSON object"])
    errors: list[str] = []
    if answer.get("task_id") != task_id:
        errors.append(f"task_id must be {task_id}: copy it from the task")
    draft = Draft(_str(answer, "profile", MAX["profile"], errors, required=True),
                  _list(answer, "competencies", MAX["competency"], errors), [])
    if len(draft.competencies) < 3:
        errors.append("competencies: 3 to 12 short items")
    jobs = answer.get("jobs")
    if not isinstance(jobs, list) or len(jobs) > MAX["jobs"] or not all(isinstance(j, dict) for j in jobs):
        errors.append(f"jobs must be a list of up to {MAX['jobs']} objects ([] when the resume has no work)")
        jobs = []
    for n, j in enumerate(jobs, 1):
        e: list[str] = []
        dj = DraftJob(duties=_list(j, "duties", MAX["item"], e), results=_list(j, "results", MAX["item"], e),
                      generalized=_str(j, "generalized", MAX["generalized"], e, required=level == "L3"))
        if source.structured:
            dj.ref = _str(j, "job", 10, e, required=True)
        else:
            dj.title = _str(j, "title", MAX["line"], e, required=True)
            dj.company = _str(j, "company", MAX["line"], e, required=True)
            dj.period = _str(j, "period", MAX["line"], e, required=True)
        errors += [f"jobs[{n}]: {x}" for x in e]
        draft.jobs.append(dj)
    if source.structured:
        given = [j.ref for j in draft.jobs]
        wanted = [j.id for j in source.jobs]
        if sorted(given) != sorted(wanted):
            errors.append(f"jobs must name every place of work exactly once by its id: {', '.join(wanted)}")
    else:
        draft.name = _str(answer, "name", MAX["line"], errors) if level == "L1" else ""
        draft.role = _str(answer, "role", MAX["line"], errors)
        draft.meta = _str(answer, "meta", MAX["line"], errors)
        draft.education = _list(answer, "education", MAX["line"], errors)
        draft.courses = _list(answer, "courses", MAX["line"], errors)
        draft.languages = _list(answer, "languages", MAX["line"], errors)
        errors += _header(draft, level)
    errors += _pay(draft)
    if errors:
        raise Rejected("invalid_output", errors)
    return draft


# ── the facts ────────────────────────────────────────────────────────────────

MONTH_STEMS = ("янв", "фев", "мар", "апр", "мая", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
MONTH_OF = {"мая": 5, "май": 5, **{m: n for n, m in enumerate(("янв", "фев", "мар", "апр"), 1)},
            **{m: n for n, m in enumerate(("июн", "июл", "авг", "сен", "окт", "ноя", "дек"), 6)}}
MONTH_YEAR = re.compile(r"(?i)(?:\b(янв|фев|мар|апр|мая|май|июн|июл|авг|сен|окт|ноя|дек)[а-яё]*\.?\s+|"
                        r"\b(0?[1-9]|1[0-2])[./](?=(?:19|20)\d{2}))((?:19|20)\d{2})")
YEAR = re.compile(r"(?:19|20)\d{2}")
# a line that opens another place of work: a period of years
JOB_LINE = re.compile(r"(?i)(?:19|20)\d{2}\s*[-–—]\s*(?:(?:19|20)\d{2}|н\.?\s?в|наст|сейчас|по\s+наст|текущ)")
HEADER_AGE = re.compile(r"(?i)\b\d{2}[ \t]*(?:год|года|лет)\b")


def _bullets(job: DraftJob) -> list[str]:
    return job.duties + job.results


def _pattern(quote: str) -> re.Pattern:
    """The quote as written, case aside, with a line-end hyphen allowed between any two letters: a PDF breaks
    «Тестоград» as «Тесто-\\nград»."""
    parts = [re.escape(ch) if not ch.isspace() else r"\s+" for ch in quote.strip()]
    return re.compile(r"(?:-\s*\n\s*)?".join(parts), re.IGNORECASE)


def _spans(text: str, quote: str) -> list[tuple[int, int]]:
    out, start = [], 0
    while (found := grounding.locate_within(text, quote, start, len(text))) is not None:
        out.append(found)
        start = found[1]
    if not out and quote.strip():
        out = [m.span() for m in _pattern(quote).finditer(text)]
    return out


def _months(text: str) -> set[tuple[int, int]]:
    """(year, month) of every «Март 2019», «03.2019», «3/2019» of a text."""
    out = set()
    for m in MONTH_YEAR.finditer(text):
        month = MONTH_OF[m.group(1).lower()[:3]] if m.group(1) else int(m.group(2))
        out.add((int(m.group(3)), month))
    return out


def _period_errors(period: str, window: str) -> str:
    """Why a period of the draft does not fit the part of the file about that job ("" when it fits)."""
    years = [int(y) for y in YEAR.findall(period)]
    if not years:
        return "has no year: write the period as the file does"
    dated = [(int(m.group(3)), MONTH_OF[m.group(1).lower()[:3]] if m.group(1) else int(m.group(2)))
             for m in MONTH_YEAR.finditer(period)]
    if years != sorted(years) or dated != sorted(dated):
        return "goes backwards"
    if any(str(y) not in window for y in years):
        return "is not next to the company in the file"
    wanted = _months(period)
    if wanted and not wanted <= _months(window):
        return "names months the file does not give for this job"
    return ""


def _windows(whole: str, company: str, points: list[int], own: list[str] = ()) -> list[str]:
    """The part of the file about each mention of the company: from its line (and a short line above — a period,
    a title) to the line of the next company the draft names, or of the next period of years that is not this
    job's own (`own`: its years — «Компания / Должность / 2019 — 2022» is one job)."""
    out = []
    for start, stop in _spans(whole, company):
        prev = max((p for p in points if p < start), default=-1)
        begin = whole.rfind("\n", 0, start) + 1
        above = whole.rfind("\n", 0, max(begin - 1, 0)) + 1
        if begin and above > prev and len(whole[above:begin].strip()) <= 60:
            begin = above
        line_end = whole.find("\n", stop)                  # the end of the line the name ends on
        line_end = len(whole) if line_end < 0 else line_end
        nxt = next((p for p in points if p > start), None)
        end = whole.rfind("\n", start, nxt) + 1 if nxt is not None else len(whole)
        end = end or len(whole)
        for m in JOB_LINE.finditer(whole, line_end, end):           # another period opens another job
            stop_line = whole.find("\n", m.start())
            line = whole[whole.rfind("\n", 0, m.start()) + 1:stop_line if stop_line >= 0 else len(whole)]
            if own and m.start() - line_end < 200 and all(y in line for y in own):
                continue                                            # this job's own period, under its title
            if whole.rfind("\n", 0, m.start()) + 1 > line_end:
                end = whole.rfind("\n", 0, m.start()) + 1
                below_title = whole.rfind("\n", 0, max(end - 1, 0)) + 1
                if below_title > line_end and len(whole[below_title:end].strip()) <= 60:
                    end = below_title                               # its title line above belongs to it
                break
        out.append(whole[begin:max(end, line_end)])
    return out


def _header(draft: Draft, level: str) -> list[str]:
    """A file's header lines are the model's: no number but an age at L1."""
    errors = []
    for key, text in (("role", draft.role), ("meta", draft.meta)):
        rest = HEADER_AGE.sub("", text) if key == "meta" and level == "L1" else text
        if re.search(r"\d", rest):
            errors.append(f"{key}: no numbers in the header" + (" (the age only at L1)" if key == "meta" else ""))
    return errors


def _pay(draft: Draft) -> list[str]:
    """The lines the model writes about the candidate as a whole hold no pay with an amount (a duty of a job may
    speak of payroll)."""
    lines = [("role", draft.role), ("meta", draft.meta), ("profile", draft.profile)]
    lines += [("competencies", c) for c in draft.competencies]
    return [f"{key}: no salary or pay expectations in a client version" for key, text in lines
            if PAY_AMOUNT.search(text)]


def ground(draft: Draft, source: CvSource, level: str) -> list[str]:
    """Reasons a fact of the draft is not in the resume (empty: every fact is)."""
    errors = []
    whole = source.text
    for where, text in [("profile", draft.profile)] + [("competencies", c) for c in draft.competencies]:
        for claim in claims(text):
            if not supported(claim, whole):
                errors.append(f"{where}: «{claim}» is not in the resume")
    if source.structured:
        by_id = {j.id: j for j in source.jobs}
        for dj in draft.jobs:
            job = by_id.get(dj.ref)
            if job is None:
                continue
            base = job.text + "\n" + job.period
            for bullet in _bullets(dj):
                for claim in claims(bullet):
                    if not supported(claim, base):
                        errors.append(f"{dj.ref}: «{claim}» is not in the text of this place of work (a number goes "
                                      "with its own unit, currency and direction, from the same job)")
            if level == "L3":
                errors += _generalized(dj.generalized, job.text + "\n" + job.industry, [job.company], dj.ref)
        return errors
    points = sorted({p for dj in draft.jobs for p, _ in _spans(whole, dj.company)})
    for n, dj in enumerate(draft.jobs, 1):
        windows = _windows(whole, dj.company, points, YEAR.findall(dj.period))
        if not windows:
            errors.append(f"jobs[{n}]: the company «{dj.company}» is not in the file")
            continue
        why = [_period_errors(dj.period, w) for w in windows]
        fits = [w for w, e in zip(windows, why) if not e]
        if not fits:
            errors.append(f"jobs[{n}]: the period «{dj.period}» {why[0]}")
            continue
        missing = [c for b in _bullets(dj) for c in claims(b) if not any(supported(c, w) for w in fits)]
        errors += [f"jobs[{n}]: «{c}» is not in the part of the file about «{dj.company}»" for c in missing]
        if dj.title and not any(grounding.locate(w, dj.title) or _pattern(dj.title).search(w) for w in fits):
            errors.append(f"jobs[{n}]: the position «{dj.title}» is not in the part of the file about "
                          f"«{dj.company}»: write it as the file does")
        if level == "L3":
            errors += _generalized(dj.generalized, fits[0], [dj.company], f"jobs[{n}]")
    return errors


def _generalized(phrase: str, base: str, companies: list[str], where: str) -> list[str]:
    errors = []
    for company in companies:
        if employer_in(phrase, company):
            errors.append(f"{where}: «generalized» names the employer")
    unknown = sorted(s for s in stems(phrase) - stems(base) - GENERIC if not s.isdigit())
    if unknown:
        errors.append(f"{where}: «generalized» says what this job's text does not ({', '.join(unknown)}): "
                      "describe the employer only by facts of the job")
    negated = sorted(s for s in stems(phrase) if re.search(r"(?<![а-я])не\s+" + re.escape(s), _norm(base)))
    if negated:
        errors.append(f"{where}: «generalized» says what the job's text denies ({', '.join(negated)})")
    return errors


# ── the level ────────────────────────────────────────────────────────────────

def employer_in(text: str, company: str) -> bool:
    """An employer's name in any case form, written as a name: «Тестоград» also as «Тестограда», «Новый Вектор» as
    «Нового Вектора»; not «Векторизация» (another word) or «вектор» in lower case."""
    core = core_name(company)
    edge = r"(?<![0-9A-Za-zА-Яа-яЁё])"
    if contains(text, company) or (len(core) >= 3 and any(               # the name as written (or in capitals)
            re.search(edge + re.escape(c) + r"(?![0-9A-Za-zА-Яа-яЁё])", text) for c in (core, core.upper()))):
        return True
    words = core.replace("ё", "е").replace("Ё", "Е").split()
    if not words or (len(words) == 1 and len(core) < 4):
        return False
    stems = [w[:-1] if len(w) > 5 else w for w in words] if len(words) == 1 else [_word_stem(w) for w in words]

    def pattern(parts: list[str]) -> str:
        if len(parts) == 1:                                      # «Рестософт-Приме» → «…-Примера»
            return re.escape(parts[0]) + ENDING
        return r"\s+".join(re.escape(p) + r"[A-Za-zА-Яа-я]{0,4}" for p in parts) + r"(?![0-9A-Za-zА-Яа-я])"
    body = text.replace("ё", "е").replace("Ё", "Е")
    return any(re.search(r"(?<![0-9A-Za-zА-Яа-я])" + pattern(p), body) for p in (stems, [s.upper() for s in stems]))


def _hidden(text: str, item: str) -> bool:
    """A word the human said to hide: a company as a name (any case form), a person word by word («Анна» of
    «Анна Вымышленная» too)."""
    if contains(text, item):
        return True
    if core_name(item) != item.strip() or re.search(r"[«»\"“”„]", item):
        return employer_in(text, item)
    return any(names_in(text, word) for word in item.split() if len(word) >= 3)


def level_problems(text: str, source: CvSource, level: str, hide: list[str], allowed: tuple[str, ...] = (),
                   employers: tuple[str, ...] = ()) -> list[str]:
    """What the text of a version of this level must not hold. Used before rendering and on the finished file. The model
    reads the reasons, so they never repeat a value of the person: it may have come from a list of guesses."""
    problems = []
    found = C.personal(text, allowed)
    if found:
        problems.append("a contact of the candidate: " + ", ".join(sorted({c.kind for c in found})))
    elif any((len(key := re.sub(r"\D", "", value)) >= 10 and key[-10:] in re.sub(r"\D", "", text))
             or contains(text, value) for value in source.known_contacts):
        problems.append("a contact of the candidate")
    if level == "L0":
        return problems
    allowed_keys = {C._key(a) for a in allowed}
    links = [c for c in C.find(text) if c.kind == "url" and C._key(c.value) not in allowed_keys]
    if links:
        problems.append("a link (a client version holds none)")
    if (source.salary and any(c.number == source.salary for c in claims(text))) or SALARY.search(text):
        problems.append("the salary")
    if level in ("L2", "L3"):
        for item in hide:
            if _hidden(text, item):
                problems.append(f"«{item}» must be hidden at {level}")
        if (source.age and any(int(m.group(1)) == source.age for m in AGE.finditer(text))) or AGE_WORDS.search(text):
            problems.append("the age")
        if source.birth and source.birth in text:
            problems.append("the birth date")
        if any(names_in(text, name) for name in source.names):
            problems.append(f"the candidate's name must be hidden at {level}")
    if level == "L3":
        companies = [job.company for job in source.jobs] if source.structured else list(employers)
        for company in companies:
            if company and employer_in(text, company):
                problems.append(f"the employer «{core_name(company)}» must be generalised at L3")
    return problems
