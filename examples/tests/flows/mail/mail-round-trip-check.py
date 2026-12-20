import asyncio

LABEL = 'Mail · A mail sent comes back through IMAP'
SETTLE = 9.0  # Email in checks every 5 s


def verdict(msgs):
    sent = [m for m in msgs if 'email' in m]
    got = [m for m in msgs if 'from' in m]
    return len(sent) == 1 and [(m['payload'], m['topic'], m['from']) for m in got] == [('The door is open', 'Alert', 'me@example.com')], msgs


MSGS = []  # not in the context, which is kept: the code runs afresh at each start, so a restart runs the check again
RUN = {}  # the pending verdict


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = MSGS[:]
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:
        ok, shown = False, repr(exc)
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {shown!r}"[:120])
    await send({"payload": shown, "ok": ok, "topic": LABEL})


def on_message(msg, send):
    MSGS.append(msg)
    if len(MSGS) == 1:
        RUN["task"] = asyncio.ensure_future(decide(send))
