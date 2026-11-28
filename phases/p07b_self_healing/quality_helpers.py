"""
P07b Quality Helpers — deterministic self-healing patches triggered by QualityMonitor.

Covers two known failure patterns:
  auth_failure  — duplicate UNIQUE-field values in src/seed.py
                  (e.g. two records with the same email/slug/file_path)
  empty_crud    — relative imports in src/routers/crud.py
                  (e.g. `from .schemas import …` instead of `from schemas import …`)

Each fixer returns either the fixed file content (str) or None if no fixable
pattern was found.  The caller is responsible for writing the patched content
back to disk.
"""
from __future__ import annotations

import ast
import logging
import re
from pathlib import Path
from typing import Optional

from aether_os.core.codegen.import_convention import absolute_imports
from aether_os.core.error_registry import ErrorCategory, get_registry
from aether_os.core.repair_learning import BugClass, RepairEvent, learn_from_repair

logger = logging.getLogger(__name__)


def _record_repair(
    category: ErrorCategory,
    detail: str,
    phase: str = "p07b_self_healing",
    bug_class: Optional[BugClass] = None,
    domain: str = "unknown",
    entity: str = "unknown",
    file_path: str = "",
) -> None:
    """Record a successful repair to the error registry and trigger validator learning."""
    try:
        reg = get_registry()
        reg.record(category=category, phase=phase, detail=detail, fix_applied=True)
    except Exception as e:
        logger.warning("p07b: error_registry record failed (non-fatal): %s", e)

    if bug_class is not None:
        event = RepairEvent(
            bug_class=bug_class,
            domain=domain,
            entity=entity,
            file_path=file_path,
            fix_applied=detail,
        )
        learn_from_repair(event)


# ── Seed unique-field deduplication ─────────────────────────────────────────────

# Fields that are expected to be UNIQUE in the generated models
_KNOWN_UNIQUE_FIELDS = frozenset({"email", "username", "slug", "file_path", "code", "sku"})


def fix_seed_unique_violations(seed_content: str) -> Optional[str]:
    """Detect duplicate keyword-argument string literals for known unique fields
    in seed.py and make each value unique by appending a sequential suffix.

    Returns the patched content, or None if no duplicates were found.

    Example — before::

        User(email="admin@example.com"),
        User(email="admin@example.com"),   # duplicate → UNIQUE constraint error

    After::

        User(email="admin@example.com"),
        User(email="admin@example.com_2"),  # made unique
    """
    changed = False

    for field_name in _KNOWN_UNIQUE_FIELDS:
        # Pattern: field_name="value" or field_name='value'
        pattern = re.compile(
            r'(\b' + re.escape(field_name) + r'\s*=\s*)(["\'])(.+?)\2',
            re.MULTILINE,
        )

        # Collect all occurrences: (match_start, match_end, value)
        occurrences = [(m.start(), m.end(), m.group(3)) for m in pattern.finditer(seed_content)]

        # Count how many times each value appears
        value_counts: dict[str, int] = {}
        for _, _, val in occurrences:
            value_counts[val] = value_counts.get(val, 0) + 1

        # Only process fields that have at least one duplicate
        has_duplicate = any(c > 1 for c in value_counts.values())
        if not has_duplicate:
            continue

        # Walk through and replace each duplicate (starting from the 2nd occurrence)
        # We rebuild the string from right to left so offsets stay valid
        seen: dict[str, int] = {}
        replacements: list[tuple[int, int, str]] = []

        for start, end, val in occurrences:
            seen[val] = seen.get(val, 0) + 1
            if seen[val] > 1:
                # Append _{n} suffix inside the string literal
                quote = seed_content[start + len(field_name):].lstrip()[1]  # ' or "
                new_val = f"{val}_{seen[val]}"
                replacement = f'{field_name}={quote}{new_val}{quote}'
                replacements.append((start, end, replacement))

        # Apply replacements from right to left to preserve offsets
        for start, end, replacement in reversed(replacements):
            seed_content = seed_content[:start] + replacement + seed_content[end:]
            changed = True
            logger.info(
                "[quality_helpers] Deduped seed field '%s' — applied suffix to occurrence at offset %d",
                field_name, start,
            )

    if changed:
        _record_repair(
            ErrorCategory.SEED_UNIQUE_VIOLATION,
            "Deduplicated UNIQUE-field values in seed.py (suffix appended to duplicates)",
            bug_class=BugClass.SEED_UNIQUE_VIOLATION,
            entity="seed",
            file_path="src/seed.py",
        )
    return seed_content if changed else None


# ── Crud.py relative import fixer ────────────────────────────────────────────────

def fix_crud_relative_imports(crud_content: str) -> Optional[str]:
    """Replace relative imports in crud.py with flat absolute imports.

    The generated app runs from the src/ directory so all sibling modules
    (models, schemas, database, auth) are importable without a package prefix.

    Returns the patched content, or None if no relative imports were found.

    Before::

        from .schemas import InvoiceCreate, InvoiceOut
        from ..database import get_db

    After::

        from schemas import InvoiceCreate, InvoiceOut
        from database import get_db
    """
    original = crud_content
    # The shared convention normaliser: the regex used here (`from\s*\.+\s*(\w)` -> `from \1`) turned
    # `from .. import models` into the syntax error `from import models` (run 0d635629's repair wrote exactly that).
    crud_content = absolute_imports(crud_content)

    if crud_content == original:
        return None

    logger.info("[quality_helpers] Fixed relative imports in crud.py")
    _record_repair(
        ErrorCategory.RELATIVE_IMPORT,
        "Replaced relative imports (from .X / import .X) with flat absolute imports in crud.py",
        bug_class=BugClass.RELATIVE_IMPORT,
        entity="crud",
        file_path="src/routers/crud.py",
    )
    return crud_content


# ── File locators ──────────────────────────────────────────────────────────────

def find_seed_py(project_dir: Path) -> Optional[Path]:
    """Return the path to src/seed.py inside the project, or None if missing."""
    candidates = [
        project_dir / "p04_backend" / "backend_codegen",
        project_dir / "p03_scaffolding",
        project_dir,
    ]
    for base in candidates:
        # Walk subdirectories: the backend lives under a named project subdir
        if not base.exists():
            continue
        for candidate_seed in base.rglob("seed.py"):
            parts = candidate_seed.parts
            # Must be inside a src/ directory and not in __pycache__ or .venv
            if any(skip in parts for skip in ("__pycache__", ".venv", "venv", "node_modules")):
                continue
            if "src" in parts:
                return candidate_seed
    return None


def find_crud_py(project_dir: Path) -> Optional[Path]:
    """Return the path to src/routers/crud.py inside the project, or None if missing."""
    candidates = [
        project_dir / "p04_backend" / "backend_codegen",
        project_dir / "p03_scaffolding",
        project_dir,
    ]
    for base in candidates:
        if not base.exists():
            continue
        for candidate_crud in base.rglob("crud.py"):
            parts = candidate_crud.parts
            if any(skip in parts for skip in ("__pycache__", ".venv", "venv", "node_modules")):
                continue
            if "src" in parts:
                return candidate_crud
    return None


def _class_names(path: Path) -> set:
    try:
        tree = ast.parse(path.read_text())
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        logger.warning("p07b: cannot read class names from %s: %s", path, exc)
        return set()
    return {n.name for n in tree.body if isinstance(n, ast.ClassDef)}


def entities_the_app_defines(src_dir: Path, entities: list, need_schemas: bool) -> list:
    """The entities the generated app really has: a model class in models.py and, for CRUD, <Name>Create and
    <Name>Update in schemas.py.

    The fallback used to emit routes for every architecture entity. Users are usually handled by auth.py with no
    UserCreate schema, so on production acceptance run 14 (22 Nov 2026) the fallback wrote
    `from schemas import UserCreate, ...` over a working crud.py and the app no longer imported.
    """
    models = _class_names(src_dir / "models.py")
    schemas = _class_names(src_dir / "schemas.py") if need_schemas else set()
    keep = []
    for e in entities:
        name = e.get("name", "")
        if name not in models:
            continue
        if need_schemas and not {f"{name}Create", f"{name}Update"} <= schemas:
            continue
        keep.append(e)
    return keep


def apply_deterministic_fallback(project_dir: Path, entities: list, input_data: dict) -> None:
    """Re-generate crud.py and seed.py from the deterministic fallback generator.

    Called on attempt >= 2 so LLM retry loops that produce broken code are interrupted
    and replaced with a structurally correct baseline that passes syntax checks.
    """
    try:
        from aether_os.phases.p04a_backend_codegen.crud_generator import (  # noqa: PLC0415
            _fallback_crud_routers,
            _fallback_seed,
        )
        from aether_os.phases.p07a_unit_testing.task_agent import _normalise_entities  # noqa: PLC0415
        # Bare entity names ("Task") crashed the generator with "'str' object has no attribute 'get'" (acceptance run 11).
        entities = _normalise_entities(entities)
        project_name = input_data.get("project_name", "App") if isinstance(input_data, dict) else "App"
        crud_path = find_crud_py(project_dir)
        seed_path = find_seed_py(project_dir)
        if crud_path and crud_path.exists():
            crud_entities = entities_the_app_defines(crud_path.parent.parent, entities, need_schemas=True)
            if crud_entities:
                fallback_code = _fallback_crud_routers(crud_entities)
                compile(fallback_code, "crud.py", "exec")
                crud_path.write_text(fallback_code)
                logger.info("p07b: switched to deterministic fallback crud generator at %s (%s)", crud_path,
                            [e["name"] for e in crud_entities])
            else:
                logger.warning("p07b: fallback crud skipped: no entity has a model and Create/Update schemas")
        if seed_path and seed_path.exists():
            seed_entities = entities_the_app_defines(seed_path.parent, entities, need_schemas=False)
            if seed_entities:
                seed_path.write_text(_fallback_seed(project_name, seed_entities))
                logger.info("p07b: switched to deterministic fallback seed generator at %s", seed_path)
    except Exception as _fb_exc:
        logger.warning("p07b: fallback generator failed: %s", _fb_exc)

def _not_app_code(rel_parts) -> bool:
    """Installed packages and machine state, never the generated app: hidden dirs (.deps-<hash>, .pipwork-*,
    .sandbox_home, .pytest_cache, .venv), site-packages, node_modules, caches."""
    return any(part.startswith(".") or part in ("__pycache__", "node_modules", "venv", "site-packages", "dist-packages")
               for part in rel_parts)


def find_file(project_dir: Path, pattern: str) -> Optional[Path]:
    """The deepest match of `pattern` in the generated app (p04_backend/.../src beats the run root).

    Prod run fc377ca1: the run's dependency dir `.deps-<hash>` holds sqlalchemy's own test suite, the deepest
    `test_*.py` was sqlalchemy/testing/suite/test_*.py, and s07 "healed" against it - pytest from that dir imported
    sqlalchemy/testing/warnings.py as `warnings` and failed 5 times while the app's 7 tests passed. Installed
    packages are never searched now (also not as a fallback)."""
    root = project_dir
    candidates = [p for p in project_dir.rglob(pattern) if not _not_app_code(p.relative_to(root).parts[:-1])]
    matches = [p for p in candidates if "p03_scaffolding" not in p.parts] or candidates
    matches.sort(key=lambda p: len(p.parts), reverse=True)
    return matches[0] if matches else None
