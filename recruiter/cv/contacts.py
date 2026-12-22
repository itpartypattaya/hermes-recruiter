"""Contacts in a resume text: find them, so a client version that still holds one is never released.

Ported from the contact scan of the author's earlier project. Patterns find e-mails, phones, messenger handles,
links and a labelled postal address; a number that reads as a KPI («100 звонков», «30 %», «1 500 000 руб.») or a
period («2019-2023») is not a phone. `personal()` keeps what is a contact of the candidate wherever it stands:
e-mails, phones, messengers, handles, a labelled address and links to social networks and job boards; a plain
company website in a job description is not one. The brand's own contacts (the agency in the header) are
allowed by value.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

MARKER = "[контакт удалён]"


@dataclass(frozen=True, slots=True)
class Contact:
    kind: str
    start: int
    end: int
    value: str


EMAIL = re.compile(r"(?<![\w.+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,63}(?![\w-]|\.\w)", re.IGNORECASE)
URL = re.compile(r"(?<![\w@])(?:https?://|www\.)[^\s<>{}\[\]\"']+|"
                 r"(?<![\w@])(?:t\.me|tg\.me|wa\.me|hh\.ru|linkedin\.com|vk\.com|ok\.ru|behance\.net)/[^\s<>{}\[\]\"']+|"
                 r"(?<![\w@./-])(?!(?:asp|ado|vb)\.net/|(?:socket|draw)\.io/)[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.(?!(?:js|ts|tsx|jsx|py|cs|go|rb|php|"
                 r"sql|css|html|xml|json|yaml|yml|md)/)[a-z]{2,12}/[^\s<>{}\[\]\"']*", re.IGNORECASE)
SPACES = " \t    "                    # a phone may be spaced with narrow no-break spaces too
DASHES = r"\-\u2013\u2014\u2212"        # ASCII hyphen, en-dash, em-dash, minus
PHONE = re.compile(r"(?<!\w)(?:\+?\d[\d" + SPACES + r"()." + DASHES + r"]{7,}\d)(?!\w)")       # within one line
HANDLE = re.compile(r"(?<![\w@])@[A-Za-zА-Яа-яЁё0-9_][A-Za-zА-Яа-яЁё0-9_.-]{2,31}(?![\w@])")
# a messenger with a separator («Telegram: ivan», «Skype — ivan.petrov»), or with a handle-like word after it
# («Telegram test_user», «WhatsApp ivan2024»); «Telegram Ads» is a product, not a contact
MESSENGER_NAMES = (r"(?:telegram|телеграмм?|тг|tg|whatsapp|вотсапп?|ватсапп?|viber|вайбер|"
                   r"мессенджер[ \t]+max|max(?=[ \t]*(?:[:\u2013\u2014-]|\bis\b)[ \t]*(?:@|https?://|max\.ru/|"
                   r"\+?\d[\d" + SPACES + r"()." + DASHES + r"]{7,}\d))|"
                   r"setka|скайп|skype)")
MESSENGER = re.compile(r"(?im)(?<!\w)" + MESSENGER_NAMES
                       + r"(?:[ \t]*(?:[:\u2013\u2014-]|\bis\b)[ \t]*(?:"
                       + r"(?:https?://|www\.)[^\s<>{}\[\]\"']+|"
                       + r"(?:t\.me|tg\.me|wa\.me|vk\.com|ok\.ru|telegram\.me|max\.ru)/[^\s<>{}\[\]\"']+|"
                       # a phone before a handle: of «WhatsApp: 000 000-00-34» a handle would take «000» alone
                       + r"\+?\d[\d" + SPACES + r"()." + DASHES + r"]{7,}\d|"
                       # a Russian word after the name («ТГ-канал», «WhatsApp - рассылки», «Telegram — реклама») is work
                       # experience; a handle is Latin, so «Telegram-samplehandle» stays a contact
                       + r"(?:@|(?=[A-Za-z0-9_]))[A-Za-zА-Яа-яЁё0-9_][A-Za-zА-Яа-яЁё0-9_.-]{2,31})|"
                       + r"[ \t]+@?(?=[A-Za-z0-9_.]*[_0-9])[A-Za-z][A-Za-z0-9_.]{3,31}(?![\w@]))")
ADDRESS = re.compile(r"(?im)^[ \t]*(?:(?:почтовый[ \t]+)?адрес(?:[ \t]+\w+){0,2}|место[ \t]+(?:проживания|жительства)|"
                     r"прописка|проживаю)[ \t]*:[ \t]*[^\r\n]{5,160}$")
THOUSANDS = re.compile(r"\d{1,3}(?:[  ]\d{3})+")      # 1 000 000 000 — an amount, grouped by thousands
# «2015-2020» in a run of digits is years («1С 8.3 (2015-2020)»), «10 000 - 12 000» a range of amounts: not a phone
# …and so are months: «01.2018 – 05.2024», «2018-01 — 2024-05»
YEAR = r"(?:(?:0?[1-9]|1[0-2])\.)?(?:19|20)\d{2}"
YEAR_FIRST = r"(?:19|20)\d{2}[.-](?:0[1-9]|1[0-2])"           # «8 2018-05-2024» without spaces stays a phone
_Y, _MY = r"(?:19|20)\d{2}", r"(?:0?[1-9]|1[0-2])\.(?:19|20)\d{2}"
_DASH, _WIDE = "[" + SPACES + "]*[" + DASHES + "][" + SPACES + "]*", "[" + SPACES + "]+[" + DASHES + "][" + SPACES + "]+"
YEARS = re.compile(r"(?<!\d)(?:" + "|".join((_Y + _DASH + _Y, _MY + _DASH + _MY, YEAR + _WIDE + YEAR,
                                             YEAR_FIRST + _WIDE + YEAR_FIRST)) + r")(?!\d)")
AMOUNT = r"[1-9]\d{0,2}(?:[" + SPACES + r"]\d{3})*[" + SPACES + "]000"
AMOUNTS = re.compile(AMOUNT + "[" + SPACES + "]*[" + DASHES + "][" + SPACES + "]*" + AMOUNT)
SOCIAL = re.compile(r"(?i)(?:^|[^\w.])(?:[\w-]+\.)*(?:t\.me|tg\.me|wa\.me|linkedin\.com|vk\.com|ok\.ru|hh\.ru|telegram\.me|"
                    r"instagram\.com|facebook\.com|fb\.com|headhunter\.ru|superjob\.ru|avito\.ru|max\.ru|"
                    r"github\.com|gitlab\.com|behance\.net|dribbble\.com|x\.com|twitter\.com|"
                    r"career\.habr\.com|habr\.com|setka\.ru|linktr\.ee|taplink\.cc|mssg\.me)\b")
LABEL = re.compile(r"(?i)^" + MESSENGER_NAMES + r"\s*(?:[:\u2013\u2014-]|\bis\b)?\s*")
PERSONAL = frozenset({"email", "phone", "messenger", "username", "postal_address"})
URL_END = ".,;:!?)]}»”'"
PERCENT_AFTER = re.compile(r"\s*(?:%|процент(?:а|ов)?\b)", re.IGNORECASE)
KPI = re.compile(r"\b(?:звонк\w*|клиент\w*|заказ\w*|человек\w*|сотрудник\w*|проект\w*|руб(?:\.|л\w*)?|₽|usd|eur|"
                 r"thb|выручк\w*|продаж\w*)\b", re.IGNORECASE)


MONEY_AFTER = re.compile(r"\s*(?:₽|руб|\$|€|usd|eur|rur|тыс|млн|млрд)", re.IGNORECASE)
LABELLED = re.compile(r"(?i)(?:тел|phone|моб|whatsapp|viber|telegram|связ|звон)\w*\.?\W{0,6}$")
DATE_TOKEN = re.compile(r"(?<!\d)(?:\d{2}\.\d{2}\.(?:19|20)\d{2}|(?:19|20)\d{2}\.\d{2}\.\d{2})(?!\d)")


def _looks_like_phone(text: str, start: int, end: int) -> bool:
    value = text[start:end]
    if not 10 <= len(re.sub(r"\D", "", value)) <= 15:
        return False
    if re.fullmatch(r"(?:19|20)\d{2}[-–—.](?:19|20)\d{2}", re.sub(r"\s+", "", value)):        # a period
        return False
    after, before = text[end:end + 24], text[max(0, start - 24):start]
    if not value.lstrip().startswith("+") and not LABELLED.search(before):
        years = YEARS.search(text, start, end + 12)         # the cut of a long run may fall inside the years
        # a code in brackets before them makes the same digits a phone: «(020) 2015-2020»
        if (years and years.start() < end and ")" not in text[start:years.start()]) or AMOUNTS.fullmatch(value.strip()):
            return False
    if DATE_TOKEN.search(value) and not value.lstrip().startswith("+") and not LABELLED.search(before):
        return False
    if PERCENT_AFTER.match(after) or MONEY_AFTER.match(after):    # an amount or a share is never a phone
        return False
    if THOUSANDS.fullmatch(value.strip()) and not LABELLED.search(before):
        return False
    # a phone by its form (+7…, a code in brackets) or its label is a phone whatever the words around it say:
    # «команда 12 человек. Для связи: +7 (000) …» must not pass for a KPI
    if value.lstrip().startswith("+") or "(" in value or LABELLED.search(before):
        return True
    return not (KPI.search(before) or KPI.search(after))


def _phone_end(text: str, start: int, end: int) -> int:
    """A run of digits longer than a phone («+7 (000) 000-00-09 2024-2025») or followed by a spaced dash
    («+7 (000) 000-00-00 — 5%») holds a phone at its start: cut it at the separator after 10–15 digits."""
    years = YEARS.search(text, start, end + 12)
    if years and years.start() < end and 10 <= len(re.sub(r"\D", "", text[start:years.start()])) <= 15:
        return start + len(text[start:years.start()].rstrip(SPACES + "()." + "-\u2013\u2014\u2212"))    # «8 … 55 2018 – 05.2024»
    for m in re.finditer("[" + SPACES + "]+[" + DASHES + "]+[" + SPACES + "]+", text[start:end]):
        if 10 <= len(re.sub(r"\D", "", text[start:start + m.start()])) <= 15:
            end = start + m.start()
            break
    if len(re.sub(r"\D", "", text[start:end])) <= 15:
        return end
    for m in re.finditer("[" + SPACES + "()." + DASHES + "]+", text[start:end]):
        if 10 <= len(re.sub(r"\D", "", text[start:start + m.start()])) <= 15:
            return start + m.start()
    return end


def _candidates(text: str):
    for m in EMAIL.finditer(text):
        yield Contact("email", m.start(), m.end(), m.group())
    for m in URL.finditer(text):
        end = m.end()
        while end > m.start() and text[end - 1] in URL_END:
            end -= 1
        if end > m.start():
            yield Contact("url", m.start(), end, text[m.start():end])
    for m in PHONE.finditer(text):
        start, end = m.start(), _phone_end(text, m.start(), m.end())
        if _looks_like_phone(text, start, end):
            yield Contact("phone", start, end, text[start:end])
    for m in HANDLE.finditer(text):
        end = m.end()
        while end > m.start() and text[end - 1] in ".-_":
            end -= 1
        if end > m.start() + 1:
            yield Contact("username", m.start(), end, text[m.start():end])
    for m in MESSENGER.finditer(text):
        end = m.end()
        while end > m.start() and text[end - 1] in URL_END:
            end -= 1
        if end > m.start():
            yield Contact("messenger", m.start(), end, text[m.start():end])
    for m in ADDRESS.finditer(text):
        yield Contact("postal_address", m.start(), m.end(), m.group())


def find(text: str) -> tuple[Contact, ...]:
    """Every contact, without overlaps (the widest labelled span wins)."""
    result: list[Contact] = []
    for c in sorted(_candidates(text), key=lambda c: (c.start, -(c.end - c.start), c.kind)):
        overlaps = [r for r in result if c.start < r.end and r.start < c.end]
        if not overlaps:
            result.append(c)
        elif all(c.start <= r.start and c.end >= r.end for r in overlaps):
            result = [r for r in result if r not in overlaps] + [c]
    return tuple(sorted(result, key=lambda c: (c.start, c.end)))


def _key(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    if len(digits) >= 10 and not re.search(r"[A-Za-zА-Яа-яЁё]", value):
        return "phone:" + digits[-10:]
    v = value.strip().lower()
    v = re.sub(r"^(?:https?://)?(?:www\.)?", "", v).rstrip("/")
    return v


def personal(text: str, allowed: tuple[str, ...] | list[str] = ()) -> tuple[Contact, ...]:
    """The candidate's own contacts in a text, wherever they stand; the brand's contacts in `allowed` are not."""
    ok = {_key(a) for a in allowed if a and a.strip()}
    out = []
    for c in find(text):
        if not (c.kind in PERSONAL or (c.kind == "url" and SOCIAL.search(c.value))):
            continue
        value = LABEL.sub("", c.value) if c.kind == "messenger" else c.value
        if _key(value) in ok:
            continue
        out.append(c)
    return tuple(out)


def redact(text: str, marker: str = MARKER) -> tuple[str, tuple[Contact, ...]]:
    """Every contact replaced by the marker; every character outside the found spans stays as it was."""
    return _cut(text, find(text), marker)


def redact_personal(text: str, marker: str = MARKER) -> tuple[str, tuple[Contact, ...]]:
    """`redact` of the person's own contacts only: a plain company website («www.example.com») stays."""
    return _cut(text, personal(text), marker)


def _cut(text: str, found: tuple[Contact, ...], marker: str) -> tuple[str, tuple[Contact, ...]]:
    chunks, cursor = [], 0
    for c in found:
        chunks += [text[cursor:c.start], marker]
        cursor = c.end
    chunks.append(text[cursor:])
    return "".join(chunks), found
