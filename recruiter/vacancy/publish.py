"""Vacancy drafts in the hh account and their publication: what is sent, what the human is shown, what blocks it.

No network here; recruiter.vacancy.service runs the requests. Two writes, each a draft → confirm pair
(recruiter.core.confirm):
- SAVE: a vacancy, checked by recruiter.vacancy.check, saved as a draft in the employer's hh account (a new one, or
  the same hh draft again). Candidates do not see it, but it is a write to the account. A package of the employer
  (`employer_service_id`) goes only with the publication type it belongs to: hh ignores it otherwise.
- PUBLISH: the paid publication of an hh draft by its id. The preview is made of what hh says now: the draft, the
  publication variant and package it will spend (their counts are the quota left; hh's API has no price), the
  duplicates hh finds. After the approval the same facts are read again and must be equal to the shown ones.

Not touched: a draft with a scheduled or an automatic publication (hh publishes those itself), one hh says is not
ready or lacks publications, one without a chosen package (hh would pick one itself), one with more than one region
or role (the quota shown would be for one of them only).
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import datetime, timedelta, timezone

from recruiter.boards.hh.oauth import code
from recruiter.vacancy.check import MARKUP, TAG

SAVE = "hh_vacancy_save"
PUBLISH = "hh_vacancy_publish"
CHECK = "hh_vacancy_publish_check"
KINDS = (SAVE, PUBLISH, CHECK)
TEXT_FIELDS = ("name", "description", "area_id", "professional_role_id", "experience_id", "employment_form_id")
LIST_FIELDS = ("key_skills", "work_format_ids")
SINCE_SLACK_S = 600          # hh's clock and ours: a vacancy created this long before the attempt still counts
MSK = timezone(timedelta(hours=3))
# what the human saw of a publication and what is read again after the approval (the account is compared apart)
MODES = {"MONTH": "за месяц", "HOUR": "за час", "SHIFT": "за смену", "SERVICE": "за услугу", "FLY_IN_FLY_OUT": "за вахту"}
FACTS = ("name", "areas", "roles", "salary", "variant", "types", "available", "package", "package_count",
         "package_expires", "spend", "duplicates", "duplicate_ids", "assignee", "assigned", "draft_digest", "evidence")


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def normalize(fields: dict) -> dict:
    """A vacancy as it is kept in a draft: the known fields only, strings stripped, empty ones left out. The fields
    are checked first (recruiter.vacancy.check)."""
    out: dict = {}
    for key in TEXT_FIELDS:
        value = str(fields.get(key) or "").strip()
        if value:
            out[key] = value
    for key in LIST_FIELDS:
        items = [str(x).strip() for x in fields.get(key) or [] if str(x).strip()]
        if items:
            out[key] = items
    salary = fields.get("salary")
    if isinstance(salary, dict) and salary:
        out["salary"] = {k: salary[k] for k in ("from", "to", "currency", "gross") if salary.get(k) is not None}
    return out


def save_payload(fields: dict, hh_draft_id, employer_service_id) -> dict:
    """What a save confirmation repeats: the vacancy, the hh draft to change ("" — a new one), the package."""
    return {"hh_draft_id": str(hh_draft_id or ""), "fields": normalize(fields if isinstance(fields, dict) else {}),
            "employer_service_id": str(employer_service_id or "")}


def description_html(text: str) -> str:
    """hh's HTML as given; plain text becomes paragraphs (an empty line between them) with line breaks."""
    if TAG.search(text):
        return text
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    return "".join("<p>" + html.escape(p, quote=False).replace("\n", "<br />") + "</p>" for p in paragraphs)


def plain(description: str) -> str:
    """The description as the human reads it: paragraphs and list items on their own lines, no markup."""
    if not TAG.search(description):
        return description.strip()
    text = re.sub(r"<\s*li[^>]*>", "\n• ", description, flags=re.I)
    text = re.sub(r"<\s*br\s*/?\s*>|</\s*(p|li|ul|ol)\s*>", "\n", text, flags=re.I)
    text = html.unescape(MARKUP.sub("", text))
    return re.sub(r"\n\s*\n+", "\n", "\n".join(line.strip() for line in text.split("\n"))).strip()


def body_of(fields: dict, employer_service_id: str = "", property_types=(), change: bool = False) -> dict:
    """The hh draft (`VacancyDraftVacancyDraftCreate`) for a checked, normalized vacancy. hh merges a change (PUT)
    into the draft (seen live 05.12): there the lists go even when empty, so what the human removed goes too."""
    body: dict = {"name": fields["name"], "description": description_html(fields["description"]),
                  "areas": [{"id": fields["area_id"]}], "professional_roles": [{"id": fields["professional_role_id"]}]}
    salary = fields.get("salary")
    if salary:
        body["salary_range"] = {"from": salary.get("from"), "to": salary.get("to"),
                                "currency": salary.get("currency", "RUR"), "gross": salary["gross"],
                                "mode": {"id": "MONTH"}}
    if fields.get("key_skills") or change:
        body["key_skills"] = [{"name": s} for s in fields.get("key_skills") or []]
    if fields.get("experience_id"):
        body["experience"] = {"id": fields["experience_id"]}
    if fields.get("employment_form_id"):
        body["employment_form"] = {"id": fields["employment_form_id"]}
    if fields.get("work_format_ids") or change:
        body["work_format"] = [{"id": i} for i in fields.get("work_format_ids") or []]
    if employer_service_id:        # hh takes the package only together with the properties of its variant
        body["vacancy_properties"] = {"properties": [{"property_type": t} for t in property_types]}
        body["employer_service_id"] = employer_service_id
    return body


def money(value) -> str:
    return f"{int(value):,}".replace(",", " ")


def salary_text(salary: dict | None) -> str:
    """«90 000–140 000 RUR за месяц, до вычета»: short, for the approval screens."""
    if not salary or (salary.get("from") is None and salary.get("to") is None):
        return "не указана"
    low, high = salary.get("from"), salary.get("to")
    amount = (f"{money(low)}–{money(high)}" if low is not None and high is not None
              else f"от {money(low)}" if low is not None else f"до {money(high)}")
    mode = (salary.get("mode") or {}).get("id") or "MONTH"
    tax = {True: ", до вычета", False: ", на руки"}.get(salary.get("gross"), "")
    return f"{amount} {salary.get('currency', 'RUR')} {MODES.get(mode, mode)}{tax}"


# ── where a package belongs ───────────────────────────────────────────────────

def types_of(required) -> list[str]:
    return sorted(str(p.get("property_type")) for p in required or [] if isinstance(p, dict))


def find_package(available: dict, package: str, types: list[str] | None = None) -> tuple[dict, dict] | str:
    """(variant, package) for a package hh offers as valid for the region and role it was asked about, or why not.
    hh may list one package under several publication types: `types` (a draft's) picks the one; without them (a
    new choice) such a package is refused as unclear rather than bound to the first type."""
    found = [(v, p) for v in available.get("publication_variants") or [] for p in v.get("suitable_packages") or []
             if str(p.get("employer_service_id") or "") == package]
    if not found:
        return (f"package {package} is not among the packages hh offers for this region and professional role; see "
                "hh_vacancy_publications")
    if types is not None:
        found = [(v, p) for v, p in found if types_of((v.get("vacancy_properties") or {}).get("required")) == types]
        if not found:
            return (f"the publication type of the draft ({', '.join(types)}) is not one of package {package}: save "
                    "the draft again with the package (hh_vacancy_save_draft)")
    elif len(found) > 1:
        titles = ", ".join(f"«{(v.get('appearance') or {}).get('title') or '?'}»" for v, _ in found)
        return (f"hh offers package {package} for several publication types ({titles}), so which one it would spend "
                "is unclear: choose the type and the package in the hh account")
    variant, p = found[0]
    if p.get("invalid") is not False:
        return (f"package {package} cannot be spent on this region and professional role (hh marks it invalid here); "
                "choose another with hh_vacancy_publications")
    return variant, p


def variant_view(variant: dict) -> dict:
    return {"title": (variant.get("appearance") or {}).get("title"),
            "description": (variant.get("appearance") or {}).get("description"),
            "property_types": types_of((variant.get("vacancy_properties") or {}).get("required")),
            "available_publications": variant.get("available_publications_count"),
            "packages": [{"employer_service_id": p.get("employer_service_id"), "count": p.get("count"),
                          "expires": p.get("expiration_time"), "usable_here": p.get("invalid") is False}
                         for p in variant.get("suitable_packages") or []]}


# ── what blocks a draft ───────────────────────────────────────────────────────

def untouchable(draft: dict, draft_id: str) -> list[str]:
    """A draft hh will publish by itself: it is neither changed nor published here."""
    meta = draft.get("meta_info") or {}
    out = []
    if meta.get("scheduled_at"):
        out.append(f"draft {draft_id} has a scheduled publication ({meta['scheduled_at']}): it is left as it is; "
                   "change or cancel the schedule in the hh account")
    if meta.get("auto_publication"):
        out.append(f"draft {draft_id} has an automatic publication (after a bill is paid): it is left as it is; "
                   "cancel it in the hh account first")
    return out


def blockers(draft: dict, draft_id: str) -> list[str]:
    """Why this draft is not published from here, in hh's own terms; [] when nothing blocks it."""
    meta = draft.get("meta_info") or {}
    out = untouchable(draft, draft_id)
    no_package = not draft.get("employer_service_id") or not (draft.get("vacancy_properties") or {}).get("properties")
    errors = [f"{code(e.get('value'))}: {code(e.get('reason') or 'wrong')}" for e in meta.get("validation_errors") or []
              if isinstance(e, dict)]
    filled = meta.get("completed_fields_percentage")
    short = isinstance(filled, (int, float)) and filled < 100
    # a complete draft without a publication type is «not ready» on hh too (live, 05.12): the package says why
    if not meta.get("publication_ready") and (errors or short or not no_package):
        out.append(f"hh says draft {draft_id} is not ready to publish"
                   + (f" ({'; '.join(errors)})" if errors else "") + (f", filled in {filled}%" if short else "")
                   + ": complete it in the hh account or save it again")
    if meta.get("insufficient_publications"):
        out.append("not enough publications on the account: " + _wanted(meta["insufficient_publications"]))
    if meta.get("insufficient_quotas"):
        out.append("a publication quota of the manager is exceeded: " + _wanted(meta["insufficient_quotas"]))
    for key, what in (("areas", "region"), ("professional_roles", "professional role")):
        if len(draft.get(key) or []) != 1:
            out.append(f"one {what} per publication in this version: the draft has {len(draft.get(key) or [])}")
    if no_package:
        out.append("the draft has no package chosen (employer_service_id), so hh would pick one itself: choose one "
                   "with hh_vacancy_publications and save the draft with it (hh_vacancy_save_draft)")
    return out


def _wanted(items) -> str:
    return ", ".join(f"«{(i.get('appearance') or {}).get('title') or '?'}» × {i.get('count', '?')}"
                     for i in items if isinstance(i, dict)) or "?"


def choose(available: dict, draft: dict) -> tuple[dict, dict] | str:
    """The variant and the package the draft will spend, as hh lists them for its region and role, or why not."""
    return find_package(available, str(draft.get("employer_service_id") or ""),
                        types_of((draft.get("vacancy_properties") or {}).get("properties")))


# ── what the human sees ───────────────────────────────────────────────────────

def signature(required) -> str:
    """A publication type with the parameters of its properties, comparable between hh's answers."""
    items = sorted((str(p.get("property_type")),
                    sorted((str(x.get("key")), str(x.get("value"))) for x in p.get("parameters") or []
                           if isinstance(x, dict)))
                   for p in required or [] if isinstance(p, dict))
    return canonical(items)


def spend_of(draft: dict, variant: dict):
    """How many publications of the variant hh says the draft needs: None when hh did not say; "ambiguous" when it
    lists the variant's type (with the same parameters) more than once."""
    mine = signature((variant.get("vacancy_properties") or {}).get("required"))
    found = [r for r in (draft.get("meta_info") or {}).get("required_publications") or [] if isinstance(r, dict)
             and signature((r.get("vacancy_properties") or {}).get("required")) == mine]
    if len(found) > 1:
        return "ambiguous"
    return found[0].get("count") if found else None


def short_of(found: dict) -> str | None:
    """Why the chosen package cannot pay for this publication, or None."""
    spend, left = found.get("spend"), found.get("package_count")
    if spend == "ambiguous":
        return (f"hh lists the publication type «{found['variant']}» more than once among what the draft needs, so how "
                "many publications it will spend is unclear: publish it in the hh account")
    need = spend if isinstance(spend, (int, float)) else 1
    if isinstance(left, (int, float)) and left < need:
        return (f"hh needs {need} publications of «{found['variant']}» and package {found['package']} has {left}: "
                "choose another package (hh_vacancy_publications) and save the draft with it")
    return None


def facts(account: dict, draft: dict, variant: dict, package: dict, duplicates: dict) -> dict:
    """Everything a publication preview shows, from hh's answers; equal facts mean nothing changed."""
    types = types_of((variant.get("vacancy_properties") or {}).get("required"))
    assigned = draft.get("assigned_manager") or {}
    assignee = str(assigned.get("id") or account["manager"])
    salary = draft.get("salary_range") or draft.get("salary") or {}       # `salary`: hh's older field
    return {"name": draft.get("name") or "", "areas": [a.get("name") or a.get("id") for a in draft.get("areas") or []],
            "roles": [r.get("name") or r.get("id") for r in draft.get("professional_roles") or []],
            "salary": salary_text(salary or None),
            "variant": (variant.get("appearance") or {}).get("title") or "", "types": types,
            "available": variant.get("available_publications_count"),
            "package": str(package.get("employer_service_id") or ""), "package_count": package.get("count"),
            "package_expires": package.get("expiration_time") or "", "spend": spend_of(draft, variant),
            "duplicates": duplicates.get("found") or 0,
            "duplicate_ids": [str(i) for i in (duplicates.get("items") or [])[:10]],
            "assignee": assignee,
            "assigned": (assigned.get("full_name") or assignee) if assignee != account["manager"] else "",
            "draft_digest": digest_of(draft)}


def digest_of(draft: dict) -> str:
    return hashlib.sha256(canonical(draft).encode("utf-8")).hexdigest()


def changed(shown: dict, now: dict) -> list[str]:
    return [k for k in FACTS if shown.get(k) != now.get(k)]


def text(draft) -> str:
    """What the human approves for a vacancy draft (core.confirm.Draft), in Russian."""
    if draft.kind == SAVE:
        return save_text(draft.payload, draft.preview, draft.digest)
    if draft.kind == CHECK:
        return check_text(draft.payload, draft.preview, draft.digest)
    return publish_text(draft.payload, draft.preview, draft.digest)


def check_text(payload: dict, preview: dict, digest: str) -> str:
    """A person's mark, after checking the hh account, that a publication with no clear answer went through."""
    ids, named = payload["vacancy_ids"], preview.get("named") or []
    which = (f", вакансии {', '.join(ids)}" if ids else
             f", вакансии {', '.join(named)} (их назвал hh)" if named else "")
    lines = [f"Отметить по вашей проверке в кабинете hh: черновик hh {payload['hh_draft_id']} «{preview.get('name')}» "
             f"опубликован{which}. Отсюда он больше не публикуется.",
             f"Аккаунт: {preview.get('employer_name')}, {preview.get('manager_name')}",
             f"Черновик {digest[:8]}."]
    return "\n".join(lines)


def save_text(payload: dict, preview: dict, digest: str) -> str:
    f = payload["fields"]
    lines = [preview["warning"]] if preview.get("warning") else []
    lines += ["Сохранить черновик вакансии в кабинете hh — кандидаты его не видят, публикация — отдельно.",
             f"Аккаунт: {preview.get('employer_name')}, {preview.get('manager_name')}",
             f"Изменить черновик hh {payload['hh_draft_id']}" if payload["hh_draft_id"] else "Новый черновик",
             f"«{f['name']}»; {preview.get('area')}; роль: {preview.get('role')}",
             f"Зарплата: {preview.get('salary') or salary_text(f.get('salary'))}"]
    change = bool(payload["hh_draft_id"])
    if payload["employer_service_id"]:
        lines.append(f"Тип публикации: «{preview.get('variant')}», пакет {payload['employer_service_id']}")
    if preview.get("experience"):
        lines.append(f"Опыт: {preview['experience']}")
    if preview.get("employment_form"):
        lines.append(f"Занятость: {preview['employment_form']}")
    if preview.get("work_format") or change:        # a change sends the lists even empty: what is left out goes
        lines.append("Формат работы: " + (", ".join(preview.get("work_format") or []) or "нет"))
    if f.get("key_skills") or change:
        lines.append("Навыки: " + (", ".join(f.get("key_skills") or []) or "нет"))
    if change:
        lines.append("Прочие поля черновика hh не меняются.")
    return "\n".join(lines) + f"\nОписание:\n{plain(f['description'])}\n\nЧерновик {digest[:8]}."


def publish_text(payload: dict, preview: dict, digest: str) -> str:
    """Short on purpose: Hermes shows about 10 lines of 56 characters locally and 500 characters in Telegram; the
    usual preview takes 8 lines, a retry two more."""
    expires = f", до {preview['package_expires'][:10]}" if preview.get("package_expires") else ""
    spend = (f"спишется {preview['spend']}" if isinstance(preview.get("spend"), (int, float))
             else "hh не сказал, сколько спишется,")
    lines = list(preview.get("warning") or [])           # a retry: two lines
    lines += ["Опубликовать на hh (платно, увидят кандидаты):",
              f"«{preview['name']}», {', '.join(preview['areas'])}",
              f"Зарплата: {preview.get('salary')}",
              f"Аккаунт: {preview.get('employer_name')}, {preview.get('manager_name')}",
              f"«{preview['variant']}» (доступно: {preview.get('available')}); {spend} из пакета {preview['package']} "
              f"(в нём {preview.get('package_count')}{expires})"]
    if preview.get("duplicates"):
        lines.append(f"Похожие на hh: {preview['duplicates']} ({', '.join(preview['duplicate_ids'])})")
    if preview.get("assigned"):
        lines.append(f"Перейдёт менеджеру: {preview['assigned']}")
    lines.append(f"Черновик hh {payload['hh_draft_id']}{'' if preview.get('duplicates') else ', дублей нет'}; "
                 f"{digest[:8]}.")
    return "\n".join(lines)


# ── an attempt with no clear answer ───────────────────────────────────────────

def when(epoch: float) -> str:
    # an ASCII format: before 3.12 Windows encodes it in the locale's code page, where «МСК» may not exist
    return datetime.fromtimestamp(epoch, MSK).strftime("%d.%m.%Y %H:%M") + " МСК"


def hh_time(value) -> float | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return None


def since(items, attempt_at: float) -> list[dict]:
    """Of the vacancies hh found by the draft's name, those created since the attempt (or whose time hh gave in
    another shape: they may be the one)."""
    out = []
    for v in items or []:
        if not isinstance(v, dict):
            continue
        at = hh_time(v.get("created_at"))
        if at is None or at >= attempt_at - SINCE_SLACK_S:
            out.append({"id": str(v.get("id")), "created_at": str(v.get("created_at") or "")})
    return out


def evidence_en(draft_id: str, ev: dict) -> list[str]:
    draft = {"present": f"The draft {draft_id} is still on hh (hh may keep a published draft: this proves nothing).",
             "gone": f"The draft {draft_id} is gone from hh (404): published, deleted, or out of this account's reach."
             }.get(ev["draft"], f"The draft {draft_id} could not be checked ({ev['draft']}).")
    if ev["vacancies"] is None:
        found = f"The active vacancies could not be checked ({ev.get('vacancies_error')})."
    elif ev["vacancies"]:
        found = ("Active vacancies of the managers with this name created since the attempt: "
                 + ", ".join(f"{v['id']} (created {v['created_at']})" for v in ev["vacancies"]) + ".")
    else:
        found = ("Active vacancies of the managers with this name created since the attempt: none found yet — this does "
                 "not prove it was not published: a new vacancy shows up only after hh's moderation.")
    if ev.get("more"):
        found += " Only the first pages were looked at."
    return [draft, found]


def evidence_ru(ev: dict) -> str:
    """One line of at most 56 characters (the local approval panel of Hermes); the ids go to the model."""
    draft = {"present": "черновик на месте", "gone": "черновика нет"}.get(ev["draft"], "черновик не проверен")
    if ev["vacancies"] is None:
        found = "вакансии не проверены"
    elif ev["vacancies"]:
        found = f"новых вакансий: {len(ev['vacancies'])}"
    else:
        found = "новых вакансий не видно"
    return f"Сейчас: {draft}; {found}."


def evidence_key(ev: dict) -> dict:
    """The evidence as compared before and after the approval: all of it, not the short line."""
    return {"draft": ev["draft"], "more": bool(ev.get("more")),
            "vacancies": None if ev["vacancies"] is None else sorted(v["id"] for v in ev["vacancies"])}


def unknown_refusal(draft_id: str, first_at: float, ev: dict, named: list[str] = ()) -> str:
    """first_at: when the first attempt with no clear answer was sent (a retry keeps it); named: vacancy ids hh gave
    in an answer that was not its documented yes."""
    said = f" hh named vacancies {', '.join(named)} in an answer that was not its documented 201." if named else ""
    return " ".join([f"The publication of draft {draft_id} is in an unknown state: it was first sent on "
                     f"{when(first_at)} and hh gave no clear answer, so the vacancy may have been published.{said}"]
                    + evidence_en(draft_id, ev)
                    + ["Nothing is published again until a person decides: ask them to look at the vacancies in the "
                       "hh account. Only if they say it was not published, make a new draft with retry_unknown=true; "
                       "its preview warns them that this may be a second paid vacancy."])


def sending_refusal(draft_id: str, sent_at: float, wait_s: int) -> str:
    return (f"The publication of draft {draft_id} was sent on {when(sent_at)} and its answer has not come yet: nothing "
            f"is sent meanwhile. Call hh_vacancy_publish_draft again after {when(sent_at + wait_s)} to see the outcome.")


def retry_wait_refusal(draft_id: str, unknown_at: float, wait_s: int) -> str:
    return (f"The attempt to publish draft {draft_id} got no clear answer on {when(unknown_at)}, and its request may "
            f"still be reaching hh: a retry is drafted only after {when(unknown_at + wait_s)}, so the evidence it shows "
            "is read after that request is over. Nothing was sent; call hh_vacancy_publish_draft with retry_unknown "
            "again then.")


def retry_warning(attempt_at: float, ev: dict) -> list[str]:
    return [f"ПОВТОР, возможна 2-я платная: попытка {datetime.fromtimestamp(attempt_at, MSK):%d.%m %H:%M} МСК",
            evidence_ru(ev)]
