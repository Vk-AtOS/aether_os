"""Prod run fc377ca1: Docker's port proxy accepts TCP before uvicorn listens, so the probe's socket-connect readiness
check passed at once, GET /health got "Server disconnected without sending a response", and the probe's cleanup then
stopped the container ("Uvicorn running ... Shutting down" 0.2 s apart). Readiness is now an HTTP answer."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx

from aether_os.phases.p07b_self_healing import probe_ready, task_agent as heal


class FakeContainer:
    """A published-port container: the app inside starts answering HTTP only after `boot` polls."""

    def __init__(self, boot=3, exit_code=None):
        self.boot, self.exit_code, self.calls, self.terminated = boot, exit_code, 0, False

    def poll(self):
        return self.exit_code

    async def get(self, url):
        self.calls += 1
        if self.calls <= self.boot:     # docker-proxy took the connection; the app is not listening yet
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        return 200

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


def test_ready_only_once_the_app_answers_http():
    c = FakeContainer(boot=3)
    assert asyncio.run(probe_ready.wait_until_serving("http://h:1", c, interval_s=0, get=c.get)) is None
    assert c.calls == 4


def test_an_app_that_exits_while_starting_is_reported_not_waited_for():
    c = FakeContainer(exit_code=3)
    why = asyncio.run(probe_ready.wait_until_serving("http://h:1", c, interval_s=0, get=c.get))
    assert why == "the app exited while starting (exit code 3)" and c.calls == 0


def test_a_slow_app_times_out_with_the_last_error():
    c = FakeContainer(boot=10 ** 6)
    why = asyncio.run(probe_ready.wait_until_serving("http://h:1", c, timeout_s=0.05, interval_s=0.01, get=c.get))
    assert why.startswith("the app did not answer HTTP within 0s") and "Server disconnected" in why


def test_the_probe_checks_the_app_after_it_serves_and_stops_it_only_afterwards(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("")
    c = FakeContainer(boot=2)
    seen = []

    class Monitor:
        def __init__(self, **kw):
            pass

        async def run_full_check(self):
            seen.append(("checked", c.calls, c.terminated))
            return [SimpleNamespace(layer="startup", passed=True)]

        def get_failure_type(self, r):
            return None

        def to_dict(self):
            return {}
    monkeypatch.setattr(heal, "QualityMonitor", Monitor)
    monkeypatch.setattr(heal.phase_exec, "start_app", lambda *a, **k: c)
    monkeypatch.setattr(probe_ready, "httpx_get", c.get)

    async def no_sleep(_):
        return None
    monkeypatch.setattr(probe_ready.asyncio, "sleep", no_sleep)
    out = asyncio.run(heal._quality_probe(tmp_path, [], tmp_path, None))
    assert out["l1_passed"] is True
    assert seen == [("checked", 3, False)] and c.terminated      # checked after HTTP answered; stopped after
