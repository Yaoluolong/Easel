from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from easel import heybox_browser as browser
from easel.heybox_publish import DraftReadbackError, ImageText, PlatformRejected


def test_identity_and_response_require_official_account():
    response = SimpleNamespace(
        url="https://api.xiaoheihe.cn/account/restore_login/",
        request=SimpleNamespace(method="GET"),
    )
    assert browser._platform_response(response, browser.IDENTITY)
    response.url = response.url.replace("api.xiaoheihe.cn", "api.xiaoheihe.cn.example.com")
    assert not browser._platform_response(response, browser.IDENTITY)
    body = {"status": "ok", "result": {"account_detail": {"userid": 47, "username": "作者"}}}
    assert browser._identity(body) == {"accountId": "47", "name": "作者", "avatar": ""}
    assert browser._identity(dict(body, status="login")) == {}


def test_session_reopens_persisted_profile_and_gets_platform_id(monkeypatch, tmp_path):
    page = Mock()
    monkeypatch.setattr(browser, "_profile", lambda: tmp_path)
    monkeypatch.setattr(browser, "_browser", lambda: nullcontext(page))
    read = Mock(return_value=(
        {"status": "ok", "result": {"account_detail": {"userid": 47}}}, None,
    ))
    monkeypatch.setattr(browser, "_read_page", read)
    with browser.open_session() as session:
        assert session.account_id == "47"
    read.assert_called_once_with(page, browser.CREATOR, browser.IDENTITY)


def test_open_draft_requires_a_draft_box_entry_and_matching_editor(monkeypatch):
    page = Mock(url=f"{browser.EDITOR}/edit/image_text/321")
    session = browser.BrowserSession(page, "47")
    listing = {"status": "ok", "result": {"links": [{"linkid": 321}]}}
    link = {"linkid": 321, "link_type": -1}
    edit = {"status": "ok", "result": {"link": link}}
    read = Mock(side_effect=[(listing, None), (edit, None), (edit, None)])
    monkeypatch.setattr(browser, "_read_page", read)
    session._open_draft("321", verify_box=True)
    assert [entry.args[2] for entry in read.call_args_list] == [browser.DRAFTS, browser.EDIT_INFO]
    link["link_type"] = 1
    with pytest.raises(PlatformRejected):
        session._open_draft("321")


@pytest.mark.parametrize("draft_id", [None, "321"])
def test_sync_writes_then_reads_draft_box_and_editor(draft_id, monkeypatch, tmp_path):
    page = Mock(url=browser.EDITOR + "/draft/image_text/local_123")
    session = browser.BrowserSession(page, "47")
    content = ImageText("标题", "首段\n\n次段", (tmp_path / "b.png", tmp_path / "a.png"), "")
    images = ["https://img.example/b", "https://img.example/a"]

    def open_draft(draft_id, *, verify_box=False):
        page.url = f"{browser.EDITOR}/edit/image_text/{draft_id}"
        return SimpleNamespace(headers={"x-frame-options": "SAMEORIGIN"})

    open_draft = Mock(side_effect=open_draft)
    monkeypatch.setattr(session, "_open_draft", open_draft)
    monkeypatch.setattr(session, "_fill", Mock())
    monkeypatch.setattr(session, "_text", lambda selector: content.title if selector == browser.TITLE else content.body)
    monkeypatch.setattr(session, "_replace_images", Mock(return_value=images))
    monkeypatch.setattr(session, "_image_urls", Mock(return_value=images))
    monkeypatch.setattr(session, "_post", Mock(return_value={"status": "ok", "link_id": 321}))
    reply = session.sync(content, draft_id)
    assert reply.preview_url == f"{browser.EDITOR}/edit/image_text/321"
    assert reply.iframe == "blocked"
    session._post.assert_called_once_with(page.locator(browser.SAVE))
    session._replace_images.assert_called_once_with(content)
    assert session._fill.call_args_list[1].args == (browser.BODY, content.body)
    open_draft.assert_called_with("321", verify_box=True)
    assert open_draft.call_count == (2 if draft_id else 1)

    page.url = browser.EDITOR + "/draft/image_text/local_456"
    session._image_urls.return_value = images[::-1]
    with pytest.raises(DraftReadbackError, match="321"):
        session.sync(content, draft_id)


def test_submit_only_clicks_publish_on_matching_synced_editor(monkeypatch):
    page = Mock(url=f"{browser.EDITOR}/edit/image_text/321")
    session = browser.BrowserSession(page, "47")
    post = Mock(return_value={"status": "ok", "link_id": 321})
    monkeypatch.setattr(session, "_post", post)
    monkeypatch.setattr(browser, "_read_page", Mock(return_value=(
        {"status": "ok", "result": {"articles": [
            {"link_id": 789, "status_desc": "已发布"},
            {"link_id": 321, "status_desc": "待审核"},
        ]}}, None,
    )))
    with pytest.raises(PlatformRejected):
        session.submit("321")
    post.assert_not_called()
    session.ready_id = "321"
    assert session.submit("321").state == "pending_review"
    post.assert_called_once()


@pytest.mark.parametrize("payload,state", [
    ({"status": "ok", "link_id": 321}, "unknown"),
    ({"status": "ok", "msg": "发布成功"}, "published"),
    ({"status": "ok", "result": {"status_desc": "审核中"}}, "pending_review"),
    ({"status": "ok", "msg": "发布成功", "result": {"status_desc": "审核中"}}, "pending_review"),
    ({"status_desc": "审核不通过"}, "failed"),
])
def test_receipt_uses_explicit_status(payload, state):
    assert browser._receipt(payload, "321").state == state


def test_write_timeout_is_uncertain_even_with_platform_error_status():
    with pytest.raises(ValueError):
        browser._check_write({"status": "error", "msg": "服务器处理超时"})
    with pytest.raises(PlatformRejected):
        browser._check_write({"status": "error", "msg": "标题不能为空"})


def test_login_opens_official_button_and_confirms_identity_before_reporting_success(monkeypatch):
    from contextlib import contextmanager

    page = Mock()
    probe = Mock()
    page.context.new_page.return_value = probe
    page.context.cookies.side_effect = [[], [{"name": "user_pkey", "value": "mock-session"}]]
    report = Mock()

    @contextmanager
    def browser_window(*, headed):
        assert headed
        yield page
        report.assert_called_with("window_login", "请在小黑盒官方窗口完成登录")

    monkeypatch.setattr(browser, "_browser", browser_window)
    identity = Mock(return_value=(
        {"status": "ok", "result": {"account_detail": {"userid": 47, "username": "作者"}}}, None,
    ))
    monkeypatch.setattr(browser, "_read_page", identity)

    assert browser.login(240, report)
    page.goto.assert_called_once_with("https://www.xiaoheihe.cn/home", wait_until="domcontentloaded", timeout=25000)
    page.locator("button.login-btn").click.assert_called_once()
    page.locator(".website-login__qr-desc").wait_for.assert_called_once()
    identity.assert_called_once_with(probe, browser.CREATOR, browser.IDENTITY)
    probe.close.assert_called_once()
    report.assert_called_with("success", "作者")


def test_profile_lock_rejects_concurrent_access_and_releases_for_whoami(tmp_path):
    profile = tmp_path / browser.PROFILE
    with browser._profile_lock(profile):
        with pytest.raises(browser.PlatformUnavailable, match="会话正在使用"):
            with browser._profile_lock(profile):
                pytest.fail("a second browser must not open the same profile")
    with browser._profile_lock(profile):
        assert not profile.exists()
