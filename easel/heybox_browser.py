"""Use the official Heybox creator UI in Easel's persistent Chromium profile."""
from __future__ import annotations

import argparse
import json
import os
import re
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from easel.heybox_publish import (
    DraftReadbackError, ImageText, PlatformRejected, PlatformUnavailable, PublishReceipt, RemoteDraft,
)

PROFILE = "HeyboxProfile"
ORIGIN = "https://www.xiaoheihe.cn"
CREATOR = ORIGIN + "/creator/content_management/home"
LOGIN_HOME = ORIGIN + "/home"
EDITOR = ORIGIN + "/creator/editor"
IDENTITY = "/account/restore_login"
DRAFTS = "/bbs/app/link/drafts"
EDIT_INFO = "/bbs/app/link/edit/info"
POST = "/bbs/app/api/link/post"
WORKS = "/bbs/app/author/concept/article/list"
TITLE = ".editor-image-text__title [contenteditable=true]"
BODY = ".image-text__edit-content--inner [contenteditable=true]"
IMAGES = ".editor__image-wrapper .draggable"
SAVE = ".editor-publish__save-draft"
PUBLISH = ".editor-publish__btn.main-btn"


def _platform_response(response, path, method="GET"):
    url = urlsplit(response.url)
    return (url.scheme == "https" and url.hostname == "api.xiaoheihe.cn"
            and url.path.rstrip("/") == path and response.request.method == method)


def _payload(response):
    if not 200 <= response.status < 300:
        return {}
    payload = response.json()
    return payload if isinstance(payload, dict) else {}


def _id(item):
    if not isinstance(item, dict):
        return ""
    value = str(item.get("link_id") or item.get("linkid") or "")
    return value if re.fullmatch(r"[1-9][0-9]*", value) else ""


def _identity(payload):
    result = payload.get("result")
    account = result.get("account_detail") if isinstance(result, dict) else None
    if payload.get("status") != "ok" or not isinstance(account, dict):
        return {}
    uid = str(account.get("userid", ""))
    if not re.fullmatch(r"[1-9][0-9]*", uid):
        return {}
    name = account.get("username")
    avatar = account.get("avatar") or account.get("avartar")
    return {"accountId": uid, "name": name if isinstance(name, str) else "",
            "avatar": avatar if isinstance(avatar, str) and avatar.startswith("https://") else ""}


def _profile():
    return Path.home() / ".easel-browser-profiles" / PROFILE


@contextmanager
def _profile_lock(profile):
    # Keep the lock beside Chromium's profile so every Easel process sees it.
    profile.parent.mkdir(parents=True, exist_ok=True)
    with profile.with_suffix(".lock").open("a+b") as file:
        try:
            if os.name == "nt":
                import msvcrt
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise PlatformUnavailable("小黑盒会话正在使用，请等待登录、校验或发布完成后重试") from None
        yield


@contextmanager
def _browser(*, headed=False):
    from playwright.sync_api import sync_playwright

    profile = _profile()
    with _profile_lock(profile), sync_playwright() as playwright:
        options = {}
        if not Path(playwright.chromium.executable_path).is_file():
            options["channel"] = "chrome"
        with playwright.chromium.launch_persistent_context(
            str(profile), headless=not headed, locale="zh-CN", **options,
        ) as context:
            yield context.pages[0] if context.pages else context.new_page()


def _read_page(page, url, endpoint, *, match=None):
    with page.expect_response(
        lambda res: _platform_response(res, endpoint) and (match is None or match(res)),
        timeout=20000,
    ) as captured:
        navigation = page.goto(url, wait_until="domcontentloaded", timeout=20000)
    return _payload(captured.value), navigation


def _editor_path(page):
    url = urlsplit(page.url)
    return url.path if (url.scheme, url.netloc) == ("https", "www.xiaoheihe.cn") else ""


@contextmanager
def open_session():
    if not _profile().is_dir():
        raise PlatformUnavailable("请先在 Easel 账号页登录小黑盒")
    with ExitStack() as stack:
        try:
            page = stack.enter_context(_browser())
            payload, _ = _read_page(page, CREATOR, IDENTITY)
            account = _identity(payload)
        except PlatformUnavailable:
            raise
        except Exception as error:
            raise PlatformUnavailable("无法校验小黑盒账号，请检查登录、网络或浏览器是否被占用") from error
        if not account:
            raise PlatformUnavailable("小黑盒授权会话已失效，请重新登录")
        yield BrowserSession(page, account["accountId"])


class BrowserSession:
    def __init__(self, page, account_id):
        self.page = page
        self.account_id = account_id
        self.ready_id = ""

    def _open_draft(self, draft_id, *, verify_box=False):
        if verify_box:
            payload, _ = _read_page(self.page, ORIGIN + "/creator/draft", DRAFTS)
            result = payload.get("result") or {}
            if payload.get("status") != "ok" or not any(
                _id(item) == draft_id for item in result.get("links", [])
            ):
                raise ValueError("小黑盒草稿箱当前页未找到绑定稿件")
        payload, navigation = _read_page(
            self.page, f"{EDITOR}/edit/image_text/{draft_id}", EDIT_INFO,
            match=lambda res: parse_qs(urlsplit(res.url).query).get("link_id") == [draft_id],
        )
        link = (payload.get("result") or {}).get("link")
        if (payload.get("status") != "ok" or _id(link) != draft_id or
                str(link.get("link_type")) != "-1" or
                _editor_path(self.page) != f"/creator/editor/edit/image_text/{draft_id}"):
            raise PlatformRejected("小黑盒编辑器未回读绑定稿件")
        self.page.locator(SAVE).wait_for(state="visible", timeout=12000)
        return navigation

    def _image_urls(self):
        return self.page.locator(IMAGES + " img").evaluate_all("(images) => images.map(img => img.src)")

    def _replace_images(self, content):
        boxes = self.page.locator(IMAGES)
        for _ in range(boxes.count()):
            boxes.first.hover(timeout=5000)
            boxes.first.locator(".editor-image-wrapper__box--delete").click(timeout=5000)
        for index, image in enumerate(content.images, 1):
            with self.page.expect_file_chooser(timeout=5000) as chooser:
                self.page.locator(".editor__image-wrapper .upload").click(timeout=5000)
            chooser.value.set_files(str(image))
            self.page.wait_for_function(
                """([selector, count]) => {
                    const imgs = Array.from(document.querySelectorAll(selector));
                    return imgs.length === count && imgs.every(img => img.src.startsWith('https://'));
                }""",
                arg=[IMAGES + " img", index], timeout=60000,
            )
        return self._image_urls()

    def _text(self, selector):
        return self.page.locator(selector).evaluate(
            """el => Array.from(el.childNodes).map(node =>
                node.nodeType === Node.TEXT_NODE ? node.textContent
                : node.nodeName === 'BR' ? '' : node.textContent
            ).join('\\n')"""
        )

    def _fill(self, selector, value):
        editor = self.page.locator(selector)
        editor.click(timeout=10000)
        editor.press("ControlOrMeta+a")
        editor.press("Backspace")
        for index, line in enumerate(value.split("\n")):
            if index:
                editor.press("Enter")
            if line:
                self.page.keyboard.insert_text(line)

    def _post(self, button):
        with self.page.expect_response(
            lambda res: _platform_response(res, POST, "POST"), timeout=25000,
        ) as captured:
            button.click(timeout=10000)
        return _payload(captured.value)

    def sync(self, content: ImageText, draft_id: str | None) -> RemoteDraft:
        title = content.title.strip()
        body = content.body.replace("\r\n", "\n").strip()
        try:
            if draft_id:
                self._open_draft(draft_id)
            else:
                # The SPA generates a fresh local_ ID for this navigation.
                self.page.goto(EDITOR + "/draft/image_text/", wait_until="domcontentloaded", timeout=20000)
                self.page.wait_for_url(re.compile(r"/draft/image_text/local_[A-Za-z0-9_]+"), timeout=12000)
                if not re.fullmatch(r"/creator/editor/draft/image_text/local_[A-Za-z0-9_]+",
                                    _editor_path(self.page)):
                    raise PlatformRejected("无法打开全新的小黑盒图文编辑器")
            self._fill(TITLE, title)
            self._fill(BODY, body)
            images = self._replace_images(content)
            if (self._text(TITLE) != title or self._text(BODY) != body or
                    len(images) != len(content.images)):
                raise PlatformRejected("小黑盒编辑器中的内容与本地稿件不一致")
        except PlatformRejected:
            raise
        except Exception as error:
            raise PlatformRejected("小黑盒编辑器或图片上传未就绪，草稿尚未提交") from error

        payload = self._post(self.page.locator(SAVE))
        _check_write(payload)
        saved_id = _id(payload) or _id(payload.get("result")) or draft_id
        if not saved_id or (draft_id and saved_id != draft_id):
            raise ValueError("无法确认远端草稿 ID")
        try:
            navigation = self._open_draft(saved_id, verify_box=True)
            if self._text(TITLE) != title or self._text(BODY) != body or self._image_urls() != images:
                raise ValueError("回读内容与同步内容不一致")
        except Exception as error:
            raise DraftReadbackError(saved_id) from error
        self.ready_id = saved_id
        return RemoteDraft(saved_id, self.page.url, _frame_policy(navigation))

    def submit(self, draft_id: str) -> PublishReceipt:
        if draft_id != self.ready_id or _editor_path(self.page) != f"/creator/editor/edit/image_text/{draft_id}":
            raise PlatformRejected("当前编辑器与已同步的草稿不一致")
        button = self.page.locator(PUBLISH).filter(has_text=re.compile(r"^\s*发布\s*$"))
        if not button.is_enabled(timeout=5000):
            raise PlatformRejected("小黑盒发布按钮不可用")
        payload = self._post(button)
        _check_write(payload)
        link_id = _id(payload) or _id(payload.get("result")) or draft_id
        receipt = _receipt(payload, link_id)
        if receipt.state != "unknown":
            return receipt
        try:
            works, _ = _read_page(self.page, CREATOR, WORKS)
            result = works.get("result") or {}
            if works.get("status") == "ok":
                for item in result.get("articles", []):
                    if _id(item) == link_id:
                        return _receipt(item, link_id)
        except Exception:
            pass
        return PublishReceipt("unknown")


def _check_write(payload):
    status = payload.get("status")
    if status == "ok":
        return
    message = str(payload.get("msg") or "")
    uncertain = {"", "network_error", "timeout", "server_error", "internal_error"}
    if (isinstance(status, str) and status not in uncertain and
            not re.search(r"超时|网络|服务器|timeout|network|internal error", message, re.I)):
        raise PlatformRejected(message[:160] or "小黑盒拒绝该操作")
    raise ValueError("小黑盒写入结果未知")


def _receipt(payload, link_id):
    result = payload.get("result")
    items = (payload, result) if isinstance(result, dict) else (payload,)
    statuses = [item.get(key) for item in items for key in ("article_state_desc", "status_desc", "msg")]
    if any(status in ("审核中", "待审核", "已提交审核", "发布成功，等待审核") for status in statuses):
        return PublishReceipt("pending_review")
    if any(status in ("发布失败", "审核不通过") for status in statuses):
        return PublishReceipt("failed")
    if any(status in ("已发布", "发布成功") for status in statuses):
        return PublishReceipt("published", ORIGIN + "/app/bbs/link/" + link_id)
    return PublishReceipt("unknown")


def _frame_policy(navigation):
    headers = navigation.headers if navigation else {}
    xfo = headers.get("x-frame-options", "").lower()
    csp = headers.get("content-security-policy", "").lower()
    if xfo.strip() in {"deny", "sameorigin"} or re.search(
        r"(?:^|;)\s*frame-ancestors\s+'(?:none|self)'\s*(?:;|$)", csp
    ):
        return "blocked"
    return "unknown"


def login(timeout, report):
    report("starting", "正在打开小黑盒官方窗口")
    from playwright.sync_api import Error, TimeoutError

    account = {}
    with _browser(headed=True) as page:
        def observe(response):
            if _platform_response(response, IDENTITY):
                try:
                    account.update(_identity(_payload(response)))
                except Exception:
                    pass

        def identity_cookies():
            return {cookie["name"]: cookie["value"]
                    for cookie in page.context.cookies([ORIGIN, "https://api.xiaoheihe.cn"])
                    if cookie["name"] in {"heybox_id", "user_heybox_id", "pkey", "user_pkey"}}

        page.context.on("response", observe)
        try:
            navigation = page.goto(LOGIN_HOME, wait_until="domcontentloaded", timeout=25000)
            if navigation and not navigation.ok:
                raise PlatformUnavailable(f"小黑盒官方网页加载失败（HTTP {navigation.status}）")
            initial_cookies = identity_cookies()
            if not account:
                try:
                    page.locator("button.login-btn").click(timeout=10000)
                    page.locator(".website-login__qr-desc").wait_for(state="visible", timeout=10000)
                except TimeoutError:
                    if not account:
                        raise PlatformUnavailable("无法显示小黑盒官方登录面板，请检查网络或稍后重试")
            report("window_login", "请在小黑盒官方窗口完成登录")
            deadline = time.monotonic() + timeout
            next_probe = 0.0
            while not account and time.monotonic() < deadline:
                page.wait_for_timeout(500)
                if account or time.monotonic() < next_probe:
                    continue
                if (cookies := identity_cookies()) and cookies != initial_cookies:
                    # The login panel may update cookies without calling restore_login.
                    probe = page.context.new_page()
                    try:
                        payload, _ = _read_page(probe, CREATOR, IDENTITY)
                        account.update(_identity(payload))
                    except TimeoutError:
                        pass
                    finally:
                        probe.close()
                    next_probe = time.monotonic() + 8
        except Error:
            if page.is_closed():
                raise PlatformUnavailable("小黑盒登录窗口已关闭，请重试") from None
            raise
    if account:
        report("success", account["name"])
    else:
        report("expired", "等待小黑盒登录超时")
    return bool(account)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["login", "whoami"])
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--status-file")
    args = parser.parse_args()

    def report(state, message):
        if args.status_file:
            from skills.shared.scripts.login_state import write_status
            write_status(args.status_file, state, message)
        print(message, flush=True)

    if args.operation == "login":
        try:
            return 0 if login(args.timeout, report) else 1
        except PlatformUnavailable as error:
            report("error", str(error))
            return 1
        except Exception:
            report("error", "无法打开小黑盒窗口，请检查 Chromium、网络和账号窗口占用")
            return 1
    data = {"loggedIn": False, "name": "", "avatar": ""}
    if _profile().is_dir():
        try:
            with _browser() as page:
                payload, _ = _read_page(page, CREATOR, IDENTITY)
                if account := _identity(payload):
                    data.update(account, loggedIn=True)
        except Exception:
            data["error"] = "无法校验小黑盒会话"
    print(json.dumps(data, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
