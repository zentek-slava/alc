"""Knowledge Entries against real PostgreSQL with pgvector: history, proposals,
retrieval by cosine similarity and by title, use counts, and the Knowledge page and
skill API end to end. All entry texts are invented and generic."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text

from alc.db.knowledge import AlreadyDecided, SqlKnowledgeStore, StaleEntry
from alc.db.models import AuditLogRow, KnowledgeUseRow
from alc.db.repositories import SqlMailStore
from alc.db.session import make_engine, make_sessionmaker
from alc.domain.knowledge import (
    AppliesTo,
    EntryDraft,
    EntryStatus,
    Kind,
    ProposalSource,
    ProposalStatus,
)
from alc.knowledge import KnowledgeBase
from alc.web.app import create_app
from tests.fakes import FakeEmbedder, FakeStatusStore, fetched_mail

TERM = EntryDraft(
    "QZ-Wechsel",
    "QZ-Wechsel ist interne Kurzform: der volle Container wird gegen einen leeren getauscht.",
    Kind.DEFINITION,
    AppliesTo.EXTRACTION,
)
OTHER = EntryDraft(
    "Rechnungsfragen",
    "Fragen zu Rechnungen sind General Inquiry, keine Reklamation.",
    Kind.RULE,
    AppliesTo.CLASSIFICATION,
)


async def test_every_change_is_kept_as_a_version_with_an_audit_row(sessions):
    store = SqlKnowledgeStore(sessions)
    entry_id = await store.create_entry(TERM, "admin")
    changed = EntryDraft(TERM.title, TERM.body + " Gilt für alle Mulden.", TERM.kind, AppliesTo.ALL)
    assert await store.update_entry(entry_id, changed, "admin", expected_version=1) == 2
    with pytest.raises(StaleEntry):
        await store.update_entry(entry_id, changed, "admin", expected_version=1)
    assert await store.set_status(entry_id, EntryStatus.ARCHIVED, "admin")
    assert not await store.set_status(entry_id, EntryStatus.ARCHIVED, "admin")
    assert await store.set_status(entry_id, EntryStatus.ACTIVE, "admin")

    versions = await store.versions(entry_id)
    assert [(v.version, v.change.value) for v in versions] == [
        (4, "restored"),
        (3, "archived"),
        (2, "edited"),
        (1, "created"),
    ]
    assert versions[-1].body == TERM.body and versions[0].applies_to is AppliesTo.ALL
    async with sessions() as s:
        audit = (await s.scalars(select(AuditLogRow).order_by(AuditLogRow.id))).all()
    assert [a.action for a in audit] == [
        "knowledge_entry_created",
        "knowledge_entry_edited",
        "knowledge_entry_archived",
        "knowledge_entry_restored",
    ]
    # ids and versions only: no entry text in the audit log
    assert all("QZ" not in str(a.detail) for a in audit)


async def test_retrieval_by_cosine_similarity_and_title_fallback(sessions):
    store, embedder = SqlKnowledgeStore(sessions), FakeEmbedder()
    kb = KnowledgeBase(store=store, embedder=embedder, status=FakeStatusStore(), min_similarity=0.2)
    term = await store.create_entry(TERM, "admin")
    other = await store.create_entry(OTHER, "admin")
    mail = (
        "Bitte QZ-Wechsel am Freitag, der volle Container soll gegen einen leeren getauscht werden"
    )

    # Not embedded yet: found by its title only.
    assert [e.id for e in await kb.retrieve(mail, AppliesTo.EXTRACTION)] == [term]
    assert (await store.get_entry(term)).searchable is False

    assert await kb.embed_pending() == 2
    assert (await store.get_entry(term)).searchable is True
    found = await kb.retrieve("voller Container gegen einen leeren getauscht", AppliesTo.EXTRACTION)
    assert [e.id for e in found] == [term]  # by similarity, without the title in the query
    # applies_to filters: the classification rule is not used for extraction
    assert other not in [e.id for e in await kb.retrieve(OTHER.body, AppliesTo.EXTRACTION)]
    assert [e.id for e in await kb.retrieve(OTHER.body, AppliesTo.CLASSIFICATION)] == [other]

    # An edit clears the embedding; the old vector is never used for the new text.
    await store.update_entry(term, TERM, "admin", expected_version=1)
    assert (await store.get_entry(term)).searchable is False
    assert not await store.set_embedding(term, 1, embedder.vector("stale"))

    # Archived entries are never retrieved.
    await store.set_status(other, EntryStatus.ARCHIVED, "admin")
    assert await kb.retrieve(OTHER.body, AppliesTo.CLASSIFICATION) == []

    # Without embeddings at all (query embedding fails) the title match still works.
    broken = KnowledgeBase(
        store=store, embedder=FakeEmbedder(fail=RuntimeError("x")), status=FakeStatusStore()
    )
    assert [e.id for e in await broken.retrieve(mail, AppliesTo.EXTRACTION)] == [term]


async def test_use_is_recorded_per_call_and_counted_for_30_days(sessions):
    store = SqlKnowledgeStore(sessions)
    kb = KnowledgeBase(store=store, embedder=FakeEmbedder(), status=FakeStatusStore())
    entry_id = await store.create_entry(TERM, "admin")
    (mail_id,) = await SqlMailStore(sessions).insert_new(
        [fetched_mail(1, subject="QZ-Wechsel bitte", body_text="Bitte QZ-Wechsel morgen.")]
    )
    mail = await SqlMailStore(sessions).get(mail_id)
    assert len(await kb.for_mail(mail, AppliesTo.EXTRACTION)) == 1
    assert len(await kb.for_mail(mail, AppliesTo.EXTRACTION)) == 1

    uses = await store.uses_for_mail(mail_id)
    assert [(u["entry_id"], u["entry_version"], u["step"]) for u in uses] == [
        (entry_id, 1, "extraction")
    ] * 2
    assert uses[0]["call_id"] != uses[1]["call_id"]
    assert (await store.get_entry(entry_id)).uses_30d == 2

    # Deleted with its Inbound Mail (retention purge, checklist A3).
    async with sessions.begin() as s:
        await s.execute(text("DELETE FROM inbound_mail"))
    async with sessions() as s:
        assert (await s.scalars(select(KnowledgeUseRow))).all() == []


async def test_proposals_are_approved_or_rejected_once(sessions):
    store = SqlKnowledgeStore(sessions)
    new = await store.create_proposal(
        TERM,
        entry_id=None,
        rationale="Feedback Case showed the term was misread.",
        source=ProposalSource.IMPROVEMENT_SKILL,
        source_ref="FC-1",
        actor="improvement_skill",
    )
    entry_id = await store.approve(new, "admin")
    with pytest.raises(AlreadyDecided):
        await store.reject(new, "admin", "")
    entry = await store.get_entry(entry_id)
    assert (entry.title, entry.version, entry.status) == (TERM.title, 1, EntryStatus.ACTIVE)
    assert (await store.versions(entry_id))[0].change.value == "approved"

    change = EntryDraft(TERM.title, "Neue Fassung.", TERM.kind, TERM.applies_to)
    p1 = await store.create_proposal(
        change,
        entry_id=entry_id,
        rationale="Clearer.",
        source=ProposalSource.PERSON,
        source_ref=None,
        actor="admin",
    )
    p2 = await store.create_proposal(
        change,
        entry_id=entry_id,
        rationale="Same.",
        source=ProposalSource.PERSON,
        source_ref=None,
        actor="admin",
    )
    await store.approve(p1, "admin")
    with pytest.raises(StaleEntry):  # p2 was based on version 1
        await store.approve(p2, "admin")
    await store.reject(p2, "admin", "Superseded.")
    decided = await store.list_proposals(None)
    assert {p.id: p.status for p in decided} == {
        new: ProposalStatus.APPROVED,
        p1: ProposalStatus.APPROVED,
        p2: ProposalStatus.REJECTED,
    }
    assert (await store.get_entry(entry_id)).body == "Neue Fassung."
    assert await store.list_proposals(ProposalStatus.OPEN) == []


# --- the Knowledge page and the skill API ----------------------------------------------

SKILL_TOKEN = "skill-token-test-only-padded-to-32-chars"


def _csrf(html: str) -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', html)[1]


async def _truncate(database_url):
    engine = make_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE knowledge_use, knowledge_entry_version, knowledge_proposal, "
                    "knowledge_entry, audit_log, login_attempt CASCADE"
                )
            )
    finally:
        await engine.dispose()


async def _audit_actions(database_url):
    engine = make_engine(database_url)
    try:
        async with make_sessionmaker(engine)() as s:
            rows = await s.execute(select(AuditLogRow.actor, AuditLogRow.action))
            return [tuple(r) for r in rows]
    finally:
        await engine.dispose()


@pytest.fixture
def web(migrated, nats_url):
    settings = migrated.model_copy(
        update={
            "nats_url": nats_url,
            "session_secret": SecretStr("integration-secret-not-real"),
            "skill_api_token": SecretStr(SKILL_TOKEN),
        }
    )
    with TestClient(create_app(settings=settings)) as client:
        client.portal.call(_truncate, settings.database_url)
        yield client, settings
        client.portal.call(_truncate, settings.database_url)


def _login(client):
    token = _csrf(client.get("/login").text)
    r = client.post(
        "/login",
        data={"username": "admin", "password": "test-only-password", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303


def test_knowledge_page_requires_a_session_and_csrf(web):
    client, _ = web
    r = client.get("/knowledge", follow_redirects=False)
    assert r.status_code == 303 and "/login" in r.headers["location"]
    _login(client)
    page = client.get("/knowledge").text
    assert "No Knowledge Entry yet" in page and "Create the first entry" in page
    r = client.post(
        "/knowledge/new",
        data={"title": "T", "body": "B", "kind": "rule", "applies_to": "all"},
        follow_redirects=False,
    )
    assert r.status_code == 403


def test_create_edit_archive_and_history_in_the_ui(web):
    client, _settings = web
    _login(client)
    form = client.get("/knowledge/new").text
    assert 'data-count-for="field-body"' in form
    bad = client.post(
        "/knowledge/new",
        data={
            "title": "",
            "body": "",
            "kind": "rule",
            "applies_to": "all",
            "csrf_token": _csrf(form),
        },
    )
    assert bad.status_code == 400 and "Give the entry a short title." in bad.text

    r = client.post(
        "/knowledge/new",
        data={
            "title": "QZ-Wechsel <b>",
            "body": "Kurzform <script>alert(1)</script> für Tausch.",
            "kind": "definition",
            "applies_to": "extraction",
            "csrf_token": _csrf(form),
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    entry_url = r.headers["location"].split("?")[0]
    page = client.get(entry_url).text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "Not yet searchable" in page

    edit = client.get(entry_url + "/edit").text
    assert 'name="version" value="1"' in edit
    data = {
        "title": "QZ-Wechsel",
        "body": "Kurzform für Tausch.",
        "kind": "definition",
        "applies_to": "all",
        "version": "1",
        "csrf_token": _csrf(edit),
    }
    assert client.post(entry_url + "/edit", data=data, follow_redirects=False).status_code == 303
    stale = client.post(entry_url + "/edit", data=data)
    assert stale.status_code == 409 and "Someone changed this entry" in stale.text

    token = _csrf(client.get(entry_url).text)
    client.post(entry_url + "/archive", data={"csrf_token": token})
    page = client.get(entry_url).text
    assert "Version 3" in page and "Archived by admin" in page and "Restore" in page

    listing = client.get("/knowledge?q=QZ").text
    assert "QZ-Wechsel" in listing and "0 times" in listing
    assert "No Knowledge Entry matches" in client.get("/knowledge?q=nichtda").text


def test_skill_api_reads_entries_and_creates_proposals_but_cannot_approve(web):
    client, settings = web
    auth = {"Authorization": f"Bearer {SKILL_TOKEN}"}
    assert client.get("/api/knowledge/entries").status_code == 401
    assert (
        client.get("/api/knowledge/entries", headers={"Authorization": "Bearer wrong"}).status_code
        == 401
    )
    assert client.get("/api/knowledge/entries", headers=auth).json() == {"entries": []}

    r = client.post(
        "/api/knowledge/proposals",
        headers=auth,
        json={
            "title": "QZ-Wechsel",
            "body": "Kurzform für Tausch.",
            "kind": "definition",
            "applies_to": "extraction",
            "rationale": "A Feedback Case misread the term.",
            "source_ref": "FC-42",
            # attempts to self-approve are ignored
            "status": "approved",
            "source": "person",
        },
    )
    assert r.status_code == 201
    proposal_id = r.json()["id"]
    assert r.json()["status"] == "open"
    assert (
        client.post("/api/knowledge/proposals", headers=auth, json={"title": ""}).status_code == 422
    )

    # No API route approves, edits or deletes; the UI routes ignore the bearer token.
    for method, path in [
        ("POST", f"/api/knowledge/proposals/{proposal_id}/approve"),
        ("PUT", f"/api/knowledge/proposals/{proposal_id}"),
        ("PATCH", "/api/knowledge/entries"),
        ("DELETE", "/api/knowledge/entries"),
    ]:
        assert client.request(method, path, headers=auth).status_code in (404, 405)
    r = client.post(
        f"/knowledge/proposals/{proposal_id}/approve", headers=auth, follow_redirects=False
    )
    assert r.status_code == 303 and "/login" in r.headers["location"]
    assert client.get("/api/knowledge/entries", headers=auth).json() == {"entries": []}

    # A person approves it in the UI, behind the confirmation dialog.
    _login(client)
    page = client.get("/knowledge?tab=proposals").text
    assert "New entry: “QZ-Wechsel”" in page and "Improvement skill" in page
    assert "FC-42" in page and "Approve and apply" in page and '<details class="confirm"' in page
    r = client.post(
        f"/knowledge/proposals/{proposal_id}/approve",
        data={"csrf_token": _csrf(page)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    entries = client.get("/api/knowledge/entries", headers=auth).json()["entries"]
    assert [(e["title"], e["status"], e["version"]) for e in entries] == [
        ("QZ-Wechsel", "active", 1)
    ]

    # A change proposal shows a side-by-side diff; rejecting keeps it in the history.
    r = client.post(
        "/api/knowledge/proposals",
        headers=auth,
        json={
            "entry_id": entries[0]["id"],
            "title": "QZ-Wechsel",
            "body": "Kurzform für Abholung.",
            "kind": "definition",
            "applies_to": "extraction",
            "rationale": "Meaning differs per region.",
        },
    )
    second = r.json()["id"]
    page = client.get("/knowledge?tab=proposals").text
    assert "Change to “QZ-Wechsel”" in page
    assert '<del class="diff__del">' in page and '<ins class="diff__ins">' in page
    # current and proposed stand side by side; each cell names its field itself
    assert 'class="diff diff--sides" role="table"' in page and 'data-label="Text"' in page
    client.post(
        f"/knowledge/proposals/{second}/reject",
        data={"csrf_token": _csrf(page), "reason": "Not for all regions."},
    )
    page = client.get("/knowledge?tab=proposals").text
    assert "No open Knowledge Proposal" in page
    assert "Rejected" in page and "Not for all regions." in page and "Approved" in page

    actions = client.portal.call(_audit_actions, settings.database_url)
    assert ("anonymous", "skill_api_refused") in actions
    assert ("improvement_skill", "skill_api_entries_read") in actions
    assert ("improvement_skill", "knowledge_proposal_created") in actions
    assert ("admin", "knowledge_proposal_approved") in actions
    assert ("admin", "knowledge_proposal_rejected") in actions


def test_skill_api_is_off_without_a_token(migrated, nats_url):
    settings = migrated.model_copy(
        update={"nats_url": nats_url, "session_secret": SecretStr("integration-secret-not-real")}
    )
    with TestClient(create_app(settings=settings)) as client:
        r = client.get("/api/knowledge/entries", headers={"Authorization": "Bearer anything"})
        assert r.status_code == 404


def test_skill_api_is_rate_limited(web):
    client, _ = web
    import alc.web.knowledge as module

    # Without the token: a small limit per client, which leaves the skill's own alone.
    hits = [
        client.get("/api/knowledge/entries").status_code for _ in range(module.ANON_RATE_LIMIT + 1)
    ]
    assert set(hits[:-1]) == {401} and hits[-1] == 429
    auth = {"Authorization": f"Bearer {SKILL_TOKEN}"}
    hits = [
        client.get("/api/knowledge/entries", headers=auth).status_code
        for _ in range(module.API_RATE_LIMIT + 1)
    ]
    assert set(hits[:-1]) == {200} and hits[-1] == 429


def test_knowledge_pages_use_no_inline_style_or_script(web):
    client, _ = web
    _login(client)
    form = client.get("/knowledge/new").text
    r = client.post(
        "/knowledge/new",
        data={
            "title": "T",
            "body": "B",
            "kind": "rule",
            "applies_to": "all",
            "csrf_token": _csrf(form),
        },
        follow_redirects=False,
    )
    entry_url = r.headers["location"].split("?")[0]
    for path in ("/knowledge", "/knowledge?tab=proposals", "/knowledge/new", entry_url):
        html = client.get(path).text
        assert not re.search(r"\sstyle\s*=", html), path
        assert not re.search(r"<style", html), path
        assert not re.search(r"\son[a-z]+\s*=", html), path
        for script in re.findall(r"<script[^>]*>", html):
            assert "src=" in script, path


async def test_the_embedding_back_off_and_check_requests_are_shared_through_postgres(sessions):
    from alc.adapters.llm import LLMUnavailable
    from alc.db.knowledge import SqlEmbeddingHealth
    from alc.db.llm_usage import SqlAppSettings
    from alc.db.models import AppSettingRow

    health = SqlEmbeddingHealth(sessions)
    assert await health.get() == {}
    refused = FakeEmbedder(fail=LLMUnavailable("PermissionDeniedError", status=403))
    one = KnowledgeBase(
        store=SqlKnowledgeStore(sessions),
        embedder=refused,
        status=FakeStatusStore(),
        health=SqlEmbeddingHealth(sessions),
    )
    other_embedder = FakeEmbedder()
    other = KnowledgeBase(
        store=SqlKnowledgeStore(sessions),
        embedder=other_embedder,
        status=FakeStatusStore(),
        health=SqlEmbeddingHealth(sessions),
    )
    await one.retrieve("Anfrage", AppliesTo.EXTRACTION)
    state = await health.get()
    assert state["reason"] == "Refused (HTTP 403)" and state["paused_until"]
    await other.retrieve("Anfrage", AppliesTo.EXTRACTION)
    assert other_embedder.calls == []  # the other pod read the shared back-off

    await health.request_check("admin")
    result = await other.check_if_requested()
    assert result["outcome"] == "available" and result["http"] == "2xx"
    state = await health.get()
    assert state["paused_until"] is None and state["last_check"]["requested_by"] == "admin"
    assert state["check_requested_by"] == "admin"
    async with sessions() as s:
        audit = (
            await s.scalars(
                select(AuditLogRow).where(AuditLogRow.action == "embedding_check_requested")
            )
        ).all()
        row = await s.get(AppSettingRow, "knowledge_embeddings")
    assert [(a.actor, a.subject_id) for a in audit] == [("admin", "knowledge_embeddings")]
    assert row.updated_by == "worker"
    # system state, not a setting someone changed: not in the Cost panel's change list
    assert await SqlAppSettings(sessions).changes() == []


def test_check_again_now_asks_the_workers_and_shows_the_answer(web, monkeypatch):
    """The web has no OpenAI key: it records the request (audited) and waits briefly for
    a worker's answer, then shows it plainly."""
    from alc.adapters.llm import LLMUnavailable
    from alc.db.knowledge import SqlEmbeddingHealth
    from alc.web import knowledge as web_knowledge

    client, settings = web
    r = client.post("/knowledge/embeddings/check", data={}, follow_redirects=False)
    assert r.status_code in (303, 401, 403)
    _login(client)
    page = client.get("/knowledge").text
    assert "Embedding model" in page and "Check again now" in page
    assert "Not checked yet" in page
    assert client.post("/knowledge/embeddings/check", data={}).status_code == 403  # no CSRF

    async def worker_answers(health_url):
        engine = make_engine(health_url)
        sessions = make_sessionmaker(engine)
        kb = KnowledgeBase(
            store=SqlKnowledgeStore(sessions),
            embedder=FakeEmbedder(fail=LLMUnavailable("PermissionDeniedError", status=403)),
            status=FakeStatusStore(),
            health=SqlEmbeddingHealth(sessions),
        )
        result = await kb.check_if_requested()
        await engine.dispose()
        return result

    monkeypatch.setattr(web_knowledge, "CHECK_WAIT_SECONDS", 0.0)
    token = _csrf(client.get("/knowledge").text)
    r = client.post(
        "/knowledge/embeddings/check", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/knowledge?done=check_pending"
    page = client.get(r.headers["location"]).text
    assert "Check requested" in page and "a worker answers" in page
    assert client.portal.call(worker_answers, settings.database_url)["outcome"] == "refused"
    page = client.get("/knowledge").text
    assert "Refused by OpenAI (HTTP 4xx)" in page and "asked by admin" in page
    assert "titles only" in page
