import os
import json
import stat

import pytest

from fltdck.telegram import TelegramError, TelegramService


class FakeTelegram:
    def __init__(self):
        self.sent = []
        self.answers = []
        self.updates = []

    def __call__(self, url, payload, timeout):
        method = url.rsplit("/", 1)[-1]
        if method == "getMe":
            return {"ok": True, "result": {"username": "fltdck_bot"}} if "bad" not in url else \
                {"ok": False, "error_code": 401, "description": "Unauthorized"}
        if method == "getUpdates":
            return {"ok": True, "result": self.updates}
        if method == "sendMessage":
            self.sent.append(payload)
            return {"ok": True, "result": {"message_id": len(self.sent)}}
        if method == "answerCallbackQuery":
            self.answers.append(payload)
            return {"ok": True, "result": True}
        return {"ok": False, "description": f"unexpected {method}"}


@pytest.fixture
def svc(tmp_path):
    tg = FakeTelegram()
    ran = []
    s = TelegramService(tmp_path / "tg.json",
                        actions={"fetch_all": lambda p: ran.append(("fetch", p)) or "Fetching all remotes…"},
                        commands={"/status": lambda a: "all good"}, http=tg)
    s.set_token("123:SECRET")
    tg.updates = [{"update_id": 1, "message": {"chat": {"id": 42, "type": "private", "first_name": "Alex"}, "text": "hi"}}]
    found = s.detect_chat()
    s.set_chat(found["chat_id"], found["name"])
    return s, tg, ran


def test_setup_saves_privately_and_masks_token(svc, tmp_path):
    s, tg, _ = svc
    assert s.public()["chat_name"] == "Alex" and s.public()["token_hint"] == "…CRET"
    assert "SECRET" not in json.dumps(s.public())
    mode = (tmp_path / "tg.json").stat().st_mode
    if os.name != "nt":  # Windows has no POSIX modes; the file lives in the per-user AppData folder
        assert not mode & (stat.S_IRGRP | stat.S_IROTH)
    assert "connected" in tg.sent[-1]["text"]


def test_bad_token_rejected(tmp_path):
    s = TelegramService(tmp_path / "tg.json", {}, {}, http=FakeTelegram())
    with pytest.raises(TelegramError, match="401"):
        s.set_token("bad-token")


def test_button_press_runs_once_for_owner_only(svc):
    s, tg, ran = svc
    s.notify({"type": "repo.behind", "title": "Behind remote: x", "text": "..."},
             [{"label": "Fetch all", "action": "fetch_all", "params": {"why": "behind"}},
              {"label": "Open", "url": "https://github.com/x"}])
    kb = tg.sent[-1]["reply_markup"]["inline_keyboard"]
    data = kb[0][0]["callback_data"]
    assert data.startswith("rd:") and len(data.encode()) <= 64 and kb[1][0]["url"]

    s.handle_update({"callback_query": {"id": "q0", "data": data, "message": {"chat": {"id": 999}, "message_id": 5}}})
    assert tg.answers[-1]["text"] == "Not authorized" and ran == []

    s.handle_update({"callback_query": {"id": "q1", "data": data, "message": {"chat": {"id": 42}, "message_id": 5}}})
    assert ran == [("fetch", {"why": "behind"})] and "Fetching" in tg.answers[-1]["text"]
    s.handle_update({"callback_query": {"id": "q2", "data": data, "message": {"chat": {"id": 42}, "message_id": 5}}})
    assert "expired or was already used" in tg.answers[-1]["text"] and len(ran) == 1


def test_commands_only_from_owner(svc):
    s, tg, _ = svc
    n = len(tg.sent)
    s.handle_update({"message": {"chat": {"id": 7}, "text": "/status"}})
    assert len(tg.sent) == n                                                  # stranger ignored
    s.handle_update({"message": {"chat": {"id": 42}, "text": "/status@fltdck_bot"}})
    assert tg.sent[-1]["text"] == "all good"
    s.handle_update({"message": {"chat": {"id": 42}, "text": "/nope"}})
    assert "Commands:" in tg.sent[-1]["text"]


def test_event_filter(svc):
    s, tg, _ = svc
    n = len(tg.sent)
    s.notify({"type": "repo.uncommitted", "title": "t", "text": "x"}, [])      # off by default
    assert len(tg.sent) == n
    s.update(events=["repo.uncommitted"])
    s.notify({"type": "repo.uncommitted", "title": "t", "text": "x"}, [])
    assert len(tg.sent) == n + 1
    s.update(enabled=False)
    s.notify({"type": "fltdck.test", "title": "t", "text": "x"}, [])
    assert len(tg.sent) == n + 1
