from alc.domain import Category, category_tone, sanitize_reason


def test_categories_are_exactly_the_glossary_terms():
    assert [c.value for c in Category] == [
        "New Order Request",
        "Order Change/Cancellation",
        "Reklamation",
        "General Inquiry",
        "Not Relevant",
    ]


def test_fixed_tone_mapping():
    assert category_tone(Category.NEW_ORDER_REQUEST) == "green"
    assert category_tone(Category.ORDER_CHANGE_CANCELLATION) == "blue"
    assert category_tone(Category.REKLAMATION) == "amber"
    assert category_tone(Category.GENERAL_INQUIRY) == "neutral"
    assert category_tone(Category.NOT_RELEVANT) == "neutral"
    assert category_tone(None) == "neutral"


def test_sanitize_reason_strips_addresses_and_phone_numbers_and_keeps_one_sentence():
    reason = sanitize_reason(
        "The Sender asks max.muster@example.com for a container, call +49 170 1234567. "
        "Second sentence."
    )
    assert "@" not in reason
    assert "1234567" not in reason
    assert "Second sentence" not in reason
    assert reason.endswith(".")


def test_sanitize_reason_caps_length():
    assert len(sanitize_reason("a" * 1000)) <= 200
