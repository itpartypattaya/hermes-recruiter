"""A made-up resume in which every personal field holds a value of its own, so a leak names its source.

`resume()` is the full resume of GET /resumes/{id} (tests/fixtures/hh/resume_full.json) with every personal field
filled as hh's specification shapes it. PERSONAL is what is in those fields; CONTACTS — what the candidate typed into
free text (a phone in «О себе», an e-mail in a job description, a referee with a phone…). `leaks(text)` names the
values found in a text, whatever the keys around them are. Nothing here belongs to a real person.
"""
from __future__ import annotations

import copy
import json
import re

from tests._fakehh import R1, fixture

NAME = {"first name": "Светозар", "last name": "Канарейкин", "middle name": "Мирославович"}
AGE = {"age": "57"}
PERSONAL = {
    **NAME, **AGE,
    "birth date": "1969-07-23",
    "gender": "Пол-Канарейка",
    "gender id": "canary_gender",
    "citizenship": "Гражданландия",
    "citizenship id": "canary_citizenship",
    "phone": "+7 (000) 000-00-31",
    "phone comment": "звонить после обеда канарейке",
    "e-mail": "canary.mail@example.com",
    "messenger": "canary_nick_77",
    "photo": "https://img.example.com/canary-photo.jpg",
    "site": "https://canary-site.example.com/me",
    "portfolio": "https://img.example.com/canary-portfolio.jpg",
    "portfolio text": "Канарейка на фоне работ",
    "referee": "Рекомендат Поручителев",
    "referee position": "начальник поручителей",
    "referee organization": "ООО «Поручитель-Пример»",
    "referee contact": "+7 (000) 000-00-32",
    "certificate owner": "Канарейкин С. М.",
    "certificate link": "https://cert.example.com/canary",
    "metro": "Станция Канареечная",
    "owner": "canaryowner1",
    "owner comments": "https://api.hh.ru/applicant_comments/canary",
}
CONTACTS = {
    "phone in the about text": "+7 (000) 000-00-41",
    "messenger in the about text": "canary_about_9",
    "e-mail in a job": "canary.job@example.com",
    "link in a job": "https://www.vk.com/canary_job",
    "referee phone in the about text": "+7 (000) 000-00-42",
    "referee e-mail in the about text": "referee.canary@example.com",
    "phone in the title": "+7 (000) 000-00-43",
    "e-mail in a skill": "canary.skill@example.com",
    "phone in a company": "+7 (000) 000-00-44",
    "e-mail in a position": "canary.position@example.com",
    "link in the education": "https://t.me/canary_edu",
}
# What the job needs, and must stay readable after the cleaning.
WORK = ("Менеджер по продажам", "Новосибирск", "90000", "Гибрид", "ООО «Рестософт-Пример»", "2019-02",
        "B2B-продажи ПО для ресторанов, план 4 млн ₽ в месяц", "Южный университет примеров", "Холодные звонки",
        "Чувашский", "готов к переезду", "Продаю кассовое ПО ресторанам")


def resume(resume_id: str = R1) -> dict:
    r = copy.deepcopy(fixture("resume_full.json"))
    p, c = PERSONAL, CONTACTS
    r.update({
        "id": resume_id,
        "first_name": p["first name"], "last_name": p["last name"], "middle_name": p["middle name"],
        "age": int(p["age"]), "birth_date": p["birth date"],
        "gender": {"id": p["gender id"], "name": p["gender"]},
        "citizenship": [{"id": p["citizenship id"], "name": p["citizenship"], "url": "https://api.hh.ru/areas/113"}],
        "contact": [
            {"comment": p["phone comment"], "contact_value": p["phone"], "kind": "phone", "preferred": False,
             "type": {"id": "cell", "name": "Мобильный телефон"}, "verified": False},
            {"contact_value": p["e-mail"], "kind": "email", "preferred": True,
             "type": {"id": "email", "name": "Эл. почта"}}],
        "photo": {"id": "1", "small": p["photo"], "medium": p["photo"], "40": p["photo"]},
        "site": [{"type": {"id": "personal", "name": "Другой сайт"}, "url": p["site"]},
                 {"type": {"id": "skype", "name": "Skype"}, "url": p["messenger"]}],
        "portfolio": [{"small": p["portfolio"], "medium": p["portfolio"], "description": p["portfolio text"]}],
        "recommendation": [{"id": "1", "name": p["referee"], "position": p["referee position"],
                            "organization": p["referee organization"], "contact": p["referee contact"]}],
        "certificate": [{"title": "Сертификат", "achieved_at": "2020-01-01", "type": "custom",
                         "owner": p["certificate owner"], "url": p["certificate link"]}],
        "metro": {"id": "1.1", "name": p["metro"], "lat": 55.0, "lng": 82.9, "order": 1},
        "owner": {"id": p["owner"], "comments": {"url": p["owner comments"], "counters": {"total": 1}}},
    })
    job = r["experience"][0]
    job["description"] += f" Писать: {c['e-mail in a job']}. Страница: {c['link in a job']}."
    job["company"] += f" {c['phone in a company']}"
    job["position"] += f", {c['e-mail in a position']}"
    r["title"] += f", тел. {c['phone in the title']}"
    r["skill_set"].append(f"Пишите {c['e-mail in a skill']}")
    r["education"]["primary"][0]["result"] += f" {c['link in the education']}"
    r["skills"] += (f"\nМой телефон {c['phone in the about text']}, Telegram: {c['messenger in the about text']}."
                    f"\nРекомендации даст бывший руководитель: {c['referee phone in the about text']}, "
                    f"{c['referee e-mail in the about text']}.")
    return r


def preview(r: dict, listed: dict) -> dict:
    """The resume preview of a response, with the same values: what hh puts into a list of responses."""
    keep = ("first_name", "last_name", "middle_name", "age", "gender", "citizenship", "photo", "title", "skill_set",
            "education", "owner", "certificate", "id", "alternate_url")
    job = {k: v for k, v in r["experience"][0].items() if k != "description"}
    return {**listed, **{k: copy.deepcopy(r[k]) for k in keep}, "experience": [job]}


def leaks(text, values: dict[str, str] = {**PERSONAL, **CONTACTS}) -> list[str]:
    """The names of the values a text holds. A phone is found in any spelling (spaces, brackets, dashes or none), a
    bare number only as a whole number: «57» inside an id is not an age. Capitals count: the surname «Примеров» of
    resume_full.json is not the «Южный университет примеров» of its education."""
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    text = text.replace("\\/", "/")
    found = []
    for name, value in values.items():
        value = str(value)
        if value.startswith("+"):
            pattern = r"[\s()\-]*".join(re.sub(r"\D", "", value)[1:])
        elif value.isdigit():
            pattern = rf"(?<![\w-]){value}(?![\w-])"
        else:
            pattern = re.escape(value)
        if re.search(pattern, text):
            found.append(name)
    return found
