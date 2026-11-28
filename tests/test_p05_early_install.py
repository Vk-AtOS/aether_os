"""Run 0d635629 (s04 timed out at 1200s): page generation took ~3.5 min and only THEN the cold npm install started and
ran into its 300s limit; the gate retry regenerated every page and installed again. The install now starts as soon as
package.json exists and overlaps the page generation."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from aether_os.phases.p05_frontend import npm_runner


def test_install_runs_while_the_pages_are_generated(tmp_path, monkeypatch):
    scaffold, shipped = tmp_path / "p05" / "frontend", tmp_path / "frontend"
    scaffold.mkdir(parents=True)
    (scaffold / "package.json").write_text('{"name": "x"}')
    events, timeouts = [], []

    async def npm(argv, cwd=None, timeout=None, network=False, **kw):
        events.append("install-start")
        timeouts.append(timeout)
        await asyncio.sleep(0.05)
        (Path(cwd) / "node_modules").mkdir()
        events.append("install-done")
        return SimpleNamespace(returncode=0, stderr="")
    monkeypatch.setattr(npm_runner.phase_exec, "run", npm)

    async def phase():
        task = npm_runner.start_early_install(scaffold, shipped)
        await asyncio.sleep(0.01)
        events.append("pages generated")            # the model writes pages while npm installs
        return await task
    assert asyncio.run(phase()) == ""
    assert events == ["install-start", "pages generated", "install-done"]
    assert (shipped / "package.json").read_text() == '{"name": "x"}'
    assert timeouts == [npm_runner.EARLY_INSTALL_TIMEOUT]
    assert npm_runner.node_modules_fresh(shipped, npm_runner.pkg_hash(shipped))   # the build step will not reinstall


def test_p05_awaits_the_early_install_before_taking_the_npm_semaphore():
    import inspect
    from aether_os.phases.p05_frontend import task_agent
    src = inspect.getsource(task_agent.run)
    assert src.index("await _early_install") < src.index("async with get_npm_semaphore()")
