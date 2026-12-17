"""The sign-in page the hosted server shows (remote.py)."""

from __future__ import annotations

import base64
import hashlib
import html
from urllib.parse import urlsplit

from starlette.responses import HTMLResponse, Response

_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex">
<title>Connect your Zepp account</title><style>
:root{{color-scheme:light dark}}
body{{font:16px/1.5 system-ui,sans-serif;max-width:24rem;margin:6vh auto;padding:0 1.25rem 3rem}}
h1{{font-size:1.5rem}}label{{display:block;margin-top:1rem}}
input,button{{font:inherit;width:100%;box-sizing:border-box;padding:.7rem;margin-top:.25rem}}
button{{margin-top:1.5rem}}small{{display:block;margin-top:1.5rem}}
[role=alert]{{color:#c62828}}
@media(prefers-color-scheme:dark){{[role=alert]{{color:#ff8a80}}}}
</style></head><body><h1>Connect your Zepp account</h1>{body}</body></html>"""

# Fills in the timezone from the browser. Allowed by its hash alone.
_SCRIPT = ("const z=document.getElementById('tz');if(!z.value)"
           "z.value=Intl.DateTimeFormat().resolvedOptions().timeZone||''")
_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()


def page(body: str, status: int = 200, redirect_origin: str = "") -> HTMLResponse:
    return HTMLResponse(_PAGE.format(body=body), status, headers={
        # Browsers apply form-action to the redirect after the form as well.
        "Content-Security-Policy":
            f"default-src 'none'; script-src 'sha256-{_SCRIPT_HASH}'; "
            "style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; "
            f"form-action 'self' {redirect_origin}".strip(),
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff"})


def form(fields: dict[str, str], origin: str, needs_invite: bool,
         error: str = "", status: int = 200) -> Response:
    """`fields` refills the form. The password is never sent back."""
    def value(name: str) -> str:
        return html.escape(fields.get(name, ""))

    app = html.escape(urlsplit(origin).hostname or "")
    alert = f'<p role="alert">{html.escape(error)}</p>' if error else ""
    invite = ('<label>Invite code<input name="invite" required '
              f'autocomplete="off" value="{value("invite")}"></label>'
              if needs_invite else "")
    return page(
        f"<p><strong>{app}</strong> will be able to read your Zepp health and "
        f"workout data. It cannot change anything.</p>{alert}"
        '<form method="post" action="/login">'
        f'<input type="hidden" name="request" value="{value("request")}">{invite}'
        '<label>Zepp email<input type="email" name="email" required autofocus '
        f'autocomplete="username" value="{value("email")}"></label>'
        '<label>Zepp password<input type="password" name="password" required '
        'autocomplete="current-password"></label>'
        '<label>Your timezone<input id="tz" name="tz" required '
        f'placeholder="Asia/Kolkata" value="{value("tz")}"></label>'
        "<button>Connect</button></form>"
        "<small><strong>This is an unofficial service, not run by Zepp.</strong> "
        "Continue only if you started this yourself and trust whoever runs it. "
        "Your password passes through this server once to sign in to Zepp and "
        "is not stored. The sign-in lasts up to 30 days.</small>"
        f"<script>{_SCRIPT}</script>", status, origin)
