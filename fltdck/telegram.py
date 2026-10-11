"""Telegram bot: sends events with action buttons and handles button presses and a few commands.

Uses long polling (getUpdates), so nothing on this Mac needs to be reachable from the internet.
Only the configured chat is served. Buttons carry a random single-use token (Telegram limits
callback data to 64 bytes); the token maps to an action server-side and expires after 48 hours.

A bot's updates can only be consumed by one program. Give fltdck its own bot (not Hermes's).
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

API = "https://api.telegram.org"
ACTION_TTL = 48 * 3600


class TelegramError(Exception):
    pass


class Bot:
    def __init__(self, token: str, http: Callable[[str, dict, float], dict] | None = None):
        self.token = token
        self._http = http or self._post

    def _post(self, url: str, payload: dict, timeout: float) -> dict:
        data = json.dumps(payload).encode()
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read())
            except ValueError:
                return {"ok": False, "error_code": e.code, "description": str(e)}

    def call(self, method: str, http_timeout: float = 20, **payload) -> dict:
        res = self._http(f"{API}/bot{self.token}/{method}", payload, http_timeout)
        if not res.get("ok"):
            raise TelegramError(f"{res.get('error_code', '')} {res.get('description', 'Telegram error')}".strip())
        return res["result"]


class TelegramService:
    def __init__(self, state_path: Path, actions: dict[str, Callable[[dict], str]],
                 commands: dict[str, Callable[[str], str]], http=None):
        self.state_path = state_path
        self.actions = actions            # name -> fn(params) -> result text
        self.commands = commands          # "/status" -> fn(arg) -> reply text
        self.http = http
        self.lock = threading.Lock()
        self.pending: dict[str, dict] = {}  # token -> {action, params, expires}
        self.offset = 0
        self.status: dict = {"polling": False, "error": None, "bot": None}
        self._stop = threading.Event()
        self.cfg = self._load()

    # --- config
    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"bot_token": None, "chat_id": None, "chat_name": None, "enabled": False, "events": None}

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.cfg, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)  # holds the bot token
        tmp.replace(self.state_path)

    def public(self) -> dict:
        t = self.cfg.get("bot_token")
        return {"configured": bool(t), "token_hint": f"…{t[-4:]}" if t else None, "chat_id": self.cfg.get("chat_id"),
                "chat_name": self.cfg.get("chat_name"), "enabled": bool(self.cfg.get("enabled")),
                "events": self.cfg.get("events"), **self.status}

    def bot(self) -> Bot:
        if not self.cfg.get("bot_token"):
            raise TelegramError("No bot token set")
        return Bot(self.cfg["bot_token"], self.http)

    def set_token(self, token: str) -> dict:
        me = Bot(token.strip(), self.http).call("getMe")
        with self.lock:
            self.cfg.update(bot_token=token.strip(), chat_id=None, chat_name=None)
            self.status["bot"] = me.get("username")
            self._save()
        return {"bot": me.get("username")}

    def update(self, **fields) -> dict:
        with self.lock:
            for k in ("enabled", "events"):
                if k in fields and fields[k] is not None:
                    self.cfg[k] = fields[k]
            self._save()
        return self.public()

    def detect_chat(self) -> dict:
        """Find the private chat of whoever last messaged the bot. The user confirms before it's saved."""
        updates = self.bot().call("getUpdates", offset=self.offset)
        for u in reversed(updates):
            msg = u.get("message") or {}
            chat = msg.get("chat") or {}
            if chat.get("type") == "private":
                name = " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")])) or chat.get("username")
                return {"chat_id": chat["id"], "name": name, "username": chat.get("username")}
        raise TelegramError("No message found. Send any message to your bot in Telegram, then try again.")

    def set_chat(self, chat_id: int, name: str | None) -> dict:
        with self.lock:
            self.cfg.update(chat_id=int(chat_id), chat_name=name, enabled=True)
            self._save()
        self.send("fltdck is connected. You'll get alerts here; try /status, /hosts or /rc <repo>.")
        return self.public()

    # --- sending
    def _register(self, action: str, params: dict) -> str:
        token = secrets.token_urlsafe(12)
        with self.lock:
            now = time.time()
            self.pending = {k: v for k, v in self.pending.items() if v["expires"] > now}
            self.pending[token] = {"action": action, "params": params, "expires": now + ACTION_TTL}
        return f"rd:{token}"

    def keyboard(self, buttons: list[dict]) -> dict | None:
        rows = []
        for b in buttons:
            if b.get("url"):
                rows.append([{"text": b["label"], "url": b["url"]}])
            elif b.get("action"):
                rows.append([{"text": b["label"], "callback_data": self._register(b["action"], b.get("params", {}))}])
        return {"inline_keyboard": rows} if rows else None

    def send(self, text: str, buttons: list[dict] | None = None) -> dict | None:
        if not self.cfg.get("chat_id"):
            return None
        payload = {"chat_id": self.cfg["chat_id"], "text": text[:4000], "disable_web_page_preview": True}
        kb = self.keyboard(buttons or [])
        if kb:
            payload["reply_markup"] = kb
        return self.bot().call("sendMessage", **payload)

    def wants(self, event_type: str) -> bool:
        if not (self.cfg.get("enabled") and self.cfg.get("chat_id")):
            return False
        if event_type == "fltdck.test":
            return True
        chosen = self.cfg.get("events")
        from .events import DEFAULT_WEBHOOK_EVENTS
        return event_type in (chosen if chosen is not None else DEFAULT_WEBHOOK_EVENTS)

    def notify(self, event: dict, buttons: list[dict]) -> None:
        if not self.wants(event["type"]):
            return
        try:
            self.send(f"{event['title']}\n\n{event['text']}", buttons)
            self.status["error"] = None
        except (TelegramError, OSError) as e:
            self.status["error"] = f"send failed: {e}"

    # --- receiving
    def handle_update(self, u: dict) -> None:
        chat_id = self.cfg.get("chat_id")
        cq = u.get("callback_query")
        if cq:
            from_chat = ((cq.get("message") or {}).get("chat") or {}).get("id")
            if not chat_id or from_chat != chat_id:
                self.bot().call("answerCallbackQuery", callback_query_id=cq["id"], text="Not authorized")
                return
            data = cq.get("data") or ""
            with self.lock:
                entry = self.pending.pop(data[3:], None) if data.startswith("rd:") else None
            if not entry or entry["expires"] < time.time():
                result = "This button has expired or was already used."
            else:
                fn = self.actions.get(entry["action"])
                try:
                    result = fn(entry["params"]) if fn else "Unknown action"
                except Exception as e:  # report failures back to the phone
                    result = f"Failed: {e}"
            self.bot().call("answerCallbackQuery", callback_query_id=cq["id"], text=result[:190])
            msg = cq.get("message") or {}
            if msg.get("message_id"):
                self.bot().call("sendMessage", chat_id=chat_id, text=result[:4000],
                                reply_to_message_id=msg["message_id"], disable_web_page_preview=True)
            return
        msg = u.get("message") or {}
        if not chat_id or (msg.get("chat") or {}).get("id") != chat_id:
            return  # ignore strangers entirely
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return
        cmd, _, arg = text.partition(" ")
        fn = self.commands.get(cmd.split("@")[0].lower())
        reply = fn(arg.strip()) if fn else "Commands: " + ", ".join(sorted(self.commands))
        self.send(reply)

    def run_forever(self) -> None:
        while not self._stop.is_set():
            if not (self.cfg.get("bot_token") and self.cfg.get("chat_id") and self.cfg.get("enabled")):
                self.status["polling"] = False
                self._stop.wait(5)
                continue
            try:
                self.status["polling"] = True
                # long poll: Telegram holds the request up to 25s until something arrives
                updates = self.bot().call("getUpdates", http_timeout=35, offset=self.offset, timeout=25)
                for u in updates:
                    self.offset = max(self.offset, u["update_id"] + 1)
                    try:
                        self.handle_update(u)
                    except (TelegramError, OSError) as e:
                        self.status["error"] = str(e)
                self.status["error"] = None
            except TelegramError as e:
                msg = str(e)
                if msg.startswith("409"):
                    msg = ("Another program is reading this bot's updates (Hermes, n8n, or a second fltdck). "
                           "Create a separate bot for fltdck with @BotFather.")
                self.status["error"] = msg
                self._stop.wait(30)
            except OSError as e:
                self.status["error"] = f"network: {e}"
                self._stop.wait(15)

    def stop(self) -> None:
        self._stop.set()
