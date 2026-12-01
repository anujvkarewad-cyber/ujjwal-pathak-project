"""Telegram alerts + inbox unread contract.

Production bug (01-Dec-2026): the Messages page's "Send Test" died with
`NameError: name '_send_telegram_message' is not defined` — the router called
two helpers (`_send_telegram_message`, `_fire_telegram_if_enabled`) that were
never written, so Telegram alerts could never fire. The left-nav sidebar and
the inbox page also read `unreadCount` while /api/messages/inbox only returned
`unreadForMentor`, so every pending-message badge stayed at 0.
"""
import asyncio

from db import STUDENT_MESSAGES, get_db


def _run(coro):
    return asyncio.run(coro)


def test_telegram_test_requires_saved_config(client, mentor_headers):
    """No config -> 400 with a helpful message, never a 500 NameError."""
    res = client.post("/api/messages/telegram-alert-test", headers=mentor_headers)
    assert res.status_code == 400, res.text
    assert "Save your Telegram Bot Token" in res.json()["detail"]


def test_telegram_test_sends_via_helper(client, mentor_headers, monkeypatch):
    import routers.messages as messages_mod

    sent = {}

    async def fake_send(token, chat_id, text):
        sent.update(token=token, chat_id=chat_id, text=text)
        return True, "Sent"

    monkeypatch.setattr(messages_mod, "_send_telegram_message", fake_send)
    _run(get_db()["mentor_settings"].insert_one({
        "key": "telegram_alert",
        "chatId": "8098086720",
        "botToken": "tok-123",
        "enabled": True,
    }))

    res = client.post("/api/messages/telegram-alert-test", headers=mentor_headers)
    assert res.status_code == 200, res.text
    assert res.json()["ok"] is True
    assert sent["token"] == "tok-123"
    assert sent["chat_id"] == "8098086720"
    assert "Test Alert" in sent["text"]


def test_telegram_test_maps_sender_failure_to_502(client, mentor_headers, monkeypatch):
    import routers.messages as messages_mod

    async def fake_send(token, chat_id, text):
        return False, "HTTP 403"

    monkeypatch.setattr(messages_mod, "_send_telegram_message", fake_send)
    _run(get_db()["mentor_settings"].insert_one({
        "key": "telegram_alert", "chatId": "1", "botToken": "t", "enabled": True,
    }))

    res = client.post("/api/messages/telegram-alert-test", headers=mentor_headers)
    assert res.status_code == 502, res.text
    assert "HTTP 403" in res.json()["detail"]


def test_telegram_config_roundtrip(client, mentor_headers):
    _run(get_db()["mentor_settings"].insert_one({
        "key": "telegram_alert",
        "chatId": "8098086720",
        "botToken": "tok-123",
        "enabled": True,
    }))
    res = client.get("/api/messages/telegram-alert-config", headers=mentor_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["chatId"] == "8098086720"
    assert body["hasBotToken"] is True
    assert body["enabled"] is True


def test_fire_telegram_sends_new_message_alert(monkeypatch):
    import routers.messages as messages_mod

    sent = []

    async def fake_send(token, chat_id, text):
        sent.append((token, chat_id, text))
        return True, "Sent"

    class _Settings:
        async def find_one(self, flt):
            return {"key": "telegram_alert", "enabled": True, "botToken": "T", "chatId": "C"}

    class _DB:
        def __getitem__(self, name):
            assert name == "mentor_settings"
            return _Settings()

    monkeypatch.setattr(messages_mod, "_send_telegram_message", fake_send)
    _run(messages_mod._fire_telegram_if_enabled(
        _DB(), "Sonam Singhal", "UMP9990", "Last 25 days planner batch", "hello\nworld", 2,
    ))
    assert len(sent) == 1
    token, chat_id, text = sent[0]
    assert token == "T" and chat_id == "C"
    assert "Sonam Singhal" in text and "UMP9990" in text
    assert "Last 25 days planner batch" in text
    assert "(2 unread)" in text
    assert "hello world" in text  # newline flattened for a single-line alert


def test_fire_telegram_skips_when_disabled(monkeypatch):
    import routers.messages as messages_mod

    sent = []

    async def fake_send(token, chat_id, text):
        sent.append(text)
        return True, "Sent"

    class _Settings:
        async def find_one(self, flt):
            return {"key": "telegram_alert", "enabled": False, "botToken": "T", "chatId": "C"}

    class _DB:
        def __getitem__(self, name):
            return _Settings()

    monkeypatch.setattr(messages_mod, "_send_telegram_message", fake_send)
    _run(messages_mod._fire_telegram_if_enabled(_DB(), "X", "UMP1", "B", "hi", 1))
    assert sent == []


def test_inbox_exposes_unread_count_alias(client, mentor_headers):
    """Sidebar + inbox badges read `unreadCount`; the API must carry it."""
    _run(get_db()[STUDENT_MESSAGES].insert_one({
        "studentId": "UMPTEST1",
        "studentName": "Test Student",
        "batch": "After Result Batch 1",
        "unreadForMentor": 3,
        "messages": [
            {"id": "m1", "from": "student", "text": "hello mentor", "at": "2026-12-01T00:00:00+00:00"},
            {"id": "m2", "from": "mentor", "text": "hi!", "at": "2026-12-01T00:01:00+00:00"},
        ],
        "updatedAt": "2026-12-01T00:01:00+00:00",
    }))

    res = client.get("/api/messages/inbox", headers=mentor_headers)
    assert res.status_code == 200
    thread = next(t for t in res.json()["threads"] if t["studentId"] == "UMPTEST1")
    assert thread["unreadCount"] == 3
    assert thread["unreadForMentor"] == 3
    assert thread["batch"] == "After Result Batch 1"
    assert thread["lastMessage"]["text"] == "hi!"
    assert thread["messageCount"] == 2
