# Roadmap

Each version is a finished release. Dates are not promised; the order is.

## v0.1 — core, hh.ru and MCP (this release)
- Core package without a Hermes dependency: data folder (`RECRUITER_HOME`), SQLite state with schema
  versions, draft → confirm gate (10-minute drafts, one use, bound to the session, checked by digest).
- hh.ru: vacancies, responses, resumes and PDFs; a message to a candidate through the chats API with an
  idempotency key per draft; stage changes through the actions hh lists for a response; vacancy writes off.
- OAuth sign-in, refresh under an inter-process lock (several MCP servers share one sign-in), access watch.
- MCP server over stdio with tool annotations; `doctor`; setup guide and the `recruiter-setup` skill.

## v0.1.1 — Hermes Agent plugin
- `plugin.yaml` (manifest v2), confirmation through Hermes approval hooks, an allowlist of users.
- The first production install moves from its private plugin to this code; the private one is switched off
  after a live check (read + one confirmed message).

## v0.2 — client-ready resumes (works without any job board)
- Facts with quotes from the source resume → PDF/DOCX; a fact not found in the source is dropped.
- Levels of hiding data: L0 cleanup, L1 client version (default), L2 blind, L3 deep (employers generalised).
  This is hiding data, not anonymisation under 152-FZ.
- Contacts removed before the model (optional) and checked in the finished file; brand kit from config
  (name, logo, colours, footer, font); PDF text extraction without AGPL dependencies; resume cache with a TTL.

## v0.3 — screening by your criteria
- A criteria card per vacancy, written by the user in plain words and versioned: knock-outs, must-haves,
  weighted nice-to-haves, red flags. Age, gender, photo, family status and nationality are never criteria;
  age (when given) is only a sort key.
- Fit assessment: the model returns per-criterion evidence with quotes; the score is computed by code, and
  is empty when less than half of the weight is covered. Interview questions for gaps and contradictions.
- Candidate vs candidate comparison (no score, no winner), a grounded candidate summary, a shortlist document.
- In MCP the model of the client does the reading (`*_prepare` / `*_submit` with schema checks).
- The etalon: the screening measured against the recruiter's own decisions in the hh funnel, with the model,
  the sample and the thresholds fixed before the run (`recruiter etalon`).

## v0.3.1 — batch replies
- One confirmation for a list of replies: a digest of the list, the status of each pair stored, stop on rate
  limits, a retry sends only what was not sent. Done: one text to up to 20 responses; one stage change for up to 20
  responses, with one message (stage first, then the message) or without; a person's mark after checking in hh what
  got no clear answer (a message, a publication), approved like any write.

## v0.4 — vacancies and the market
- Brief → vacancy text → checks (discriminatory requirements, salary range, empty fields) → draft in the hh
  account (confirmed) → publication with the publication type and the remaining quota (confirmed).
- Market research by role and region: hh search with the user's token (salary ranges, skills, who hires) and
  the open data of trudvsem.ru.

## v0.4.1 — scraped sources for the market
- Apify actors from an allowlist, pinned versions, `maxItems` and a cost cap per run.

## v0.5 — SuperJob (experimental)
- Vacancies, responses, resumes, dictionaries. Marked experimental until the first live user.

## v0.5.1 — Avito Jobs
- Starts when there is live API access to test with.

## v0.6 — TenChat (TenHunter) assistant
- No automation (the terms of TenHunter forbid it): vacancy texts for TenChat, search queries and filters,
  first messages within the daily dialog limit; candidates the user carries over go through the same screening.

## Later
- Paid resume database search on hh with a confirmation for every paid view.
- MCP elicitation where clients support it; an out-of-band confirmation channel.
- Webhooks instead of polling.

Looking for testers with API access to SuperJob or Avito Jobs — open an issue.
