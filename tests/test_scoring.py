"""Scoring the responses to a vacancy, the matrix «candidates × criteria» and the shortlist.

Requirements (plan v0.3, «Скоринг новых откликов, матрица, сортировка, шортлист»; storage table of the plan):
- A response is scored against the vacancy's criteria card by the same fit check as one resume; the resume and the
  vacancy come from the hh response itself, never from ids the model passes. The score is kept under the hh
  employer account and the card version, with the statuses of the criteria and the model's explanations, but
  without quotes from the resume; rows older than 180 days are gone.
- «New» responses are those of the collection with no score under the card's latest version: a second pass asks
  the model nothing again; after the card changes, every response waits again. The whole hh list is read, page by
  page.
- A response whose resume hh no longer gives, or that the model twice failed to answer, is kept as failed: the
  next pass does not spend the model on it again unless asked to retry; the matrix lists it apart.
- A pass stops cleanly: an hh limit (429) stops it without marking anyone failed, and in Hermes no new candidate
  starts after 15 minutes (the gateway ends a turn after 30 minutes without activity; one fit may take 2 × 240 s).
- The matrix shows one card version: by score (highest first, those without a score after, knock-outs last), by
  response date, by experience or by age; a candidate without the key goes last; age is shown only when sorting by
  it. Responses scored under an older version only are listed apart, to be scored again.
- The shortlist holds the chosen responses, or the top by score without knock-outs: criteria with explanations,
  verdict, interview questions; no age, no contacts, no resume quotes.
- Another employer account sees none of it.
No network: fake hh (tests/_fakehh.py) and fake Hermes (tests/_fakehermes.py).
"""
import asyncio
import copy
import json
import re
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from recruiter.assess import Rejected
from recruiter.assess import scoring as S
from recruiter.assess.service import Assessments
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.scorecard import Card
from recruiter.core.state import State
from recruiter.service import RecruiterService
from tests._fakehh import R1, R2, R3, FakeHH, error, fixture
from tests.test_assess_tools import CARD, SETTINGS, VACANCY, HermesBase, McpBase, fit_answer, task_of, text

N1, N2, N3 = "4000000001", "4000000002", "4000000003"     # responses with resumes R1, R2, R3
RESUME_OF = re.compile(r"document_id=hh-resume:(\w+)")
DAY = 86400.0


def answer_for(judged_by_resume: dict):
    """The model: a fit answer for the resume in the prompt, with the statuses given for that resume."""
    def make(messages):
        prompt = messages[0]["content"]
        resume = RESUME_OF.search(prompt).group(1)
        return json.dumps(fit_answer(task_of(prompt), **judged_by_resume.get(resume, {})), ensure_ascii=False)
    return make


WEAK = {"horeca": ("missing", ["Чувашский — A1 — Начальный"])}            # 60 of 100: no restaurant experience
STRONG = {"horeca": ("supported", ["Продаю кассовое ПО ресторанам и сетям кафе."])}        # 100
KNOCKED = {"location": ("conflicting", ["Город: Новосибирск"])}                  # a knock-out with a quote


class ServiceBase(unittest.TestCase):
    """The service as both shells use it, on a fake hh with three responses to the vacancy."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}), encoding="utf-8")
        self.hh = FakeHH()
        self.hh.resumes[R2] = copy.deepcopy(fixture("resume_full.json"))
        self.hh.resumes[R2]["id"] = R2
        from tests._fakehh import install
        install(self, self.hh)
        self.state = State(home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.now = 1_800_000_000.0
        self.service = RecruiterService(HHConfig.from_settings(SETTINGS, home), state=self.state)
        self.a = Assessments(self.service.client, self.state, clock=lambda: self.now)
        self.model_calls = 0
        self.judged: dict = {}
        self.wait(self.a.card_save(VACANCY, CARD))

    @staticmethod
    def wait(coro):
        return asyncio.run(coro)

    async def generate(self, messages):
        self.model_calls += 1
        return answer_for(self.judged)(messages)

    def score_all(self, **kw):
        return self.wait(self.a.score_pass(VACANCY, self.generate, **kw))


class Passes(ServiceBase):
    def test_a_pass_scores_the_waiting_responses_and_a_second_pass_asks_the_model_nothing(self):
        self.judged = {R2: WEAK, R3: STRONG}
        out = self.score_all(limit=5)
        self.assertEqual({(s["negotiation_id"], s["score"]) for s in out["scored"]}, {(N1, 80), (N2, 60), (N3, 100)})
        self.assertEqual((out["waiting"], out["stopped"], out["failed"]), (0, None, []))
        calls = self.model_calls
        again = self.score_all(limit=5)
        self.assertEqual((again["scored"], again["waiting"]), ([], 0))
        self.assertEqual(self.model_calls, calls)                       # nothing scored twice
        rows = self.state.scores(self.hh.me["employer"]["id"], VACANCY, 0)
        self.assertEqual(sorted(r["negotiation"] for r in rows), [N1, N2, N3])
        self.assertEqual({r["card_version"] for r in rows}, {1})

    def test_the_limit_leaves_the_rest_waiting_for_the_next_call(self):
        first = self.score_all(limit=2)
        self.assertEqual((len(first["scored"]), first["waiting"]), (2, 1))
        self.assertIn("call again", first["next"])
        second = self.score_all(limit=2)
        self.assertEqual((len(second["scored"]), second["waiting"]), (1, 0))
        self.assertEqual({s["negotiation_id"] for s in first["scored"] + second["scored"]}, {N1, N2, N3})

    def test_after_the_card_changes_every_response_waits_again(self):
        self.score_all(limit=5)
        self.wait(self.a.card_save(VACANCY, edits=[{"op": "update", "id": "horeca", "set": {"weight": 50}}]))
        queue = self.wait(self.a.score_queue(VACANCY))
        self.assertEqual((queue["card_version"], queue["waiting"]), (2, 3))
        matrix = self.wait(self.a.matrix(VACANCY))
        self.assertEqual(matrix["rows"], [])
        self.assertEqual({o["negotiation_id"] for o in matrix["outdated"]}, {N1, N2, N3})
        self.assertIn("старой версии", matrix["table"])

    def test_a_resume_gone_from_hh_is_kept_as_failed_and_not_tried_again_unless_asked(self):
        del self.hh.resumes[R2]                                         # hh answers 404 for it
        out = self.score_all(limit=5)
        self.assertEqual([(f["negotiation_id"], f["error"]) for f in out["failed"]], [(N2, "resume_unavailable")])
        self.assertEqual(len(out["scored"]), 2)
        calls = self.model_calls
        again = self.score_all(limit=5)
        self.assertEqual((again["scored"], again["failed"], again["waiting"]), ([], [], 0))
        self.assertEqual(self.model_calls, calls)
        queue = self.wait(self.a.score_queue(VACANCY))
        self.assertEqual([f["negotiation_id"] for f in queue["failed"]], [N2])
        matrix = self.wait(self.a.matrix(VACANCY))
        self.assertEqual([f["negotiation_id"] for f in matrix["failed"]], [N2])
        self.assertIn("резюме недоступно", matrix["table"])
        self.hh.resumes[R2] = copy.deepcopy(fixture("resume_full.json"))    # the resume is back
        retried = self.score_all(limit=5, retry_failed=True)
        self.assertEqual([s["negotiation_id"] for s in retried["scored"]], [N2])
        self.assertEqual(self.wait(self.a.matrix(VACANCY))["failed"], [])

    def test_two_unusable_answers_keep_the_response_as_failed_and_the_pass_goes_on(self):
        async def generate(messages):
            prompt = messages[0]["content"]
            if RESUME_OF.search(prompt).group(1) == R1:
                return "Кандидат хороший."
            return json.dumps(fit_answer(task_of(prompt)), ensure_ascii=False)
        out = self.wait(self.a.score_pass(VACANCY, generate, limit=5))
        self.assertEqual([(f["negotiation_id"], f["error"]) for f in out["failed"]], [(N1, "invalid_output")])
        self.assertEqual({s["negotiation_id"] for s in out["scored"]}, {N2, N3})
        self.assertEqual(self.wait(self.a.score_queue(VACANCY))["waiting"], 0)

    def test_an_hh_limit_stops_the_pass_without_failing_anyone(self):
        self.hh.fail_next[("GET", rf"/resumes/{R2}")] = error("view_limit_exceeded")
        out = self.score_all(limit=5)
        self.assertIn("view_limit_exceeded", out["stopped"])
        self.assertEqual(out["failed"], [])
        self.assertEqual([s["negotiation_id"] for s in out["scored"]], [N1])
        self.assertEqual(out["waiting"], 2)
        self.assertEqual(self.wait(self.a.score_queue(VACANCY))["waiting"], 2)

    def test_no_new_candidate_starts_after_fifteen_minutes(self):
        async def slow(messages):
            self.now += 500                                              # each answer takes 500 s
            return answer_for({})(messages)
        out = self.wait(self.a.score_pass(VACANCY, slow, limit=5))
        self.assertEqual(len(out["scored"]), 2)                          # started at 0 s and 500 s; not at 1000 s
        self.assertEqual(out["waiting"], 1)
        self.assertTrue(out["stopped"].startswith("time"), out["stopped"])

    def test_every_page_of_the_hh_list_is_read(self):
        base = self.hh.response_list["items"][0]
        self.hh.response_list["items"] = []
        for n in range(150):
            item = copy.deepcopy(base)
            item["id"] = str(4000000001 + n)                  # synthetic ids from the fixtures' range
            self.hh.response_list["items"].append(item)
        queue = self.wait(self.a.score_queue(VACANCY, limit=100))
        self.assertEqual((queue["waiting"], len(queue["items"])), (150, 100))
        pages = [p for m, p in self.hh.calls if p == "/negotiations/response"]
        self.assertEqual(len(pages), 3)                         # hh lists at most 50 a page

    def test_a_response_listed_on_two_pages_waits_once(self):
        items = self.hh.response_list["items"]
        base = items[0]
        for n in range(19):                                   # 22 responses on pages of 20 …
            item = copy.deepcopy(base)
            item["id"] = str(4000000003 + 1 + n)
            items.append(item)
        items.append(copy.deepcopy(items[0]))                 # … and hh moved the first response to the end
        with unittest.mock.patch("recruiter.assess.service.PAGE", 20):
            queue = self.wait(self.a.score_queue(VACANCY, limit=100))
        self.assertEqual(queue["waiting"], 22)
        self.assertEqual(len({i["negotiation_id"] for i in queue["items"]}), 22)

    def test_scores_older_than_180_days_are_gone(self):
        self.score_all(limit=1)
        self.now += 181 * DAY
        self.assertEqual(self.wait(self.a.score_queue(VACANCY))["waiting"], 3)    # each reader drops them itself
        self.assertEqual(self.wait(self.a.matrix(VACANCY))["rows"], [])

    def test_another_employer_account_sees_no_scores_and_its_own_queue(self):
        self.score_all(limit=5)
        other = copy.deepcopy(self.hh.me)
        other["employer"]["id"] = "900002"
        self.hh.me = other
        self.wait(self.a.card_save(VACANCY, CARD))                          # its own card, version 1
        self.assertEqual(self.wait(self.a.matrix(VACANCY))["rows"], [])
        self.assertEqual(self.wait(self.a.score_queue(VACANCY))["waiting"], 3)

    def test_without_a_card_nothing_is_scored(self):
        from recruiter.core.scorecard import CardError
        with self.assertRaisesRegex(CardError, "no criteria card"):
            self.wait(self.a.score_pass("900000102", self.generate))
        self.assertEqual(self.model_calls, 0)

    def test_missing_resume_or_404_negotiation_is_recorded_failed_and_does_not_stall_pass(self):
        # 4 responses: first two have missing resume in negotiation, third returns 404 on GET /negotiations/{id},
        # fourth is healthy N1. A pass with limit=3 must record the 3 broken ones as failed so the next pass scores N1.
        base = copy.deepcopy(self.hh.response_list["items"][0])
        broken_ids = tuple(str(4000000001 + 10 + n) for n in range(3))
        items = []
        for bid in broken_ids:
            it = copy.deepcopy(base)
            it["id"] = bid
            it["resume"] = None
            items.append(it)
            neg = copy.deepcopy(self.hh.negotiations[N1])
            neg["id"] = bid
            neg["resume"] = None
            self.hh.negotiations[bid] = neg
        # Third broken response returns 404 on /negotiations/{id}
        self.hh.negotiations.pop(broken_ids[2])
        items.append(copy.deepcopy(self.hh.response_list["items"][0]))  # healthy N1 at position 4
        self.hh.response_list["items"] = items

        first = self.wait(self.a.score_pass(VACANCY, self.generate, limit=3))
        self.assertEqual(len(first["failed"]), 3)
        self.assertEqual(first["waiting"], 1)
        second = self.wait(self.a.score_pass(VACANCY, self.generate, limit=3))
        self.assertEqual([s["negotiation_id"] for s in second["scored"]], [N1])
        self.assertEqual(second["waiting"], 0)

    def test_account_403_during_score_pass_stops_without_marking_candidate_failed(self):
        # /me succeeds for _queue(), then returns 403 when run() checks the account for N1
        orig_route = self.hh.route
        me_calls = 0

        def route(method, path, params, body):
            nonlocal me_calls
            if path == "/me":
                me_calls += 1
                if me_calls >= 2:
                    return 403, {"errors": [{"type": "forbidden"}]}
            return orig_route(method, path, params, body)

        with unittest.mock.patch.object(self.hh, "route", side_effect=route):
            out = self.wait(self.a.score_pass(VACANCY, self.generate, limit=3))
        self.assertEqual(out["failed"], [])
        self.assertTrue(out["stopped"] and out["stopped"].startswith("hh:"), out["stopped"])
        self.assertEqual(self.state.scores(self.hh.me["employer"]["id"], VACANCY, 0), [])

    def test_manual_prepare_404_does_not_overwrite_existing_score(self):
        self.score_all(limit=1)
        emp = self.hh.me["employer"]["id"]
        before = [r for r in self.state.scores(emp, VACANCY, 0) if r["negotiation"] == N1]
        self.assertEqual(before[0]["status"], "scored")
        self.hh.negotiations.pop(N1)
        with self.assertRaises(Exception):
            self.wait(self.a.prepare("fit", negotiation_id=N1, vacancy_id=VACANCY))
        after = [r for r in self.state.scores(emp, VACANCY, 0) if r["negotiation"] == N1]
        self.assertEqual(after[0]["status"], "scored")


class Binding(ServiceBase):
    def test_the_resume_is_taken_from_the_response_and_the_score_kept_without_quotes(self):
        prepared = self.wait(self.a.prepare("fit", negotiation_id=N1))
        self.assertIn(f"document_id=hh-resume:{R1}", prepared["prompt"])
        out = self.wait(self.a.submit(prepared["task_id"], fit_answer(prepared["task_id"])))
        self.assertEqual((out["negotiation_id"], out["kept"], out["score"]), (N1, True, 80))
        [row] = self.state.scores(self.hh.me["employer"]["id"], VACANCY, 0)
        self.assertEqual((row["negotiation"], row["resume"], row["score"], row["status"]), (N1, R1, 80, "scored"))
        stored = json.dumps(row, ensure_ascii=False)
        for quote in ("B2B-продажи ПО для ресторанов", "Продаю кассовое ПО", "Город: Новосибирск"):
            self.assertNotIn(quote, stored)                              # statuses and explanations, no resume text
        self.assertEqual({c["id"]: c["status"] for c in row["body"]["criteria"]},
                         {"location": "supported", "b2b": "supported", "horeca": "partial"})

    def test_a_resume_or_vacancy_other_than_the_responses_is_refused(self):
        with self.assertRaises(Rejected) as wrong_resume:
            self.wait(self.a.prepare("fit", negotiation_id=N1, resume_id=R3))
        self.assertEqual(wrong_resume.exception.code, "wrong_task")
        with self.assertRaises(Rejected) as wrong_vacancy:
            self.wait(self.a.prepare("fit", negotiation_id=N1, vacancy_id="900000102"))
        self.assertEqual(wrong_vacancy.exception.code, "wrong_task")

    def test_a_fit_of_a_resume_alone_is_not_kept(self):
        prepared = self.wait(self.a.prepare("fit", vacancy_id=VACANCY, resume_id=R1))
        out = self.wait(self.a.submit(prepared["task_id"], fit_answer(prepared["task_id"])))
        self.assertNotIn("kept", out)
        self.assertEqual(self.state.scores(self.hh.me["employer"]["id"], VACANCY, 0), [])

    def test_a_response_scored_again_replaces_its_score(self):
        self.score_all(limit=5)
        self.judged = {R1: STRONG}
        prepared = self.wait(self.a.prepare("fit", negotiation_id=N1))
        self.wait(self.a.submit(prepared["task_id"], fit_answer(prepared["task_id"], **STRONG)))
        rows = [r for r in self.state.scores(self.hh.me["employer"]["id"], VACANCY, 0) if r["negotiation"] == N1]
        self.assertEqual([r["score"] for r in rows], [100])


# ── the matrix and the shortlist, on rows as the database keeps them ─────────

def row(nid, score, outcome="scored", version=1, age=None, months=None, date="2026-12-01T10:00:00+0300",
        statuses=None, status="scored", name=None, questions=(), knocked=()):
    statuses = statuses or {"location": "supported", "b2b": "supported", "horeca": "partial"}
    body = ({"error": "resume_unavailable", "reasons": []} if status == "failed" else
            {"task": "t", "verdict": f"Вывод о {nid}.", "questions": list(questions), "knocked_out": list(knocked),
             "review": [], "flags": [],
             "criteria": [{"id": k, "status": v, "model_status": v, "review": None, "explanation": f"Пояснение {k}."}
                          for k, v in statuses.items()]})
    return {"employer": "900001", "vacancy": VACANCY, "negotiation": nid, "card_version": version, "status": status,
            "score": score, "coverage": None if score is None else 1.0, "outcome": outcome, "resume": f"r{nid}",
            "candidate": name if name is not None else f"Кандидат {nid}", "resume_title": "Менеджер по продажам",
            "responded_at": date, "experience_months": months, "age": age, "body": body, "created_at": 0.0}


CARD_V1 = Card.from_dict(CARD)


class Matrix(unittest.TestCase):
    def test_by_score_highest_first_then_without_score_then_knockouts(self):
        rows = [row("1", 70), row("2", None, "review"), row("3", 95, "knockout", knocked=["location"]),
                row("4", 90), row("5", 70)]
        out = S.matrix(VACANCY, 1, CARD_V1, rows)
        self.assertEqual([r["negotiation_id"] for r in out["rows"]], ["4", "1", "5", "2", "3"])
        self.assertEqual([r["rank"] for r in out["rows"]], [1, 2, 3, 4, 5])
        self.assertEqual(out["rows"][0]["statuses"], {"location": "supported", "b2b": "supported",
                                                     "horeca": "partial"})
        table = out["table"]
        self.assertIn("| К1 | К2 | К3 |", table)
        self.assertIn("К2 — Продажи B2B (обязательный, 60 %)", table)
        self.assertIn("| ✅ | ✅ | ◐ |", table)
        self.assertNotIn("Возраст", table)
        self.assertNotIn("age", out["rows"][0])

    def test_by_date_experience_and_age_with_the_unknown_last(self):
        rows = [row("1", 60, age=41, months=180, date="2026-12-03T09:00:00+0300"),
                row("2", 80, age=None, months=None, date="2026-12-01T09:00:00+0300"),
                row("3", 70, age=29, months=30, date="2026-12-02T09:00:00+0300")]
        ids = lambda **kw: [r["negotiation_id"] for r in S.matrix(VACANCY, 1, CARD_V1, rows, **kw)["rows"]]  # noqa: E731
        self.assertEqual(ids(sort="date"), ["1", "3", "2"])                       # newest first
        self.assertEqual(ids(sort="date", order="asc"), ["2", "3", "1"])
        self.assertEqual(ids(sort="experience"), ["1", "3", "2"])                 # most first, unknown last
        self.assertEqual(ids(sort="age"), ["3", "1", "2"])                        # youngest first, unknown last
        self.assertEqual(ids(sort="age", order="desc"), ["1", "3", "2"])
        by_age = S.matrix(VACANCY, 1, CARD_V1, rows, sort="age")
        self.assertIn("Возраст", by_age["table"])
        self.assertEqual([r["age"] for r in by_age["rows"]], [29, 41, None])

    def test_one_card_version_at_a_time(self):
        rows = [row("1", 90, version=1), row("2", 50, version=2), row("1", 40, version=2),
                row("3", 77, version=1), row("4", None, status="failed", version=2)]
        out = S.matrix(VACANCY, 2, CARD_V1, rows)
        self.assertEqual([(r["negotiation_id"], r["score"]) for r in out["rows"]], [("2", 50), ("1", 40)])
        self.assertEqual([(o["negotiation_id"], o["card_version"]) for o in out["outdated"]], [("3", 1)])
        self.assertEqual([f["negotiation_id"] for f in out["failed"]], ["4"])

    def test_a_bad_sort_is_refused(self):
        with self.assertRaises(S.ScoreError):
            S.matrix(VACANCY, 1, CARD_V1, [], sort="gender")


class Shortlist(unittest.TestCase):
    def test_the_top_by_score_without_knockouts_and_without_age(self):
        rows = [row("1", 70, age=41, questions=["Какой средний чек?"]), row("2", None, "review"),
                row("3", 99, "knockout", knocked=["location"]), row("4", 90, age=29), row("5", 60)]
        self.assertEqual(S.shortlist(VACANCY, 1, CARD_V1, rows, "2026-12-05", top=9)["negotiation_ids"],
                         ["4", "1", "5"])                    # fewer than asked: none without a score, no knock-out
        out = S.shortlist(VACANCY, 1, CARD_V1, rows, "2026-12-05", top=2)
        self.assertEqual(out["negotiation_ids"], ["4", "1"])
        doc = out["document"]
        self.assertIn("## 1. Кандидат 4 — 90/100", doc)
        self.assertIn("✅ Продажи B2B (обязательный, 60 %): Пояснение b2b.", doc)
        self.assertIn("Вывод: Вывод о 1.", doc)
        self.assertIn("- Какой средний чек?", doc)
        for absent in ("Кандидат 3", "Кандидат 2", "41", "29", "озраст"):
            self.assertNotIn(absent, doc)

    def test_chosen_responses_in_the_given_order_and_an_unscored_one_refused(self):
        rows = [row("1", 70), row("3", 95, "knockout", knocked=["location"]), row("4", 90)]
        out = S.shortlist(VACANCY, 1, CARD_V1, rows, "2026-12-05", picks=["3", "1"])
        self.assertEqual(out["negotiation_ids"], ["3", "1"])
        self.assertIn("Knock-out: «Работа в Новосибирске»", out["document"])
        with self.assertRaisesRegex(S.ScoreError, "9"):
            S.shortlist(VACANCY, 1, CARD_V1, rows, "2026-12-05", picks=["1", "9"])

    def test_nothing_to_put_in_is_refused(self):
        with self.assertRaises(S.ScoreError):
            S.shortlist(VACANCY, 1, CARD_V1, [row("3", 95, "knockout", knocked=["location"])], "2026-12-05")

    def test_a_hidden_name_reads_as_hidden(self):
        out = S.shortlist(VACANCY, 1, CARD_V1, [row("1", 70, name="")], "2026-12-05")
        self.assertIn("## 1. (имя скрыто) — 70/100", out["document"])

    def test_markdown_shortlist_redacts_contacts_in_title_explanation_verdict_and_questions(self):
        r = row("1", 85, questions=["Уточнить связь @cand_tg и почту cand@example.com"])
        r["resume_title"] = "Менеджер по продажам cand@example.com"
        r["body"]["criteria"][1]["explanation"] = "Опыт есть, тел. +7 (000) 000-11-22."
        r["body"]["verdict"] = "Сильный кандидат, Telegram: @cand_tg."
        doc = S.shortlist(VACANCY, 1, CARD_V1, [r], "2026-12-05")["document"]
        for secret in ("cand@example.com", "@cand_tg", "000-11-22"):
            self.assertNotIn(secret, doc)


# ── the shells ───────────────────────────────────────────────────────────────

class McpScoring(McpBase):
    def setUp(self):
        super().setUp()
        self.calls(("recruiter_card_save", {"vacancy_id": VACANCY, "card": CARD}))

    def test_queue_prepare_submit_then_matrix_and_shortlist(self):
        queue, prepared = self.calls(("recruiter_score_queue", {"vacancy_id": VACANCY}),
                                     ("recruiter_fit_prepare", {"negotiation_id": N1}))
        queue = self.data(queue)
        self.assertEqual((queue["waiting"], queue["card_version"]), (3, 1))
        self.assertEqual([i["negotiation_id"] for i in queue["items"]], [N1, N2, N3])
        task_id = self.data(prepared)["task_id"]
        submitted, after, matrix, short = self.calls(
            ("recruiter_submit", {"task_id": task_id, "answer": fit_answer(task_id)}),
            ("recruiter_score_queue", {"vacancy_id": VACANCY}),
            ("recruiter_matrix", {"vacancy_id": VACANCY}),
            ("recruiter_shortlist", {"vacancy_id": VACANCY}))
        self.assertEqual(self.data(submitted)["kept"], True)
        self.assertEqual(self.data(after)["waiting"], 2)
        matrix = self.data(matrix)
        self.assertEqual([(r["negotiation_id"], r["score"]) for r in matrix["rows"]], [(N1, 80)])
        self.assertIn("| 1 | Примеров Алексей | 80 |", matrix["table"])
        self.assertIn("# Шортлист: Менеджер по продажам ПО для ресторанов", self.data(short)["document"])

    def test_the_shortlist_as_a_file_in_the_brand(self):
        from recruiter.cv.extract import everything
        [prepared] = self.calls(("recruiter_fit_prepare", {"negotiation_id": N1}))
        task_id = self.data(prepared)["task_id"]
        self.calls(("recruiter_submit", {"task_id": task_id, "answer": fit_answer(task_id)}))
        pdf, docx = self.calls(("recruiter_shortlist", {"vacancy_id": VACANCY, "format": "pdf"}),
                               ("recruiter_shortlist", {"vacancy_id": VACANCY, "format": "docx"}))
        for result in (pdf, docx):
            seen = " ".join(everything(self.data(result)["file"]).split())
            self.assertIn("Шортлист: Менеджер по продажам ПО для ресторанов", seen)
            self.assertIn("Шортлист кандидатов", seen)               # the file's title property
            self.assertNotIn("Резюме кандидата", seen)
            self.assertIn("Примеров Алексей", seen)
            self.assertNotIn("✅", seen)                       # the bundled font has no emoji: ✓ instead
        self.assertIn("✓", everything(self.data(pdf)["file"]))

    def test_a_shortlist_before_any_score_says_what_to_do(self):
        [short] = self.calls(("recruiter_shortlist", {"vacancy_id": VACANCY}))
        self.assertTrue(short.is_error)
        self.assertIn("score the responses first", text(short))

    def test_tools_and_what_they_promise(self):
        from mcp.client import Client

        async def listed():
            async with Client(self.server) as client:
                return {t.name: t.annotations for t in (await client.list_tools()).tools}
        tools = asyncio.run(listed())
        for name in ("recruiter_score_queue", "recruiter_matrix", "recruiter_shortlist"):
            self.assertTrue(tools[name].read_only_hint, name)
        self.assertFalse(tools["recruiter_submit"].read_only_hint)          # it keeps the score of a response
        self.assertFalse(tools["recruiter_submit"].destructive_hint)
        self.assertFalse(tools["recruiter_submit"].open_world_hint)


class HermesScoring(HermesBase):
    def test_a_pass_through_the_plugins_model_then_the_matrix(self):
        self.hermes.model = answer_for({R3: STRONG})
        out = self.hermes.call("recruiter_score_responses", {"vacancy_id": VACANCY, "limit": 5})
        self.assertEqual({(s["negotiation_id"], s["score"]) for s in out["scored"]}, {(N1, 80), (N3, 100)}, out)
        self.assertEqual([(f["negotiation_id"], f["error"]) for f in out["failed"]], [(N2, "resume_unavailable")])
        self.assertTrue(all(c["task"] == "recruiter_assess" for c in self.hermes.llm_calls))
        matrix = self.hermes.call("recruiter_matrix", {"vacancy_id": VACANCY})
        self.assertEqual([r["negotiation_id"] for r in matrix["rows"]], [N3, N1])
        short = self.hermes.call("recruiter_shortlist", {"vacancy_id": VACANCY, "negotiation_ids": [N1]})
        self.assertEqual(short["negotiation_ids"], [N1])

    def test_the_shortlist_file_through_hermes(self):
        self.hermes.model = answer_for({})
        self.hermes.call("recruiter_fit", {"negotiation_id": N1})
        out = self.hermes.call("recruiter_shortlist", {"vacancy_id": VACANCY, "format": "docx"})
        self.assertTrue(out["file"].endswith(".docx"), out)
        self.assertIn("MEDIA:", out["next"])

    def test_one_response_through_recruiter_fit_is_kept(self):
        self.hermes.model = answer_for({})
        out = self.hermes.call("recruiter_fit", {"negotiation_id": N1})
        self.assertEqual((out.get("score"), out.get("kept")), (80, True), out)
        self.assertEqual(len(self.hermes.call("recruiter_matrix", {"vacancy_id": VACANCY})["rows"]), 1)

    def test_a_failed_model_call_says_the_scores_so_far_are_kept(self):
        def model(messages):
            raise TimeoutError("provider detail that must not show")
        self.hermes.model = model
        out = self.hermes.call("recruiter_score_responses", {"vacancy_id": VACANCY})
        self.assertIn("recruiter_assess", out["error"])
        self.assertIn("kept", out["error"])
        self.assertNotIn("provider detail", out["error"])

    def test_scoring_tools_pass_the_access_gate(self):
        self.hermes.policy_source = ""
        self.hermes.session_env = {"HERMES_SESSION_PLATFORM": "telegram", "HERMES_SESSION_CHAT_TYPE": "dm",
                                   "HERMES_SESSION_ACTOR_ID": "999"}                       # not in allowed_user_ids
        self.hermes.model = answer_for({})
        for name in ("recruiter_score_responses", "recruiter_matrix", "recruiter_shortlist"):
            out = self.hermes.call(name, {"vacancy_id": VACANCY})
            self.assertIn("error", out, name)
        self.assertEqual(self.hermes.llm_calls, [])


class Manifest(unittest.TestCase):
    def test_plugin_yaml_lists_the_scoring_tools(self):
        manifest = (Path(__file__).parent.parent / "plugin.yaml").read_text(encoding="utf-8")
        for name in ("recruiter_score_responses", "recruiter_matrix", "recruiter_shortlist"):
            self.assertIn(f"- {name}", manifest)


if __name__ == "__main__":
    unittest.main()
