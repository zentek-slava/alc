#!/usr/bin/env python3
"""Loads every page of a running ALC in headless Chrome under the real
Content-Security-Policy and fails on any CSP violation, console error, script error,
failed request or sideways overflow.

Not part of `pytest`: it needs a browser. Playwright is not a project dependency; run it
on demand against an instance with data in it (docs/ui-guidelines.md "Checklist"):

    uv run --with playwright python scripts/browser-check.py \\
        --base http://127.0.0.1:8000 --user admin --password … [--shots DIR] [--widths 1440,390]

Uses the installed Chrome (`--channel chromium` for Playwright's own build, after
`playwright install chromium`). The pages are found by following the application's own
links: the navigation tree, then the first Inbound Mail, Conversations in each Draft
State, Knowledge Entry, Knowledge Proposals, Feedback Case and Agent run it can reach.
Step-through pages are stepped to their end with the keyboard, once more with reduced
motion. `--shots` also saves a screenshot per page and width, and frame sequences of
the step-through pages. Exit status 1 when anything was found.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

HEIGHTS = {1920: 1080, 1440: 900, 1024: 768, 390: 844}
WATCH = """
window.__csp = [];
document.addEventListener('securitypolicyviolation', e =>
  window.__csp.push(e.violatedDirective + ' ' + (e.blockedURI || 'inline')));
"""
START = (
    "/inbox",
    "/inbox?view=needs-person",
    "/inbox?view=waiting",
    "/inbox?view=confirmed",
    "/outbox",
    "/outbox?target=salesforce",
    "/knowledge",
    "/knowledge?tab=proposals",
    "/knowledge/new",
    "/feedback",
    "/agent",
    "/architecture",
    "/architecture/walkthrough",
    "/architecture/scaling",
    "/dev/scene",
    "/inbound-mail/00000000-0000-0000-0000-000000000000",
    "/no-such-page",
)
# One page per kind is followed from the pages above (each Draft State for Conversations).
FOLLOW = (
    ("mail", r'href="(/inbound-mail/[0-9a-f-]{36})"', 2),
    ("conversation", r'href="(/conversations/[0-9a-f-]{36})"', 8),
    ("agent-run", r'href="(/agent\?conversation=[0-9a-f-]{36})"', 5),
    ("knowledge-entry", r'href="(/knowledge/entries/[0-9a-f-]{36})"', 1),
    ("knowledge-edit", r'href="(/knowledge/entries/[0-9a-f-]{36}/edit)"', 1),
    ("feedback-case", r'href="(/feedback/cases/[0-9a-f-]{36})"', 2),
    ("feedback-form", r'href="(/conversations/[0-9a-f-]{36}/feedback)"', 1),
)
EXPECTED_STATUS = {
    "/inbound-mail/00000000-0000-0000-0000-000000000000": 404,
    "/no-such-page": 404,
    "/dev/scene": None,
}
# A page with a live refresh must hand its data to the running scene within this time.
LIVE_WAIT_MS = 12_000
LIVE_ARRIVED = """(wait) => new Promise(done => {
  const timer = setTimeout(() => done(false), wait);
  const arrived = () => { clearTimeout(timer); done(true); };
  document.addEventListener('alc:scene-update', arrived, { once: true });
})"""


def slug(url: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", url.lower()).strip("-")[:80] or "root"


def visit(browser, args, width: int, reduced: bool, found: list[str]) -> int:
    """Every page at one width; returns how many pages were loaded (-1: no sign-in)."""
    pages = 0
    pace = 2600 if width == 1440 else 800  # frames are kept at 1440: let each step play
    context = browser.new_context(
        viewport={"width": width, "height": HEIGHTS.get(width, 900)},
        device_scale_factor=2 if width < 500 else 1,
        reduced_motion="reduce" if reduced else "no-preference",
    )
    context.add_init_script(WATCH)
    page = context.new_page()
    seen: list[str] = []
    page.on(
        "console",
        lambda m: seen.append(f"console {m.type}: {m.text}") if m.type == "error" else None,
    )
    page.on("pageerror", lambda e: seen.append(f"script error: {e}"))
    page.on(
        "requestfailed",
        lambda r: (
            seen.append(f"request failed: {r.url}")
            if "/live" not in r.url and "/diagram" not in r.url and "/rows" not in r.url
            else None
        ),
    )

    def note(where: str, what: str) -> None:
        found.append(f"{where} @{width}{' reduced-motion' if reduced else ''}: {what}")

    def shot(name: str, full: bool = True) -> None:
        if args.shots and not reduced:
            page.screenshot(path=str(args.shots / f"{name}-{width}.png"), full_page=full)
        elif args.shots and name.endswith("-end"):
            page.screenshot(path=str(args.shots / f"{name}-reduced-{width}.png"))

    def check(url: str, expect: int | None = 200) -> str:
        nonlocal pages
        del seen[:]
        response = page.goto(args.base + url, wait_until="networkidle")
        page.wait_for_timeout(500)
        status = response.status if response else 0
        if expect is None and status == 404:
            return ""  # a developer page while developer tools are off
        if status != (expect or 200):
            note(url, f"status {status}")
        pages += 1
        html = page.content()
        stepper = page.locator('[data-role="next"]').count() > 0
        name = slug(url)
        live = page.locator('[data-role="live"][hx-get]').count() > 0
        if live and page.locator(".stage.is-ready").count() and not reduced:
            if not page.evaluate(LIVE_ARRIVED, LIVE_WAIT_MS):
                note(url, "the live refresh did not reach the scene (no alc:scene-update)")
        enlarge = page.locator('[data-role="enlarge"]')
        if enlarge.count() and enlarge.is_visible():
            shot(f"{name}-compact")
            enlarge.click()
            page.wait_for_timeout(300)
            if page.locator(".stage.is-enlarged").count() != 1:
                note(url, "Enlarge did not enlarge the live scene")
        if stepper:
            steps = page.locator('[data-role="rail"] li').count()
            page.wait_for_timeout(0 if reduced else 2600)
            shot(f"{name}-f01", full=False)
            for n in range(2, steps + 1):
                page.keyboard.press("ArrowRight")
                page.wait_for_timeout(120 if reduced else pace)
                if width == 1440:
                    shot(f"{name}-f{n:02d}", full=False)
            current = page.locator('[data-role="rail"] li.is-current').count()
            count = page.locator('[data-role="count"]').inner_text()
            if steps and (current != 1 or not count.endswith(f"of {steps}")):
                note(url, f"the keyboard did not reach the last step ({count!r})")
            if reduced and page.locator(".layer-packets > *").count():
                note(url, "packets are drawn although motion is reduced")
            shot(f"{name}-end", full=False)
            for key in ("r", " ", " ", "f", "f", "Home"):
                page.keyboard.press(key)
                page.wait_for_timeout(120)
        else:
            page.wait_for_timeout(300 if reduced else 1500)
            shot(name)
        over = page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        if over > 0:
            note(url, f"the page is {over}px wider than the window")
        for violation in page.evaluate("window.__csp || []"):
            note(url, f"CSP violation: {violation}")
        expected_404 = expect == 404
        for message in seen:
            if expected_404 and "404" in message:
                continue
            note(url, message)
        return html

    page.goto(args.base + "/login", wait_until="networkidle")
    page.wait_for_timeout(1200)
    shot("login")
    for violation in page.evaluate("window.__csp || []"):
        note("/login", f"CSP violation: {violation}")
    for message in seen:
        note("/login", message)
    page.fill("#field-username", args.user)
    page.fill("#field-password", args.password)
    page.click("button[type=submit]")
    page.wait_for_load_state("networkidle")
    if "/login" in page.url:
        print("Could not sign in: check --user and --password.")
        return -1

    bodies = [check(url, EXPECTED_STATUS.get(url, 200)) for url in START]
    everything = "\n".join(bodies)
    for _name, pattern, limit in FOLLOW:
        for url in list(dict.fromkeys(re.findall(pattern, everything)))[:limit]:
            everything += check(url.replace("&amp;", "&"))
    # the search palette and, where the tree is a drawer, the drawer
    page.goto(args.base + "/inbox", wait_until="networkidle")
    page.keyboard.press("Control+k")
    page.wait_for_timeout(400)
    if not page.locator("#palette").is_visible():
        note("/inbox", "Ctrl+K did not open the search palette")
    shot("palette", full=False)
    page.keyboard.press("Escape")
    if width <= 1180:
        page.click("#nav-toggle")
        page.wait_for_timeout(400)
        shot("drawer", full=False)
    for violation in page.evaluate("window.__csp || []"):
        note("/inbox", f"CSP violation: {violation}")
    context.close()
    return pages


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", required=True)
    ap.add_argument("--widths", default="1440,390")
    ap.add_argument("--shots", type=Path)
    ap.add_argument("--channel", default="chrome")
    args = ap.parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is missing: run with `uv run --with playwright python …`.")
        return 2
    widths = [int(w) for w in args.widths.split(",")]
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    found: list[str] = []
    pages = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel)
        for width in widths:
            for reduced in (False, True):
                loaded = visit(browser, args, width, reduced, found)
                if loaded < 0:
                    return 2
                pages += loaded
        browser.close()

    for line in found:
        print(line)
    print(f"{pages} page loads, {len(found)} finding(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
