"""Vacancies to hh: a checked text, a draft in the employer's hh account, and a paid publication from that draft.

Requirements (plan v0.4, design agreed with Codex on 05.12):
- A vacancy is checked without the network first (recruiter.vacancy.check); one with problems is refused before
  hh is asked, with the problems named.
- Saving a draft in the hh account is a write: draft → the human's approval → one POST (new) or PUT (the same hh
  draft). The approval shows the account, the fields and the whole description, and says candidates do not see it;
  the region and the role by hh's names (a human cannot check hh's numbers), an id hh does not know refused before
  anyone is asked.
  A package (employer_service_id) is saved only together with the publication type it belongs to, and only if hh
  lists it as valid for the vacancy's region and role; if hh ignored it, the answer says so. A draft with a schedule
  or an automatic publication is not touched. A lost answer to a new draft is not repeated (it would be a second
  draft); the human looks at the drafts in hh.
- Publishing is only from an hh draft by its id, after the human approved a preview that shows the account, the
  vacancy, the publication type and what is left of the quota (the package's count and the variant's count), and
  the duplicates hh found. No price: hh's API has none. Nothing is published without that approval.
- A draft that is not ready, short of publications, without a chosen package (hh would pick one itself), with a
  package not valid here or holding fewer publications than hh says it needs, with a schedule or an automatic
  publication is refused before anyone is asked. A complete draft without a package is «not ready» on a live hh
  too: the refusal then names the package, not the fields. The model gets the description and the salary to show the human:
  the approval screen has room only for the salary.
- After the approval the draft, the quota and the duplicates are read again; if anything differs from what the
  human saw, nothing is published.
- The outcome is kept by (employer, hh draft) in SQLite, reserved as sending before the POST. 201 with vacancy ids
  → published: a repeat returns those ids and posts nothing. A clear refusal of hh → a new attempt is allowed.
  No clear answer (a timeout, 5xx, 409, a cancelled call) → unknown; a crash leaves it sending, which counts as
  unknown once no request can still be running. No retry, from this process or a restarted one, until a human
  decides; while a request may still be running, not even that. The refusal shows what is known — is the draft
  still on hh, which vacancies with this name the manager signed in and the one hh gives it to got since the attempt
  (all pages, up to a limit) — and says an empty list proves nothing. A retry after unknown is a new draft made with
  retry_unknown — only two minutes after the outcome became unknown (a timed-out or cancelled request may still
  reach hh) — whose preview (it fits Hermes's approval screens) says the earlier attempt may have published the
  vacancy and shows the evidence; the evidence is read again after the approval. Published and unknown rows are
  never cleaned away.
  Acceptance: a lost answer to the publication and a restart → exactly 1 POST publish, the status unknown, the
  retry blocked, the evidence shown. The fake hh keeps a published draft (what hh does is not documented): a
  second POST would publish a second vacancy, so the test proves the block is ours.
- Two confirmations at once of drafts of the same hh draft publish once. Vacancy writes are off unless the setting
  turns them on.
No network: the fake hh of tests/_fakehh.py.
"""
import asyncio
import copy
import json
import locale
import tempfile
from datetime import datetime, timedelta, timezone
import unittest
from pathlib import Path
from unittest import mock

from recruiter.boards.hh import client as C
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import ConfirmError
from recruiter.core.state import State
from recruiter.hermes import display
from recruiter.service import RecruiterService, Refused
from recruiter.vacancy.publish import when
from tests._fakehh import FakeHH, FakeSession, fixture, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)",
            "RECRUITER_HH_VACANCY_WRITES": "1"}
DRAFT = "5000001"
DESCRIPTION = ("Ищем менеджера по продажам логистических услуг для работы с действующими клиентами и поиска новых.\n\n"
               "Задачи: звонки и встречи с клиентами, расчёт стоимости перевозок, ведение сделок в CRM. "
               "Условия: оформление по ТК, оклад и процент от сделок, обучение за счёт компании.")
FIELDS = {"name": "Менеджер по продажам логистических услуг", "description": DESCRIPTION, "area_id": "4",
          "professional_role_id": "70", "salary": {"from": 90000, "to": 140000, "currency": "RUR", "gross": True},
          "key_skills": ["Активные продажи", "Работа с CRM"]}


class FakeVac(FakeHH):
    """The fake hh with hands to lose an answer or cancel the call while hh does the request (one time each)."""

    def __init__(self):
        super().__init__()
        self.lose: set[tuple[str, str]] = set()
        self.cancel: set[tuple[str, str]] = set()

    def route(self, method, path, params, body):
        answer = super().route(method, path, params, body)
        if (method, path) in self.lose:
            self.lose.discard((method, path))
            raise TimeoutError("the answer was lost")
        if (method, path) in self.cancel:
            self.cancel.discard((method, path))
            raise asyncio.CancelledError()
        return answer


class Asked:
    """The human: records every preview and answers yes (or what `answer` says)."""

    def __init__(self, answer: bool = True):
        self.answer = answer
        self.previews: list[str] = []

    async def __call__(self, draft, preview: str) -> bool:
        self.previews.append(preview)
        await asyncio.sleep(0)
        return self.answer


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    settings = SETTINGS

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                  encoding="utf-8")
        self.hh = FakeVac()
        install(self, self.hh)
        self.clock = Clock()
        self.hh.now = self.clock
        self.cfg = HHConfig.from_settings(self.settings, self.home)
        self.state = State(self.home / "state.sqlite")
        self.addCleanup(lambda: self.state.close())
        self.svc = RecruiterService(self.cfg, state=self.state, session="session-A", clock=self.clock)
        self.human = Asked()

    @property
    def vac(self):
        return self.svc.vacancy

    def meta(self, **change):
        self.hh.vacancy_drafts[DRAFT]["meta_info"].update(change)

    def refused(self, coro, *parts) -> Refused:
        with self.assertRaises(Refused) as cm:
            run(coro)
        for part in parts:
            self.assertIn(part, str(cm.exception))
        return cm.exception

    def denied(self, reason: str, coro) -> ConfirmError:
        with self.assertRaises(ConfirmError) as cm:
            run(coro)
        self.assertEqual(cm.exception.reason, reason)
        return cm.exception

    def journal(self, draft=DRAFT) -> str | None:
        row = self.state.publication("900001", draft)
        return row["status"] if row else None

    def draft_rows(self) -> int:
        return self.state._db.execute("SELECT COUNT(*) FROM drafts").fetchone()[0]


# ── the check ─────────────────────────────────────────────────────────────────

class Check(Base):
    def test_the_check_needs_no_network(self):
        fields = dict(FIELDS, salary={"from": 150000, "to": 90000, "currency": "RUR", "gross": True})
        out = self.vac.check(fields)
        self.assertFalse(out["ok"])
        self.assertTrue(any("salary" in p for p in out["problems"]), out)
        self.assertTrue(self.vac.check(FIELDS)["ok"])
        self.assertEqual(self.hh.calls, [])


# ── saving a draft in the hh account ──────────────────────────────────────────

class SaveDraft(Base):
    def save(self, fields=FIELDS, **kwargs):
        return run(self.vac.save_draft(fields, **kwargs))

    def confirm(self, d, human=None):
        return run(self.vac.save_confirm(d["draft_id"], d["fields"], d.get("hh_draft_id"),
                                         d.get("employer_service_id"), human or self.human))

    def draft_writes(self):
        return [w for w in self.hh.writes if w[1].startswith("/vacancies/drafts")]

    def test_the_draft_writes_nothing_and_shows_the_vacancy_whole(self):
        d = self.save()
        self.assertEqual(self.hh.writes, [])
        preview = d["preview"]
        for part in ("кандидаты его не видят", "ООО «Пример Логистик»", "Тестова Вера", "Новый черновик",
                     f"«{FIELDS['name']}»", "Новосибирск", "Менеджер по продажам, менеджер по работе с клиентами",
                     "Зарплата: 90 000–140 000 RUR за месяц, до вычета", "Активные продажи, Работа с CRM"):
            self.assertIn(part, preview)
        self.assertNotIn("регион 4", preview)          # the human checks names, not hh's numbers
        for paragraph in DESCRIPTION.split("\n\n"):
            self.assertIn(paragraph, preview)

    def test_a_region_or_a_role_hh_does_not_know_is_refused_before_anyone_is_asked(self):
        self.refused(self.vac.save_draft(dict(FIELDS, area_id="7777")), "region 7777")
        self.refused(self.vac.save_draft(dict(FIELDS, professional_role_id="9999")), "professional role 9999")
        self.assertEqual(self.draft_rows(), 0)
        self.assertEqual(self.hh.writes, [])
        self.assertEqual(self.human.previews, [])

    def test_hh_failing_to_name_the_region_is_not_called_an_unknown_region(self):
        self.hh.fail_next[("GET", r"/areas/4")] = (503, {"request_id": "req-503", "errors": [{"type": "unavailable"}]})
        with self.assertRaises(C.HHError) as cm:
            run(self.vac.save_draft(FIELDS))
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(self.draft_rows(), 0)

    def test_a_draft_saved_without_a_package_is_refused_for_the_package_not_its_fields(self):
        """On 05.12 a live hh kept a complete draft without a publication type as not ready (100 % filled, nothing
        required): the refusal must send the human to the package, not to fill in a complete draft."""
        for hid in (self.confirm(self.save())["hh_draft_id"], "5000090"):
            with self.subTest(draft=hid):
                self.hh.vacancy_drafts.setdefault("5000090", fixture("vacancy_draft_5000090.json"))
                exc = self.refused(self.vac.publish_draft(hid), "no package chosen")
                self.assertNotIn("complete it", str(exc))
        self.assertEqual(self.hh.publish_writes(), [])

    def test_a_vacancy_with_problems_is_refused_before_hh_is_asked(self):
        self.refused(self.vac.save_draft(dict(FIELDS, salary={"from": 150000, "to": 90000, "currency": "RUR",
                                                              "gross": True})), "salary")
        self.refused(self.vac.save_draft(dict(FIELDS, salary={"from": 90000, "currency": "RUR"})), "gross")
        self.refused(self.vac.save_draft(dict(FIELDS, salary={"from": 90000, "currency": "RUR", "gross": None})),
                     "gross")
        self.refused(self.vac.save_draft(dict(FIELDS, salary={"from": 90000.75, "currency": "RUR", "gross": True})),
                     "whole number")
        self.refused(self.vac.save_draft(dict(FIELDS, key_skills=[f"Навык {i}" for i in range(31)])), "key_skills")
        self.refused(self.vac.save_draft(dict(FIELDS, key_skills=["x" * 101])), "key_skills")
        self.assertEqual(self.hh.calls, [])
        self.assertEqual(self.draft_rows(), 0)

    def test_an_approved_draft_is_posted_once_with_the_checked_fields(self):
        out = self.confirm(self.save())
        posts = self.draft_writes()
        self.assertEqual([(m, p) for m, p, _ in posts], [("POST", "/vacancies/drafts")])
        body = posts[0][2]
        self.assertEqual(body["name"], FIELDS["name"])
        self.assertEqual(body["areas"], [{"id": "4"}])
        self.assertEqual(body["professional_roles"], [{"id": "70"}])
        self.assertEqual({k: body["salary_range"][k] for k in ("from", "to", "currency", "gross")},
                         {"from": 90000, "to": 140000, "currency": "RUR", "gross": True})
        self.assertEqual(body["salary_range"]["mode"], {"id": "MONTH"})
        self.assertEqual(body["key_skills"], [{"name": "Активные продажи"}, {"name": "Работа с CRM"}])
        self.assertIn("<p>", body["description"])
        self.assertNotIn("employer_service_id", body)
        self.assertEqual(out["hh_draft_id"], "5000002")
        self.assertTrue(out["saved"])
        self.assertEqual(len(self.human.previews), 1)

    def test_the_other_fields_that_go_to_hh_are_shown_by_hh_names(self):
        d = self.save(dict(FIELDS, experience_id="between1And3", employment_form_id="FULL",
                           work_format_ids=["ON_SITE", "REMOTE"]))
        for part in ("Опыт: От 1 года до 3 лет", "Занятость: Полная", "Формат работы: На месте работодателя, Удалённо"):
            self.assertIn(part, d["preview"])
        self.refused(self.vac.save_draft(dict(FIELDS, experience_id="between1And4")), "experience between1And4")
        self.refused(self.vac.save_draft(dict(FIELDS, work_format_ids=["ON_SITE", "MOON"])), "work format MOON")
        self.assertEqual(self.hh.writes, [])

    def test_a_bare_angle_bracket_in_html_hides_nothing_from_the_check_or_the_human(self):
        """A live hh (05.12) keeps the text between a bare «<» and «>» of an HTML description (it escapes them), so the
        check and the preview must read it too."""
        # the whole description stands between a bare «<» and «>»: a check that took them for a tag would find less
        # than hh's 200 characters of text and refuse the draft
        between = f"Оклад < 100 000 ₽ на испытательном сроке. {DESCRIPTION} Опыт > 1 года приветствуется."
        d = self.save(dict(FIELDS, description=f"<p>{between}</p>"))
        self.assertIn("Оклад < 100 000 ₽ на испытательном сроке", d["preview"])
        self.assertIn("Опыт > 1 года приветствуется.", d["preview"])

    def test_a_change_of_an_hh_draft_says_what_hh_keeps_and_clears_what_was_removed(self):
        """A live hh (05.12) merges a PUT into the draft: a field not sent stays. Skills and work formats the human
        left out are sent empty, so they go; the experience and the employment form not given stay, and the preview
        says what they are; it also says the other fields of the hh draft do not change."""
        fields = {k: v for k, v in FIELDS.items() if k != "key_skills"}
        d = self.save(fields, hh_draft_id=DRAFT)
        for part in ("Изменить черновик hh 5000001", "Навыки: нет", "Формат работы: нет",
                     "Опыт: От 1 года до 3 лет (как сейчас в черновике hh)", "Прочие поля черновика hh не меняются"):
            self.assertIn(part, d["preview"])
        self.confirm(d)
        body = self.draft_writes()[-1][2]
        self.assertEqual((body["key_skills"], body["work_format"]), ([], []))
        self.assertNotIn("experience", body)
        self.assertEqual(self.hh.vacancy_drafts[DRAFT]["key_skills"], [])
        self.assertEqual(self.hh.vacancy_drafts[DRAFT]["experience"]["id"], "between1And3")

    def test_a_change_without_a_salary_shows_the_one_that_stays_in_hh(self):
        """Audit of 23.12.2026: the person approved «Зарплата: не указана», and hh kept 90 000–140 000."""
        fields = {k: v for k, v in FIELDS.items() if k != "salary"}
        d = self.save(fields, hh_draft_id=DRAFT)
        self.assertIn("Зарплата: 90 000–140 000 RUR за месяц, до вычета (как сейчас в черновике hh)", d["preview"])
        self.confirm(d)
        self.assertNotIn("salary_range", self.draft_writes()[-1][2])
        self.assertEqual(self.hh.vacancy_drafts[DRAFT]["salary_range"]["from"], 90000)
        self.assertIn("Зарплата: 90 000–140 000 RUR за месяц, до вычета\n", self.save(hh_draft_id=DRAFT)["preview"])
        self.hh.vacancy_drafts[DRAFT]["salary_range"] = None
        self.assertIn("Зарплата: не указана\n", self.save(fields, hh_draft_id=DRAFT)["preview"])
        self.assertIn("Зарплата: не указана\n", self.save(fields)["preview"])

    def test_hhs_free_text_reaches_the_model_only_as_codes(self):
        dirty = "Поле заполнено неверно, см. <a href='x'>справку</a>"
        save = FakeHH.save_draft

        def answer(fake, draft_id, draft, body):
            out = save(fake, draft_id, draft, body)
            out.update(ignored_fields=["key_skills", dirty],
                       validation_errors=[{"value": "description", "reason": dirty}, {"value": dirty,
                                                                                    "reason": "too_short"}])
            return out
        with mock.patch.object(FakeHH, "save_draft", answer):
            out = json.dumps(self.confirm(self.save()), ensure_ascii=False)
        self.assertNotIn("справку", out)
        for code in ("key_skills", "description", "too_short"):
            self.assertIn(code, out)

    def test_a_declined_draft_writes_nothing(self):
        d = self.save()
        self.denied("not_approved", self.vac.save_confirm(d["draft_id"], d["fields"], None, None, Asked(False)))
        self.assertEqual(self.hh.writes, [])

    def test_a_changed_field_in_the_confirmation_is_refused(self):
        d = self.save()
        other = dict(d["fields"], name="Другая вакансия")
        self.denied("mismatch", self.vac.save_confirm(d["draft_id"], other, None, None, self.human))
        self.assertEqual(self.hh.writes, [])

    def test_a_package_is_saved_with_its_publication_type_if_hh_lists_it_as_valid_here(self):
        out = self.confirm(self.save(employer_service_id="6000001"))
        body = self.draft_writes()[0][2]
        self.assertEqual(body["employer_service_id"], "6000001")
        self.assertEqual(body["vacancy_properties"], {"properties": [{"property_type": "HH_STANDARD"}]})
        self.assertEqual(self.hh.available_asked[0], {"area_id": "4", "professional_role_id": "70"})
        self.assertNotIn("warnings", out)
        for package in ("6000002", "6009999"):        # invalid for this region and role; not listed at all
            with self.subTest(package=package):
                self.refused(self.vac.save_draft(FIELDS, employer_service_id=package), package)
        self.assertEqual(len(self.draft_writes()), 1)

    def test_what_hh_ignored_or_found_wrong_is_reported(self):
        self.hh.fail_next[("POST", "/vacancies/drafts")] = (201, {
            "id": "5000009", "name": FIELDS["name"], "publication_ready": False,
            "ignored_fields": ["employer_service_id"], "validation_errors": [{"value": "description", "reason": "short"}]})
        out = self.confirm(self.save(employer_service_id="6000001"))
        self.assertFalse(out["publication_ready"])
        self.assertIn("employer_service_id", " ".join(out["warnings"]))
        self.assertEqual(out["validation_errors"], [{"field": "description", "reason": "short"}])

    def test_an_existing_draft_is_changed_in_place(self):
        out = self.confirm(self.save(hh_draft_id=DRAFT))
        self.assertEqual([(m, p) for m, p, _ in self.draft_writes()], [("PUT", f"/vacancies/drafts/{DRAFT}")])
        self.assertEqual(out["hh_draft_id"], DRAFT)
        self.assertIn(f"Изменить черновик hh {DRAFT}", self.human.previews[0])

    def test_a_draft_with_a_schedule_or_an_automatic_publication_is_not_touched(self):
        for change in ({"scheduled_at": "2027-02-01T10:00:00+0300"},
                       {"auto_publication": {"bill_uid": "900001/3", "cart_id": "5967030"}}):
            with self.subTest(change=change):
                self.hh.vacancy_drafts[DRAFT] = FakeVac().vacancy_drafts[DRAFT]
                self.meta(**change)
                self.refused(self.vac.save_draft(FIELDS, hh_draft_id=DRAFT), DRAFT)
        self.assertEqual(self.hh.writes, [])
        self.assertEqual(self.draft_rows(), 0)

    def test_a_draft_published_from_here_or_maybe_published_is_not_changed(self):
        for status in ("published", "unknown", "sending"):
            with self.subTest(status=status):
                self.state._db.execute("DELETE FROM vacancy_publications")
                self.state.publication_reserve("900001", DRAFT, "800001", "800001", "attempt-1", "x", self.clock())
                if status != "sending":
                    self.state.publication_mark("900001", DRAFT, "attempt-1", status, self.clock(),
                                                vacancy_ids=["9000301"] if status == "published" else None)
                self.refused(self.vac.save_draft(FIELDS, hh_draft_id=DRAFT), DRAFT)
        self.assertEqual(self.hh.writes, [])

    def test_a_change_approved_before_a_publication_started_is_not_saved(self):
        d = self.save(hh_draft_id=DRAFT)
        self.state.publication_reserve("900001", DRAFT, "800001", "800001", "attempt-1", "x", self.clock())
        self.refused(self.vac.save_confirm(d["draft_id"], d["fields"], DRAFT, None, self.human), DRAFT)
        self.assertEqual(self.draft_writes(), [])

    def test_a_new_draft_lost_by_another_confirmation_meanwhile_is_not_saved_again(self):
        """Codex 05.12: between the first check and the one _confirm claims, another confirmation of the same draft
        may post it and lose the answer; the claimed draft is then unknown and must not be posted again."""
        d = self.save()
        real, calls = self.svc.client.current_account, []

        async def account():
            calls.append(1)
            if len(calls) == 2:                     # the check inside _confirm: the other confirmation is done now
                self.state.move(d["draft_id"], "pending", "unknown")
            return await real()
        self.svc.client.current_account = account
        self.refused(self.vac.save_confirm(d["draft_id"], d["fields"], None, None, self.human), "drafts")
        self.assertEqual(self.draft_writes(), [])

    def test_a_schedule_set_while_the_human_decides_stops_the_change(self):
        d = self.save(hh_draft_id=DRAFT)
        self.meta(scheduled_at="2027-02-01T10:00:00+0300")
        with self.assertRaises(Refused):
            self.confirm(d)
        self.assertEqual(self.draft_writes(), [])
        self.assertEqual(self.state.get_draft(d["draft_id"])["status"], "pending")   # nothing went out: not unknown
        self.meta(scheduled_at=None)
        self.assertTrue(self.confirm(d)["saved"])

    def test_a_lost_answer_to_a_new_draft_is_not_repeated(self):
        d = self.save()
        self.hh.lose.add(("POST", "/vacancies/drafts"))
        with self.assertRaises(TimeoutError):
            self.confirm(d)
        self.refused(self.vac.save_confirm(d["draft_id"], d["fields"], None, None, self.human), "drafts")
        self.assertEqual(len(self.draft_writes()), 1)
        self.assertEqual(len(self.human.previews), 1)        # refused before the human was asked again


class WritesOff(Base):
    settings = {k: v for k, v in SETTINGS.items() if k != "RECRUITER_HH_VACANCY_WRITES"}

    def test_drafts_and_publication_are_refused_while_writes_are_off(self):
        with self.assertRaisesRegex(C.VacancyWritesDisabled, "RECRUITER_HH_VACANCY_WRITES"):
            run(self.vac.save_draft(FIELDS))
        with self.assertRaises(C.VacancyWritesDisabled):
            run(self.vac.publish_draft(DRAFT))
        with self.assertRaises(C.VacancyWritesDisabled):
            run(self.svc.client.save_vacancy_draft({"name": "Тест"}))
        with self.assertRaises(C.VacancyWritesDisabled):
            run(self.svc.client.publish_vacancy_draft(DRAFT))
        self.assertEqual(self.hh.writes, [])
        self.assertEqual(self.draft_rows(), 0)


# ── publishing a draft ────────────────────────────────────────────────────────

class Publish(Base):
    def draft(self, hh_draft=DRAFT, **kwargs):
        return run(self.vac.publish_draft(hh_draft, **kwargs))

    def confirm(self, d, human=None, svc=None):
        vac = (svc or self.svc).vacancy
        return run(vac.publish_confirm(d["draft_id"], d["hh_draft_id"], human or self.human))

    def restart(self, session="session-B") -> RecruiterService:
        """A new process: the database opened again from its file, a new session, a new hh client."""
        self.state.close()
        self.state = State(self.home / "state.sqlite")
        self.svc = RecruiterService(self.cfg, state=self.state, session=session, clock=self.clock)
        return self.svc

    def slow_posts(self):
        """hh answers a POST a moment later, so another confirmation runs while one is in flight."""
        real = FakeSession.request

        def slow(session, method, url, **kwargs):
            answer = real(session, method, url, **kwargs)
            answer._delay = 0.002 if method == "POST" else 0.0
            return answer
        patcher = mock.patch.object(FakeSession, "request", slow)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_preview_shows_the_publication_type_and_the_quota_and_no_price(self):
        d = self.draft()
        self.assertEqual(self.hh.writes, [])
        preview = d["preview"]
        for part in ("платно", "ООО «Пример Логистик»", "Тестова Вера", "«Менеджер по продажам логистических услуг»",
                     "Новосибирск", "Зарплата: 90 000–140 000 RUR за месяц, до вычета",
                     "«Стандарт» (доступно: 9); спишется 1 из пакета 6000001 (в нём 7, до 2027-03-22)",
                     f"Черновик hh {DRAFT}, дублей нет"):
            self.assertIn(part, preview)
        for word in ("₽", "руб", "цен", "стоимост"):
            self.assertNotIn(word, preview.lower())
        self.assertNotIn("менеджеру", preview)                   # it stays with the manager who publishes it
        self.assertIsNone(display.unfit(preview, ""))            # Hermes on the computer: 10 lines
        self.assertIn("ведение сделок в CRM", d["description"])  # for the model to show: no room in the approval
        self.assertEqual(d["salary"], "90 000–140 000 RUR за месяц, до вычета")
        self.assertEqual(self.hh.available_asked[-1], {"area_id": "4", "professional_role_id": "70"})

    def test_duplicates_and_another_assigned_manager_are_shown(self):
        self.hh.duplicates[DRAFT] = {"found": 2, "has_duplicates": True, "items": [900000101, 900000102]}
        self.hh.vacancy_drafts[DRAFT]["assigned_manager"] = {"id": "800002", "full_name": "Пробная Анна"}
        preview = self.draft()["preview"]
        self.assertIn("Похожие на hh: 2 (900000101, 900000102)", preview)
        self.assertNotIn("дублей нет", preview)
        self.assertIn("Перейдёт менеджеру: Пробная Анна", preview)

    def test_publication_without_the_humans_approval_is_blocked(self):
        d = self.draft()
        self.denied("not_approved", self.vac.publish_confirm(d["draft_id"], DRAFT, Asked(False)))
        self.assertEqual(self.hh.publish_writes(), [])
        self.assertIsNone(self.journal())
        self.assertEqual(len(self.confirm(d)["vacancy_ids"]), 1)    # the draft stayed: approved now, it goes out

    def test_a_published_draft_is_posted_once_and_a_repeat_returns_its_vacancy(self):
        d = self.draft()
        out = self.confirm(d)
        self.assertTrue(out["published"])
        self.assertEqual(out["vacancy_ids"], ["9000301"])
        self.assertEqual(self.journal(), "published")
        self.denied("used", self.vac.publish_confirm(d["draft_id"], DRAFT, self.human))
        again = self.draft()
        self.assertTrue(again["already_published"])
        self.assertEqual(again["vacancy_ids"], ["9000301"])
        self.assertNotIn("draft_id", again)
        self.restart()
        self.assertEqual(self.draft()["vacancy_ids"], ["9000301"])
        self.assertEqual(len(self.hh.publish_writes()), 1)

    def test_acceptance_a_lost_answer_and_a_restart_publish_once_and_block_the_retry(self):
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        self.clock.now += 30
        with self.assertRaises(Refused) as cm:
            self.confirm(d)
        self.assertIn("may have been published", str(cm.exception))
        self.assertEqual(len(self.hh.publish_writes()), 1)
        self.assertEqual(self.journal(), "unknown")
        asked = len(self.human.previews)
        self.refused(self.vac.publish_confirm(d["draft_id"], DRAFT, self.human), "unknown")   # the same process
        self.assertEqual(len(self.human.previews), asked)                                   # nobody was asked
        self.clock.now += 600
        self.restart()
        self.assertEqual(self.journal(), "unknown")
        exc = self.refused(self.vac.publish_draft(DRAFT), "unknown", f"draft {DRAFT} is still on hh", "9000301")
        self.assertIn("retry_unknown", str(exc))
        self.denied("other_session", self.vac.publish_confirm(d["draft_id"], DRAFT, self.human))
        self.assertEqual(len(self.hh.publish_writes()), 1)
        self.assertEqual(self.journal(), "unknown")

    def test_the_refusal_after_a_lost_answer_names_the_time_under_a_non_russian_locale(self):
        """A Windows with an English locale (as on GitHub's runners) and Python 3.11: the time of the attempt in Moscow
        time must not break the refusal that tells the human what happened."""
        before = locale.setlocale(locale.LC_CTYPE)
        self.addCleanup(locale.setlocale, locale.LC_CTYPE, before)
        locale.setlocale(locale.LC_CTYPE, "C")
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        self.refused(self.vac.publish_draft(DRAFT), "unknown state: it was first sent on", " МСК")

    def test_the_evidence_says_when_the_draft_is_gone_and_no_vacancy_showed_up(self):
        self.hh.keep_published_drafts = False
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        self.hh.new_vacancies.clear()                      # not shown yet (moderation)
        exc = self.refused(self.vac.publish_draft(DRAFT), f"draft {DRAFT} is gone from hh", "none found yet",
                           "does not prove")
        self.assertNotIn("9000301", str(exc))

    def test_a_vacancy_with_the_same_name_from_before_the_attempt_is_not_evidence(self):
        self.hh.new_vacancies.append({"id": "9000299", "name": "Менеджер по продажам логистических услуг",
                                      "created_at": "2026-11-02T10:00:00+0300", "counters": {}})
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        exc = self.refused(self.vac.publish_draft(DRAFT), "9000301")
        self.assertNotIn("9000299", str(exc))
        self.assertEqual(self.hh.calls.count(("GET", "/employers/900001/vacancies/active")), 1)

    def test_the_evidence_asks_for_both_managers_and_reads_every_page(self):
        self.hh.vacancy_drafts[DRAFT]["assigned_manager"] = {"id": "800002", "full_name": "Пробная Анна"}
        self.hh.new_vacancies += [{"id": str(9000100 + i), "name": "Менеджер по продажам логистических услуг",
                                   "created_at": "2026-10-01T10:00:00+0300", "counters": {}} for i in range(55)]
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        exc = self.refused(self.vac.publish_draft(DRAFT), "9000301")      # the 57th: on the second page
        self.assertNotIn("9000100", str(exc))
        asked = self.hh.active_asked
        self.assertEqual([a["page"] for a in asked], [0, 1])
        self.assertEqual({a["manager_ids"] for a in asked}, {"800001,800002"})
        self.assertEqual({a["text"] for a in asked}, {"Менеджер по продажам логистических услуг"})

    def test_a_vacancy_showing_up_while_the_human_reads_the_retry_stops_it(self):
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        moderated = self.hh.new_vacancies[:]
        self.hh.new_vacancies.clear()                    # not shown yet
        self.clock.now += 120
        retry = self.draft(retry_unknown=True)

        async def human(draft, preview):
            self.hh.new_vacancies.extend(moderated)      # hh shows it now
            return True
        self.refused(self.vac.publish_confirm(retry["draft_id"], DRAFT, human), "changed", "evidence")
        self.assertEqual(len(self.hh.publish_writes()), 1)

    def test_one_more_vacancy_showing_up_while_the_human_reads_the_retry_stops_it(self):
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        same = dict(self.hh.new_vacancies[0])
        self.hh.new_vacancies += [dict(same, id=str(9000310 + i)) for i in range(2)]     # three seen
        self.clock.now += 120
        retry = self.draft(retry_unknown=True)
        self.assertIn("Сейчас: черновик на месте; новых вакансий: 3.", retry["preview"])
        self.assertEqual(sorted(retry["evidence_vacancy_ids"]), ["9000301", "9000310", "9000311"])
        self.assertIsNone(display.unfit(retry["preview"], ""))

        async def human(draft, preview):
            self.hh.new_vacancies.append(dict(same, id="9000312"))     # a fourth one: the short line stays the same
            return True
        self.refused(self.vac.publish_confirm(retry["draft_id"], DRAFT, human), "evidence")
        self.assertEqual(len(self.hh.publish_writes()), 1)

    def test_a_retry_waits_until_the_lost_request_cannot_still_reach_hh(self):
        """A timeout or a cancelled call does not stop a request hh may be doing already (in Hermes it goes on in a
        thread for up to a minute): a retry is drafted only two minutes after the outcome became unknown, so the
        evidence it shows is read after that request is over. The refusal says when."""
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        lost_at, rows = self.clock.now, self.draft_rows()
        for wait in (0, 119):
            self.clock.now = lost_at + wait
            self.refused(self.vac.publish_draft(DRAFT, retry_unknown=True), "may still be reaching hh",
                         f"after {when(lost_at + 120)}")
        self.assertEqual(self.draft_rows(), rows)
        self.clock.now = lost_at + 120
        self.assertTrue(self.draft(retry_unknown=True)["preview"].startswith("ПОВТОР"))
        self.assertEqual(len(self.hh.publish_writes()), 1)

    def test_while_the_request_may_still_be_running_not_even_a_retry_goes(self):
        start = self.clock()
        self.state.publication_reserve("900001", DRAFT, "800001", "800001", "attempt-A", "x", start)   # in flight
        self.refused(self.vac.publish_draft(DRAFT), "has not come yet")
        self.refused(self.vac.publish_draft(DRAFT, retry_unknown=True), "has not come yet")
        self.clock.now = start + 601                       # no request lasts this long: a crash, it counts as unknown
        self.refused(self.vac.publish_draft(DRAFT), "unknown state")
        self.assertTrue(self.confirm(self.draft(retry_unknown=True))["published"])
        self.assertEqual(len(self.hh.publish_writes()), 1)

    def test_after_an_unknown_outcome_only_the_humans_explicit_retry_posts_again(self):
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        self.hh.new_vacancies.clear()
        self.clock.now += 120
        retry = self.draft(retry_unknown=True)
        self.assertTrue(retry["preview"].startswith("ПОВТОР"))
        self.assertIn("Сейчас: черновик на месте; новых вакансий не видно.", retry["preview"])
        for platform in ("", "telegram"):                       # Hermes's approval screens take it whole
            self.assertIsNone(display.unfit(retry["preview"], platform), platform)
        self.denied("not_approved", self.vac.publish_confirm(retry["draft_id"], DRAFT, Asked(False)))
        self.assertEqual(len(self.hh.publish_writes()), 1)
        out = self.confirm(retry)
        self.assertTrue(out["published"])
        self.assertEqual(len(self.hh.publish_writes()), 2)
        self.assertEqual(self.journal(), "published")

    def test_retry_unknown_needs_an_unknown_outcome(self):
        self.refused(self.vac.publish_draft(DRAFT, retry_unknown=True), "retry_unknown")
        self.assertEqual(self.draft_rows(), 0)

    def test_a_retry_drafted_before_another_attempt_cannot_be_used_after_it(self):
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        self.clock.now += 120
        first, second = self.draft(retry_unknown=True), self.draft(retry_unknown=True)
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(first)                            # lost again: a new unknown attempt
        self.refused(self.vac.publish_confirm(second["draft_id"], DRAFT, self.human), "unknown")
        self.assertEqual(len(self.hh.publish_writes()), 2)

    def test_5xx_409_or_a_cancelled_call_leave_the_outcome_unknown(self):
        for status in (502, 409):
            with self.subTest(status=status):
                self.state._db.execute("DELETE FROM vacancy_publications")
                d = self.draft()
                self.hh.fail_next[("POST", f"/vacancies/drafts/{DRAFT}/publish")] = (
                    status, {"errors": [{"type": "vacancies", "value": "conflict"}]})
                with self.assertRaises(Refused):
                    self.confirm(d)
                self.assertEqual(self.journal(), "unknown")
        self.state._db.execute("DELETE FROM vacancy_publications")
        d = self.draft()
        self.hh.cancel.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(asyncio.CancelledError):
            self.confirm(d)
        self.assertEqual(self.journal(), "unknown")
        self.assertEqual(len(self.hh.publish_writes()), 3)

    def test_an_answer_other_than_201_with_vacancy_ids_is_not_a_clear_yes(self):
        for answer in ((201, {}), (202, {"vacancy_ids": [9000301]})):     # hh documents 201 with the ids
            with self.subTest(answer=answer):
                self.state._db.execute("DELETE FROM vacancy_publications")
                self.hh.fail_next[("POST", f"/vacancies/drafts/{DRAFT}/publish")] = answer
                with self.assertRaises(Refused):
                    self.confirm(self.draft())
                self.assertEqual(self.journal(), "unknown")

    def test_an_unexpected_success_answer_names_the_vacancies_hh_gave(self):
        """hh documents 201; another success with ids stays unknown (it is not hh's documented yes), but the human is
        told which vacancies hh named, now and after a restart, not that there were none."""
        self.hh.fail_next[("POST", f"/vacancies/drafts/{DRAFT}/publish")] = (202, {"vacancy_ids": [9000301]})
        with self.assertRaises(Refused) as cm:
            self.confirm(self.draft())
        self.assertIn("named vacancies 9000301", str(cm.exception))
        self.assertNotIn("without the ids", str(cm.exception))
        self.assertEqual(json.loads(self.state.publication("900001", DRAFT)["vacancy_ids"]), ["9000301"])
        self.restart()
        self.refused(self.vac.publish_draft(DRAFT), "unknown state", "named vacancies 9000301")

    def test_the_evidence_after_a_second_unclear_attempt_still_covers_the_first(self):
        start = self.clock.now
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        first = self.hh.new_vacancies[:]
        self.hh.new_vacancies.clear()                     # in moderation: not shown, the human says «not published»
        self.clock.now += 2 * 3600
        retry = self.draft(retry_unknown=True)
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(retry)
        self.hh.new_vacancies[:0] = first                 # the first one is shown now
        exc = self.refused(self.vac.publish_draft(DRAFT), "9000301", "9000302")
        self.assertIn(f"first sent on {when(start)}", str(exc))

    def test_a_clear_refusal_of_hh_allows_a_new_attempt(self):
        d = self.draft()
        self.hh.fail_next[("POST", f"/vacancies/drafts/{DRAFT}/publish")] = (
            403, {"request_id": "r", "errors": [{"type": "vacancies", "value": "not_enough_purchased_services"}]})
        with self.assertRaises(C.HHError):
            self.confirm(d)
        self.assertEqual(self.journal(), "refused")
        self.assertTrue(self.confirm(d)["published"])      # the same draft, approved again
        self.assertEqual(len(self.hh.publish_writes()), 2)
        self.assertEqual(len(self.hh.new_vacancies), 1)

    def test_after_a_clear_refusal_the_evidence_starts_with_the_next_attempt(self):
        """A refused attempt published nothing: a vacancy with the same name published by hand after it is not
        evidence of a later attempt that got no clear answer."""
        self.hh.fail_next[("POST", f"/vacancies/drafts/{DRAFT}/publish")] = (
            403, {"request_id": "r", "errors": [{"type": "vacancies", "value": "not_enough_purchased_services"}]})
        with self.assertRaises(C.HHError):
            self.confirm(self.draft())
        self.clock.now += 3 * 86400
        by_hand = datetime.fromtimestamp(self.clock.now - 86400, timezone(timedelta(hours=3)))
        self.hh.new_vacancies.append({"id": "9000299", "name": FIELDS["name"], "counters": {},
                                      "created_at": by_hand.strftime("%Y-%m-%dT%H:%M:%S%z")})
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        exc = self.refused(self.vac.publish_draft(DRAFT), "9000301")
        self.assertNotIn("9000299", str(exc))

    def test_drafts_with_a_schedule_or_an_automatic_publication_are_not_touched(self):
        for change in ({"scheduled_at": "2027-02-01T10:00:00+0300"},
                       {"auto_publication": {"bill_uid": "900001/3", "cart_id": "5967030"}}):
            with self.subTest(change=change):
                self.hh.vacancy_drafts[DRAFT] = FakeVac().vacancy_drafts[DRAFT]
                self.meta(**change)
                self.refused(self.vac.publish_draft(DRAFT), DRAFT)
        self.assertEqual(self.draft_rows(), 0)

    def test_a_draft_hh_would_not_publish_as_is_is_refused_with_hhs_reasons(self):
        cases = [({"publication_ready": False, "validation_errors": [{"value": "description", "reason": "short"}]},
                  "description"),
                 ({"publication_ready": False, "completed_fields_percentage": 80}, "filled in 80%"),
                 ({"publication_ready": False}, "not ready to publish"),       # a package chosen: hh's word stands
                 ({"insufficient_publications": [{"appearance": {"title": "Стандарт"}, "count": 1,
                                                  "vacancy_properties": {"required": []}}]}, "Стандарт"),
                 ({"insufficient_quotas": [{"appearance": {"title": "Стандарт"}, "count": 1,
                                            "vacancy_properties": {"required": []}}]}, "quota")]
        for change, part in cases:
            with self.subTest(part=part):
                self.hh.vacancy_drafts[DRAFT] = FakeVac().vacancy_drafts[DRAFT]
                self.meta(**change)
                self.refused(self.vac.publish_draft(DRAFT), part)
        self.assertEqual(self.draft_rows(), 0)

    def test_a_draft_with_the_salary_in_hhs_older_field_shows_it(self):
        draft = self.hh.vacancy_drafts[DRAFT]
        draft["salary"] = {k: draft["salary_range"][k] for k in ("from", "to", "currency", "gross")}
        del draft["salary_range"]
        self.assertIn("Зарплата: 90 000–140 000 RUR за месяц, до вычета", self.draft()["preview"])

    def plus_has_the_package_too(self):
        """hh lists package 6000001 under «Стандарт плюс» as well."""
        variants = self.hh.available["publication_variants"]
        variants[1]["suitable_packages"] = [dict(variants[0]["suitable_packages"][0], count=3)]
        variants[1]["available_publications_count"] = 3

    def test_a_save_with_a_package_under_several_types_is_refused_as_unclear(self):
        """Which type a package listed under several would spend is not hh's word: no guess, the person chooses the
        type in the hh account."""
        self.plus_has_the_package_too()
        self.refused(self.vac.save_draft(FIELDS, employer_service_id="6000001"), "several publication types",
                     "«Стандарт плюс»")
        self.assertEqual((self.draft_rows(), self.hh.writes), (0, []))

    def test_a_package_under_several_types_is_matched_by_the_type_of_the_draft(self):
        self.plus_has_the_package_too()
        draft = self.hh.vacancy_drafts[DRAFT]
        draft["vacancy_properties"] = {"appearance": {"title": "Стандарт плюс"},
                                       "properties": [{"parameters": [], "property_type": "HH_STANDARD_PLUS"}]}
        draft["meta_info"]["required_publications"][0]["vacancy_properties"] = {
            "required": [{"property_type": "HH_STANDARD_PLUS", "parameters": None}]}
        self.assertIn("«Стандарт плюс» (доступно: 3); спишется 1 из пакета 6000001 (в нём 3", self.draft()["preview"])

    def test_the_reasons_of_hh_in_a_refusal_are_codes_only(self):
        self.meta(publication_ready=False, validation_errors=[{"value": "description",
                                                               "reason": "Опишите <b>подробнее</b>, это обязательно"}])
        exc = self.refused(self.vac.publish_draft(DRAFT), "description")
        self.assertNotIn("подробнее", str(exc))

    def test_a_package_with_fewer_publications_than_hh_needs_is_refused(self):
        self.hh.vacancy_drafts[DRAFT]["meta_info"]["required_publications"][0]["count"] = 8
        self.refused(self.vac.publish_draft(DRAFT), "has 7")
        self.assertEqual(self.draft_rows(), 0)

    def test_how_many_hh_spends_is_read_with_the_parameters_and_an_ambiguous_need_is_refused(self):
        need = self.hh.vacancy_drafts[DRAFT]["meta_info"]["required_publications"]
        other = copy.deepcopy(need[0])
        other.update(count=3, vacancy_properties={"required": [
            {"property_type": "HH_STANDARD", "parameters": [{"key": "region_price", "value": "2"}]}]})
        need.append(other)                       # the same type with other parameters: not this variant
        self.assertIn("спишется 1 из пакета 6000001", self.draft()["preview"])
        need.append(dict(need[0], count=2))      # the variant twice: how many is unclear
        self.refused(self.vac.publish_draft(DRAFT), "more than once")

    def test_without_a_word_of_hh_on_the_spend_an_empty_package_is_refused(self):
        self.meta(required_publications=None)
        self.assertIn("hh не сказал, сколько спишется", self.draft()["preview"])
        self.hh.available["publication_variants"][0]["suitable_packages"][0]["count"] = 0
        self.refused(self.vac.publish_draft(DRAFT), "has 0")

    def test_an_hourly_rate_says_so(self):
        self.hh.vacancy_drafts[DRAFT]["salary_range"] = {"from": 450, "to": None, "currency": "RUR", "gross": False,
                                                         "mode": {"id": "HOUR", "name": "За час"}}
        self.assertIn("Зарплата: от 450 RUR за час, на руки", self.draft()["preview"])

    def test_a_draft_changed_while_its_facts_are_read_is_not_published(self):
        d = self.draft()
        real = self.hh.route

        def route(method, path, params, body):
            if method == "GET" and path.endswith("/duplicates"):     # after the draft was read for the check
                self.hh.vacancy_drafts[DRAFT]["description"] += "<p>Изменено в кабинете.</p>"
                self.hh.route = real
            return real(method, path, params, body)
        self.hh.route = route
        self.refused(self.vac.publish_confirm(d["draft_id"], DRAFT, self.human), "changed while it was being read")
        self.assertEqual(self.hh.publish_writes(), [])

    def test_a_draft_without_a_valid_chosen_package_is_refused(self):
        for package, part in ((None, "employer_service_id"), ("6000002", "6000002"), ("6009999", "6009999")):
            with self.subTest(package=package):
                self.hh.vacancy_drafts[DRAFT]["employer_service_id"] = package
                self.refused(self.vac.publish_draft(DRAFT), part)
        self.assertEqual(self.draft_rows(), 0)

    def test_a_draft_whose_publication_type_is_not_the_packages_is_refused(self):
        self.hh.vacancy_drafts[DRAFT]["vacancy_properties"]["properties"] = [{"property_type": "HH_STANDARD_PLUS"}]
        self.refused(self.vac.publish_draft(DRAFT), "HH_STANDARD_PLUS")
        self.assertEqual(self.draft_rows(), 0)

    def test_more_than_one_region_or_role_is_refused(self):
        self.hh.vacancy_drafts[DRAFT]["areas"].append({"id": "1", "name": "Москва"})
        self.refused(self.vac.publish_draft(DRAFT), "one region")

    def test_a_change_after_the_preview_stops_the_publication(self):
        def renamed():
            self.hh.vacancy_drafts[DRAFT]["name"] = "Другое название"

        def quota():
            self.hh.available["publication_variants"][0]["suitable_packages"][0]["count"] = 6

        def duplicates():
            self.hh.duplicates[DRAFT] = {"found": 1, "has_duplicates": True, "items": [900000101]}

        def described():
            self.hh.vacancy_drafts[DRAFT]["description"] += "<p>Опыт от 3 лет обязателен.</p>"

        for change in (renamed, quota, duplicates, described):
            with self.subTest(change=change.__name__):
                self.hh.vacancy_drafts[DRAFT] = FakeVac().vacancy_drafts[DRAFT]
                self.hh.available = FakeVac().available
                self.hh.duplicates.clear()
                d = self.draft()

                async def human(draft, preview, change=change):
                    change()                               # meanwhile, in the hh account
                    return True
                self.refused(self.vac.publish_confirm(d["draft_id"], DRAFT, human), "changed")
                self.assertEqual(self.state.get_draft(d["draft_id"])["status"], "pending")
        self.assertEqual(self.hh.publish_writes(), [])
        self.assertIsNone(self.journal())

    def test_another_manager_signed_in_cannot_publish_the_draft(self):
        d = self.draft()
        self.hh.me = copy.deepcopy(self.hh.me)
        self.hh.me["employer"]["manager_id"] = "800002"
        self.denied("other_manager", self.vac.publish_confirm(d["draft_id"], DRAFT, self.human))
        self.assertEqual(self.hh.publish_writes(), [])

    def test_another_manager_signed_in_while_the_human_answered_publishes_nothing(self):
        d = self.draft()

        async def human(draft, preview):
            self.hh.me = copy.deepcopy(self.hh.me)
            self.hh.me["employer"]["manager_id"] = "800002"
            return True
        self.denied("other_manager", self.vac.publish_confirm(d["draft_id"], DRAFT, human))
        self.assertEqual(self.hh.publish_writes(), [])
        self.assertIsNone(self.journal())

    def test_two_retries_after_an_unknown_outcome_confirmed_at_once_publish_once(self):
        d = self.draft()
        self.hh.lose.add(("POST", f"/vacancies/drafts/{DRAFT}/publish"))
        with self.assertRaises(Refused):
            self.confirm(d)
        self.clock.now += 120
        first, second = self.draft(retry_unknown=True), self.draft(retry_unknown=True)
        self.slow_posts()

        async def both():
            return await asyncio.gather(self.svc.vacancy.publish_confirm(first["draft_id"], DRAFT, self.human),
                                        self.svc.vacancy.publish_confirm(second["draft_id"], DRAFT, self.human),
                                        return_exceptions=True)
        results = run(both())
        self.assertEqual(len(self.hh.publish_writes()), 2, results)          # the lost one and one retry
        self.assertEqual(sum(1 for r in results if isinstance(r, Refused)), 1, results)

    def test_a_refused_retry_after_unknown_keeps_unknown_and_named_vacancy_ids(self):
        d = self.draft()
        # Attempt A gets an unclear non-201 answer that still names a vacancy id -> unknown with vacancy_ids kept
        self.hh.fail_next[("POST", f"/vacancies/drafts/{DRAFT}/publish")] = (202, {"vacancy_ids": [9000999]})
        with self.assertRaises(Refused):
            self.confirm(d)
        self.assertEqual(self.journal(), "unknown")
        self.assertEqual(json.loads(self.state.publication("900001", DRAFT)["vacancy_ids"]), ["9000999"])
        # Attempt B (retry_unknown) is refused by hh with 400 (e.g. draft was already published by Attempt A)
        self.clock.now += 120
        retry = self.draft(retry_unknown=True)
        self.hh.fail_next[("POST", f"/vacancies/drafts/{DRAFT}/publish")] = (400, {"errors": [{"type": "bad_argument"}]})
        with self.assertRaises(Refused) as cm:
            self.confirm(retry)
        self.assertIn("400", str(cm.exception))
        self.assertIn("unknown", str(cm.exception))
        self.assertIn("hh_vacancy_publish_draft", str(cm.exception))
        row = self.state.publication("900001", DRAFT)
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(json.loads(row["vacancy_ids"] or "[]"), ["9000999"])
        self.refused(self.vac.publish_draft(DRAFT), "unknown state", "9000999")

    def test_two_confirmations_at_once_publish_once(self):
        first, second = self.draft(), self.draft()
        self.slow_posts()

        async def both():
            return await asyncio.gather(self.svc.vacancy.publish_confirm(first["draft_id"], DRAFT, self.human),
                                        self.svc.vacancy.publish_confirm(second["draft_id"], DRAFT, self.human),
                                        return_exceptions=True)
        results = run(both())
        self.assertEqual(len(self.hh.publish_writes()), 1)
        self.assertEqual(sum(1 for r in results if isinstance(r, dict) and r.get("published")), 1)
        self.assertEqual(sum(1 for r in results if isinstance(r, Refused)), 1, results)


class Journal(Base):
    """The journal of publications by itself: an attempt marks only its own reservation; a retry takes over only an
    attempt that is over; what blocks a draft is never cleaned away."""

    def reserve(self, attempt, now, after=None, draft=DRAFT, **kw):
        return self.state.publication_reserve("900001", draft, "800001", "800001", attempt, "x", now, after, **kw)

    def test_a_retry_takes_over_only_an_attempt_that_is_over(self):
        st, t0 = self.state, self.clock()
        self.assertTrue(self.reserve("attempt-A", t0))
        self.assertEqual(st.publication("900001", DRAFT)["status"], "sending")
        self.assertFalse(self.reserve("attempt-B", t0))                                   # A is in flight
        self.assertFalse(self.reserve("retry-R", t0 + 10, after="attempt-A", stale_before=t0 + 10 - 600))
        self.assertTrue(self.reserve("retry-R", t0 + 601, after="attempt-A", stale_before=t0 + 1))   # A crashed
        st.publication_mark("900001", DRAFT, "attempt-A", "refused", t0 + 602)          # A's answer, too late
        row = st.publication("900001", DRAFT)
        self.assertEqual((row["status"], row["attempt"]), ("sending", "retry-R"))
        st.publication_mark("900001", DRAFT, "retry-R", "unknown", t0 + 603)
        self.assertFalse(self.reserve("retry-S", t0 + 604, after="attempt-A"))          # not the last attempt
        self.assertTrue(self.reserve("retry-S", t0 + 604, after="retry-R"))             # unknown: at once
        st.publication_mark("900001", DRAFT, "retry-S", "published", t0 + 605, vacancy_ids=["9000301"])
        self.assertEqual(st.publication("900001", DRAFT)["status"], "published")

    def test_old_refusals_go_but_published_and_unknown_drafts_stay_blocked(self):
        st, t0 = self.state, self.clock()
        for draft, status in (("5000011", "published"), ("5000012", "unknown"), ("5000013", "refused")):
            self.reserve("a-" + draft, t0, draft=draft)
            st.publication_mark("900001", draft, "a-" + draft, status, t0)
        later = t0 + 200 * 86400
        self.assertTrue(self.reserve("b", later, draft="5000014", keep_after=later - 180 * 86400))
        self.assertEqual(st.publication("900001", "5000011")["status"], "published")
        self.assertEqual(st.publication("900001", "5000012")["status"], "unknown")
        self.assertIsNone(st.publication("900001", "5000013"))
        self.assertFalse(self.reserve("c", later, draft="5000011"))
        self.assertFalse(self.reserve("c", later, draft="5000012"))

    def test_rows_of_another_employer_are_apart(self):
        self.assertTrue(self.reserve("a", self.clock()))
        self.assertTrue(self.state.publication_reserve("900002", DRAFT, "800009", "800009", "b", "x", self.clock()))
        self.assertIsNone(self.state.publication("900003", DRAFT))


if __name__ == "__main__":
    unittest.main()
