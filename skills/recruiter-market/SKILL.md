---
name: recruiter-market
description: Look at the market for a role before writing or pricing a vacancy — similar vacancies on hh.ru and «Работа России» (and, on request, Авито, rabota.ru, LinkedIn and Indeed through the user's Apify account), the pay ranges in them (computed by hermes-recruiter, not guessed), and who hires most. Use when the user asks «какая вилка на рынке», «сколько платят», «кто ещё ищет», «конкуренты по вакансии», «исследование рынка», or wants to check a salary range before publishing a vacancy.
---

# The market for a role

## Steps

1. Ask what role and where, if the request does not say. Turn it into a short search phrase of the role as job
   boards name it («менеджер по продажам стройматериалов», not a whole job description).
2. Call `recruiter_market` with `text`, and `area_id` (hh area: 1 Москва, 2 Санкт-Петербург, 76 Ростов-на-Дону — or
   look it up with `hh_dictionaries`) and `trudvsem_region` if the user named a region.
3. Show the table as it is. The program computed the medians and quartiles; do not recompute, round or average
   them yourself.
4. Say what the numbers are: offers in listings, not wages; only listings with a sum count; hh marks «до вычета» /
   «на руки», «Работа России» does not. A median of 10 listings is not «the market» — say how many there were.
5. If the user is writing a vacancy, compare their range with the quartiles in one sentence and leave the decision
   to them.

## Other boards through Apify (only when the user asks)

Авито Работа (`avito`), rabota.ru (`rabota`), and for roles abroad LinkedIn (`linkedin`) and Indeed (`indeed`) run on
the user's own Apify account (`APIFY_TOKEN`, setup in `docs/setup/apify.md`).

1. Before the call, say which boards and roughly what it costs: Авито and rabota.ru about $3 per 1 000 listings,
   LinkedIn $0.40, Indeed $0.10; 50 listings per board by default (`apify_limit`, at most 200). Apify's Free plan
   gives $5 a month; when it runs out, Apify stops until next month — nothing is charged.
2. Pass `boards` and the place: `avito_city` as in an Avito address (`moskva`, `rostov-na-donu`), `rabota_region_id`,
   `abroad_location` and `indeed_country` for roles abroad.
3. Show the table as it is, and each run's estimate from `apify`. The Avito actor is not confirmed on live listings
   yet (two runs on 06.12 returned none): if Avito comes back empty, say so rather than «no vacancies on Avito». A board in `failed` (no token, no credit left, the
   actor changed) — say why in one line; the other sources still count.
4. **hh through Apify (`hh`) only for a user without an hh sign-in**, and only after telling them that hh's terms
   (п. 6.1.38) forbid automated collection from the site and it is on them. With a sign-in the tool refuses it:
   the official search already answers. Show `warnings` as they are.

## Rules

- Never invent a number that is not in the tool's answer; no «по моим данным» ranges.
- Listings carry employers' names; that is public. Do not collect contact persons — the tool drops them.
- Without `APIFY_TOKEN` there is no source for Авито, rabota.ru or vacancies abroad: say so instead of guessing.
