---
name: recruiter-market
description: Look at the market for a role before writing or pricing a vacancy — similar vacancies on hh.ru and «Работа России», the pay ranges in them (computed by hermes-recruiter, not guessed), and who hires most. Use when the user asks «какая вилка на рынке», «сколько платят», «кто ещё ищет», «конкуренты по вакансии», «исследование рынка», or wants to check a salary range before publishing a vacancy.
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

## Rules

- Never invent a number that is not in the tool's answer; no «по моим данным» ranges.
- Listings carry employers' names; that is public. Do not collect contact persons — the tool drops them.
- For other boards (Авито, rabota.ru) or vacancies abroad there is no source here yet: say so instead of guessing.
