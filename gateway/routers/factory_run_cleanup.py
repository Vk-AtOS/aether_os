"""
AetherOS — Factory Run Post-Build Cleanup / Maintenance Hooks
Extracted from factory_run_background.py to keep it under 400 lines.

Contains post-pipeline-completion hooks (non-fatal, all exceptions logged):
  1. Persist quality score to the runs table
  2. Record GlobalPattern aggregate learning entry
  3. Extract learning-loop patterns from the completed run
"""
from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)


async def run_post_build_hooks(
    *,
    run_id: str,
    domain: str,
    user_id: Optional[str],
    org_id: str,
) -> None:
    """Execute all post-build maintenance hooks for a completed pipeline run.

    Every hook is independently wrapped so a failure in one never silences the
    others.  All exceptions are logged at debug/info level — these are
    best-effort background tasks, not business-critical paths.
    """
    # A quality score and a learned "good pattern" are for builds that completed. The static score only reads the
    # files, so run 0d635629, blocked at s06 with an app that did not even import, was saved with quality_score=100
    # and recorded as a 100-point GlobalPattern for the domain.
    status = await _final_status(run_id)
    if status != "completed":
        logger.info("[post-build] run %s ended %s: no quality score and no GlobalPattern recorded", run_id, status)
        return await _learning_hook(run_id, user_id, org_id)

    # Scored ONCE, in a worker thread: this hook called the synchronous score_project (vite build + bandit
    # subprocesses) twice on the event loop, freezing the gateway for ~30s after every run; in run 0d635629 a
    # concurrent GET /factory/runs/{id} could not even open a DB connection in that window (503 "Database
    # unreachable ... ConnectionError" - a 5s connect timeout, not pool exhaustion).
    from aether_os.core.projects import get_project_manager
    from aether_os.core.quality.score_async import score_project_async
    _qscore = None
    try:
        _project_dir = get_project_manager().get_project_dir(run_id)
        if _project_dir.exists():
            _qscore = await score_project_async(_project_dir, use_cache=False)
    except Exception as _sce:
        logger.warning("[post-build] scoring run %s failed: %s", run_id, _sce)

    # 1. Persist quality score to runs table
    if _qscore is not None:
        try:
            from aether_os.core.db import get_session_factory as _gsf_qs
            from aether_os.core.models import Run as _Run_qs
            from sqlalchemy import update as _upd_qs
            async with _gsf_qs()() as _s_qs:
                await _s_qs.execute(
                    _upd_qs(_Run_qs).where(_Run_qs.id == run_id)
                    .values(quality_score=int(_qscore.total))
                )
                await _s_qs.commit()
            logger.info("[post-build] quality_score=%d saved for run %s", _qscore.total, run_id)
        except Exception as _qse:
            logger.warning("[post-build] quality score persist failed: %s", _qse)

    # 2. Record GlobalPattern aggregate learning
    if _qscore is not None:
        try:
            from aether_os.core.db import get_session_factory as _gsf_gp2
            from aether_os.core.services.global_pattern_service import record_global_pattern
            async with _gsf_gp2()() as _s_gp:
                await record_global_pattern(
                    run_id=run_id,
                    domain=domain or "general",
                    quality_score_total=float(_qscore.total),
                    quality_details=_qscore.details,
                    session=_s_gp,
                )
            logger.info("[post-build] GlobalPattern recorded domain=%s score=%.1f", domain, _qscore.total)
        except Exception as _gpe:
            logger.warning("[post-build] GlobalPattern skipped: %s", _gpe)

    await _learning_hook(run_id, user_id, org_id)


async def _final_status(run_id: str) -> Optional[str]:
    """The run's stored status (the pipeline wrote it before these hooks run); None when it cannot be read."""
    try:
        from aether_os.core.db import get_session_factory
        from aether_os.core.models import Run
        async with get_session_factory()() as session:
            run = await session.get(Run, run_id)
            return run.status if run else None
    except Exception as exc:
        logger.warning("[post-build] could not read the status of run %s: %s", run_id, exc)
        return None


async def _learning_hook(run_id: str, user_id: Optional[str], org_id: str) -> None:
    # 3. Learning loop — extract patterns from the run
    if user_id and org_id:
        try:
            from aether_os.core.services import learning_service as _ls2
            from aether_os.core.db import get_session_factory as _gsf_ls
            async with _gsf_ls()() as _s_ls:
                await _ls2.extract_patterns_from_run(run_id, org_id, user_id, _s_ls)
            logger.info("[post-build] Learning patterns extracted for user %s", user_id)
        except Exception as _le:
            logger.debug("[post-build] Learning loop skipped: %s", _le)
