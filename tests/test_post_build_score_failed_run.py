"""Run 0d635629: s06 blocked the run (the app did not import), then the post-build hook saved quality_score=100
and recorded a 100-point GlobalPattern, because the static score only reads the files. Only a completed run is scored.
"""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

import aether_os.core.db as _db_mod
from aether_os.gateway.routers import factory_run_cleanup as hooks


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(_db_mod, "_engine", None)
    monkeypatch.setattr(_db_mod, "_session_factory", None)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/runs.db")
    asyncio.run(_db_mod.init_db())
    yield
    monkeypatch.setattr(_db_mod, "_engine", None)
    monkeypatch.setattr(_db_mod, "_session_factory", None)


@pytest.mark.parametrize("status,scored", [("failed", False), ("needs_review", False), ("completed", True)])
def test_only_a_completed_run_gets_a_quality_score_and_a_pattern(db, tmp_path, monkeypatch, status, scored):
    from aether_os.core.audit.ledger import DecisionLedger
    from aether_os.core.models import Organisation, Run
    import aether_os.core.projects as projects
    import aether_os.core.quality.score_async as score_async
    import aether_os.core.services.global_pattern_service as gps

    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.setattr(projects, "get_project_manager", lambda: SimpleNamespace(get_project_dir=lambda rid: project))
    scored_on = []

    def score(d):
        scored_on.append(threading.current_thread() is threading.main_thread())
        return SimpleNamespace(total=100, details={})
    monkeypatch.setattr(score_async, "score_project", score)
    patterns = []

    async def record(**kw):
        patterns.append(kw)
    monkeypatch.setattr(gps, "record_global_pattern", record)

    async def scenario():
        async with _db_mod.get_session_factory()() as s:
            s.add(Organisation(id="o", name="O", slug="o"))
            await s.commit()
        await DecisionLedger().async_save_run("r", "factory: x", "o", "running")
        await DecisionLedger().async_update_run_status("r", status, message="why")
        await hooks.run_post_build_hooks(run_id="r", domain="general", user_id=None, org_id="o")
        async with _db_mod.get_session_factory()() as s:
            return (await s.get(Run, "r")).quality_score

    score = asyncio.run(scenario())
    assert (score == 100) is scored and (score is None) is (not scored)
    assert bool(patterns) is scored
    assert scored_on == ([False] if scored else [])     # once, and off the event loop's thread
