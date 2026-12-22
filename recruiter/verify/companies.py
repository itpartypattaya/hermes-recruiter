"""The employers of a resume in the Russian register of companies (DaData, with the user's own key).

For each place of work the register says whether a legal entity of that name existed during the period. What
the result may claim is limited to what was checked:
- «даты совместимы» / «частично» / «не существовала в период» — one legal entity, and how its registration and
  liquidation dates overlap the period of the job;
- «расхождение» only when the entity is tied to the job for sure — by an INN or OGRN the human gave — and it did
  not exist at all during the period; one match by name is never a verdict, only a card to compare;
- «неоднозначно» — several legal entities of that name (branches of one entity are merged by OGRN): a list of up
  to five, no verdict;
- «не найдено» — no match by name: ask for the INN or OGRN; a renamed company is found by its INN only;
- the dates are compared as exactly as the period is written: a month or a year, not a day;
- «нужен ИНН» — an individual entrepreneur is looked up by INN/OGRNIP only, never by a person's name;
- «не проверялось» (no DaData key) and «проверка недоступна» (a limit, an error of the service) are not results.
Only the company's name and the INN/OGRN go to DaData — never the candidate's name. The current director the
register names is shown for reference: the register knows only the current one. The FNS extract stays the
source of truth (egrul.nalog.ru).
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from recruiter.assess.source import _clean, _name
from recruiter.cv import contacts as C

SUGGEST = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/party"
FIND = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party"
FNS = "https://egrul.nalog.ru/"
TIMEOUT_S = 10
MAX_JOBS = 12
SHOW = 5
_FORM = (r"(?:ооо|оао|зао|пао|ао|нко|ано|фгуп|муп|гуп|общество с ограниченной ответственностью|"
         r"акционерное общество)")
LEGAL = re.compile(rf"(?i)^\s*{_FORM}\b\.?\s*")
LEGAL_LAST = re.compile(rf"(?i)[\s,]+{_FORM}\.?\s*$")          # «Ромашка, ООО»
PERSONAL = re.compile(r"(?i)^\s*(?:и\.?\s*п\.?|индивидуальный предприниматель)(?:\b|\s|$)")
# a name of a person, not of a company: «Иван Примеров», «Примерова Анна Петровна», «самозанятый»; such a line is
# never sent to DaData — it may carry the candidate's own name
PERSON_WORDS = re.compile(r"(?i)самозанят|фриланс|частн\w+\s+практик|по\s+найму\s+у\s+физ")
SURNAME = re.compile(r"(?:ов|ова|ев|ева|ёв|ин|ина|ын|ына|ский|ская|цкий|цкая|ко|ук|юк|ич|ых|их)$")
ID = re.compile(r"\d{10}|\d{12}|\d{13}|\d{15}")
MAX_QUERY = 100
STATUSES = {
    "compatible": "юрлицо с таким названием найдено, даты совместимы",
    "partial": "юрлицо найдено, существовало только часть периода",
    "outside": "по названию найдено одно юрлицо, в заявленный период его не было — сверьте ИНН",
    "elsewhere": "по названию найдено одно юрлицо, но в другом регионе — сверьте ИНН",
    "liquidated_undated": "юрлицо ликвидировано, дата ликвидации в реестре не указана — сверьте по выписке",
    "mismatch": "расхождение: юрлицо с этим ИНН/ОГРН не существовало в заявленный период",
    "ambiguous": "неоднозначно: несколько юрлиц с таким названием",
    "not_found": "по этому названию совпадений нет — уточните ИНН или ОГРН",
    "needs_id": "по названию не ищем (ИП или похоже на имя человека) — нужен ИНН или ОГРН",
    "not_checked": "не проверялось: нет ключа DaData",
    "over_limit": f"не проверялось: за один раз проверяются {MAX_JOBS} последних мест работы",
    "unavailable": "проверка недоступна (лимит или ошибка сервиса)",
}
CLAIM = ("Справка по реестру, а не вывод о кандидате: компании переименовываются, работают через другие юрлица и "
         "филиалы. Источник истины — выписка ФНС (egrul.nalog.ru).")


class VerifyError(ValueError):
    """The check cannot run as asked; the text says what to do."""


class Unavailable(RuntimeError):
    """DaData did not answer usefully (a limit, an error, a broken answer)."""


@dataclass(frozen=True)
class Job:
    company: str
    start: str = ""        # YYYY-MM-DD
    end: str = ""          # YYYY-MM-DD, "" while it lasts
    area: str = ""
    identifier: str = ""   # INN or OGRN the human gave
    hh_link: str = ""      # the employer's page on hh, from the resume
    start_last: str = ""   # the last day the start may mean («05.2018» — 31.05.2018), "" — start itself
    end_first: str = ""    # the first day the end may mean («05.2018» — 01.05.2018), "" — end itself


def core(name: str) -> str:
    """A company's name without quotes and the legal form, wherever the form stands."""
    bare = LEGAL_LAST.sub("", LEGAL.sub("", name or ""))          # «Ромашка АО» in quotes is a name of its own
    bare = LEGAL.sub("", re.sub(r"[«»\"'“”„]", "", bare))
    return " ".join(bare.split()).strip(" ,").lower().replace("ё", "е")


def _cores(company: str) -> set[str]:
    """The names a job's company may have in the register: as written and without a note in brackets, which is not
    sent to DaData either («Ромашка (Москва)»)."""
    return {core(company), core(_no_brackets(company))} - {""}


def _no_brackets(name: str) -> str:
    return re.sub(r"\([^)]*\)", " ", name or "")


def query(company: str, candidate_names: tuple[str, ...] = ()) -> str | None:
    """What may be sent to DaData as a company name, or None when it may hold a person's name: two capitalised
    words in a row, one with a surname's ending («Иван Примеров»), anywhere outside quotes — after a company's name
    too. An unquoted company name that reads like that («ООО Саратов Трейд») needs the INN: a safe miss."""
    name = " ".join(_no_brackets(company).split())[:MAX_QUERY]
    if not name or PERSONAL.match(name) or PERSON_WORDS.search(company or ""):
        return None
    low_name = name.lower().replace("ё", "е")
    for part in candidate_names:
        p = part.strip().lower().replace("ё", "е")
        if len(p) >= 3 and re.search(r"(?<![^\W\d_])" + re.escape(p) + r"(?![^\W\d_])", low_name):
            return None
    words = re.findall(r"[^\W\d_]+", re.sub(r"«[^»]*»|\"[^\"]*\"|[“„][^”“]*[”“]", " ", name))
    has_legal = bool(LEGAL.match(name))
    for pair in zip(words, words[1:]):
        title_pair = all(w[:1].isupper() and w[1:].islower() for w in pair)
        uniform_pair = not has_legal and len(words) <= 3 and (all(w.isupper() for w in pair)
                                                              or all(w.islower() for w in pair))
        if (title_pair or uniform_pair) and any(SURNAME.search(w.lower()) for w in pair):
            return None
    return name


def _day(ms) -> str:
    if not isinstance(ms, (int, float)) or isinstance(ms, bool):
        return ""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def _text(value, *keys) -> str:
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return str(value) if isinstance(value, (str, int)) and str(value).strip() else ""


def entity(item: dict) -> dict:
    data = item.get("data") if isinstance(item, dict) and isinstance(item.get("data"), dict) else {}
    return {"name": _text(data, "name", "short_with_opf") or _text(item, "value"), "inn": _text(data, "inn"),
            "ogrn": _text(data, "ogrn"), "branch": data.get("branch_type") == "BRANCH",
            "status": _text(data, "state", "status"), "registered": _day((data.get("state") or {}).get("registration_date")
                                                                         if isinstance(data.get("state"), dict) else None),
            "liquidated": _day((data.get("state") or {}).get("liquidation_date")
                               if isinstance(data.get("state"), dict) else None),
            "region": _text(data, "address", "data", "region_with_type"),
            "city": _text(data, "address", "data", "city"),
            "director": _text(data, "management", "name")}


def merged(items: list[dict]) -> list[dict]:
    """One row per legal entity: branches go under their head (the same OGRN)."""
    by_ogrn: dict[str, dict] = {}
    for e in items:
        key = e["ogrn"] or e["inn"] or e["name"]
        if key not in by_ogrn or (by_ogrn[key]["branch"] and not e["branch"]):
            by_ogrn[key] = e
    return list(by_ogrn.values())


def overlap(e: dict, job: Job) -> str:
    """compatible | partial | outside | liquidated_undated: the entity's life against the job, as exactly as the
    period is written: a company registered on 10.05.2018 fits a job «05.2018 — 12.2020»."""
    if e["status"] == "LIQUIDATED" and not e["liquidated"]:
        return "liquidated_undated"
    born, died = e["registered"] or "0000-00-00", e["liquidated"] or "9999-99-99"
    start, end = job.start or "0000-00-00", job.end or "9999-99-99"
    if died < start or born > end:
        return "outside"
    return "compatible" if born <= (job.start_last or start) and died >= (job.end_first or end) else "partial"


# the regions named after their main city; by letters alone «Кировск» and «Орлов» look like such cities too
_NAMED_AFTER = dict(pair.split(":") for pair in """
архангельск:архангельская астрахань:астраханская белгород:белгородская брянск:брянская владимир:владимирская
волгоград:волгоградская вологда:вологодская воронеж:воронежская запорожье:запорожская иваново:ивановская
иркутск:иркутская калининград:калининградская калуга:калужская кемерово:кемеровская киров:кировская
кострома:костромская краснодар:краснодарский красноярск:красноярский курган:курганская курск:курская
липецк:липецкая магадан:магаданская москва:московская мурманск:мурманская новосибирск:новосибирская омск:омская
орел:орловская оренбург:оренбургская пенза:пензенская пермь:пермский псков:псковская ростов:ростовская
ростов-на-дону:ростовская рязань:рязанская самара:самарская саратов:саратовская смоленск:смоленская
ставрополь:ставропольский тамбов:тамбовская тверь:тверская томск:томская тула:тульская тюмень:тюменская
ульяновск:ульяновская хабаровск:хабаровский херсон:херсонская челябинск:челябинская ярославль:ярославская
донецк:донецкая луганск:луганская новгород:новгородская""".split())
_NAMED_AFTER |= {"нижний новгород": "нижегородская", "великий новгород": "новгородская"}
_REGION_WORD = re.compile(r"(?<!\w)(?:область|обл|край|республика|респ)(?!\w)\.?")


def _same_place(e: dict, area: str) -> bool:
    """The job's city is the entity's city or a whole word of its region, or the region is named after it
    («Киров» — «Кировская обл»); «Кировск» is another city. The job's place may be a region itself. A card without
    a place does not contradict."""
    area, city, region = (" ".join(_REGION_WORD.sub(" ", s.lower().replace("ё", "е")).split())
                          for s in (area, e["city"], e["region"]))
    if not area or not (city or region):
        return True
    whole = re.compile(rf"(?<!\w){re.escape(area)}(?!\w)")
    return bool(whole.search(city) or whole.search(region) or _NAMED_AFTER.get(area, " ") in region.split())


def judge(job: Job, found: list[dict], by_id: str = "") -> dict:
    """The status of one job from the entities DaData gave (already merged). by_id: the INN/OGRN asked for."""
    if by_id:
        same = [e for e in found if by_id in (e["inn"], e["ogrn"])]
        if not same:
            return {"status": "not_found"}
        fit = overlap(same[0], job)
        return {"status": "mismatch" if fit == "outside" else fit, "entity": same[0]}
    wanted = _cores(job.company)
    same = [e for e in found if core(e["name"]) in wanted]
    if not same:
        return {"status": "not_found"}
    if len(same) > 1:
        return {"status": "ambiguous", "candidates": same[:5], "more": max(0, len(same) - 5)}
    if not _same_place(same[0], job.area):
        return {"status": "elsewhere", "entity": same[0]}
    return {"status": overlap(same[0], job), "entity": same[0]}


def _row(job: Job) -> dict:
    return {"company": job.company, "period": f"{job.start or '?'} — {job.end or 'по наст. время'}",
            "hh_link": job.hh_link}


async def check(jobs: list[Job], ask, candidate_names: tuple[str, ...] = ()) -> list[dict]:
    """ask(url, body) → parsed JSON of DaData, or None without a key. One request per job."""
    if len(jobs) > MAX_JOBS:
        raise VerifyError(f"at most {MAX_JOBS} places of work per check")
    out = []
    for job in jobs:
        row = _row(job)
        identifier = re.sub(r"\D", "", job.identifier or "")
        if job.identifier and not ID.fullmatch(identifier):
            raise VerifyError(f"«{job.identifier}» is not an INN (10 or 12 digits) or an OGRN (13 or 15)")
        name = None if identifier else query(job.company, candidate_names)
        if not identifier and name is None:
            row.update(status="needs_id")
            out.append(row)
            continue
        try:
            answer = await ask(FIND if identifier else SUGGEST,
                               {"query": identifier or name, "count": 5 if identifier else 10})
        except Unavailable:
            row.update(status="unavailable")
            out.append(row)
            continue
        if answer is None:
            row.update(status="not_checked")
            out.append(row)
            continue
        items = answer.get("suggestions") if isinstance(answer, dict) else None
        if not isinstance(items, list):
            row.update(status="unavailable")
            out.append(row)
            continue
        row.update(judge(job, merged([entity(i) for i in items if isinstance(i, dict)]), identifier))
        out.append(row)
    return out


def report(rows: list[dict]) -> str:
    lines = ["# Проверка работодателей по реестру", "", "| Место работы | Период | Результат |", "|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['company']} | {r['period']} | {STATUSES[r['status']]} |")
    for r in rows:
        e = r.get("entity")
        if e:
            life = f"зарегистрировано {e['registered'] or '?'}" + (f", ликвидировано {e['liquidated']}" if e["liquidated"]
                                                                  else "")
            director = f"; руководитель по реестру сейчас: {e['director']}" if e["director"] else ""
            lines.append(f"- {r['company']}: {e['name']}, ИНН {e['inn']}, {e['region'] or 'регион не указан'}, "
                         f"{life}{director}.")
        for c in r.get("candidates") or []:
            lines.append(f"- {r['company']} — вариант: {c['name']}, ИНН {c['inn']}, {c['region'] or '—'}, "
                         f"зарегистрировано {c['registered'] or '?'}"
                         + (f", ликвидировано {c['liquidated']}" if c["liquidated"] else ""))
        if r.get("more"):
            lines.append(f"- {r['company']}: и ещё {r['more']} с таким названием")
        if r.get("hh_link"):
            lines.append(f"- {r['company']}: профиль работодателя на hh — {r['hh_link']}")
    lines += ["", CLAIM]
    return "\n".join(lines) + "\n"


def dadata(key: str):
    """ask() for check(): POST to DaData with the user's key; None without a key."""
    async def ask(url: str, body: dict):
        if not key:
            return None
        import aiohttp
        headers = {"Authorization": f"Token {key}", "Content-Type": "application/json", "Accept": "application/json"}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)) as session:
                async with session.post(url, json=body, headers=headers, allow_redirects=False) as resp:
                    if resp.status != 200:
                        raise Unavailable(f"DaData answered {resp.status}")
                    return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise Unavailable(type(exc).__name__) from None
    return ask


def jobs_from_hh(resume: dict) -> list[Job]:
    out = []
    for job in resume.get("experience") or []:
        if not isinstance(job, dict) or not job.get("company"):
            continue
        employer = job.get("employer") if isinstance(job.get("employer"), dict) else {}
        start, end = _clean(job.get("start"))[:7], _clean(job.get("end"))[:7]   # hh: a month, not a day
        company = C.redact_personal(_clean(job["company"]), "")[0].strip()    # a phone typed into the name goes nowhere
        out.append(Job(company, f"{start}-01" if start else "", _month_end(end) if end else "",
                       _name(job.get("area")), "", _clean(employer.get("alternate_url")),
                       _month_end(start) if start else "", f"{end}-01" if end else ""))
    return out


async def _check_latest(jobs: list[Job], ask, candidate_names: tuple[str, ...]) -> list[dict]:
    """Every job of a resume in its order: the latest MAX_JOBS checked, the earlier ones named as not checked —
    opening the resume may have cost a view, so a long one is not refused."""
    latest = sorted(range(len(jobs)), key=lambda i: (jobs[i].end or "9999", jobs[i].start), reverse=True)[:MAX_JOBS]
    checked = iter(await check([jobs[i] for i in sorted(latest)], ask, candidate_names))
    return [next(checked) if i in latest else {**_row(job), "status": "over_limit"} for i, job in enumerate(jobs)]


async def verify(client, key: str, resume_id: str | None = None, jobs: list | None = None, ask=None) -> dict:
    """The employers of an hh resume (resume_id) or of the places of work the human listed (jobs)."""
    if bool(resume_id) == bool(jobs):
        raise VerifyError("give resume_id (an hh resume) or jobs (the places of work the human confirmed) — one of them")
    candidate_names: tuple[str, ...] = ()
    if resume_id:
        if client is None:
            raise VerifyError("hh is not connected: list the places of work as jobs")
        from recruiter.boards.hh import client as hh
        resume = await client.resume(hh.seg(resume_id))
        candidate_names = tuple(str(resume.get(k) or "").strip() for k in ("first_name", "last_name")
                                if str(resume.get(k) or "").strip())
        found = jobs_from_hh(resume)
    else:
        found = jobs_from_list(jobs)
    rows = await _check_latest(found, ask or dadata(key), candidate_names) if resume_id else \
        await check(found, ask or dadata(key), candidate_names=candidate_names)
    return {"jobs": rows, "report": report(rows),
            "next": "Show the human the report as it is: it is a reference from the register, not a verdict on the "
                    "candidate." + ("" if key else " Without RECRUITER_DADATA_KEY nothing was checked.")}


# one date of a period: «03.2018», «3/2018», «2018-03», «2018»
DATE = re.compile(r"(?<!\d)(?:(\d{1,2})[./](\d{4})|(\d{4})-(\d{1,2})(?!\d)|(\d{4}))(?!\d)")
NOW = re.compile(r"(?i)н\.?\s?в\.?|наст|сейчас|текущ|present|now")


def _bounds(text: str, item: str) -> tuple[str, str]:
    """(first day, last day) of each date of a period, in order; a month out of 1–12 or a year out of 1950–2100
    is refused."""
    out = []
    for m in DATE.finditer(text):
        month, year = (m.group(1), m.group(2)) if m.group(2) else (m.group(4), m.group(3)) if m.group(3) else (None, m.group(5))
        year = int(year)
        if not 1950 <= year <= 2100 or (month is not None and not 1 <= int(month) <= 12):
            raise VerifyError(f"the period of «{item}» has a date that does not exist: {m.group(0)}")
        out.append((f"{year}-{int(month):02d}-01", _month_end(f"{year}-{int(month):02d}")) if month else
                   (f"{year}-01-01", f"{year}-12-31"))
    return out


def _month_end(month: str) -> str:
    """«2024-02» → «2024-02-29»: the last day of the month."""
    year, m = (int(x) for x in month.split("-"))
    return f"{month}-{calendar.monthrange(year, m)[1]:02d}"


def jobs_from_list(items: list) -> list[Job]:
    """Places of work the human confirmed: [{"company", "period": "03.2018 — 05.2024" | "2024-06 — 2024-08" |
    "2019 — по н.в." | "2024", "inn"?, "city"?}]; the city is checked against the register as an hh area is."""
    if not isinstance(items, list) or not items:
        raise VerifyError("jobs: a list of {company, period, inn?} the human confirmed")
    out = []
    for item in items:
        if not isinstance(item, dict) or not str(item.get("company") or "").strip():
            raise VerifyError("every job needs company")
        company, period = str(item["company"]).strip(), str(item.get("period") or "")
        dates = _bounds(period, company)
        if not dates or len(dates) > 2:
            raise VerifyError(f"the period of «{company}» needs one or two dates with a year")
        start = dates[0][0]
        end_first, end = dates[1] if len(dates) == 2 else ("", "") if NOW.search(period) else dates[0]
        if end and end < start:
            raise VerifyError(f"the period of «{company}» goes backwards")
        out.append(Job(company, start, end, str(item.get("city") or "").strip(),
                       str(item.get("inn") or item.get("ogrn") or ""), "", dates[0][1], end_first))
    return out
