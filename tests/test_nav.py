"""alc.web.nav: the navigation tree, its cached counts and the search palette's list."""

import asyncio

import pytest

from alc.domain.orders import DraftState
from alc.web.nav import STATE_VIEWS, CachedCounts, NavCounts, build_nav, search_entries, state_slug


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def test_every_draft_state_has_an_inbox_view():
    assert set(STATE_VIEWS.values()) == set(DraftState)
    assert STATE_VIEWS["state-awaiting-confirmation"] is DraftState.AWAITING_CONFIRMATION
    assert state_slug("Handed to Human") == "handed-to-human"


def test_the_tree_opens_the_folder_of_the_current_page():
    nav = build_nav("/inbox", {"view": "state-stalled"}, None)
    by_key = {g.key: g for g in nav.groups}
    assert [g.key for g in nav.groups if g.open] == ["conversations"]
    assert not by_key["conversations"].current  # a child is the current page
    assert [i.label for i in by_key["conversations"].items if i.current] == ["Stalled"]
    assert [i.label for i in by_key["conversations"].items] == [s.value for s in DraftState]
    # a page that is no child of its folder marks the folder itself
    detail = build_nav("/inbound-mail/abc", {}, None)
    assert [(g.key, g.current) for g in detail.groups if g.open] == [("inbox", True)]
    assert not any(g.open for g in build_nav("/somewhere-else", {}, None).groups)


def test_the_run_of_one_conversation_marks_the_agent_folder():
    run = {g.key: g for g in build_nav("/agent", {"conversation": "x"}, None).groups}["agent"]
    assert run.current and not any(i.current for i in run.items)
    overview = {g.key: g for g in build_nav("/agent", {}, None).groups}["agent"]
    assert not overview.current and [i.current for i in overview.items] == [True]


def test_the_developer_page_is_listed_only_with_developer_tools():
    def hrefs(nav):
        return [i.href for g in nav.groups for i in g.items]

    assert "/dev/scene" not in hrefs(build_nav("/inbox", {}, None))
    assert "/dev/scene" in hrefs(build_nav("/inbox", {}, None, dev_tools=True))


def test_counts_are_looked_up_by_key_and_missing_ones_are_empty():
    nav = build_nav("/inbox", {}, NavCounts({"inbox.all": 3, "inbox.waiting": 0}))
    assert nav.counts.get("inbox.all") == 3 and nav.counts.get("inbox.waiting") == 0
    assert nav.counts.get("outbox.all") is None and nav.counts.get(None) is None
    assert "inbox.all" in nav.count_keys and len(set(nav.count_keys)) == len(nav.count_keys)


async def test_counts_are_cached_for_a_few_seconds():
    clock, calls = Clock(), []

    async def load():
        calls.append(clock.now)
        return {"inbox.all": len(calls)}

    cache = CachedCounts(load, ttl=5, clock=clock)
    assert cache.peek() is None  # nothing is loaded by looking
    assert (await cache.get()).get("inbox.all") == 1
    clock.now += 4
    assert (await cache.get()).get("inbox.all") == 1 and len(calls) == 1
    assert cache.peek().get("inbox.all") == 1
    clock.now += 2
    assert (await cache.get()).get("inbox.all") == 2 and len(calls) == 2


async def test_concurrent_readers_share_one_load():
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return {"inbox.all": 7}

    cache = CachedCounts(load)
    results = await asyncio.gather(*(cache.get() for _ in range(8)))
    assert calls == 1 and all(r.get("inbox.all") == 7 for r in results)


async def test_a_failed_refresh_keeps_the_last_counts_and_backs_off():
    clock, fail, calls = Clock(), False, 0

    async def load():
        nonlocal calls
        calls += 1
        if fail:
            raise RuntimeError("database down")
        return {"inbox.all": 5}

    cache = CachedCounts(load, ttl=5, clock=clock)
    await cache.get()
    fail = True
    clock.now += 6
    assert (await cache.get()).get("inbox.all") == 5  # a little old rather than none
    assert (await cache.get()).get("inbox.all") == 5 and calls == 2  # not retried at once
    never = CachedCounts(load, ttl=5, clock=clock)
    assert await never.get() is None


@pytest.mark.parametrize("state", list(DraftState))
def test_search_entries_name_a_conversation_by_token_and_state_only(state):
    class Ref:
        id = "0b0e"
        thread_token = "ALC-7F3K9Q2M8XWD"

    Ref.state = state
    entries = search_entries([Ref])
    assert entries[-1] == {
        "title": "ALC-7F3K9Q2M8XWD",
        "sub": f"Conversation · {state.value}",
        "href": "/conversations/0b0e",
        "group": "Conversations",
    }
    pages = [e for e in entries if e["group"] == "Pages"]
    assert len(pages) == len(entries) - 1 and pages[0]["href"] == "/inbox"
