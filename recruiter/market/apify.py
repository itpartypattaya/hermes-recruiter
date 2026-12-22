"""Listings from boards without an open API — Авито Работа, rabota.ru, and LinkedIn and Indeed for roles abroad —
through Apify actors, on the user's own Apify account (APIFY_TOKEN).

What may run is fixed here, not by the model: an allow list of actors, each at a pinned build (a new build is a new
program: it is checked and added by a release of this package). Every run is capped twice: the number of listings in
the actor's own input — the actors here are priced per event, and Apify's `maxItems` caps only pay-per-result ones —
and the money: `maxTotalChargeUsd`, at which Apify stops the run (Apify API, Run Actor). The money cap is twice the
estimate at the store prices written below, and never above RECRUITER_APIFY_MAX_USD.

hh.ru through Apify runs only when the user has no working hh sign-in (recruiter.market.snapshot decides): with one,
the official search answers, and hh's terms forbid automated collection from its sites (п. 6.1.38). The result says so.

What an actor returns is checked at the door: an item that is not an object or carries neither a title nor an id is
dropped and counted, and a run where most items are unreadable is an error — the actor changed its output. Only what
the market needs is kept: the title without contacts, the employer (a company, never a private person), the place,
monthly pay, the listing's link and date. Phones, e-mails, contact persons, recruiters, sellers' pages never leave
this module. The token goes only into the Authorization header: never into a URL, an error or the result.
"""
from __future__ import annotations

import asyncio
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable

API = "https://api.apify.com/v2"
TOKEN_SETTING, MAX_USD_SETTING = "APIFY_TOKEN", "RECRUITER_APIFY_MAX_USD"
DEFAULT_MAX_USD = 0.25          # per run of one actor
DEFAULT_LIMIT, MAX_LIMIT = 50, 200
RUN_TIMEOUT_S = 300             # Apify ends the run itself after this
DEADLINE_S = 420                # this side stops waiting, aborts the run and keeps what it has
WAIT_S = 60                     # Apify's longest wait per poll
HTTP_TIMEOUT_S = WAIT_S + 30
POLL_GRACE_S = 15               # for the answer of a poll to come after its own wait
RETRY_PAUSE_S, READ_TRIES = 3, 3        # of a request about a run already paid for, when Apify itself fails
UNREADABLE_SHARE = 0.5
TERMINAL = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}
HH_TERMS = ("hh.ru читается через Apify, потому что входа в hh нет. Условия использования сайтов hh.ru (п. 6.1.38) "
            "запрещают автоматизированный сбор информации с сайта: такой сбор — на ответственности пользователя. С "
            "входом в hh тот же поиск идёт официально, через API hh, и Apify для hh не нужен.")


class ApifyError(RuntimeError):
    """A run that could not start or finish; the text says what to do. Never holds the token or a response body.
    run: what is known of a run that did start (its money cap and estimate) — it may have spent credit."""
    run: dict | None = None


@dataclass(frozen=True)
class Where:
    """Where to look, per board: an Avito city as in its address (moskva, novosibirsk; all — the whole country),
    a rabota.ru region id, a place abroad for LinkedIn and Indeed, Indeed's two-letter country, an hh area id."""
    avito_city: str = "all"
    rabota_region: int | None = None
    abroad: str | None = None
    indeed_country: str = "us"
    hh_area: str | None = None


@dataclass(frozen=True)
class Actor:
    board: str
    id: str
    build: str
    name: str
    item_usd: float      # store price of one listing on the Free plan, checked 06.12.2026
    start_usd: float     # price of one start event; Apify charges one per GB of the run's memory
    starts: int
    make_input: Callable[[str, Where, int], dict]
    read: Callable[[dict], dict | None]

    def estimate(self, limit: int) -> float:
        return self.starts * self.start_usd + limit * self.item_usd


# ── reading what the actors give ──────────────────────────────────────────────

_NUM = re.compile(r"\d[\d   ]*")
_NOT_MONTHLY = ("смен", "час", "в день", "за день", "сутк", "недел", "заказ", "выезд", "/hr", "/hour", "/wk", "/day")
_SYMBOLS = {"$": "$", "€": "EUR", "£": "GBP"}
_DOLLARS = {"US": "$", "USD": "$", **{c: c for c in ("CAD", "AUD", "NZD", "HKD", "SGD", "BRL", "MXN", "TWD")}, "CA": "CAD", "C": "CAD", "A": "AUD", "AU": "AUD", "NZ": "NZD", "HK": "HKD", "S": "SGD",
            "SG": "SGD", "R": "BRL", "MX": "MXN", "NT": "TWD"}      # «CA$80,000» is not in US dollars
_DOLLAR = re.compile(r"(?<![A-Za-z])([A-Z]{1,3})\$")                              # «CA$», «US$»
_DOLLAR_CODE = re.compile(r"(?<![A-Za-z])([A-Z]{3})\s\$|\$\s?[\d,.]*[kK]?\s?([A-Z]{3})(?![A-Za-z])")    # «CAD $», «$6000 CAD»


def _dollar(text: str) -> str | None:
    """Whose dollar: US without a mark, None for a mark this version does not know («Q$»)."""
    if m := _DOLLAR.search(text):
        return _DOLLARS.get(m.group(1))
    return next((_DOLLARS[c] for m in _DOLLAR_CODE.finditer(text) for c in m.groups() if c in _DOLLARS), "$")


def _text(value) -> str:
    return " ".join(str(value).split()) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


def _clean(value) -> str:
    from recruiter.market.snapshot import _clean as clean_title
    return clean_title(_text(value))


def _money(value) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def _date(value) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        seconds = value / 1000 if value > 10 ** 11 else value          # milliseconds or seconds
        return datetime.fromtimestamp(seconds, tz=timezone.utc).date().isoformat()
    return _text(value)[:10]


def listing(board: str, item_id, title, employer, area, low, high, url, published, gross=None,
            currency: str = "RUB") -> dict:
    return {"source": board, "id": _text(item_id) or _text(url), "title": _clean(title), "employer": _text(employer),
            "area": _text(area), "from": low, "to": high, "gross": gross if low or high else None,
            "url": _text(url), "published": published, "currency": currency if low or high else "RUB"}


def rub_text(text: str) -> tuple[int | None, int | None, bool | None]:
    """«от 60 000 ₽ на руки», «до 80 000 ₽», «60 000 – 90 000 ₽ за месяц», «75 000 ₽»: monthly roubles as (from, to,
    gross). Pay per shift, hour, day or week, or not in roubles, is no monthly pay: (None, None, None)."""
    low_text = text.lower()
    if not text or not ("₽" in text or "руб" in low_text) or any(m in low_text for m in _NOT_MONTHLY):
        return None, None, None
    numbers = [int(re.sub(r"\D", "", n)) for n in _NUM.findall(text)]
    numbers = [n for n in numbers if n > 0]
    if not numbers:
        return None, None, None
    gross = False if "на руки" in low_text else True if "до вычета" in low_text else None
    if len(numbers) >= 2:
        return numbers[0], numbers[1], gross
    if low_text.lstrip().startswith("до "):
        return None, numbers[0], gross
    if low_text.lstrip().startswith("от "):
        return numbers[0], None, gross
    return numbers[0], numbers[0], gross


def abroad_text(text: str) -> tuple[int | None, int | None, str]:
    """«$250,000.00/yr - $300,000.00/yr», «€4,500/mo»: monthly pay in the currency of its sign. Hourly, weekly or
    daily pay, or an unknown sign, is no monthly pay."""
    low_text = text.lower()
    sign = next((s for s in _SYMBOLS if s in text), None)
    if not sign or any(m in low_text for m in _NOT_MONTHLY):
        return None, None, "RUB"
    currency = _dollar(text) if sign == "$" else _SYMBOLS[sign]
    if not currency:
        return None, None, "RUB"
    per = 12 if ("/yr" in low_text or "/year" in low_text) else 1 if ("/mo" in low_text or "/month" in low_text) else 0
    if not per:
        return None, None, "RUB"
    values = []
    for amount, thousands in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*([kK]?)", text):
        number = float(amount.replace(",", "")) * (1000 if thousands else 1)
        if number > 0:
            values.append(round(number / per))
    if not values:
        return None, None, "RUB"
    return values[0], values[1] if len(values) > 1 else values[0], currency


def read_avito(item: dict) -> dict | None:
    if item.get("_sample") or (item.get("_diagnostic") and item.get("errorCode") == "NO_RESULTS"):
        return {}  # The actor labels these rows separately from vacancies.
    title = item.get("title")
    if not _text(title) and not _text(item.get("listingId")):
        return None
    low, high, gross = rub_text(_text(item.get("priceText")))
    company = _text(item.get("sellerType")) == "company"       # a private person, or no type at all, is not named
    return listing("avito", item.get("listingId"), title, item.get("sellerName") if company else "",
                   item.get("location"), low, high, item.get("url"), _date(item.get("publishedAt")), gross)


def read_rabota(item: dict) -> dict | None:
    if item.get("error_code") or (item.get("result_type") not in (None, "rabota_search")):
        return {}                                   # the actor's own «failed» row: not a listing, not unreadable
    if not _text(item.get("title")) and not _text(item.get("id")):
        return None
    roubles = _text(item.get("salary_currency")).upper() in ("", "RUB", "RUR", "РУБ", "РУБ.")
    low = _money(item.get("salary_min")) if roubles else None
    high = _money(item.get("salary_max")) if roubles else None
    if low is None and high is None and roubles:
        low, high, _ = rub_text(_text(item.get("salary_text")))
    return listing("rabota", item.get("id"), item.get("title"), item.get("company_name"), item.get("location"),
                   low, high, item.get("url"), _date(item.get("published_at")))


def read_linkedin(item: dict) -> dict | None:
    if not _text(item.get("title")) and not _text(item.get("id")):
        return None
    low, high, currency = abroad_text(_text(item.get("salary")))
    return listing("linkedin", item.get("id"), item.get("title"), item.get("companyName"), item.get("location"),
                   low, high, item.get("url"), _date(item.get("postedDate")), currency=currency)


def read_indeed(item: dict) -> dict | None:
    if not _text(item.get("title")) and not _text(item.get("key")):
        return None
    pay = item.get("baseSalary") if isinstance(item.get("baseSalary"), dict) else {}
    per = {"YEAR": 12, "MONTH": 1}.get(_text(pay.get("unitOfWork")).upper())
    currency = _text(pay.get("currencyCode")).upper()
    low = high = None
    if per and re.fullmatch(r"[A-Z]{3}", currency):
        low = round(_money(pay.get("min")) / per) if _money(pay.get("min")) else None
        high = round(_money(pay.get("max")) / per) if _money(pay.get("max")) else None
    employer = item.get("employer") if isinstance(item.get("employer"), dict) else {}
    place = item.get("location") if isinstance(item.get("location"), dict) else {}
    area = ", ".join(p for p in (_text(place.get("city")), _text(place.get("countryName"))) if p)
    return listing("indeed", item.get("key"), item.get("title"), employer.get("name"), area, low, high,
                   item.get("url"), _date(item.get("datePublished")), currency=currency if low or high else "RUB")


def read_hh(item: dict) -> dict | None:
    if not _text(item.get("title")) and not _text(item.get("vacancyId")):
        return None
    from recruiter.market.snapshot import from_hh
    row = from_hh({"id": item.get("vacancyId"), "name": item.get("title"), "employer": {"name": item.get("companyName")},
                   "area": {"name": item.get("areaName")}, "salary": item.get("salary"),
                   "alternate_url": item.get("vacancyUrl"), "published_at": item.get("publishedAt")})
    return {**row, "source": "apify_hh", "currency": "RUB"}


# ── the allow list ────────────────────────────────────────────────────────────

def _avito_input(text: str, where: Where, limit: int) -> dict:
    # Avito's «Вакансии» category; a page is 50 listings; no region — the whole country
    return {"query": text, "category": ["jobs"],
            **({"region": [where.avito_city]} if where.avito_city != "all" else {}),
            "maxItems": limit, "maxPagesPerSearch": math.ceil(limit / 50), "trackChanges": False}


def _rabota_input(text: str, where: Where, limit: int) -> dict:
    return {"mode": "rabota_search", "query": text, "maxResults": limit,
            **({"regionId": where.rabota_region} if where.rabota_region else {})}


def _linkedin_input(text: str, where: Where, limit: int) -> dict:
    return {"keywords": text, "limit": limit, **({"location": where.abroad} if where.abroad else {})}


def _indeed_input(text: str, where: Where, limit: int) -> dict:
    return {"title": text, "country": where.indeed_country, "limit": limit,
            **({"location": where.abroad} if where.abroad else {})}


def _hh_input(text: str, where: Where, limit: int) -> dict:
    # no details, no contact e-mails (an e-mail is a paid event of its own and a person's data)
    return {"searchKeywords": [text], "maxItems": limit, "includeDetails": False, "compact": True,
            "enrichEmails": False, "monitoringMode": False, **({"area": where.hh_area} if where.hh_area else {})}


ACTORS = {a.board: a for a in (
    # «request» ($0.0077) is not charged for runs started through the API; change tracking is off
    Actor("avito", "dami_studio/avito-listings-scraper", "0.1.107", "Авито Работа", 0.0003, 0.0025, 1,
          _avito_input, read_avito),
    Actor("rabota", "scrapingmonkey/rabota-ru-scraper", "0.0.1", "rabota.ru", 0.003, 0.00005, 1,
          _rabota_input, read_rabota),
    Actor("linkedin", "valig/linkedin-jobs-scraper", "0.0.23", "LinkedIn", 0.0004, 0.001, 1,
          _linkedin_input, read_linkedin),
    Actor("indeed", "valig/indeed-jobs-scraper", "0.0.18", "Indeed", 0.0001, 0.001, 1, _indeed_input, read_indeed),
    # «additional-data» ($0.001) is charged only with the e-mail search, which the input turns off
    Actor("hh", "memo23/hh-ru-scraper", "0.0.86", "hh.ru через Apify", 0.002, 0.0001, 1, _hh_input, read_hh),
)}
BOARDS = tuple(ACTORS)


def check_boards(boards) -> list[str]:
    """The boards the model asked for, checked once here, before anything runs: only keys of the allow list."""
    asked = [str(b).strip().lower() for b in (boards or [])]
    unknown = [b for b in asked if b not in ACTORS]
    if unknown:
        raise ApifyError(f"unknown board {unknown[0][:20]!r}: Apify runs only {', '.join(BOARDS)}")
    return list(dict.fromkeys(asked))


def check_where(where: Where) -> Where:
    """The places as the model gave them, checked once here: they go into URLs and actors' inputs."""
    if not re.fullmatch(r"[a-z0-9_-]{1,40}", where.avito_city):
        raise ApifyError("avito_city is the city as in an Avito address, like moskva or novosibirsk (all — the "
                         "whole country)")
    if not re.fullmatch(r"[a-z]{2}", where.indeed_country):
        raise ApifyError("indeed_country is a two-letter country code, like de or gb")
    if where.rabota_region is not None and not (0 < where.rabota_region < 10 ** 6):
        raise ApifyError("rabota_region_id is the number of a rabota.ru region")
    if where.abroad is not None and not (0 < len(where.abroad) <= 80):
        raise ApifyError("abroad_location is a place like «Berlin, Germany», up to 80 characters")
    return where


# ── running ───────────────────────────────────────────────────────────────────

Request = Callable[[str, str, dict | None, dict | None], Awaitable[tuple[int, object]]]


def _kind(body) -> str:
    """Apify's error type, if it is a safe code — never the message."""
    error = body.get("error") if isinstance(body, dict) else None
    kind = str(error.get("type") or "") if isinstance(error, dict) else ""
    return kind if re.fullmatch(r"[a-z0-9-]{1,60}", kind) else ""


def refusal(status: int, body) -> ApifyError:
    kind = _kind(body)
    if status == 401:
        return ApifyError("Apify did not accept APIFY_TOKEN (401): copy the token again from console.apify.com → "
                          "Settings → API & Integrations")
    if status == 402 or "usage" in kind or "credit" in kind:
        return ApifyError(f"the Apify account has no credit left this month ({kind or status}): on the Free plan "
                          "runs resume at the start of the next monthly cycle, nothing is charged")
    if status == 404:
        return ApifyError(f"Apify does not have this actor or its pinned build any more ({kind or 404}): update "
                          "hermes-recruiter")
    return ApifyError(f"Apify answered {status}{f' ({kind})' if kind else ''}")


class Apify:
    def __init__(self, token: str, max_usd: float = DEFAULT_MAX_USD, request: Request | None = None,
                 clock: Callable[[], float] = time.monotonic, deadline: float = DEADLINE_S):
        self.max_usd = max_usd
        self._request = request or _http(token)
        self.clock = clock
        self.deadline = deadline

    def cap(self, actor: Actor, limit: int) -> float:
        """The run's money cap: twice the estimate rounded up to a cent, or max_usd if that is less — rounded down to a
        cent, so what Apify gets is never above the setting (which is at least a cent)."""
        twice = math.ceil(2 * actor.estimate(limit) * 100 - 1e-9) / 100
        return math.floor(min(self.max_usd, twice) * 100 + 1e-9) / 100

    async def run(self, actor: Actor, text: str, where: Where, limit: int) -> dict:
        """Run one actor of the allow list (ACTORS) at its pinned build under both caps; its listings and what it
        cost."""
        limit = max(1, min(int(limit), MAX_LIMIT))
        cap = self.cap(actor, limit)
        params = {"build": actor.build, "maxTotalChargeUsd": f"{cap:.2f}", "maxItems": limit,
                  "timeout": RUN_TIMEOUT_S}
        status, body = await self._request("POST", f"/acts/{actor.id.replace('/', '~')}/runs", params,
                                           actor.make_input(text, where, limit))
        if status not in (200, 201):
            raise refusal(status, body)
        run = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}
        run_id, dataset = str(run.get("id") or ""), str(run.get("defaultDatasetId") or "")
        if not re.fullmatch(r"[A-Za-z0-9]{1,40}", run_id) or not re.fullmatch(r"[A-Za-z0-9]{1,40}", dataset):
            raise ApifyError("Apify started no run (its answer has no run id)")
        info = {"board": actor.board, "actor": actor.id, "build": actor.build, "status": str(run.get("status") or ""),
                "items": 0, "unreadable": 0, "cap_usd": cap, "estimate_usd": round(actor.estimate(limit), 4)}
        try:
            return await self._finish(actor, run_id, dataset, limit, info)
        except ApifyError as exc:                 # the run started: say what it may have spent
            exc.run = info
            raise

    async def _patient(self, method: str, path: str, params: dict | None,
                       longest: float | None = None) -> tuple[int, object]:
        """A request about a run that already costs money: no answer is 503, for the caller to ask again."""
        try:
            return await asyncio.wait_for(self._request(method, path, params, None), longest)
        except (ApifyError, TimeoutError):
            return 503, None

    async def _finish(self, actor: Actor, run_id: str, dataset: str, limit: int, info: dict) -> dict:
        """Wait for a started run until the deadline — no poll waits past it, and one that fails is asked again — then
        abort it, and read what it collected. An abort Apify did not confirm is said so: the run may go on until its cap."""
        state, started = info["status"], self.clock()
        while state not in TERMINAL:
            left = self.deadline - (self.clock() - started)
            if left <= 0:
                status, _ = await self._patient("POST", f"/actor-runs/{run_id}/abort", None)
                if 200 <= status < 300:
                    state = "ABORTED"
                else:
                    state = "ABORT_UNCONFIRMED"
                    info["note"] = (f"the abort was not confirmed (Apify answered {status}): the run may go on until "
                                    f"its cap of ${info['cap_usd']:.2f}")
                break
            wait = max(1, min(WAIT_S, int(left)))
            status, body = await self._patient("GET", f"/actor-runs/{run_id}", {"waitForFinish": wait}, wait + POLL_GRACE_S)
            if status == 429 or status >= 500:
                await asyncio.sleep(RETRY_PAUSE_S)
                continue
            if status != 200:
                raise refusal(status, body)
            data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}
            state = str(data.get("status") or state)
        info["status"] = state
        for attempt in range(1, READ_TRIES + 1):
            status, items = await self._patient("GET", f"/datasets/{dataset}/items",
                                                {"clean": "true", "format": "json", "limit": limit})
            if not (status == 429 or status >= 500) or attempt == READ_TRIES:
                break
            await asyncio.sleep(RETRY_PAUSE_S)
        if status != 200 or not isinstance(items, list):
            raise ApifyError(f"the listings of the run could not be read (Apify answered {status})")
        rows, unreadable = [], 0
        for item in items[:limit]:
            try:
                row = actor.read(item) if isinstance(item, dict) else None
            except (AttributeError, TypeError, ValueError, KeyError):   # a shape of a field this version does not know
                row = None
            if row is None:
                unreadable += 1
            elif row:
                rows.append(row)
        info.update(items=len(rows), unreadable=unreadable,
                    estimate_usd=round(actor.starts * actor.start_usd + len(items[:limit]) * actor.item_usd, 4))
        if items and unreadable > UNREADABLE_SHARE * len(items[:limit]):
            raise ApifyError(f"{actor.name}: {unreadable} of {len(items[:limit])} items are not listings this "
                             f"version knows — the actor's output changed (build {actor.build}); update "
                             "hermes-recruiter")
        if not rows and state != "SUCCEEDED":
            raise ApifyError(f"{actor.name}: the run ended {state} with no listings")
        return {"listings": rows, "run": info}


def _http(token: str) -> Request:
    async def request(method: str, path: str, params: dict | None, body: dict | None) -> tuple[int, object]:
        import aiohttp
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT_S)) as session:
                async with session.request(method, API + path, params=params, json=body, allow_redirects=False,
                                           headers={"Authorization": f"Bearer {token}"}) as resp:
                    try:
                        data = await resp.json(content_type=None)
                    except ValueError:
                        data = None
                    return resp.status, data
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise ApifyError(f"Apify could not be reached ({type(exc).__name__})") from None
    return request


def from_settings(get: Callable[[str], str | None]) -> Apify | None:
    """The user's Apify account: APIFY_TOKEN (RECRUITER_HOME/.env, the environment or the Hermes profile) and the
    cap of one run, RECRUITER_APIFY_MAX_USD (default $0.25). None without a token."""
    token = str(get(TOKEN_SETTING) or "").strip()
    if not token:
        return None
    raw = str(get(MAX_USD_SETTING) or "").strip().replace(",", ".")
    try:
        max_usd = float(raw) if raw else DEFAULT_MAX_USD
    except ValueError:
        raise ApifyError(f"{MAX_USD_SETTING} is dollars per run, like 0.25") from None
    if not (0.01 <= max_usd <= 100):
        raise ApifyError(f"{MAX_USD_SETTING} is dollars per run, from 0.01 to 100, like 0.25")
    return Apify(token, max_usd)
