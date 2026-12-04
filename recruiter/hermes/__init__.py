"""The Hermes shell: the recruiter tools as a Hermes plugin (`plugin.yaml` and `__init__.py` at the repo root).

Same tools as the MCP shell (recruiter.mcp), different safeguards, all provided by Hermes:
- sign-in: Hermes owns the hh OAuth grant (the `oauth:` block of plugin.yaml, `hermes auth add
  hermes-recruiter:hh`) and attaches the token to each request (`credentialed_provider_request`), so this
  shell has no token file and never refreshes a token (auth.py);
- approval: a `*_confirm` call is escalated to Hermes's human-approval gate by the `pre_tool_call` hook, and
  the tool acts only on the evidence the `post_approval_response` hook recorded for that very request
  (approvals.py), so a call that skipped the hook, or that Hermes let through without asking a human
  (YOLO, approvals off, an unattended run), changes nothing on hh;
- access: who may use the tools in which session (access.py).

Nothing here imports Hermes at module level: Hermes modules are imported inside the functions that run in it.
"""
