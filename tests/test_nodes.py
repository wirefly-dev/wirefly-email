"""Email send and Email in against the fake mail server (tests/fake_mail.py)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fake_mail import make_box, serve, stop
from pydantic import ValidationError
from wirefly.testing import NodeHarness

import email_nodes
from email_nodes import EmailIn, EmailSend, addresses, parse_mail


@pytest.fixture
async def mail():
    box = make_box()
    box["smtp"], box["imap"] = await serve(box)
    yield box
    await stop(box)


def sender(box: dict, **config: Any) -> NodeHarness:
    cfg = {"host": "127.0.0.1", "port": box["smtp"], "security": "none", "user": "me@example.com", "password": "secret"}
    return NodeHarness(EmailSend, {**cfg, **config})


async def receiver(box: dict, monkeypatch, **config: Any) -> NodeHarness:
    monkeypatch.setattr(EmailIn, "_loop", lambda self: asyncio.sleep(0))  # checks are called by the tests
    cfg = {"host": "127.0.0.1", "port": box["imap"], "security": "none", "user": "me@example.com", "password": "secret"}
    h = NodeHarness(EmailIn, {**cfg, **config})
    await h.start()
    return h


def test_addresses() -> None:
    assert addresses("a@x.fr, Bob <b@y.fr>", "to") == ["a@x.fr", "b@y.fr"]
    assert addresses(["a@x.fr"], "to") == ["a@x.fr"]
    for bad in ("not an address", 3, ["a@x.fr", 1]):
        with pytest.raises(ValueError):
            addresses(bad, "to")


async def test_send_then_receive(mail, monkeypatch) -> None:
    s = sender(mail, to="me@example.com", sender="Wirefly <home@example.com>")
    await s.start()
    await s.input({
        "payload": "The door is open",
        "topic": "Alert",
        "html": "<b>The door is open</b>",
        "attachments": [{"filename": "log.txt", "content": "line 1"}],
    })  # fmt: skip
    [(_, out)] = s.sent
    assert out["email"]["to"] == ["me@example.com"] and s.status["color"] == "green"
    assert mail["mails"][0]["from"] == "home@example.com"

    r = await receiver(mail, monkeypatch)
    assert await r.node.check() == 1
    [(_, m)] = r.sent
    assert (m["payload"], m["topic"], m["from"], m["from_name"]) == (
        "The door is open",
        "Alert",
        "home@example.com",
        "Wirefly",
    )
    assert (
        "<b>" in m["html"]
        and m["attachments"][0]["filename"] == "log.txt"
        and m["attachments"][0]["content"] == b"line 1"
    )
    assert await r.node.check() == 0  # read: not sent twice


async def test_msg_overrides_and_recipients(mail) -> None:
    s = sender(mail, to="me@example.com")
    await s.start()
    await s.input(
        {"payload": 42, "to": ["a@example.com"], "cc": "b@example.com", "bcc": "c@example.com", "subject": "S"}
    )
    assert mail["mails"][0]["to"] == ["a@example.com", "b@example.com", "c@example.com"]
    raw = mail["mails"][0]["raw"]
    assert b"Subject: S" in raw and b"c@example.com" not in raw.split(b"\r\n\r\n")[0]  # Bcc stays hidden


@pytest.mark.parametrize(
    ("msg", "cfg", "error", "exc"),
    [
        ({"payload": "x"}, {}, "no recipient", ValueError),
        ({"payload": b"x", "to": "a@b.c"}, {}, "the text of the mail", ValueError),
        ({"payload": "x", "to": "a@b.c", "attachments": "x"}, {}, "attachments", ValueError),
        ({"payload": "x", "to": "a@b.c", "attachments": [{"filename": 1}]}, {}, "attachments", ValueError),
        ({"payload": "x", "to": "a@b.c", "html": 3}, {}, "html", ValueError),
        ({"payload": "x", "to": "a@b.c"}, {"user": "", "sender": ""}, "no sender", ValueError),
        ({"payload": "x", "to": "nobody@example.com"}, {}, "recipient refused", ValueError),
        ({"payload": "x", "to": "a@b.c"}, {"password": "wrong"}, "refused the user or the password", PermissionError),
    ],
)
async def test_send_errors(mail, msg: dict, cfg: dict, error: str, exc: type) -> None:
    s = sender(mail, **cfg)
    await s.start()
    with pytest.raises(exc, match=error):
        await s.input(msg)


async def test_send_unreachable() -> None:
    s = NodeHarness(EmailSend, {"host": "127.0.0.1", "port": 9, "security": "none", "to": "a@b.c", "sender": "x@y.z"})
    await s.start()
    with pytest.raises(ConnectionError, match="cannot reach 127.0.0.1:9"):
        await s.input({"payload": "x"})
    assert s.status["color"] == "red"


async def test_receive_only_some_senders(mail, monkeypatch) -> None:
    for frm in ("boss@example.com", "spam@example.com"):
        s = sender(mail, to="me@example.com", sender=frm)
        await s.start()
        await s.input({"payload": f"from {frm}"})
    r = await receiver(mail, monkeypatch, senders="Boss <BOSS@example.com>")
    assert await r.node.check() == 1 and r.sent[0][1]["from"] == "boss@example.com"
    assert [m["seen"] for m in mail["mails"]] == [True, False]  # the other one stays unread


async def test_receive_errors(mail, monkeypatch) -> None:
    r = await receiver(mail, monkeypatch, password="wrong")
    with pytest.raises(PermissionError, match="refused"):
        await r.node.check()
    r = await receiver(mail, monkeypatch, folder="Archive")
    with pytest.raises(LookupError, match="no folder 'Archive'"):
        await r.node.check()
    r = await receiver(mail, monkeypatch, port=9)
    with pytest.raises(ConnectionError, match="cannot reach"):
        await r.node.check()


async def test_failed_check_is_red_and_retried(mail, monkeypatch) -> None:
    h = NodeHarness(
        EmailIn,
        {"host": "127.0.0.1", "port": mail["imap"], "security": "none", "user": "me@example.com", "password": "wrong"},
    )
    await h.start()  # the first check runs at once
    for _ in range(50):
        if h.status:
            break
        await asyncio.sleep(0.02)
    assert h.status["color"] == "red" and "PermissionError" in h.status["text"]
    await h.stop()


def test_big_attachment_is_named_not_kept(monkeypatch) -> None:
    monkeypatch.setattr(email_nodes, "MAX_ATTACHMENT", 3)
    raw = (
        b"From: a@b.c\r\nSubject: s\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=X\r\n\r\n"
        b"--X\r\nContent-Type: text/plain\r\n\r\nhi\r\n"
        b"--X\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename=a.pdf\r\n\r\n12345\r\n--X--\r\n"
    )
    m = parse_mail(raw)
    assert (
        m["payload"] == "hi" and m["attachments"][0]["filename"] == "a.pdf" and m["attachments"][0]["content"] is None
    )


@pytest.mark.parametrize("cfg", [{"senders": "nope"}, {"poll": 1}, {"security": "tls"}])
def test_bad_config(cfg: dict) -> None:
    with pytest.raises(ValidationError):
        EmailIn.Config(**cfg)
