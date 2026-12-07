"""Weekly: every hh.ru API path this package calls still exists in the live specification and is not deprecated.

hh changes its API without notice (the negotiation messages were dropped for chats in 2026). Exit 1 names
each path that disappeared or is marked deprecated (a `deprecated` flag or "устарел" in its description).
Usage: python hh_spec_check.py [spec.yaml]   (without an argument the spec is downloaded)
"""
import sys
import urllib.request

import yaml

SPEC_URL = "https://api.hh.ru/openapi/specification/public"
USED = [  # (method, path as written in the specification)
    ("post", "/token"),
    ("get", "/me"),
    ("get", "/employers/{employer_id}/vacancies/active"),
    ("get", "/negotiations"),
    ("get", "/negotiations/response"),
    ("get", "/negotiations/{id}"),
    ("put", "/negotiations/{collection_name}/{nid}"),
    ("post", "/common/chats/{chat_id}/messages"),
    ("get", "/resumes/{resume_id}"),
    ("get", "/resumes/{resume_id}/negotiations_history"),
    ("get", "/vacancies"),
    ("get", "/vacancies/{vacancy_id}"),
    ("get", "/vacancies/drafts/{draft_id}"),
    ("get", "/vacancies/drafts/{draft_id}/duplicates"),
    ("post", "/vacancies/drafts"),
    ("put", "/vacancies/drafts/{draft_id}"),
    ("post", "/vacancies/drafts/{draft_id}/publish"),
    ("get", "/employers/{employer_id}/services/available_publications"),
    ("get", "/areas/{area_id}"),
    ("get", "/professional_roles"),
    ("get", "/dictionaries"),
]


def main(argv) -> int:
    if argv:
        with open(argv[0], encoding="utf-8") as f:
            raw = f.read()
    else:
        req = urllib.request.Request(SPEC_URL, headers={"User-Agent": "hermes-recruiter-ci/1.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode("utf-8")
    paths = yaml.safe_load(raw)["paths"]
    problems = []
    for method, path in USED:
        op = (paths.get(path) or {}).get(method)
        if op is None:
            problems.append(f"{method.upper()} {path}: not in the specification")
        elif op.get("deprecated") or "устарел" in (op.get("description") or "").lower():
            problems.append(f"{method.upper()} {path}: deprecated")
    for line in problems:
        print(line)
    print(f"{len(USED) - len(problems)}/{len(USED)} paths fine")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
