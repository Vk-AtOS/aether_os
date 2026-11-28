"""P07a: repair of routers/crud.py after a failed startup import, by small verified patches (KAN-212).

Run 13 (22 Nov 2026) got a whole-file rewrite cut off mid-call; #59 rejected it, but the repair was still a blind
rewrite of a large file. The model now sees the numbered lines around the traceback and returns find/replace patches.
"""
from __future__ import annotations

import logging
from pathlib import Path

from aether_os.core.codegen.import_convention import APP_IMPORT_RULES, absolute_imports
from aether_os.core.codegen.patching import apply_verified, build_prompt, error_context, request_patches

logger = logging.getLogger(__name__)

# This hint used to say "relative imports (use ..models, not models)" - the opposite of the app's convention: run
# 0d635629's repair followed it and broke crud.py with `from .. import models`.
_HINTS = ("Common causes: 1. imports of non-existent model classes 2. hallucinated schema imports that do not exist in "
          "schemas.py 3. imports that break the app's convention. " + APP_IMPORT_RULES
          + " Keep `all_routers` at the end of the file.")


def snapshot(src_dir: Path) -> dict:
    """The app's .py sources, so a repair that leaves the app still not importing can be undone."""
    out = {}
    for f in src_dir.rglob("*.py"):
        try:
            out[f] = f.read_text()
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("[p07a] snapshot of %s failed: %s", f, exc)
    return out


def restore(snap: dict) -> list:
    """Write back every file whose text changed since `snap`; returns the restored paths."""
    restored = []
    for f, text in snap.items():
        try:
            if f.read_text() != text:
                f.write_text(text)
                restored.append(f)
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("[p07a] restore of %s failed: %s", f, exc)
    return restored


def normalise_tree(src_dir: Path) -> list:
    """Deterministic first repair: every app module (never tests) to the import convention. Returns changed files."""
    changed = [f for f in src_dir.rglob("*.py")
               if not f.name.startswith(("test_", "conftest")) and "tests" not in f.relative_to(src_dir).parts]
    return _normalise(src_dir, changed)


def _normalise(src_dir: Path, touched: list) -> list:
    """Hold every patched file to the import convention, whatever the model wrote."""
    changed = []
    for f in touched:
        if f.suffix != ".py":
            continue
        try:
            text = f.read_text()
            fixed = absolute_imports(text, f.resolve().relative_to(src_dir.resolve()).as_posix(), src_dir)
            if fixed != text:
                f.write_text(fixed)
                changed.append(f)
                logger.info("[p07a] %s made to use the app's absolute imports", f.name)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            logger.warning("[p07a] import normalisation of %s failed: %s", f, exc)
    return changed


def _may_patch(src_dir: Path, crud: Path, error_text: str):
    """crud.py, or an app module under src/ that the traceback names; never tests, never outside src/.

    Production acceptance run 19 (22 Nov 2026): the import failed in workflow_engine.py and the only allowed file was
    crud.py, so the model's correct patch was rejected and s06 ran no test.
    """
    src = src_dir.resolve()

    def allowed(target: Path) -> bool:
        if target == crud.resolve():
            return True
        if target.suffix != ".py" or not target.is_relative_to(src):
            return False
        rel = target.relative_to(src)
        if rel.name.startswith(("test_", "conftest")) or "tests" in rel.parts:
            return False
        return str(rel) in error_text or rel.name in error_text
    return allowed


async def repair_crud(src_dir: Path, error_text: str) -> bool:
    """True when at least one verified patch was applied to crud.py (or another project file the traceback names)."""
    root = src_dir.parent
    crud = src_dir / "routers" / "crud.py"
    source = error_context(root, error_text)
    if "routers/crud.py" not in source:   # the traceback did not point at it: show its head so `find` can match
        head = "\n".join(f"{n}| {ln[:300]}" for n, ln in enumerate(crud.read_text().splitlines()[:60], 1))
        source += f"\n--- {crud.relative_to(root)} (lines 1-60)\n{head}"
    prompt = build_prompt("You are a FastAPI developer. Importing the generated app fails.", error_text, source,
                          example=str(crud.relative_to(root)), extra=_HINTS)
    report = await apply_verified(root, await request_patches(prompt, "[p07a] crud repair"),
                                  _may_patch(src_dir, crud, error_text), "[p07a] crud repair")
    report.log("[p07a] crud repair", 1)
    _normalise(src_dir, report.touched)
    return report.applied > 0
