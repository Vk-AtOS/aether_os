"""Prod run fc377ca1: s06's 7 unit tests passed, then s07 "healed" 5 times. Its file search picked the deepest
test_*.py in the run dir - sqlalchemy's own suite inside the .deps-<hash> packages dir - and pytest run from there
imported sqlalchemy/testing/warnings.py as the stdlib `warnings` ("Could not import runpy module")."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from aether_os.phases.p07b_self_healing import task_agent as heal
from aether_os.phases.p07b_self_healing.quality_helpers import find_file


def _run_dir(tmp_path: Path) -> Path:
    for rel in ("p04_backend/backend_codegen/src/main.py", "s06_testing/unit_testing/tests/test_main.py",
                ".deps-593ffadc3666156e/sqlalchemy/testing/suite/test_types.py",
                ".deps-593ffadc3666156e/uvicorn/main.py", ".pipwork-x/target/pkg/tests/test_x.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x = 1\n")
    return tmp_path


def test_the_search_never_returns_an_installed_package_file(tmp_path):
    run = _run_dir(tmp_path)
    assert find_file(run, "test_*.py") == run / "s06_testing/unit_testing/tests/test_main.py"
    assert find_file(run, "main.py") == run / "p04_backend/backend_codegen/src/main.py"


def test_healing_runs_the_tests_s06_ran(tmp_path, monkeypatch):
    run = _run_dir(tmp_path)
    s06 = run / "s06_testing/unit_testing/tests/test_main.py"
    ran = []

    async def tests(test_file):
        ran.append(test_file)
        return {"passed": True, "output": "7 passed"}

    async def probe(*a, **k):
        return {"l1_passed": True}
    monkeypatch.setattr(heal, "_run_tests", tests)
    monkeypatch.setattr(heal, "_quality_probe", probe)
    monkeypatch.setattr(heal.os.path, "expanduser", lambda p: str(run) if "projects" in p else p)
    pi = SimpleNamespace(run_id="r", input_data={"entities": [], "test_results": {"test_file": str(s06), "passed": 7}})
    res = asyncio.run(heal._run_inner(pi, [], tmp_path / "out"))
    assert ran == [s06] and res.success and res.metadata["status"] == "all_tests_passing"
