"""Email: send mail through SMTP, receive it from an IMAP mailbox."""

from __future__ import annotations

import asyncio
import email
import email.policy
import imaplib
import re
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from typing import Any, ClassVar, Literal

from pydantic import field_validator
from wirefly.node import Field, Msg, Node, SendFn

TIMEOUT = 30.0
MAX_ATTACHMENT = 10 * 1024 * 1024  # bytes of one received attachment kept in the message; bigger ones are named only
MAX_PER_POLL = 20
ADDRESS_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+$")


def addresses(value: Any, what: str) -> list[str]:
    """The addresses of a text ("a@x, Bob <b@y>") or a list; ValueError for anything that is not one."""
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list) and all(isinstance(v, str) for v in value):
        items = value
    else:
        raise ValueError(f"{what}: an address or a list of addresses, got {value!r}")
    out = [addr for _, addr in getaddresses(items) if addr]
    bad = [a for a in out if not ADDRESS_RE.match(a)]
    if bad:
        raise ValueError(f"{what}: {bad[0]!r} is not an email address")
    return out


def _context(security: str) -> ssl.SSLContext | None:
    return ssl.create_default_context() if security != "none" else None


class EmailSend(Node):
    """Sends an email through an SMTP server: text, HTML and attachments.

    ### Inputs
    - `payload` — the text of the mail; bytes or an object are refused.
    - `to`, `cc`, `bcc` — addresses (a text, `"a@x.fr, Bob <b@y.fr>"`, or a list): they replace **To**.
    - `subject` (or `topic`) — the subject, instead of **Subject**.
    - `html` — an HTML version of the mail, shown by mail apps that can.
    - `attachments` — a list of `{"filename": "photo.jpg", "content": <bytes or text>}`.

    ### Outputs
    - **Output** — the message once the server took it, with `msg.email` = `{"to": [...], "message_id"}`.

    ### Configuration
    - **Server** and **Port** — the SMTP server, such as `smtp.gmail.com` and `587`.
    - **Security** — `starttls` (default, port 587), `ssl` (port 465) or `none` (port 25, a local relay).
    - **User** and **Password** — the account; empty for a server that needs none. The password defaults to
      `${EMAIL_PASSWORD}`: keep it in an **Env** node (secret row). Gmail and Outlook want an *app password*.
    - **From** — the sender, such as `Wirefly <home@example.com>`; empty: **User**.
    - **To** and **Subject** — used when the message does not say.

    ### Details
    - A refused login, an unknown recipient or a server out of reach is the node's error, for a Catch node.
    """

    type = "email-send"
    label = "Email send"
    category = "network"
    icon = "mail"
    color = "#c0deed"
    inputs = 1
    outputs = 1
    output_labels: ClassVar[list[str]] = ["sent"]

    class Config(Node.Config):
        host: str = Field(default="smtp.example.com", title="Server", check="required", max_length=255)
        port: int = Field(default=587, ge=1, le=65535, title="Port")
        security: Literal["starttls", "ssl", "none"] = Field(default="starttls", title="Security")
        user: str = Field(default="", title="User", max_length=320)
        password: str = Field(
            default="${EMAIL_PASSWORD}", title="Password", max_length=500, json_schema_extra={"format": "password"}
        )
        sender: str = Field(default="", title="From", max_length=320)
        to: str = Field(default="", title="To", hint="comma-separated", max_length=2000)
        subject: str = Field(default="Wirefly", title="Subject", max_length=500)

    def _build(self, msg: Msg) -> tuple[EmailMessage, list[str]]:
        c = self.config
        text = msg.get("payload")
        if text is None:
            text = ""
        if not isinstance(text, str | int | float) or isinstance(text, bool):
            raise ValueError(f"payload: the text of the mail, got {type(text).__name__}")  # noqa: TRY004 - Wirefly: TypeError means a bug
        to = addresses(msg["to"], "to") if msg.get("to") else addresses(c.to, "To") if c.to else []
        cc = addresses(msg["cc"], "cc") if msg.get("cc") else []
        bcc = addresses(msg["bcc"], "bcc") if msg.get("bcc") else []
        if not to + cc + bcc:
            raise ValueError("no recipient: set To, or msg.to")
        sender = c.sender or c.user
        if not ADDRESS_RE.match(parseaddr(sender)[1]):
            raise ValueError("no sender: set From, or User as an email address")
        subject = msg.get("subject") or msg.get("topic") or c.subject
        if not isinstance(subject, str):
            raise ValueError(f"subject: a text, got {subject!r}")  # noqa: TRY004 - Wirefly: TypeError means a bug
        m = EmailMessage()
        m["From"], m["Subject"] = sender, subject.replace("\n", " ")[:500]
        if to:
            m["To"] = ", ".join(to)
        if cc:
            m["Cc"] = ", ".join(cc)
        m["Message-ID"] = email.utils.make_msgid(domain=parseaddr(sender)[1].split("@")[-1])
        m.set_content(str(text))
        html = msg.get("html")
        if html is not None:
            if not isinstance(html, str):
                raise ValueError(f"html: a text, got {type(html).__name__}")
            m.add_alternative(html, subtype="html")
        files = msg.get("attachments") or []
        if not isinstance(files, list):
            raise ValueError("attachments: a list of {filename, content}")  # noqa: TRY004 - Wirefly: TypeError means a bug
        for f in files:
            if not (
                isinstance(f, dict) and isinstance(f.get("filename"), str) and isinstance(f.get("content"), bytes | str)
            ):
                raise ValueError('attachments: each one {"filename": "a.pdf", "content": <bytes or text>}')  # noqa: TRY004 - Wirefly: TypeError means a bug
            content = f["content"].encode() if isinstance(f["content"], str) else f["content"]
            m.add_attachment(content, maintype="application", subtype="octet-stream", filename=f["filename"])
        return m, to + cc + bcc

    def _send(self, m: EmailMessage, rcpt: list[str]) -> None:
        c = self.config
        ctx = _context(c.security)
        smtp_cls = smtplib.SMTP_SSL if c.security == "ssl" else smtplib.SMTP
        # the machine's name, not smtplib's default getfqdn(): a reverse DNS lookup that can stall seconds
        kwargs: dict[str, Any] = {"timeout": TIMEOUT, "local_hostname": socket.gethostname() or "wirefly"}
        if c.security == "ssl":
            kwargs["context"] = ctx
        try:
            with smtp_cls(c.host, c.port, **kwargs) as s:
                if c.security == "starttls":
                    s.starttls(context=ctx)
                if c.user:
                    s.login(c.user, c.password)
                s.send_message(m, to_addrs=rcpt)
        except smtplib.SMTPAuthenticationError:
            raise PermissionError("the SMTP server refused the user or the password") from None
        except smtplib.SMTPRecipientsRefused as e:
            raise ValueError(f"recipient refused: {', '.join(e.recipients)}") from None
        except smtplib.SMTPException as e:
            raise ConnectionError(f"SMTP: {e}") from None
        except OSError as e:
            raise ConnectionError(f"cannot reach {c.host}:{c.port}: {e}") from None

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        m, rcpt = self._build(msg)
        self.status("blue", "sending…")
        try:
            await asyncio.to_thread(self._send, m, rcpt)
        except Exception:
            self.status("red", "failed")
            raise
        self.status(
            "green",
            f"sent to {rcpt[0]}" + (f" +{len(rcpt) - 1}" if len(rcpt) > 1 else "") + f" · {time.strftime('%H:%M')}",
        )
        await send({**msg, "email": {"to": rcpt, "message_id": m["Message-ID"]}})


def parse_mail(raw: bytes) -> dict[str, Any]:
    """A received mail as a Wirefly message: text, subject, addresses, HTML and attachments."""
    m = email.message_from_bytes(raw, policy=email.policy.default)
    body = m.get_body(preferencelist=("plain",))
    html = m.get_body(preferencelist=("html",))
    files = []
    for part in m.iter_attachments():
        data = part.get_payload(decode=True) or b""
        files.append({
            "filename": part.get_filename() or "attachment",
            "content_type": part.get_content_type(),
            "size": len(data),
            "content": data if len(data) <= MAX_ATTACHMENT else None,
        })  # fmt: skip
    text = body.get_content() if body is not None else ""
    return {
        "payload": text.strip() if isinstance(text, str) else "",
        "topic": str(m.get("Subject", "")),
        "from": parseaddr(str(m.get("From", "")))[1],
        "from_name": parseaddr(str(m.get("From", "")))[0],
        "to": [a for _, a in getaddresses([str(m.get("To", ""))]) if a],
        "date": str(m.get("Date", "")),
        "message_id": str(m.get("Message-ID", "")),
        "html": html.get_content() if html is not None else None,
        "attachments": files,
    }


class EmailIn(Node):
    """Receives the new mails of an IMAP mailbox: one message per mail, with its text and attachments.

    ### Outputs
    - **Output** — one message per new mail: `payload` the text, `topic` the subject, `from` the sender's
      address (`from_name` the name), `to`, `date`, `message_id`, `html` (or `null`), and `attachments` =
      `[{"filename", "content_type", "size", "content"}]` (`content` the bytes, `null` above 10 MB).

    ### Configuration
    - **Server** and **Port** — the IMAP server, such as `imap.gmail.com` and `993`.
    - **Security** — `ssl` (default, port 993), `starttls` (port 143) or `none`.
    - **User** and **Password** — the account; the password defaults to `${EMAIL_PASSWORD}`.
    - **Folder** — the mailbox to watch, `INBOX` by default.
    - **Check every (s)** — seconds between two checks, 60 by default.
    - **From** — only mails from these addresses (comma-separated); empty: every sender.

    ### Details
    - A new mail is an unread one: the node marks what it sent on as read, so each mail comes once, and mails
      read in another app before a check are not sent. At most 20 mails per check, the oldest first.
    - A mail of another sender than **From** is left unread.
    - A failed check (wrong password, server out of reach) turns the status red; the next check tries again.
    """

    type = "email-in"
    label = "Email in"
    category = "network"
    icon = "mail-open"
    color = "#c0deed"
    inputs = 0
    outputs = 1
    output_labels: ClassVar[list[str]] = ["mail"]

    class Config(Node.Config):
        host: str = Field(default="imap.example.com", title="Server", check="required", max_length=255)
        port: int = Field(default=993, ge=1, le=65535, title="Port")
        security: Literal["ssl", "starttls", "none"] = Field(default="ssl", title="Security")
        user: str = Field(default="me@example.com", title="User", check="required", max_length=320)
        password: str = Field(
            default="${EMAIL_PASSWORD}", title="Password", max_length=500, json_schema_extra={"format": "password"}
        )
        folder: str = Field(default="INBOX", title="Folder", max_length=200)
        poll: float = Field(default=60, ge=5, le=86400, title="Check every (s)")
        senders: str = Field(default="", title="From", hint="only these senders, comma-separated", max_length=2000)

        @field_validator("senders")
        @classmethod
        def _senders(cls, v: str) -> str:
            if v:
                addresses(v, "From")
            return v

    async def on_start(self) -> None:
        self._only = {a.lower() for a in addresses(self.config.senders, "From")} if self.config.senders else set()
        self.create_task(self._loop())

    def _fetch(self) -> list[bytes]:
        """The unread mails wanted (oldest first), marked read; the others stay unread."""
        c = self.config
        try:
            if c.security == "ssl":
                imap: imaplib.IMAP4 = imaplib.IMAP4_SSL(c.host, c.port, ssl_context=_context("ssl"), timeout=TIMEOUT)
            else:
                imap = imaplib.IMAP4(c.host, c.port, timeout=TIMEOUT)
                if c.security == "starttls":
                    imap.starttls(ssl_context=_context("starttls"))
        except OSError as e:
            raise ConnectionError(f"cannot reach {c.host}:{c.port}: {e}") from None
        try:
            try:
                imap.login(c.user, c.password)
            except imaplib.IMAP4.error:
                raise PermissionError("the IMAP server refused the user or the password") from None
            ok, _ = imap.select(_quote(c.folder))
            if ok != "OK":
                raise LookupError(f"no folder {c.folder!r}")
            _, data = imap.uid("search", None, "UNSEEN")
            uids = (data[0] or b"").split()[:MAX_PER_POLL]
            out = []
            for uid in uids:
                _, parts = imap.uid("fetch", uid, "(BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if raw is None:
                    continue
                sender = parseaddr(str(email.message_from_bytes(raw, policy=email.policy.default).get("From", "")))[1]
                if self._only and sender.lower() not in self._only:
                    continue
                imap.uid("store", uid, "+FLAGS", "(\\Seen)")
                out.append(raw)
            return out
        except imaplib.IMAP4.error as e:
            raise ConnectionError(f"IMAP: {e}") from None
        finally:
            try:
                imap.logout()
            except (imaplib.IMAP4.error, OSError):
                pass

    async def check(self) -> int:
        """One check: sends the new mails, returns how many."""
        raws = await asyncio.to_thread(self._fetch)
        for raw in raws:
            await self.send(self.new_message(**parse_mail(raw)))
        return len(raws)

    async def _loop(self) -> None:
        total = 0
        while True:
            try:
                total += await self.check()
            except Exception as e:  # noqa: BLE001 - shown in the status, the next check tries again
                self.status("red", f"{type(e).__name__}: {e}"[:120])
            else:
                self.status("green", f"{total} received · checked {time.strftime('%H:%M')}")
            await asyncio.sleep(self.config.poll)


def _quote(folder: str) -> str:
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


NODES = [EmailSend, EmailIn]
