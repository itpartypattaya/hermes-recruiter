"""Files sent through the bot are read only in the chat the owner named (`attachments_chat`).

Hermes's gateway saves every document anyone sends to the profile into one folder, whatever the chat. Without the
setting the resume tools read that folder from any chat of the profile, so a person allowed to use the tools could
process a resume someone sent in another chat. With the setting the
owner keeps resumes to one chat (`attachments_chat: "<platform>:<chat id>"`; a Matrix room id holds a colon) or one
forum topic of it (`attachments_thread`; a Telegram forum's General is 1, as in its links):
- there the tools read the saved documents as before;
- in another chat, another topic of the same chat, or a local session they refuse such a file and say which
  setting decides it, and nothing of it is read; files in the plugin's inbox and RECRUITER_CV_DIRS still work;
- a value of another shape, or a thread without a chat, lets no chat read the saved documents (closed, not open),
  and both the refusal and doctor say so.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import recruiter.hermes.plugin as P  # noqa: F401 - imported before the fakes, so they do not drop it
from tests._fakehermes import FakeHermes
from tests._fakehh import FakeHH, install

CHAT, TOPIC = "-1000000000042", "77"
TOPIC_SETTINGS = {"attachments_chat": f"telegram:{CHAT}", "attachments_thread": TOPIC}
CV = "Иван Примеров\nМенеджер по продажам\nОпыт: 2018 — 2024, продажи ПО для ресторанов.\n"


class AttachmentsChat(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.hermes_home = root / "hermes-home"
        patcher = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.hermes_home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.hh = FakeHH()
        install(self, self.hh)
        self.hermes = FakeHermes(self.hh, root / "data")
        self.hermes.install(self)
        self.hermes.load()
        self.sent = self.hermes_home / "cache" / "documents" / "doc_0a1b2c3d_cv.txt"
        self.sent.parent.mkdir(parents=True)
        self.sent.write_text(CV, encoding="utf-8")
        self.inbox = Path(self.hermes.plugin_data_dir("hermes-recruiter")) / "inbox" / "cv.txt"
        self.inbox.parent.mkdir(parents=True, exist_ok=True)
        self.inbox.write_text(CV, encoding="utf-8")

    def chat(self, chat_id=CHAT, thread_id=TOPIC, chat_type="dm", platform="telegram"):
        self.hermes.policy_source = ""
        self.hermes.session_env = {"HERMES_SESSION_PLATFORM": platform, "HERMES_SESSION_CHAT_TYPE": chat_type,
                                   "HERMES_SESSION_ACTOR_ID": "111", "HERMES_SESSION_CHAT_ID": chat_id,
                                   "HERMES_SESSION_THREAD_ID": thread_id}
        self.hermes.settings["allowed_user_ids"] = [f"{platform}:111"]

    def local(self):
        self.hermes.session_env = {}
        self.hermes.policy_source = "cli"

    def clean(self, path):
        out = self.hermes.call("recruiter_cv_clean", {"path": str(path), "format": "docx"})
        return out if isinstance(out, dict) else json.loads(out)

    def assert_read(self, path):
        out = self.clean(path)
        self.assertNotIn("error", out, out)

    def assert_refused_by_setting(self, path):
        out = self.clean(path)
        self.assertIn("error", out, out)
        self.assertIn("attachments_chat", out["error"])

    def test_without_the_setting_any_chat_of_the_profile_reads_a_sent_file(self):
        self.chat(chat_id="-1000000000099", thread_id="")
        self.assert_read(self.sent)

    def test_the_named_topic_reads_a_sent_file(self):
        self.hermes.settings.update(TOPIC_SETTINGS)
        self.chat()
        self.assert_read(self.sent)

    def test_another_topic_of_the_same_chat_does_not(self):
        self.hermes.settings.update(TOPIC_SETTINGS)
        self.chat(thread_id="78")
        self.assert_refused_by_setting(self.sent)
        self.chat(thread_id="")                       # the chat's General, outside any topic
        self.assert_refused_by_setting(self.sent)

    def test_another_chat_and_another_platform_do_not(self):
        self.hermes.settings.update(TOPIC_SETTINGS)
        self.chat(chat_id="-1000000000099")
        self.assert_refused_by_setting(self.sent)
        self.chat(platform="discord")
        self.assert_refused_by_setting(self.sent)

    def test_a_chat_without_a_topic_covers_all_its_topics(self):
        self.hermes.settings["attachments_chat"] = f"telegram:{CHAT}"
        for thread in (TOPIC, "78", ""):
            with self.subTest(thread=thread):
                self.chat(thread_id=thread)
                self.assert_read(self.sent)

    def test_a_forum_topic_of_a_group_works_when_groups_are_allowed(self):
        self.hermes.settings.update({**TOPIC_SETTINGS, "dm_only": False})
        self.chat(chat_type="group")
        self.assert_read(self.sent)

    def test_a_local_session_does_not_read_sent_files_once_a_chat_is_named(self):
        self.hermes.settings.update(TOPIC_SETTINGS)
        self.local()
        self.assert_refused_by_setting(self.sent)
        self.assert_read(self.inbox)

    def test_the_inbox_still_works_outside_the_named_chat(self):
        self.hermes.settings.update(TOPIC_SETTINGS)
        self.chat(chat_id="-1000000000099")
        self.assert_read(self.inbox)

    def test_a_value_of_another_shape_lets_no_chat_read_sent_files(self):
        for chat, thread in (("telegram", TOPIC), (CHAT, TOPIC), ("telegram:", TOPIC), (["telegram", CHAT], TOPIC),
                             (42, TOPIC), (f"telegram:{CHAT}", True), (f"telegram:{CHAT}", ["77"]), ("", TOPIC)):
            with self.subTest(chat=chat, thread=thread):
                self.hermes.settings.update({"attachments_chat": chat, "attachments_thread": thread})
                self.chat()
                out = self.clean(self.sent)
                self.assertIn("not of the right shape", out.get("error", ""), out)

    def test_a_matrix_room_id_with_a_colon_is_one_chat(self):
        room = "!room0000:example.org"
        self.hermes.settings["attachments_chat"] = f"matrix:{room}"
        self.chat(chat_id=room, thread_id="", platform="matrix")
        self.assert_read(self.sent)
        self.chat(chat_id="!other0000:example.org", thread_id="", platform="matrix")
        self.assert_refused_by_setting(self.sent)

    def test_a_telegram_forum_general_is_topic_1_as_in_its_links(self):
        self.hermes.settings.update({"attachments_chat": f"telegram:{CHAT}", "attachments_thread": "1"})
        self.chat(thread_id="")                       # Hermes binds no thread in General
        self.assert_read(self.sent)
        self.chat(thread_id=TOPIC)
        self.assert_refused_by_setting(self.sent)

    def test_a_topic_number_written_without_quotes_works(self):
        self.hermes.settings.update({"attachments_chat": f"telegram:{CHAT}", "attachments_thread": int(TOPIC)})
        self.chat()
        self.assert_read(self.sent)

    def test_a_folder_in_recruiter_cv_dirs_that_holds_the_sent_files_does_not_open_them(self):
        self.hermes.settings.update(TOPIC_SETTINGS)
        self.hermes.secrets["RECRUITER_CV_DIRS"] = str(self.hermes_home)
        self.chat(chat_id="-1000000000099")
        self.assert_refused_by_setting(self.sent)

    def test_doctor_says_where_sent_files_are_read(self):
        self.local()
        self.assertIn("attachments_chat", self.hermes.call("recruiter_doctor", {}))
        self.hermes.settings.update(TOPIC_SETTINGS)
        self.assertIn(f"telegram:{CHAT}, ветка {TOPIC}", self.hermes.call("recruiter_doctor", {}))
        self.hermes.settings["attachments_chat"] = "telegram"
        broken = self.hermes.call("recruiter_doctor", {})
        [line] = [line for line in broken.splitlines() if "attachments_chat" in line]
        self.assertTrue(line.startswith("⚠️"), line)

    def test_the_setting_is_declared_for_the_person_installing_the_plugin(self):
        text = (Path(__file__).resolve().parents[1] / "plugin.yaml").read_text(encoding="utf-8")
        schema = text.split("\nconfig_schema:\n", 1)[1]
        for name in ("attachments_chat", "attachments_thread"):
            self.assertIn(f"\n  {name}:\n", "\n" + schema)


if __name__ == "__main__":
    unittest.main()
