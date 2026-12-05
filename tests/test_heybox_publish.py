from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from easel import heybox_publish as heybox
from web import app as web


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "OUTPUTS_DIR", tmp_path)
    monkeypatch.setattr(web, "PUBLISH_DIR", tmp_path / "_publish")
    monkeypatch.setattr(web, "ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv("EASEL_PUBLISH_MODE", raising=False)
    for name in ("a.png", "b.jpg"):
        (tmp_path / name).write_bytes(b"image")
    client = TestClient(web.app, base_url="http://localhost:7860",
                        headers={"Origin": "http://localhost:7860"})
    payload = {"accountId": "account1", "draftId": "draft1", "title": "标题",
               "body": "第一段\n\n第二段", "media": ["b.jpg", "a.png"], "reviewed": True}
    return client, payload


@pytest.fixture
def transport(monkeypatch):
    session = Mock(account_id="account1")
    session.sync.return_value = heybox.RemoteDraft(
        "12345", "https://www.xiaoheihe.cn/creator/editor/edit/image_text/12345")

    @contextmanager
    def open_session():
        yield session

    monkeypatch.setattr(heybox, "open_session", open_session)
    record = Mock()
    monkeypatch.setattr(web, "_record_successful_publish", record)
    return session, record


PREVIEW = "/api/publish/heybox/preview"
PUBLISH = "/api/publish/heybox"


def test_preview_updates_same_draft_and_passes_ordered_content(setup, transport):
    client, payload = setup
    session, record = transport
    first = client.post(PREVIEW, json=payload).json()
    assert first == {"state": "preview_ready", "remoteDraftId": "12345",
                     "previewUrl": session.sync.return_value.preview_url,
                     "iframe": "unknown", "ok": True}
    assert session.sync.call_args.args[1] is None
    content = session.sync.call_args.args[0]
    assert content.title == payload["title"]
    assert content.body == payload["body"]
    assert [path.name for path in content.images] == payload["media"]
    assert client.post(PREVIEW, json=dict(payload, title="改稿")).json() == first
    content, remote_id = session.sync.call_args.args
    assert (content.title, remote_id) == ("改稿", "12345")
    session.submit.assert_not_called()
    record.assert_not_called()


def test_account_and_local_draft_isolation(setup, transport):
    client, payload = setup
    session, _ = transport
    assert client.post(PREVIEW, json=payload).status_code == 200
    assert client.post(PREVIEW, json=dict(payload, accountId="account2")).status_code == 503
    assert session.sync.call_count == 1
    session.account_id = "account2"
    assert client.post(PREVIEW, json=dict(payload, accountId="account2")).status_code == 200
    assert session.sync.call_args.args[1] is None
    assert client.post(PREVIEW, json=dict(payload, accountId="account2", draftId="draft2")).status_code == 200
    assert session.sync.call_args.args[1] is None


@pytest.mark.parametrize("state", ["published", "pending_review", "failed", "unknown"])
def test_submit_latest_content_and_classify_receipt(setup, transport, state):
    client, payload = setup
    session, record = transport
    session.submit.return_value = heybox.PublishReceipt(state)
    assert client.post(PREVIEW, json=payload).status_code == 200
    latest = dict(payload, body="第三段\n\n第四段", media=["a.png", "b.jpg"])
    result = client.post(PUBLISH, json=latest).json()
    content, remote_id = session.sync.call_args.args
    assert (content.body, remote_id) == (latest["body"], "12345")
    assert [path.name for path in content.images] == latest["media"]
    session.submit.assert_called_once_with("12345")
    assert result["state"] == state
    assert result["ok"] is (state == "published")
    if state != "failed":
        assert client.post(PUBLISH, json=latest).json() == result
        session.submit.assert_called_once()
    assert record.call_count == int(state == "published")


@pytest.mark.parametrize("endpoint", [PREVIEW, PUBLISH])
def test_timeout_blocks_duplicate_remote_writes(setup, transport, endpoint):
    client, payload = setup
    session, record = transport
    timed_out = session.sync if endpoint == PREVIEW else session.submit
    timed_out.side_effect = TimeoutError
    first = client.post(endpoint, json=payload).json()
    assert first["state"] == "unknown"
    assert first["retryable"] is False
    assert client.post(endpoint, json=payload).json() == first
    timed_out.assert_called_once()
    session.sync.assert_called_once()
    record.assert_not_called()


def test_local_export_and_invalid_operations_do_not_contact_platform(setup, transport):
    client, payload = setup
    session, _ = transport
    assert client.post("/api/manual-publish/heybox/export", json=payload).json()["published"] is False
    assert client.post(PUBLISH, json=dict(payload, reviewed=False)).status_code == 400
    assert client.post(PREVIEW, json=dict(payload, media=["_publish/../missing.png"])).status_code == 404
    assert not (web.PUBLISH_DIR / "heybox.sqlite3").exists()
    session.sync.assert_not_called()
    session.submit.assert_not_called()


def test_unavailable_platform_returns_503(setup, monkeypatch):
    from easel import heybox_browser

    monkeypatch.setattr(heybox_browser, "_profile", lambda: web.PUBLISH_DIR / "missing-profile")
    client, payload = setup
    assert client.post(PREVIEW, json=payload).status_code == 503
    assert client.post(PUBLISH, json=payload).status_code == 503
    assert not web.PUBLISH_DIR.exists()


def test_readback_failure_retains_confirmed_draft_id(setup, transport):
    client, payload = setup
    session, _ = transport
    draft = session.sync.return_value
    session.sync.side_effect = [heybox.DraftReadbackError(draft.id), draft]
    first = client.post(PREVIEW, json=payload).json()
    assert first["state"] == "unknown"
    assert first["remoteDraftId"] == draft.id
    assert first["retryable"] is True
    assert client.post(PREVIEW, json=payload).json()["state"] == "preview_ready"
    assert session.sync.call_args.args[1] == draft.id


def test_heybox_uses_easel_login_runner_and_returns_verified_id(setup, monkeypatch, tmp_path):
    from types import SimpleNamespace
    client, _ = setup
    monkeypatch.setattr(web, "LOGIN_DIR", tmp_path / "login")
    monkeypatch.setattr(web, "LOGIN_PROCESSES", {})
    monkeypatch.setattr(web, "_WHOAMI_CACHE", {})
    monkeypatch.setattr(web, "_WHOAMI_FAILURES", {})
    monkeypatch.setattr(web, "_WHOAMI_TASKS", {})
    monkeypatch.setattr(web, "_LOGIN_START_LOCKS", {})
    process = Mock()
    process.poll.return_value = None
    popen = Mock(return_value=process)
    monkeypatch.setattr(web.subprocess, "Popen", popen)
    first = client.post("/api/login/heybox")
    assert first.status_code == 200
    assert first.json()["mode"] == "window"
    assert first.json()["state"] == "starting"
    assert client.post("/api/login/heybox?restart=true").json() == first.json()
    popen.assert_called_once()
    assert popen.call_args.args[0][1:4] == ["-m", "easel.heybox_browser", "login"]
    runner = Mock(return_value=SimpleNamespace(
        returncode=0, stdout='{"loggedIn": true, "accountId": "47", "name": "作者"}',
    ))
    monkeypatch.setattr(web.subprocess, "run", runner)
    assert client.get("/api/accounts/heybox/whoami?force=true").status_code == 409
    runner.assert_not_called()
    process.poll.return_value = 0
    web._write_login_marker("heybox", "success")
    assert client.get("/api/login/heybox/status").json()["state"] == "success"
    identity = client.get("/api/accounts/heybox/whoami?force=true").json()
    assert identity["accountId"] == "47"
    assert runner.call_args.args[0][1:] == ["-m", "easel.heybox_browser", "whoami"]


def test_overlapping_submissions_are_serialized(setup, transport):
    client, payload = setup
    session, record = transport
    submitting = Event()
    finish = Event()

    def submit(_draft_id):
        submitting.set()
        assert finish.wait(5)
        return heybox.PublishReceipt("published")

    session.submit.side_effect = submit
    with ThreadPoolExecutor() as executor:
        first = executor.submit(client.post, PUBLISH, json=payload)
        try:
            assert submitting.wait(5)
            second = client.post(PUBLISH, json=payload).json()
            assert (second["state"], second["retryable"]) == ("unknown", False)
        finally:
            finish.set()
        assert first.result(timeout=5).json()["state"] == "published"
    session.sync.assert_called_once()
    session.submit.assert_called_once()
    record.assert_called_once()


def test_heybox_login_start_waits_for_inflight_identity_check(monkeypatch, tmp_path):
    import asyncio

    monkeypatch.setattr(web, "LOGIN_DIR", tmp_path)
    monkeypatch.setattr(web, "LOGIN_PROCESSES", {})
    monkeypatch.setattr(web, "_LOGIN_START_LOCKS", {})
    monkeypatch.setattr(web, "_WHOAMI_CACHE", {})
    monkeypatch.setattr(web, "_WHOAMI_FAILURES", {})
    process = Mock()
    process.poll.return_value = None
    popen = Mock(return_value=process)
    monkeypatch.setattr(web.subprocess, "Popen", popen)

    async def exercise():
        checking = asyncio.Event()
        release = asyncio.Event()

        async def check(_platform, _force):
            checking.set()
            await release.wait()
            return {"loggedIn": False}

        monkeypatch.setattr(web, "_check_account_whoami", check)
        identity = asyncio.create_task(web._check_window_whoami("heybox", False))
        await checking.wait()
        launch = asyncio.create_task(web.api_login_start("heybox"))
        await asyncio.sleep(0)
        popen.assert_not_called()
        release.set()
        await identity
        assert (await launch)["mode"] == "window"
        popen.assert_called_once()

    asyncio.run(exercise())
