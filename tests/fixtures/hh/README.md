# Synthetic hh.ru fixtures

Every person, company, contact and id here is invented. The structure follows the hh.ru OpenAPI
specification (`https://api.hh.ru/openapi/specification/public`, read on 2026-12-04): the fixtures were
built on the examples of the specification itself, with all personal data, free text and ids replaced,
and checked against the response schemas of the specification (required fields, types, enums).
`/me` is checked against its exact branch (`MeManagerProfile`, `MeApplicantProfile`): the `oneOf` of
that response in the specification matches more than one branch for any real answer.

Ids come from ranges that are easy to tell from live ones:

| What | Ids |
|---|---|
| employer | `900001`; `900002`, `900003` are past employers in a resume or a response's resume preview |
| vacancies | `900000101`, `900000102`, `900000199` |
| managers, users, resume owners | `600001`, `700001`, `800001`, `800002`, `900000198` |
| responses (negotiations) | `4000000001` … `4000000003` |
| vacancy drafts | `5000001`, `5000090` (fixtures), from `5000002` (made by the fake hh) |
| packages of services (`employer_service_id`) | `6000001`, `6000002` |
| vacancies published by the fake hh | from `9000301` |
| chats | `7001`, `7003` |
| resumes | `d0d0…a001` … `d0d0…a003` |

Phones are `+7 (000) 000-00-0X`, e-mails are on `example.com`.

| File | What it is |
|---|---|
| `me_employer.json`, `me_applicant.json` | `GET /me` of an employer manager and of an applicant |
| `vacancies_active.json` | `GET /employers/{id}/vacancies/active` |
| `negotiations_collections.json` | `GET /negotiations?vacancy_id=` |
| `negotiations_response.json` | `GET /negotiations/response?vacancy_id=`: a response with a chat, one without a chat, one with hidden names (archive older than 180 days) and `messaging_status: in_a_row_limit`. The resume preview is in the list's shape (`NegotiationsObjectsEmployerTopicResume`, read on 2026-12-12: its jobs have no description): `4000000001` has two jobs, skills, employment form and work format, a photo, citizenship and hh's `relevant_experience`; `4000000002` is already viewed by the manager, names no salary and has a `test_result` |
| `negotiation_<id>.json` | `GET /negotiations/{id}`; `4000000001` has an `offer` action whose `message` argument is required |
| `resume_full.json`, `resume_hidden_names.json` | `GET /resumes/{id}`: full view with contacts; names hidden. `resume_full.json` also has `work_format` and `employment_form` (in the spec's `ResumeResumeViewResponse` schema, absent from its example; filled on live resumes in December 2026), with ids from the spec's `resume_work_format` / `resume_employment_form` dictionaries |
| `vacancy_900000101.json` | `GET /vacancies/{id}` as the manager sees it (`VacanciesVacancyForManager`, built on the spec's own example on 2026-12-05): description as HTML with entities, a `<br />` inside a list item and nested markup, contacts, an address and an age restriction that must not reach the model |
| `vacancy_draft_5000001.json` | `GET /vacancies/drafts/{id}` (`VacancyDraftVacancyDraftFull`, built on the spec's own example on 2026-12-05): ready to publish, a package `6000001` of the «Стандарт» type chosen, no schedule, one region and one role |
| `vacancy_draft_5000090.json` | `GET /vacancies/drafts/{id}` of a draft saved without a package, in the shape a live hh returned on 2026-12-05: the same keys in the same order, types and the `meta_info` as observed (`publication_ready: false` at 100 % filled, empty lists, no `vacancy_properties` nor `employer_service_id`, `assigned_manager: null`); the ids, the time and the other values are made up. Keys after `meta_info` were not captured |
| `area_4.json` | `GET /areas/{id}` (`DictionariesAreaItem`, the spec's example shape): a city without children |
| `dictionaries.json` | `GET /dictionaries`, only the three lists a vacancy draft uses: `experience`, `employment_form`, `work_format` (the ids a live hh listed on 2026-12-05; names partly made up) |
| `professional_roles.json` | `GET /professional_roles` (`ProfessionalRolesCatalog`): two categories, three roles |
| `available_publications.json` | `GET /employers/{id}/services/available_publications` (`ServicesVacancyAvailablePublication`): «Стандарт» with 9 left — package `6000001` (7, usable) and `6000002` (2, `invalid: true`) — and «Стандарт плюс» with none |
| `errors/*.json` | `{"status": …, "body": …}`: expired and revoked token, deactivated refresh, deleted resume (404), view limit (429), captcha, `in_a_row_limit`, chat refusals |
