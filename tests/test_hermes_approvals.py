"""Approval evidence of the Hermes shell (recruiter.hermes.approvals).

Requirement: a write to hh happens only when a person approved that very confirmation in Hermes. Evidence is
an approving answer (once / session / always, including the aliases Hermes's adapters send, like WhatsApp's
"approve") to the rule key the hook opened for one call; it counts once, only for its draft, session and
digest, and only while fresh. Deny, timeout, cancel, a failed notification, an unknown answer, a key of
another plugin or of a superseded ask never count.
"""
import unittest

from recruiter.core.confirm import TTL_SECONDS
from recruiter.hermes.approvals import Approvals


class Evidence(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.approvals = Approvals(clock=lambda: self.now[0])

    def asked(self, draft="d1", session="s1", digest="h1") -> str:
        return "plugin_rule:" + self.approvals.ask(draft, session, digest)

    def test_an_approved_ask_counts_once(self):
        key = self.asked()
        self.assertTrue(self.approvals.record(key, "once"))
        self.assertTrue(self.approvals.consume("d1", "s1", "h1"))
        self.assertFalse(self.approvals.consume("d1", "s1", "h1"))

    def test_without_an_answer_there_is_no_evidence(self):
        self.asked()
        self.assertFalse(self.approvals.consume("d1", "s1", "h1"))

    def test_refusals_and_non_answers_do_not_count(self):
        for choice in ("deny", "timeout", "cancelled", "notify_failed", "transport_timeout", "", None, ["once"],
                       "maybe"):
            with self.subTest(choice=choice):
                key = self.asked()
                self.assertFalse(self.approvals.record(key, choice))
                self.assertFalse(self.approvals.consume("d1", "s1", "h1"))

    def test_every_approving_answer_counts_as_hermes_counts_it(self):
        for choice in ("once", "session", "always", "Approve", " ONCE ", "allow", "approved"):
            with self.subTest(choice=choice):
                key = self.asked()
                self.assertTrue(self.approvals.record(key, choice))
                self.assertTrue(self.approvals.consume("d1", "s1", "h1"))

    def test_evidence_belongs_to_its_draft_session_and_digest(self):
        key = self.asked()
        self.approvals.record(key, "once")
        self.assertFalse(self.approvals.consume("d2", "s1", "h1"))
        self.assertFalse(self.approvals.consume("d1", "s2", "h1"))
        self.assertFalse(self.approvals.consume("d1", "s1", "other"))
        self.assertTrue(self.approvals.consume("d1", "s1", "h1"))

    def test_keys_of_others_and_superseded_asks_do_not_count(self):
        old = self.asked()
        new = self.asked()                         # the same draft asked again: one answer per question
        self.assertNotEqual(old, new)
        self.assertFalse(self.approvals.record(old, "once"))
        self.assertFalse(self.approvals.record("plugin_rule:max_send:d1", "once"))
        self.assertFalse(self.approvals.record(new.removeprefix("plugin_rule:"), "once"))   # not Hermes's key form
        self.assertFalse(self.approvals.consume("d1", "s1", "h1"))
        self.assertTrue(self.approvals.record(new, "once"))
        self.assertTrue(self.approvals.consume("d1", "s1", "h1"))

    def test_an_answer_or_evidence_older_than_the_draft_lifetime_does_not_count(self):
        key = self.asked()
        self.now[0] += TTL_SECONDS + 1
        self.assertFalse(self.approvals.record(key, "once"))
        key = self.asked()
        self.approvals.record(key, "once")
        self.now[0] += TTL_SECONDS + 1
        self.assertFalse(self.approvals.consume("d1", "s1", "h1"))


if __name__ == "__main__":
    unittest.main()
