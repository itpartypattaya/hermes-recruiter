# A brand for client versions

Copy `brand.json` into `RECRUITER_HOME/brand/` (default `~/.recruiter/brand/`; in Hermes — the plugin's data
folder, `brand/`) and change it to your agency. All fields are optional:

| Field | What it does |
|---|---|
| `name` | the agency's name: the author of the file and the label of the contacts line |
| `footer` | the line at the bottom of every page, next to the page number |
| `color`, `muted` | the colour of the name and headings, and of secondary lines, like `#24549A` |
| `logo` | a PNG or JPEG under 1 MB in the same folder, printed in the header |
| `contacts` | up to 3 of the agency's contacts printed in the header — the only contacts a client version may hold |

Without `brand.json` a client version is neutral: no name, no logo, page numbers only. A cleanup (L0) is
never branded. The rules your agency wants the wording to follow go into `RECRUITER_HOME/house-rules.md`
(plain text, up to 4000 characters); they never override the rules against invented facts, contacts and salary.
