"""The generated backend's import convention, enforced on code written by a model or a repair.

The app runs with its src/ directory on sys.path (uvicorn main:app from src/, and main.py adds its own directory for
`src.main:app`), so every module is imported by its absolute name from src/: `import models`, `from schemas import
TaskCreate`, `from routers.crud import all_routers`. models.py is a single module, not a package.

Run 0d635629 (28 Nov 2026): p04b's model-written workflow_engine.py imported `from models.task import Task` (no such
package), then p07a's import repair - whose prompt even said "use ..models, not models" - rewrote crud.py to
`from .. import models` ("attempted relative import beyond top-level package"), and s06 ran no test. The older
normalisers (`from\\s*\\.+\\s*(\\w)` -> `from \\1`) turned `from .. import models` into the syntax error
`from import models`. absolute_imports() rewrites both mistakes to the convention, using the files that exist.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

_REL = re.compile(r"^(?P<indent>[ \t]*)from[ \t]*(?P<dots>\.+)[ \t]*(?P<mod>[\w.]*)[ \t]+import[ \t]+(?P<rest>.+)$",
                  re.M)
_ABS = re.compile(r"^(?P<indent>[ \t]*)from[ \t]+(?P<mod>\w+(?:\.\w+)+)[ \t]+import[ \t]", re.M)

APP_IMPORT_RULES = (
    "Import convention of this app: src/ is on sys.path, so import every app module by its absolute name from src/ "
    "(`import models`, `from schemas import TaskCreate`, `from database import get_db`, "
    "`from routers.crud import all_routers`). Never use relative imports (`from .x`, `from .. import x`). "
    "models.py is one module, not a package: `from models import Task`, never `from models.task import Task`."
)


def _exists(src: Optional[Path], parts: list) -> bool:
    if src is None or not parts:
        return False
    base = src.joinpath(*parts)
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file() or base.is_dir()


def _flat_module(src: Optional[Path], top: str) -> bool:
    """`top` is a plain module file under src/ (models.py), not a package."""
    return src is not None and (src / f"{top}.py").is_file() and not (src / top).is_dir()


def _resolve(file_rel: str, dots: str, mod: str, src: Optional[Path]) -> list:
    """Absolute dotted parts a relative import means for the file at `file_rel` (relative to src/)."""
    package = list(Path(file_rel).parent.parts) if file_rel else []
    up = len(dots) - 1
    base = package[: len(package) - up] if up <= len(package) else []   # beyond the top level: the top level
    if not mod:
        return base
    parts = mod.split(".")
    if _exists(src, base + parts) or not _exists(src, parts):
        return base + parts
    return parts      # `from .schemas` inside routers/ means the top-level schemas module


def absolute_imports(code: str, file_rel: str = "", src_dir: Optional[Path] = None) -> str:
    """`code` with every relative import made absolute and `from flat_module.sub import X` made `from flat_module
    import X`. file_rel: the file's path relative to src/ ("" = a top-level module). src_dir: used to tell which
    modules exist; without it a relative import resolves against the file's package."""
    src = src_dir.resolve() if src_dir else None

    def rel(m: re.Match) -> str:
        target = _resolve(file_rel, m.group("dots"), m.group("mod"), src)
        rest = m.group("rest").rstrip()
        if target:
            return f"{m.group('indent')}from {'.'.join(target)} import {rest}"
        # `from .. import models` at the top level is `import models`; the parentheses form must lose its parens
        if rest.startswith("(") and rest.endswith(")"):
            rest = rest[1:-1].strip().rstrip(",")
        elif rest.startswith("("):
            return m.group(0)       # a multi-line `from . import (` block: left for the import check to report
        return f"{m.group('indent')}import {rest}"

    def flat(m: re.Match) -> str:
        top = m.group("mod").split(".")[0]
        if _flat_module(src, top):
            return f"{m.group('indent')}from {top} import "
        return m.group(0)

    return _ABS.sub(flat, _REL.sub(rel, code))


def has_relative_import(code: str) -> bool:
    return bool(_REL.search(code))
