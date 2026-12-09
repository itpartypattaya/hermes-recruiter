---
name: recruiter-vacancy
description: Write a vacancy from the user's brief, check it, save it as a draft in the hh.ru account and publish it (paid) — each write only after the human approves it. Use when the user asks «составь вакансию», «напиши вакансию по брифу», «опубликуй вакансию», «разместить вакансию на hh», «сколько публикаций осталось», «какие пакеты есть», or gives a brief for a new position.
---

# A vacancy: brief → text → check → draft on hh → publication

## Steps

1. **The brief.** Ask for what is missing, briefly: the position, city (hh region), duties, requirements, conditions,
   pay range (before or after tax), schedule and format. Do not invent conditions the user did not give — leave them
   out or ask. If the user wants to know what the market pays, use the `recruiter-market` skill first.
2. **The text.** Write the name (up to 100 characters, the way candidates search for it) and the description in
   Russian: a short opening about the company and the role, then «Задачи», «Требования», «Условия» as lists. Plain
   text with an empty line between paragraphs is fine; the program turns it into hh's markup.
3. **The check.** Call `hh_vacancy_check` with the fields (name, description, area_id, professional_role_id,
   salary {from, to, currency, gross}, key_skills). Fix every problem it names. The check does not look for a
   limit by age, sex, family status, appearance or nationality, but hh refuses such a vacancy (Russian law 1032-1):
   do not write one — describe the work instead («опыт работы с …», not «до 35 лет»). Show the warnings to the user and let them decide.
   Region (`area_id`, e.g. 1 Москва, 2 Санкт-Петербург, 4 Новосибирск) and role (`professional_role_id`) ids: use
   known hh ids or ask the user (`hh_dictionaries` returns employment/schedule/experience dictionaries, not areas or roles).
4. **The package.** Call `hh_vacancy_publications` for the region and role. Show the publication types and the
   packages that are usable there with what is left; the user chooses the package (`employer_service_id`). There are
   no prices in hh's API — do not name any.
5. **The draft on hh.** `hh_vacancy_save_draft` with the fields and the package; show the preview as it is (the whole
   description is in it); on the user's word, `hh_vacancy_save_confirm` with the same values — the user approves it
   once more where the tool asks. Report what hh ignored or found wrong; fix and save again with `hh_draft_id`.
   In Hermes the plugin itself posts the preview to the chat as its own message (do not repeat it) and the approval
   card names its check code; where it cannot post (Hermes on the computer) the user makes the draft in the hh
   account or through the MCP server.
6. **The publication.** `hh_vacancy_publish_draft` with the hh draft id; show the preview as it is — the publication
   type, what is left of the quota, how many will be spent, the duplicates hh found. Only when the user says to
   publish: `hh_vacancy_publish_confirm`. Give the vacancy ids it returns.

## Rules

- Publication is paid and candidates see it once hh's moderation lets it through: never call a confirm tool without the user's explicit word for
  this very preview, and never on behalf of «the usual» settings.
- If the result says the outcome is **unknown**, do not retry. Show the evidence it gives and ask the user to look at
  the vacancies in the hh account. Only if they say it was not published, make a new draft with
  `retry_unknown: true` — not sooner than two minutes after the unclear attempt (the refusal names the time); its
  preview warns them once more. If they found it published, record that with `hh_vacancy_publish_check_draft`
  (the vacancy ids they found, if they have them) → `hh_vacancy_publish_check_confirm`: it is approved like a write,
  and the draft is never published from here again. Never mark it on your own guess.
- A draft with a schedule or an automatic publication is left alone: the user changes it in the hh account.
- Vacancy writes are off until the user sets `RECRUITER_HH_VACANCY_WRITES=1`; the check works without it.
