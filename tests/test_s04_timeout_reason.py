"""Run 0d635629: s04_frontend ran past its 1200s budget; the pipeline recorded {"status": "timeout"} with no reason, so
the run's final status could only say "s04_frontend timeout: no reason given". The timeout now carries its reason and
a timed-out frontend keeps the run from "completed"."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from aether_os.orchestrator import pipeline_steps
from aether_os.orchestrator.stage_gate import final_run_status


def test_a_timed_out_frontend_is_a_named_release_blocker(tmp_path, monkeypatch):
    monkeypatch.setenv("PHASE_TIMEOUT_S04_FRONTEND", "0.05")

    async def slow_phase(name, phase_input):
        await asyncio.sleep(5)

    async def noop(*a, **k):
        return None
    pipeline = SimpleNamespace(_update_state=noop, _run_phase=slow_phase)
    fp = SimpleNamespace(emit=noop, CRITICAL_PHASES=frozenset({"s01_intake"}), redact_secrets=str)
    run = SimpleNamespace(fp=fp, run_id="r", results={}, accumulated_context={}, project_dir=tmp_path, domain="saas",
                          client_id="c", org_id="o", pipeline=pipeline, bridge=None)
    assert asyncio.run(pipeline_steps.run_phase(run, "s04_frontend")) is None        # non-critical: the run goes on
    rec = run.results["s04_frontend"]
    assert rec["status"] == "timeout" and "did not finish within 0s" in rec["error"]
    status, msg = final_run_status({"s04_frontend": rec}, True)
    assert status == "needs_review" and "s04_frontend timeout: s04_frontend did not finish" in msg
