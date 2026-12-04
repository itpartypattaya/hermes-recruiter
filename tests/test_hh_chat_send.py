"""hh.ru: a message to a candidate goes to the chat of their response.

The hh specification (api.hh.ru/openapi/specification/public, 2026-12-04) marks the negotiation messages
`POST /negotiations/{nid}/messages` as deprecated and unsupported: chats are the way. Requirement: once a
human approved the text, the candidate gets it in the chat of their response — the client takes `chat_id`
from the response (`GET /negotiations/{id}`) and posts the text to `POST /common/chats/{chat_id}/messages`
as JSON with an idempotency key (UUID). A response without a chat sends nothing and says why. If hh refused
the post because the access token expired, after the refresh the message goes once, with the same key.

No network: aiohttp is replaced by a fake hh that follows the specification.
"""

import asyncio
import json
import tempfile
import unittest
import uuid
from pathlib import Path

from recruiter.boards.hh import client as C
from recruiter.boards.hh.oauth import HHConfig
from tests._fakehh import UUID_RE, FakeHH, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}


class SendToCandidateChat(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}), encoding="utf-8")
        self.hh = FakeHH()
        install(self, self.hh)
        self.client = C.HHClient(HHConfig.from_settings(SETTINGS, home))

    def send(self, nid, text, key=None):
        return asyncio.run(self.client.send_chat_message(nid, text, key or str(uuid.uuid4())))

    def test_confirmed_text_reaches_candidate_chat(self):
        text = "Добрый день! Спасибо за отклик — приглашаем на звонок в четверг."
        self.send("4000000001", text)
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], [text])
        self.assertRegex(self.hh.chats[7001][0]["idempotency_key"], UUID_RE)
        self.assertEqual([p for p, _ in self.hh.chat_writes()], ["/common/chats/7001/messages"])

    def test_response_without_chat_sends_nothing_and_says_why(self):
        with self.assertRaisesRegex(C.NoChatError, "no chat"):
            self.send("4000000002", "Добрый день!")
        self.assertEqual(self.hh.writes, [])

    def test_expired_token_mid_send_delivers_once_with_same_key(self):
        self.hh.expire_on_next_chat_post = True
        self.send("4000000001", "Добрый день!")
        self.assertEqual(len(self.hh.chats[7001]), 1)
        keys = [body["idempotency_key"] for path, body in self.hh.chat_writes()]
        self.assertEqual(len(keys), 2)                  # the refused attempt and the retry after the refresh
        self.assertEqual(keys[0], keys[1])

    def test_each_send_is_a_new_message(self):
        """Two approved messages in a row are two messages."""
        self.send("4000000001", "Первое")
        self.send("4000000001", "Второе")
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], ["Первое", "Второе"])


if __name__ == "__main__":
    unittest.main()
