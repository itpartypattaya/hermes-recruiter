"""hermes-recruiter as a Hermes plugin: hh.ru for recruiters, with a person approving every write.

Hermes loads this file from the plugin's directory. The plugin itself is the `recruiter` package (installed
from this directory's pyproject.toml); `recruiter.hermes` holds the tools, the approval hooks and the access
gate. Nothing starts, opens the network or touches the disk at registration.
"""
from recruiter.hermes.plugin import register as _register


def hh_request(method, url, headers, body, timeout):
    """Send one request to api.hh.ru with the user's hh sign-in, which Hermes attaches (the `oauth:` entry `hh`).

    This function stays in this file on purpose: Hermes tells which plugin calls `credentialed_provider_request`
    by the file of the nearest calling frame inside its plugins directory, and the `recruiter` package may be
    installed elsewhere. recruiter.hermes.auth runs it in a worker thread (the helper is synchronous)."""
    from hermes_cli.plugin_provider_requests import credentialed_provider_request

    response = credentialed_provider_request("hh", method, url, json=body, headers=headers, timeout=timeout)
    return response.status, response.body


def register(ctx):
    _register(ctx, request=hh_request)
