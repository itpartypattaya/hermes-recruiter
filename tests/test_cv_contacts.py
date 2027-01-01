"""The contact scan of a client resume (ported with its tests from the author's earlier project).

Requirements (plan v0.2, «Клиентская версия резюме»):
- Every candidate contact is found: e-mail, phone, messenger handle (with or without @), a labelled postal
  address, links to social networks and job boards — wherever they stand, a contact inside a link included.
- What only looks like a phone is not one: KPIs («100 звонков», «1 500 000 руб.»), percentages, periods, dates.
- A company website in a job description is not the candidate's contact.
- The brand's own contacts (the agency in the header) do not block the file; a contact that merely resembles
  one of them does.
- Redaction changes nothing outside the found spans.
"""
import time
import unittest

from recruiter.cv import contacts as C


class Find(unittest.TestCase):
    def test_every_kind_of_contact_is_found(self):
        source = ("Иван Иванов\nТелефон: +7 (000) 000-45-67\nEmail: ivan.petrov+cv@example.com\n"
                  "Telegram: @ivan_jobs\nПрофиль: https://hh.ru/resume/abc-123.\n"
                  "Адрес: Москва, улица Примерная, дом 10\n")
        text, found = C.redact(source)
        self.assertEqual({c.kind for c in found}, {"phone", "email", "messenger", "url", "postal_address"})
        self.assertEqual(C.find(text), ())
        self.assertIn("Иван Иванов", text)
        self.assertEqual(text.count(C.MARKER), 5)

    def test_years_percentages_amounts_and_kpis_are_not_phones(self):
        source = ("2020—2024 · Компания\nУвеличил конверсию на 30% и выручку на 1 500 000 руб.\n"
                  "Обрабатывал 100 звонков в день и руководил 25 сотрудниками.\nСертификат № 2024-0115.\n")
        self.assertEqual(C.find(source), ())

    def test_redaction_keeps_everything_outside_the_spans(self):
        source = "До mail@example.org после; телефон +66 81 234 5678, конец."
        text, found = C.redact(source)
        rebuilt, cursor = [], 0
        for c in found:
            rebuilt += [source[cursor:c.start], C.MARKER]
            cursor = c.end
        rebuilt.append(source[cursor:])
        self.assertEqual(text, "".join(rebuilt))
        self.assertEqual(C.redact(text)[1], ())                         # redacting again finds nothing

    def test_a_phone_by_its_form_or_label_is_a_phone_whatever_words_stand_near(self):
        self.assertEqual([c.kind for c in C.find("Команда 12 человек. Для связи: +7 (000) 000-00-55.")], ["phone"])
        self.assertEqual([c.kind for c in C.find("клиентов много, тел. 8 000 000 00 55")], ["phone"])
        self.assertEqual(C.find("Выручка +12 345 678 900 руб. за год"), ())     # an amount, not a phone

    def test_a_phone_is_not_lost_with_the_years_after_it(self):
        for text in ("Телефон: +7 (000) 000-00-09\n2024-2025 · Компания", "+7 (000) 000-00-09 2024-2025"):
            found = [c for c in C.find(text) if c.kind == "phone"]
            self.assertEqual([c.value.strip() for c in found], ["+7 (000) 000-00-09"], text)

    def test_an_address_in_any_usual_wording(self):
        for line in ("Адрес проживания: Москва, ул. Примерная, д. 1", "Место жительства: Казань, ул. Пример, 5",
                     "Адрес регистрации: Тула, ул. Примерная, 3"):
            self.assertEqual([c.kind for c in C.find(line)], ["postal_address"], line)

    def test_a_product_named_after_a_messenger_and_a_big_amount_are_not_contacts(self):
        self.assertEqual(C.find("Запускал кампании в Telegram Ads и VK Реклама."), ())
        self.assertEqual(C.find("Охват 1 000 000 000 показов за год."), ())
        self.assertEqual([c.kind for c in C.find("Telegram: ivan_petrov")], ["messenger"])

    def test_a_link_keeps_the_punctuation_after_it(self):
        text, _ = C.redact("Портфолио (https://example.com/me), опыт подтверждён.")
        self.assertEqual(text, f"Портфолио ({C.MARKER}), опыт подтверждён.")

    def test_a_handle_and_short_numbers(self):
        text, found = C.redact("Работал с @hr_team. Код проекта 123-456, рост 42%.")
        self.assertEqual(text, f"Работал с {C.MARKER}. Код проекта 123-456, рост 42%.")
        self.assertEqual([c.kind for c in found], ["username"])

    def test_a_labelled_messenger_without_at_is_one_contact(self):
        text, found = C.redact("Skype: ivan.petrov\nОпыт: 10 лет")
        self.assertEqual(text, f"{C.MARKER}\nОпыт: 10 лет")
        self.assertEqual([c.kind for c in found], ["messenger"])

    def test_phones_with_unicode_dashes_and_russian_messenger_aliases_are_found(self):
        cases = [
            ("+7 (000) 000–45–67", "phone"),
            ("+7 (000) 000—45—67", "phone"),
            ("+7 (000) 000−45−67", "phone"),
            ("ТГ: ivan_jobs", "messenger"),
            ("TG: ivan_jobs", "messenger"),
            ("Telegram – ivan_jobs", "messenger"),
            ("Телеграмм: ivan_jobs", "messenger"),
            ("Вотсап: +7 (000) 000–45–67", "messenger"),
            ("Ватсапп: ivan_jobs", "messenger"),
            ("Вайбер: ivan_jobs", "messenger"),
        ]
        for sample, expected_kind in cases:
            with self.subTest(sample=sample):
                found = C.personal(sample)
                self.assertEqual([c.kind for c in found], [expected_kind], sample)
                redacted, _ = C.redact(sample)
                self.assertEqual(redacted, C.MARKER, sample)

    def test_labelled_messenger_link_is_redacted_whole_and_unicode_date_ranges_stay(self):
        redacted, _ = C.redact("TG: t.me/sample_jobs, Telegram: https://t.me/sample_jobs.")
        self.assertEqual(redacted, f"{C.MARKER}, {C.MARKER}.")
        self.assertEqual(C.personal(redacted), ())
        period = "Опыт: 01.01.2022 — 01.01.2024 и 01.02.2020–31.12.2021."
        self.assertEqual(C.find(period), ())
        self.assertEqual(C.redact(period)[0], period)

    def test_tech_stacks_and_3ds_max_are_not_contacts_while_github_and_max_handle_are(self):
        clean = "Стек: Node.js/Express, Vue.js/Nuxt, ASP.NET/Core; 3ds Max — моделирование; min/max: 500."
        self.assertEqual(C.find(clean), ())
        self.assertTrue(C.personal("Профиль: https://github.com/sample-user"))
        self.assertEqual([c.kind for c in C.personal("Max: @sample_user")], ["messenger"])

    def test_phone_before_dash_and_percent_and_bare_behance_net_are_found(self):
        text, found = C.redact("Phone: +7 (000) 000-00-00 — 5%")
        self.assertEqual([c.kind for c in found], ["phone"])
        self.assertEqual(text, f"Phone: {C.MARKER} — 5%")
        self.assertTrue(C.personal("Портфолио: behance.net/sample-user"))

    def test_a_messenger_word_joined_by_a_hyphen_is_work_experience_not_a_contact(self):
        # «ТГ-канал», «телеграмм-бот» are what a marketer or a sales lead did: redacting them loses the experience,
        # and a client version that names them would be refused as holding a contact
        for text in ("Запустил ТГ-канал компании", "Вёл Telegram-канал на 10 тыс.", "Настроил телеграмм-бота для HR",
                     "Настроил телеграм-бота", "WhatsApp-рассылки по базе", "Вайбер-рассылка клиентам",
                     "Сделал TG-бота для записи", "Вотсап-чат с клиентами"):
            with self.subTest(text=text):
                self.assertEqual(C.personal(text), ())
                self.assertEqual(C.redact(text)[0], text)
        # the same hyphen before a contact itself, or a spaced one before a handle, still marks a contact
        # a handle is Latin, a compound word is Russian: «Telegram-samplehandle» in a contact line is a contact
        for text in ("Telegram-@ivan_jobs", "WhatsApp-+7 (000) 000-45-67", "ТГ-t.me/ivan_jobs", "Telegram - ivan_jobs",
                     "Skype-ivan.petrov99", "Contact: Telegram-samplehandle", "Skype-ivanpetrov", "Telegram-bot"):
            with self.subTest(text=text):
                self.assertEqual([c.kind for c in C.personal(text)], ["messenger"], text)

    def test_versions_with_years_ranges_of_amounts_and_tools_are_work_not_contacts(self):
        """What a recruiter selects by; cut out, it is lost for the comparison and the summary (review of 23.12.2026)."""
        for text in ("Администрирование 1С 8.2, 8.3 (2015-2020), настройка обменов",
                     "Windows Server 2012-2019 (2014 - 2021)", "Аудит по ISO 9001-2015 (2016-2019)",
                     "Наладка Siemens S7-300/400 (2010 - 2018)", "Учёт по счетам 60.01, 62.01 (2018-2022)",
                     "01.2018 – 05.2024", "1.2018-5.2024", "2018.01 - 2024.05", "2018-01 — 2024-05, Менеджер",
                     "Бюджет 2 500 000 - 3 000 000 в квартал", "Склад на 10 000 - 12 000 артикулов",
                     "Каналы продаж: Telegram — реклама в каналах, WhatsApp - рассылки",
                     "Стек: ADO.NET/Entity Framework, VB.NET/C#, Socket.io/Redis, Draw.io/Miro"):
            with self.subTest(text=text):
                self.assertEqual(C.redact(text)[0], text)
        # a phone next to the same things is still found
        for text, left in (("8 000 000 00 55 2015-2020", "2015-2020"), ("8 000 000 00 55 01.2018 – 05.2024", "01.2018"),
                           ("8 000 000 00 55 2018 – 05.2024", "2018 – 05.2024"),
                           ("000 000 00 55 1.2018 – 5.2024", "1.2018 – 5.2024"), ("8 2018-05-2024", ""), ("8 2018-05.2024", ""),
                           ("8 000 000 00 55 — 5% 2018-2024, 50 продаж", "— 5% 2018-2024, 50 продаж"),
                           ("8 000 000 00 55 (01.2018 – 05.2024)", "(01.2018 – 05.2024)"), ("тел. 8 000 000 00 55 (2015-2020)", "2015-2020"),
                           ("Бюджет 2 500 000 - 3 000 000, 8 (000) 000-00-55", "3 000 000,"),
                           ("Telegram — ivan_jobs", "")):
            with self.subTest(text=text):
                redacted, found = C.redact(text)
                self.assertEqual(len(found), 1, redacted)
                self.assertNotIn("00 55", redacted)
                self.assertNotIn("ivan_jobs", redacted)
                self.assertIn(left, redacted)

    def test_contacts_as_people_type_them_leave_nothing_behind(self):
        """Review of 23.12.2026 (Codex): each of these went to the model whole or in part."""
        for text, left in (("Пишите: ivan@example.com.", "Пишите: [контакт удалён]."),
                           ("Почта ivan@example.com. Готов к переезду.", "Почта [контакт удалён]. Готов к переезду."),
                           ("ivan@example.org!", "[контакт удалён]!"),
                           ("WhatsApp: 000 000-00-34", "[контакт удалён]"),
                           ("(020) 2015-2020", "[контакт удалён]"),           # a code in brackets, then years-like digits
                           ("020 794-60 123", "[контакт удалён]")):
            with self.subTest(text=text):
                self.assertEqual(C.redact(text)[0], left)

    def test_a_nick_of_a_messenger_leaves_nothing_for_the_model(self):
        """Review of 01.01.2027: 0.1.5 promised to cut messengers out of free text, and these went to the model."""
        cut = C.MARKER
        for text, left in (
                ("skype: live:ivan.petrov", cut), ("Skype: live:.cid.1a2b3c4d5e6f7a8b", cut), ("Skype live:ivan.petrov", cut),
                ("Skype live:.cid.1a2b3c", cut), ("Skype: ivan.petrov@example.com", cut), ("Skype: live:ivan.petrov@example.com", cut),
                ("Контакты — Telegram: 123456", f"Контакты — {cut}"),               # a number is a Telegram id too
                # a link after the messenger's name goes whole, not its first word
                ("Мой Telegram https://t.me/ivan_petrov", f"Мой {cut}"), ("Связь: WhatsApp wa.me/70000000055", f"Связь: {cut}"),
                ("Мой Zoom: https://zoom.us/my/ivan.petrov", f"Мой {cut}"), ("Discord: ivan#1234 8 000 000 00 55", cut),
                ("мой телеграм petrov.sales", f"мой {cut}"), ("Max: petrov_marketing", cut),
                ("discord: ivan#1234", cut), ("Дискорд: ivan#1234", cut), ("Discord ivan#1234", cut),
                ("max: ivanpetrov", cut), ("Telegram/Max: ivanpetrov", f"Telegram/{cut}"), ("Zoom: ivan.petrov", cut),
                ("Telegram ivanpetrov", cut), ("Skype ivan.petrov", cut), ("мой телеграм ivanpetrov", f"мой {cut}"),
                ("О себе\nTelegram ivanpetrov\nОпыт 10 лет", f"О себе\n{cut}\nОпыт 10 лет"),
                ("Тула, Telegram ivanpetrov, готов к переезду", f"Тула, {cut}, готов к переезду"),
                ("Пишите в телеграм IvanPetrov, отвечу", f"Пишите в {cut}, отвечу"),
                ("My Telegram is ivanpetrov", f"My {cut}"), ("Контакты в телеграме: ivan_jobs", f"Контакты в {cut}"),
                ("+7 (000) 000-00-55 / Telegram ivanpetrov", f"{cut} / {cut}"),
                ("ivan@example.com Telegram ivanpetrov", f"{cut} {cut}"),
                ("Skype ivan.petrov Telegram ivanpetrov", f"{cut} {cut}")):
            with self.subTest(text=text):
                self.assertEqual(C.redact(text)[0], left)
                self.assertTrue(C.personal(text))                       # nor is a client version released with it

    def test_work_with_a_messenger_stays_in_the_text(self):
        """A recruiter selects by it, and a client version that names it must not be refused as holding a contact."""
        for text in ("Telegram Ads", "ТГ-канал", "WhatsApp - рассылки", "Skype for Business", "Telegram bot", "Telegram Premium",
                     "Telegram marketing", "Telegram automation", "WhatsApp Business API", "Zoom API, Telegram Bot API",
                     "Навыки: Telegram outreach, cold calls", "Настройка Telegram retargeting кампаний",
                     "Telegram performance-маркетинг", "Python, Telegram aiogram", "telegram whatsapp viber",
                     "Managed clients in WhatsApp daily.", "Мой Telegram Premium аккаунт", "Связь с клиентами в Telegram Business",
                     "Discord-сервер на 5 000 участников", "Telegram — 300 подписчиков", "Discord: 1500 участников",
                     "Discord: community moderation and onboarding", "Telegram: Ads и боты",
                     "Навыки: Python, aiogram, Telegram webhook, Redis", "Telegram proxy", "WhatsApp catalog", "Skype teacher",
                     "Трафик: Telegram organic", "Grew my Telegram audience to 10k", "Clients reach me on WhatsApp daily",
                     "Discord: gaming", "Discord: roles, bots, webhooks", "Веду мой Telegram podcast", "Skills: Telegram commerce, Excel", "Вёл Discord, Slack", "Discord community managers",
                     "min/max: float32", "3ds Max: corona, vray", "Max: 500", "iPhone 15 Pro Max: продажи",
                     "Zoom: вебинары и встречи", "Zoom: webinars, calls", "Zoom calls, Telegram chats", "go live: january"):
            with self.subTest(text=text):
                self.assertEqual(C.redact(text)[0], text)
                self.assertEqual(C.personal(text), ())

    def test_a_city_code_in_brackets_and_a_second_phone(self):
        cut = C.MARKER
        for text, left in (("(000) 123-45-67", cut), ("Тел. (000) 123-45-67, звоните", f"Тел. {cut}, звоните"),
                           # the words about people made a figure of it, and the phone stayed whole
                           ("Команда 12 человек (000) 123-45-67", f"Команда 12 человек {cut}"),
                           ("8 000 000 00 55 8 000 000 00 66", f"{cut} {cut}"),
                           ("(8 000 000 00 55)", f"({cut})"),
                           ("Тел.: +7 (000)" + " " * 72 + "000-00-55", f"Тел.: {cut}"),       # a PDF spreads a line
                           ("Отдел (2019) 2020-2024 проектов", "Отдел (2019) 2020-2024 проектов")):
            with self.subTest(text=text):
                self.assertEqual(C.redact(text)[0], left)

    def test_dates_in_a_row_are_not_a_phone(self):
        for text in ("Курс 01.02.2020-15.03.2021 1200 часов", "Обучение: 01.09.2015-30.06.2019 01.09.2019-30.06.2021",
                     "Период 01.02.2020-15.03.2021 (2021) диплом"):
            self.assertEqual(C.redact(text)[0], text)

    def test_a_link_to_a_company_that_runs_into_a_phone_is_personal(self):
        text = "Сайт https://example.com/+7 (000) 000-00-55"
        self.assertEqual(C.redact_personal(text)[0], f"Сайт {C.MARKER}")

    def test_the_tax_number_of_a_company_is_not_a_phone_a_persons_own_stays_cut(self):
        for text in ("ООО Пример, ИНН 4000000001", "ИНН/КПП: 4000000001", "ОГРН 1000000000001"):
            self.assertEqual(C.redact(text)[0], text)
        for text, left in (("ИНН 400000000112", "ИНН [контакт удалён]"), ("ОГРНИП 300000000000001", "ОГРНИП [контакт удалён]"),
                           ("ИНН 4000000001, тел. 8 000 000 00 55", "ИНН 4000000001, тел. [контакт удалён]")):
            self.assertEqual(C.redact(text)[0], left)

    def test_a_hostile_text_does_not_hang_the_search(self):
        """A candidate types what they like; the time must grow with the length, not with its square. The limit is ~50
        times what these take on a laptop: a search that looks at the whole run for each number took 20 seconds."""
        for text in ("8 000 000 00 55 " * 30_000, "1 " * 20_000, "1-" * 20_000 + "x", "(1)" * 15_000, "skype: live:" * 4_000, "telegram" + " " * 50_000 + "!",
                     "telegram a" + "." * 40_000, "max: a-" * 7_000, "мой telegram " * 4_000, "a." * 20_000 + "@", "zoom -" * 8_000,
                     "Тел. 8" + " " * 40_000 + "000 000 00 55", ("1" + " " * 2_000) * 100, "1" + " -" * 30_000 + " 1"):
            started = time.perf_counter()
            C.find(text)
            self.assertLess(time.perf_counter() - started, 10, text[:20])

    def test_a_personal_page_is_personal_on_any_host_of_the_network(self):
        for link in ("https://www.linkedin.com/in/test_user", "ru.linkedin.com/in/test_user", "https://m.vk.com/test_user",
                     "www.vk.com/test_user"):
            with self.subTest(link=link):
                self.assertEqual(C.redact_personal(f"Example {link}")[0], "Example [контакт удалён]")
        self.assertEqual(C.redact_personal("Example www.example.com")[0], "Example www.example.com")


class Personal(unittest.TestCase):
    def test_company_sites_in_a_job_are_not_the_candidates_contacts(self):
        source = "Опыт работы\nКомпания — www.europlan.ru, диск https://disk.yandex.ru/d/abc123\n"
        self.assertEqual(C.personal(source), ())

    def test_personal_contacts_are_found_anywhere(self):
        source = ("Опыт работы\nКомпания — www.europlan.ru\n"
                  "Связь: ivan@example.com, +7 000 000 45 67, https://t.me/ivan_petrov\n")
        found = C.personal(source)
        self.assertEqual({c.kind for c in found} - {"url"}, {"email", "phone"})
        self.assertTrue(any(c.kind == "url" and "t.me" in c.value for c in found))

    def test_a_contact_inside_a_link_is_found(self):
        for text in ("Напишите: mailto:ivan@example.com", "Резюме: https://hh.ru/resume/0a1b2c",
                     "Контакт: https://wa.me/70000000001"):
            self.assertTrue(C.personal(text), text)

    def test_the_brands_contacts_are_allowed_and_only_they(self):
        brand = ("hello@example.com", "+7 (000) 000-00-09", "@demo_recruiting", "t.me/demo_recruiting")
        header = ("Подготовлено Demo Recruiting · hello@example.com · 8 000 000 00 09 · "
                  "Telegram: @demo_recruiting · https://t.me/demo_recruiting/")
        self.assertEqual(C.personal(header, brand), ())
        self.assertEqual(C.personal("Max: demorecruiting, Skype: hello@example.com", ("demorecruiting", "hello@example.com")), ())
        near = "Telegram: @demo_recruiting2 · candidate@example.org · +7 000 000 00 08"
        self.assertEqual(len(C.personal(near, brand)), 3)


if __name__ == "__main__":
    unittest.main()
