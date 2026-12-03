"""The static demo (demo/build.py): it builds, stays under its base path and is complete."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from demo.build import DEMO_LABEL, build, hx_file, page_path, query_key, sanitise

BASE = "/demo-test/"


@pytest.fixture(scope="module")
def site(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("demo") / "dist"
    build(out, BASE)
    return out


def _texts(site: Path):
    for path in site.rglob("*"):
        if path.suffix in (".html", ".json"):
            yield path, path.read_text(encoding="utf-8")


def test_every_page_is_signed_in_and_marked_as_a_demo(site):
    pages = [p for p in site.rglob("index.html") if "static" not in p.parts]
    assert len(pages) > 100
    for page in pages:
        html = page.read_text(encoding="utf-8")
        assert DEMO_LABEL in html, page
        assert 'action="/demo-test/logout' not in html


def test_no_url_leaves_the_base_path(site):
    attribute = re.compile(r'(?:href|src|action|hx-get|hx-post|data-[a-z-]+)="(/[^"]*)"')
    for path, text in _texts(site):
        for url in attribute.findall(text):
            assert url.startswith(BASE), (path, url)
        assert "http://demo.invalid" not in text, path


def test_every_link_and_fragment_exists(site):
    for _, text in _texts(site):
        for url in re.findall(r'(?:href|hx-get)="' + BASE + r'([^"#]*)', text):
            target = site / url
            assert target.is_file() or (target / "index.html").is_file(), url


def test_keys_match_the_browser_encoding():
    # demo/static/demo.js builds the same keys with encodeURIComponent.
    assert query_key("b=2&a=x y&a=%C3%BC") == "a=x%20y&a=%C3%BC&b=2"
    assert sanitise("view=needs-person") == "view_3Dneeds-person"
    assert page_path("/inbox?view=waiting") == "inbox/~view_3Dwaiting/"
    assert page_path("/inbox") == "inbox/"
    assert hx_file("/nav/counts") == "__hx/_2Fnav_2Fcounts.html"
