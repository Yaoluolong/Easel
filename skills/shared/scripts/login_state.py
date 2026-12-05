#!/usr/bin/env python3
"""login_state.py — 登录状态文件协议（web_publisher / xhs_publish 共用）。

登录 runner 是长流程（起浏览器→出二维码→等扫码→持久化），Web 后端不直接管浏览器，
只**读这个 JSON 文件**判断进度。原子写，避免读到半截。

状态机：starting → qr_ready → [scanned] → [sms_required → verifying] → success | expired | error
（sms_required：扫码后平台风控要求短信验证，runner 等前端回填验证码——见 read_sms_code；
  verifying：已拿到验证码、正在提交校验，前端显示转圈；校验失败会退回 sms_required 让重输）
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

STATES = ("starting", "qr_ready", "window_login", "scanned", "sms_required", "verifying",
          "success", "expired", "error")


def configure_stdio() -> None:
    """让登录日志在 Windows GBK 终端和重定向文件中都能输出中文、emoji。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def read_sms_code(path: str | None) -> str:
    """读并消费一次性短信验证码文件（前端提交后由 Web 后端写入）。

    约定：路径为 outputs/_login/<platform>.code，内容为纯数字验证码。
    读到后立即删除（消费一次），返回验证码；无文件/为空返回 ""。
    """
    if not path or not os.path.exists(path):
        return ""
    try:
        with open(path, encoding="utf-8") as f:
            code = f.read().strip()
    except OSError:
        return ""
    try:
        os.unlink(path)
    except OSError:
        pass
    return code


def write_status(path: str | None, state: str, message: str = "", qr: str = "") -> None:
    """原子写登录状态。path 为空则跳过（CLI 直跑不需要文件时）。"""
    if not path:
        return
    data = {"state": state, "message": message, "qr": qr, "ts": int(time.time())}
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def read_status(path: str) -> dict:
    """读登录状态；不存在或损坏返回 unknown。"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("state") in STATES:
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"state": "unknown", "message": "", "qr": "", "ts": 0}


def wait_in_official_window(context, url, is_authenticated, status_file, timeout, *, poll_ms=1000):
    """Leave the official page interactive and report success after the profile is saved."""
    saved = True
    try:
        page = context.pages[0] if context.pages else context.new_page()
        response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
        if response is not None and response.status >= 400:
            result = ("error", f"官方登录页返回 HTTP {response.status}，请检查网络后重试")
        else:
            write_status(status_file, "window_login", "请在官方浏览器窗口完成登录")
            deadline = time.monotonic() + timeout
            while True:
                pages = context.pages
                if not pages:
                    result = ("error", "登录窗口已关闭，请重试")
                    break
                if is_authenticated(context):
                    result = ("success", "登录成功")
                    break
                if time.monotonic() >= deadline:
                    result = ("expired", "等待官方窗口登录超时，请重试")
                    break
                pages[0].wait_for_timeout(poll_ms)
    except Exception as error:
        kind = type(error).__name__
        message = ("登录窗口已关闭，请重试" if kind == "TargetClosedError"
                   else f"官方登录页无法使用（{kind}），请检查网络后重试")
        result = ("error", message)
    finally:
        try:
            context.close()
        except Exception:
            saved = False
    if not saved and result[0] == "success":
        result = ("error", "浏览器会话保存失败，请重试")
    write_status(status_file, *result)
    return 0 if result[0] == "success" else 1
