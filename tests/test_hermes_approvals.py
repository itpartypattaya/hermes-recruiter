"""Approval evidence of the Hermes shell (recruiter.hermes.approvals).

Requirement: a write to hh happens only when a person approved that very confirmation call in Hermes. Evidence is
an approving answer (once / session / always, including the aliases Hermes's adapters send, like WhatsApp's
"approve") to the rule key the hook opened for one call, given for that call's `tool_call_id`; it counts once,
only for its draft, session, digest and call, and only while fresh. Deny, timeout, cancel, a failed
notification, an unknown answer, an answer for another call or with no call id, a key of another plugin or of a
superseded ask never count. While one ask of a session waits for its answer, a second one is refused (one
`/approve all` must not approve two writes); an answered ask or a finished call frees the session.
"""
import unittest

from recruiter.core.confirm import TTL_SECONDS
from recruiter.hermes.approvals import Approvals, Busy


class Evidence(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.approvals = Approvals(clock=lambda: self.now[0])

    def asked(self, draft="d1", session="s1", digest="h1", call="c1") -> str:
        return "plugin_rule:" + self.approvals.ask(draft, session, digest, call)

    def test_an_approved_ask_counts_once(self):
        key = self.asked()
        self.assertTrue(self.approvals.record(key, "once", "c1"))
        self.assertTrue(self.approvals.consume("d1", "s1", "h1", "c1"))
        self.assertFalse(self.approvals.consume("d1", "s1", "h1", "c1"))

    def test_without_an_answer_there_is_no_evidence(self):
        self.asked()
        self.assertFalse(self.approvals.consume("d1", "s1", "h1", "c1"))

    def test_refusals_and_non_answers_do_not_count(self):
        for choice in ("deny", "timeout", "cancelled", "notify_failed", "transport_timeout", "", None, ["once"],
                       "maybe"):
            with self.subTest(choice=choice):
                key = self.asked()
                self.assertFalse(self.approvals.record(key, choice, "c1"))
                self.assertFalse(self.approvals.consume("d1", "s1", "h1", "c1"))

    def test_every_approving_answer_counts_as_hermes_counts_it(self):
        for choice in ("once", "session", "always", "Approve", " ONCE ", "allow", "approved"):
            with self.subTest(choice=choice):
                key = self.asked()
                self.assertTrue(self.approvals.record(key, choice, "c1"))
                self.assertTrue(self.approvals.consume("d1", "s1", "h1", "c1"))

    def test_evidence_belongs_to_its_draft_session_and_digest(self):
        for other in (("d2", "s1", "h1"), ("d1", "s2", "h1"), ("d1", "s1", "other")):
            with self.subTest(other=other):
                key = self.asked()
                self.approvals.record(key, "once", "c1")
                self.assertFalse(self.approvals.consume(*other, "c1"))

    def test_an_answer_for_another_call_or_without_a_call_id_does_not_count(self):
        for call in ("c2", "", None):
            with self.subTest(call=call):
                key = self.asked()
                self.assertFalse(self.approvals.record(key, "once", call))
                self.assertFalse(self.approvals.consume("d1", "s1", "h1", "c1"))

    def test_evidence_of_a_call_that_broke_off_cannot_be_taken_by_another_call(self):
        key = self.asked(call="c1")
        self.approvals.record(key, "once", "c1")
        self.assertFalse(self.approvals.consume("d1", "s1", "h1", "c2"))
        self.assertFalse(self.approvals.consume("d1", "s1", "h1", ""))
        self.assertTrue(self.approvals.consume("d1", "s1", "h1", "c1"))

    def test_keys_of_others_and_superseded_asks_do_not_count(self):
        old = self.asked(call="c1")
        self.approvals.record(old, "once", "c1")         # approved, but that call never ran
        new = self.asked(call="c2")                       # the same draft asked again: the old answer is gone
        self.assertNotEqual(old, new)
        self.assertFalse(self.approvals.consume("d1", "s1", "h1", "c1"))
        self.assertFalse(self.approvals.record("plugin_rule:max_send:d1", "once", "c2"))
        self.assertFalse(self.approvals.record(new.removeprefix("plugin_rule:"), "once", "c2"))  # not Hermes's form
        self.assertFalse(self.approvals.consume("d1", "s1", "h1", "c2"))
        new = self.asked(call="c3")
        self.assertTrue(self.approvals.record(new, "once", "c3"))
        self.assertTrue(self.approvals.consume("d1", "s1", "h1", "c3"))

    def test_an_answer_or_evidence_older_than_the_draft_lifetime_does_not_count(self):
        key = self.asked()
        self.now[0] += TTL_SECONDS + 1
        self.assertFalse(self.approvals.record(key, "once", "c1"))
        key = self.asked()
        self.approvals.record(key, "once", "c1")
        self.now[0] += TTL_SECONDS + 1
        self.assertFalse(self.approvals.consume("d1", "s1", "h1", "c1"))


class OneOpenQuestionPerSession(unittest.TestCase):
    def setUp(self):
        self.approvals = Approvals()

    def test_a_second_ask_waits_until_the_first_is_answered(self):
        first = self.approvals.ask("d1", "s1", "h1", "c1")
        with self.assertRaises(Busy):
            self.approvals.ask("d2", "s1", "h2", "c2")
        with self.assertRaises(Busy):
            self.approvals.ask("d1", "s1", "h1", "c2")         # the same draft twice in parallel, too
        self.approvals.ask("d3", "s2", "h3", "c3")             # another session is not held
        self.approvals.record("plugin_rule:" + first, "deny", "c1")
        self.approvals.ask("d2", "s1", "h2", "c2")

    def test_an_approved_ask_does_not_hold_the_session(self):
        first = self.approvals.ask("d1", "s1", "h1", "c1")
        self.approvals.record("plugin_rule:" + first, "once", "c1")
        self.approvals.ask("d2", "s1", "h2", "c2")

    def test_a_finished_call_frees_the_session_even_if_nobody_answered(self):
        self.approvals.ask("d1", "s1", "h1", "c1")             # YOLO: Hermes asked nobody and fired no hook
        self.assertFalse(self.approvals.consume("d1", "s1", "h1", "c1"))
        self.approvals.ask("d2", "s1", "h2", "c2")
        self.approvals.close("c2")
        self.approvals.ask("d3", "s1", "h3", "c3")


if __name__ == "__main__":
    unittest.main()
