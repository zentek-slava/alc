"""Calls the ALC skill API with the token from the environment (never an argument).

    python3 .claude/skills/improve-interpretation/api.py get /api/feedback/cases?status=open
    python3 .claude/skills/improve-interpretation/api.py get /api/feedback/cases --fields id,stage
    python3 .claude/skills/improve-interpretation/api.py post /api/knowledge/proposals body.json

ALC_URL and SKILL_API_TOKEN come from `make skill-env` (both required). ALC_URL must be
https, or plain http to this host (localhost, 127.0.0.1, ::1); the token is never sent
anywhere else, and a redirect is never followed. `--fields a,b` keeps only those keys of
each object printed (each case of a list), so only what a step needs is shown.
Prints the JSON response; exits 1 on an HTTP error or a redirect. Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def url_problem(url: str | None) -> str | None:
    """Why ALC_URL cannot carry the token, or None: the rule of alc.adapters.url_problem
    (https, or plain http to this host only), repeated here to stay standard-library only."""
    if not url:
        return "not configured"
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return None
    if parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS:
        return None
    return "URL must use https (or http to localhost)"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # the 3xx surfaces as an HTTPError; the token goes nowhere else


_OPENER = urllib.request.build_opener(_NoRedirect)


def _only(value, keep: list[str]):
    if isinstance(value, list):
        return [_only(v, keep) for v in value]
    if isinstance(value, dict):
        lists = {k: v for k, v in value.items() if isinstance(v, list)}
        if len(value) == 1 and lists:  # {"cases": [...]}: the fields of each item
            return {k: _only(v, keep) for k, v in lists.items()}
        return {k: v for k, v in value.items() if k in keep}
    return value


def main(argv: list[str]) -> int:
    keep: list[str] = []
    if "--fields" in argv:
        i = argv.index("--fields")
        if i + 1 >= len(argv):
            print(__doc__, file=sys.stderr)
            return 2
        keep = [f.strip() for f in argv[i + 1].split(",") if f.strip()]
        argv = argv[:i] + argv[i + 2 :]
    if len(argv) < 2 or argv[0] not in ("get", "post"):
        print(__doc__, file=sys.stderr)
        return 2
    token = os.environ.get("SKILL_API_TOKEN", "")
    if not token:
        print('SKILL_API_TOKEN is not set: run eval "$(make skill-env)".', file=sys.stderr)
        return 2
    base = os.environ.get("ALC_URL", "").rstrip("/")
    if not base:
        print('ALC_URL is not set: run eval "$(make skill-env)".', file=sys.stderr)
        return 2
    problem = url_problem(base)
    if problem:
        print(f"ALC_URL refused: {problem}.", file=sys.stderr)
        return 2
    method, path = argv[0].upper(), argv[1]
    if not path.startswith("/api/"):
        print("Only /api/ paths.", file=sys.stderr)
        return 2
    data = None
    if method == "POST":
        if len(argv) > 2:
            with open(argv[2], encoding="utf-8") as f:
                data = f.read().encode()
        else:
            data = b"{}"
    request = urllib.request.Request(  # noqa: S310 - https or local http, checked above
        base + path,
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with _OPENER.open(request, timeout=60) as response:
            body = response.read().decode()
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            print(f"HTTP {exc.code}: refused to follow a redirect.", file=sys.stderr)
            return 1
        print(f"HTTP {exc.code}: {exc.read().decode()[:500]}", file=sys.stderr)
        return 1
    try:
        parsed = json.loads(body)
    except ValueError:
        print(body)
        return 0
    if keep:
        parsed = _only(parsed, keep)
    print(json.dumps(parsed, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
