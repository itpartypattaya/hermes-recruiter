"""Facts and references (plan v0.3.2).

Requirements:
- Employers are checked in the register (DaData) and the result claims only what was checked: one legal entity
  and how its life overlaps the job («даты совместимы», «частично»); «расхождение» only for an entity tied to the
  job by an INN/OGRN the human gave and not existing at all during the period — one match by name that did not
  exist then is «сверьте ИНН», not a verdict.
- Several legal entities of the same name (other regions) are a list of up to five, no verdict; branches of one
  entity (one OGRN) are one entity. No match by name asks for the INN/OGRN; a renamed company is found by its INN.
- An individual entrepreneur is never looked up by a person's name. Only company names and INN/OGRN go out —
  never the candidate's name. No key: «не проверялось», nothing sent; a failing service: «недоступна».
- An hh resume gives its places of work and dates and the employer's hh page; for a file the human lists them.
- References: nothing is drafted or noted for a referee without the recruiter's record of the candidate's consent
  (what for, how given); the request is a text the human sends; the noted answer appears in the candidate summary
  apart, dated, «со слов рекомендателя», and is gone after deletion or 180 days; another hh account sees none.
- Both shells offer the tools; a candidate from a file needs no hh settings.
"""
import asyncio
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.state import State
from recruiter.service import RecruiterService
from recruiter.verify import companies as V
from recruiter.verify.references import References, ReferenceError_
from tests._fakehh import FakeHH, R1, fixture, install
from tests.test_assess_tools import SETTINGS, HermesBase, McpBase, as_json, summary_answer


def inn(n: int, region: int = 77) -> str:
    """A synthetic INN, built here so no 10-digit number stands in the source."""
    return f"{region}{n:08d}"


def ms(year: int, month: int = 1) -> int:
    return int(datetime(year, month, 1, tzinfo=timezone.utc).timestamp() * 1000)


def party(name, inn, ogrn, region="г Москва", reg=(2010, 1), liq=None, branch=False, kind="LEGAL", director="Иванов И И",
          city="Москва", status=None):
    return {"value": name, "data": {"name": {"short_with_opf": name}, "inn": inn, "ogrn": ogrn,
                                    "branch_type": "BRANCH" if branch else "MAIN", "type": kind,
                                    "state": {"status": status or ("LIQUIDATED" if liq else "ACTIVE"),
                                              "registration_date": ms(*reg),
                                              "liquidation_date": ms(*liq) if liq else None},
                                    "address": {"data": {"region_with_type": region, "city": city}},
                                    "management": {"name": director, "post": "ГЕНЕРАЛЬНЫЙ ДИРЕКТОР"}}}


class FakeDadata:
    def __init__(self, by_name=None, by_id=None, fail=False):
        self.by_name, self.by_id, self.fail = by_name or {}, by_id or {}, fail
        self.asked = []

    async def __call__(self, url, body):
        self.asked.append((url, body))
        if self.fail:
            raise V.Unavailable("DaData answered 429")
        table = self.by_id if url == V.FIND else self.by_name
        return {"suggestions": table.get(body["query"], [])}


def run(coro):
    return asyncio.run(coro)


def job(company, start="2018-03-01", end="2021-05-31", identifier="", area=""):
    return V.Job(company, start, end, area, identifier)


class Companies(unittest.TestCase):
    def check(self, jobs, dadata):
        return run(V.check(jobs, dadata))

    def test_one_entity_and_how_its_life_overlaps_the_job(self):
        d = FakeDadata(by_name={"ООО «Пример»": [party("ООО «ПРИМЕР»", inn(1), "1027700000001")],
                                "ООО «Поздний»": [party("ООО \"ПОЗДНИЙ\"", inn(2), "1027700000002", reg=(2020, 1))],
                                "ООО «Былой»": [party("ООО «Былой»", inn(3), "1027700000003", reg=(2005, 1),
                                                       liq=(2015, 6))]})
        rows = self.check([job("ООО «Пример»"), job("ООО «Поздний»"), job("ООО «Былой»")], d)
        self.assertEqual([r["status"] for r in rows], ["compatible", "partial", "outside"])
        self.assertIn("сверьте ИНН", V.STATUSES["outside"])                    # by name: never «расхождение»

    def test_a_mismatch_only_for_an_inn_the_human_gave(self):
        d = FakeDadata(by_id={inn(3): [party("ООО «Былой»", inn(3), "1027700000003", reg=(2005, 1),
                                                    liq=(2015, 6))]})
        [row] = self.check([job("ООО «Былой»", identifier=inn(3))], d)
        self.assertEqual(row["status"], "mismatch")
        self.assertEqual(d.asked[0][0], V.FIND)

    def test_namesakes_are_a_list_and_branches_are_one_entity(self):
        namesakes = [party("ООО «Ромашка»", inn(n), f"10277000000{n:02d}", region=r)
                     for n, r in enumerate(("г Москва", "Новосибирская обл", "Респ Татарстан", "Пермский край",
                                            "Омская обл", "Тульская обл", "г Санкт-Петербург"), 10)]
        branches = [party("ООО «Вектор»", inn(20), "1027700000020"),
                    party("ООО «Вектор»", inn(20), "1027700000020", region="Тульская обл", branch=True)]
        d = FakeDadata(by_name={"ООО «Ромашка»": namesakes, "ООО «Вектор»": branches})
        many, one = self.check([job("ООО «Ромашка»"), job("ООО «Вектор»")], d)
        self.assertEqual((many["status"], len(many["candidates"]), many["more"]), ("ambiguous", 5, 2))
        self.assertEqual(one["status"], "compatible")
        self.assertIn("и ещё 2", V.report([many, one]))

    def test_not_found_asks_for_the_inn_and_a_renamed_company_is_found_by_it(self):
        d = FakeDadata(by_id={inn(30): [party("ООО «Новое имя»", inn(30), "1027700000030")]})
        lost, renamed = self.check([job("ООО «Старое имя»"), job("ООО «Старое имя»", identifier=inn(30))], d)
        self.assertEqual(lost["status"], "not_found")
        self.assertIn("ИНН или ОГРН", V.STATUSES["not_found"])
        self.assertEqual((renamed["status"], renamed["entity"]["name"]), ("compatible", "ООО «Новое имя»"))

    def test_an_entrepreneur_is_never_looked_up_by_a_name(self):
        d = FakeDadata()
        [row] = self.check([job("ИП Сидоров Пётр Петрович")], d)
        self.assertEqual((row["status"], d.asked), ("needs_id", []))

    def test_no_key_and_a_failing_service_are_not_results(self):
        async def no_key(url, body):
            return None
        self.assertEqual(self.check([job("ООО «Пример»")], no_key)[0]["status"], "not_checked")
        self.assertEqual(self.check([job("ООО «Пример»")], FakeDadata(fail=True))[0]["status"], "unavailable")

    def test_only_company_names_go_out(self):
        hh = FakeHH()
        install(self, hh)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}), encoding="utf-8")
        service = RecruiterService(HHConfig.from_settings(SETTINGS, home))
        resume = fixture("resume_full.json")
        d = FakeDadata(by_name={"ООО «Рестософт-Пример»": [party("ООО «Рестософт-Пример»", inn(1, 54),
                                                                "1025400000001", reg=(2015, 1), city="Новосибирск")]})
        out = run(V.verify(service.client, "key", resume_id=R1, ask=d))
        self.assertEqual(out["jobs"][0]["status"], "compatible")
        sent = json.dumps(d.asked, ensure_ascii=False)
        for secret in (resume["first_name"], resume["last_name"], "candidate@example.com"):
            self.assertNotIn(secret, sent)
        self.assertIn("Справка по реестру", out["report"])

    def test_a_file_needs_the_places_of_work_from_the_human(self):
        jobs = V.jobs_from_list([{"company": "ООО «Пример»", "period": "03.2018 — 05.2021", "inn": inn(1)},
                                 {"company": "ООО «Ещё»", "period": "2015 — 2018"}])
        self.assertEqual([(j.start, j.end, j.identifier) for j in jobs],
                         [("2018-03-01", "2021-05-31", inn(1)), ("2015-01-01", "2018-12-31", "")])
        with self.assertRaises(V.VerifyError):
            V.jobs_from_list([{"company": "ООО «Пример»", "period": "давно"}])
        with self.assertRaises(V.VerifyError):
            self.check([job(f"ООО «{n}»") for n in range(13)], FakeDadata())
        with self.assertRaises(V.VerifyError):
            self.check([job("ООО «Пример»", identifier="123")], FakeDadata())


class RefBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}), encoding="utf-8")
        self.hh = FakeHH()
        install(self, self.hh)
        self.state = State(home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.now = 1_800_000_000.0
        self.service = RecruiterService(HHConfig.from_settings(SETTINGS, home), state=self.state)
        self.r = References(self.service.client, self.state, clock=lambda: self.now)


class Referees(RefBase):
    def test_nothing_without_the_candidates_consent(self):
        with self.assertRaises(ReferenceError_):
            run(self.r.request("Мария Пример", resume_id=R1))
        with self.assertRaises(ReferenceError_):
            run(self.r.note("Мария Пример", "Хороший сотрудник.", resume_id=R1))
        with self.assertRaises(ReferenceError_):
            run(self.r.consent("Мария Пример", "РОП", "", resume_id=R1))       # how the candidate agreed is required

    def test_consent_request_note_and_deletion(self):
        run(self.r.consent("Мария Пример", "вакансия РОП", "согласие в чате hh 05.12", resume_id=R1,
                           organization="ООО «Пример»"))
        draft = run(self.r.request("Мария Пример", resume_id=R1))
        self.assertIn("Мария Пример", draft["text"])
        self.assertIn("вакансия РОП", draft["text"])                         # the purpose of that consent
        self.assertEqual(self.hh.writes, [])                                  # nothing is sent by the plugin
        run(self.r.note("Мария Пример", "Надёжный, выполнял план.", resume_id=R1))
        [kept] = run(self.r.show(resume_id=R1))["references"]
        self.assertEqual((kept["evidence"], kept["note"]), ("согласие в чате hh 05.12", "Надёжный, выполнял план."))
        self.assertEqual(run(self.r.delete(resume_id=R1))["deleted"], 1)
        self.assertEqual(run(self.r.show(resume_id=R1))["references"], [])

    def test_kept_180_days_and_per_account(self):
        run(self.r.consent("Мария Пример", "РОП", "по телефону", resume_id=R1))
        self.hh.me["employer"]["id"] = "900002"
        self.assertEqual(run(self.r.show(resume_id=R1))["references"], [])
        self.hh.me["employer"]["id"] = fixture("me_employer.json")["employer"]["id"]
        self.now += 181 * 86400
        self.assertEqual(run(self.r.show(resume_id=R1))["references"], [])

    def test_a_candidate_from_a_file_by_label_without_hh(self):
        r = References(None, self.state, clock=lambda: self.now)
        run(r.consent("Пётр Пример", "аналитик", "письмом 01.12", label="Ирина, аналитик"))
        self.assertEqual(len(run(r.show(label="Ирина, аналитик"))["references"]), 1)
        with self.assertRaises(ReferenceError_):
            run(r.show(resume_id=R1))


class ReviewFindings(unittest.TestCase):
    """Codex's review of the company check: nothing stronger than checked, no person's name out."""

    def check(self, jobs, dadata):
        return run(V.check(jobs, dadata))

    def test_a_persons_name_is_never_sent(self):
        d = FakeDadata()
        rows = self.check([job("Иван Примеров (самозанятый)"), job("Примерова Анна Петровна"),
                           job("Фриланс, частные заказы")], d)
        self.assertEqual([r["status"] for r in rows], ["needs_id"] * 3)
        self.assertEqual(d.asked, [])
        self.check([job("ООО «Ромашка» (продажи, руководитель Иван Иванов)")], d)
        self.assertEqual(d.asked[0][1]["query"], "ООО «Ромашка»")             # what is in brackets stays home

    def test_one_match_in_another_region_is_not_found(self):
        d = FakeDadata(by_name={"ООО «Пример»": [party("ООО «Пример»", inn(1), "1027700000001")]})
        [row] = self.check([job("ООО «Пример»", area="Новосибирск")], d)
        self.assertEqual(row["status"], "elsewhere")

    def test_a_card_by_id_must_carry_that_id(self):
        d = FakeDadata(by_id={inn(5): [{}], inn(6): [party("ООО «Другое»", inn(7), "1027700000007")]})
        rows = self.check([job("ООО «Пример»", identifier=inn(5)), job("ООО «Пример»", identifier=inn(6))], d)
        self.assertEqual([r["status"] for r in rows], ["not_found", "not_found"])

    def test_days_count_and_an_undated_liquidation_is_not_a_live_company(self):
        d = FakeDadata(by_name={"ООО «Поздний»": [party("ООО «Поздний»", inn(8), "1027700000008", reg=(2024, 5))],
                                "ООО «Былой»": [party("ООО «Былой»", inn(9), "1027700000009", status="LIQUIDATED")]})
        late, gone = self.check([job("ООО «Поздний»", "2023-01-01", "2024-05-31"), job("ООО «Былой»", "2019-01-01", "")], d)
        self.assertEqual((late["status"], gone["status"]), ("partial", "liquidated_undated"))

    def test_an_hh_job_ends_at_the_end_of_its_month(self):
        [hh_job] = V.jobs_from_hh({"experience": [{"company": "ООО «Поздний»", "start": "2023-01-01",
                                                   "end": "2024-05-01", "area": {"name": "Москва"}}]})
        self.assertEqual((hh_job.start, hh_job.end), ("2023-01-01", "2024-05-31"))
        d = FakeDadata(by_name={"ООО «Поздний»": [party("ООО «Поздний»", inn(8), "1027700000008", reg=(2024, 5))]})
        self.assertEqual(self.check([hh_job], d)[0]["status"], "partial")       # registered within May: overlaps

    def test_periods_written_in_other_ways(self):
        jobs = V.jobs_from_list([{"company": "ООО «А»", "period": "2024-06 — 2024-08"}, {"company": "ООО «Б»", "period": "2024"},
                                 {"company": "ООО «В»", "period": "2019 — по н.в."}])
        self.assertEqual([(j.start, j.end) for j in jobs],
                         [("2024-06-01", "2024-08-31"), ("2024-01-01", "2024-12-31"), ("2019-01-01", "")])
        for bad in ("13.2024", "2024 — 2019", "давно"):
            with self.assertRaises(V.VerifyError, msg=bad):
                V.jobs_from_list([{"company": "ООО «А»", "period": bad}])


class Recheck(unittest.TestCase):
    """Codex's recheck of the review fixes: what it found still partial or new."""

    def check(self, jobs, dadata):
        return run(V.check(jobs, dadata))

    def test_a_persons_name_after_a_company_name_stays_home(self):
        d = FakeDadata()
        [row] = self.check([job("ООО «Пример» — кандидат Иван Примеров")], d)
        self.assertEqual((row["status"], d.asked), ("needs_id", []))
        self.check([job("ООО Рестософт Сервис"), job("ООО «Петров Групп»")], d)   # a quoted name is the company's own
        self.assertEqual([a[1]["query"] for a in d.asked], ["ООО Рестософт Сервис", "ООО «Петров Групп»"])

    def test_a_card_without_a_place_does_not_contradict_and_kirov_is_not_kirovsk(self):
        d = FakeDadata(by_name={
            "ООО «Без адреса»": [party("ООО «Без адреса»", inn(10), "1027700000010", region="", city="")],
            "ООО «Северный»": [party("ООО «Северный»", inn(11), "1027700000011", region="Мурманская обл",
                                     city="Кировск")],
            "ООО «Вятский»": [party("ООО «Вятский»", inn(12), "1027700000012", region="Кировская обл", city="Киров")],
            "ООО «Областной»": [party("ООО «Областной»", inn(13), "1027700000013", region="Кировская обл",
                                      city="Слободской")]})
        rows = self.check([job(name, area="Киров") for name in ("ООО «Без адреса»", "ООО «Северный»", "ООО «Вятский»",
                                                                "ООО «Областной»")], d)
        self.assertEqual([r["status"] for r in rows], ["compatible", "elsewhere", "compatible", "compatible"])

    def test_a_month_ends_on_its_own_last_day(self):
        [feb] = V.jobs_from_list([{"company": "ООО «А»", "period": "2024-02 — 2024-02"}])
        self.assertEqual((feb.start, feb.end), ("2024-02-01", "2024-02-29"))
        [hh_job] = V.jobs_from_hh({"experience": [{"company": "ООО «А»", "start": "2023-04-01", "end": "2023-04-01"}]})
        self.assertEqual(hh_job.end, "2023-04-30")

    def test_a_place_of_work_listed_by_hand_keeps_its_city(self):
        [listed] = V.jobs_from_list([{"company": "ООО «Пример»", "period": "2020 — 2022", "city": "Новосибирск"}])
        d = FakeDadata(by_name={"ООО «Пример»": [party("ООО «Пример»", inn(1), "1027700000001")]})
        self.assertEqual(self.check([listed], d)[0]["status"], "elsewhere")

    def test_uppercase_initials_and_candidate_own_name_do_not_go_to_dadata(self):
        d = FakeDadata()
        rows = run(V.check([job("ИВАН ПРИМЕРОВ"), job("И.П. Сидоров"), job("Студия Примерова")],
                           d, candidate_names=("Алексей", "Примеров")))
        self.assertEqual([r["status"] for r in rows], ["needs_id", "needs_id", "needs_id"])
        self.assertEqual(d.asked, [])


class NoShadowOnTheCandidate(unittest.TestCase):
    """A register check must not cast doubt where only the way a name or a date is written differs."""

    def check(self, jobs, dadata):
        return run(V.check(jobs, dadata))

    def test_a_name_with_brackets_or_the_legal_form_at_the_end_is_found(self):
        card = [party("ООО «РОМАШКА»", inn(41), "1027700000041")]
        written = {"Ромашка (Москва)": "Ромашка", "ООО «Ромашка» (производство)": "ООО «Ромашка»",
                   "Ромашка, ООО": "Ромашка, ООО", "«Ромашка» ООО": "«Ромашка» ООО"}
        d = FakeDadata(by_name={asked: card for asked in written.values()})
        rows = self.check([job(name) for name in written], d)
        self.assertEqual([r["status"] for r in rows], ["compatible"] * 4)

    def test_the_legal_form_is_read_outside_the_quotes(self):
        self.assertEqual(V.core("ООО\"Ромашка\""), "ромашка")
        self.assertEqual(V.core("\"ООО Ромашка\""), "ромашка")
        self.assertEqual(V.core("Рома„шка“"), "ромашка")
        self.assertEqual(V.core("«Ромашка АО»"), "ромашка ао")            # a name of its own

    def test_brackets_in_the_registers_name_still_tell_companies_apart(self):
        d = FakeDadata(by_name={"ООО «Ромашка»": [party("ООО «Ромашка (Центр)»", inn(42), "1027700000042")]})
        self.assertEqual(self.check([job("ООО «Ромашка»")], d)[0]["status"], "not_found")

    def dated(self, start, end=None):
        """An entity registered on the 10th of a month and, maybe, liquidated on the 10th of another."""
        card = party("ООО «Ромашка»", inn(43), "1027700000043", reg=start, liq=end)
        for key in ("registration_date", "liquidation_date"):
            if card["data"]["state"][key]:
                card["data"]["state"][key] += 9 * 86_400_000
        return FakeDadata(by_name={"ООО «Ромашка»": [card]})

    def test_dates_are_compared_as_exactly_as_the_period_is_written(self):
        cases = [("05.2018 — 12.2020", (2018, 5), None, "compatible"),        # registered on 10.05.2018
                 ("2018 — 2020", (2018, 5), None, "compatible"),
                 ("2018", (2018, 5), None, "compatible"),
                 ("04.2018 — 12.2020", (2018, 5), None, "partial"),           # a month earlier is a real gap
                 ("2017 — 2020", (2018, 5), None, "partial"),
                 ("01.2015 — 05.2018", (2010, 1), (2018, 5), "compatible"),   # liquidated on 10.05.2018
                 ("2015 — 2018", (2010, 1), (2018, 5), "compatible"),
                 ("01.2015 — 06.2018", (2010, 1), (2018, 5), "partial"),
                 ("2015 — по н.в.", (2010, 1), (2018, 5), "partial"),
                 ("06.2018 — 12.2020", (2010, 1), (2018, 5), "outside")]
        for period, born, died, status in cases:
            with self.subTest(period, died=died):
                jobs = V.jobs_from_list([{"company": "ООО «Ромашка»", "period": period}])
                self.assertEqual(self.check(jobs, self.dated(born, died))[0]["status"], status)
        hh_jobs = V.jobs_from_hh({"experience": [{"company": "ООО «Ромашка»", "start": "2018-05-01", "end": None}]})
        self.assertEqual(self.check(hh_jobs, self.dated((2018, 5)))[0]["status"], "compatible")

    def test_a_city_is_matched_with_the_region_named_after_it_only(self):
        for area, region, city, same in (
                ("Кировск", "Кировская обл", "Киров", False), ("Орлов", "Орловская обл", "Орёл", False),
                ("Калининск", "Калининградская обл", "Калининград", False),
                ("Тула", "Тульская обл", "Новомосковск", True), ("Орёл", "Орловская обл", "Мценск", True),
                ("Нижний Новгород", "Нижегородская обл", "Бор", True), ("Пермь", "Пермский край", "Кунгур", True),
                ("Москва", "Московская обл", "Химки", True), ("Кировская область", "Кировская обл", "Слободской", True),
                ("Республика Татарстан", "Респ Татарстан", "Казань", True)):
            with self.subTest(area, region=region):
                d = FakeDadata(by_name={"ООО «Ромашка»": [party("ООО «Ромашка»", inn(44), "1027700000044",
                                                                region=region, city=city)]})
                self.assertEqual(self.check([job("ООО «Ромашка»", area=area)], d)[0]["status"],
                                 "compatible" if same else "elsewhere")

    def test_a_long_resume_is_checked_from_its_latest_jobs_and_the_rest_is_named(self):
        """The resume may have cost a view: 14 places of work must not end in a refusal."""
        years = list(range(2010, 2024))
        resume = {"experience": [{"company": f"ООО «Цех {y}»", "start": f"{y}-01-01", "end": f"{y}-12-01"} for y in years]}

        class Client:
            async def resume(self, _):
                return resume
        d = FakeDadata()
        out = run(V.verify(Client(), "key", resume_id="r1", ask=d))
        self.assertEqual([r["company"] for r in out["jobs"]], [f"ООО «Цех {y}»" for y in years])
        self.assertEqual([r["status"] for r in out["jobs"]], ["over_limit"] * 2 + ["not_found"] * 12)
        self.assertEqual(len(d.asked), 12)
        self.assertIn("| ООО «Цех 2010» |", out["report"])
        self.assertIn(V.STATUSES["over_limit"], out["report"])


class ReferencesReview(RefBase):
    def files_hold(self, marker: bytes) -> list[str]:
        db = self.state.path
        return [f.name for f in (db, db.with_name(db.name + "-wal")) if f.exists() and marker in f.read_bytes()]

    def test_a_deleted_answer_leaves_no_copy_in_the_database_files(self):
        marker = "Опаздывал, NOTE-7731-A."
        run(self.r.consent("Мария Пример", "вакансия РОП", "в чате", resume_id=R1))
        run(self.r.note("Мария Пример", marker, resume_id=R1))
        out = run(self.r.delete(resume_id=R1))
        self.assertEqual(out["deleted"], 1)
        self.assertNotIn("warning", out)
        self.assertEqual(self.files_hold(b"NOTE-7731-A"), [])

    def test_a_deletion_while_another_process_reads_is_told_and_finished_at_the_next_start(self):
        run(self.r.consent("Мария Пример", "вакансия РОП", "в чате", resume_id=R1))
        run(self.r.note("Мария Пример", "Опаздывал, NOTE-7731-B.", resume_id=R1))
        reader = sqlite3.connect(self.state.path, isolation_level=None)     # another MCP server, mid-read
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM references_").fetchall()
        self.state._db.execute("PRAGMA busy_timeout = 200")    # the reader does not let go: do not wait 15 s for it
        out = run(self.r.delete(resume_id=R1))
        self.assertEqual(out["deleted"], 1)
        self.assertEqual(run(self.r.show(resume_id=R1))["references"], [])
        self.assertIn("warning", out)                            # the human learns the text is not wiped yet
        again = run(self.r.delete(resume_id=R1))                 # asked again while the reader still holds it
        self.assertEqual(again["deleted"], 0)
        self.assertIn("warning", again)                          # nothing to delete, but the copy is still there
        reader.execute("COMMIT")
        self.assertNotIn("warning", run(self.r.delete(resume_id=R1)))  # the reader let go: the retry wipes it
        self.assertEqual(self.files_hold(b"NOTE-7731-B"), [])
        State(self.state.path).close()                           # the next start of any process wipes it
        self.assertEqual(self.files_hold(b"NOTE-7731-B"), [])

    def test_another_purpose_or_company_drops_the_old_answer(self):
        run(self.r.consent("Мария Пример", "вакансия РОП", "в чате", resume_id=R1, organization="ООО «А»"))
        run(self.r.note("Мария Пример", "Надёжный.", resume_id=R1))
        run(self.r.consent("Мария Пример", "вакансия РОП", "ещё раз в чате", resume_id=R1, organization="ООО «А»"))
        self.assertEqual(run(self.r.show(resume_id=R1))["references"][0]["note"], "Надёжный.")
        run(self.r.consent("Мария Пример", "вакансия РОП", "в чате", resume_id=R1, organization="ООО «Б»"))
        self.assertIsNone(run(self.r.show(resume_id=R1))["references"][0]["note"])
        run(self.r.note("Мария Пример", "Хороший.", resume_id=R1))
        run(self.r.consent("Мария Пример", "вакансия логиста", "в чате", resume_id=R1, organization="ООО «Б»"))
        self.assertIsNone(run(self.r.show(resume_id=R1))["references"][0]["note"])
        self.assertIn("вакансия логиста", run(self.r.request("Мария Пример", resume_id=R1))["text"])

class Summary(HermesBase):
    def test_the_summary_shows_the_noted_answer_apart_and_dated(self):
        for name, args in (("recruiter_reference_consent", {"resume_id": R1, "referee": "Мария Пример",
                                                            "purpose": "РОП", "evidence": "в чате hh"}),
                           ("recruiter_reference_note", {"resume_id": R1, "referee": "Мария Пример",
                                                         "text": "Надёжный, выполнял план."})):
            out = self.hermes.call(name, args)
            self.assertNotIn("error", out, out)
        self.answers(as_json(summary_answer))
        out = self.hermes.call("recruiter_summary", {"resume_id": R1})
        self.assertIn("Отзывы рекомендателей (со слов рекомендателя, не из резюме)", out["report"])
        self.assertIn("Мария Пример", out["report"])
        self.hermes.call("recruiter_reference_delete", {"resume_id": R1})
        self.answers(as_json(summary_answer))
        out = self.hermes.call("recruiter_summary", {"resume_id": R1})
        self.assertNotIn("Мария Пример", out["report"])

    def test_the_summary_reads_the_notes_and_changes_nothing(self):
        """recruiter_submit / recruiter_summary are read-only: an answer past its keeping time is left out of the
        report, and it is the reference tools, not the summary, that delete it."""
        for name, args in (("recruiter_reference_consent", {"resume_id": R1, "referee": "Мария Пример",
                                                            "purpose": "РОП", "evidence": "в чате hh"}),
                           ("recruiter_reference_note", {"resume_id": R1, "referee": "Мария Пример",
                                                         "text": "Надёжный, выполнял план."})):
            self.assertNotIn("error", self.hermes.call(name, args))
        db = Path(self.hermes.plugin_data_dir("hermes-recruiter")) / "state.sqlite"
        con = sqlite3.connect(db)
        try:
            con.execute("UPDATE references_ SET created_at = 1.0")          # far past its keeping time
            con.commit()
        finally:
            con.close()
        self.answers(as_json(summary_answer))
        out = self.hermes.call("recruiter_summary", {"resume_id": R1})
        self.assertNotIn("Мария Пример", out["report"])
        con = sqlite3.connect(db)
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM references_").fetchone()[0], 1)
        finally:
            con.close()

    def test_a_file_check_without_hh_settings(self):
        self.hermes.secrets.pop("HH_USER_AGENT")
        out = self.hermes.call("recruiter_verify_companies",
                               {"jobs": [{"company": "ООО «Пример»", "period": "2018 — 2021"}]})
        self.assertEqual(out["jobs"][0]["status"], "not_checked", out)


class McpTools(McpBase):
    def test_the_tools_are_offered(self):
        consent, request = self.calls(
            ("recruiter_reference_consent", {"resume_id": R1, "referee": "Мария Пример", "purpose": "РОП",
                                             "evidence": "в чате hh"}),
            ("recruiter_reference_request", {"resume_id": R1, "referee": "Мария Пример"}))
        self.assertTrue(self.data(consent)["recorded"])
        self.assertIn("Мария Пример", self.data(request)["text"])
        [checked] = self.calls(("recruiter_verify_companies", {"jobs": [{"company": "ООО «Пример»",
                                                                        "period": "2018 — 2021"}]}))
        self.assertEqual(self.data(checked)["jobs"][0]["status"], "not_checked")


if __name__ == "__main__":
    unittest.main()
