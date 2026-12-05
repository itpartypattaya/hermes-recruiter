"""A snapshot of the market for a role: similar vacancies on hh.ru and on «Работа России», and their pay ranges.

The numbers are computed here, not by a model: the share of listings with pay, the medians and quartiles of the
lower and upper bounds, the employers that post most. Only monthly pay in roubles counts; hh's «до вычета» and
«на руки» are separate rows, never one median (hh marks it, «Работа России» does not — its numbers are taken as given). A listing is an
offer, not a wage: the result says so. Nothing personal is read: «Работа России» gives contact persons of employers,
and they are dropped here.

hh: GET /vacancies (the public search, with the user's token like any hh call); «Работа России»: the open API of
opendata.trudvsem.ru (no key). Both are read a few pages at most.
"""
from __future__ import annotations

import statistics
from collections import Counter
from urllib.parse import quote

from recruiter.boards.hh import client as hh
from recruiter.cv import contacts as C

HH_PAGES, HH_PER_PAGE = 2, 100
TRUDVSEM = "https://opendata.trudvsem.ru/api/v1/vacancies"
TV_PAGES, TV_LIMIT = 2, 100
TIMEOUT_S = 20
TOP_EMPLOYERS = 5
EXAMPLES = 10
CLAIM = ("Вилки — из объявлений о вакансиях, а не из фактических зарплат; объявления без суммы не учтены. "
         "Цифры посчитала программа.")


class MarketError(RuntimeError):
    """A source could not be read; the text says which and why."""


def _rub(value) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def _name(value) -> str:
    """A name from a field hh or «Работа России» gives as an object {name} or, sometimes, as a plain string."""
    value = value.get("name") if isinstance(value, dict) else value
    return str(value).strip() if isinstance(value, (str, int)) else ""


def _clean(title: str) -> str:
    """A listing's title without any contact an employer put into it."""
    return " ".join(C.redact(str(title or ""))[0].replace(C.MARKER, "").split())


def from_hh(item: dict) -> dict:
    pay = item.get("salary_range") or item.get("salary")
    pay = pay if isinstance(pay, dict) else {}
    mode = _name(pay.get("mode")) if isinstance(pay.get("mode"), str) else str((pay.get("mode") or {}).get("id") or "")
    monthly_rub = pay.get("currency") in ("RUR", "RUB") and (mode or "MONTH") == "MONTH"
    gross = pay.get("gross") if monthly_rub and isinstance(pay.get("gross"), bool) else None
    return {"source": "hh", "id": str(item.get("id") or item.get("alternate_url") or ""), "title": _clean(item.get("name")),
            "employer": _name(item.get("employer")), "area": _name(item.get("area")),
            "from": _rub(pay.get("from")) if monthly_rub else None, "to": _rub(pay.get("to")) if monthly_rub else None,
            "gross": gross, "url": str(item.get("alternate_url") or ""),
            "published": str(item.get("published_at") or "")[:10]}


def from_trudvsem(item: dict) -> dict:
    v = item.get("vacancy") if isinstance(item.get("vacancy"), dict) else {}
    roubles = "руб" in str(v.get("currency") or "руб")
    return {"source": "trudvsem", "id": str(v.get("id") or v.get("vac_url") or ""), "title": _clean(v.get("job-name")),
            "employer": _name(v.get("company")), "area": _name(v.get("region")),
            "from": _rub(v.get("salary_min")) if roubles else None, "to": _rub(v.get("salary_max")) if roubles else None,
            "gross": None, "url": str(v.get("vac_url") or ""), "published": str(v.get("creation-date") or "")[:10]}


def unique(items: list[dict]) -> list[dict]:
    """A listing that moved between pages while they were read counts once."""
    seen, out = set(), []
    for i in items:
        if i["id"] and i["id"] in seen:
            continue
        seen.add(i["id"])
        out.append(i)
    return out


def _quartiles(values: list[int]) -> dict | None:
    if not values:
        return None
    values = sorted(values)
    if len(values) < 4:
        return {"n": len(values), "median": int(statistics.median(values)), "min": values[0], "max": values[-1]}
    q1, q2, q3 = statistics.quantiles(values, n=4)
    return {"n": len(values), "q1": int(q1), "median": int(q2), "q3": int(q3), "min": values[0], "max": values[-1]}


def summarise(items: list[dict]) -> dict:
    """Counts, pay statistics and the most frequent employers of normalised listings of one kind of pay."""
    with_pay = [i for i in items if i["from"] or i["to"]]
    return {"listings": len(items), "with_pay": len(with_pay),
            "from": _quartiles([i["from"] for i in with_pay if i["from"]]),
            "to": _quartiles([i["to"] for i in with_pay if i["to"]]),
            "employers": [{"name": n, "listings": c} for n, c in
                          Counter(i["employer"] for i in items if i["employer"]).most_common(TOP_EMPLOYERS)]}


def parts_of(source: str, items: list[dict]) -> dict[str, dict]:
    """hh marks a sum «до вычета» or «на руки»: they are different money and never one median. A listing
    without a sum, or without the mark, goes to the row of the source as it is."""
    if source != "hh":
        return {source: summarise(items)}
    out = {}
    for key, flag in (("hh_net", False), ("hh_gross", True)):
        group = [i for i in items if i["gross"] is flag]
        if group:
            out[key] = summarise(group)
    rest = [i for i in items if i["gross"] is None]
    if rest or not out:
        out["hh"] = summarise(rest)
    return out


def _money(value: int) -> str:
    return f"{value:,}".replace(",", " ") + " ₽"


NAMES = {"hh": "hh.ru (без суммы или без отметки)", "hh_net": "hh.ru, на руки", "hh_gross": "hh.ru, до вычета",
         "trudvsem": "«Работа России» (отметки нет)"}


def table(text: str, parts: dict[str, dict]) -> str:
    """Markdown: one row per source and kind of pay, the lower and upper bounds as median (Q1–Q3)."""
    def cell(q: dict | None) -> str:
        if not q:
            return "—"
        spread = f" ({_money(q['q1'])} – {_money(q['q3'])})" if "q1" in q else ""
        return f"{_money(q['median'])}{spread}, n={q['n']}"
    lines = [f"# Рынок: {text}", "", "| Источник | Объявлений | С суммой | «От», медиана (Q1–Q3) | «До», медиана (Q1–Q3) |",
             "|---|---|---|---|---|"]
    for key, s in parts.items():
        lines.append(f"| {NAMES.get(key, key)} | {s['listings']} | {s['with_pay']} | {cell(s['from'])} | {cell(s['to'])} |")
    lines += ["", CLAIM]
    return "\n".join(lines) + "\n"


async def hh_listings(client, text: str, area: str | None = None, pages: int = HH_PAGES) -> list[dict]:
    items, page, total_pages = [], 0, 1
    while page < min(pages, total_pages):
        params = {"text": text, "per_page": HH_PER_PAGE, "page": page}
        if area:
            params["area"] = area
        try:
            data = await client.search_vacancies(params)
        except (hh.HHError, hh.HHAuthError) as exc:
            raise MarketError(f"hh.ru: {exc}") from None
        if not isinstance(data.get("items"), list):
            raise MarketError("hh.ru answered without a list of vacancies")
        total_pages = int(data.get("pages") or 0)
        items += [from_hh(i) for i in data["items"] if isinstance(i, dict)]
        page += 1
    return unique(items)


async def trudvsem_listings(text: str, region: str | None = None, pages: int = TV_PAGES, fetch=None) -> list[dict]:
    """fetch(url) → parsed JSON; aiohttp by default. An answer that is not a success is an error, not «no vacancies»."""
    fetch = fetch or _fetch
    base = f"{TRUDVSEM}/region/{quote(region)}" if region else TRUDVSEM
    items = []
    for page in range(pages):
        data = await fetch(f"{base}?text={quote(text)}&offset={page}&limit={TV_LIMIT}")
        if not isinstance(data, dict) or str(data.get("status")) != "200":
            raise MarketError(f"«Работа России» answered {str((data or {}).get('status'))[:10] if isinstance(data, dict) else 'not JSON'}")
        results = data.get("results") if isinstance(data.get("results"), dict) else {}
        found = results.get("vacancies")
        if not isinstance(found, list):
            meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
            if page == 0 and str(meta.get("total")) != "0":      # «none found» only when the answer says so
                raise MarketError("«Работа России» answered without a list of vacancies: the format is not the one "
                                  "this adapter knows")
            found = []
        items += [from_trudvsem(i) for i in found if isinstance(i, dict)]
        if len(found) < TV_LIMIT:
            break
    return unique(items)


async def _fetch(url: str) -> dict:
    import aiohttp
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_S)) as session:
            async with session.get(url, allow_redirects=False) as resp:
                if resp.status != 200:
                    raise MarketError(f"«Работа России» answered {resp.status}")
                return await resp.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        raise MarketError(f"«Работа России» could not be read ({type(exc).__name__})") from None


async def snapshot(client, text: str, area: str | None = None, region: str | None = None,
                   sources: tuple[str, ...] = ("hh", "trudvsem"), fetch=None) -> dict:
    text = " ".join(str(text or "").split())[:200]
    if not text:
        raise MarketError("name the role to look for, like «менеджер по продажам стройматериалов»")
    parts, examples, failed = {}, [], []
    for name in sources:
        try:
            listings = (await hh_listings(client, text, area) if name == "hh"
                        else await trudvsem_listings(text, region, fetch=fetch))
        except MarketError as exc:
            failed.append(str(exc))
            continue
        parts.update(parts_of(name, listings))
        examples += [i for i in listings if i["from"] or i["to"]][:EXAMPLES // max(len(sources), 1)]
    if not parts:
        raise MarketError("; ".join(failed) or "no source was read")
    return {"text": text, "sources": parts, "failed": failed, "examples": examples, "table": table(text, parts),
            "next": "Show the human the table as it is; the ranges are from listings, not wages."}
