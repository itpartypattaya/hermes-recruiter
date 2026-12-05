# Demo

`demo.gif` (960×540, for the README) and `demo.mp4` (1920×1080) show one pass of the recruiter's work in about a
minute: the responses to a vacancy → assessment with quotes → shortlist → a draft reply → the human's approval.

What is real and what is not:

- **The server is real.** `demo_story.py` calls the tools of this repo's MCP server through an in-memory MCP
  session; every number, status, quote check, document and question on screen is what the server returned.
- **hh.ru is the fake of the tests** (`tests/_fakehh.py`), the candidates are the synthetic fixtures of
  `tests/fixtures/hh` with a few invented edits in `demo_story.py`, the brand of the shortlist is `docs/brand-demo`.
- **The model is canned.** In a real session the harness's own model answers the assessment tasks; here the
  answers are written in `demo_story.py`, one of them with a quote that is not in the resume, to show what the
  program does with it.
- **The approval form is drawn.** The text of the question is the server's own; how the form looks depends on
  the MCP client.

Rebuild (needs ffmpeg on PATH):

```
uv run python docs/demo/build_demo.py
```

`tests/test_demo.py` checks that the story still says what the captions claim and that every scene fits the frame.
