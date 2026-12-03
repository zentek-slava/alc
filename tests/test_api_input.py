"""The skill API's strict JSON reader (alc.web.api_input.parse_json)."""

from __future__ import annotations

import json

import pytest

from alc.web.api_input import MAX_DEPTH, parse_json


@pytest.mark.parametrize(
    "raw",
    [
        b"{",
        b'{"a": NaN}',
        b'{"a": -Infinity}',
        b'{"a": "\xff"}',
        b"[" * 100_000 + b"]" * 100_000,
        json.dumps({"a": "x\u0000"}).encode(),
        json.dumps({"x\u0000": 1}).encode(),
        json.dumps({"a": "\ud800"}).encode(),
        b'{"a": ' + b"[" * (MAX_DEPTH + 2) + b"1" + b"]" * (MAX_DEPTH + 2) + b"}",
    ],
)
def test_refused(raw):
    assert parse_json(raw) is None


def test_plain_json_passes():
    nested: object = 1
    for _ in range(MAX_DEPTH - 1):
        nested = [nested]
    assert parse_json(json.dumps({"a": "Grüße", "n": 1.5, "l": nested}).encode())["a"] == "Grüße"
    assert parse_json(b"") is None
