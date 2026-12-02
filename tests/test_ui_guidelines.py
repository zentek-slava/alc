"""docs/ui-guidelines.md lists every design token with the value tokens.css gives it."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = ROOT / "src/alc/web/static/css/tokens.css"
DOC = ROOT / "docs/ui-guidelines.md"


def _css_tokens() -> dict[str, str]:
    text = CSS.read_text()
    root = text[text.index(":root {") : text.index("\n}", text.index(":root {"))]
    root = re.sub(r"/\*.*?\*/", "", root, flags=re.S)
    return {k: " ".join(v.split()) for k, v in re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", root)}


def _doc_tokens() -> dict[str, str]:
    rows = re.findall(r"^\| `(--[a-z0-9-]+)` \| `([^`]+)` \|", DOC.read_text(), flags=re.M)
    return dict(rows)


def test_the_token_tables_equal_tokens_css():
    assert _doc_tokens() == _css_tokens()
