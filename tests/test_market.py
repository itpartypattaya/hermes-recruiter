"""The market for a role (plan v0.4, skill «recruiter-market»): hh's public search and «Работа России», pay by code.

Requirements:
- The pay ranges are computed by the program: medians and quartiles of «от» and «до», monthly roubles only;
  an hourly or a foreign-currency listing does not count; hh's «до вычета» and «на руки» are counted apart.
- «Работа России» gives contact persons of employers: none of them is kept.
- hh is read at most two pages of 100; one source failing leaves the other with a note; both failing is an
  explained error; an empty role is refused.
- MCP recruiter_market and Hermes recruiter_market give the same table, saying the ranges are from listings.
No network: fake hh, a fake «Работа России».
"""
import asyncio
import json
import unittest
import unittest.mock

from recruiter.market import snapshot as M
from tests._fakehh import FakeHH, install
from tests.test_assess_tools import HermesBase, McpBase, text


def hh_item(n, low=None, high=None, currency="RUR", gross=False, mode="MONTH", employer="ООО «Пример»"):
    pay = None if low is None and high is None else {"from": low, "to": high, "currency": currency, "gross": gross,
                                                      "mode": {"id": mode}}
    return {"name": f"Менеджер по продажам {n}", "employer": {"name": employer}, "area": {"name": "Москва"},
            "salary_range": pay, "alternate_url": f"https://hh.ru/vacancy/{n}", "published_at": "2026-12-01T10:00:00+0300"}


def tv_item(n, low, high, currency="«руб.»"):
    return {"vacancy": {"job-name": f"Менеджер {n}", "salary_min": low, "salary_max": high, "currency": currency,
                        "region": {"name": "Брянская область"}, "company": {"name": "АО «Пример-Завод»"},
                        "contact_person": "Иванова Мария", "contact_list": [{"contact_type": "Телефон",
                                                                             "contact_value": "+7 (000) 000-00-31"}],
                        "vac_url": f"https://trudvsem.ru/vacancy/card/{n}", "creation-date": "2026-11-30"}}


def tv_fetch(items, fail=False):
    seen = []

    async def fetch(url):
        seen.append(url)
        if fail:
            raise M.MarketError("«Работа России» answered 503")
        return {"status": "200", "results": {"vacancies": items}}
    fetch.seen = seen
    return fetch


class Stats(unittest.TestCase):
    def test_only_monthly_roubles_count_and_net_gross_apart(self):
        items = [M.from_hh(hh_item(1, 100_000, 150_000)), M.from_hh(hh_item(2, 120_000, None, gross=True)),
                 M.from_hh(hh_item(3, 2_000, 3_000, currency="USD")), M.from_hh(hh_item(4, 500, 900, mode="HOUR")),
                 M.from_hh(hh_item(5)), M.from_hh(hh_item(6, 80_000, 110_000))]
        s = M.summarise(items)
        self.assertEqual((s["listings"], s["with_pay"]), (6, 3))
        self.assertEqual(s["from"], {"n": 3, "median": 100_000, "min": 80_000, "max": 120_000})
        self.assertEqual(s["to"]["median"], 130_000)

    def test_quartiles_from_four_listings(self):
        q = M._quartiles([100, 200, 300, 400, 500])
        self.assertEqual((q["q1"], q["median"], q["q3"]), (150, 300, 450))

    def test_no_contact_of_an_employer_is_kept(self):
        listing = M.from_trudvsem(tv_item(1, 70_000, 100_000))
        self.assertNotIn("Иванова", json.dumps(listing, ensure_ascii=False))
        self.assertNotIn("000-00-31", json.dumps(listing, ensure_ascii=False))
        self.assertEqual((listing["from"], listing["to"]), (70_000, 100_000))


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.hh = FakeHH()
        install(self, self.hh)
        import tempfile
        from pathlib import Path

        from recruiter.boards.hh.oauth import HHConfig
        from recruiter.boards.hh.client import HHClient
        from tests.test_assess_tools import SETTINGS
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}), encoding="utf-8")
        self.client = HHClient(HHConfig.from_settings(SETTINGS, home))

    def run_snapshot(self, fetch, **kw):
        return asyncio.run(M.snapshot(self.client, kw.pop("text", "менеджер по продажам"), fetch=fetch, **kw))

    def test_both_sources_with_the_table(self):
        self.hh.search_items = [hh_item(n, 100_000 + n * 1000, 150_000) for n in range(250)]
        fetch = tv_fetch([tv_item(1, 70_000, 100_000), tv_item(2, 80_000, 120_000)])
        out = self.run_snapshot(fetch, area="1")
        self.assertEqual(out["sources"]["hh_net"]["listings"], 200)           # two pages of 100, not all 250
        self.assertEqual([s.get("area") for s in self.hh.searches], ["1", "1"])
        self.assertEqual(out["sources"]["trudvsem"]["from"]["median"], 75_000)
        self.assertIn("«Работа России»", out["table"])
        self.assertIn("не из фактических зарплат", out["table"])
        self.assertEqual(out["failed"], [])

    def test_one_source_failing_leaves_the_other_and_both_failing_is_explained(self):
        self.hh.search_items = [hh_item(1, 100_000, 150_000)]
        out = self.run_snapshot(tv_fetch([], fail=True))
        self.assertEqual(list(out["sources"]), ["hh_net"])
        self.assertEqual(out["failed"], ["«Работа России» answered 503"])
        with self.assertRaises(M.MarketError):
            self.run_snapshot(tv_fetch([], fail=True), sources=("trudvsem",))
        with self.assertRaises(M.MarketError):
            self.run_snapshot(tv_fetch([]), text="   ")


class ReviewFindings(Snapshot):
    """Codex's review of the market snapshot."""

    def test_net_and_gross_are_never_one_median(self):
        self.hh.search_items = [hh_item(1, 100_000, None, gross=True), hh_item(2, 60_000, None, gross=False),
                                hh_item(3, 70_000, None, gross=False)]
        out = self.run_snapshot(tv_fetch([]))
        self.assertEqual(out["sources"]["hh_gross"]["from"]["median"], 100_000)
        self.assertEqual(out["sources"]["hh_net"]["from"]["median"], 65_000)
        self.assertIn("hh.ru, до вычета", out["table"])

    def test_a_listing_on_two_pages_counts_once(self):
        items = [hh_item(n, 60_000, None) for n in range(100)] + [hh_item(5, 60_000, None)]
        self.hh.search_items = items
        out = self.run_snapshot(tv_fetch([]))
        self.assertEqual(out["sources"]["hh_net"]["listings"], 100)

    def test_a_failing_hh_or_a_failed_answer_of_the_other_is_a_note_not_a_crash_or_a_zero(self):
        self.hh.fail_next[("GET", "/vacancies")] = (403, {"errors": [{"type": "forbidden"}]})
        out = self.run_snapshot(tv_fetch([tv_item(1, 70_000, 100_000)]))
        self.assertEqual(list(out["sources"]), ["trudvsem"])
        self.assertTrue(out["failed"][0].startswith("hh.ru"))

        async def broken(url):
            return {"status": "500", "results": {}}
        self.hh.search_items = [hh_item(1, 100_000, 150_000)]
        out = self.run_snapshot(broken)
        self.assertEqual(list(out["sources"]), ["hh_net"])
        self.assertIn("500", out["failed"][0])

    def test_a_success_without_a_list_is_a_note_unless_it_says_there_are_none(self):
        """Codex's recheck: «Работа России» answering 200 without results.vacancies is not «no vacancies» — unless
        its meta says the total is 0."""
        self.hh.search_items = [hh_item(1, 100_000, 150_000)]

        async def no_list(url):
            return {"status": "200", "meta": {"total": 12}, "results": {}}
        out = self.run_snapshot(no_list)
        self.assertEqual(list(out["sources"]), ["hh_net"])
        self.assertIn("format", out["failed"][0])

        async def none_found(url):
            return {"status": "200", "meta": {"total": 0}, "results": {}}
        out = self.run_snapshot(none_found)
        self.assertEqual((out["failed"], out["sources"]["trudvsem"]["listings"]), ([], 0))

    def test_odd_fields_and_a_phone_in_a_title(self):
        listing = M.from_trudvsem({"vacancy": {"job-name": "Менеджер, звоните +7 (000) 000-00-31",
                                               "company": "АО Пример", "region": "Тула", "salary_min": 50_000}})
        self.assertEqual((listing["employer"], listing["area"]), ("АО Пример", "Тула"))
        self.assertNotIn("000-00-31", listing["title"])

    def test_trudvsem_region_rejects_path_traversal(self):
        with self.assertRaises(M.MarketError):
            asyncio.run(M.trudvsem_listings("продажи", region="../../other", fetch=tv_fetch([])))

    def test_hermes_sign_in_errors_are_told_apart_by_kind_not_by_name(self):
        # Hermes's own errors and any narrower one it may add later: a sign-in down for now is a failure of hh this
        # time; a request Hermes will not route is «no hh here», and the table goes on with the other boards
        from recruiter.boards.hh.client import BrokenAnswer
        from recruiter.hermes.auth import NotRouted, SignInUnavailable

        class NotRoutedForProfile(NotRouted):
            pass

        class RefreshTimedOut(SignInUnavailable):
            pass

        def listings(exc):
            class BrokenClient:
                async def search_vacancies(self, params):
                    raise exc

            asyncio.run(M.hh_listings(BrokenClient(), "продажи"))

        # …and so is an answer cut short: the table goes on with the other boards
        for exc in (SignInUnavailable("temporary refresh failure"), RefreshTimedOut("timeout"),
                    BrokenAnswer("not whole")):
            with self.subTest(exc=type(exc).__name__):
                with self.assertRaises(M.MarketError) as ctx:
                    listings(exc)
                self.assertNotIsInstance(ctx.exception, M.NoHHAccess)
        for exc in (NotRouted("not routed"), NotRoutedForProfile("not routed")):
            with self.subTest(exc=type(exc).__name__), self.assertRaises(M.NoHHAccess):
                listings(exc)

class McpMarket(McpBase):
    def test_the_tool_gives_the_table(self):
        self.hh.search_items = [hh_item(1, 100_000, 150_000)]
        with unittest.mock.patch.object(M, "_fetch", tv_fetch([tv_item(1, 70_000, 100_000)])):
            [out] = self.calls(("recruiter_market", {"text": "менеджер по продажам", "area_id": "1"}))
        data = self.data(out)
        self.assertIn("hh.ru", data["table"])
        self.assertEqual(data["sources"]["trudvsem"]["listings"], 1)
        self.assertNotIn("Иванова", text(out))


class HermesMarket(HermesBase):
    def test_the_tool_gives_the_table(self):
        self.hh.search_items = [hh_item(1, 100_000, 150_000)]
        with unittest.mock.patch.object(M, "_fetch", tv_fetch([], fail=True)):
            out = self.hermes.call("recruiter_market", {"text": "менеджер по продажам"})
        self.assertEqual(out["sources"]["hh_net"]["with_pay"], 1, out)
        self.assertTrue(out["failed"])


if __name__ == "__main__":
    unittest.main()
