"""A snapshot of the market for a role: similar vacancies on hh.ru and on «Работа России», and their pay ranges.

The numbers are computed here, not by a model: the share of listings with pay, the medians and quartiles of the
lower and upper bounds, the employers that post most. Only monthly pay in roubles counts; hh's «до вычета» and
«на руки» are separate rows, never one median (hh marks it, «Работа России» does not — its numbers are taken as given). A listing is an
offer, not a wage: the result says so. Nothing personal is read: «Работа России» gives contact persons of employers,
and they are dropped here.

hh: GET /vacancies (the public search, with the user's token like any hh call); «Работа России»: the open API of
opendata.trudvsem.ru (no key). Both are read a few pages at most. Other boards — Авито, rabota.ru, LinkedIn and
Indeed abroad — only when asked, through the user's Apify account (recruiter.market.apify); hh through Apify only when
the user has no working hh sign-in. Pay abroad is a row of its own per currency, monthly (a year's sum / 12).
"""
from __future__ import annotations

import re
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


class NoHHAccess(MarketError):
    """hh refused for want of a working sign-in (not a network failure or a limit)."""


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
    """A sum marked «до вычета» or «на руки» (hh, Авито) is different money: never one median with the other. Pay in
    another currency (boards abroad) is a row of its own per currency. A listing without a sum, or without the mark,
    goes to the row of the source as it is."""
    out, rest = {}, []
    roubles = [i for i in items if i.get("currency", "RUB") == "RUB"]
    for key, flag in ((f"{source}_net", False), (f"{source}_gross", True)):
        group = [i for i in roubles if i["gross"] is flag]
        if group:
            out[key] = summarise(group)
    rest = [i for i in roubles if i["gross"] is None]
    foreign = sorted({i["currency"] for i in items if i.get("currency", "RUB") != "RUB"})
    if rest or not (out or foreign):
        out[source] = summarise(rest)
    for currency in foreign:
        out[f"{source} {currency}"] = {**summarise([i for i in items if i.get("currency") == currency]),
                                       "currency": currency}
    return out


def _money(value: int, currency: str = "RUB") -> str:
    sign = {"RUB": " ₽", "$": " $", "EUR": " €", "GBP": " £"}.get(currency, f" {currency}")
    return f"{value:,}".replace(",", " ") + sign


NAMES = {"hh": "hh.ru (без суммы или без отметки)", "hh_net": "hh.ru, на руки", "hh_gross": "hh.ru, до вычета",
         "trudvsem": "«Работа России» (отметки нет)"}
BOARD_NAMES = {"avito": "Авито Работа", "rabota": "rabota.ru", "linkedin": "LinkedIn", "indeed": "Indeed",
               "apify_hh": "hh.ru через Apify"}


def label(key: str) -> str:
    """The row's name: hh and «Работа России» as before; a board read through Apify with its kind of pay."""
    if key in NAMES:
        return NAMES[key]
    board, _, currency = key.partition(" ")
    for suffix, kind in (("_net", ", на руки"), ("_gross", ", до вычета")):
        if board.endswith(suffix) and board[:-len(suffix)] in BOARD_NAMES:
            return BOARD_NAMES[board[:-len(suffix)]] + kind
    name = BOARD_NAMES.get(board, board)
    return f"{name}, {currency} в месяц" if currency else f"{name} (без суммы или без отметки)"


def table(text: str, parts: dict[str, dict]) -> str:
    """Markdown: one row per source and kind of pay, the lower and upper bounds as median (Q1–Q3)."""
    def cell(q: dict | None, currency: str) -> str:
        if not q:
            return "—"
        spread = f" ({_money(q['q1'], currency)} – {_money(q['q3'], currency)})" if "q1" in q else ""
        return f"{_money(q['median'], currency)}{spread}, n={q['n']}"
    lines = [f"# Рынок: {text}", "", "| Источник | Объявлений | С суммой | «От», медиана (Q1–Q3) | «До», медиана (Q1–Q3) |",
             "|---|---|---|---|---|"]
    for key, s in parts.items():
        currency = s.get("currency", "RUB")
        lines.append(f"| {label(key)} | {s['listings']} | {s['with_pay']} | {cell(s['from'], currency)} | "
                     f"{cell(s['to'], currency)} |")
    lines += ["", CLAIM]
    return "\n".join(lines) + "\n"


async def hh_listings(client, text: str, area: str | None = None, pages: int = HH_PAGES) -> list[dict]:
    if client is None:
        raise NoHHAccess("hh.ru: not configured")
    items, page, total_pages = [], 0, 1
    while page < min(pages, total_pages):
        params = {"text": text, "per_page": HH_PER_PAGE, "page": page}
        if area:
            params["area"] = area
        try:
            data = await client.search_vacancies(params)
        except hh.HHAuthError as exc:
            raise NoHHAccess(f"hh.ru: {exc}") from None
        except hh.HHError as exc:
            raise MarketError(f"hh.ru: {exc}") from None
        except hh.BrokenAnswer as exc:                  # the other sources go on
            raise MarketError(f"hh.ru: {exc}") from None
        except hh.NotRouted as exc:                     # the shell has no hh for this request: the rest goes on
            raise NoHHAccess(f"hh.ru: {exc}") from None
        except hh.SignInDown as exc:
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
    if region:
        if not re.fullmatch(r"\d{1,13}", region):
            raise MarketError("trudvsem_region must be digits (a «Работа России» region code)")
        base = f"{TRUDVSEM}/region/{quote(region, safe='')}"
    else:
        base = TRUDVSEM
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
                   sources: tuple[str, ...] = ("hh", "trudvsem"), fetch=None, boards=(), apify=None, where=None,
                   limit: int | None = None) -> dict:
    """boards: other boards to read through Apify (recruiter.market.apify.BOARDS), with the user's account `apify`
    (None: no APIFY_TOKEN), at `where`, up to `limit` listings each. hh through Apify runs only when the hh source
    here failed for want of a working sign-in."""
    from recruiter.market import apify as A
    text = " ".join(str(text or "").split())[:200]
    if not text:
        raise MarketError("name the role to look for, like «менеджер по продажам ПО для ресторанов»")
    try:
        boards = A.check_boards(boards)
        where = A.check_where(where or A.Where(hh_area=area))
    except A.ApifyError as exc:
        raise MarketError(str(exc)) from None
    if limit is not None and not (isinstance(limit, int) and 1 <= limit <= A.MAX_LIMIT):
        raise MarketError(f"apify_limit is a number of listings per board, 1 to {A.MAX_LIMIT}")
    parts, examples, failed, runs, warnings = {}, [], [], [], []
    share = EXAMPLES // max(len(sources) + len(boards), 1)
    hh_access = None                 # True: hh answered with the sign-in; False: no working sign-in; None: unknown
    for name in sources:
        try:
            listings = (await hh_listings(client, text, area) if name == "hh"
                        else await trudvsem_listings(text, region, fetch=fetch))
        except NoHHAccess as exc:
            hh_access = False
            failed.append(str(exc))
            continue
        except MarketError as exc:
            failed.append(str(exc))
            continue
        hh_access = True if name == "hh" else hh_access
        parts.update(parts_of(name, listings))
        examples += [i for i in listings if i["from"] or i["to"]][:share]
    for board in boards:
        actor = A.ACTORS[board]
        if board == "hh" and hh_access is not False:
            failed.append("hh.ru through Apify did not run: " + (
                "the hh search answered with the user's sign-in (hh's terms, п. 6.1.38, forbid collecting from the site)"
                if hh_access else "it is only for a user with no hh sign-in, and hh failed for another reason"))
            continue
        if apify is None:
            failed.append(f"{actor.name}: no APIFY_TOKEN — the setup is in docs/setup/apify.md")
            continue
        if board == "hh":
            warnings.append(A.HH_TERMS)          # said before the run: the collection is the user's, whatever comes back
        try:
            got = await apify.run(actor, text, where, limit or A.DEFAULT_LIMIT)
        except A.ApifyError as exc:
            if exc.run:                           # it started, so it may have spent credit: say how much at most
                runs.append(exc.run)
                failed.append(f"Apify, {actor.name}: {exc}. The run started: up to ${exc.run['cap_usd']:.2f} could be "
                              f"spent (estimate ${exc.run['estimate_usd']}).")
            else:
                failed.append(f"Apify, {actor.name}: {exc}")
            continue
        parts.update(parts_of("apify_hh" if board == "hh" else board, got["listings"]))
        runs.append(got["run"])
        examples += [i for i in got["listings"] if i["from"] or i["to"]][:share]
    if not parts:
        raise MarketError("; ".join(failed) or "no source was read")
    out = {"text": text, "sources": parts, "failed": failed, "examples": examples, "table": table(text, parts),
           "next": "Show the human the table as it is; the ranges are from listings, not wages."}
    if runs:
        out["apify"] = runs
        out["next"] += (" Apify runs were paid from the user's Apify credit: tell them the estimate of each run "
                        "(store prices; the exact charge is in console.apify.com → Billing).")
    if warnings:
        out["warnings"] = warnings
        out["next"] += " Show the warnings to the human as they are."
    return out
