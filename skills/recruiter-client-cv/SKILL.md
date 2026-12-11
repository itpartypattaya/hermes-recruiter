---
name: recruiter-client-cv
description: Make a client version of a candidate's resume (for a client of a recruiting agency) as a PDF or DOCX with hermes-recruiter — a clean copy without contacts (L0), a client version without contacts and salary (L1), a blind one (L2) or a blind one with employers generalised (L3), from an hh.ru resume or a PDF/DOCX/TXT file. Use when the user asks for a client version, a blind or anonymised resume, to «упаковать кандидата», «клиентская версия резюме», «слепое резюме», «убери контакты из резюме», or to send a candidate to a client.
---

# Client version of a resume

The user is a recruiter. The program checks what you write; your job is to pick the right level, ask the human
what only they know, and hand over the file.

## Pick the level

| The user says | Level | Tool |
|---|---|---|
| «убери контакты/фото», «только очистить», «не переписывай» | L0 | `recruiter_cv_clean` — no model |
| «клиентская версия», «для заказчика» (default) | L1 | `recruiter_cv_prepare` → `recruiter_cv_submit` / `recruiter_client_cv` |
| «слепое», «без имени», «анонимно» | L2 | same, `level: "L2"` |
| «без названий компаний», «глубоко скрыть» | L3 | same, `level: "L3"` |

Ask only when the request does not say. Never call L1–L3 «обезличивание»: a person can often be recognised;
it is hiding data, not anonymisation under Russian law 152-FZ.

## Source

- An hh response or resume: pass `resume_id`. The program takes the header, positions, periods, companies and
  education from hh itself. It opens the full resume: one the manager has not opened yet spends a view of the
  employer's daily resume-view limit on hh.
- A file the user attached: pass its `path` (PDF with text, DOCX, TXT). The server reads files only from
  `RECRUITER_HOME/inbox`, the folders the user listed in `RECRUITER_CV_DIRS` and, in Hermes, the documents sent in
  the chat; a refusal names them — ask the user to put the file there, do not copy files around yourself. A scan
  without text is refused — ask for a text version. No hh connection is needed for a file.
- For a file at **L2/L3**, ask the human what to hide — the candidate's name and, at L3, every employer — and
  pass the words exactly as the file writes them in `hide`. Do not guess them yourself; the program refuses a
  word that is not in the file.
- A vacancy to put the accents for: `vacancy_id` (hh). The program never lets you add facts for it.

## Writing (MCP: you answer the prepared task)

- Answer with the JSON the prompt asks for and nothing else; copy the `task_id`.
- Only wording: a profile paragraph, 6–12 competencies, bullet points per place of work. No new facts.
- For a file, write each position, company and period exactly as the file does; a period needs its years.
- A number goes only with its own unit and only from the same place of work: «12 человек» is not «12 %».
- No contacts, links or salary; at L2/L3 no name or age; at L3 no employer names — `generalized` describes each
  employer by words of that job's text only («дистрибьютор кухонного оборудования»; not «крупный», not «федеральный»
  unless the text says so).
- A refusal lists what to fix: fix exactly that and submit the whole JSON again.

## Handing over

- Give the human the file the tool returns (in Hermes, the line `MEDIA:<file>` in your reply sends it).
- Say the level and any warnings in one line. Ask them to read the file before it goes to the client: the
  program checks numbers, contacts and names, not whether the wording is fair to the candidate.
- One file per request; do not offer extra formats unless asked.
