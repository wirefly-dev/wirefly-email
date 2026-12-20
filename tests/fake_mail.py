"""A fake mail server, SMTP and IMAP, on asyncio: just what smtplib and imaplib say to send and read mail.

What is sent through SMTP lands in the mailbox, unread, so a flow can send a mail and receive it. The test
flows run this same file in a Function node (examples/tests), so it uses nothing but the standard library.
"""

import asyncio
import base64
import re


def make_box(users=None):
    return {
        "users": users or {"me@example.com": "secret"},
        "mails": [],
        "refuse": {"nobody@example.com"},
        "servers": [],
    }


async def _smtp(box, reader, writer):
    def say(line):
        writer.write(line.encode() + b"\r\n")

    say("220 fake ESMTP")
    sender, rcpt, authed = None, [], False
    while line := (await reader.readline()).decode(errors="replace").rstrip("\r\n"):
        cmd = line.split(" ", 1)[0].upper()
        if cmd in ("EHLO", "HELO"):
            say("250-fake")
            say("250 AUTH PLAIN")
        elif cmd == "AUTH":
            _, user, password = base64.b64decode(line.split()[-1]).split(b"\0")
            authed = box["users"].get(user.decode()) == password.decode()
            say("235 ok" if authed else "535 authentication failed")
        elif cmd == "MAIL":
            sender, rcpt = re.search(r"<(.*?)>", line).group(1), []
            say("250 ok")
        elif cmd == "RCPT":
            to = re.search(r"<(.*?)>", line).group(1)
            if to in box["refuse"]:
                say("550 no such user")
            else:
                rcpt.append(to)
                say("250 ok")
        elif cmd == "DATA":
            say("354 go on")
            lines = []
            while (data := await reader.readline()) not in (b".\r\n", b""):
                lines.append(data[1:] if data.startswith(b"..") else data)
            box["mails"].append({"raw": b"".join(lines), "seen": False, "from": sender, "to": rcpt})
            say("250 queued")
        elif cmd == "QUIT":
            say("221 bye")
            break
        else:
            say("250 ok")
        await writer.drain()
    await writer.drain()
    writer.close()


async def _imap(box, reader, writer):
    def say(line):
        writer.write((line if isinstance(line, bytes) else line.encode()) + b"\r\n")

    say("* OK [CAPABILITY IMAP4rev1] fake ready")
    logged = False
    while line := (await reader.readline()).decode(errors="replace").rstrip("\r\n"):
        tag, cmd, *rest = line.split(" ", 2)
        args = rest[0] if rest else ""
        cmd = cmd.upper()
        if cmd == "CAPABILITY":
            say("* CAPABILITY IMAP4rev1")
            say(f"{tag} OK done")
        elif cmd == "LOGIN":
            user, password = (a.strip('"') for a in re.findall(r'"(?:[^"\\]|\\.)*"|\S+', args))
            logged = box["users"].get(user) == password.replace('\\"', '"')
            say(f"{tag} OK logged in" if logged else f"{tag} NO [AUTHENTICATIONFAILED] invalid credentials")
        elif not logged and cmd != "LOGOUT":
            say(f"{tag} BAD log in first")
        elif cmd == "SELECT":
            ok = args.strip('"').upper() == "INBOX"
            say(f"* {len(box['mails'])} EXISTS")
            say(f"{tag} OK [READ-WRITE] selected" if ok else f"{tag} NO no such folder")
        elif cmd == "UID":
            sub, _, more = args.partition(" ")
            sub = sub.upper()
            if sub == "SEARCH":
                say("* SEARCH " + " ".join(str(i + 1) for i, m in enumerate(box["mails"]) if not m["seen"]))
            elif sub == "FETCH":
                uid = int(more.split(" ", 1)[0])
                raw = box["mails"][uid - 1]["raw"]
                say(f"* {uid} FETCH (UID {uid} BODY[] {{{len(raw)}}}".encode())
                writer.write(raw)
                say(")")
            elif sub == "STORE":
                uid = int(more.split(" ", 1)[0])
                box["mails"][uid - 1]["seen"] = True
                say(f"* {uid} FETCH (UID {uid} FLAGS (\\Seen))")
            say(f"{tag} OK done")
        elif cmd == "LOGOUT":
            say("* BYE")
            say(f"{tag} OK bye")
            break
        else:
            say(f"{tag} OK done")
        await writer.drain()
    await writer.drain()
    writer.close()


async def serve(box, smtp_port=0, imap_port=0):
    """Starts both servers on 127.0.0.1; returns their ports."""
    smtp = await asyncio.start_server(lambda r, w: _smtp(box, r, w), "127.0.0.1", smtp_port)
    imap = await asyncio.start_server(lambda r, w: _imap(box, r, w), "127.0.0.1", imap_port)
    box["servers"] += [smtp, imap]
    return smtp.sockets[0].getsockname()[1], imap.sockets[0].getsockname()[1]


async def stop(box):
    for s in box["servers"]:
        s.close()
        await s.wait_closed()
