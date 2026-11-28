"""p04b: a model-written module must import, not just parse.

Production run 32 (23 Nov 2026): the model's workflow_engine.py parsed and named nothing undefined, but its class body
called WorkflowState("trialing") for an invented Subscription workflow whose states were never added to the enum.
That raises at import time, so the generated app's main.py could not import: pytest collected nothing (s06 failed)
and every entity endpoint answered 500. import_error() imports the module in the sandbox (like p04_backend's own
checks) and returns the exception text; the caller then uses its deterministic fallback.
"""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from aether_os.core.sandbox.runner import SandboxUnavailable

logger = logging.getLogger(__name__)

_CHECK = """\
import importlib, sys
sys.path.insert(0, '.')
if {src!r}:
    sys.path.insert(1, {src!r})
try:
    importlib.import_module({module!r})
except ModuleNotFoundError as e:
    if (e.name or '').split('.')[0] in {local!r}:   # the app's own module: the import itself is wrong
        print('IMPORT_FAILED', type(e).__name__ + ': ' + str(e)[:300])
        sys.exit(3)
    print('MISSING', e)   # a dependency the sandbox lacks: not a defect of the module itself
except Exception as e:
    print('IMPORT_FAILED', type(e).__name__ + ': ' + str(e)[:300])
    sys.exit(3)
"""


def _local_modules(src_dir: Optional[Path]) -> list:
    if not src_dir or not src_dir.is_dir():
        return []
    return sorted({p.stem for p in src_dir.glob("*.py")} | {p.name for p in src_dir.iterdir() if p.is_dir()})


async def import_error(code: str, module: str, work_dir: Path, src_dir: Optional[Path] = None) -> Optional[str]:
    """"<ExcType>: message" when importing `code` as `module` raises, else None (also None when it cannot be judged:
    test env, or only a missing third-party dependency). Raises SandboxUnavailable when the sandbox cannot run it: the
    check used to be skipped silently, so modules shipped unchecked (KAN-245).

    src_dir: the generated app's src/, put on sys.path so the module imports the app's real modules. Without it run
    0d635629's `from models.task import Task` raised ModuleNotFoundError, which counted as "a dependency the sandbox
    lacks", and the module shipped; a missing name of the app's own modules now fails the check."""
    if os.environ.get("ENVIRONMENT") == "test":
        return None
    from aether_os.core.sandbox import phase_exec
    tmp = Path(tempfile.mkdtemp(prefix="p04b_import_", dir=str(work_dir)))
    try:
        (tmp / f"{module}.py").write_text(code)
        res = await phase_exec.run(["python3", "-c", _CHECK.format(module=module, src=str(src_dir.resolve()) if src_dir else '', local=_local_modules(src_dir))], cwd=tmp, timeout=30, text=True)
        if res.returncode == 3:
            out = (res.stdout or "") + (res.stderr or "")
            line = next((ln for ln in out.splitlines() if ln.startswith("IMPORT_FAILED")), out.strip()[-300:])
            return line.replace("IMPORT_FAILED ", "", 1)
        return None
    except SandboxUnavailable:
        raise   # the generated code was not run: the phase fails loudly instead of skipping the check
    except Exception as e:
        logger.warning("p04b: import check for %s could not run: %s", module, e)
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
