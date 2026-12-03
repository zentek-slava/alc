"""Architecture page: the "Worker scaling" strip and the burst developer tool."""

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from alc.config import Settings
from alc.db.scaling import ScalingSample
from alc.domain.burst import STAND_IN_NOTE
from alc.queue import QueueDepth
from alc.status.derive import Replicas
from alc.web.app import create_app
from tests.test_web import Env, csrf_from, login

SECRET = "test-session-secret-not-real"


class FakeBurst:
    def __init__(self):
        self.inserted: list = []
        self.removed: list[str] = []
        self.n = 0

    async def insert(self, mails, actor):
        self.inserted.append((len(mails), actor))
        self.n += len(mails)
        return [uuid.uuid4() for _ in mails]

    async def remove(self, actor):
        self.removed.append(actor)
        n, self.n = self.n, 0
        return n

    async def count(self):
        return self.n


@pytest.fixture
def env():
    e = Env()
    e.run_two_workers()
    e.burst = FakeBurst()
    e.samples = [
        ScalingSample(datetime.now(UTC) - timedelta(seconds=s), d, w)
        for s, d, w in ((300, 0, 2), (200, 40, 4), (100, 10, 4), (5, 0, 2))
    ]

    async def history(window):
        return e.samples

    e.services.burst = e.burst
    e.services.scaling_history = history
    return e


def make_client(env, dev_tools=True):
    settings = Settings(
        session_secret=SECRET,
        dev_tools_enabled=dev_tools,
        worker_min_replicas=2,
        worker_max_replicas=6,
    )
    return TestClient(create_app(settings=settings, services=env.services), base_url="http://t")


@pytest.fixture
def client(env):
    with make_client(env) as c:
        login(c)
        yield c


def test_the_scaling_strip_shows_replicas_floor_ceiling_queue_and_history(client, env):
    env.replicas["worker"] = Replicas(3, 4)
    env.queue = QueueDepth(30, 2)
    html = client.get("/architecture").text
    strip = html[html.index('id="scaling"') :]
    strip = strip[: strip.index("</section>")]
    assert "Worker scaling" in strip
    assert "Scaling up: 3 of 4 replicas ready" in strip
    assert re.search(r"Floor\s*</dt>\s*<dd[^>]*>\s*2", strip)
    assert re.search(r"Ceiling\s*</dt>\s*<dd[^>]*>\s*6", strip)
    assert re.search(r"Waiting\s*</dt>\s*<dd[^>]*>\s*32", strip)
    assert strip.count("<polyline") == 2
    assert "style=" not in strip  # CSP: no inline styles


def test_the_strip_is_refreshed_with_the_diagram(client):
    fragment = client.get("/architecture/diagram").text
    assert 'id="scaling"' in fragment and 'hx-swap-oob="true"' in fragment


def test_without_history_the_strip_says_so(client, env):
    env.samples = []
    html = client.get("/architecture").text
    assert "No history yet" in html


def _dialog(html, dialog_id):
    start = html.index(f'id="{dialog_id}"')
    return html[start : html.index("</details>", start)]


def test_burst_controls_offer_three_sizes_each_behind_the_confirmation_dialog(client):
    html = client.get("/architecture").text
    assert STAND_IN_NOTE in html
    assert "/architecture?burst=" not in html  # no second, link-based confirmation
    for n in (20, 50, 100):
        dialog = _dialog(html, f"burst-{n}")
        assert f"{n} test mails" in dialog
        assert f"Send {n} test mails?" in dialog
        assert f'name="count" value="{n}"' in dialog
        assert "never start a Conversation" in dialog
        assert 'action="/architecture/burst"' in dialog


def test_the_burst_tool_uses_the_one_confirmation_dialog_style():
    """The single confirm_dialog component: no second `.confirm` box style in the CSS."""
    from pathlib import Path

    css = (Path(__file__).parents[1] / "src/alc/web/static/css/components.css").read_text()
    rules = re.findall(r"^\.confirm\s*\{[^}]*\}", css, flags=re.M)
    assert all("padding" not in r and "background" not in r for r in rules), rules


def test_sending_a_burst_needs_csrf_and_a_listed_size(client, env):
    token = csrf_from(client.get("/architecture").text)
    r = client.post("/architecture/burst", data={"count": "20"}, follow_redirects=False)
    assert r.status_code == 403
    r = client.post(
        "/architecture/burst", data={"count": "7", "csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 400
    assert env.burst.inserted == []


def test_sending_a_burst_inserts_and_queues_and_reports(client, env):
    token = csrf_from(client.get("/architecture").text)
    r = client.post(
        "/architecture/burst", data={"count": "20", "csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/architecture?sent=20#scaling"
    assert env.burst.inserted == [(20, "admin")]
    assert len(env.publisher.published) == 20
    page = client.get("/architecture?sent=20").text
    assert "20 test mails queued" in page


def test_removing_burst_mail_confirms_with_the_count(client, env):
    env.burst.n = 37
    html = client.get("/architecture").text
    confirm = _dialog(html, "burst-remove")
    assert "Remove burst mail" in confirm
    assert "Remove 37 burst mails?" in confirm
    assert 'action="/architecture/burst/remove"' in confirm
    token = csrf_from(html)
    r = client.post(
        "/architecture/burst/remove", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/architecture?removed=37#scaling"
    assert env.burst.removed == ["admin"]


def test_dev_tools_off_hides_the_controls_and_answers_404(env):
    with make_client(env, dev_tools=False) as c:
        login(c)
        html = c.get("/architecture").text
        assert "Send a burst of test mail" not in html
        assert "Worker scaling" in html  # the strip itself is not a dev tool
        token = csrf_from(html)
        for path, data in (
            ("/architecture/burst", {"count": "20", "csrf_token": token}),
            ("/architecture/burst/remove", {"csrf_token": token}),
        ):
            assert c.post(path, data=data, follow_redirects=False).status_code == 404
    assert env.burst.inserted == [] and env.burst.removed == []


def test_burst_routes_need_a_signed_in_user(env):
    with make_client(env) as c:
        r = c.post("/architecture/burst", data={"count": "20"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert env.burst.inserted == []


# --- the Scaling demo: recorded, or observed after a real burst ------------------------------


def test_the_demo_sends_a_real_burst_and_then_shows_what_is_observed(client, env):
    from tests.test_web import scene_of, scene_update

    page = client.get("/architecture/scaling").text
    assert "Recorded sequence" in page and "Observed now" not in page
    # the burst tool is on the page and sends the person back to the demo
    assert 'id="burst-20"' in page and '<input type="hidden" name="next" value="scaling">' in page
    token = csrf_from(page)
    r = client.post(
        "/architecture/burst",
        data={"count": "20", "next": "scaling", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/architecture/scaling?sent=20#step=3"
    assert env.burst.inserted == [(20, "admin")]

    env.queue = QueueDepth(18, 0)  # the burst waits; nothing asked for yet
    page = client.get("/architecture/scaling?sent=20").text
    assert "Observed now" in page and "Recorded sequence" not in page
    assert 'hx-get="/architecture/scaling/live?sent=20" hx-trigger="every 5s"' in page
    steps = scene_of(page)["steps"]
    assert steps[2]["tiles"] == {
        "depth": 18,
        "replicas": "2",
        "processed": "2 of 20",
        "mode": "observed now",
    }
    data = re.search(r'id="scaling-data">(.*?)</script>', page, re.S)[1]
    assert '"live":true' in data and '"phase":2' in data

    # a refresh brings the steps, the samples and the stage that is observed
    update = scene_update(client.get("/architecture/scaling/live?sent=20").text)
    assert set(update) == {"steps", "series", "phase"}
    assert update["phase"] == 2
    assert update["series"]["depth"][-1][1] == 0 and update["series"]["floor"] == 2
    env.queue = QueueDepth(0, 0)
    assert scene_update(client.get("/architecture/scaling/live?sent=20").text)["phase"] == 5

    # removing burst mail from the demo returns to the demo
    r = client.post(
        "/architecture/burst/remove",
        data={"next": "scaling", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/architecture/scaling?removed=20"


def test_without_dev_tools_the_demo_is_a_recording_and_never_observes(env):
    with make_client(env, dev_tools=False) as off:
        login(off)
        page = off.get("/architecture/scaling?sent=20").text
        assert "Recorded sequence" in page and "Observed now" not in page
        assert 'id="burst"' not in page and "hx-get" not in page.split("<main", 1)[1]
        assert "The Live page shows this system's numbers." in page
        assert off.get("/architecture/scaling/live?sent=20").status_code == 404


def test_a_recorded_burst_replays_through_every_later_step(client, env):
    """The fixture (system_scene.REPLAY_FRAMES) drives the page like a real burst: the
    same view, phrases, steps and phase, one frame per refresh, deterministic."""
    from alc.web.system_scene import REPLAY_FRAMES, replay_frame
    from tests.test_web import scene_of, scene_update

    page = client.get("/architecture/scaling").text
    assert re.search(
        r'href="/architecture/scaling\?replay=\d+#step=3">replay a recorded burst', page
    )

    phases = []
    for frame in range(len(REPLAY_FRAMES)):
        r = client.get(f"/architecture/scaling/live?frame={frame}")
        assert r.status_code == (286 if frame == len(REPLAY_FRAMES) - 1 else 200)
        update = scene_update(r.text)
        phases.append(update["phase"])
        depth, ready, wanted = replay_frame(frame, 2, 6, 50)
        tiles = update["steps"][0]["tiles"]
        assert tiles["depth"] == depth and tiles["mode"] == "replayed"
        assert tiles["replicas"] == (str(ready) if ready >= wanted else f"{ready} of {wanted}")
        assert len(update["series"]["depth"]) == frame + 2
        assert update["series"]["depth"][-1] == [(frame + 1) * 5, depth]
    # queue fills, Workers scale up, the queue drains, scale back down: in this order
    assert phases == [2, 3, 3, 4, 4, 4, 5, 5, 5]
    last = scene_update(client.get("/architecture/scaling/live?frame=99").text)
    assert last["steps"][5]["tiles"]["replicas"] == "2"  # back at the floor
    assert last["steps"][3]["state"]["pal"] == {}

    page = client.get("/architecture/scaling?frame=2").text
    assert "Replayed recording" in page and "Observed now" not in page
    assert 'hx-get="/architecture/scaling/live?frame=2"' in page
    assert scene_of(page)["steps"][3]["state"]["pal"] == {
        "w3": "blue",
        "w4": "blue",
        "w5": "amber",
        "w6": "amber",
    }
    started = int(datetime.now(UTC).timestamp()) - 11  # two refreshes ago
    page = client.get(f"/architecture/scaling?replay={started}").text
    assert f'hx-get="/architecture/scaling/live?replay={started}"' in page
    assert '"phase":3' in re.search(r'id="scaling-data">(.*?)</script>', page, re.S)[1]
    assert env.burst.inserted == []  # nothing was sent


def test_the_replay_is_a_developer_tool(env):
    with make_client(env, dev_tools=False) as off:
        login(off)
        page = off.get("/architecture/scaling?frame=3").text
        assert "Recorded sequence" in page and "Replayed" not in page
        assert "replay a recorded burst" not in page
        assert off.get("/architecture/scaling/live?frame=3").status_code == 404
