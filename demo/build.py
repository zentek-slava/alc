"""Builds the static demo into dist-demo/: every page of the real web app, rendered over
the synthetic world of demo/seed.py, with every URL moved under the base path.

    uv run python -m demo.build [--out dist-demo] [--base /alc/]

The pages are crawled from the Inbox with a signed-in demo session. htmx fragments
(live refreshes, the navigation counts) are stored under __hx/; demo/static/demo.js maps
htmx requests onto them and answers every write with a notice instead. Nothing here is
part of the normal build: the app's own code and templates are used unchanged.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import secrets
import shutil
from html import unescape
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit

from fastapi.testclient import TestClient

from alc.config import Settings
from alc.web.app import HERE as WEB_DIR
from alc.web.app import create_app
from demo.seed import build_world
from demo.stores import DEMO_PASSWORD, DEMO_USER

ROOT = Path(__file__).resolve().parent.parent
DEMO_STATIC = Path(__file__).resolve().parent / "static"
MAX_PAGES = 1500
DEMO_LABEL = "Demo \u2013 Daten sind simuliert"  # the banner the demo library asks for

# The first path segments of the app's own routes; any "/<segment>" in a page is a link.
SEGMENTS = (
    "inbox",
    "conversations",
    "outbox",
    "inbound-mail",
    "architecture",
    "agent",
    "knowledge",
    "feedback",
    "nav",
    "search.json",
    "static",
    "login",
    "logout",
    "favicon.ico",
    "dev",
)
_SEGMENT = "|".join(re.escape(s) for s in SEGMENTS)
URL = re.compile(
    r"""(?P<q>["'(])(?P<url>/(?:(?:""" + _SEGMENT + r""")(?=[/?#"')&])[^"'()\s<>]*|(?=["'])))"""
)
HX_GET = re.compile(r'hx-get="([^"]+)"')
POST_ACTION = re.compile(r'<form[^>]*method="post"[^>]*action="([^"]+)"', re.I)
SKIP = ("/logout", "/login", "/static/", "/healthz", "/readyz", "/api/", "/dev/")


def sanitise(text: str) -> str:
    """The file-name form of a key; demo.js computes the same (keep the two in step)."""
    return "".join(c if c.isalnum() or c in "-." else f"_{ord(c):02X}" for c in text)


def query_key(query: str) -> str:
    """Sorted parameters, encoded as encodeURIComponent does (demo.js does the same)."""
    pairs = sorted(parse_qsl(query, keep_blank_values=True))
    return "&".join(
        f"{quote(k, safe='-_.!~*()' + chr(39))}={quote(v, safe='-_.!~*()' + chr(39))}"
        for k, v in pairs
    )


def is_file(path: str) -> bool:
    return path.startswith("/static/") or path in ("/search.json", "/favicon.ico")


def page_path(url: str) -> str:
    """Where a page is served below the base: a directory per page, one per query."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if is_file(parts.path):
        return parts.path.lstrip("/")
    query = query_key(parts.query)
    if query:
        path += "/~" + sanitise(query)
    return path.lstrip("/") + "/" if path else ""


def hx_file(url: str) -> str:
    parts = urlsplit(url)
    key = parts.path.rstrip("/") or "/"
    query = query_key(parts.query)
    return "__hx/" + sanitise(key + ("?" + query if query else "")) + ".html"


def rewrite(text: str, base: str) -> str:
    """Every app URL in a page, a fragment, a JSON island or search.json, under the base.
    An htmx GET points straight at its stored fragment."""
    text = HX_GET.sub(lambda m: f'hx-get="{base}{hx_file(unescape(m.group(1)))}"', text)

    def one(m: re.Match) -> str:
        url = unescape(m.group("url"))
        parts = urlsplit(url)
        if parts.path.startswith("/static/") or parts.path == "/favicon.ico":
            target = base + parts.path.lstrip("/")
        else:
            target = base + page_path(url)
        if parts.fragment:
            target += "#" + parts.fragment
        return m.group("q") + target.replace("&", "&amp;")

    return URL.sub(one, text)


def demo_shell(html: str, base: str) -> str:
    """The demo chip in the top bar instead of "Sign out", and demo.js."""
    chip = f'<span class="chip chip--amber" data-demo-chip>{DEMO_LABEL}</span>'
    html = re.sub(
        r'<form method="post" action="/logout">.*?</form>', chip, html, count=1, flags=re.S
    )
    scripts = (
        f'<script src="{base}demo/fragments.js" defer></script>\n'
        f'  <script src="{base}demo/demo.js" defer></script>'
    )
    return html.replace("</head>", f"  {scripts}\n</head>", 1)


GET_FORM = re.compile(r'<form[^>]*method="get"[^>]*action="([^"]+)"[^>]*>(.*?)</form>', re.S | re.I)
FIELD = re.compile(r"<(input|select|textarea)\b([^>]*)>", re.I)
ATTR = re.compile(r'([a-z-]+)="([^"]*)"')
MAX_CHOICES = 60


def form_choices(html: str) -> set[str]:
    """Every result of a GET form made of choices only ("Mark as incorrect", step one),
    so that it opens in the demo. Forms with free text (search) are left out."""
    out = set()
    for action, body in GET_FORM.findall(html):
        groups: dict[str, list[str]] = {}
        fixed: list[tuple[str, str]] = []
        for tag, attrs in FIELD.findall(body):
            a = dict(ATTR.findall(attrs))
            name, kind = a.get("name"), a.get("type", "text")
            if not name:
                continue
            if tag.lower() != "input" or kind not in ("radio", "hidden", "submit"):
                break
            if kind == "radio":
                groups.setdefault(name, []).append(unescape(a.get("value", "")))
            elif kind == "hidden" and a.get("value"):
                fixed.append((name, unescape(a["value"])))
        else:
            combos: list[list[tuple[str, str]]] = [fixed]
            for name, values in groups.items():
                combos = [[*c, (name, v)] for c in combos for v in values if v]
            if groups and len(combos) <= MAX_CHOICES:
                target = unescape(action)
                out |= {target + "?" + "&".join(f"{k}={quote(v)}" for k, v in c) for c in combos}
    return out


def links(html: str) -> tuple[set[str], set[str]]:
    """(page URLs, htmx fragment URLs) found in a response."""
    posts = {unescape(a) for a in POST_ACTION.findall(html)}
    fragments = {unescape(u) for u in HX_GET.findall(html)}
    pages = set()
    for m in URL.finditer(html):
        url = unescape(m.group("url")).split("#")[0]
        if not url or url in posts or url.startswith(SKIP) or url in ("/logout",):
            continue
        pages.add(url)
    return pages | form_choices(html), fragments


def crawl(client: TestClient) -> tuple[dict[str, str], dict[str, str]]:
    pages: dict[str, str] = {}
    fragments: dict[str, str] = {}
    todo, hx_todo = ["/inbox"], []
    while todo or hx_todo:
        if len(pages) > MAX_PAGES:
            raise SystemExit(f"more than {MAX_PAGES} pages: is a link generating new ones?")
        if hx_todo:
            url = hx_todo.pop()
            if url in fragments:
                continue
            r = client.get(url, headers={"HX-Request": "true"})
            fragments[url] = r.text if r.status_code == 200 else ""
            found, hx = links(r.text)
        else:
            url = todo.pop()
            if url in pages:
                continue
            r = client.get(url)
            if r.status_code != 200:
                print(f"  skipped {url}: {r.status_code}")
                pages[url] = ""
                continue
            found, hx = links(r.text)
            # A fragment URL also found as a plain link is not a page of its own.
            full = "<html" in r.text or url == "/search.json"
            pages[url] = r.text if full else ""
        todo += [u for u in found if u not in pages]
        hx_todo += [u for u in hx if u not in fragments]
    return {u: t for u, t in pages.items() if t}, fragments


def sign_in(client: TestClient) -> None:
    form = client.get("/login").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', form).group(1)
    r = client.post(
        "/login",
        data={"username": DEMO_USER, "password": DEMO_PASSWORD, "csrf_token": token},
        follow_redirects=False,
    )
    if r.status_code != 303:
        raise SystemExit(f"demo sign-in failed: {r.status_code}")


def write(out: Path, relative: str, text: str) -> None:
    target = out / (relative + "index.html" if relative.endswith("/") or not relative else relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def build(out: Path, base: str) -> None:
    services = asyncio.run(build_world())
    settings = Settings(session_secret=secrets.token_urlsafe(32), session_cookie_secure=False)
    app = create_app(settings=settings, services=services)
    with TestClient(app, base_url="http://demo.invalid") as client:
        sign_in(client)
        pages, fragments = crawl(client)

    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(WEB_DIR / "static", out / "static")
    shutil.copytree(DEMO_STATIC, out / "demo")

    for url, text in pages.items():
        if url == "/search.json":
            write(out, "search.json", rewrite(text, base))
            continue
        html = rewrite(demo_shell(text, base), base)
        write(out, page_path(url), html)
    write(out, "", rewrite(demo_shell(pages["/inbox"], base), base))
    for url, text in fragments.items():
        write(out, hx_file(url), rewrite(text, base))
    known = sorted(page_path(u) for u in pages if not is_file(urlsplit(u).path))
    (out / "demo" / "fragments.js").write_text(
        "window.ALC_DEMO = " + json.dumps({"base": base, "pages": known}) + ";\n",
        encoding="utf-8",
    )
    (out / "favicon.ico").write_bytes((WEB_DIR / "static/img/favicon.svg").read_bytes())
    print(f"demo: {len(pages)} pages, {len(fragments)} fragments -> {out}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(ROOT / "dist-demo"))
    parser.add_argument("--base", default="/alc/")
    args = parser.parse_args()
    base = "/" + args.base.strip("/") + "/"
    build(Path(args.out), base)


if __name__ == "__main__":
    main()
