"""Burst mail for the scaling proof: synthetic German texts and the stand-in classifier."""

import uuid
from collections import Counter
from datetime import UTC, datetime

import pytest

from alc.domain import Category
from alc.domain.burst import (
    BURST_CHOICES,
    MAX_BURST,
    StandInClassifier,
    burst_mails,
)

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)


def test_the_ui_offers_twenty_fifty_and_a_hundred():
    assert BURST_CHOICES == (20, 50, 100)
    assert MAX_BURST >= max(BURST_CHOICES)


def test_a_burst_covers_all_five_categories_evenly():
    mails = burst_mails(50, NOW, batch="b1")
    assert len(mails) == 50
    kinds = Counter(expected for _, expected in mails)
    assert set(kinds) == set(Category)
    assert set(kinds.values()) == {10}


def test_burst_mails_are_unique_and_clearly_synthetic():
    mails = [m for m, _ in burst_mails(100, NOW, batch="b2")]
    assert len({m.internet_message_id for m in mails}) == 100
    for m in mails:
        assert m.subject.startswith("[Lasttest]")
        assert m.internet_message_id.endswith("@alc.invalid>")
        assert m.sender_address.endswith(".invalid")
        assert m.graph_id.startswith("burst-")
        assert m.received_at == NOW
        # German body text, generated from templates
        assert "Lasttest" in m.body_text


def test_two_bursts_do_not_collide():
    a = {m.internet_message_id for m, _ in burst_mails(5, NOW, batch="x")}
    b = {m.internet_message_id for m, _ in burst_mails(5, NOW, batch="y")}
    assert not a & b


@pytest.mark.parametrize("count", [0, -1, MAX_BURST + 1])
def test_burst_size_is_bounded(count):
    with pytest.raises(ValueError):
        burst_mails(count, NOW)


async def test_stand_in_finds_the_category_each_template_was_written_for():
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    classifier = StandInClassifier(min_seconds=2.0, max_seconds=4.0, sleep=sleep)
    assert classifier.configured
    for mail, expected in burst_mails(100, NOW, batch="b3"):
        result = await classifier.classify(mail.subject, mail.body_text)
        assert result.category is expected, mail.subject
        assert "stand-in" in result.reason
        assert 0 <= result.confidence <= 1
    assert len(slept) == 100
    assert all(2.0 <= s <= 4.0 for s in slept)
    assert len(set(slept)) > 1  # spread over the range, not one fixed value


async def test_stand_in_is_deterministic_for_the_same_text():
    async def sleep(_):
        return None

    classifier = StandInClassifier(min_seconds=2.0, max_seconds=4.0, sleep=sleep)
    a = await classifier.classify("[Lasttest] Frage", "Haben Sie eine Frage?")
    b = await classifier.classify("[Lasttest] Frage", "Haben Sie eine Frage?")
    assert a == b
    assert classifier.delay_for("x") == classifier.delay_for("x")


def test_stand_in_rejects_a_range_upside_down():
    with pytest.raises(ValueError):
        StandInClassifier(min_seconds=4.0, max_seconds=2.0)


def test_burst_ids_are_reproducible_from_the_batch():
    batch = uuid.uuid4().hex[:8]
    assert burst_mails(3, NOW, batch=batch) == burst_mails(3, NOW, batch=batch)
