"""Durable orchestration for explicit Heybox image-text operations."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import ContextManager, Iterator, Literal, Protocol
from urllib.parse import urlsplit


class PlatformUnavailable(Exception):
    """No verified authorized platform session is available."""


class PlatformRejected(Exception):
    """The platform positively rejected the operation before accepting a write."""


class DraftReadbackError(Exception):
    """The platform returned a draft ID, but its readback could not be verified."""

    def __init__(self, draft_id: str):
        super().__init__(draft_id)
        self.draft_id = draft_id


@dataclass(frozen=True)
class ImageText:
    title: str
    body: str
    images: tuple[Path, ...]
    tags: str


@dataclass(frozen=True)
class RemoteDraft:
    id: str
    preview_url: str
    iframe: Literal["unknown", "blocked", "supported"] = "unknown"


@dataclass(frozen=True)
class PublishReceipt:
    state: Literal["published", "pending_review", "failed", "unknown"]
    url: str = ""


class Session(Protocol):
    account_id: str

    def sync(self, content: ImageText, draft_id: str | None) -> RemoteDraft:
        """Save via the authorized session and verify the draft by reading it back."""

    def submit(self, draft_id: str) -> PublishReceipt:
        """Submit once and classify the platform's response."""


def open_session() -> ContextManager[Session]:
    from easel.heybox_browser import open_session as browser_session

    return browser_session()


def _platform_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and parsed.netloc in {"www.xiaoheihe.cn", "xiaoheihe.cn"}


@contextmanager
def _database(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, isolation_level="IMMEDIATE")) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS heybox_drafts (
                account_id TEXT NOT NULL,
                local_draft_id TEXT NOT NULL,
                remote_draft_id TEXT,
                state TEXT NOT NULL,
                result TEXT NOT NULL,
                PRIMARY KEY (account_id, local_draft_id)
            )
        """)
        yield db


def operate(
    path: Path,
    session_context: ContextManager[Session],
    account_id: str,
    local_draft_id: str,
    content: ImageText,
    publish: bool,
) -> tuple[dict, bool]:
    """Return a result and whether this call newly confirmed publication."""
    key = (account_id, local_draft_id)

    def save(state: str, result: dict, remote_id: str | None) -> dict:
        with _database(path) as db:
            db.execute(
                """UPDATE heybox_drafts SET state=?, result=?, remote_draft_id=?
                   WHERE account_id=? AND local_draft_id=?""",
                (state, json.dumps(result), remote_id, *key),
            )
        return result

    with session_context as session:
        if session.account_id != account_id:
            raise PlatformUnavailable("当前小黑盒授权账号与所选账号不一致")

        unknown_sync = {"state": "unknown", "stage": "preview", "retryable": False,
                        "message": "草稿同步结果未确认，请先核对小黑盒草稿箱"}
        with _database(path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT remote_draft_id, state, result FROM heybox_drafts
                   WHERE account_id=? AND local_draft_id=?""", key,
            ).fetchone()
            remote_id = row[0] if row else None
            if row and row[1] in {"published", "pending_review", "submit_unknown", "syncing"}:
                return json.loads(row[2]), False
            db.execute(
                """INSERT INTO heybox_drafts VALUES (?, ?, ?, 'syncing', ?)
                   ON CONFLICT(account_id, local_draft_id)
                   DO UPDATE SET state=excluded.state, result=excluded.result""",
                (*key, remote_id, json.dumps(unknown_sync)),
            )

        try:
            draft = session.sync(content, remote_id)
            if (not draft.id or draft.id.startswith("local_") or
                    (remote_id and remote_id != draft.id) or not _platform_url(draft.preview_url)):
                raise ValueError("Unverified remote draft")
        except PlatformRejected as error:
            result = {"state": "failed", "stage": "preview", "retryable": True,
                      "message": str(error) or "小黑盒拒绝保存草稿"}
            return save("failed", result, remote_id), False
        except DraftReadbackError as error:
            result = dict(unknown_sync, retryable=True, remoteDraftId=error.draft_id)
            return save("failed", result, error.draft_id), False
        except Exception:
            # An uncertain create may already have allocated a draft.
            if remote_id:
                result = dict(unknown_sync, retryable=True)
                return save("failed", result, remote_id), False
            return unknown_sync, False

        if not publish:
            result = {"state": "preview_ready", "remoteDraftId": draft.id,
                      "previewUrl": draft.preview_url, "iframe": draft.iframe}
            return save("ready", result, draft.id), False

        # Persist the submission barrier before clicking submit. Process loss and
        # caller timeouts both leave it in place for subsequent requests.
        unknown_publish = {"state": "unknown", "stage": "publish", "retryable": False,
                           "remoteDraftId": draft.id,
                           "message": "提交结果未确认，请先核对小黑盒作品列表"}
        save("submit_unknown", unknown_publish, draft.id)
        try:
            receipt = session.submit(draft.id)
        except PlatformRejected as error:
            receipt = PublishReceipt("failed")
            message = str(error)
        except Exception:
            return unknown_publish, False
        else:
            message = ""
        if receipt.state not in {"published", "pending_review", "failed"}:
            return unknown_publish, False
        result = {"state": receipt.state, "stage": "publish", "remoteDraftId": draft.id,
                  "retryable": receipt.state == "failed"}
        if message:
            result["message"] = message
        if receipt.url and _platform_url(receipt.url):
            result["url"] = receipt.url
        return save(receipt.state, result, draft.id), receipt.state == "published"
