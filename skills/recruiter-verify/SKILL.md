---
name: recruiter-verify
description: Check the facts of a candidate's resume and gather references with hermes-recruiter — the employers in the Russian register of companies (DaData), and references from people the candidate agreed to have asked, noted into the candidate summary. Use when the user asks «проверь работодателей», «существовала ли компания», «проверь резюме на факты», «собери рекомендации», «запроси отзыв у бывшего руководителя», or names a referee.
---

# Facts and references

## Employers in the register

1. hh resume: `recruiter_verify_companies` with `resume_id` (it opens the full resume: one the manager has not
   opened yet spends a view of the employer's daily resume-view limit on hh). A file: first agree with the user on
   the list of places of work — company as written, period, INN and city if they know them — and pass it as `jobs`.
2. Show the report as it is. Read the statuses literally:
   - «даты совместимы» / «частично» — a legal entity of that name existed then; it does not prove the person worked there;
   - «сверьте ИНН» — one company by that name, which did not exist then: ask the user for the INN before anyone
     draws a conclusion; companies get renamed and brands work through other legal entities;
   - «расхождение» appears only for an INN/OGRN the user gave — still a question for the candidate, not a verdict;
   - «неоднозначно» — several companies of that name: ask the user which one (region, INN).
3. Without `RECRUITER_DADATA_KEY` nothing is checked: tell the user it is their own free DaData key.
4. Never send the candidate's name to any service, and never look up a sole trader by a person's name.

## References

1. **Consent first.** Ask the user whether the candidate agreed to have this person asked, what for, and how
   (a message in hh, a call). Only then call `recruiter_reference_consent` with that `evidence`. Never assume it.
2. Referees: the ones the candidate named to the user or listed in the hh resume («Рекомендации»): the tools leave them
   out, so the user reads them on hh.ru (the `url` that `hh_resume` returns) and tells you. To reach a company's HR
   instead, you may search the web for the company's **public** HR contacts (a careers page, an official HR channel)
   — never look for a private person's contacts.
3. `recruiter_reference_request` drafts the letter for the purpose of that consent; the user adds the candidate's
   name and sends it themselves. You never write to a referee.
4. When the user tells you the answer, `recruiter_reference_note` keeps it; the report of a candidate summary
   (`recruiter_summary` in Hermes, `recruiter_submit` of a summary task in MCP) then shows it apart, dated, «со слов
   рекомендателя». A new consent for another purpose or company drops the old answer.
5. When hiring ends or the candidate withdraws, `recruiter_reference_delete`. Notes live 180 days at most anyway.
