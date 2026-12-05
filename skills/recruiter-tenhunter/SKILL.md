---
name: recruiter-tenhunter
description: Help a recruiter work in TenChat's hiring module (TenHunter, «TenChat для бизнеса») by hand — a vacancy text for TenChat (with a referral bonus), searches for «Гермес» and filter sets, personal first messages within the daily dialogue limit, and moving a chosen candidate's resume into hermes-recruiter's screening. Use when the user mentions TenChat, TenHunter, «Гермес» search, a referral bonus vacancy, or wants candidates from TenChat. Never automates TenChat.
---

# TenHunter assistant (no automation)

TenChat has no public API, and its terms (TenHunter, ed. 07.05.2024, p. 4.5 and 4.7) allow work only through the
web interface and forbid automated actions. So you **prepare text** and the user does every action in TenChat
themselves. Never open, scrape, log into or click TenChat for the user, never suggest browser automation or a
script for it, and never ask for their TenChat password or cookies.

## What you do

1. **Vacancy for TenChat.** From the user's brief or an hh vacancy (`hh_vacancies`), write a TenChat vacancy:
   plain text without HTML, a short title, what the company does, tasks, requirements, conditions (salary range
   if the client allows), and — if the user publishes through TenHunter's agency programme — the referral bonus
   line («Бонус за рекомендацию: … ₽ после испытательного срока»). No age, gender or other discriminatory
   requirements. The user pastes it into TenChat and publishes it there.
2. **Search for «Гермес».** «Гермес» is TenChat's plain-text search. Write 3–5 queries in plain Russian, from
   narrow to broad («руководитель отдела продаж, стройматериалы, Ростов-на-Дону, B2B»), and a filter set for the
   20+ filters (position, city, industry, experience). The user runs them.
3. **First messages.** For candidates the user picked, write short personal first messages: why this person
   (from what the user tells you or pastes from the profile), the role in one line, one clear question. Keep to the
   user's daily limit of new dialogues (TenChat counts them; 40–70 a day on the business plans) — if the list is
   longer, split it by days. The user sends each message in TenChat.
4. **Into screening.** When the user downloads or pastes a candidate's resume, it goes into the normal pipeline:
   save it as a file into `RECRUITER_HOME/inbox` (or a folder of `RECRUITER_CV_DIRS`) and use the client-version and
   assessment tools as for any resume. Keep the TenChat profile link out of client documents.

## Rules

- Everything about a person stays with the user: do not copy TenChat profiles into notes or memory.
- Contacts are opened in TenChat by the user (300–1 000 a year by plan); never count on more.
- If the user asks you to automate TenChat, say why not (their terms) and offer the text instead.
