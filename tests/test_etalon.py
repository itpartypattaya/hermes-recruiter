"""The etalon: the fit check measured against the recruiter's own decisions in the hh funnel.

Requirements (plan, section «Эталон для отбора» and the step «Скрипт эталона»; Codex's design review):
- Everything the result depends on is fixed before the model answers anything, by `sample`: which responses
  (response → resume → invited or rejected), the criteria card (version and digest), the model and its address,
  the cut score and the thresholds. `sample` asks the model nothing. The same funnel and seed give the same
  sample; at most N per class; the whole funnel is read, page by page.
- Invited are the responses the recruiter moved on (call, consider, …), rejected those refused by the employer;
  the collections must exist at the vacancy. A response listed in both is left out. With the hh history, a
  rejected response that was first invited counts as invited (a refusal after a call is not a resume decision);
  without paid access hh refuses the history, and the human is told to fix the sample without it.
- `run` scores the sample with the manifest's model through the same fit check the tools use, and keeps the
  vacancy's working scores and matrix untouched. A closed resume or two unusable answers are «not scored»; an hh
  limit or a model failure stops the run with nothing marked, and the next run asks the model only for the rest.
  A line cut off mid-write is scored again. A card changed after the sample, or another employer account, stops
  the run: it would measure other rules.
- The plugin «drops» a response on a knock-out (with or without a score) or a confident score below the cut
  score; a score that needs a human look is not a drop; no score is shown apart; the rates count only scored
  responses, the same rates over the whole sample count every response without an outcome against the plugin.
  A verdict needs all thresholds; passing only on the scored part is a separate verdict; an unfinished run has
  none. Rates carry a 95 % Wilson interval. Other cut scores are shown for reference and change no verdict.
  Without hh's history (decision of 06.12) a cut below its threshold with recall and knock-outs passing is «not
  proven», not failed, and the report says why; a recall or knock-outs past their thresholds fail all the same.
- The report holds counts and rates only: no names, no response or resume ids.
- A fit by resume gives the model the same text as a fit by response (only the task id differs).
- Folders of samples fixed more than 180 days ago are deleted at the next sample.
- The model client posts the fixed model with temperature 0 and never prints the key.
- A sample can fix the model's reasoning effort with the model (OpenAI's reasoning models take temperature 0 only
  with reasoning off, `none`): the manifest keeps it and every request of the run sends it; a sample without one
  sends nothing extra.
No network: fake hh (tests/_fakehh.py), a fake model, a fake HTTP session for the model client.
"""
import asyncio
import contextlib
import copy
import io
import json
import os
import re
import shutil
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from recruiter import etalon as CLI
from recruiter.assess import cards
from recruiter.assess import etalon as E
from recruiter.assess.llm import ChatModel, ModelError, check_base_url
from tests._fakehh import R1, error, fixture
from tests.test_assess_tools import CARD, SETTINGS, VACANCY, task_of
from tests.test_scoring import KNOCKED, N1, STRONG, WEAK, ServiceBase, answer_for

MODEL = "test-model-1"
BASE = "https://llm.example.com/v1"
CLI_RESUME = re.compile(r"document_id=hh-resume:(\w+)")


def collections(*names):
    return {"collections": [{"id": n, "name": n, "counters": {"total": 0}, "sub_collections": []} for n in names]}


class FakeModel:
    """The model behind ChatModel: answers fits like the tests' model, can fail on a given call."""

    def __init__(self, case):
        self.case = case
        self.seen = None
        self.fail_on: int | None = None
        self.on_first = None          # an async callback run while the model answers its first call

    def __call__(self, model):
        self.seen = model
        return self

    async def __aenter__(self):
        return self.generate

    async def __aexit__(self, *exc):
        return False

    async def generate(self, messages):
        self.case.model_calls += 1
        if self.fail_on is not None and self.case.model_calls == self.fail_on:
            raise ModelError("the model answered 503: busy")
        if self.on_first and self.case.model_calls == 1:
            await self.on_first()
        prompt = messages[0]["content"]
        resume = CLI_RESUME.search(prompt).group(1)
        if resume in self.case.garbage:
            return "not json at all"
        return answer_for(self.case.judged)(messages)


class Base(ServiceBase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.hh.collection_index = collections("response", "phone_interview", "consider", "discard_by_employer")
        self.template = fixture("negotiations_response.json")["items"][0]
        self.next_id = 0
        self.garbage: set[str] = set()
        self.model = FakeModel(self)

    def add(self, collection: str, n: int, judged: dict | None = None) -> list[tuple[str, str]]:
        """n responses in a funnel collection, each with its own resume (a copy of the full one)."""
        out = []
        listing = self.hh.collection_lists.setdefault(collection, {"items": []})
        for _ in range(n):
            self.next_id += 1
            nid, rid = str(4_100_000_000 + self.next_id), f"e{self.next_id:031x}"
            item = copy.deepcopy(self.template)
            item["id"] = nid
            item["resume"]["id"] = rid
            listing["items"].append(item)
            resume = copy.deepcopy(fixture("resume_full.json"))
            resume["id"] = rid
            self.hh.resumes[rid] = resume
            if judged:
                self.judged[rid] = judged
            out.append((nid, rid))
        return out

    def sample(self, folder="run", **kw):
        kw.setdefault("per_class", 40)
        return self.wait(CLI.sample(self.a, self.root, VACANCY, MODEL, BASE, folder=self.root / folder, **kw))

    def run_etalon(self, folder="run"):
        return self.wait(CLI.run(self.a, self.root / folder, self.model))

    def labels(self, manifest):
        return {i["negotiation"]: i["label"] for i in manifest["sample"]}


class Sample(Base):
    def test_the_sample_fixes_the_responses_card_model_and_rules_before_the_model_is_asked(self):
        inv = self.add("phone_interview", 3) + self.add("consider", 2)
        rej = self.add("discard_by_employer", 4)
        m = self.sample()
        self.assertEqual(self.model_calls, 0)
        self.assertEqual(self.labels(m), {**{n: "invited" for n, _ in inv}, **{n: "rejected" for n, _ in rej}})
        self.assertEqual({i["negotiation"]: i["resume"] for i in m["sample"]}, dict(inv + rej))
        self.assertEqual(m["card"]["version"], 1)
        self.assertEqual(m["card"]["digest"], cards.load(self.state, self.hh.me["employer"]["id"], VACANCY).card.digest)
        self.assertEqual((m["model"]["name"], m["model"]["base_url"], m["model"]["host"]),
                         (MODEL, BASE, "llm.example.com"))
        self.assertEqual((m["cut_score"], m["thresholds"]), (50, {"recall": 0.9, "cut": 0.4, "knockout": 0.05}))
        self.assertEqual(m["classes"], {"invited": ["phone_interview", "consider"], "rejected": ["discard_by_employer"]})
        on_disk = json.loads((self.root / "run" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["sample"], m["sample"])

    def test_the_same_funnel_and_seed_give_the_same_sample_capped_per_class(self):
        self.add("phone_interview", 5)
        self.add("discard_by_employer", 30)
        a = self.sample("a", per_class=10, seed=7)
        b = self.sample("b", per_class=10, seed=7)
        c = self.sample("c", per_class=10, seed=8)
        self.assertEqual(a["sample"], b["sample"])
        self.assertNotEqual(a["sample"], c["sample"])
        self.assertEqual(sum(1 for i in a["sample"] if i["label"] == "rejected"), 10)
        self.assertEqual(a["population"]["rejected"], 30)

    def test_the_whole_funnel_is_read_page_by_page(self):
        self.add("phone_interview", 2)
        rej = self.add("discard_by_employer", 150)                       # two hh pages of 100
        m = self.sample(per_class=200)
        self.assertEqual({n for n, label in self.labels(m).items() if label == "rejected"}, {n for n, _ in rej})
        self.assertEqual(m["population"]["rejected"], 150)
        self.assertFalse(m["population"]["truncated"])

    def test_collections_must_exist_at_the_vacancy(self):
        self.add("phone_interview", 2)
        self.add("discard_by_employer", 2)
        with self.assertRaises(E.EtalonError) as ctx:
            self.sample(invited="interview")
        self.assertIn("phone_interview", str(ctx.exception))          # the collections it has are named
        self.hh.collection_index = collections("response", "discard_by_employer")
        with self.assertRaises(E.EtalonError):
            self.sample("b")                                           # no invited collection at all

    def test_no_saved_card_or_a_card_without_weighted_criteria_is_refused(self):
        self.add("phone_interview", 2)
        self.add("discard_by_employer", 2)
        with self.assertRaises(E.EtalonError):
            self.wait(CLI.sample(self.a, self.root, "900000102", MODEL, BASE, folder=self.root / "x"))
        knockout_only = {"title": "t", "criteria": [CARD["criteria"][0]]}
        self.wait(self.a.card_save(VACANCY, knockout_only))
        with self.assertRaises(E.EtalonError) as ctx:
            self.sample()
        self.assertIn("weighted", str(ctx.exception))

    def test_a_fixed_sample_is_never_overwritten(self):
        self.add("phone_interview", 2)
        self.add("discard_by_employer", 2)
        first = self.sample()
        with self.assertRaises(E.EtalonError):
            self.sample(seed=99)
        self.assertEqual(CLI.load_manifest(self.root / "run")["sample"], first["sample"])

    def test_a_manifest_without_a_run_id_is_refused(self):
        self.add("phone_interview", 1)
        self.add("discard_by_employer", 1)
        self.sample()
        path = self.root / "run" / "manifest.json"
        m = json.loads(path.read_text(encoding="utf-8"))
        del m["run"]
        path.write_text(json.dumps(m), encoding="utf-8")
        with self.assertRaises(E.EtalonError):
            CLI.report(self.root / "run")

    def test_results_left_from_another_sample_never_count_for_a_new_one(self):
        self.add("phone_interview", 2, STRONG)
        self.add("discard_by_employer", 2, KNOCKED)
        self.sample()
        self.run_etalon()
        (self.root / "run" / "manifest.json").unlink()                 # the manifest removed, the results left
        with self.assertRaises(E.EtalonError):
            self.sample()
        (self.root / "other").mkdir()
        (self.root / "other" / "results.jsonl").write_bytes((self.root / "run" / "results.jsonl").read_bytes())
        (self.root / "run" / "results.jsonl").unlink()
        self.sample("fresh")
        shutil.copy(self.root / "other" / "results.jsonl", self.root / "fresh" / "results.jsonl")
        _, outcome = CLI.report(self.root / "fresh")
        self.assertEqual(outcome["main"]["verdict"], "incomplete")     # the old lines belong to another run

    def test_a_response_listed_both_as_invited_and_rejected_is_left_out(self):
        (nid, _), = self.add("phone_interview", 1)
        self.add("discard_by_employer", 2)
        moved = copy.deepcopy(self.hh.collection_lists["phone_interview"]["items"][0])
        self.hh.collection_lists["discard_by_employer"]["items"].append(moved)
        m = self.sample()
        self.assertNotIn(nid, self.labels(m))
        self.assertEqual(m["population"]["in_both"], 1)

    def test_with_history_a_refusal_after_a_call_counts_as_invited(self):
        self.add("phone_interview", 1)
        (after_call, r1), (plain, r2) = self.add("discard_by_employer", 2)
        self.hh.histories[r1] = {"vacancies": [{"id": VACANCY, "items": [
            {"created_at": "2026-11-01T10:00:00+0300", "employer_state": {"id": "phone_interview"}},
            {"created_at": "2026-11-03T10:00:00+0300", "employer_state": {"id": "discard_by_employer"}}]}]}
        self.hh.histories[r2] = {"vacancies": [{"id": "900000102", "items": [    # invited, but to another vacancy
            {"created_at": "2026-11-01T10:00:00+0300", "employer_state": {"id": "phone_interview"}}]}]}
        m = self.sample(history=True)
        self.assertEqual((self.labels(m)[after_call], self.labels(m)[plain]), ("invited", "rejected"))
        self.assertEqual((m["history"], m["relabeled"]), ("used", 1))
        without = self.sample("b")
        self.assertEqual((self.labels(without)[after_call], without["history"]), ("rejected", "not_used"))

    def test_the_history_is_read_for_the_whole_funnel_before_sampling(self):
        self.add("phone_interview", 1)
        rejected = self.add("discard_by_employer", 10)
        called = rejected[6][1]
        self.hh.histories[called] = {"vacancies": [{"id": VACANCY, "items": [
            {"created_at": "2026-11-01T10:00:00+0300", "employer_state": {"id": "phone_interview"}}]}]}
        m = self.sample(per_class=1, history=True)
        # the one called and refused later belongs to the invited pool even when the sample of the rejected
        # would not have drawn it
        self.assertEqual((m["population"]["invited"], m["population"]["rejected"], m["relabeled"]), (2, 9, 1))

    def test_without_paid_access_the_history_is_refused_with_what_to_do(self):
        self.add("phone_interview", 1)
        self.add("discard_by_employer", 1)
        self.hh.history_paid = False
        with self.assertRaises(E.EtalonError) as ctx:
            self.sample(history=True)
        self.assertIn("without --history", str(ctx.exception))
        self.assertFalse((self.root / "run" / "manifest.json").exists())

    def test_samples_older_than_180_days_are_deleted_at_the_next_sample(self):
        self.add("phone_interview", 1)
        self.add("discard_by_employer", 1)
        for name, age_days in (("old", 181), ("young", 179)):
            folder = self.root / "etalon" / name
            folder.mkdir(parents=True)
            (folder / "manifest.json").write_text(json.dumps({"created_at": self.now - age_days * 86400}),
                                                  encoding="utf-8")
        self.sample()
        self.assertFalse((self.root / "etalon" / "old").exists())
        self.assertTrue((self.root / "etalon" / "young").exists())

    def test_a_purge_cut_short_does_not_leave_the_ids_behind(self):
        folder = self.root / "etalon" / "old"
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps({"created_at": self.now - 200 * 86400}), encoding="utf-8")
        (folder / "results.jsonl").write_text('{"negotiation": "x"}\n', encoding="utf-8")
        with unittest.mock.patch.object(CLI.shutil, "rmtree", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                CLI.purge_old(self.root, self.now)
        self.assertFalse((folder / "results.jsonl").exists())


class Run(Base):
    def setUp(self):
        super().setUp()
        self.inv = self.add("phone_interview", 4, STRONG)
        self.rej = self.add("discard_by_employer", 4, WEAK)
        self.sample()

    def results(self):
        return CLI.load_results(self.root / "run", CLI.load_manifest(self.root / "run")["run"])

    def test_the_run_scores_the_sample_with_the_manifests_model_and_leaves_the_vacancy_scores_alone(self):
        out = self.run_etalon()
        self.assertEqual((out["scored"], out["failed"], out["left"], out["stopped"]), (8, 0, 0, None))
        self.assertEqual(self.model.seen["name"], MODEL)
        rows = self.results()
        self.assertEqual({rows[n]["score"] for n, _ in self.inv}, {100})
        self.assertEqual({rows[n]["score"] for n, _ in self.rej}, {60})
        self.assertEqual(self.state.scores(self.hh.me["employer"]["id"], VACANCY, 0), [])
        self.assertEqual(self.wait(self.a.matrix(VACANCY))["rows"], [])

    def test_a_closed_resume_and_two_unusable_answers_are_not_scored(self):
        del self.hh.resumes[self.inv[0][1]]
        self.garbage.add(self.rej[0][1])
        out = self.run_etalon()
        self.assertEqual((out["scored"], out["failed"]), (6, 2))
        rows = self.results()
        self.assertEqual((rows[self.inv[0][0]]["error"], rows[self.rej[0][0]]["error"]),
                         ("resume_unavailable", "invalid_output"))

    def test_an_hh_limit_stops_the_run_and_the_next_run_asks_the_model_only_for_the_rest(self):
        third = sorted(self.inv + self.rej)[2][1]
        self.hh.fail_next[("GET", f"/resumes/{third}")] = error("view_limit_exceeded")
        out = self.run_etalon()
        self.assertEqual((out["scored"], out["failed"]), (2, 0))
        self.assertTrue(out["stopped"].startswith("hh:"))
        self.assertEqual(len(self.results()), 2)                          # nothing marked for the stopped one
        again = self.run_etalon()
        self.assertEqual((again["scored"], again["left"], again["stopped"]), (6, 0, None))
        self.assertEqual(self.model_calls, 8)                             # nobody scored twice

    def test_a_model_failure_stops_the_run_with_nothing_marked(self):
        self.model.fail_on = 2
        out = self.run_etalon()
        self.assertEqual((out["scored"], out["left"]), (1, 7))
        self.assertTrue(out["stopped"].startswith("model:"))
        self.assertEqual(len(self.results()), 1)

    def test_a_line_cut_off_mid_write_is_scored_again(self):
        self.run_etalon()
        path = self.root / "run" / "results.jsonl"
        text = path.read_text(encoding="utf-8")
        path.write_text(text[: len(text) - 25], encoding="utf-8")       # the last line lost its end
        self.assertEqual(len(self.results()), 7)
        again = self.run_etalon()
        self.assertEqual((again["scored"], self.model_calls), (1, 9))
        _, outcome = CLI.report(self.root / "run")
        self.assertNotEqual(outcome["main"]["verdict"], "incomplete")

    def test_the_card_fixed_by_the_sample_is_used_even_if_the_recruiter_saves_another_meanwhile(self):
        async def edit_card():
            await self.a.card_save(VACANCY, edits=[{"op": "update", "id": "materials", "set": {"weight": 50}}])
        self.model.on_first = edit_card                                 # version 2 saved during the first answer
        self.run_etalon()
        self.assertEqual(self.wait(self.a.card(VACANCY))["version"], 2)
        rows = self.results()
        self.assertEqual({rows[n]["score"] for n, _ in self.rej}, {60})  # version 1; version 2 would give 55

    def test_a_fixed_card_version_whose_content_differs_stops_the_run(self):
        body = json.dumps({**CARD, "instructions": "другая карточка"}, ensure_ascii=False)
        self.state._db.execute("UPDATE cards SET body = ? WHERE vacancy = ? AND version = 1", (body, VACANCY))
        with self.assertRaises(E.EtalonError):
            self.run_etalon()
        self.assertEqual(self.model_calls, 0)

    def test_two_runs_in_one_folder_at_once_are_refused(self):
        from recruiter.core.locking import FileLock
        with FileLock(self.root / "run" / "run.lock"):
            with self.assertRaises(E.EtalonError) as ctx:
                self.run_etalon()
        self.assertIn("another run", str(ctx.exception))
        self.assertEqual(self.model_calls, 0)

    def test_a_network_failure_on_the_way_to_hh_stops_the_run_cleanly(self):
        real = self.service.client.resume
        calls = {"n": 0}

        async def flaky(resume_id):
            calls["n"] += 1
            if calls["n"] == 2:
                raise asyncio.TimeoutError()
            return await real(resume_id)
        self.service.client.resume = flaky
        out = self.run_etalon()
        self.assertEqual((out["scored"], out["stopped"]), (1, "network: TimeoutError"))
        self.assertEqual(len(self.results()), 1)

    def test_another_employer_account_stops_the_run(self):
        self.hh.me["employer"]["id"] = "900002"
        with self.assertRaises(E.EtalonError) as ctx:
            self.run_etalon()
        self.assertIn("another hh employer account", str(ctx.exception))     # the human is told why
        self.assertEqual(self.model_calls, 0)

    def test_the_report_holds_no_names_and_no_ids(self):
        self.run_etalon()
        text, _ = CLI.report(self.root / "run")
        stored = (self.root / "run" / "report.json").read_text(encoding="utf-8") + text
        for nid, rid in self.inv + self.rej:
            self.assertNotIn(nid, stored)
            self.assertNotIn(rid, stored)
        resume = fixture("resume_full.json")
        for name in (resume["first_name"], resume["last_name"]):
            self.assertNotIn(name, stored)
        self.assertIn("Полнота по «звать»", text)

    def test_strong_invited_and_weak_rejected_pass_at_cut_70_and_not_at_50(self):
        self.run_etalon()
        m = CLI.load_manifest(self.root / "run")
        results = self.results()
        self.assertEqual(m["history"], "not_used")
        self.assertEqual(E.measure(m["sample"], results, 70, m["thresholds"], "not_used")["verdict"], "pass")
        # 60 ≥ 50: the rejected are kept, the invited too — without the history that is «not proven», with it a fail
        self.assertEqual(E.measure(m["sample"], results, 50, m["thresholds"], "not_used")["verdict"], "not_proven")
        self.assertEqual(E.measure(m["sample"], results, 50, m["thresholds"], "used")["verdict"], "fail")
        outcome = E.evaluate(m, results)
        self.assertEqual(outcome["main"]["verdict"], "not_proven")      # the manifest's 50, whatever the grid says
        self.assertEqual({g["cut_score"]: g["verdict"] for g in outcome["grid"]}[70], "pass")


class Measure(unittest.TestCase):
    T = dict(E.THRESHOLDS)

    @staticmethod
    def sample(invited: int, rejected: int):
        return ([{"negotiation": f"i{n}", "label": "invited"} for n in range(invited)]
                + [{"negotiation": f"r{n}", "label": "rejected"} for n in range(rejected)])

    @staticmethod
    def rows(prefix, *specs):
        out, n = {}, 0
        for count, row in specs:
            for _ in range(count):
                out[f"{prefix}{n}"] = row
                n += 1
        return out

    def test_what_counts_as_a_drop(self):
        d = E.decision
        self.assertEqual(d({"status": "scored", "outcome": "knockout", "score": None}, 50), "cut")
        self.assertEqual(d({"status": "scored", "outcome": "knockout", "score": 90}, 50), "cut")
        self.assertEqual(d({"status": "scored", "outcome": "scored", "score": 49}, 50), "cut")
        self.assertEqual(d({"status": "scored", "outcome": "scored", "score": 50}, 50), "kept")
        self.assertEqual(d({"status": "scored", "outcome": "review", "score": 10}, 50), "kept")   # a human looks
        self.assertEqual(d({"status": "scored", "outcome": "review", "score": None}, 50), "null")
        self.assertEqual(d({"status": "failed", "error": "invalid_output"}, 50), "failed")
        self.assertEqual(d(None, 50), "pending")

    KEPT = {"status": "scored", "outcome": "scored", "score": 80}
    LOW = {"status": "scored", "outcome": "scored", "score": 20}
    KO = {"status": "scored", "outcome": "knockout", "score": None}
    NULL = {"status": "scored", "outcome": "review", "score": None}
    FAILED = {"status": "failed", "error": "resume_unavailable"}

    def verdict(self, inv_rows, rej_rows, invited=20, rejected=10):
        results = {**self.rows("i", *inv_rows), **self.rows("r", *rej_rows)}
        return E.measure(self.sample(invited, rejected), results, 50, self.T, "used")   # the rules with the history

    def test_the_thresholds_hold_at_their_boundaries(self):
        ok = self.verdict([(18, self.KEPT), (1, self.LOW), (1, self.KO)], [(4, self.LOW), (6, self.KEPT)])
        self.assertEqual(ok["rates"]["recall"]["value"], 0.9)
        self.assertEqual(ok["rates"]["knockout"]["value"], 0.05)
        self.assertEqual(ok["rates"]["cut"]["value"], 0.4)
        self.assertEqual(ok["verdict"], "pass")
        two_ko = self.verdict([(18, self.KEPT), (2, self.KO)], [(4, self.LOW), (6, self.KEPT)])
        self.assertEqual(two_ko["verdict"], "fail")                     # 10 % of the invited knocked out
        low_cut = self.verdict([(20, self.KEPT)], [(3, self.LOW), (7, self.KEPT)])
        self.assertEqual(low_cut["verdict"], "fail")

    def test_no_score_is_kept_apart_from_the_rates_and_counts_against_the_plugin_over_the_whole_sample(self):
        out = self.verdict([(17, self.KEPT), (3, self.NULL)], [(4, self.LOW), (6, self.KEPT)])
        self.assertEqual((out["rates"]["recall"]["k"], out["rates"]["recall"]["n"]), (17, 17))
        self.assertEqual(out["counts"]["invited"]["null"], 3)
        self.assertEqual(out["whole"]["recall"]["value"], 0.85)        # the matrix puts them after every score
        self.assertEqual(out["verdict"], "pass_on_scored")

    def test_unscored_invited_count_against_the_plugin_over_the_whole_sample(self):
        out = self.verdict([(18, self.KEPT), (2, self.FAILED)], [(4, self.LOW), (6, self.KEPT)])
        self.assertEqual(out["rates"]["recall"]["value"], 1.0)
        self.assertEqual(out["whole"]["recall"]["value"], 0.9)
        self.assertEqual(out["whole"]["knockout"]["value"], 0.1)        # each could have been a knock-out
        self.assertEqual(out["verdict"], "pass_on_scored")
        self.assertEqual(out["counts"]["invited"]["failures"], {"resume_unavailable": 2})

    def test_an_unfinished_run_has_no_verdict_and_an_empty_class_has_nothing_to_count(self):
        unfinished = self.verdict([(19, self.KEPT)], [(4, self.LOW), (6, self.KEPT)])
        self.assertEqual(unfinished["verdict"], "incomplete")
        self.assertEqual(self.verdict([(20, self.KEPT)], [(10, self.FAILED)])["verdict"], "insufficient")

    def test_wilson_interval(self):
        low, high = E.wilson(30, 30)
        self.assertAlmostEqual(low, 0.8865, places=3)
        self.assertEqual(high, 1.0)
        low, high = E.wilson(36, 40)
        self.assertAlmostEqual(low, 0.7695, places=3)
        self.assertAlmostEqual(high, 0.9604, places=3)
        self.assertIsNone(E.wilson(0, 0))

    def test_the_report_shows_rates_with_their_interval_and_the_verdict(self):
        sample = self.sample(20, 10)
        results = {**self.rows("i", (18, self.KEPT), (1, self.LOW), (1, self.KO)),
                   **self.rows("r", (4, self.LOW), (6, self.KEPT))}
        manifest = {"vacancy": VACANCY, "model": {"name": MODEL, "host": "llm.example.com"},
                    "card": {"version": 3, "digest": "abcdef0123456789"}, "per_class": 40, "seed": 1,
                    "population": {"invited": 20, "rejected": 10, "truncated": False},
                    "classes": {"invited": ["phone_interview"], "rejected": ["discard_by_employer"]},
                    "history": "not_used", "relabeled": 0, "cut_score": 50, "grid": [30, 70],
                    "thresholds": self.T, "sample": sample}
        text = E.report(manifest, E.evaluate(manifest, results))
        self.assertIn("18/20 = 90,0 %", text)
        self.assertIn("4/10 = 40,0 %", text)
        self.assertIn(E.VERDICTS["pass"], text)
        self.assertIn("отказы после звонка", text)                       # no history: the caveat is said
        self.assertIn("зачёт не меняют", text)

    def test_the_report_names_the_reasoning_effort_and_whether_temperature_was_fixed(self):
        sample = self.sample(2, 2)
        results = {**self.rows("i", (2, self.KEPT)), **self.rows("r", (2, self.LOW))}
        base = {"vacancy": VACANCY, "card": {"version": 3, "digest": "abcdef0123456789"}, "per_class": 40, "seed": 1,
                "population": {"invited": 2, "rejected": 2, "truncated": False},
                "classes": {"invited": ["phone_interview"], "rejected": ["discard_by_employer"]},
                "history": "not_used", "relabeled": 0, "cut_score": 50, "grid": [30, 70],
                "thresholds": self.T, "sample": sample}
        def line(effort):
            m = {**base, "model": {"name": MODEL, "host": "llm.example.com", "reasoning_effort": effort}}
            return next(x for x in E.report(m, E.evaluate(m, results)).splitlines() if x.startswith("- Модель:"))
        self.assertIn("reasoning `none`, temperature 0", line("none"))
        self.assertIn("reasoning `medium`", line("medium"))
        self.assertNotIn("temperature 0", line("medium"))               # reasoning on: no temperature was sent
        self.assertTrue(line(None).endswith("temperature 0"))           # an old manifest: as before


class WithoutHistory(unittest.TestCase):
    """Plan, decision of 06.12: without hh's history the «rejected» hold refusals after a call too — the cut is a
    lower bound there, the recall is clean. A run that keeps the invited and cuts too few of the rejected is «not
    proven», not failed, and the report says why; a recall or knock-outs past their thresholds fail all the same; with
    the history the verdicts stay as they were."""
    T = dict(E.THRESHOLDS)
    KEPT, LOW, KO = Measure.KEPT, Measure.LOW, Measure.KO

    def manifest(self, history: str, inv_rows, rej_rows, invited=20, rejected=10):
        sample = Measure.sample(invited, rejected)
        results = {**Measure.rows("i", *inv_rows), **Measure.rows("r", *rej_rows)}
        m = {"vacancy": VACANCY, "model": {"name": MODEL, "host": "llm.example.com"},
             "card": {"version": 3, "digest": "abcdef0123456789"}, "per_class": 40, "seed": 1,
             "population": {"invited": invited, "rejected": rejected, "truncated": False},
             "classes": {"invited": ["phone_interview"], "rejected": ["discard_by_employer"]},
             "history": history, "relabeled": 0, "cut_score": 50, "grid": [30, 70], "thresholds": self.T,
             "sample": sample}
        return m, E.evaluate(m, results)

    LOW_CUT = ([(20, (KEPT))], [(3, LOW), (7, KEPT)])                   # recall 100 %, cut 30 %

    def test_a_cut_below_its_threshold_alone_is_not_proven_without_the_history(self):
        _, out = self.manifest("not_used", *self.LOW_CUT)
        self.assertEqual(out["main"]["verdict"], "not_proven")
        self.assertEqual(out["main"]["rates"]["cut"]["value"], 0.3)

    def test_with_the_history_the_same_run_fails(self):
        _, out = self.manifest("used", *self.LOW_CUT)
        self.assertEqual(out["main"]["verdict"], "fail")

    def test_a_recall_below_its_threshold_fails_without_the_history_too(self):
        _, out = self.manifest("not_used", [(17, self.KEPT), (3, self.LOW)], [(3, self.LOW), (7, self.KEPT)])
        self.assertEqual(out["main"]["verdict"], "fail")
        _, out = self.manifest("not_used", [(17, self.KEPT), (3, self.LOW)], [(5, self.LOW), (5, self.KEPT)])
        self.assertEqual(out["main"]["verdict"], "fail")                # the cut passes, the recall does not

    def test_too_many_knock_outs_of_the_invited_fail_without_the_history_too(self):
        _, out = self.manifest("not_used", [(18, self.KEPT), (2, self.KO)], [(3, self.LOW), (7, self.KEPT)])
        self.assertEqual(out["main"]["verdict"], "fail")

    def test_not_proven_needs_the_invited_to_pass_over_the_whole_sample_too(self):
        """Codex 06.12, finding 8: 8 of 10 invited kept and 2 not scored — the scored part passes, the whole sample
        (recall 80 %, unscored counted against the plugin) does not: a fail, not «not proven»."""
        _, out = self.manifest("not_used", [(8, self.KEPT), (2, Measure.FAILED)], [(3, self.LOW), (7, self.KEPT)],
                               invited=10)
        self.assertEqual(out["main"]["rates"]["recall"]["value"], 1.0)
        self.assertEqual(out["main"]["whole"]["recall"]["value"], 0.8)
        self.assertEqual(out["main"]["verdict"], "fail")

    def test_a_pass_stays_a_pass_without_the_history(self):
        _, out = self.manifest("not_used", [(20, self.KEPT)], [(4, self.LOW), (6, self.KEPT)])
        self.assertEqual(out["main"]["verdict"], "pass")

    def test_the_grid_follows_the_same_rule(self):
        _, out = self.manifest("not_used", *self.LOW_CUT)
        self.assertEqual({g["cut_score"]: g["verdict"] for g in out["grid"]}, {30: "not_proven", 70: "not_proven"})

    def test_the_report_says_why_it_is_not_proven(self):
        m, out = self.manifest("not_used", *self.LOW_CUT)
        text = E.report(m, out)
        self.assertIn("Не доказано", text)
        self.assertIn("отказы после звонка", text)
        self.assertIn("нижняя граница", text)
        self.assertIn("--history", text)
        self.assertNotIn("Незачёт", text)


class SameText(Base):
    def test_a_fit_by_resume_gives_the_model_the_same_text_as_a_fit_by_response(self):
        by_response = self.wait(self.a.prepare("fit", negotiation_id=N1))
        by_resume = self.wait(self.a.prepare("fit", vacancy_id=VACANCY, resume_id=R1))
        self.assertNotEqual(by_response["task_id"], by_resume["task_id"])
        self.assertEqual(by_response["prompt"].replace(by_response["task_id"], "T"),
                         by_resume["prompt"].replace(by_resume["task_id"], "T"))
        self.assertNotEqual(task_of(by_response["prompt"]), "")


class FakeHttp:
    def __init__(self, status=200, body=None, raises=None):
        self.status, self.body, self.raises = status, body, raises
        self.posts = []

    def __call__(self):
        return self

    async def close(self):
        pass

    def post(self, url, json=None, headers=None, allow_redirects=True):
        self.posts.append((url, json, headers, allow_redirects))
        if self.raises:
            raise self.raises
        outer = self

        class Resp:
            status = outer.status

            async def read(self):
                if isinstance(outer.body, bytes):
                    return outer.body
                text = outer.body if isinstance(outer.body, str) else __import__("json").dumps(outer.body)
                return text.encode("utf-8")

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False
        return Resp()


class ClientDisconnected(Exception):
    __module__ = "aiohttp.client_exceptions"


class Model(unittest.TestCase):
    KEY = "sk-test-0123456789"

    def ask(self, http, messages=None):
        async def go():
            async with ChatModel(BASE + "/", MODEL, self.KEY, session_factory=http) as model:
                return await model(messages or [{"role": "user", "content": "привет"}])
        return asyncio.run(go())

    def test_it_posts_the_fixed_model_with_temperature_zero(self):
        http = FakeHttp(body={"choices": [{"message": {"content": "{\"ok\": true}"}}]})
        self.assertEqual(self.ask(http), "{\"ok\": true}")
        url, body, headers, redirects = http.posts[0]
        self.assertEqual(url, BASE + "/chat/completions")
        self.assertEqual((body["model"], body["temperature"]), (MODEL, 0))
        self.assertEqual(headers["Authorization"], f"Bearer {self.KEY}")
        self.assertFalse(redirects)                     # a redirect must not carry the resume to another address
        self.assertNotIn("reasoning_effort", body)

    def test_a_named_reasoning_effort_goes_with_every_request(self):
        http = FakeHttp(body={"choices": [{"message": {"content": "{\"ok\": true}"}}]})

        async def go():
            async with ChatModel(BASE, MODEL, self.KEY, session_factory=http, reasoning_effort="none") as model:
                await model([{"role": "user", "content": "раз"}])
                await model([{"role": "user", "content": "два"}])
        asyncio.run(go())
        self.assertEqual([(b["temperature"], b["reasoning_effort"]) for _, b, _, _ in http.posts], [(0, "none")] * 2)

    def test_a_reasoning_effort_other_than_none_goes_without_temperature(self):
        # OpenAI's reasoning models answer 400 to a temperature with reasoning on: only `none` takes temperature 0
        http = FakeHttp(body={"choices": [{"message": {"content": "{\"ok\": true}"}}]})

        async def go():
            async with ChatModel(BASE, MODEL, self.KEY, session_factory=http, reasoning_effort="medium") as model:
                await model([{"role": "user", "content": "раз"}])
        asyncio.run(go())
        body = http.posts[0][1]
        self.assertEqual(body["reasoning_effort"], "medium")
        self.assertNotIn("temperature", body)

    def test_a_redirect_is_an_error(self):
        http = FakeHttp(status=307, body="")
        with self.assertRaises(ModelError) as ctx:
            self.ask(http)
        self.assertIn("307", str(ctx.exception))
        self.assertEqual(len(http.posts), 1)

    def test_an_error_shows_the_status_and_the_providers_code_only(self):
        echo = {"error": {"code": "invalid_request_error", "message": f"bad input near 'Алексей Примеров' {self.KEY}"}}
        with self.assertRaises(ModelError) as ctx:
            self.ask(FakeHttp(status=400, body=echo))
        message = str(ctx.exception)
        self.assertIn("400", message)
        self.assertIn("invalid_request_error", message)
        for leak in ("Алексей", "Примеров", self.KEY):
            self.assertNotIn(leak, message)
        with self.assertRaises(ModelError) as ctx:
            self.ask(FakeHttp(status=401, body=f"invalid key {self.KEY}"))
        self.assertNotIn(self.KEY, str(ctx.exception))
        with self.assertRaises(ModelError):
            self.ask(FakeHttp(body={"choices": [{"message": {"content": "  "}}]}))
        with self.assertRaises(ModelError):
            self.ask(FakeHttp(body="<html>gateway</html>"))
        with self.assertRaises(ModelError):
            self.ask(FakeHttp(body=b"\xff\xfe broken"))                 # not UTF-8: an error, not a traceback
        garbled = b'{"choices": [{"message": {"content": "\xd0 \xff"}}]}'
        with self.assertRaises(ModelError):
            self.ask(FakeHttp(body=garbled))                            # broken UTF-8 inside the text: no fit from it
        for value in (self.KEY, "resp-4100000001-x", "AbcDef0123"):    # a key, an id: not shown as a code
            with self.assertRaises(ModelError) as ctx:
                self.ask(FakeHttp(status=400, body={"error": {"code": value, "type": value}}))
            self.assertNotIn(value, str(ctx.exception))

    def test_network_failures_become_model_errors_and_bugs_do_not(self):
        with self.assertRaises(ModelError):
            self.ask(FakeHttp(raises=ClientDisconnected("server disconnected")))
        with self.assertRaises(ModelError):
            self.ask(FakeHttp(raises=asyncio.TimeoutError()))
        with self.assertRaises(KeyError):
            self.ask(FakeHttp(raises=KeyError("a bug")))

    def test_the_address_must_be_https_or_local(self):
        self.assertEqual(check_base_url("http://127.0.0.1:8080/v1/"), "http://127.0.0.1:8080/v1")
        for bad in ("http://llm.example.com/v1", "ftp://x", "https://user:pw@example.com/v1",
                    "https://llm.example.com/v1?key=1"):
            with self.assertRaises(ValueError):
                check_base_url(bad)
        with self.assertRaises(ValueError) as ctx:
            check_base_url("llm.example.com/v1?key=sk-secret-1")         # no scheme: the address is not echoed
        self.assertNotIn("sk-secret-1", str(ctx.exception))


class CommandLine(Base):
    def setUp(self):
        super().setUp()
        self.add("phone_interview", 2, STRONG)
        self.add("discard_by_employer", 2, KNOCKED)
        home = self.service.cfg.home
        (home / ".env").write_text("".join(f"{k}={v}\n" for k, v in SETTINGS.items()), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HH_", "RECRUITER_"))}
        env["RECRUITER_HOME"] = str(home)
        patcher = unittest.mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = CLI.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_sample_then_run_without_a_key_then_report(self):
        code, out, _ = self.cli("sample", "--vacancy", VACANCY, "--model", MODEL, "--base-url", BASE)
        self.assertEqual(code, 0)
        self.assertIn("Nothing was sent to the model", out)
        code, _, err = self.cli("run", "--vacancy", VACANCY)
        self.assertEqual(code, 1)
        self.assertIn("RECRUITER_ETALON_API_KEY", err)
        code, out, _ = self.cli("report", "--vacancy", VACANCY)
        self.assertEqual(code, 0)
        self.assertIn(E.VERDICTS["incomplete"], out)

    def test_the_reasoning_effort_fixed_by_the_sample_is_what_the_run_asks_the_model_with(self):
        code, _, _ = self.cli("sample", "--vacancy", VACANCY, "--model", MODEL, "--base-url", BASE,
                              "--reasoning-effort", "none")
        self.assertEqual(code, 0)
        manifest = json.loads((CLI.default_dir(self.service.cfg.home, VACANCY) / "manifest.json")
                              .read_text(encoding="utf-8"))
        self.assertEqual(manifest["model"]["reasoning_effort"], "none")
        os.environ["RECRUITER_ETALON_API_KEY"] = "sk-test"
        made = []

        def chat_model(base_url, name, key, **kw):
            made.append((base_url, name, kw))
            return self.model
        with unittest.mock.patch.object(CLI, "ChatModel", chat_model):
            code, out, _ = self.cli("run", "--vacancy", VACANCY)
        self.assertEqual(code, 0, out)
        self.assertEqual(made, [(BASE, MODEL, {"reasoning_effort": "none"})])
        self.assertGreater(self.model_calls, 0)
        code, _, _ = self.cli("report", "--vacancy", VACANCY)
        report = json.loads((CLI.default_dir(self.service.cfg.home, VACANCY) / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["model"]["reasoning_effort"], "none")

    def test_a_sample_without_a_reasoning_effort_runs_as_before(self):
        self.cli("sample", "--vacancy", VACANCY, "--model", MODEL, "--base-url", BASE)
        os.environ["RECRUITER_ETALON_API_KEY"] = "sk-test"
        made = []

        def chat_model(base_url, name, key, **kw):
            made.append(kw)
            return self.model
        with unittest.mock.patch.object(CLI, "ChatModel", chat_model):
            code, _, _ = self.cli("run", "--vacancy", VACANCY)
        self.assertEqual(code, 0)
        self.assertIsNone(made[0].get("reasoning_effort"))

    def test_a_sample_in_its_own_folder_points_the_next_step_to_that_folder(self):
        folder = str(self.root / "mine")
        code, out, _ = self.cli("sample", "--vacancy", VACANCY, "--model", MODEL, "--base-url", BASE, "--dir", folder)
        self.assertEqual(code, 0)
        self.assertIn(f'run --dir "{folder}"', out)

    def test_a_network_failure_before_anything_is_read_is_a_message_not_a_traceback(self):
        self.cli("sample", "--vacancy", VACANCY, "--model", MODEL, "--base-url", BASE)
        os.environ["RECRUITER_ETALON_API_KEY"] = "sk-test"

        async def down(*a, **k):
            raise asyncio.TimeoutError()
        with unittest.mock.patch("recruiter.boards.hh.client.HHClient.me", down):
            code, _, err = self.cli("run", "--vacancy", VACANCY)
        self.assertEqual(code, 3)
        self.assertIn("run the same command again", err)

    def test_a_bad_model_address_is_refused_before_hh_is_read(self):
        calls = len(self.hh.calls)
        code, _, err = self.cli("sample", "--vacancy", VACANCY, "--model", MODEL, "--base-url", "http://x.example/v1")
        self.assertEqual(code, 1)
        self.assertIn("https", err)
        self.assertEqual(len(self.hh.calls), calls)


if __name__ == "__main__":
    unittest.main()
