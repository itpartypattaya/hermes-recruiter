"""The recruiter tools in a group only in the chats or forum topics the owner listed (`allowed_chats`).

`dm_only: false` opens the tools in every group where an allowed person writes — chats with friends and partners
included. An owner who wants them in one work topic lists it instead:
`allowed_chats: ["<platform>:<chat id>"]` (the whole chat, all its topics) or `"<platform>:<chat id>/<thread id>"`
(one topic; a Telegram forum's General is 1, as in its links; a Matrix room id keeps its colon). Then:
- reads work there for the people in `allowed_user_ids`, and nobody else;
- another topic of the same chat, another group and another platform are refused, naming the setting;
- the direct chat with the bot works as before;
- messages to candidates and stage changes stay in the direct chat: a group gets reads only;
- an entry of another shape opens nothing, and doctor says which;
- `dm_only: false` still opens every group, as before.
"""
import unittest

from tests.test_hermes_shell import Base

CHAT, TOPIC = "-1000000000042", "77"
ROOM = "!room0000:example.org"


class AllowedChats(Base):
    def in_chat(self, chat_id=CHAT, thread_id=TOPIC, chat_type="forum", platform="telegram", actor="111"):
        self.gateway(actor=actor, chat_type=chat_type, platform=platform)
        self.hermes.session_env.update({"HERMES_SESSION_CHAT_ID": chat_id, "HERMES_SESSION_THREAD_ID": thread_id})

    def reads(self):
        self.hermes.requests.clear()
        return self.hermes.call("hh_vacancies", {})

    def assert_reads(self):
        out = self.reads()
        self.assertIn("items", out, out)

    def assert_refused_here(self):
        out = self.reads()
        self.assertIn("allowed_chats", out.get("error", ""), out)
        self.assertEqual(self.hermes.requests, [])

    def test_the_listed_topic_reads_and_other_places_do_not(self):
        self.hermes.settings["allowed_chats"] = [f"telegram:{CHAT}/{TOPIC}"]
        self.in_chat()
        self.assert_reads()
        for place in ({"thread_id": "78"}, {"thread_id": ""}, {"chat_id": "-1000000000099"},
                      {"platform": "discord"}, {"chat_type": "group", "chat_id": "-1000000000099", "thread_id": ""}):
            with self.subTest(place=place):
                self.in_chat(**place)
                self.assert_refused_here()

    def test_the_direct_chat_still_works(self):
        self.hermes.settings["allowed_chats"] = [f"telegram:{CHAT}/{TOPIC}"]
        self.in_chat(chat_id="111", thread_id="", chat_type="dm")
        self.assert_reads()

    def test_a_chat_without_a_topic_covers_all_its_topics(self):
        self.hermes.settings["allowed_chats"] = [f"telegram:{CHAT}"]
        for thread in (TOPIC, "78", ""):
            with self.subTest(thread=thread):
                self.in_chat(thread_id=thread)
                self.assert_reads()

    def test_a_telegram_forum_general_is_topic_1_as_in_its_links(self):
        self.hermes.settings["allowed_chats"] = [f"telegram:{CHAT}/1"]
        self.in_chat(thread_id="")                      # Hermes binds no thread in General
        self.assert_reads()
        self.in_chat(thread_id=TOPIC)
        self.assert_refused_here()

    def test_a_matrix_room_id_with_a_colon_is_one_chat(self):
        self.hermes.settings["allowed_chats"] = [f"matrix:{ROOM}"]
        self.in_chat(chat_id=ROOM, thread_id="", chat_type="group", platform="matrix")
        self.assert_reads()

    def test_only_allowed_people_even_in_the_listed_topic(self):
        self.hermes.settings["allowed_chats"] = [f"telegram:{CHAT}/{TOPIC}"]
        self.in_chat(actor="555")
        self.hermes.settings["allowed_user_ids"] = ["telegram:111"]
        out = self.reads()
        self.assertIn("allowed_user_ids", out.get("error", ""), out)

    def test_writing_stays_in_the_direct_chat(self):
        self.hermes.settings["allowed_chats"] = [f"telegram:{CHAT}/{TOPIC}"]
        self.in_chat()
        out = self.hermes.call("hh_message_draft", {"negotiation_id": "4000000001", "text": "Добрый день!"})
        self.assertIn("direct chat", out.get("error", out.get("blocked", "")), out)
        self.assertEqual(self.sent(), [])

    def test_entries_of_another_shape_open_nothing(self):
        for value in ([f"{CHAT}/{TOPIC}"], [f"telegram:/{TOPIC}"], [f"telegram:{CHAT}/"], ["telegram:"],
                      f"telegram:{CHAT}/{TOPIC}", [42], [[f"telegram:{CHAT}"]]):
            with self.subTest(value=value):
                self.hermes.settings["allowed_chats"] = value
                self.in_chat()
                self.assert_refused_here()

    def test_dm_only_false_still_opens_every_group(self):
        self.hermes.settings.update({"allowed_chats": [f"telegram:{CHAT}/{TOPIC}"], "dm_only": False})
        self.in_chat(chat_id="-1000000000099", thread_id="")
        self.assert_reads()

    def test_doctor_names_the_chats_and_the_broken_entries(self):
        self.hermes.policy_source = "cli"
        self.hermes.session_env = {}
        self.hermes.settings["allowed_chats"] = [f"telegram:{CHAT}/{TOPIC}", "telegram"]
        out = self.hermes.call("recruiter_doctor", {})
        self.assertIn(f"telegram:{CHAT}/{TOPIC}", out)
        [line] = [line for line in out.splitlines() if "allowed_chats" in line and "telegram\"" in line]
        self.assertTrue(line.startswith("⚠️"), line)

    def test_a_thread_with_another_slash_is_of_another_shape(self):
        for value in (f"telegram:{CHAT}/{TOPIC}/105", f"telegram:{CHAT}/{TOPIC}/"):
            with self.subTest(value=value):
                self.hermes.settings["allowed_chats"] = [value]
                self.in_chat(thread_id=f"{TOPIC}/105")
                self.assert_refused_here()
                self.doctor_local()
                self.assertTrue(self.doctor_line(value).startswith("⚠️"))

    def test_doctor_does_not_promise_a_limit_that_dm_only_false_lifts(self):
        self.hermes.settings.update({"allowed_chats": [f"telegram:{CHAT}/{TOPIC}"], "dm_only": False})
        self.doctor_local()
        out = self.hermes.call("recruiter_doctor", {})
        self.assertNotIn("только в:", out)
        self.assertTrue(self.doctor_line("dm_only").startswith("⚠️"), out)

    def test_doctor_says_allowed_chats_must_be_a_list(self):
        self.hermes.settings["allowed_chats"] = f"telegram:{CHAT}/{TOPIC}"
        self.doctor_local()
        self.assertIn("списком", self.doctor_line("allowed_chats"))

    def test_doctor_survives_an_entry_yaml_reads_as_a_date(self):
        import datetime
        self.hermes.settings["allowed_chats"] = [datetime.date(2026, 12, 9)]
        self.doctor_local()
        self.assertTrue(self.doctor_line("2026-12-09").startswith("⚠️"))

    def test_doctor_names_this_chat_in_the_form_the_settings_take(self):
        self.in_chat(chat_type="dm", chat_id="111", thread_id="")
        self.assertIn("этот чат: telegram:111", self.hermes.call("recruiter_doctor", {}))
        self.hermes.settings["allowed_chats"] = [f"telegram:{CHAT}/{TOPIC}"]
        self.in_chat()
        self.assertIn(f"этот чат: telegram:{CHAT}/{TOPIC}", self.hermes.call("recruiter_doctor", {}))

    def test_the_refusal_in_a_group_names_the_entry_for_this_place(self):
        self.in_chat()
        out = self.reads()
        self.assertIn(f"telegram:{CHAT}/{TOPIC}", out.get("error", ""), out)

    def doctor_local(self):
        self.hermes.policy_source = "cli"
        self.hermes.session_env = {}

    def doctor_line(self, needle):
        out = self.hermes.call("recruiter_doctor", {})
        lines = [line for line in out.splitlines() if needle in line]
        self.assertTrue(lines, out)
        return lines[0]

    def test_the_setting_is_declared_for_the_person_installing_the_plugin(self):
        schema = self.hermes_manifest().split("\nconfig_schema:\n", 1)[1]
        self.assertIn("\n  allowed_chats:\n    type: list\n", "\n" + schema)

    def hermes_manifest(self):
        from pathlib import Path
        return (Path(__file__).resolve().parents[1] / "plugin.yaml").read_text(encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
