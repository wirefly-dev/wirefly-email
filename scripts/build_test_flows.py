"""Writes examples/tests: the test flows of the pack, run in a real Wirefly (tests/test_flows.py).

No real mail server: a Function of the same Wirefly runs tests/fake_mail.py (SMTP and IMAP on 127.0.0.1,
ports 39251 and 39252), and the nodes are pointed at it. A mail sent through it lands in its mailbox, unread,
so a flow can send a mail and receive it. Each check is a small flow ending in a Function that gathers what
arrives and decides after SETTLE seconds, a Light on the Tests page, and a link to the Summary tab.

    uv run python scripts/build_test_flows.py
"""

from __future__ import annotations

import json
import shutil
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent / "examples" / "tests"
CHANNEL = "email-tests-results"
BASE = "http://127.0.0.1:${WIREFLY_PORT:-1890}"  # the pytest sets WIREFLY_PORT, `wirefly run` too

TABS = {"mail": "Mail"}


@dataclass
class Check:
    tab: str
    slug: str
    label: str
    nodes: list[dict[str, Any]]  # ids local to the check; a wire to "check" reaches the deciding Function
    verdict: str  # body of verdict(msgs) -> (ok, shown)


def n(id_: str, type_: str, x: int, dy: int, config: dict[str, Any] | None = None, to: list[str] | None = None) -> dict:
    return {"id": id_, "type": type_, "x": x, "y": dy, "config": config or {}, "wires": [to] if to is not None else []}


def inject(payload: Any, to: str, x: int = 0, dy: int = 0, id_: str = "in") -> dict:
    return n(
        id_,
        "inject",
        x,
        dy,
        {
            "name": "send",
            "once": True,
            "payload": payload if isinstance(payload, str) else json.dumps(payload),
        },
        [to],
    )


def fn(id_: str, code: str, to: list[str], x: int, dy: int = 0) -> dict:
    body = textwrap.indent(textwrap.dedent(code).strip(), "    ")
    return n(id_, "function", x, dy, {"name": id_, "code": f"def on_message(msg, send):\n{body}\n"}, to)


SMTP_PORT, IMAP_PORT = 39251, 39252
FAKE = Path(__file__).resolve().parent.parent / "tests" / "fake_mail.py"
# runs the fake server once (the first message starts it, the others wait for it), then passes the message on
START = f"""

async def on_message(msg, send):
    fake = global_.get("fake-mail")
    if fake is None:
        box = make_box()
        fake = {{"box": box, "ready": asyncio.ensure_future(serve(box, {SMTP_PORT}, {IMAP_PORT}))}}
        global_.set("fake-mail", fake)
    await fake["ready"]
    return msg
"""
SMTP = {"host": "127.0.0.1", "port": SMTP_PORT, "security": "none", "user": "me@example.com", "password": "secret"}
IMAP = {
    "host": "127.0.0.1",
    "port": IMAP_PORT,
    "security": "none",
    "user": "me@example.com",
    "password": "secret",
    "poll": 5,
}


def send_check(payload: Any, **config: Any) -> list[dict]:
    return [
        inject(payload, "start"),
        n("start", "function", 150, 0, {"name": "fake mail server", "code": {"$file": "mail/fake-mail.py"}}, ["node"]),
        {**n("node", "email-send", 380, 0, {**SMTP, **config}), "wires": [["check"]]},
        n("catch", "catch", 600, 60, {"scope": "selected nodes", "nodes": ["node"]}, ["check"]),
    ]


ERR = "shown = [m.get('error', {}).get('message', 'no error') for m in msgs if 'error' in m]\n"

CHECKS = [
    Check(
        "mail",
        "round-trip",
        "A mail sent comes back through IMAP",
        [
            *send_check('"The door is open"', to="me@example.com", subject="Alert"),
            {**n("inbox", "email-in", 380, 80, IMAP), "wires": [["check"]]},
        ],
        "sent = [m for m in msgs if 'email' in m]\ngot = [m for m in msgs if 'from' in m]\n"
        "return len(sent) == 1 and [(m['payload'], m['topic'], m['from']) for m in got] == [('The door is open', 'Alert', 'me@example.com')], msgs",
    ),
    Check(
        "mail",
        "refused",
        "A refused recipient is an error",
        send_check("x", to="nobody@example.com"),
        ERR + "return len(shown) == 1 and 'recipient refused: nobody@example.com' in shown[0], shown",
    ),
    Check(
        "mail",
        "password",
        "A wrong password is an error",
        send_check("x", to="me@example.com", password="wrong"),
        ERR + "return len(shown) == 1 and 'refused the user or the password' in shown[0], shown",
    ),
    Check(
        "mail",
        "no-recipient",
        "No recipient is an error",
        send_check("x"),
        ERR + "return len(shown) == 1 and 'no recipient' in shown[0], shown",
    ),
]

CHECK_CODE = """\
import asyncio

LABEL = {label!r}
SETTLE = 9.0  # Email in checks every 5 s


def verdict(msgs):
{verdict}


MSGS = []  # not in the context, which is kept: the code runs afresh at each start, so a restart runs the check again
RUN = {{}}  # the pending verdict


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = MSGS[:]
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:
        ok, shown = False, repr(exc)
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {{shown!r}}"[:120])
    await send({{"payload": shown, "ok": ok, "topic": LABEL}})


def on_message(msg, send):
    MSGS.append(msg)
    if len(MSGS) == 1:
        RUN["task"] = asyncio.ensure_future(decide(send))
"""

SUMMARY_CODE = '''\
TOTAL = {total}


def on_message(msg, send):
    """Counts the results of the checks (one per Light of the Tests page)."""
    results = context.get("results", {{}})
    results[msg["topic"]] = bool(msg.get("ok"))
    context.set("results", results)
    failed = sorted(k for k, ok in results.items() if not ok)
    passed = sum(results.values())
    ok = passed == TOTAL
    text = f"{{passed}}/{{TOTAL}} passed"
    if failed:
        text += " — failed: " + ", ".join(failed)
    elif len(results) < TOTAL:
        text += f" — {{TOTAL - len(results)}} waiting"
    node.status("green" if ok else ("red" if failed else "blue"), text[:120])
    return {{"payload": text, "ok": ok, "topic": "All tests"}}
'''


def dump(path: Path, data: Any) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110))


def build() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    flows_dir = ROOT / "flows"
    flows_dir.mkdir(parents=True)
    (flows_dir / "mail").mkdir()
    (flows_dir / "mail" / "fake-mail.py").write_text(FAKE.read_text().split('"""', 2)[2].lstrip() + START)
    layouts = [
        {"id": "email-summary-light", "x": 0, "y": 0, "w": 3, "h": 1},
        {"id": "email-summary-text", "x": 3, "y": 0, "w": 9, "h": 1},
    ]
    order = ["email-summary"]
    for tab, title in TABS.items():
        (flows_dir / tab).mkdir(exist_ok=True)
        nodes = [n(f"{tab}-report", "link-out", 1380, -90, {"name": "to the summary", "channel": CHANNEL})]
        y = 0
        for c in [c for c in CHECKS if c.tab == tab]:
            base = f"{tab}-{c.slug}"
            label = f"{title} · {c.label}"
            check_id, light_id = f"{base}-check", f"{base}-light"
            local = {node["id"]: f"{base}-{node['id']}" for node in c.nodes} | {"check": check_id}
            for node in c.nodes:
                node = yaml.safe_load(yaml.safe_dump(node))  # a copy
                node["id"] = local[node["id"]]
                node["y"] += y
                node["wires"] = [[local[w] for w in out] for out in node["wires"]]
                if node["type"] == "catch":
                    node["config"]["nodes"] = [local[i] for i in node["config"]["nodes"]]
                nodes.append(node)
            (flows_dir / tab / f"{base}-check.py").write_text(
                CHECK_CODE.format(label=label, verdict=textwrap.indent(c.verdict, "    "))
            )
            code = {"$file": f"{tab}/{base}-check.py"}
            nodes.append(
                n(
                    check_id,
                    "function",
                    920,
                    y,
                    {"name": f"check: {c.label}", "code": code},
                    [light_id, f"{tab}-report"],
                )
            )
            nodes.append(
                n(light_id, "ui-light", 1150, y, {"name": c.label, "group": "Tests", "label": label, "property": "ok"})
            )
            i = len(layouts) - 2
            layouts.append({"id": light_id, "x": 3 * i % 12, "y": 1 + i // 4, "w": 3, "h": 1})
            y += 160
        dump(flows_dir / f"{tab}.yaml", {"id": tab, "label": title, "nodes": nodes})
        order.append(tab)

    (flows_dir / "email-summary").mkdir()
    (flows_dir / "email-summary" / "email-summary-count.py").write_text(SUMMARY_CODE.format(total=len(CHECKS)))
    summary = [
        n("email-summary-in", "link-in", 0, 0, {"name": "results", "channel": CHANNEL}, ["email-summary-count"]),
        n(
            "email-summary-count",
            "function",
            230,
            0,
            {"name": "count the results", "code": {"$file": "email-summary/email-summary-count.py"}},
            ["email-summary-light", "email-summary-text"],
        ),
        n(
            "email-summary-light",
            "ui-light",
            460,
            0,
            {"name": "All tests", "group": "Tests", "label": "All tests", "property": "ok"},
        ),
        n("email-summary-text", "ui-text", 460, 90, {"name": "Results", "group": "Tests", "label": "Results"}),
    ]
    dump(flows_dir / "email-summary.yaml", {"id": "email-summary", "label": "Summary", "nodes": summary})
    (ROOT / "dashboard.yaml").write_text(
        yaml.safe_dump({"pages": ["Tests"], "layouts": {"Tests": layouts}}, sort_keys=False)
    )
    (ROOT / "wirefly.yaml").write_text(yaml.safe_dump({"name": "email-tests", "flows": order}, sort_keys=False))
    print(f"{len(CHECKS)} checks in {len(order)} tabs → {ROOT}")


if __name__ == "__main__":
    build()
