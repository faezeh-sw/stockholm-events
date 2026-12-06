from __future__ import annotations

import logging
import os
import time

import requests

log = logging.getLogger(__name__)


def _cfg() -> dict:
    """Non-secret Telegram settings (group and topic ids) from config.yaml. Environment variables override them."""
    try:
        import yaml
        from pathlib import Path
        return (yaml.safe_load((Path(__file__).resolve().parent.parent / "config.yaml").read_text(encoding="utf-8")) or {}).get("telegram", {})
    except Exception:
        return {}


def _env(name: str) -> str:
    """An environment value without the whitespace, newline or quotes that copy-pasting secrets often adds."""
    return (os.environ.get(name) or "").strip().strip("\"'").strip()


class TelegramError(RuntimeError):
    pass


class Telegram:
    def __init__(self, token: str, chat_id: str, thread_id: int | None = None):
        self.base = f"https://api.telegram.org/bot{token}"
        self.chat_id = chat_id
        self.thread_id = thread_id      # forum topic inside a group, if any

    @classmethod
    def from_env(cls, admin: bool = False, test: bool = False, audience: str | None = None) -> "Telegram":
        token = _env("TELEGRAM_BOT_TOKEN")
        thread = None
        if admin:
            chat = _env("TELEGRAM_ADMIN_CHAT_ID")
        elif test:
            chat = _env("TELEGRAM_TEST_CHANNEL_ID") or _env("TELEGRAM_ADMIN_CHAT_ID")
        elif _env("TELEGRAM_GROUP_ID") or _cfg().get("group_id"):
            chat = _env("TELEGRAM_GROUP_ID") or str(_cfg()["group_id"])
            aud = (audience or "fun").lower()
            raw = _env(f"TELEGRAM_THREAD_{aud.upper()}") or _cfg().get(f"thread_{aud}")
            thread = int(raw) if raw else None
        else:
            chat = _env("TELEGRAM_CHANNEL_ID")
        if not token or not chat:
            raise TelegramError("TELEGRAM_BOT_TOKEN / chat id not configured in .env")
        return cls(token, chat, thread)

    def _thread(self) -> dict:
        return {"message_thread_id": self.thread_id} if self.thread_id else {}

    def _call(self, method: str, **params) -> dict:
        for attempt in range(5):
            r = requests.post(f"{self.base}/{method}", json=params, timeout=30)
            data = r.json()
            if data.get("ok"):
                return data["result"]
            if r.status_code == 429:
                time.sleep(data.get("parameters", {}).get("retry_after", 5) + 1)
                continue
            if "message is not modified" in data.get("description", ""):
                return {}
            raise TelegramError(f"{method}: {data.get('description')}")
        raise TelegramError(f"{method}: rate limited too long")

    def send(self, text: str, silent: bool = False) -> int:
        res = self._call("sendMessage", chat_id=self.chat_id, text=text, parse_mode="HTML",
                         link_preview_options={"is_disabled": True}, disable_notification=silent, **self._thread())
        time.sleep(1.1)       # stay well below the per-chat flood limit
        return res["message_id"]

    def edit(self, message_id: int, text: str) -> None:
        self._call("editMessageText", chat_id=self.chat_id, message_id=message_id, text=text, parse_mode="HTML",
                   link_preview_options={"is_disabled": True})

    def delete(self, message_id: int) -> bool:
        """True when the message is gone afterwards (deleted now, or it was already deleted)."""
        try:
            self._call("deleteMessage", chat_id=self.chat_id, message_id=message_id)
            return True
        except TelegramError as exc:
            if "not found" in str(exc).lower():
                return True
            log.warning("delete failed: %s", exc)
            return False

    def send_photo(self, photo_url: str, caption: str) -> int:
        res = self._call("sendPhoto", chat_id=self.chat_id, photo=photo_url, caption=caption[:1024], parse_mode="HTML", **self._thread())
        time.sleep(1.1)
        return res["message_id"]

    def pin(self, message_id: int) -> None:
        self._call("pinChatMessage", chat_id=self.chat_id, message_id=message_id, disable_notification=True)


def diagnose() -> list[str]:
    """Safe checks of everything the Monday post needs. Prints facts, never a secret, and posts nothing."""
    raw = os.environ.get("TELEGRAM_BOT_TOKEN") or ""
    out = [f"bot token: present={bool(raw)}, length={len(raw)}, had stray whitespace/quotes={raw != _env('TELEGRAM_BOT_TOKEN')}"]
    tok = _env("TELEGRAM_BOT_TOKEN")
    if not tok:
        return out + ["PROBLEM: TELEGRAM_BOT_TOKEN is empty in this environment (check the GitHub secret name and value)"]

    def call(method: str, **p) -> dict:
        try:
            return requests.post(f"https://api.telegram.org/bot{tok}/{method}", json=p, timeout=30).json()
        except Exception as exc:
            return {"ok": False, "description": f"{type(exc).__name__}: {str(exc)[:120]}"}
    me = call("getMe")
    out.append(f"getMe: {'OK @' + me['result']['username'] if me.get('ok') else 'FAILED: ' + str(me.get('description'))}")
    if not me.get("ok"):
        return out + ["PROBLEM: Telegram rejected the token (wrong value, or the bot token was regenerated in BotFather)"]
    gid = _env("TELEGRAM_GROUP_ID") or _cfg().get("group_id")
    g = call("getChat", chat_id=gid)
    out.append(f"group {gid}: {'OK ' + str(g['result'].get('title')) if g.get('ok') else 'FAILED: ' + str(g.get('description'))}")
    cm = call("getChatMember", chat_id=gid, user_id=me["result"]["id"])
    out.append(f"bot in group: {(cm.get('result') or {}).get('status') or cm.get('description')}")
    for aud in ("fun", "professional"):
        tid = _env(f"TELEGRAM_THREAD_{aud.upper()}") or _cfg().get(f"thread_{aud}")
        a = call("sendChatAction", chat_id=gid, message_thread_id=int(tid), action="typing") if tid else {"ok": False, "description": "no thread id"}
        out.append(f"topic {aud} (thread {tid}): {'OK' if a.get('ok') else 'FAILED: ' + str(a.get('description'))}")
    adm = _env("TELEGRAM_ADMIN_CHAT_ID")
    a = call("sendChatAction", chat_id=adm, action="typing") if adm else {"ok": False, "description": "TELEGRAM_ADMIN_CHAT_ID is empty"}
    out.append(f"admin chat: {'OK' if a.get('ok') else 'FAILED: ' + str(a.get('description'))}")
    return out
