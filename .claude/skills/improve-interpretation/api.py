"""Calls the ALC skill API with the token from the environment (never an argument).

    python3 .claude/skills/improve-interpretation/api.py get /api/feedback/cases?status=open
    python3 .claude/skills/improve-interpretation/api.py post /api/knowledge/proposals body.json

ALC_URL and SKILL_API_TOKEN come from `make skill-env` (both required).
Prints the JSON response; exits 1 on an HTTP error. Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request


def main(argv: list[str]) -> int:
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
    request = urllib.request.Request(  # noqa: S310 - a local http(s) URL from ALC_URL
        base + path,
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            body = response.read().decode()
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode()[:500]}", file=sys.stderr)
        return 1
    try:
        print(json.dumps(json.loads(body), indent=2, ensure_ascii=False))
    except ValueError:
        print(body)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
