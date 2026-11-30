"""KAN-281 (1): the e2e phase runs against the started app, and a live phase that raises is FAILED, never "skipped".

Run a39aae26 recorded `"skipped_phases": ["e2e_testing: 'str' object has no attribute 'get'"]` and s07 still
passed: s04 put p05's table names (["teams", ...]) into the context's "entities", p07d's fallback spec called
`.get` on them, and run_verdict read the crash as "not run". The browser sandbox is not available here: the runner
is a fake.
"""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aether_os.phases.base import TaskResult
from aether_os.phases.p07c_accessibility_testing import task_agent as a11y
from aether_os.phases.p07d_e2e_testing import task_agent as e2e
from aether_os.stages.s04_frontend.supervisor import _merge_metadata
from aether_os.stages.s07_healing import run_verdict as rv


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    class Llm:
        async def call(self, *a, **k):
            return ""
    monkeypatch.setattr("aether_os.core.llm.client.get_llm_client", lambda *a, **k: Llm())


@pytest.fixture()
def proj(tmp_path, monkeypatch):
    (tmp_path / "frontend" / "dist").mkdir(parents=True)
    (tmp_path / "frontend" / "dist" / "index.html").write_text("<html></html>")
    (tmp_path / "backend" / "src").mkdir(parents=True)
    (tmp_path / "backend" / "src" / "main.py").write_text("app = None\n")
    monkeypatch.setattr(e2e.phase_exec, "project_root", lambda p: tmp_path)
    return tmp_path


def _input(proj, entities):
    return SimpleNamespace(input_data={"frontend_output_path": str(proj / "frontend"), "project_name": "x",
                                       "backend_output_path": str(proj / "backend"), "entities": entities})


def test_s04_never_replaces_the_spec_entities_with_table_names():
    meta = _merge_metadata([TaskResult("", 1.0, metadata={"entities": ["teams", "tasks"], "build_ok": True})])
    assert "entities" not in meta and meta["frontend_entity_tables"] == ["teams", "tasks"]


def test_e2e_runs_when_the_context_holds_bare_table_names(proj):
    jobs = []

    async def runner(job, *, project, timeout=120):
        jobs.append(job)
        Path(job["out"]).write_text(json.dumps({"stats": {"expected": 3, "unexpected": 0}}))
        return {"ok": True}

    out = proj / "p07d"
    r = asyncio.run(e2e.run(_input(proj, ["teams", "members", "tasks"]), [], out, browser_runner=runner))
    assert jobs and r.success and (r.metadata["passed"], r.metadata["failed"]) == (3, 0)
    spec = (out / "e2e.spec.ts").read_text()
    # the deterministic spec reads every list WITH a login (an anonymous GET is a 401 on a guarded backend)
    assert '["teams", "members", "tasks"]' in spec and "/api/auth/login" in spec and "Bearer" in spec


@pytest.mark.parametrize("reply", [{"ok": False, "error": "chromium crashed"}, {"ok": True}])
def test_specs_that_did_not_run_are_failed_with_the_cause_not_skipped(proj, reply):
    async def runner(job, *, project, timeout=120):
        return reply

    r = asyncio.run(e2e.run(_input(proj, [{"name": "Task", "table": "tasks"}]), [], proj / "p07d",
                            browser_runner=runner))
    assert not r.success and not r.metadata["skipped"] and r.metadata["error"] and r.issues


def test_failing_e2e_tests_fail_the_phase(proj):
    async def runner(job, *, project, timeout=120):
        Path(job["out"]).write_text(json.dumps({"stats": {"expected": 1, "unexpected": 2}}))
        return {"ok": True}

    r = asyncio.run(e2e.run(_input(proj, []), [], proj / "p07d", browser_runner=runner))
    assert not r.success and "2 of 3" in r.issues[0]


def test_axe_that_did_not_run_is_failed_not_skipped(proj, monkeypatch):
    async def broken(job, *, project, timeout=60):
        raise RuntimeError("page crashed")
    monkeypatch.setattr(a11y, "run_browser_job", broken)
    monkeypatch.setattr(a11y.phase_exec, "project_root", lambda p: proj)
    r = asyncio.run(a11y.run(SimpleNamespace(input_data={"frontend_output_path": str(proj / "frontend")}), [],
                             proj / "p07c"))
    assert not r.success and "skipped" not in r.metadata and "page crashed" in r.metadata["error"]


# ── s07 verdict ──────────────────────────────────────────────────────────────

def _meta(tests):
    endpoints = {"passed": True, "checks": [], "failures": []}
    return {"status": "all_tests_passing", "attempts": 1,
            "quality_probe": {"l1_passed": True, "live_tests": {"endpoints": endpoints, "tests": tests}}}


_OK = {k: {"success": True, "issues": []} for k in ("performance_testing", "accessibility_testing")}


def test_a_live_phase_that_raised_is_failed_and_e2e_failing_fails_s07():
    tests = {"phases": dict(_OK), "errored_phases": ["e2e_testing: 'str' object has no attribute 'get'"],
             "skipped_phases": ["e2e_testing: 'str' object has no attribute 'get'"]}
    layers = rv.live_layer_status(tests)
    assert layers["e2e_testing"] == "failed: e2e_testing: 'str' object has no attribute 'get'"
    v = rv.decide(_meta(tests))
    assert not v["passed"] and "end-to-end" in v["reasons"][0]


def test_e2e_deferred_for_a_declared_reason_is_not_run_and_does_not_fail_s07():
    tests = {"phases": {**_OK, "e2e_testing": {"success": True, "issues": []}},
             "e2e_results": {"skipped": True, "data": {"skipped": True, "reason": "deferred: needs a built frontend"}}}
    v = rv.decide(_meta(tests))
    assert v["passed"] and v["live_layers"]["e2e_testing"].startswith("not run: deferred")
