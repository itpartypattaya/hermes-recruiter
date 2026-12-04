"""No real personal data or live ids in the tracked files.

Flags phone numbers other than the reserved +7 (000) 000-…, e-mail addresses outside example domains, and
8–10 digit numbers that are not the synthetic ids of tests/fixtures/hh (see its README). Only file names
and line numbers are printed, never the matching text.
"""
import re
import subprocess
import sys

ALLOWED_IDS = {"900000101", "900000102", "900000198", "900000199",
               "4000000001", "4000000002", "4000000003", "1800000000"}
ALLOWED_MAIL = re.compile(r"@(example\.(com|ru|org)|users\.noreply\.github\.com|anthropic\.com)$", re.I)
PHONE = re.compile(r"(?<![\w/])(\+7|8)[\s\-(]*\d{3}[\s\-)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)")
MAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
LONG_ID = re.compile(r"(?<![\w.-])\d{8,10}(?![\w-])")   # parts of UUIDs and dates are not ids
SKIP = (".png", ".jpg", ".pdf", ".ico")


def main() -> int:
    files = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True).stdout.split()
    files = [f for f in files if not f.endswith(SKIP) and f != ".github/scripts/pii_scan.py"]
    hits = []
    for name in files:
        try:
            lines = open(name, encoding="utf-8").read().splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        for no, line in enumerate(lines, 1):
            for m in PHONE.finditer(line):
                if not re.sub(r"\D", "", m.group(0)).startswith(("7000000", "8000000")):
                    hits.append(f"{name}:{no}: phone")
            for m in MAIL.finditer(line):
                if not ALLOWED_MAIL.search(m.group(0)):
                    hits.append(f"{name}:{no}: e-mail")
            for m in LONG_ID.finditer(line):
                if m.group(0) not in ALLOWED_IDS:
                    hits.append(f"{name}:{no}: long number")
    for hit in hits:
        print(hit)
    print(f"{len(files)} files, {len(hits)} findings")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
