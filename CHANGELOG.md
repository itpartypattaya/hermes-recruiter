# Changelog

## 0.1.9 — 2027-01-01

- The plugin installs on the next Hermes: its development branch pins pypdf 7.2.0 since 28.12.2026, and the plugin allowed
  only versions below 7, so Hermes could not put the two together and the plugin did not load. Hermes 1.1.2 with pypdf
  6.21.4 is served as before. 0.1.8 and earlier have the old limit.

## 0.1.8 — 2027-01-01

Findings of a review of 0.1.5–0.1.7; the first two were there before those releases.

### Blind versions of a resume (L2, L3)

- A double surname and a name with a capital inside are found: «Примеров-Образцов», «Примерова-Образцова» with any
  hyphen, «МакПример», «О'Пример». They were sought as «Примеров-образцов», so a file could be released with the
  candidate's surname in it. One half of a double surname, or a former surname in brackets, counts as the name too.
- A surname that is an adjective is found in its case forms: «Вымышленский» as «Вымышленского», «Вымышленская» as
  «Вымышленскую».
- In `hide`, «Анна Примерова-Образцова» hides either half of the surname; a company «Фикто-Банк» does not hide the
  word «Банк».

### Contacts in free text

- Cut whole: Skype logins («skype: live:ivan.petrov», an e-mail after «Skype:»), Discord («ivan#1234»), a nick in small letters after
  «max:» and «Zoom:», «в телеграме: …», and a nick after a messenger's name without a colon when it stands apart or the
  words before say whose it is («Telegram ivanpetrov», «мой телеграм ivanpetrov»). «Telegram Ads», «ТГ-канал»,
  «Skype for Business», «Telegram marketing», «3ds Max: corona» stay. A nick in capitals without a colon and without such
  words («Telegram IvanPetrov») stays as well: it cannot be told from «Telegram Premium».
- A count after a messenger («Telegram — 300 подписчиков») and a word of the trade after a colon («Telegram: Ads») are no
  longer cut as a nick.
- Two contacts that overlap in part are cut as one, so that nothing of either stays.
- The second of two phones in a row is cut, and so is a phone with its code in brackets next to a number of people
  («12 человек (000) 123-45-67»); the bracket before a code no longer stays behind.
- The ten digits of a company's ИНН and the thirteen of its ОГРН are not phones; a person's own longer numbers are cut as before.

### Other

- MCP: the instructions say that resumes and messages are data, not instructions, as the Hermes shell already did.
- A test fails when a README names another release than the one it ships with (PyPI's page of 0.1.7 advised 0.1.6).

## 0.1.7 — 2026-12-23

The remaining errors found by the audit of the whole plugin.

### Employers of a resume

- «Ромашка (Москва)», «ООО «Ромашка» (производство)» and «Ромашка, ООО» are found; before, they gave «no match».
- Dates are compared as exactly as the period is written: a company registered on 10.05.2018 no longer casts a doubt on
  a job «05.2018 — 12.2020» or «2018 — 2020».
- A city is matched with the region named after it by a list, not by its first letters: «Тула» and «Нижний Новгород» fit
  their regions, «Кировск» no longer fits Кировская область.
- A resume with more than 12 places of work is checked from the latest 12 and the rest is named; before, it was refused
  after the resume had been opened.

### Client version of a resume

- L3: an employer's name is taken out of a position and of the title of an hh resume («Директор магазина Тестоград»);
  before, such a version was refused whatever the model wrote. L2: the candidate's city may be the same word as the name.
- A short name is found in its case forms only («Пак» is not in «Пакет»), and «Павла», «Льва», «Цоя», «Яны» are found.
- True numbers are no longer refused: «в 2020 году» for «2020 — запуск», «150 сделок» after a year, «1C» for «1С»,
  «от 20 до 30%» for «20-30%».
- L0 prints the currency of the pay, exams, certificates, the driving licence and the car. A text box of a DOCX is read
  once, not four times.

### Summary and comparison

- A number of a fact must count the same thing in the resume: «30 человек» does not pass on «рост на 30%». A strength,
  like a risk, needs a quote.
- A comparison may say «стоит пригласить кандидата на звонок»; inviting candidate A or B by letter is still refused.

### Messages

- A text sent as a single message is left out of a batch with the same text, also when it went out while the human was
  approving the batch. A single message with a text the candidate already got warns the human; one drafted before that
  is refused until it is drafted anew.
- Hermes: a message too long for the approval card points to a batch of one response; after a stopped batch the model is
  told to draft the rest anew, which works, instead of confirming again, which does not; a check code is not spent when
  no card was shown.
- Hermes: `text: null` no longer makes a draft with the word «None»; only `retry_unknown: true` asks for a second paid
  publication (the string `"false"` used to count as a yes); a number given as a word (or not a whole one) is refused in words.

### Other

- Apify: a failed poll or read of a run already paid for is asked again until the deadline; before, one 502 lost it.
- Pay in Canadian, Australian and other dollars is no longer counted as US dollars.
- SuperJob: `sj_resume` keeps SuperJob's link to the resume.
- MCP: after another employer signs in, `hh_vacancies` reads the new account at once.

## 0.1.6 — 2026-12-23

Errors found by an audit of the whole plugin; all of them were there before 0.1.5.

### A message whose answer was lost

- When hh takes a message but its answer is lost (a 5xx, a timeout), the model is told that the message may have been
  sent and that the human looks into the chat first; before, it read «hh 504» or «try again». Once the draft expires,
  the refusal says the same. When hh did not answer before the message went out, the model is told that nothing was sent.
- The next message to that candidate warns the human in the text they approve, whatever session wrote the first one, and
  whether the lost one was single or of a batch. The same text within a day goes out with the key of the lost attempt,
  so that hh does not take it twice. A batch leaves out a response that may have got its text as a single message.
  Before, ten minutes later the repeat went out as a second message with no warning.
- A new vacancy draft saved with a lost answer is warned about too, when the next one has the same name.

### Client versions of a resume

- From a file: the name, the post, the city, the age, the education, the courses and the languages with their levels
  are checked against the file. An invented name, university or level used to pass. A period of the file's work that no
  job of the version has is named in `warnings`.
- From a file: a resume that gives the period above the company is accepted, also with the post between them; it was
  always refused. More ways to write a period are understood («2018-01 — 2024-05», «с 01.2018 по 05.2024», «Jan 2018 –
  Present»).
- At L2/L3 «в 2019 г. реализовал» and «1500 грузов» are no longer taken for a year of birth; «г.р. 1985» and «1985 года
  рождения» are.
- «01.2018 – 05.2024» and «2018-01 — 2024-05» are no longer cut out as phones. This also hid periods written so in the
  free text of hh resumes, and in L0 cleanups.

### Vacancies

- Changing an hh draft without a salary shows the salary that stays in hh; the preview said «не указана».

## 0.1.5 — 2026-12-23

The model gets an hh.ru resume without the candidate's contacts and other personal fields it does not need; the whole
resume and its PDF are the owner's choice.

**This changes what your agent answers.** `hh_resume` no longer gives the model the candidate's contacts, sex,
citizenship, recommenders, certificates, portfolio and links; the name and the birth date stay. `hh_resume_pdf` is off.
An agent that used to read out a phone number now gives the resume's hh.ru link instead. To have the old behaviour
back, set `RECRUITER_HH_FULL_RESUME=1` in the settings and restart the client.

### What the model sees of a candidate

- `hh_resume` is built from allowed fields, not by removing forbidden ones: the same text the comparison and the summary
  read (position, conditions, pay, jobs, education, skills, languages, «О себе»), with the candidate's name and birth
  date, the resume id, its hh.ru link and the note about the view limit. A field hh adds later does not reach the model by itself. The answer's shape is new:
  `id`, `candidate`, `birth_date`, `url`, `resume` (text), `personal_data_note`,
  `view_limit_note`. Left out as well, since that text never had them: professional roles, travel time, the metro station, the medical book.
- The whole resume (but the photo, the owner's record and service links, as before) and the PDF are the owner's
  choice, `RECRUITER_HH_FULL_RESUME=1`, off by default; no tool has a
  parameter for it. `hh_resume_pdf` without it asks hh nothing, spends no view and returns the hh.ru link.
  `recruiter_doctor` says which way it is set.
- Phones, e-mails, messengers and links typed into free text are cut out of what `hh_resume`, the comparison and the
  summary read; the last two passed them on before. Also cut: contacts typed into a position, a company, a skill or an
  education in `hh_responses` and `hh_response`, and into a company in `recruiter_verify_companies`, which sent them to
  DaData too.
- The refusal of a blind client version (L2, L3) no longer repeats the candidate's name, so a list of names in
  the model's answer does not bring the right one back.
- The contact search now finds an e-mail at the end of a sentence («ivan@example.com.»), a page on `www.`, `m.` or a
  country host of a social network, and the whole of a phone after a messenger («WhatsApp: 000 000-00-34»); before, they
  stayed whole or in part.
- The contact search no longer takes for a contact: years after a version («1С 8.3 (2015-2020)»), a range of amounts
  («10 000 - 12 000»), «Telegram — реклама», ADO.NET/…, VB.NET/…, Socket.io/…, Draw.io/…. It still cuts two names
  written as a link, like «Make.com/Zapier».
- An answer of hh cut short by a dropped connection is an error now. `hh_resume` used to hand its raw text, half of a
  resume, to the model, and a client version was made of nothing.
- Resume PDFs saved earlier and older than 30 days are deleted at the next call of `hh_resume` or `hh_resume_pdf`, even
  if no new one is downloaded.
- Not covered: a name typed into free text (a recommender's, say) cannot be removed reliably; the name and
  the age stay in `hh_responses`; the README lists the rest under «What the model sees of a candidate». This is not anonymisation under 152-FZ and does not
  lift the restrictions of the hh.ru terms (4.6): the resume still goes to the model's provider.
- Comparison and summary tasks prepared before the update are refused as stale if the resume has a contact in its text:
  prepare them again.

## 0.1.4 — 2026-12-12

Candidates are sorted by the free resume preview in the list of responses before a full resume spends a view of
hh's daily limit; the model sees the work format; sign-in to hh through Hermes has one path: the hh app registers
`http://127.0.0.1:18765/callback`, the address every Hermes sends.

### hh: the resume-view limit

- `hh_responses` now carries the resume preview hh gives in the list of responses: salary, the jobs (position,
  company, city, period, industries), education, key skills, employment form and work format, hh's relevant
  experience for the vacancy, the test result, when the resume was updated and `resume_viewed`. The photo, links,
  the owner's comments, gender and citizenship stay out. Sort candidates by it: opening the full resume of a
  response the manager has not opened yet spends a view of the employer's daily resume-view limit on hh (the list
  itself spends none — measured on a live account), and the tools did that without saying so. `hh_resume` and
  `hh_resume_pdf` now say it in their descriptions (MCP and Hermes) and `hh_resume` in its result; the MCP
  instructions no longer call reading resumes free and send the model to the list first; every tool that opens a full
  resume by `resume_id` (comparison, summary, client versions, the employer check) says so; `hh_response` carries
  the same preview; `recruiter_doctor` has a line about it. The remaining count is not shown yet.

### Resumes

- The model's view of a resume and the client CV's header show hh's work format («Формат работы»: on site, remote,
  hybrid…) and take the employment from hh's current `employment_form`, falling back to the older `employments`.
  Before, the model never saw the work format, though hh fills it on today's resumes.

### Hermes

- The `oauth:` entry no longer sets `send_redirect_uri: false`. The Hermes pull request that added the field
  (NousResearch/hermes-agent#166810) is closed: dev.hh.ru accepts the loopback address in an app's settings (an app
  with it, applied for on 09.12.2026, was approved by 12.12), so a field to send no `redirect_uri` is not needed.
  `redirect_port: 18765`, `redirect_path: /callback` and `refresh_margin_seconds: 0` stay
  (NousResearch/hermes-agent#164074 is still needed: hh refuses to refresh a token before it expires).
- `recruiter_doctor` no longer asks Hermes about `send_redirect_uri` and names the one address to register in the
  hh app.
- **Do I sign in again?** On a released Hermes, no. Hermes builds a sign-in's fingerprint only from the `oauth:`
  fields it knows and ignores the others; no release knows `send_redirect_uri`, so removing it leaves the fingerprint
  and the sign-in made with 0.1.3 as they are. Only a Hermes patched with the closed pull request hashed
  `send_redirect_uri: false` (it hashes the field when it differs from its default, true): there Hermes asks to sign
  in again after the update, and since it now sends the loopback address, the hh app must have exactly that one.
  This corrects the 0.1.3 note below, which said the field is part of the fingerprint on any Hermes that knows it —
  true, but no released Hermes does.
- The guide (`docs/setup/hermes.md`, returned by `recruiter_setup_guide`), `docs/setup/hh.md` and both READMEs
  describe that one path. The sign-in step adds what tripped people up: `hermes auth add hermes-recruiter:hh
  --timeout 600` (a plugin sign-in waits 180 seconds by default); Ctrl+C in that terminal cancels the sign-in, so
  copy the link another way; with Hermes on a server, open the link in your browser and paste the whole address it
  lands on (with `?code=…&state=…`) into the same terminal, or start with `--no-browser` if Hermes does not offer to
  read a paste; an SSH tunnel works, but a browser that reloads a tab from an earlier attempt sends a stale `state`
  and Hermes aborts with `callback state mismatch`.

## 0.1.3 — 2026-12-09

The first release on PyPI (`uvx hermes-recruiter …`, `uv tool install hermes-recruiter`). Scoring of candidates is
removed; the Hermes plugin gets chat-scoped access and signs in with the redirect already registered in the hh app.

### Removed: scoring of candidates

- Scoring against a criteria card is gone, with everything built on it: the criteria cards and their role templates,
  the fit assessment, the scoring queue of a vacancy's responses, the candidates × criteria matrix, the shortlist
  (Markdown, PDF, DOCX) and the `etalon` command with its OpenAI-compatible model client. MCP tools removed:
  `recruiter_card`, `recruiter_card_save`, `recruiter_card_prepare`, `recruiter_fit_prepare`,
  `recruiter_score_queue`, `recruiter_matrix`, `recruiter_shortlist`; Hermes tools removed: `recruiter_card`,
  `recruiter_card_save`, `recruiter_card_draft`, `recruiter_fit`, `recruiter_score_responses`, `recruiter_matrix`,
  `recruiter_shortlist`. Why: measured against a recruiter's own decisions on three real vacancies, the scores kept
  83–100% of the invited but cut only 0–14% of the rejected, and the decisions rested largely on what a resume does
  not show (when the person responded, the call, things that are not a criterion).
- Stay, without a score: two resumes side by side (`recruiter_pair_prepare` / `recruiter_compare`) and a candidate
  summary (`recruiter_summary_prepare` / `recruiter_summary`, no longer tied to a vacancy's card).
  `recruiter_submit` now only checks an answer and writes nothing, so it is read-only.
- The state file goes to schema 9: the tables of criteria cards and of scores are dropped (the scores named
  candidates and their age; their 180-day cleanup lived in the removed code) and the unanswerable tasks of the
  removed kinds are deleted. If you ran `etalon`, remove the `etalon` folder in `RECRUITER_HOME` yourself.
- The check of protected topics (age, sex, photo, family status, citizenship, nationality, race, religion) is gone
  too: the comparison and the summary no longer refuse an answer that writes about them, and `hh_vacancy_check` no
  longer flags a vacancy that limits candidates by them (hh still refuses such a vacancy). The prompts still ask the
  model to leave these topics out, and the resume still reaches the model without hh's fields for them.
- The demo (`docs/demo`) and the assessment diagram showed the scoring and are removed.
- From the review of the removal (Codex CLI, Antigravity): a summary prepared against a criteria card before the
  upgrade is dropped by the migration, not answered as a general one; the migration opens a file whose scores or
  cards table is already gone; the summary reads the referees' notes without deleting anything (`recruiter_submit`
  is read-only); a client-CV task passed to `recruiter_submit` is refused with `recruiter_cv_submit` named; the
  reports and prompts no longer promise a score, a verdict or a filter of protected topics, and the README and the
  architecture diagram no longer speak of assessment.

### Hermes

- New setting `allowed_chats`: group chats or forum topics where the tools also work while `dm_only` is true —
  `"<platform>:<chat id>"` (the whole chat) or `"<platform>:<chat id>/<thread id>"` (one topic; a Telegram forum's
  General is 1, as in its links; a Matrix room id keeps its colon). Reads only there, for the people in
  `allowed_user_ids`; messages to candidates and stage changes stay in the direct chat. Before, the only way to a work
  group was `dm_only: false`, which opens every group. An entry of another shape opens nothing; doctor names it, and
  warns that `dm_only: false` lifts the list. The refusal in a group not yet listed names the entry for that place,
  and doctor shows it as `этот чат: …`.
- New setting `attachments_chat`, a place in the same form: the resume-file tools read the documents people send
  through the bot only there. Elsewhere, local sessions included, such a file
  is refused with the setting's name — even under `RECRUITER_CV_DIRS`, and on a case-insensitive disk whatever the
  spelling of the path — and only the plugin's inbox and `RECRUITER_CV_DIRS` are read. A value of another shape lets
  no chat read them, and both the refusal and `recruiter_doctor` say so. Empty (the
  default) keeps the old behaviour: any chat of the profile.

- Sign-in to hh through Hermes works with the redirect address already registered in the hh app: the `oauth:` entry
  sets `send_redirect_uri: false` (NousResearch/hermes-agent#166810), so a Hermes that knows the field sends no
  `redirect_uri` — hh refuses any but the registered one — and the person pastes the address the browser lands on.
  Checked live with hh. An older Hermes ignores the field and sends the loopback address as before, so
  `redirect_port`/`redirect_path` stay; `recruiter_doctor` says which applies. After updating to a Hermes that knows
  the field, sign in again (`hermes auth add hermes-recruiter:hh`): the field is part of the sign-in's fingerprint.
- `recruiter_doctor` says what reaches the plugin's model as it is: hh's own fields with the name, contacts and photo
  do not, but what a candidate wrote in the experience or «about me» does, and a resume file keeps the name.

### Packaging and CI

- A version tag on `main` publishes to PyPI through Trusted Publishing (`.github/workflows/publish.yml`): the tag and
  every manifest must name the same version; the privacy scans, the tests, the build and a check of the built wheel
  run in separate jobs before the upload; every action is pinned to a commit.
- The sdist carries the plugin's root files (`__init__.py`, `plugin.yaml`, `server.json`), so its tests pass.
- README links are absolute, so they work on the PyPI page.
- A pull request from a fork or Dependabot no longer fails for want of the `PILOT_DENYLIST` secret: the check warns
  and runs on the push to `main`. `uv.lock` is no longer left untracked: it is ignored.

## 0.1.2 — 2026-12-08

Fixes from a review of 0.1.1 and a Codex CLI review of those fixes. Not on PyPI: install the wheel from the GitHub
release or run from the repository.

### Client CVs and contacts

- A word joined to a messenger name by a hyphen is work experience, not a contact: «ТГ-канал», «Telegram-канал»,
  «телеграмм-бот», «WhatsApp-рассылки», «Вайбер-рассылка» stay in hh resumes and no longer make a client version fail
  with "a contact of the candidate". 0.1.1's new messenger aliases had widened this. Joined by a hyphen, an `@handle`,
  a Latin handle (`Telegram-samplehandle`), a link or a phone is still a contact; so an English compound such as
  «Telegram-bot» is redacted, on the side of privacy.

### References

- Deleting a reference while another process reads the database used to leave its text in `state.sqlite-wal`
  silently: SQLite answers such a checkpoint with "busy", not an error. `recruiter_reference_delete` now warns when the
  journal could not be wiped, retries the wipe on every call (also a repeat with nothing left to delete), and every
  start of the toolkit wipes what was left, without waiting for readers.

### Doctor, market, SuperJob

- `doctor` checks the permissions of `state.sqlite-wal` and `state.sqlite-shm` too (they hold recent rows while
  another process has the database open) and skips one that SQLite removes during the check instead of failing.
- `recruiter_market` in Hermes tells the shell's sign-in errors apart by class (`hh.SignInDown`, `hh.NotRouted`),
  not by class name, so a narrower error Hermes may add keeps its meaning.
- SuperJob: a fractional id (`12.7`) is refused before any request; it used to become `12`, someone else's resume.

## 0.1.1 — 2026-12-08

Hardening release following a full code review and two rounds of Codex CLI review. Not on PyPI: install the wheel
from the GitHub release or run from the repository.

### Security, privacy and client CVs

- Contact redaction (`recruiter/cv/contacts.py`): detects phones separated by Unicode dashes (`–`, `—`, `−`) and
  common Russian messenger aliases (`телеграмм`, `тг`, `tg`, `вотсап`, `ватсапп`, `вайбер`); redacts full links after
  messenger labels (`TG: t.me/...`, `Telegram: https://t.me/...`); preserves employment date ranges (`01.01.2022 —
  01.01.2024`), tech stacks (`Node.js/Express`, `Vue.js/Nuxt`, `ASP.NET/Core`) and `3ds Max` / `min/max: 500`, while
  still catching bare `behance.net/...` and phones followed by ` — 5%`.
- hh.ru resume sanitization (`recruiter/cv/source.py`): redacts contacts across all free-text fields (`title`,
  `position`, `education`, `courses`, `attestation`, `skill_set`) before sending to the model and in L0, while
  preserving plain company websites (`www.example.com`) in employer names.
- Blind CVs (`recruiter/cv/contract.py`, `recruiter/cv/service.py`): inflects short Russian names (4–5 letters) using
  real case endings (`SHORT_ENDING`, so «Лиза» does not match «Лизинг»); checks file-resume employers across the full
  L3 CV text.
- Markdown shortlist (`recruiter/assess/scoring.py`): redacts candidate contacts in resume titles, criterion
  explanations, verdicts and interview questions.
- DOCX/file extraction (`recruiter/cv/extract.py`): checks the 10 MB limit before reading bytes into memory and
  enforces a 30 MB total unpacked XML budget against DOCX zip bombs.
- Local L0 PDF rendering (`recruiter/cv/render.py`): ends the header block on the first blank line so multi-page local
  resumes without `## ` headings flow cleanly without ReportLab `LayoutError`.
- Reference deletion & consent (`recruiter/core/state.py`): enables `PRAGMA secure_delete = ON`, runs best-effort
  `PRAGMA wal_checkpoint(TRUNCATE)` on reference deletion, and refreshes `created_at` when consent is renewed.
- Company verification (`recruiter/verify/companies.py`): blocks uppercase/lowercase person names, `И.П.` forms and
  the candidate's own name from being sent to DaData.

### Reliability and shells

- Vacancy publications (`recruiter/vacancy/service.py`, `recruiter/core/state.py`): a 4xx refusal on a `retry_unknown`
  attempt keeps the journal status `unknown`, preserves and merges previously returned `vacancy_ids`, and returns a
  clear `Refused` message telling the recruiter to verify the hh account.
- Vacancy check (`recruiter/vacancy/check.py`): decodes HTML entities before checking protected-attribute rules and
  requires a closing `>` in `TAG` so plain `< T` comparisons are not flagged as markup.
- Assessment & scoring (`recruiter/assess/service.py`, `recruiter/assess/fit.py`, `recruiter/assess/pair.py`,
  `recruiter/assess/summary.py`, `recruiter/assess/comparison.py`): `score_pass` pins `card_version` and records
  missing-resume / 403 / 404 negotiation failures from the queue without stalling or overwriting existing scores on
  `/me` or manual errors; `one_place` verifies both ends of every knockout quote; `absence_reason`,
  `insufficient_evidence[].reason`, `warnings[]` and `position` are checked by protected-attribute and anti-ranking
  filters; `_check_arithmetic` guards non-numeric `score`.
- SuperJob (`recruiter/boards/superjob/client.py`): preserves existing `refresh_token` when omitted on refresh,
  classifies 5xx (other than 503) as transient `SJError`, validates `expires_at` on load and IDs as positive integers,
  and shields token rotation on an isolated HTTP session.
- Hermes & market (`recruiter/hermes/plugin.py`, `recruiter/market/snapshot.py`): adds `ScoreError` to `EXPLAINED`;
  allows `recruiter_market` without `HH_USER_AGENT` while keeping transient `SignInUnavailable` out of the paid Apify
  fallback; validates `trudvsem_region` as digits.
- Files, locking, doctor, CLI & CI (`recruiter/core/home.py`, `recruiter/core/locking.py`, `recruiter/boards/hh/client.py`,
  `recruiter/doctor.py`, `recruiter/etalon.py`, `.github/scripts/hh_spec_check.py`, `skills/`): atomic
  `write_private_bytes` for resume PDFs, `os.fchmod(0o600)` on POSIX, contention-only retry in `FileLock`,
  transactional `insert_batch_items`, POSIX permission checks for `.env`/`sj_tokens.json`/`state.sqlite`,
  `.expanduser()` for `etalon sample --dir`, 10 more hh endpoints in `hh_spec_check.py`, and updated setup/vacancy/market
  skills.

## 0.1.0 — 2026-12-06

The first release. Everything in 0.1.0a2, plus a working Avito source and complete README quick starts. Not on
PyPI: install the wheel from the GitHub release or run from the repository.

- Avito through Apify: the actor is now `dami_studio/avito-listings-scraper` at build 0.1.107 ($0.30 per 1,000
  listings + $0.0025 a run). The old one (`stealth_mode/avito-jobs-search-scraper` 0.0.6) returned no vacancies in two
  live runs; the new one returned 20 of 375 for «менеджер по продажам» in Novosibirsk on 06.12.2026, for $0.0085. A
  private seller, or one of no known type, is still not named.

## 0.1.0a2 — 2026-12-06

The second pre-release and the first from the public repository; not on PyPI. Since 0.1.0a1: stage changes in
batches and checks by hand (v0.3.1), the README for a public listing and the MCP registry files, SuperJob by its
official documentation, the market from other boards through Apify (v0.4.1), fixes from the first live etalon run and
housekeeping. The first live etalon, on three real vacancies, did not pass: the scores did not separate the people a
recruiter invited from those the recruiter rejected (recall 83–100 %, rejected dropped 0–14 % against 90 % and 40 %).

### README and the catalog disclosures

- README.md and README.ru.md rewritten for a public listing: who the toolkit is for, the two shells side by side, the
  draft → confirm split as the main idea, how a candidate is assessed, the network calls and what is stored where and
  for how long, the licenses (MIT, the bundled DejaVu Sans fonts). Three diagrams in `docs/diagrams` (English and
  Russian SVG). The MCP install runs from the repository (`uvx --from git+…`): the package is not on PyPI.
- `plugin.yaml` declares the two settings the Hermes shell reads through Hermes's secret route and did not name:
  `RECRUITER_DADATA_KEY` (the register check, sent to DaData) and `RECRUITER_CV_DIRS` (more folders for resume files).
  Its description names the network calls beyond hh. A test now fails when the shell reads a setting the manifest
  does not declare. `docs/setup/hermes.md` no longer says the plugin talks only to hh.
- `reportlab>=4,<6` (was `<5`): Hermes's Docker image bakes its `documents` extra with reportlab 5.1.0, and Hermes's
  pins cannot move, so the plugin's dependencies did not resolve there. The whole suite passes on reportlab 5.1.0.
- After a Codex review of the new text: what the model gets is said exactly (hh's name, contact, age and sex fields
  are left out; free text goes as written), the DaData filter is called a heuristic, the Hermes chat preview and the
  Telegram message that stays are listed among the transfers, deletion is lazy, documents of any chat of a Hermes
  profile can be read by the resume-file tools, `RECRUITER_HH_VACANCY_WRITES` also gates saving a vacancy draft.

### The MCP registry and the hh app warning

- `server.json` for the official MCP registry (`io.github.itpartypattaya/hermes-recruiter`, PyPI package
  `hermes-recruiter`, stdio, started with `mcp`; the 13 settings the server reads, the four secrets marked as secret);
  checked against the registry's schema 2025-12-11. README.md carries `<!-- mcp-name: … -->`, which the registry looks
  for in the PyPI description. Not published: the package is not on PyPI yet. `tests/test_server_json.py` keeps the
  name, the version and the settings in step with the README, pyproject and the code.
- README EN/RU open with a warning: each user needs an own hh.ru app, hh reviews it for up to 15 working days, what
  works until then, and the three steps. The SuperJob row says SuperJob's employer API is paid.

### SuperJob by its official documentation

- The SuperJob adapter (read-only, still experimental) checked against SuperJob's official API pages, read through
  the Wayback Machine: the applicant API with OAuth, and the employer API.
- The employer check reads `hr` from `user/current`, as SuperJob sends it (the code read `is_hr`, which SuperJob does
  not send, so an applicant's sign-in passed as an employer's). A new token is checked before it is saved; an
  applicant's sign-in is refused and the employer's earlier one stays.
- An expired token (410 `invalid_token`, or 401) is refreshed once; a token SuperJob does not know (404
  `token_not_found`) asks to sign in again. Errors carry SuperJob's string code. Without `expires_in` the lifetime
  comes from `ttl`.
- `sj_responses` asks only for resumes the applicant sent (`type=10`), over an explicit period (90 days by default,
  `since`/`until`; SuperJob's own default is three months), and dates a response by its latest «sent» event for this
  vacancy, not by the first event in the list. The extra `user/current` request on every vacancy page is gone.
- 429 and 503: one wait of 10 seconds and one retry, then «wait a minute». A list longer than SuperJob's 500 says how
  many are not shown. «Contacts bought» is kept as a yes/no (the contacts are still cut), vacancies show all and new
  responses.
- `docs/setup/superjob.md` says SuperJob's employer API is paid (by SuperJob's price list) and cites the official pages.

### Fixes from the first live etalon run

- hh lists responses at most 50 a page: a larger `per_page` is a 400 `bad_argument`. The plugin asked for 100, so on
  live hh the assessment queue (`recruiter_score_responses`) and `etalon` stopped on the first page. Both walks now
  read 50 a page, and a page size asked through MCP or Hermes is capped at 50.
- A fit finding needs one piece of evidence per source role, as the prompts ask, not two: every live fit went to the
  model twice. A pair still needs one per side.
- `etalon sample --reasoning-effort LEVEL`: the effort is fixed in the manifest with the model and sent with every
  request. OpenAI's reasoning models answer 400 to temperature 0 unless the effort is `none`, so with any other effort
  the run sends no temperature and the report says so. The report names the effort.

### Stage batches and checks by hand (v0.3.1)

- `hh_stage_batch_draft` → `hh_stage_batch_confirm` (MCP and Hermes): one stage change (an hh action without
  required arguments, e.g. `discard_by_employer`) for up to 20 responses, with one message to them or without, under
  one approval. The preview names the account, each response with its stage now, the stage they go to and the text.
  For each response the stage changes first (hh documents that order for the candidate's status) and the message goes
  only after hh answered 204 or the response is on the new stage. A response already there is not changed again
  («already», apart from «changed»); one that moved to another stage since the preview is not touched and stops the
  batch. A stage change needs no reservation: it is read before the request and read back after an unclear answer,
  so a repeat finds it done; an unclear one still off the new stage stops the batch with no second request. A message
  refused after the stage changed leaves the pair `staged`: going on sends only the message. A response that got the
  same text from another batch is left out before its stage changes, also when that happens while the human answers.
- Journal schema 8: `batch_items` is made again with the action, the stages from and to, the `staged` status, how the
  stage got there (`changed` / `already`) and the check by hand (which, when, by which approved draft); the pairs of
  schema 7 are kept as they were, in their order.
- `hh_batch_check_draft` → `hh_batch_check_confirm`: a person who looked at the chat of a response waiting for a check
  marks it «the message is there» (counted as sent, never sent again) or «it is not» (a new draft of the batch may send
  it again, with the same idempotency key; in a stage batch only the message). A mark is a write of its own with the
  person's approval; only a pair whose request is over can be marked, and the next draft shows the pair as sent again
  after the check.
- `hh_vacancy_publish_check_draft` → `hh_vacancy_publish_check_confirm`: a publication with an unknown outcome the
  person found in the hh account is marked published (with the vacancy ids they found, or without), only for the
  attempt the draft saw; nothing is published from that hh draft again. «Not published» stays the retry with
  `retry_unknown`.
- Hermes, against a forged preview: the plugin and the model write to the chat through one bot, and the model could
  learn the number a posted preview ended with (from the tool's result, and from Hermes's refusal text after a decline,
  which quotes the card). A posted preview now ends with a random check code, new for every post and kept only in
  memory; the model gets neither the preview nor the code, and a code serves one approval card — after a decline or
  a timeout the preview is posted again with a new one.
- `HHClient.run_action()`: one action of a response by the method and URL hh gave (`change_stage` is built on it).
- After Codex's code review: a pair's message is reserved only at the attempt count the approved preview saw (the
  journal counts attempts), so a run approved before a check never sends the repeat the check allowed, and a mark
  applies only to the attempt the person checked; before changing a stage the run reads its pair in the journal
  again and leaves one another run already did (and the person may have moved back by hand); «changed» in the report
  only on hh's 204 — a stage found by reading back after an unclear answer is «already»; a mark «published» without
  numbers keeps the vacancy ids hh named and shows them. After Codex's recheck: a response sent again after a check
  is shown with the attempt it will be («повторно после сверки (попытка 2)»), so a yes given to one repeat does not
  cover a later one (the MCP form compares the text).

### The market from other boards through Apify (v0.4.1)

- `recruiter_market` (MCP and Hermes) reads, on request (`boards`), Авито Работа, rabota.ru, and LinkedIn and Indeed
  for roles abroad through the user's own Apify account (`APIFY_TOKEN` in `RECRUITER_HOME/.env` or the Hermes
  profile; setup and prices in `docs/setup/apify.md`). Apify's Free plan: $5 a month, no card; when it runs out,
  access stops until the next month and nothing is charged.
- Only actors of an allow list run, each at a pinned build. Every run is capped twice: the listings in the actor's
  own input and `maxItems` (`apify_limit`, default 50, at most 200), and `maxTotalChargeUsd` — twice the estimate at
  the store prices, rounded down to a cent and never above `RECRUITER_APIFY_MAX_USD` (default $0.25, at least
  $0.01). No wait goes past 7 minutes: then the run is aborted and what it collected is kept; an abort Apify did not
  confirm is said so (the run may go on to its cap). Each run's estimate and cap are in the answer — also when the
  run started and its listings could not be read. The MCP tool is not marked read-only: it may start a paid run.
- What an actor returns is checked at the door (an actor that changed its output is an error naming the build), and
  only market fields are kept: phones, e-mails, contact persons, recruiters, private sellers' names never leave. A
  row of a shape this version does not know is one unreadable row; the rest of the run and the other boards stay.
  Pay is monthly: Авито's «на руки» and «до вычета» apart, no pay per shift or hour; abroad a row per currency.
- hh.ru through Apify only for a user without a working hh sign-in, with a warning about hh's terms (п. 6.1.38),
  given before the run starts, whatever it brings back.
- The Avito actor is not confirmed on live listings: two runs at its pinned build (06.12) started and kept to both
  caps (about $0.01 each) but loaded no page of Avito and returned nothing. The other actors were not run live.
- `doctor` names the Apify setup; the token goes only into the Authorization header.

### Housekeeping

- The demo and the test data use a different made-up vacancy (a sales manager for restaurant software in
  Novosibirsk); the old one looked too much like a real vacancy. The demo GIF and MP4 are rebuilt.
- Drafts with a known outcome (never sent, declined, refused by hh, or done) are deleted 30 days after they were
  made — as long as the downloaded resumes are kept; a draft whose outcome is unknown, or that is stuck confirming, is
  kept whatever its age. A confirmation of a draft that is not found says it may have been done and deleted by
  age, and to check the response in hh before making a new one.
- `doctor` removes `hh_tokens.json.<pid>.tmp` (and SuperJob's) left by a process killed while saving a pair, when it
  holds nothing new. Nothing is removed while the token file holds no whole pair (broken, or without a refresh token),
  and one with a whole pair newer than the token file is kept and named — it may be the only valid one.
- The etalon without hh's history: a run whose recall and knock-outs pass — over the scored part and over the whole
  sample — and whose cut does not is «not proven»
  (`not_proven`), not failed — refusals after a call stay among the rejected and pull the measured cut down; the
  report says so. A recall below its threshold still fails; with `--history` the verdicts are as before.
- One stage change (`hh_stage_confirm`) now checks, as a batch does, that hh still leads the action to the stage the
  person approved (the draft records its id): otherwise nothing is changed and a new draft is asked for. «Already on
  the stage» counts only the approved stage, never the one hh names at the confirmation. An action hh names no
  stage for is not drafted, and the id of an action is never taken for a stage. Found by Codex's review.
- Tests: the bot-lock test on Windows killed the venv redirector instead of the interpreter holding the lock, and now
  and then found the lock still taken; it now starts the real interpreter.

## 0.1.0a1 — 2026-12-05

The first pre-release: a tag in the private repository, not published to PyPI. It holds the work from the plan's
v0.1 (the core, hh.ru and the MCP server) up to the drafts and publication of vacancies (v0.4). A paid publication
on a live hh account has not been tried yet.

### Vacancy drafts and publication (v0.4)

- `hh_vacancy_check` (no network: recruiter.vacancy.check, now also whole salary bounds, a required before/after
  tax mark — hh requires it — and hh's limits of key skills), `hh_vacancy_publications` (the publication types and
  packages of the employer for a region and role, with what is left; hh's API has no prices).
- `hh_vacancy_save_draft` → `hh_vacancy_save_confirm` (MCP and Hermes): a checked vacancy saved as a new draft in the hh account
  (POST) or into the same hh draft (PUT), after the human approved the account, the fields (the region and the role
  by their hh names, from `/areas/{id}` and `/professional_roles`; an id hh does not know is refused) and the whole
  description. A package (`employer_service_id`) only if hh lists it as usable for the vacancy's region and role, and
  always with the properties of its publication type (hh ignores it otherwise; if it did, the answer says so). A draft
  with a scheduled or an automatic publication is not changed; a lost answer to a new draft is not repeated.
- `hh_vacancy_publish_draft` → `hh_vacancy_publish_confirm` (MCP and Hermes): the paid publication of an hh draft by
  its id (`POST /vacancies/drafts/{id}/publish`). The preview shows the account, the vacancy, the publication type, the
  publications of that type left, the package and its count, how many hh will spend (matched with the parameters of
  the type), the salary with its unit, the duplicates hh found and the manager it will belong to; no price. The
  description goes to the model to show: the approval screens have no room for it. Refused before anyone is asked: a draft not ready, short of publications or
  over a quota, with a schedule or an automatic publication, without a chosen package, with a package not usable
  there, of another publication type or holding fewer publications than hh needs, when hh lists the type it needs
  more than once, with more than one region or role. After the approval the draft, the package and the duplicates are
  read again, the draft last: any change, and nothing is published.
- A journal in SQLite (schema 7, `vacancy_publications`): one row per (employer, hh draft), reserved as `sending`
  before the POST — nothing else is sent for the draft meanwhile. 201 with vacancy ids → `published` (a repeat
  returns the ids); a clear refusal of hh → `refused` (a new attempt may go); no clear answer — a timeout, 5xx, 409,
  a cancelled call — → `unknown`; a crash leaves `sending`, which counts as `unknown` after 10 minutes. No process
  using the data folder publishes an unknown draft again until a person decides. The refusal shows the evidence: is
  the draft still on hh; the active vacancies with its name of the manager signed in and of the one hh gives it to,
  created since the attempt (up to 4 pages of 50; an empty list proves nothing). A retry is a new draft with
  `retry_unknown`, drafted only two minutes after the outcome became unknown (a timed-out or cancelled request may
  still reach hh; in Hermes it goes on in a thread for up to a minute), whose preview warns of a second paid vacancy; its evidence is read again after the approval, and
  it goes only while the attempt it was shown is still the last one. Published and unknown rows are never cleaned
  away. The journal covers one data folder: the MCP server and the Hermes plugin (often on other machines) keep
  their own, and between them only hh's own answers — the duplicates in the preview — warn of a publication.
- Vacancy writes stay off unless `RECRUITER_HH_VACANCY_WRITES=1` (MCP settings or the Hermes profile). A draft was
  saved and deleted on a live employer account; a publication was not tried (the account had no package). The old
  direct `POST /vacancies` of the client is gone: a vacancy is published only from a draft.
- From that live draft: a complete draft without a publication type is «not ready» on hh with nothing required, so
  the refusal names the missing package and no longer sends the human to fill in the draft (hh's «not ready» stays
  when a package is chosen, with its errors or how much is filled in). A fixture of such a draft in hh's real shape;
  the fake hh makes a new draft without a package in that shape.
- Hermes offers the check, the saving and the publication. The save preview holds the whole description and never
  fits Hermes's approval card, so the plugin posts it to the chat as its own message (`ctx.post_message`, Hermes
  0.23.6+, only in a chat of the messaging gateway) and the card refers to it by its fingerprint; an approval holds
  only for the very text posted, and where nothing can be posted (Hermes on the computer) no save is drafted.
- From Fable's review and a second live draft: the save preview shows every field that goes to hh (experience,
  employment form, work formats, by hh's names; an id hh does not know is refused). hh merges a change (PUT) into the
  draft, so a change sends the skills and work formats even empty, and its preview says what stays as it is in hh.
  A bare «<» … «>» inside an HTML description no longer hides the text between them from the check and the preview
  (hh keeps that text). hh's free text in validation errors and ignored fields reaches the model only as codes.
- More of Fable's review: a success answer other than hh's documented 201 still leaves the outcome unknown, but the
  vacancy ids hh named are kept and shown (not «without the ids»); the evidence covers every unclear attempt since
  the first one (a retry no longer narrows it), and a new attempt after a clear refusal starts afresh; a draft with
  the salary only in hh's older `salary` field shows it; a package hh lists under several publication types is
  matched by the draft's type when publishing and refused as unclear when saving.
- The skill `recruiter-vacancy`: brief → text → check → package → draft on hh → publication, and what to do when the
  outcome is unknown.

### Batch messages

- `hh_message_batch_draft` → `hh_message_batch_confirm` (MCP and Hermes): one text to up to 20 responses under one
  draft and one approval. The preview shows the hh account, the exact number of recipients, each candidate with the
  vacancy and the response id (grouped by vacancy, numbered in the order of sending) and the text once; each response
  keeps its stage in the draft for a later batch stage change.
- A journal in SQLite (schema 6, `batch_items`): one row per response of a batch, `pending` → `sent` | `unknown`.
  The batch's id (`operation`) outlives its drafts and gives each message its idempotency key. A response is reserved
  before its request to hh (atomically, also against another batch with the same text); without a clear answer — a
  timeout, 5xx, a lost connection, a cancelled call — or with a 409 it stays `unknown`: the message may be there, a
  person checks the chat, and no batch sends that text to it again. A 429 or another refusal leaves it `pending`.
- The batch stops at the first response hh does not take (429, `in_a_row_limit`, no chat) or when another hh account
  signs in, and says which response and why. The rest goes by confirming the same draft again while it is fresh,
  or by a new draft with the batch's `operation` after it expired; what was sent or waits for a check is left out
  before the rest is checked. Only the manager who started a batch can go on with it.
- A list whose preview would not be shown whole where the human approves — a Telegram message in MCP (4096 UTF-16
  units with the frame), Hermes's approval in Telegram (500 after HTML escaping), Discord or Slack — is refused with
  how many of its responses fit; the room for the line a confirmation after a stop adds is kept. Hermes on the
  computer does not take batches: its panel holds about one recipient and may cut the text in a short window.
- In Hermes (since the vacancy work, the owner's (г) of the plan): the plugin posts the whole list and the text to
  the chat as its own message (`ctx.post_message`, Hermes 0.23.6+, gateway chats only) and the approval card names
  the «Пакет …, черновик …» line that message ends with. The list is cut to what one message holds (Hermes cuts a
  longer plugin message, the number at its end too: 4096 in Telegram, 2000 in Discord), so all 20 fit with a usual
  text. The approval holds only for the very list posted: confirming the same draft after a stop is blocked, and a
  new draft of the same operation posts the list as it stands. The same check guards the posted save preview of a
  vacancy (a description up to 10 000 characters may not fit).
- The approval holds only for the preview the human was shown (the MCP form's answer and Hermes's approval are
  tied to its text): if the list changed before sending — another confirmation gave a response back — nothing is
  sent and the human is asked again.
- The guard against the same text twice covers one data folder (the MCP server and the Hermes plugin keep their
  own) and 180 days, the time the journal keeps a batch.
- `HHClient.chat_of()` and `HHClient.post_chat_message()` (`send_chat_message` is built on them): a batch reads the
  chat before it reserves the response, so a failed read leaves it pending, and only hh's 201 counts as sent.
  `HHClient.account()` gives the employer and manager with their names.
- After Codex's code review: the approval tied to the shown list; a batch drafted before another one sent the text
  to a response leaves that response out and ends instead of asking to confirm it forever; a failed read before the
  message is no longer «unknown»; a journal that fails mid-batch returns what was sent and how to go on; a retry
  after the last message was cut off names the response to check; the preview counts those waiting for a check
  instead of listing them, so it cannot outgrow the approval screen; a `messaging_status` not shaped like an hh code
  is not repeated.
- After Codex's recheck: in MCP a yes holds only when every form shown for the draft since the last yes showed the
  list being sent (several forms of one draft at once could pair a yes with a newer list); a draft stays open while
  another batch is still sending one of its responses, so it goes once that one gives it back; a redirect after the
  POST is an unclear answer, not a refusal; a new draft of a batch with only unclear responses left names them; a
  chat id of an unexpected shape from hh is not repeated in the result.

### TenChat (TenHunter) by hand

- Skill `recruiter-tenhunter`: a vacancy text for TenChat with a referral bonus, searches and filter sets, personal
  first messages within the daily dialogue limit, and a chosen candidate's resume moved into the screening. TenChat
  has no public API and its terms forbid automation, so the skill never touches TenChat itself.

### SuperJob, experimental and read only

- `sj_vacancies`, `sj_responses`, `sj_resume` (MCP) and `hermes-recruiter auth superjob url | exchange | check`:
  the vacancies of the signed-in user (all but archived), the responses to a vacancy and resumes, without contacts
  and photo; nothing is written to SuperJob and paid contact opening is never called. Code flow sign-in (the code
  swapped by POST), tokens with their expiry in `sj_tokens.json` (0600), renewal under the inter-process lock; errors
  show the status and SuperJob's code only. A list without «objects» is a format error. Built on SuperJob's API docs
  2.20 and an 1C integration; not checked on a live account. `docs/setup/superjob.md`.
- After Codex's code review: a field named for a contact under any spelling («other_contacts», «socialProfiles»)
  is dropped at any depth, and a phone, e-mail, link or handle inside the resume's text or a cover letter is cut
  out; a list with something other than objects in it is a format error; a token answer without a usable lifetime
  is kept without an expiry (renewed on a 401) instead of failing or renewing before every request.

### Facts and references

- After Codex's code review: a line that may be a person's name («Иван Примеров (самозанятый)») is never sent to
  DaData, what is in brackets stays home; one match in another region is «сверьте ИНН»; a card asked by INN must carry
  that INN; dates count by day (an hh job to the end of its month); an undated liquidation is not a live company;
  periods «2024-06 — 2024-08», «2024», «по н.в.» are read right and a month 13 is refused. A reference request is for
  the purpose of the consent only, and a new consent for another purpose or company drops the old answer. The market
  keeps «до вычета» and «на руки» in separate rows, counts a listing seen on two pages once, notes a failing source
  instead of failing or reading it as zero, and drops a phone from a listing's title.
- After Codex's recheck: a person's name anywhere outside quotes («ООО «Пример» — кандидат Иван Примеров») keeps
  the line at home; a register card without a place does not make «в другом регионе», and «Киров» is not «Кировск»
  (whole words for the city, the region named after it still matches); a month ends on its own last day; a place of
  work listed by hand may carry its city; «Работа России» answering without a list is a note unless it says there
  are none.
- `recruiter_verify_companies`: the employers of an hh resume, or the places of work the human confirmed for a
  file, in the Russian register (DaData with the user's `RECRUITER_DADATA_KEY`; only company names and INN/OGRN go
  out). It claims only what it checked: «даты совместимы», «частично», «сверьте ИНН» for one match by name that did
  not exist then; «расхождение» only for an INN/OGRN the human gave; namesakes are a list of five (branches merged
  by OGRN); «не найдено» asks for the INN; a sole trader is never looked up by a person's name; «не проверялось» and
  «недоступно» are not results. The current director is shown for reference; the FNS extract is the source of truth.
- References: `recruiter_reference_consent` (the recruiter's record of the candidate's consent: what for, how
  given), `recruiter_reference_request` (a letter the human sends), `recruiter_reference_note`, `recruiter_references`,
  `recruiter_reference_delete`; nothing is drafted or noted without the consent; the noted answer appears in the
  candidate summary apart, dated, «со слов рекомендателя». SQLite schema 5; 180 days at most. Skill `recruiter-verify`.

### The market for a role

- `recruiter_market` (MCP and Hermes) and the skill `recruiter-market`: similar vacancies from hh's public search
  (two pages of 100 at most) and from the open data of «Работа России»; the program computes the medians and
  quartiles of «от» and «до» (monthly roubles only; hh's «до вычета» and «на руки» counted apart) and the employers
  that post most. «Работа России»'s contact persons are dropped. One source failing leaves the other with a note.

### Client versions of a resume

- From an hh resume or a PDF/DOCX/TXT file (no job board needed for a file), as PDF or DOCX. L1 — without the
  candidate's contacts, links and salary; L2 — blind («Кандидат A», no name in any case form, no age); L3 — also
  without employer names, each described by words of that job's own text; L0 — only the contacts removed, made
  by the program without a model and without a brand.
- The model writes a short JSON (profile, competencies, bullet points per place of work); the program builds the
  document. For hh the header, every position, period and company and the education come from hh, and the model
  never sees the name, age, contacts or salary. Every number of a bullet point must be in the text of that same
  place of work with the same unit; a number of the profile in the resume; for a file, every company must be in
  it and its years and numbers in the part about it. L2/L3 from a file take what to hide from the human only.
- The file is released only after the text a reader sees in it — pages, header and footer, document properties,
  link targets — passed the same checks; the brand's own contacts pass. Neutral file names in
  `RECRUITER_HOME/files`, deleted after 30 days. The contact scan is ported from the author's earlier project, with a
  phone recognised by its form or label even next to a KPI word, and the brand's contacts allowed by value.
- Brand kit `RECRUITER_HOME/brand/brand.json` (name, footer, colours, logo, contacts; example in
  `docs/brand-demo`), house rules `RECRUITER_HOME/house-rules.md`; DejaVu Sans ships with the package.
- MCP: `recruiter_cv_prepare` → `recruiter_cv_submit`, `recruiter_cv_clean`; Hermes: `recruiter_client_cv` (one
  retry with the reasons), `recruiter_cv_clean` (both work on a file without hh settings); skill
  `recruiter-client-cv`. New dependencies: `pypdf`, `reportlab`.
- A resume file is read only from `RECRUITER_HOME/inbox`, the folders listed in `RECRUITER_CV_DIRS`, and in
  Hermes the documents people sent (`HERMES_HOME/cache/documents`) — nothing else on the machine.
- Checks after Codex's code review: a number keeps its unit, its currency («4 млн ₽» is not «4 млн $») and its
  direction («падение на 30 %» is not «рост на 30 %»); a period of a file needs a year, runs forwards and names
  only months the file gives; the part of a file about a job ends where the next period of years begins, so a
  skipped job lends it no numbers; a position must be written as the file does; a header line of a file holds no
  pay and no number but an age at L1. L1+ holds no link; L2/L3 hide an age or a birth date in any wording, each
  word of a name the human gave, an employer in any case form («Курсы Тестограда»); at L3 an hh course naming an
  employer is left out with a warning; a generalisation may not say what the job's text denies. A phone is kept
  apart from the years after it, «Адрес проживания:» is an address, «Telegram Ads» and «1 000 000 000 показов» are
  not contacts, «расчёт оклада 120 000 ₽» is not the candidate's salary; a word broken at a PDF line end is found;
  UTF-16 text files are read; half-made files of a stopped process go after an hour.
- `recruiter_shortlist` takes `format: pdf | docx`: the shortlist as a file in the same brand, released only
  without a candidate's contact (the marks ✅/❌ print as ✓/✗: the bundled font has no emoji).

### The etalon: the screening measured against the recruiter's own decisions

- `recruiter etalon sample | run | report`: a sample of the responses a recruiter moved on (call, consider,
  interview, offer, hired) and of those refused by the employer is scored by the same fit check the tools use,
  under the vacancy's saved criteria card and one fixed model behind any OpenAI-compatible API (temperature 0).
- `sample` asks the model nothing: it writes the sample (response → resume → class; the same funnel and seed give
  the same sample, at most N per class, the whole funnel read page by page), the card version and digest, the
  model, the cut score and the thresholds into `manifest.json` first, with an id of its own; `run` scores every
  response under that card version whatever is saved meanwhile, and refuses another employer account; results
  of another sample are never read. A response listed both as invited and as rejected is left out. `--history`
  reads hh's history of every rejected response of the funnel before sampling (paid API access) and counts a
  refusal after a call as invited.
- The plugin «drops» a response on a knock-out, or on a confident score below the cut score; a score that needs
  a human look is not a drop, a response without a score is shown apart. Rates (recall on the invited, the
  rejected dropped, knock-outs among the invited) carry a 95 % Wilson interval; a second view over the whole
  sample counts every response without a confident outcome against the plugin, and a pass on the scored part only is a
  separate verdict; an unfinished run has none. Other cut scores are shown for reference and change no verdict.
- `run` writes one line per response and goes on where it stopped (an hh limit, a network or a model failure
  stops it with nothing marked; a line cut off mid-write is scored again); one run per folder at a time; the
  vacancy's working scores and matrix stay untouched. The model is asked over an OpenAI-compatible API without
  following redirects, and its errors show the status and the provider's error code only — never the body,
  which may echo the resume. The report holds counts and rates only. Run folders older than 180 days are deleted.

### Scoring responses, the matrix and the shortlist

- A fit made for an hh response (`negotiation_id`) takes the resume and the vacancy from the response, never from
  ids the model passes, and its score is kept locally under the employer account and the card version (SQLite
  schema 4): the statuses of the criteria, the model's explanations, verdict and interview questions, without
  quotes from the resume; the name, response date, experience and age as hh shows them, for sorting. Rows older
  than 180 days are deleted.
- «Not yet scored» means no score under the card's latest version: a second pass asks the model nothing again;
  after the card changes every response waits again. The whole hh list is read, page by page; a response listed
  on two pages counts once.
- A response whose resume hh no longer gives (403/404), or that the model twice failed to answer, is kept as
  failed and skipped until a retry is asked. An hh limit (429) stops a pass without marking anyone.
- MCP: `recruiter_score_queue`; `recruiter_fit_prepare` takes `negotiation_id`; `recruiter_submit` keeps the
  score (now a local write: `readOnlyHint` false). Hermes: `recruiter_score_responses` (3 per call by default, up
  to 5; no new candidate after 15 minutes, as the gateway ends a turn after 30 minutes without activity);
  `recruiter_fit` takes `negotiation_id`.
- Both: `recruiter_matrix` (candidates × criteria of one card version; by score with the unscored after and
  knock-outs last, by response date, experience or age; age shown only when sorting by it; failed responses and
  those scored only under an older card listed apart) and `recruiter_shortlist` (Markdown: the chosen responses
  or the top by score without knock-outs; criteria with explanations, verdict, interview questions; no contacts,
  no age). A branded PDF/DOCX comes with the resume renderer of v0.2.

### Candidate assessment in the MCP server and the Hermes plugin

- MCP: `recruiter_card` and `recruiter_card_save` (the card as you set it, whole or by edits, every change a
  version); `recruiter_card_prepare`, `recruiter_fit_prepare`, `recruiter_pair_prepare`,
  `recruiter_summary_prepare` give the client's model a task, and one `recruiter_submit` checks the answer. The
  task is kept under the hh employer account without any resume text, so `recruiter_submit` reads the resume and
  the vacancy from hh again: a task of another account is unknown, a resume changed on hh makes the task stale.
  A refusal says what to fix and to submit again.
- Hermes: `recruiter_card`, `recruiter_card_save`, `recruiter_card_draft`, `recruiter_fit`, `recruiter_compare`,
  `recruiter_summary`. The model is the plugin's own auxiliary task `recruiter_assess` (`ctx.llm`; the profile's
  main model until the person picks another one; 240 s per answer); an answer refused for its content goes back
  once with the reasons, then the tool reports them. The provider's error text is not passed on.
- A vacancy of hh (`GET /vacancies/{id}`) is the source of a card draft: its HTML description as plain lines;
  the contacts, the address and the age restriction of the vacancy are left out.

### Candidate assessment core

- Criteria cards per vacancy: knock-out, required, preferred and red-flag criteria with relative weights, free
  instructions, role templates (sales manager, head of sales, logistics); every save is a new version; a model may
  draft a card from the vacancy text, the user edits it. A knock-out names its professional basis (location, work
  permit, licence, experience, education, language, schedule, salary); one without it ("other") is never applied
  by the code alone.
- Age (also as a range: "до 35 лет", "от 25 до 40"), gender, photo and appearance, marital status and children,
  citizenship, nationality, race and religion are refused everywhere by one check: in a card, in a model's draft of
  a card, in the themes of a comparison and in whatever the model writes back. The permission to work is a
  criterion.
- Fit to the card: the model gives a status, an explanation and verbatim quotes per criterion; the code checks
  that the answer is for this task (card version, resume id and snapshot, the exact set of criteria, before
  anything is clipped), looks every quote up in the resume and computes the score, the coverage and the
  knock-outs itself. A claim counts only when every quote is found, otherwise a human looks. "Not mentioned" is a
  status of its own, outside the coverage: with less than half of the weight mentioned there is no score and the
  candidate goes to a human. A knock-out fires only on explicit evidence: quotes found, in one place of the
  resume, speaking of the criterion.
- Candidate against candidate: a neutral side-by-side table of two resumes; any number, a winner field, wording
  that names a winner or a repeated theme is refused.
- Candidate summary: every fact names one job or section of the resume, and its company, period, quotes and
  numbers must all be found there; a fact glued from two jobs is removed; a risk needs a quote found; in a plain
  text resume a fact's company, period and figures must stand in one quote, otherwise it is shown as "to check".
  The match with a vacancy comes only from the fit result of the same resume and card version.
- Quote grounding (`recruiter.core.grounding`) tolerant to formatting, never to invented words or cut numbers
  (also "30" inside "0,30" or "000" of "120 000").

### Hermes plugin

- The recruiter tools as a Hermes plugin (`plugin.yaml` manifest v2 and `__init__.py` at the repo root, code in
  `recruiter.hermes`): the same reads and draft → confirm pairs as the MCP server.
- Sign-in to hh through Hermes only: the `oauth:` entry `hh` (`hermes auth add hermes-recruiter:hh`, redirect
  `http://127.0.0.1:18765/callback`, `refresh_margin_seconds: 0`), requests through `credentialed_provider_request`,
  settings through `agent.secret_scope.get_secret`. The plugin has no token file and never refreshes a token.
- Confirmation through Hermes's approval: the `pre_tool_call` hook sends `*_confirm` to the human-approval gate
  with a preview of the stored draft, a rule key unique to each call; `post_approval_response` records the
  answer; the tool acts only on that evidence, once. YOLO, approvals off, unattended runs and calls that skip
  the hook change nothing on hh.
- The evidence belongs to the call it was given for (`tool_call_id`, which Hermes hands to the approval hooks and
  binds for the handler); with no call id nothing is approved. One open approval question per chat: a second
  confirmation is refused until the first is answered, so `/approve all` cannot approve two writes at once.
- A confirmation goes to the person only when Hermes will show the whole preview where they answer: Telegram keeps
  500 UTF-16 units of HTML-escaped text, Discord 300, Slack 500, the local approval panel 10 rows; other platforms
  get no writes. A longer text is refused before anyone is asked, and its draft says so.
- Access: `allowed_user_ids` (`"<platform>:<id>"`) and `dm_only` in messaging platforms, `allow_local_sessions`
  for CLI, TUI, Desktop and ACP; never in cron, kanban or one-shot runs. Drafts and confirmations only in a
  direct chat (or locally), whatever `dm_only` says: in a group another member could answer the approval.
- `recruiter_doctor` warns when this Hermes has no `refresh_margin_seconds` (the hh sign-in may be dropped about
  every 14 days; NousResearch/hermes-agent#164074).
- Setup guide `docs/setup/hermes.md` (Russian); tests on a fake Hermes.

### Confirmation in Telegram (plan step v0.1.2)

- MCP clients without an enabled form elicitation can confirm writes through the owner's own Telegram bot
  (`RECRUITER_TELEGRAM_BOT_TOKEN`, `RECRUITER_TELEGRAM_CHAT_ID`; `docs/setup/telegram-confirm.md`). The server
  sends the preview with ✅/❌ to the owner's private chat and acts only on a press it fetched itself
  (`getUpdates`): from the owner, in that chat, on that message, carrying the one-time id of the confirmation and
  the start of the draft digest, first answer only, before the draft expires.
- Channel order: form elicitation of an enabled client → Telegram → read-only; a decline, cancel or timeout ends
  the attempt in the channel that was asked.
- One reader per bot: the bot is polled only while a confirmation waits, under an inter-process lock; while it is
  held, another confirmation that needs the bot is refused at once. A 409 from Telegram stops the attempt.
- `doctor` reports the Telegram setup; the preview text no longer carries the form's instruction (the form adds it).
- A press counts only while the message still shows the text and buttons it was sent with: whoever has the bot
  token can edit the bot's messages. The bot lock is one per OS user (`~/.recruiter/locks`), not per
  `RECRUITER_HOME`, so two data folders sharing a bot do not both read it.

### What the human approves is what is sent (review of the merged code)

- A draft's digest seals everything it is: the payload, the preview the human is shown (candidate, vacancy,
  stages), the session, the hh employer and manager, the time. `Gate.check` refuses a row that no longer matches
  its digest (`corrupt`) and returns the stored, checked draft; the preview and the write are built from it, the
  values of the call are only compared with it.
- A draft remembers the hh manager who made it (`/me`): another manager of the same employer gets `other_manager`,
  before the human is asked and again after the answer. State schema 3 (`drafts.manager`); drafts of schema 2 are
  refused, not sent.

### The core package, hh.ru and the MCP server (v0.1)

- Read tools: active vacancies, response collections, responses, one response with its allowed actions,
  resume, resume PDF, dictionaries.
- Draft → confirm for a message to a candidate (hh chats, idempotency key derived from the draft; a 409 on a
  repeated key counts as sent) and for a change of stage (the action URL hh lists for the response; refused
  when the response moved since the draft, not repeated when it is already applied). Confirmations are refused
  when unknown, expired (10 minutes), from another session, used or different from the draft.
- In MCP the server asks the human through the client (form elicitation, both protocol revisions) and acts only
  on "accept" with the box ticked; writing is enabled per client (`RECRUITER_MCP_CONFIRM_CLIENTS`), otherwise
  the server is read-only.
- OAuth sign-in (`auth url|exchange|check`), refresh of an expired access token under an inter-process
  lock that a cancelled call cannot abandon half-way, retried atomic writes of the token file on Windows, no
  redirects for requests that carry the token, access watch (`watch`), `doctor`.
- MCP server over stdio (`hermes-recruiter mcp`): `readOnlyHint` on reads and drafts, `destructiveHint` on
  confirmations; refusals reach the model with hh's error codes.
- Vacancy drafts and publication on hh are off.
- Setup guide (`docs/setup/hh.md`, Russian) and the `recruiter-setup` agent skill (`skills install`).
