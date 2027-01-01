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
NUMBER = re.compile(r"(?<![\w.,])(?:\d{1,3}(?:[ \u00a0\u202f]\d{3}(?!\d))+|\d+)(?:[.,]\d+)?")      # «2022 150 сделок» is two numbers
UNIT = re.compile(r"\s*(%|₽|\$|€|[A-Za-zА-Яа-яЁё]+\.?)")
SAME_UNIT = (("проц", "%"), ("руб", "₽"), ("rub", "₽"), ("rur", "₽"), ("тыс", "тыс"), ("миллиа", "млрд"),
             ("милл", "млн"), ("долл", "$"), ("usd", "$"), ("евро", "€"), ("eur", "€"), ("чел", "чело"),
             ("сотрудн", "чело"), ("подчин", "чело"), ("работник", "чело"))
SCALES = ("тыс", "млн", "млрд")
CURRENCIES = ("₽", "$", "€")
MEASURED = {"%", "чело", *SCALES, *CURRENCIES}
MONTHS_RU = ("янв", "фев", "мар", "апр", "мая", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
YEAR_NUMBER = re.compile(r"(?:19|20)\d{2}")
IN_YEAR = re.compile(r"(?i)(?<!\w)(?:в|in|since|(?:" + "|".join(MONTHS_RU) + r")[а-я]*)\s+$|(?:19|20)\d{2}\s*(?:по|до|и|[-–—])\s*$")
TO_YEAR = re.compile(r"(?i)\s*(?:по|до|и|[-–—])\s*(?:19|20)\d{2}(?!\d)")                    # «с 2018 по 2020 вёл отдел»
BY_YEAR = re.compile(r"(?i)(?<!\w)(?:с|до|к)\s+$")         # «с 2019 руководил» is a year, «до 2000 клиентов» is not
PAST_VERB = re.compile(r"(?i)\s*[а-яё]+(?:л|ла|ли|лся|лась|лись)(?!\w)")
YEARS_UNIT = {"год", "года", "году", "годы", "годо", "лет"}
# the first number of a pair counts what the second one does: «от 20 до 30 %», «20-30%», «5 и 10 человек»
RANGE = re.compile(r"(?i)(?:\s*[-–—]\s*|\s+(?:до|и|или)\s+)(?=\d)")
UP = re.compile(r"(?<![а-я])(рост|вырос|увелич|повыс|повыш|прирост|улучш)")
DOWN = re.compile(r"(?<![а-я])(паден|упал|сниж|снизи|сокращ|сократ|уменьш|потер|отток|спад)")
# the candidate's own pay: «желаемая зарплата 120 000», «Зарплата: 120 000»; «расчёт оклада 120 000 ₽» is a duty
SALARY = re.compile(r"(?i)(?:(?:желаем|ожидаем|ожидани|претензи)\w*[ \t]+(?:по[ \t]+|к[ \t]+)?"
                    r"(?:зарплат|заработн\w*[ \t]+плат|оклад|доход|компенсац)\w*|"
                    r"(?<![\w])(?:зарплат|заработн\w*[ \t]+плат\w*|оклад|доход)\w*[ \t]*[:—-])\D{0,15}\d")
# pay next to an amount of money: «оклад 120 000 ₽», «доход от 150 тыс.»; «оклад для 120 сотрудников» is not
PAY_AMOUNT = re.compile(r"(?i)(зарплат|заработн|оклад|доход|компенсац|ожидани)\w*\D{0,20}"
                        r"(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d{4,}|\d+[ \t]*(?:тыс|т\.р|k\b|к\b|₽|руб|\$|€))")
# at L2/L3 an age or a birth date in any wording; «10-летний опыт» is experience, not an age
AGE_WORDS = re.compile(r"(?i)(возраст\w*\D{0,12}\d{2}|"
                       r"(?<!\d)(?:1[6-9]|[2-7]\d)[ \t]*-?[ \t]*летн\w*(?!\w)(?![ \t]+(?:опыт|стаж|работ|практик))|"
                       r"дата[ \t]+рождения|родил(?:ся|ась)|(?<!\w)род\.|"
                       # «1985 г.р.»; «2019 г. реализовал» and «1500 грузов» are work
                       r"(?<!\d)(?:19\d{2}|200\d|201[0-2])[ \t]*(?:г\.[ \t]*р(?:\.|(?![\w/&-]))|год\w*[ \t]+рожд)|"
                       r"(?<!\w)г\.[ \t]*р\.?[ \t:]*(?:19\d{2}|200\d|201[0-2])(?!\d))")
# words that only say «an organisation»; a size («крупный»), a reach («федеральный») or a trade («дистрибьютор»)
# is a claim and must be in the job's own text
GENERIC = {"компа", "сеть", "сети", "групп", "холди", "предп", "орган", "фирма", "фирмы", "для", "под", "при", "без",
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
    return re.sub(r"[ \u00a0\u202f]", "", raw).replace(",", ".")


def _word(text: str, end: int, skip: int = 2) -> tuple[str, int]:
    """The unit right after a position, normalised («процентов» → «%», «рублей» → «₽», «человек» → «чело»)."""
    m = UNIT.match(text, end)
    if not m:
        return "", end
    word = m.group(1).lower().replace("ё", "е")
    if m.start(1) == end and word == "с":                 # «1С» of a Russian keyboard is «1C»
        word = "c"
    if skip and len(word) > 3 and word.endswith(("ых", "их")) and (noun := UNIT.match(text, m.end())) and noun.group(1)[0].isalpha():
        return _word(text, m.end(), skip - 1)             # «3 крупных проекта» are projects
    if word.rstrip(".") == "мес":
        return "меся", m.end()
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
        year = bool(YEAR_NUMBER.fullmatch(m.group()))
        if not year and (pair := RANGE.match(text, m.end())) and (second := NUMBER.match(text, pair.end())):
            unit, end = _word(text, second.end())
        before = text[max(0, m.start() - 12):m.start()]
        if year and unit not in YEARS_UNIT | MEASURED and (
                IN_YEAR.search(before) or TO_YEAR.match(text, m.end()) or (BY_YEAR.search(before) and PAST_VERB.match(text, m.end()))):
            unit = "год"                                  # «в 2020 запустил»: a year, not 2020 of something
        currency = _word(text, end)[0] if unit in SCALES else ""
        out.append(Claim(_number(m.group()), unit, currency if currency in CURRENCIES else "",
                         _direction(text, m.start())))
    return out


def _same_unit(claim: Claim, base: Claim) -> bool:
    """«в 2020 году» is the year of «2020 — запуск филиала», «1 год» is «1 года»; «2020 сделок» is no year."""
    if not claim.unit or claim.unit == base.unit:
        return True
    if YEAR_NUMBER.fullmatch(claim.number) and claim.unit in YEARS_UNIT | {"г", "гг"}:
        return base.unit in YEARS_UNIT | {"г", "гг", ""}
    return {claim.unit, base.unit} <= YEARS_UNIT


def supported(claim: Claim, base: str) -> bool:
    """The same number with the same unit and currency is in the base, and not with the opposite direction."""
    return any(b.number == claim.number and _same_unit(claim, b)
               and (not claim.currency or b.currency == claim.currency)
               and not (claim.direction and b.direction and claim.direction != b.direction)
               for b in claims(base))


def contains(text: str, needle: str) -> bool:
    """A word or phrase, case and ё aside, as whole words."""
    needle = _norm(needle)
    return bool(needle) and re.search(r"(?<![0-9a-zа-я])" + re.escape(needle) + r"(?![0-9a-zа-я])", _norm(text)) \
        is not None


def names_in(text: str, name: str) -> bool:
    """A name in any case form — «Алексей» also as «Алексея», «Примеров» as «Примерова», «Примеров-Образцов» as
    «Примерова-Образцова» — written as a name, with a capital: the word «примеров» in «университет примеров» is not
    the surname. Inside a name the letters may be of any case («МакПример», «ПРИМЕРОВ»)."""
    parts = NAME_PART.findall(name.replace("ё", "е").replace("Ё", "Е"))
    if not parts:
        return False
    if " " in name.strip() and contains(text, name):                # several words as they are, in any letters
        return True

    def capital(part: str) -> str:                      # «дер» of «ван дер Пример» is written small
        return "" if len(parts) > 1 and part[0].islower() else f"(?={re.escape(part[0].upper())})"
    if len(parts) == 1 and len(parts[0]) == 1:                      # «А.» is an initial, «Ю» a surname
        form = parts[0].upper() + (r"\." if "." in name else NO_ENDING)
    else:
        form = capital(parts[0]) + _name_form(parts[0])
    for part in parts[1:]:                              # «Анна-мария» is the name, «Ли на» is not «Ли На»
        form += rf"(?:{NAME_HYPHEN}|\s{{1,3}}{capital(part)})" + _name_form(part)
    return re.search(r"(?<![0-9A-Za-zА-Яа-я])" + form, text.replace("ё", "е").replace("Ё", "Е")) is not None


def name_parts(name: str) -> list[str]:
    """«Примеров-Образцов» → «Примеров», «Образцов»: one half of a double surname tells who the person is as well;
    «ранее», «фон», «оглы», written small beside them, do not."""
    return [part for part in NAME_PART.findall(name) if len(part) >= 3 and (part[0].isupper() or name.islower())]


def _name_form(word: str) -> str:
    """One word of a name (ё written as е) in its case forms, the letters of any case."""
    last = word[-1].lower()
    if len(word) > 5:
        stem, ending = word[:-1], ENDING
    elif last in "аяйь":
        stem, ending = word[:-1], SHORT_ENDING if len(word) > 3 else FULL_ENDING
    else:                                   # «Ли» does not change; «Пак» — «Пака», not «Пакет»
        stem, ending = word, CASE_ENDING if last in "бвгджзклмнпрстфхцчшщ" else NO_ENDING
    if not stem:
        return word + NO_ENDING
    if len(stem) == 1 and ending is FULL_ENDING:                    # in capitals «Ия» only as it is: «ИИ» is another word
        return f"(?:{stem.upper()}{ending}|{word.upper()}{NO_ENDING})"
    stems = [stem] + ([FLEETING[stem.lower()]] if stem.lower() in FLEETING else [])
    forms = f"(?:{'|'.join(map(re.escape, stems))}){ending}"
    if len(word) > 4 and (declined := ADJECTIVE.get(word[-2:].lower())):          # «Вымышленский» — «Вымышленского»
        forms += f"|{re.escape(word[:-2])}(?:{declined}){NO_ENDING}"
    return f"(?i:{forms})"


# the endings of a surname that is an adjective; not the other gender: «Польский язык» is not Ms «Польская»
_HIS, _HER = "ого|его|ому|ему|ым|им|ом|ем|ые|ие|ых|их|ыми|ими", "ой|ей|ою|ею|ую|юю|ые|ие|ых|их|ыми|ими"
ADJECTIVE = {"ий": _HIS, "ый": _HIS, "ой": _HIS, "ая": _HER, "яя": _HER}
NAME_PART = re.compile(r"[^\W_]+")
NAME_HYPHEN = r"\s{0,3}[\-\u2010-\u2015\u2212'\u2019\u02bc`]\s{0,3}"        # «О'Пример» too
ENDING = r"[A-Za-zА-Яа-я]{0,3}(?![0-9A-Za-zА-Яа-я])"     # a case ending, not another word: «Вектора», not «Векторизация»
FLEETING = {"лев": "Льв", "павел": "Павл"}               # «Льва», «Павлу»
NO_ENDING = r"(?![0-9A-Za-zА-Яа-я])"
FULL_ENDING = r"(?:а|я|е|и|ы|у|ю|ой|ей|ем|ом|ь|й|ью)" + NO_ENDING
SHORT_ENDING = r"(?:а|я|е|и|ы|у|ю|ой|ей|ем|ом|ь|й|ью)?" + NO_ENDING
CASE_ENDING = r"(?:а|у|е|ы|ом|ем|ым|ой|ых|ыми|ам|ами|ах)?" + NO_ENDING      # of a name on a consonant


def _word_stem(word: str) -> str:
    return word[:max(3, len(word) - 2)] if len(word) > 4 else word


def core_name(company: str) -> str:
    """«ООО «Рестософт-Пример»» → «Рестософт-Пример»: the part that names the employer."""
    name = re.sub(r"(?i)^\s*(ооо|оао|зао|пао|ао|ип|нко|ано|фгуп|муп|гуп|llc|ltd|inc|gmbh)\b\.?\s*", "", company)
    name = re.sub(r"(?i)[\s,]+(?:ооо|оао|зао|пао|ао|ип|нко|ано|фгуп|муп|гуп|llc|ltd|inc|gmbh)\.?\s*$", "", name)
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

MONTH_OF = {"мая": 5, "май": 5, **{m: n for n, m in enumerate(("янв", "фев", "мар", "апр"), 1)},
            **{m: n for n, m in enumerate(("июн", "июл", "авг", "сен", "окт", "ноя", "дек"), 6)}}
MONTHS_EN = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTH_OF |= {m: n for n, m in enumerate(MONTHS_EN, 1)}
# «Март 2019», «Mar 2019», «03.2019», «3/2019», «2019-03»
MONTH_YEAR = re.compile(r"(?i)(?:\b(" + "|".join((*MONTHS_RU, *MONTHS_EN)) + r")[a-zа-яё]*\.?\s+|"
                        r"\b(0?[1-9]|1[0-2])[./](?=(?:19|20)\d{2}))((?:19|20)\d{2})|"
                        r"\b((?:19|20)\d{2})[.-](0[1-9]|1[0-2])(?!\d)")
YEAR = re.compile(r"(?:19|20)\d{2}")
# a line that opens another place of work: a period, in the ways people write one
MONTH_WORD = r"(?:(?:" + "|".join((*MONTHS_RU, *MONTHS_EN)) + r")[a-zа-яё]*\.?\s+)"
NOW = r"(?<!\w)(?:н\.?\s?в|наст|сейчас|текущ|present|current|now)"        # not the «нв» of «январь»
JOB_LINE = re.compile(r"(?i)(?<!\d)(?:19|20)\d{2}(?:[.-](?:0[1-9]|1[0-2])(?!\d))?(?:\s*г(?:ода|\.)?(?!\w))?"
                      r"\s*(?:[-–—]|по(?=\s))\s*(?:[пд]о\s+)?(?:" + MONTH_WORD + r"|(?:\d{1,2}[./]){1,2})?"
                      r"(?:(?:19|20)\d{2}(?!\d)|" + NOW + ")")
IN_PROSE = re.compile(r"(?i)(?<!\w)(?:в|во|за|in|during)\s+(?:" + MONTH_WORD + r"|(?:\d{1,2}[./]){1,2})?$")         # «в 2019–2021 гг. внедрила» is no place of work
SHORT_LINE = 60
ABOVE_LINE, LINES_ABOVE = 100, 5     # a period, a post, a town: the lines a file puts between a period and a company
WORK_HEAD = re.compile(r"(?i)^\W*(?:опыт|карьер|мест[ао] работ|трудов|experience|employment|work)")
STUDY_HEAD = re.compile(r"(?i)^\W*(?:образован|обучение\W*$|курсы?(?!\w)|повышен|сертифик|education|courses)")
CEFR = re.compile(r"(?<![0-9a-zа-я])([abcавс])([12])(?![0-9a-zа-я])")       # of a normalised text; Cyrillic letters too
LEVEL_STEMS = {"родно", "свобо", "базов", "начал", "разго", "элеме", "средн", "продв", "nativ", "fluen", "basic",
               "inter", "advan", "eleme"}
# words that only name a line: a file may leave them out
NEUTRAL = NO_SIGNAL | {"курс", "курсы", "язык", "языки", "образ", "город", "год", "года", "лет", "форма", "урове", "знани"}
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
    return set(_dated(text))


def _dated(text: str) -> list[tuple[int, int]]:
    return [(int(m.group(4)), int(m.group(5))) if m.group(4) else
            (int(m.group(3)), MONTH_OF[m.group(1).lower()[:3]] if m.group(1) else int(m.group(2)))
            for m in MONTH_YEAR.finditer(text)]


def _period_errors(period: str, window: str) -> str:
    """Why a period of the draft does not fit the part of the file about that job ("" when it fits)."""
    years = [int(y) for y in YEAR.findall(period)]
    if not years:
        return "has no year: write the period as the file does"
    dated = _dated(period)
    if years != sorted(years) or dated != sorted(dated):
        return "goes backwards"
    if any(str(y) not in window for y in years):
        return "is not next to the company in the file"
    wanted = _months(period)
    if wanted and not wanted <= _months(window):
        return "names months the file does not give for this job"
    return ""


def _periods(text: str, start: int = 0, end: int | None = None):
    """The periods of a text, without those a sentence speaks of."""
    for m in JOB_LINE.finditer(text, start, len(text) if end is None else end):
        if not IN_PROSE.search(text[text.rfind("\n", 0, m.start()) + 1:m.start()]):
            yield m


def _above(whole: str, start: int, floor: int) -> int | None:
    """Where the period of a job begins when the file gives it above the company («01.2018 – 05.2024 / Руководитель /
    ООО …»): the start of its line, up to LINES_ABOVE lines up and never past `floor`; None when it is not there."""
    begin = company_line = whole.rfind("\n", 0, start) + 1
    lines = 0
    while begin > 0 and lines < LINES_ABOVE:
        previous = whole.rfind("\n", 0, begin - 1) + 1
        line = whole[previous:begin].strip()
        if previous <= floor or len(line) > ABOVE_LINE:
            return None
        begin, lines = previous, lines + bool(line)
        if any(_periods(whole, begin, company_line)):
            return begin
    return None


def _windows(whole: str, company: str, points: list[int], own: list[str] = (), above_company: bool = False) \
        -> list[tuple[str, str]]:
    """(the short line above, the part) of the file: the part of the file about each mention of the company: from its line (and a short line above — a period,
    a title) to the line of the next company the draft names, or of the next period of years that is not this
    job's own (`own`: its years — «Компания / Должность / 2019 — 2022» is one job). above_company: read the file as
    one that gives the period above the company, so the next period always opens the next job."""
    out = []
    for start, stop in _spans(whole, company):
        prev = max((p for p in points if p < start), default=-1)
        begin = whole.rfind("\n", 0, start) + 1
        above = whole.rfind("\n", 0, max(begin - 1, 0)) + 1
        if above_company:
            found = _above(whole, start, prev)
            begin = begin if found is None else found
        elif begin and above > prev and len(whole[above:begin].strip()) <= SHORT_LINE:
            begin = above
        line_end = whole.find("\n", stop)                  # the end of the line the name ends on
        line_end = len(whole) if line_end < 0 else line_end
        nxt = next((p for p in points if p > start), None)
        end = whole.rfind("\n", start, nxt) + 1 if nxt is not None else len(whole)
        end = end or len(whole)
        for m in _periods(whole, line_end, end):           # another period opens another job
            stop_line = whole.find("\n", m.start())
            line = whole[whole.rfind("\n", 0, m.start()) + 1:stop_line if stop_line >= 0 else len(whole)]
            if above_company:                                   # it opens the next job, above its company
                end = whole.rfind("\n", 0, m.start()) + 1
                break
            if own and m.start() - line_end < 200 and all(y in line for y in own):
                continue                                            # this job's own period, under its title
            if whole.rfind("\n", 0, m.start()) + 1 > line_end:
                end = whole.rfind("\n", 0, m.start()) + 1
                below_title = whole.rfind("\n", 0, max(end - 1, 0)) + 1
                if below_title > line_end and len(whole[below_title:end].strip()) <= SHORT_LINE:
                    end = below_title                               # its title line above belongs to it
                break
        over = whole.rfind("\n", 0, max(begin - 1, 0)) + 1
        over = whole[over:begin].strip() if begin and over > prev else ""      # «Должность / 01.2018 – 05.2024 / ООО …»
        out.append((over if len(over) <= SHORT_LINE else "", whole[begin:max(end, line_end)]))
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
    errors += _from_file(draft, whole)
    # A file gives the period below its company or above it; the jobs of the draft must fit one of the two readings.
    errors += min((_job_errors(draft, whole, level, above) for above in (False, True)), key=len)
    left = _left_out(draft, whole)
    if left:
        draft.warnings.append("the file has periods no job of this version has: " + "; ".join(left)
                              + " — a place of work may be left out: ask the human")
    return errors


def _job_errors(draft: Draft, whole: str, level: str, above_company: bool) -> list[str]:
    errors = []
    points = sorted({p for dj in draft.jobs for p, _ in _spans(whole, dj.company)})
    for n, dj in enumerate(draft.jobs, 1):
        windows = _windows(whole, dj.company, points, YEAR.findall(dj.period), above_company)
        if not windows:
            errors.append(f"jobs[{n}]: the company «{dj.company}» is not in the file")
            continue
        why = [_period_errors(dj.period, w) for _, w in windows]
        overs, fits = zip(*[w for w, e in zip(windows, why) if not e]) if not all(why) else ((), ())
        if not fits:
            errors.append(f"jobs[{n}]: the period «{dj.period}» {why[0]}")
            continue
        missing = [c for b in _bullets(dj) for c in claims(b) if not any(supported(c, w) for w in fits)]
        errors += [f"jobs[{n}]: «{c}» is not in the part of the file about «{dj.company}»" for c in missing]
        if dj.title and not any(grounding.locate(w, dj.title) or _pattern(dj.title).search(w) for w in overs + fits):
            errors.append(f"jobs[{n}]: the position «{dj.title}» is not in the part of the file about "
                          f"«{dj.company}»: write it as the file does")
        if level == "L3":
            errors += _generalized(dj.generalized, fits[0], [dj.company], f"jobs[{n}]")
    return errors


def _span(period: str) -> tuple:
    return (*YEAR.findall(period), bool(re.search("(?i)" + NOW, period)))


def _left_out(draft: Draft, whole: str) -> list[str]:
    """The periods of the file's work, not of its studies, that no job of the draft has."""
    given, left = {_span(dj.period) for dj in draft.jobs}, []
    headings, start = [], 0                                     # (where the heading ends, does a study follow it)
    for line in whole.split("\n"):
        if len(line) <= SHORT_LINE and (WORK_HEAD.search(line) or STUDY_HEAD.search(line)):
            headings.append((start, start + len(line), not WORK_HEAD.search(line)))
        start += len(line) + 1
    study, stop = False, -1
    for m in _periods(whole):
        while headings and headings[0][0] <= m.start():
            _, stop, study = headings.pop(0)
        if not study and m.start() > stop and _span(m.group()) not in given:      # not in «Опыт работы (2014 — н.в.)»
            left.append(" ".join(m.group().split()))
    return list(dict.fromkeys(left))


def _plain(text: str) -> str:
    """Normalised, the levels of a language in Latin letters («В2» of a Russian keyboard is «b2»)."""
    return CEFR.sub(lambda m: m.group(1).translate(str.maketrans("авс", "abc")) + m.group(2), _norm(text))


def _starts(word: str, words) -> bool:
    """Is the word in one of its forms among `words`? By the first five letters; a short one («Пермь» — «в Перми»)
    by all but the last."""
    if len(word) > 5:
        return any(w.startswith(word[:5]) for w in words)
    return any(w.startswith(word[:max(2, len(word) - 1)]) and abs(len(w) - len(word)) <= 2 for w in words)


def _absent(line: str, words: set[str]) -> list[str]:
    """The words of a line that a file's words do not have; a number, a level and an abbreviation («ПУ», «HR») are
    there as they are."""
    out = []
    for raw in WORD.findall(line):
        word = _plain(raw)
        exact = any(ch.isdigit() for ch in word) or (raw.isupper() and len(raw) in (2, 3))
        if word[:5] in NEUTRAL or (len(word) < 3 and not exact):
            continue
        if word not in words if exact else not _starts(word, words):
            out.append(raw)
    return out


def _from_file(draft: Draft, whole: str) -> list[str]:
    """The lines about the person that a file's draft takes from the model hold only what the file says: its words in
    any form, its age, and a level of a language on the file's own line about that language."""
    text = whole + "\n" + re.sub(r"(?<=\w)-[ \t]*\n\s*(?=\w)", "", whole)      # a PDF breaks «Екате-\nринбург»
    words = set(WORD.findall(_plain(text)))
    errors = []
    absent = [w for w in re.findall(r"[^\W\d_]+", draft.name) if not (contains(text, w) or names_in(text, w))]
    if absent:
        errors.append(f"name: «{' '.join(absent)}» is not in the file: write the name as the file does")
    ages = {m.group(1) for m in AGE.finditer(whole)}
    if any(m.group(1) not in ages for m in AGE.finditer(draft.meta)):
        errors.append("meta: the file does not give this age: leave it out")
    lines = [("role", draft.role), ("meta", HEADER_AGE.sub("", draft.meta))]
    lines += [(key, x) for key in ("education", "courses", "languages") for x in getattr(draft, key)]
    for key, line in lines:
        absent = _absent(line, words)
        if absent:
            errors.append(f"{key}: «{line}» says what the file does not ({', '.join(absent)}): write it as the file does, "
                          "or leave it out")
        elif key == "languages" and not _levels_fit(line, text):
            errors.append(f"languages: «{line}»: the file's line about this language gives another level or none")
    return errors


def _levels(words: list[str]) -> list[str]:
    return [w[:5] for w in words if w[:5] in LEVEL_STEMS or CEFR.fullmatch(w)]


def _levels_fit(line: str, text: str) -> bool:
    places = []                               # what the file says in one breath: a line up to a comma
    lines = [x for x in text.split("\n") if x.strip()]
    for this, following in zip(lines, [*lines[1:], ""]):
        parts = _parts(this)
        places += parts
        if not _levels(parts[-1]):            # a table: the level is on the next line
            places.append(parts[-1] + WORD.findall(_plain(re.split(r"[,;•|]", following)[0])))
    for words in _parts(line):
        if any(not any(level in _levels(place) and all(_starts(n, place) for n in _named(words)) for place in places)
               for level in _levels(words)):
            return False
    return True


def _named(words: list[str]) -> list[str]:
    """The words of a line that name the language, not its level."""
    return [w for w in words if len(w) >= 3 and w[:5] not in LEVEL_STEMS | NEUTRAL]


def _parts(line: str) -> list[list[str]]:
    """The words of a line, one list for each language: what follows a comma without naming another language («English
    (fluent, C1)») belongs to the one before it."""
    out: list[list[str]] = []
    for part in re.split(r"[,;•|]", line):
        words = WORD.findall(_plain(part))
        if out and not _named(words):
            out[-1] += words
        else:
            out.append(words)
    return out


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

def _employer_patterns(company: str) -> list[re.Pattern]:
    """How an employer's name may stand in a text (ё written as е)."""
    def even(s: str) -> str:
        return s.replace("ё", "е").replace("Ё", "Е")
    core, before = even(core_name(company)), r"(?<![0-9A-Za-zА-Яа-я])"
    out = []
    if company.strip():                                                 # as written, in any case
        out.append(re.compile(before + r"\s+".join(re.escape(w) for w in even(company).split()) + NO_ENDING, re.I))
    if len(core) >= 3:                                                  # the name as written (or in capitals)
        out += [re.compile(before + re.escape(c) + NO_ENDING) for c in (core, core.upper())]
    words = core.split()
    if not words or (len(words) == 1 and len(core) < 4):
        return out
    stems = [w[:-1] if len(w) > 5 else w for w in words] if len(words) == 1 else [_word_stem(w) for w in words]

    def pattern(parts: list[str]) -> str:
        if len(parts) == 1:                                      # «Рестософт-Приме» → «…-Примера»
            return re.escape(parts[0]) + r"(?!(?i:н(?:ый|ая|ое|ые|ой|ую|ых|ым))(?!\w))" + ENDING     # not «Системный»
        return r"\s+".join(re.escape(p) + r"[A-Za-zА-Яа-я]{0,4}" for p in parts) + NO_ENDING
    return out + [re.compile(before + pattern(p)) for p in (stems, [s.upper() for s in stems])]


def employer_in(text: str, company: str) -> bool:
    """An employer's name in any case form, written as a name: «Тестоград» also as «Тестограда», «Новый Вектор» as
    «Нового Вектора»; not «Векторизация» (another word) or «вектор» in lower case."""
    body = text.replace("ё", "е").replace("Ё", "Е")
    return any(p.search(body) for p in _employer_patterns(company))


_LEGAL_FORM = r"(?<!\w)(?:ооо|оао|зао|пао|ао|ип|нко|ано|фгуп|муп|гуп|llc|ltd|inc|gmbh)(?!\w)\.?"
_EMPTY = re.compile(rf"(?i)(?:{_LEGAL_FORM}\s*)?[«\"“„(]\s*[»\"”“)]")
_HANGING = re.compile(rf"(?i)(?:[\s,;:·|/–—-]+|(?<!\w)(?:в|во|на|at|компани[ияюей]+)|{_LEGAL_FORM})$")


def without_employers(text: str, companies) -> str:
    """A line the program takes from the resume («Директор магазина Тестоград») without the employers' names; "" when
    it held nothing else. The model does not write such a line, so it cannot take the name out itself."""
    out = text
    for company in companies:
        for p in _employer_patterns(company):
            while m := p.search(out.replace("ё", "е").replace("Ё", "Е")):
                out = out[:m.start()] + " " + out[m.end():]
    if out == text:
        return text
    out = re.sub(r"\s[-–—](?=\w)", " ", out)                                  # «Фиктоград-Юг»
    out = re.sub(r"\s+(?=[,.;:)])", "", " ".join(_EMPTY.sub(" ", out).split())).lstrip(" ,;:·|/–—-")
    while (shorter := _HANGING.sub("", out)) != out:
        out = shorter
    return out


def _hidden(text: str, item: str) -> bool:
    """A word the human said to hide: a company as a name (any case form), a person word by word («Анна» of
    «Анна Вымышленная» too)."""
    if contains(text, item):
        return True
    if core_name(item) != item.strip() or re.search(r"[«»\"“”„]", item):
        return employer_in(text, item)
    words = item.split()
    if len(words) > 1:                          # a person: a half of the surname too; «Альфа-Банк» alone is not «Банк»
        words += name_parts(item)
    return any(names_in(text, word) for word in words if len(word) >= 3)


def _without_header(text: str, source: CvSource) -> str:
    """The text without the program's own line of the city and the conditions: Vladimir of the city of Vladimir."""
    if not source.structured or not source.meta:
        return text
    return re.sub(r"\s+".join(re.escape(w) for w in " · ".join(source.meta).split()), " ", text, count=1)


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
        body = _without_header(text, source)
        if any(names_in(body, x) for name in source.names for x in (name, *name_parts(name))):
            problems.append(f"the candidate's name must be hidden at {level}")
    if level == "L3":
        companies = [job.company for job in source.jobs] if source.structured else list(employers)
        for company in companies:
            if company and employer_in(text, company):
                problems.append(f"the employer «{core_name(company)}» must be generalised at L3")
    return problems
