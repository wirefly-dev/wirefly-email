"""The test flows (examples/tests) pass in a real Wirefly, at given moments and dates.

Each check is a small flow: an inject, the node under test, a Function comparing what happened with what is
expected (status "as expected" when it matches) and a Light on the Tests page; the Summary tab counts them.
Open them yourself: install the pack in a project, copy examples/tests into it, open the Tests page.
"""

from __future__ import annotations

import asyncio
import shutil
import socket
from pathlib import Path

import uvicorn
from wirefly.registry import default_registry
from wirefly.server import create_app
from wirefly.studio.worker import node_classes

import email_nodes

PROJECT = Path(__file__).resolve().parent.parent / "examples" / "tests"
TIMEOUT = 40


async def test_every_check_of_the_test_flows_passes(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "tests"
    shutil.copytree(PROJECT, project)  # the app saves the project: keep the repository's copy as it is
    registry = default_registry()
    registry.register_all([c for c in node_classes(email_nodes) if c.__dict__.get("type")], source="pack")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)
    monkeypatch.setenv("WIREFLY_PORT", str(sock.getsockname()[1]))

    app = create_app(project, registry=registry)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            assert not serving.done(), serving.exception()
            await asyncio.sleep(0.05)
        rt = app.state.runtime
        checks = sorted(n.id for n in rt.nodes.values() if n.type == "function" and n.id.endswith("-check"))
        assert len(checks) == len(list(PROJECT.rglob("*-check.py"))) > 0, checks

        def done(c: str) -> bool:
            return (rt.statuses.get(c) or {}).get("color") in ("green", "red")

        loop = asyncio.get_running_loop()
        deadline = loop.time() + TIMEOUT
        while loop.time() < deadline and not all(done(c) for c in checks):
            await asyncio.sleep(0.2)
        failed = {c: rt.statuses.get(c) for c in checks if (rt.statuses.get(c) or {}).get("text") != "as expected"}
        assert not failed, "checks not as expected:\n" + "\n".join(f"  {c}: {s}" for c, s in failed.items())
        await asyncio.sleep(0.3)  # the Summary tab counted every check through the link channel
        assert (rt.statuses.get("email-summary-count") or {}).get("color") == "green", rt.statuses.get(
            "email-summary-count"
        )
    finally:
        server.should_exit = True
        await serving


def test_the_flows_are_up_to_date(tmp_path, monkeypatch) -> None:
    """examples/tests is what scripts/build_test_flows.py writes."""
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "build_test_flows", PROJECT.parent.parent / "scripts" / "build_test_flows.py"
    )
    build = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "build_test_flows", build)
    spec.loader.exec_module(build)
    build.ROOT = tmp_path / "tests"
    build.build()
    made = sorted(p.relative_to(build.ROOT) for p in build.ROOT.rglob("*") if p.is_file())
    kept = sorted(p.relative_to(PROJECT) for p in PROJECT.rglob("*") if p.is_file())
    assert made == kept
    for rel in made:
        assert (build.ROOT / rel).read_text() == (PROJECT / rel).read_text(), rel
