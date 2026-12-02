"""Runs the JavaScript unit tests (tests/js, Node's built-in runner: no build step, no
packages) with the Python suite, and keeps the scripts' vocabularies equal to the
server's (src/alc/web/scene.py)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from alc.web import scene

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "src/alc/web/static/js"
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_the_scene_kit_unit_tests_pass():
    result = subprocess.run(  # noqa: S603 - the repository's own tests
        [NODE, "--test", str(ROOT / "tests/js")],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert re.search(r"\bpass [1-9]", result.stdout) and re.search(r"\bfail 0\b", result.stdout)


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_the_scripts_and_the_server_share_one_vocabulary():
    script = (
        f"const c = require({json.dumps(str(JS / 'scene-core.js'))});"
        "console.log(JSON.stringify("
        "{kinds: Object.keys(c.DEFAULTS), palettes: c.PALETTES, statuses: c.STATUSES}))"
    )
    out = subprocess.run(  # noqa: S603 - fixed arguments
        [NODE, "-e", script], capture_output=True, text=True, timeout=30, check=True
    )
    core = json.loads(out.stdout)
    assert sorted(core["kinds"]) == sorted(scene.KINDS)
    assert core["palettes"] == list(scene.PALETTES)
    assert core["statuses"] == list(scene.STATUSES)


def test_the_scene_icons_are_the_ones_the_server_may_name():
    source = (JS / "scene.js").read_text()
    block = source[
        source.index("var ICONS = {") : source.index("};", source.index("var ICONS = {"))
    ]
    names = re.findall(r"^\s+'?([a-z]+)'?: '", block, flags=re.M)
    assert sorted(names) == sorted(scene.ICONS)


def test_the_scripts_stay_inside_the_content_security_policy():
    """No style attribute, no markup from strings, no evaluated text in the shipped scripts."""
    for name in ("scene-core.js", "scene.js", "stepthrough.js", "app.js"):
        source = re.sub(r"/\*.*?\*/|//[^\n]*", "", (JS / name).read_text(), flags=re.S)
        assert "innerHTML" not in source and "outerHTML" not in source, name
        assert "insertAdjacentHTML" not in source and "document.write" not in source, name
        assert not re.search(r"\beval\(|new Function\(", source), name
        assert not re.search(r"setAttribute\(\s*['\"]style['\"]", source), name
        assert ".style." not in source and "cssText" not in source, name
        assert not re.search(r"setTimeout\(\s*['\"]", source), name
