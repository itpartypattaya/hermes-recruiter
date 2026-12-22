"""The market from other boards through Apify (plan v0.4.1): Авито, rabota.ru, LinkedIn and Indeed abroad, hh only
without a sign-in.

Requirements:
- Only actors of the allow list run, each at its pinned build; a board the model names that is not on the list, or a
  place that does not fit (an Avito city with a slash, a three-letter country, a limit of 0 or 500), is refused
  before anything runs — no request to Apify at all.
- Every run is capped twice: the listings in the actor's own input and `maxItems` (default 50, at most 200), and the
  money — `maxTotalChargeUsd` is twice the estimate at the store prices, never above RECRUITER_APIFY_MAX_USD.
- The token goes only into the Authorization header: never into a path, a query, the actor's input, an error or the
  result.
- What comes back is checked at the door: items that are not listings are dropped and counted; most items unreadable
  is an error naming the build (the actor changed); the actor's own «failed» rows are not listings.
- No contact leaves the module: phones and e-mails in titles, a private seller's name, contact persons, recruiters,
  CEOs. A company is named.
- Pay: monthly only. Avito's «на руки» and «до вычета» are separate rows, pay per shift or hour does not count; pay
  abroad is a row per currency, a year's sum / 12, hourly pay does not count.
- hh through Apify runs only when the hh search failed for want of a sign-in, and then the result carries the
  warning about hh's terms (п. 6.1.38); with a working sign-in, or when hh failed for another reason, it does not
  run.
- Without APIFY_TOKEN, or when Apify refuses (a bad token, no credit left this month, the pinned build gone, the
  network), the other sources still answer and the reason is a note; nothing of the token or of Apify's message
  text is in it.
- A run still going at the deadline is aborted (Apify stops spending) and what it collected is kept.
- MCP and Hermes recruiter_market take the boards and give the rows; doctor names the Apify setup.
No network: a fake Apify, fake hh.
"""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from recruiter.boards.hh.client import HHClient
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.home import load_settings
from recruiter.market import apify as A
from recruiter.market import snapshot as M
from tests._fakehh import FakeHH, install
from tests.test_assess_tools import SETTINGS, HermesBase, McpBase, text
from tests.test_market import hh_item, tv_fetch

TOKEN = "apify_api_SECRETtoken0001"
PHONE = "+7 (000) 000-00-41"
MAIL = "hr@example.com"


def avito(n, price_text, seller_type="company", seller="ООО «Пример-Сервис»", title=None):
    """A row of dami_studio/avito-listings-scraper as it came back live (06.12.2026), with made-up values."""
    return {"listingId": str(3000 + n), "url": f"https://www.avito.ru/novosibirsk/vakansii/menedzher_{3000 + n}",
            "title": title or f"Менеджер по продажам {n}", "description": f"Звоните {PHONE}",
            "categoryName": "Вакансии", "categorySlug": "vakansii", "price": 60000, "priceText": price_text,
            "currency": "RUB", "priceNegotiable": False, "publishedAt": "2026-11-30T09:13:21.000Z",
            "location": "Новосибирск", "addressLocality": "Новосибирск", "address": "ул. Примерная, 1",
            "latitude": 55.0, "longitude": 82.9, "sellerName": seller, "sellerType": seller_type,
            "sellerTypeText": "Компания" if seller_type == "company" else None,
            "sellerUrl": "https://www.avito.ru/brands/0a0a0a0a", "sellerId": "0a0a0a0a",
            "searchQuery": "менеджер по продажам", "images": ["https://img.example.com/1.jpg"]}


def rabota(n, low, high, currency="RUB"):
    return {"result_type": "rabota_search", "status": "ok", "id": str(5000 + n),
            "url": f"https://www.rabota.ru/vacancy/{5000 + n}/", "title": f"Менеджер {n}",
            "company_name": "АО «Пример-Торг»", "salary_min": low, "salary_max": high, "salary_currency": currency,
            "location": "Москва", "published_at": "2026-12-01T10:00:00+03:00", "contact_name": "Петрова Анна",
            "contact_email": MAIL, "contact_phones": [PHONE]}


def linkedin(n, salary):
    return {"id": str(6000 + n), "url": f"https://www.linkedin.com/jobs/view/sales-manager-{6000 + n}",
            "title": f"Sales Manager {n}", "location": "Berlin, Germany", "companyName": "Example GmbH",
            "recruiterName": "Erika Mustermann", "recruiterUrl": "https://www.linkedin.com/in/erika-example",
            "salary": salary, "postedDate": "2026-12-01"}


def indeed(n, base):
    return {"key": f"k{n}", "url": f"https://www.indeed.com/viewjob?jk=k{n}", "title": f"Account Executive {n}",
            "datePublished": "2026-12-01T05:00:00.000Z", "baseSalary": base,
            "location": {"city": "Austin", "countryName": "United States", "streetAddress": "1 Example St"},
            "employer": {"name": "Example Inc", "ceoName": "Jane Example", "corporateWebsite": "https://example.com"}}


def hh_apify(n, low, high, gross=False):
    return {"type": "vacancy", "vacancyId": str(7000 + n), "vacancyUrl": f"https://hh.ru/vacancy/{7000 + n}",
            "title": f"Менеджер по продажам {n}", "companyName": "ООО «Пример»", "areaName": "Москва",
            "salary": {"from": low, "to": high, "currency": "RUR", "gross": gross, "mode": "MONTH"},
            "publishedAt": "2026-12-01T10:00:00+03:00",
            "contactInfo": {"name": "Иван Примеров", "email": MAIL, "phones": [PHONE]}}


class FakeApify:
    """Apify's API as the runner uses it: start a run, wait for it, read its dataset, abort."""

    def __init__(self, items, statuses=("RUNNING", "SUCCEEDED"), start=(201, None), items_status=200):
        self.items, self.statuses, self.start, self.items_status = items, list(statuses), start, items_status
        self.calls, self.aborted = [], False

    async def __call__(self, method, path, params, body):
        self.calls.append((method, path, dict(params or {}), body))
        if method == "POST" and path.endswith("/runs"):
            if self.start[0] != 201:
                return self.start
            return 201, {"data": {"id": "RunA1", "defaultDatasetId": "DsA1", "status": "READY"}}
        if method == "POST" and path.endswith("/abort"):
            self.aborted = True
            return 200, {"data": {"status": "ABORTING"}}
        if path.startswith("/actor-runs/"):
            return 200, {"data": {"id": "RunA1", "status": self.statuses.pop(0) if self.statuses else "RUNNING"}}
        if path.startswith("/datasets/"):
            return self.items_status, self.items
        raise AssertionError(path)

    def started(self):
        return [c for c in self.calls if c[0] == "POST" and c[1].endswith("/runs")]


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    def setUp(self):
        self.hh = FakeHH()
        install(self, self.hh)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        pause = mock.patch.object(A, "RETRY_PAUSE_S", 0, create=True)
        pause.start()
        self.addCleanup(pause.stop)
        (self.home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                  encoding="utf-8")
        self.client = HHClient(HHConfig.from_settings(SETTINGS, self.home))
        self.hh.search_items = [hh_item(1, 100_000, 150_000)]

    def snap(self, fake, boards, max_usd=0.25, client=None, **kw):
        account = A.Apify(TOKEN, max_usd, request=fake) if fake is not None else None
        return run(M.snapshot(client or self.client, kw.pop("text", "менеджер по продажам"), fetch=tv_fetch([]),
                              boards=boards, apify=account, **kw))


class AllowListAndCaps(Base):
    def test_a_run_names_the_pinned_build_and_both_caps(self):
        fake = FakeApify([avito(1, "от 60 000 ₽ на руки")])
        self.snap(fake, ["avito"], where=A.Where(avito_city="novosibirsk"), limit=20)
        [(_, path, params, body)] = fake.started()
        self.assertEqual(path, "/acts/dami_studio~avito-listings-scraper/runs")
        self.assertEqual(params["build"], "0.1.107")
        self.assertEqual(params["maxItems"], 20)
        self.assertEqual(body["maxItems"], 20)                             # the actor's own cap: priced per event
        self.assertEqual(params["maxTotalChargeUsd"], "0.02")              # 2 × (0.0025 + 20 × 0.0003), up to cents
        self.assertEqual(body, {"query": "менеджер по продажам", "category": ["jobs"], "region": ["novosibirsk"],
                                "maxItems": 20, "maxPagesPerSearch": 1, "trackChanges": False})

    def test_avito_across_the_country_has_no_region_and_reads_enough_pages(self):
        body = A.ACTORS["avito"].make_input("менеджер", A.Where(avito_city="all"), 120)
        self.assertNotIn("region", body)
        self.assertEqual((body["maxItems"], body["maxPagesPerSearch"]), (120, 3))      # 50 listings a page

    def test_the_money_cap_never_exceeds_the_setting_and_the_limit_defaults_to_50(self):
        fake = FakeApify([])
        self.snap(fake, ["avito"], max_usd=0.02)                       # below twice the estimate, $0.04
        [(_, _, params, body)] = fake.started()
        self.assertEqual(params["maxTotalChargeUsd"], "0.02")
        self.assertEqual((params["maxItems"], body["maxItems"]), (50, 50))

    def test_every_board_has_a_pinned_build_and_a_price(self):
        self.assertEqual(set(A.BOARDS), {"avito", "rabota", "linkedin", "indeed", "hh"})
        for actor in A.ACTORS.values():
            self.assertRegex(actor.build, r"^\d+\.\d+\.\d+$", actor.id)
            self.assertGreater(actor.item_usd, 0)
            self.assertLessEqual(A.Apify(TOKEN).cap(actor, A.MAX_LIMIT), A.DEFAULT_MAX_USD)

    def test_an_unknown_board_or_a_bad_place_is_refused_before_anything_runs(self):
        fake = FakeApify([])
        for boards, kw in ((["avito", "superjob"], {}), (["avito"], {"where": A.Where(avito_city="../x")}),
                           (["avito"], {"where": A.Where(avito_city="moskva/x")}),
                           (["indeed"], {"where": A.Where(indeed_country="usa")}),
                           (["linkedin"], {"where": A.Where(abroad="x" * 81)}),
                           (["avito"], {"limit": 0}), (["avito"], {"limit": 500})):
            with self.assertRaises(M.MarketError, msg=(boards, kw)):
                self.snap(fake, boards, **kw)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.hh.searches, [])

    def test_the_token_goes_only_into_the_authorization_header(self):
        fake = FakeApify([avito(1, "от 60 000 ₽")], start=(401, {"error": {"type": "token-not-valid",
                                                                           "message": f"bad token {TOKEN}"}}))
        out = self.snap(fake, ["avito", "linkedin"])
        self.assertNotIn(TOKEN, json.dumps(fake.calls, ensure_ascii=False))
        self.assertNotIn(TOKEN, json.dumps(out, ensure_ascii=False))
        self.assertIn("401", out["failed"][-1])
        self.assertNotIn("bad token", json.dumps(out, ensure_ascii=False))

        seen = {}

        class Session:
            def __init__(self, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def request(self, method, url, **kw):
                seen.update(kw, url=url)

                class Resp:
                    status = 200

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *exc):
                        return False

                    async def json(self, content_type=None):
                        return []
                return Resp()

        with mock.patch("aiohttp.ClientSession", Session):
            status, _ = run(A._http(TOKEN)("GET", "/datasets/DsA1/items", {"limit": 5}, None))
        self.assertEqual(status, 200)
        self.assertEqual(seen["headers"], {"Authorization": f"Bearer {TOKEN}"})
        self.assertNotIn(TOKEN, seen["url"] + json.dumps(seen["params"]))
        self.assertFalse(seen["allow_redirects"])


class AtTheDoor(Base):
    def test_items_that_are_not_listings_are_dropped_and_counted(self):
        fake = FakeApify([avito(1, "от 60 000 ₽"), avito(2, "от 70 000 ₽"), avito(3, "от 80 000 ₽"), "x", {}])
        out = self.snap(fake, ["avito"])
        self.assertEqual(out["apify"][0]["items"], 3)
        self.assertEqual(out["apify"][0]["unreadable"], 2)

    def test_most_items_unreadable_means_the_actor_changed(self):
        fake = FakeApify([{"name": "?"}, {"x": 1}, avito(1, "от 60 000 ₽")])
        out = self.snap(fake, ["avito"])
        self.assertNotIn("avito", out["sources"])
        self.assertIn("0.1.107", out["failed"][-1])
        self.assertIn("output changed", out["failed"][-1])

    def test_avito_no_results_is_an_empty_source(self):
        fake = FakeApify([{"_diagnostic": True, "charged": False, "errorCode": "NO_RESULTS"}])
        out = self.snap(fake, ["avito"])
        self.assertIn("avito", out["sources"])
        self.assertEqual(out["sources"]["avito"]["listings"], 0)
        self.assertEqual(out["apify"][0]["unreadable"], 0)
        self.assertFalse(out["failed"])

    def test_avito_sample_is_not_counted_as_a_vacancy(self):
        sample = dict(avito(1, "от 60 000 ₽"), _sample=True, charged=False)
        real = avito(2, "от 70 000 ₽")
        out = self.snap(FakeApify([sample, real]), ["avito"])
        self.assertEqual([row["id"] for row in out["examples"] if row["source"] == "avito"], ["3002"])
        self.assertEqual(out["apify"][0]["items"], 1)

    def test_the_actors_own_failed_rows_are_not_listings(self):
        fake = FakeApify([rabota(1, 90_000, 120_000), {"result_type": "rabota_search", "status": "failed",
                                                        "error_code": "no_results", "error_message": "…"}])
        out = self.snap(fake, ["rabota"])
        self.assertEqual((out["apify"][0]["items"], out["apify"][0]["unreadable"]), (1, 0))


class NoContacts(Base):
    def test_no_contact_of_anyone_leaves_the_module(self):
        fakes = {"avito": FakeApify([avito(1, "от 60 000 ₽", title=f"Менеджер, звоните {PHONE}"),
                                     avito(2, "от 70 000 ₽", seller_type="private", seller="Сидоров Пётр"),
                                     avito(3, "от 70 000 ₽", seller_type="", seller="Сидоров Пётр")]),
                 "rabota": FakeApify([rabota(1, 90_000, 120_000)]),
                 "linkedin": FakeApify([linkedin(1, "$120,000.00/yr - $150,000.00/yr")]),
                 "indeed": FakeApify([indeed(1, {"min": 60000, "max": 72000, "unitOfWork": "YEAR",
                                                 "currencyCode": "USD"})])}
        for board, fake in fakes.items():
            out = self.snap(fake, [board])
            dump = json.dumps(out, ensure_ascii=False)
            for secret in ("000-00-41", MAIL, "Петрова", "Сидоров", "Mustermann", "erika-example", "Jane Example",
                           "ул. Примерная", "0a0a0a0a", "Example St"):
                self.assertNotIn(secret, dump, (board, secret))
        avito_rows = [A.read_avito(avito(1, "от 60 000 ₽")), A.read_avito(avito(2, "от 60 000 ₽", "private")),
                      A.read_avito(avito(3, "от 60 000 ₽", ""))]           # no type: not known to be a company
        self.assertEqual([r["employer"] for r in avito_rows], ["ООО «Пример-Сервис»", "", ""])
        self.assertEqual([r["id"] for r in avito_rows], ["3001", "3002", "3003"])
        self.assertEqual(avito_rows[0]["url"], "https://www.avito.ru/novosibirsk/vakansii/menedzher_3001")
        self.assertEqual(avito_rows[0]["published"], "2026-11-30")


class Pay(Base):
    def test_avito_monthly_roubles_with_net_and_gross_apart(self):
        cases = {"от 60 000 ₽ на руки": (60_000, None, False), "до 80 000 ₽": (None, 80_000, None),
                 "60 000 – 90 000 ₽ за месяц": (60_000, 90_000, None), "75 000 ₽": (75_000, 75_000, None),
                 "от 100 000 ₽ до вычета налогов": (100_000, None, True), "3 000 ₽ за смену": (None, None, None),
                 "500 ₽ в час": (None, None, None), "Зарплата не указана": (None, None, None),
                 "от 1 500 $": (None, None, None)}
        for text_, expected in cases.items():
            self.assertEqual(A.rub_text(text_), expected, text_)
        fake = FakeApify([avito(1, "от 60 000 ₽ на руки"), avito(2, "от 80 000 ₽ на руки"),
                          avito(3, "от 100 000 ₽ до вычета налогов"), avito(4, "3 000 ₽ за смену")])
        out = self.snap(fake, ["avito"])
        self.assertEqual(out["sources"]["avito_net"]["from"]["median"], 70_000)
        self.assertEqual(out["sources"]["avito_gross"]["from"]["median"], 100_000)
        self.assertEqual(out["sources"]["avito"]["with_pay"], 0)            # the shift pay is not monthly
        self.assertIn("| Авито Работа, на руки |", out["table"])

    def test_abroad_a_row_per_currency_a_years_sum_by_twelve_and_no_hourly_pay(self):
        self.assertEqual(A.abroad_text("$120,000.00/yr - $150,000.00/yr"), (10_000, 12_500, "$"))
        self.assertEqual(A.abroad_text("€4,500/mo"), (4_500, 4_500, "EUR"))
        self.assertEqual(A.abroad_text("€60K/yr - €72K/yr"), (5_000, 6_000, "EUR"))
        self.assertEqual(A.abroad_text("$50/hr"), (None, None, "RUB"))
        fake = FakeApify([linkedin(1, "$120,000.00/yr - $150,000.00/yr"), linkedin(2, "€60K/yr - €72K/yr"),
                          linkedin(3, "$50/hr"), linkedin(4, "")])
        out = self.snap(fake, ["linkedin"], where=A.Where(abroad="Berlin, Germany"))
        self.assertEqual(out["sources"]["linkedin $"]["from"]["median"], 10_000)
        self.assertEqual(out["sources"]["linkedin EUR"]["to"]["median"], 6_000)
        self.assertEqual(out["sources"]["linkedin"]["listings"], 2)        # hourly and none: listings, no pay
        self.assertIn("10 000 $", out["table"])
        self.assertIn("LinkedIn, EUR в месяц", out["table"])
        fake = FakeApify([indeed(1, {"min": 60000, "max": 72000, "unitOfWork": "YEAR", "currencyCode": "USD"}),
                          indeed(2, {"min": 30, "max": 40, "unitOfWork": "HOUR", "currencyCode": "USD"})])
        out = self.snap(fake, ["indeed"])
        self.assertEqual(out["sources"]["indeed USD"]["from"], {"n": 1, "median": 5_000, "min": 5_000,
                                                                "max": 5_000})
        self.assertEqual(out["sources"]["indeed"]["listings"], 1)

    def test_dollars_of_other_countries_are_not_us_dollars(self):
        for pay, expected in (("CA$120,000.00/yr - CA$144,000.00/yr", (10_000, 12_000, "CAD")),
                               ("C$6,000/mo", (6_000, 6_000, "CAD")), ("A$120,000/yr", (10_000, 10_000, "AUD")),
                               ("AU$120,000/yr", (10_000, 10_000, "AUD")), ("NZ$120,000/yr", (10_000, 10_000, "NZD")),
                               ("S$6,000/mo", (6_000, 6_000, "SGD")), ("HK$60,000/mo", (60_000, 60_000, "HKD")),
                               ("US$120,000/yr", (10_000, 10_000, "$")), ("$120,000/yr", (10_000, 10_000, "$")),
                               ("Q$120,000/yr", (None, None, "RUB")),
                               ("Up to $120,000/yr", (10_000, 10_000, "$")), ("Salary $6,000/mo", (6_000, 6_000, "$")),
                               ("PAY $6,000/mo", (6_000, 6_000, "$")), ("USD $6,000/mo", (6_000, 6_000, "$")),
                               ("CAD $6000/mo", (6_000, 6_000, "CAD")), ("6000 $ CAD /mo", (6_000, 6_000, "CAD")),
                               ("$6,000 CAD/mo", (6_000, 6_000, "CAD"))):
            self.assertEqual(A.abroad_text(pay), expected, pay)
        fake = FakeApify([linkedin(1, "$120,000/yr"), linkedin(2, "CA$240,000/yr")])
        out = self.snap(fake, ["linkedin"], where=A.Where(abroad="Toronto, Canada"))
        self.assertEqual(out["sources"]["linkedin $"]["from"], {"n": 1, "median": 10_000, "min": 10_000, "max": 10_000})
        self.assertEqual(out["sources"]["linkedin CAD"]["from"]["median"], 20_000)

    def test_hh_table_rows_are_as_before(self):
        out = self.snap(None, [])
        self.assertEqual(list(out["sources"]), ["hh_net", "trudvsem"])
        self.assertIn("| hh.ru, на руки | 1 | 1 |", out["table"])
        self.assertIn("| «Работа России» (отметки нет) | 0 | 0 |", out["table"])


class HHThroughApify(Base):
    def no_sign_in(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return HHClient(HHConfig.from_settings(SETTINGS, Path(tmp.name)))

    def test_with_a_working_sign_in_hh_is_not_collected_through_apify(self):
        fake = FakeApify([hh_apify(1, 90_000, 120_000)])
        out = self.snap(fake, ["hh"])
        self.assertEqual(fake.calls, [])
        self.assertIn("6.1.38", out["failed"][-1])
        self.assertIn("hh_net", out["sources"])

    def test_without_a_sign_in_it_runs_with_the_warning_about_hhs_terms(self):
        fake = FakeApify([hh_apify(1, 90_000, 120_000), hh_apify(2, 100_000, None, gross=True)])
        out = self.snap(fake, ["hh"], client=self.no_sign_in(), area="4")
        [(_, path, params, body)] = fake.started()
        self.assertEqual((path, params["build"]), ("/acts/memo23~hh-ru-scraper/runs", "0.0.86"))
        self.assertEqual(body["area"], "4")
        self.assertIs(body["enrichEmails"], False)
        self.assertEqual(out["sources"]["apify_hh_net"]["from"]["median"], 90_000)
        self.assertEqual(out["sources"]["apify_hh_gross"]["listings"], 1)
        self.assertEqual(out["warnings"], [A.HH_TERMS])
        self.assertIn("6.1.38", out["warnings"][0])
        self.assertNotIn("Примеров", json.dumps(out, ensure_ascii=False))
        self.assertIn("hh.ru через Apify, на руки", out["table"])

    def test_when_hh_fails_for_another_reason_it_does_not_run(self):
        self.hh.fail_next[("GET", "/vacancies")] = (403, {"errors": [{"type": "forbidden"}]})
        fake = FakeApify([hh_apify(1, 90_000, 120_000)])
        out = self.snap(fake, ["hh"])
        self.assertEqual(fake.calls, [])
        self.assertTrue(out["failed"][0].startswith("hh.ru"))
        self.assertIn("another reason", out["failed"][1])
        self.assertNotIn("warnings", out)


class Failures(Base):
    def test_without_a_token_the_other_sources_answer(self):
        out = self.snap(None, ["avito"])
        self.assertIn("hh_net", out["sources"])
        self.assertIn("APIFY_TOKEN", out["failed"][-1])

    def test_apify_refusals_are_explained_without_its_message(self):
        for start, said in (((401, {"error": {"type": "token-not-valid", "message": TOKEN}}), "401"),
                            ((402, {"error": {"type": "not-enough-usage-to-run-paid-actor", "message": "x"}}),
                             "next monthly cycle"),
                            ((404, {"error": {"type": "record-not-found", "message": "x"}}), "update hermes-recruiter"),
                            ((500, "<html>oops</html>"), "Apify answered 500")):
            out = self.snap(FakeApify([], start=start), ["avito"])
            self.assertIn(said, out["failed"][-1], start)
            self.assertNotIn(TOKEN, json.dumps(out, ensure_ascii=False))
            self.assertIn("hh_net", out["sources"])

    def test_a_network_failure_is_a_note(self):
        async def down(*args):
            raise A.ApifyError("Apify could not be reached (ClientConnectorError)")
        out = self.snap(down, ["rabota"])
        self.assertIn("could not be reached", out["failed"][-1])

    def test_a_run_still_going_at_the_deadline_is_aborted_and_what_it_got_is_kept(self):
        fake = FakeApify([avito(1, "от 60 000 ₽")], statuses=["RUNNING"] * 20)
        ticks = iter(range(0, 10_000, 100))
        account = A.Apify(TOKEN, 0.25, request=fake, clock=lambda: next(ticks), deadline=300)
        out = run(M.snapshot(self.client, "менеджер", fetch=tv_fetch([]), boards=["avito"], apify=account))
        self.assertTrue(fake.aborted)
        self.assertEqual(out["apify"][0]["status"], "ABORTED")
        self.assertEqual(out["apify"][0]["items"], 1)

    def flaky(self, fake, failures):
        """Apify answers each path of `failures` with the errors listed first, then as usual."""
        now = [0.0]

        async def request(method, path, params, body):
            now[0] += 1
            for part, errors in failures.items():
                if part in path and errors:
                    error = errors.pop(0)
                    if isinstance(error, Exception):
                        raise error
                    return error, None
            return await fake(method, path, params, body)
        return A.Apify(TOKEN, 0.25, request=request, clock=lambda: now[0], deadline=60)

    def test_a_failing_poll_or_read_does_not_lose_a_paid_run(self):
        fake = FakeApify([avito(1, "от 60 000 ₽")])
        account = self.flaky(fake, {"/actor-runs/": [502, A.ApifyError("Apify could not be reached (TimeoutError)"), 429],
                                    "/datasets/": [503]})
        out = run(M.snapshot(self.client, "менеджер", fetch=tv_fetch([]), boards=["avito"], apify=account))
        self.assertEqual((out["apify"][0]["status"], out["apify"][0]["items"]), ("SUCCEEDED", 1))
        self.assertEqual(len(fake.started()), 1)                      # paid once

    def test_polls_that_fail_to_the_deadline_abort_the_run_and_read_what_it_got(self):
        fake = FakeApify([avito(1, "от 60 000 ₽")])
        errors = [502] * 500
        inner = self.flaky(fake, {})

        async def request(method, path, params, body):
            if method == "GET" and path.startswith("/actor-runs/"):
                inner.clock()
                await inner._request("GET", "/actor-runs/RunA1", {}, None)      # time goes
                return errors.pop(0), None
            return await inner._request(method, path, params, body)
        account = A.Apify(TOKEN, 0.25, request=request, clock=inner.clock, deadline=60)
        out = run(M.snapshot(self.client, "менеджер", fetch=tv_fetch([]), boards=["avito"], apify=account))
        self.assertTrue(fake.aborted)
        self.assertEqual((out["apify"][0]["status"], out["apify"][0]["items"]), ("ABORTED", 1))

    def test_a_poll_that_hangs_is_cut_near_the_deadline(self):
        fake, seen = FakeApify([avito(1, "от 60 000 ₽")]), []

        async def request(method, path, params, body):
            if method == "GET" and path.startswith("/actor-runs/"):
                seen.append(params["waitForFinish"])
                await asyncio.sleep(30)                                 # the connection hangs past waitForFinish
            return await fake(method, path, params, body)
        with mock.patch.object(A, "POLL_GRACE_S", 0.05, create=True):
            account, started = A.Apify(TOKEN, 0.25, request=request, deadline=1), time.monotonic()
            out = run(M.snapshot(self.client, "менеджер", fetch=tv_fetch([]), boards=["avito"], apify=account))
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual((out["apify"][0]["status"], out["apify"][0]["items"]), ("ABORTED", 1))

    def test_a_token_refused_mid_run_is_told_at_once(self):
        fake = FakeApify([avito(1, "от 60 000 ₽")])
        out = run(M.snapshot(self.client, "менеджер", fetch=tv_fetch([]), boards=["avito"],
                             apify=self.flaky(fake, {"/actor-runs/": [401]})))
        self.assertIn("401", out["failed"][-1])

    def test_a_failed_run_with_nothing_is_a_note(self):
        out = self.snap(FakeApify([], statuses=["FAILED"]), ["avito"])
        self.assertIn("FAILED", out["failed"][-1])


class Settings(unittest.TestCase):
    def test_token_and_cap_from_the_settings(self):
        self.assertIsNone(A.from_settings({}.get))
        self.assertEqual(A.from_settings({"APIFY_TOKEN": TOKEN}.get).max_usd, 0.25)
        self.assertEqual(A.from_settings({"APIFY_TOKEN": TOKEN, "RECRUITER_APIFY_MAX_USD": "0,1"}.get).max_usd, 0.1)
        for bad in ("abc", "0", "-1", "1000"):
            with self.assertRaises(A.ApifyError, msg=bad):
                A.from_settings({"APIFY_TOKEN": TOKEN, "RECRUITER_APIFY_MAX_USD": bad}.get)

    def test_apify_token_is_read_from_the_data_folder_and_the_environment(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("APIFY_TOKEN", None)
            (Path(tmp) / ".env").write_text(f"APIFY_TOKEN={TOKEN}\nOTHER_TOKEN=x\n", encoding="utf-8")
            settings = load_settings(Path(tmp))
            self.assertEqual(settings.get("APIFY_TOKEN"), TOKEN)
            self.assertNotIn("OTHER_TOKEN", settings)
            os.environ["APIFY_TOKEN"] = "from-env"
            self.assertEqual(load_settings(Path(tmp))["APIFY_TOKEN"], "from-env")


class McpApify(McpBase):
    def test_the_tool_takes_the_boards_and_gives_the_rows(self):
        self.hh.search_items = [hh_item(1, 100_000, 150_000)]
        fake = FakeApify([avito(1, "от 60 000 ₽ на руки")])
        tokens = []
        with mock.patch.dict(os.environ, {"APIFY_TOKEN": TOKEN}), \
                mock.patch.object(A, "_http", lambda token: tokens.append(token) or fake), \
                mock.patch.object(M, "_fetch", tv_fetch([])):
            [out] = self.calls(("recruiter_market", {"text": "менеджер по продажам", "boards": ["avito"],
                                                     "avito_city": "novosibirsk", "apify_limit": 10}))
        data = self.data(out)
        self.assertEqual(tokens, [TOKEN])
        self.assertEqual(data["sources"]["avito_net"]["listings"], 1)
        self.assertEqual(data["apify"][0]["build"], "0.1.107")
        self.assertEqual(fake.started()[0][3]["maxItems"], 10)
        self.assertNotIn(TOKEN, text(out))

    def test_a_bad_cap_setting_is_explained(self):
        with mock.patch.dict(os.environ, {"APIFY_TOKEN": TOKEN, "RECRUITER_APIFY_MAX_USD": "много"}):
            [out] = self.calls(("recruiter_market", {"text": "менеджер", "boards": ["avito"]}))
        self.assertTrue(out.is_error)
        self.assertIn("RECRUITER_APIFY_MAX_USD", text(out))


class HermesApify(HermesBase):
    def test_the_tool_takes_the_boards_and_gives_the_rows(self):
        self.hh.search_items = [hh_item(1, 100_000, 150_000)]
        self.hermes.secrets["APIFY_TOKEN"] = TOKEN
        fake = FakeApify([rabota(1, 90_000, 120_000)])
        with mock.patch.object(A, "_http", lambda token: fake), mock.patch.object(M, "_fetch", tv_fetch([])):
            out = self.hermes.call("recruiter_market", {"text": "менеджер по продажам", "boards": ["rabota"],
                                                        "rabota_region_id": 3})
        self.assertEqual(out["sources"]["rabota"]["from"]["median"], 90_000, out)
        self.assertEqual(fake.started()[0][3]["regionId"], 3)
        self.assertNotIn("Петрова", json.dumps(out, ensure_ascii=False))

    def test_doctor_names_the_apify_setup(self):
        self.hermes.secrets["APIFY_TOKEN"] = TOKEN
        out = self.hermes.call("recruiter_doctor", {})
        report = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
        self.assertIn("Apify: APIFY_TOKEN", report)
        self.assertNotIn(TOKEN, report)


class Doctor(unittest.TestCase):
    def test_doctor_names_the_apify_setup_and_a_bad_cap(self):
        from recruiter import doctor
        with tempfile.TemporaryDirectory() as tmp:
            cfg = HHConfig.from_settings(SETTINGS, Path(tmp))
            _, lines = doctor.run(cfg, settings={"APIFY_TOKEN": TOKEN})
            self.assertTrue(any("Apify: токен задан, потолок $0.25" in line for line in lines), lines)
            self.assertNotIn(TOKEN, "\n".join(lines))
            _, lines = doctor.run(cfg, settings={"APIFY_TOKEN": TOKEN, "RECRUITER_APIFY_MAX_USD": "x"})
            self.assertTrue(any(line.startswith("⚠️ Apify") for line in lines), lines)
            _, lines = doctor.run(cfg, settings={})
            self.assertFalse(any("Apify" in line for line in lines))


if __name__ == "__main__":
    unittest.main()


class CodexReview(Base):
    """Codex's review of 06.12 (findings 1–4, 9): the money cap is never above the setting; the run is not passed off
    as read-only, and the hh warning and the spend are there even when reading its listings fails; the deadline bounds
    the waiting and an abort Apify did not confirm is not called «aborted»; one odd row is one unreadable row;
    the documented prices are the ones the estimate uses."""

    def test_the_money_cap_sent_to_apify_is_never_above_the_setting(self):
        for setting, sent in ((0.019, "0.01"), (0.129, "0.12"), (0.1, "0.10")):     # twice the estimate: $0.13
            fake = FakeApify([avito(1, "от 60 000 ₽")])
            out = self.snap(fake, ["avito"], max_usd=setting, limit=200)
            [(_, _, params, _)] = fake.started()
            self.assertEqual(params["maxTotalChargeUsd"], sent, setting)
            self.assertLessEqual(float(params["maxTotalChargeUsd"]), setting)
            self.assertEqual(out["apify"][0]["cap_usd"], float(sent))
        with self.assertRaises(A.ApifyError):
            A.from_settings({"APIFY_TOKEN": TOKEN, "RECRUITER_APIFY_MAX_USD": "0.005"}.get)   # no cent to cap at

    def test_the_mcp_tool_that_may_start_a_paid_run_is_not_read_only(self):
        from recruiter.mcp.server import build_server
        from recruiter.service import RecruiterService
        server = build_server(RecruiterService(HHConfig.from_settings(SETTINGS, self.home)))
        tools = {t.name: t for t in run(server.list_tools())}
        self.assertFalse(tools["recruiter_market"].annotations.read_only_hint)

    def no_sign_in(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return HHClient(HHConfig.from_settings(SETTINGS, Path(tmp.name)))

    def test_the_hh_warning_and_the_spend_come_even_when_the_listings_cannot_be_read(self):
        fake = FakeApify([hh_apify(1, 90_000, 120_000)], items_status=500)
        out = self.snap(fake, ["hh"], client=self.no_sign_in())
        self.assertEqual(out["warnings"], [A.HH_TERMS])
        [spent] = out["apify"]
        self.assertEqual((spent["board"], spent["items"]), ("hh", 0))
        self.assertGreater(spent["cap_usd"], 0)
        self.assertIn("estimate_usd", spent)
        self.assertIn("could be spent", out["failed"][-1])

    def test_the_deadline_bounds_the_wait_of_every_poll(self):
        now = [0.0]
        fake = FakeApify([avito(1, "от 60 000 ₽")], statuses=["RUNNING"] * 50)
        polls = []

        async def request(method, path, params, body):
            if path.startswith("/actor-runs/") and method == "GET":
                polls.append(params["waitForFinish"])
                now[0] += params["waitForFinish"]                    # Apify holds the poll that long
            return await fake(method, path, params, body)
        account = A.Apify(TOKEN, 0.25, request=request, clock=lambda: now[0], deadline=150)
        run(M.snapshot(self.client, "менеджер", fetch=tv_fetch([]), boards=["avito"], apify=account))
        self.assertEqual(polls, [60, 60, 30])                          # 150 s and not a second more
        self.assertLessEqual(now[0], 150)
        self.assertTrue(fake.aborted)

    def test_an_abort_apify_did_not_confirm_is_not_called_aborted(self):
        fake = FakeApify([avito(1, "от 60 000 ₽")], statuses=["RUNNING"] * 20)

        async def request(method, path, params, body):
            if path.endswith("/abort"):
                await fake(method, path, params, body)
                return 500, {"error": {"type": "internal-server-error"}}
            return await fake(method, path, params, body)
        ticks = iter(range(0, 10_000, 100))
        account = A.Apify(TOKEN, 0.25, request=request, clock=lambda: next(ticks), deadline=300)
        out = run(M.snapshot(self.client, "менеджер", fetch=tv_fetch([]), boards=["avito"], apify=account))
        self.assertNotEqual(out["apify"][0]["status"], "ABORTED")
        self.assertIn("abort was not confirmed", out["apify"][0]["note"])

    def test_one_odd_row_is_one_unreadable_row_and_the_rest_stays(self):
        odd = {"title": "Менеджер", "salary": {"mode": 1}}
        fake = FakeApify([hh_apify(1, 90_000, 120_000), odd, hh_apify(2, 100_000, 130_000)])
        out = self.snap(fake, ["hh"], client=self.no_sign_in())
        self.assertEqual((out["apify"][0]["items"], out["apify"][0]["unreadable"]), (2, 1))
        self.assertIn("trudvsem", out["sources"])

    def test_the_documented_price_of_every_actor_is_the_one_the_estimate_uses(self):
        doc = (Path(__file__).resolve().parents[1] / "docs" / "setup" / "apify.md").read_text(encoding="utf-8")
        for actor in A.ACTORS.values():
            [row] = [line for line in doc.splitlines() if f"`{actor.id}`" in line and line.startswith("|")]
            per_1000 = round(actor.item_usd * 1000, 4)
            price = (f"${per_1000:g}" if per_1000 >= 1 else f"${per_1000:.2f}").replace(".", ",") + " за 1 000"
            self.assertIn(price, row, actor.id)
