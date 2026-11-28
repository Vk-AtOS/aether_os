"""Run 0d635629 (28 Nov 2026): s06 blocked because the generated app no longer imported.

1. p04b's model-written workflow_engine.py did `from models.task import Task` (models.py is one module); its import
   check ran the module alone, the ModuleNotFoundError counted as "a missing dependency", and it shipped.
2. p07a's import repair - prompted "relative imports (use ..models, not models)" - rewrote routers/crud.py to
   `from .. import models` ("attempted relative import beyond top-level package") and kept the broken patches.
3. The older normalisers turned `from .. import models` into the syntax error `from import models`.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from aether_os.core.codegen.import_convention import APP_IMPORT_RULES, absolute_imports, has_relative_import
from aether_os.phases.p07a_unit_testing import crud_repair
from aether_os.phases.p07b_self_healing.patch_repair import flatten_imports
from aether_os.phases.p07b_self_healing.quality_helpers import fix_crud_relative_imports

RUN_CRUD = "from .. import models\nfrom .. import schemas\nfrom ..schemas import TeamCreate, TaskCreate\nall_routers = []\n"


def _app(root: Path, crud: str = "import models\nall_routers = []\n",
         workflow: str = "from models.task import Task\n") -> Path:
    src = root / "src"
    (src / "routers").mkdir(parents=True)
    (src / "__init__.py").write_text("")
    (src / "models.py").write_text("Task = 'task'\n")
    (src / "schemas.py").write_text("TeamCreate = TaskCreate = 1\n")
    (src / "workflow_engine.py").write_text(workflow)
    (src / "routers" / "__init__.py").write_text("from .crud import all_routers\n")
    (src / "routers" / "crud.py").write_text(crud)
    (src / "main.py").write_text("import os, sys\nsys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
                                 "import workflow_engine\nfrom routers import all_routers\napp = object()\n")
    return src


def test_relative_and_flat_module_imports_become_the_convention(tmp_path):
    src = _app(tmp_path)
    crud = absolute_imports(RUN_CRUD, "routers/crud.py", src)
    assert crud.splitlines()[:3] == ["import models", "import schemas", "from schemas import TeamCreate, TaskCreate"]
    assert absolute_imports("from .crud import all_routers\n", "routers/__init__.py", src) == \
        "from routers.crud import all_routers\n"
    assert absolute_imports("from models.task import Task\n", "workflow_engine.py", src) == "from models import Task\n"
    (src / "pkg").mkdir()                     # a real package keeps its submodule imports
    assert absolute_imports("from pkg.mod import X\n", "a.py", src) == "from pkg.mod import X\n"
    assert absolute_imports("from . import (a, b)\n", "", None) == "import a, b\n"
    assert not has_relative_import(crud)


def test_the_old_normalisers_no_longer_write_a_syntax_error():
    for fixed in (fix_crud_relative_imports(RUN_CRUD), flatten_imports(RUN_CRUD)):
        compile(fixed, "crud.py", "exec")
        assert fixed.startswith("import models\n")


def test_repair_prompts_state_the_absolute_convention():
    assert "use ..models" not in crud_repair._HINTS and APP_IMPORT_RULES in crud_repair._HINTS
    from aether_os.phases.p07b_self_healing import patch_repair
    assert APP_IMPORT_RULES in patch_repair._RULES


@pytest.fixture
def local_exec(monkeypatch):
    """phase_exec.run as a plain subprocess with this interpreter (no sandbox in unit tests)."""
    from aether_os.core.sandbox import phase_exec

    async def run(argv, cwd=None, timeout=None, text=True, env=None, **kw):
        argv = [sys.executable if a == "python3" else a for a in argv]
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    monkeypatch.setattr(phase_exec, "run", run)
    monkeypatch.delenv("ENVIRONMENT", raising=False)


def test_p07a_fixes_the_run_deterministically_without_the_model(local_exec, tmp_path, monkeypatch):
    from aether_os.phases.p07a_unit_testing import task_agent as p07a
    src = _app(tmp_path, crud=RUN_CRUD)

    async def no_model(*a, **k):
        raise AssertionError("the model must not be asked: the import convention fixes this")
    monkeypatch.setattr(crud_repair, "request_patches", no_model)
    res = asyncio.run(p07a._exec_validate_startup(src, tmp_path / "out"))
    assert res == {"passed": True, "error": None, "fixed": True}
    assert (src / "workflow_engine.py").read_text() == "from models import Task\n"
    assert (src / "routers" / "crud.py").read_text().startswith("import models\n")


def test_p07a_undoes_a_model_repair_that_leaves_the_app_not_importing(local_exec, tmp_path, monkeypatch):
    from aether_os.phases.p07a_unit_testing import task_agent as p07a
    src = _app(tmp_path, crud="import models\nfrom schemas import Missing\nall_routers = []\n", workflow="x = 1\n")
    before = {p: p.read_text() for p in src.rglob("*.py")}

    async def bad_patch(prompt, tag, timeout=60.0):
        assert "Never use relative imports" in prompt
        return [{"file": "src/routers/crud.py", "find": "from schemas import Missing", "replace": "from src.schemas import Missing"}]
    monkeypatch.setattr(crud_repair, "request_patches", bad_patch)
    res = asyncio.run(p07a._exec_validate_startup(src, tmp_path / "out"))
    assert res["passed"] is False and "Missing" in res["error"]
    assert {p: p.read_text() for p in src.rglob("*.py")} == before          # nothing broken was kept


def test_p04b_import_check_fails_a_missing_app_module_and_the_normaliser_fixes_it(local_exec, tmp_path):
    from aether_os.phases.p04b_business_logic.import_check import import_error
    src = _app(tmp_path)
    code = "from models.task import Task\nSTATE = Task\n"
    assert "models.task" in asyncio.run(import_error(code, "workflow_engine", tmp_path, src))
    fixed = absolute_imports(code, "workflow_engine.py", src)
    assert asyncio.run(import_error(fixed, "workflow_engine", tmp_path, src)) is None
    # a third-party package the sandbox lacks is still not held against the module
    assert asyncio.run(import_error("import not_installed_pkg_x\n", "m", tmp_path, src)) is None
