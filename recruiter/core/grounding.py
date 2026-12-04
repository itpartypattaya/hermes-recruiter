"""Find a model's quote in the source text, tolerating the formatting a model tidies up.

A model returns quotes cleaned up: line breaks of a PDF collapse, double spaces shrink, a hyphen comes back
as an em dash, ё as е, «ёлочки» as straight quotes. A plain str.find() misses such a quote and an honest fact
looks invented. Only formatting is ignored: the quoted words must be in the text, so an invented quote is not
found. A match that would cut a number of the text in two (the quote "30" inside "300") is not a match.

locate() returns offsets in the original text. locate_within() looks only inside one span of it, such as one
job of a resume: a company of one job and a period of another are each in the resume, but not in the same job,
so a fact glued together from two places is not grounded.
"""
from __future__ import annotations

DASHES = "—–−‐‑"
QUOTES = "«»„“”‟\"'‘’‚‛"


def normalize(text: str) -> tuple[str, list[int]]:
    """Collapse whitespace runs, unify dashes, quote marks and ё→е. Also return, for every character of the
    result, its index in the original text, so a match maps back to real offsets."""
    chars: list[str] = []
    origin: list[int] = []
    prev_space = False
    for i, ch in enumerate(text):
        if ch.isspace():
            if not prev_space:
                chars.append(" ")
                origin.append(i)
                prev_space = True
            continue
        prev_space = False
        if ch in DASHES:
            ch = "-"
        elif ch in QUOTES:
            ch = '"'
        elif ch == "ё":
            ch = "е"
        elif ch == "Ё":
            ch = "Е"
        chars.append(ch)
        origin.append(i)
    return "".join(chars), origin


def _cuts_number(text: str, start: int, end: int) -> bool:
    before = start > 0 and text[start - 1].isdigit() and text[start].isdigit()
    after = end < len(text) and text[end].isdigit() and text[end - 1].isdigit()
    return before or after


def locate(text: str, quote: str) -> tuple[int, int] | None:
    """(start, end) of the first occurrence of quote in text, or None. An exact match first (precise offsets),
    then a formatting-tolerant one mapped back to the original text."""
    if not isinstance(quote, str) or not quote.strip():
        return None
    pos = text.find(quote)
    while pos >= 0:
        if not _cuts_number(text, pos, pos + len(quote)):
            return pos, pos + len(quote)
        pos = text.find(quote, pos + 1)
    norm_text, origin = normalize(text)
    norm_quote = normalize(quote)[0].strip()
    pos = norm_text.find(norm_quote)
    while pos >= 0:
        start, end = origin[pos], origin[pos + len(norm_quote) - 1] + 1
        if not _cuts_number(text, start, end):
            return start, end
        pos = norm_text.find(norm_quote, pos + 1)
    return None


def locate_within(text: str, quote: str, start: int, end: int) -> tuple[int, int] | None:
    """Like locate(), but only inside text[start:end]; offsets are still in the whole text. A number cut at the
    edge of the span counts as cut."""
    found = locate(text[start:end], quote)
    if found is None:
        return None
    s, e = found[0] + start, found[1] + start
    return None if _cuts_number(text, s, e) else (s, e)
