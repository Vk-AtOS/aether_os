"""
Repair → Auto-Validator learning loop.

When p07b_self_healing fixes a bug, this module:
1. Classifies the repair by bug class (RELATIVE_IMPORT, SEED_UNIQUE_VIOLATION, etc.)
2. Generates a static validator function for that bug class
3. Records {bug_class, domain, created_at} in <AETHER_STATE_DIR>/knowledge_graph/learned_validators.json (data only)
4. core/validators/registry.py rebuilds one validator per learned bug class from its fixed template here, in-process;
   no file from the (shared, writable) state dir is ever imported or executed.
"""
from __future__ import annotations

import ast
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional

from aether_os.core.run_app import safe_fs
from aether_os.core.state_paths import learned_validators_store, state_dir

logger = logging.getLogger(__name__)

# The learned catalogue is runtime DATA (core/state_paths): in the package it was lost on deploy (KAN-281).
_VALIDATOR_STORE = learned_validators_store()

_SAFE_TEXT = re.compile(r"[^A-Za-z0-9_ .-]")


# ---------------------------------------------------------------------------
# BugClass enum
# ---------------------------------------------------------------------------

class BugClass(str, Enum):
    RELATIVE_IMPORT = "relative_import"
    SEED_UNIQUE_VIOLATION = "seed_unique_violation"
    MISSING_ROUTER = "missing_router"
    BARE_EXCEPT = "bare_except"
    SQL_INJECTION = "sql_injection"
    HARDCODED_SECRET = "hardcoded_secret"
    MISSING_AUTH = "missing_auth"
    MISSING_PAGINATION = "missing_pagination"


# ---------------------------------------------------------------------------
# RepairEvent dataclass
# ---------------------------------------------------------------------------

@dataclass
class RepairEvent:
    bug_class: BugClass
    domain: str
    entity: str
    file_path: str
    fix_applied: str
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


# ---------------------------------------------------------------------------
# Validator source-code generators
# ---------------------------------------------------------------------------

def _validator_relative_import(event: RepairEvent) -> str:
    """Generate a validator that detects relative imports in router files."""
    return f'''\
"""
Auto-generated validator — BugClass.RELATIVE_IMPORT
Domain: {event.domain!r}  Entity: {event.entity!r}
Generated: {event.timestamp}
"""
import re
from pathlib import Path


def validate(output_dir: str) -> list[str]:
    """Return violation messages for any relative imports found in router py files."""
    violations: list[str] = []
    routers_dir = Path(output_dir)
    pattern = re.compile(r\'from\\s*\\.+\\s*\\w|import\\s*\\.+\\s*\\w\', re.MULTILINE)
    for py_file in routers_dir.rglob("*.py"):
        try:
            text = py_file.read_text(encoding="utf-8")
        except Exception as exc:
            violations.append(f"[relative_import] could not read {{py_file}}: {{exc}}")
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if pattern.search(line):
                violations.append(
                    f"[relative_import] {{py_file}}:{{lineno}}: relative import detected: {{line.strip()!r}}"
                )
    return violations
'''


def _validator_seed_unique_violation(event: RepairEvent) -> str:
    """Generate a validator that detects duplicate unique-field values in seed.py."""
    return f'''\
"""
Auto-generated validator — BugClass.SEED_UNIQUE_VIOLATION
Domain: {event.domain!r}  Entity: {event.entity!r}
Generated: {event.timestamp}
"""
import re
from pathlib import Path

_UNIQUE_FIELDS = frozenset({{"email", "username", "slug", "file_path", "code", "sku"}})


def validate(output_dir: str) -> list[str]:
    """Return violation messages for duplicate unique-field values in seed.py."""
    violations: list[str] = []
    for seed_file in Path(output_dir).rglob("seed.py"):
        try:
            text = seed_file.read_text(encoding="utf-8")
        except Exception as exc:
            violations.append(f"[seed_unique] could not read {{seed_file}}: {{exc}}")
            continue
        for field_name in _UNIQUE_FIELDS:
            pattern = re.compile(
                r\'\\b\' + re.escape(field_name) + r\'\\s*=\\s*(["\\\'])(.+?)\\1\',
                re.MULTILINE,
            )
            seen: dict[str, int] = {{}}
            for m in pattern.finditer(text):
                val = m.group(2)
                seen[val] = seen.get(val, 0) + 1
            for val, count in seen.items():
                if count > 1:
                    violations.append(
                        f"[seed_unique] {{seed_file}}: field {{field_name!r}} value {{val!r}} appears {{count}} times"
                    )
    return violations
'''


def _validator_missing_router(event: RepairEvent) -> str:
    """Generate a validator that detects missing routers/__init__.py."""
    return f'''\
"""
Auto-generated validator — BugClass.MISSING_ROUTER
Domain: {event.domain!r}  Entity: {event.entity!r}
Generated: {event.timestamp}
"""
from pathlib import Path


def validate(output_dir: str) -> list[str]:
    """Return violation messages when a routers/__init__.py is absent."""
    violations: list[str] = []
    for routers_dir in Path(output_dir).rglob("routers"):
        if not routers_dir.is_dir():
            continue
        init_file = routers_dir / "__init__.py"
        if not init_file.exists():
            violations.append(
                f"[missing_router] {{routers_dir}}: missing __init__.py — routers will not be importable"
            )
    return violations
'''


def _validator_bare_except(event: RepairEvent) -> str:
    """Generate a validator that detects bare except clauses."""
    return f'''\
"""
Auto-generated validator — BugClass.BARE_EXCEPT
Domain: {event.domain!r}  Entity: {event.entity!r}
Generated: {event.timestamp}
"""
import ast
from pathlib import Path


def validate(output_dir: str) -> list[str]:
    """Return violation messages for bare except clauses in generated Python files."""
    violations: list[str] = []
    for py_file in Path(output_dir).rglob("*.py"):
        try:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except Exception as exc:
            violations.append(f"[bare_except] {{py_file}}: could not parse: {{exc}}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                violations.append(
                    f"[bare_except] {{py_file}}:{{node.lineno}}: bare except clause without exception type"
                )
    return violations
'''


def _validator_sql_injection(event: RepairEvent) -> str:
    """Generate a validator that detects raw string interpolation in SQL."""
    return f'''\
"""
Auto-generated validator — BugClass.SQL_INJECTION
Domain: {event.domain!r}  Entity: {event.entity!r}
Generated: {event.timestamp}
"""
import re
from pathlib import Path

# Matches text(f"...") or execute(f"...") — f-strings inside SQL calls are suspicious
_SQL_FSTRING_RE = re.compile(
    r\'(?:text|execute|cursor\\.execute)\\s*\\(\\s*f["\\\']\'
)


def validate(output_dir: str) -> list[str]:
    """Return violation messages for f-string interpolation inside SQL calls."""
    violations: list[str] = []
    for py_file in Path(output_dir).rglob("*.py"):
        try:
            text = py_file.read_text(encoding="utf-8")
        except Exception as exc:
            violations.append(f"[sql_injection] could not read {{py_file}}: {{exc}}")
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if _SQL_FSTRING_RE.search(line):
                violations.append(
                    f"[sql_injection] {{py_file}}:{{lineno}}: f-string in SQL call — use parameterized queries: {{line.strip()!r}}"
                )
    return violations
'''


def _validator_hardcoded_secret(event: RepairEvent) -> str:
    """Generate a validator that detects hardcoded secrets."""
    return f'''\
"""
Auto-generated validator — BugClass.HARDCODED_SECRET
Domain: {event.domain!r}  Entity: {event.entity!r}
Generated: {event.timestamp}
"""
import re
from pathlib import Path

_SECRET_RE = re.compile(
    r\'(?:SECRET_KEY|password|api_key|token)\\s*=\\s*["\\\'][^"\\\']{{8,}}["\\\']\'
    , re.IGNORECASE,
)
_PLACEHOLDER_RE = re.compile(
    r\'(?:changeme|example|placeholder|your[_-]?secret|CHANGE_ME)\', re.IGNORECASE
)


def validate(output_dir: str) -> list[str]:
    """Return violation messages for hardcoded secret values in Python files."""
    violations: list[str] = []
    for py_file in Path(output_dir).rglob("*.py"):
        # Skip test files — they may intentionally contain placeholder values
        if "test" in py_file.stem.lower():
            continue
        try:
            text = py_file.read_text(encoding="utf-8")
        except Exception as exc:
            violations.append(f"[hardcoded_secret] could not read {{py_file}}: {{exc}}")
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if _SECRET_RE.search(line) and not _PLACEHOLDER_RE.search(line):
                violations.append(
                    f"[hardcoded_secret] {{py_file}}:{{lineno}}: possible hardcoded credential: {{line.strip()!r}}"
                )
    return violations
'''


def _validator_missing_auth(event: RepairEvent) -> str:
    """Generate a validator that detects router endpoints missing auth dependency."""
    return f'''\
"""
Auto-generated validator — BugClass.MISSING_AUTH
Domain: {event.domain!r}  Entity: {event.entity!r}
Generated: {event.timestamp}
"""
import ast
from pathlib import Path

# Decorator names that indicate an HTTP endpoint
_ENDPOINT_DECORATORS = frozenset({{"get", "post", "put", "patch", "delete"}})


def validate(output_dir: str) -> list[str]:
    """Return violation messages for router endpoints that lack a current_user dependency."""
    violations: list[str] = []
    for py_file in Path(output_dir).rglob("*.py"):
        # Only check router files
        if "router" not in py_file.stem.lower() and "crud" not in py_file.stem.lower():
            continue
        try:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except Exception as exc:
            violations.append(f"[missing_auth] {{py_file}}: could not parse: {{exc}}")
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            # Check if function has an HTTP endpoint decorator
            is_endpoint = any(
                (isinstance(d, ast.Call)
                 and isinstance(d.func, ast.Attribute)
                 and d.func.attr in _ENDPOINT_DECORATORS)
                or (isinstance(d, ast.Attribute) and d.attr in _ENDPOINT_DECORATORS)
                for d in node.decorator_list
            )
            if not is_endpoint:
                continue
            # Check if any argument is named current_user or has Depends(get_current_user)
            arg_names = {{arg.arg for arg in node.args.args}}
            if "current_user" not in arg_names:
                violations.append(
                    f"[missing_auth] {{py_file}}:{{node.lineno}}: endpoint {{node.name!r}} has no current_user dependency"
                )
    return violations
'''


def _validator_missing_pagination(event: RepairEvent) -> str:
    """Generate a validator that detects list endpoints missing skip/limit params."""
    return f'''\
"""
Auto-generated validator — BugClass.MISSING_PAGINATION
Domain: {event.domain!r}  Entity: {event.entity!r}
Generated: {event.timestamp}
"""
import ast
from pathlib import Path

_ENDPOINT_DECORATORS = frozenset({{"get"}})


def validate(output_dir: str) -> list[str]:
    """Return violation messages for GET list endpoints without skip/limit parameters."""
    violations: list[str] = []
    for py_file in Path(output_dir).rglob("*.py"):
        if "router" not in py_file.stem.lower() and "crud" not in py_file.stem.lower():
            continue
        try:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except Exception as exc:
            violations.append(f"[missing_pagination] {{py_file}}: could not parse: {{exc}}")
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            # Only check functions whose name starts with get_ or list_
            if not (node.name.startswith("get_") or node.name.startswith("list_")):
                continue
            is_get_endpoint = any(
                (isinstance(d, ast.Call)
                 and isinstance(d.func, ast.Attribute)
                 and d.func.attr in _ENDPOINT_DECORATORS)
                or (isinstance(d, ast.Attribute) and d.attr in _ENDPOINT_DECORATORS)
                for d in node.decorator_list
            )
            if not is_get_endpoint:
                continue
            arg_names = {{arg.arg for arg in node.args.args}}
            if "skip" not in arg_names or "limit" not in arg_names:
                violations.append(
                    f"[missing_pagination] {{py_file}}:{{node.lineno}}: list endpoint {{node.name!r}} missing skip/limit params"
                )
    return violations
'''


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

_GENERATOR_MAP: dict[BugClass, object] = {
    BugClass.RELATIVE_IMPORT: _validator_relative_import,
    BugClass.SEED_UNIQUE_VIOLATION: _validator_seed_unique_violation,
    BugClass.MISSING_ROUTER: _validator_missing_router,
    BugClass.BARE_EXCEPT: _validator_bare_except,
    BugClass.SQL_INJECTION: _validator_sql_injection,
    BugClass.HARDCODED_SECRET: _validator_hardcoded_secret,
    BugClass.MISSING_AUTH: _validator_missing_auth,
    BugClass.MISSING_PAGINATION: _validator_missing_pagination,
}


def generate_validator(event: RepairEvent) -> str:
    """Return Python source code for a validator function for the given bug class.

    Always validates the output with ast.parse() before returning so callers
    are guaranteed syntactically valid Python.

    Raises ValueError if generation produces invalid syntax (should never happen
    for the built-in templates, but protects against future edits).
    """
    generator_fn = _GENERATOR_MAP.get(event.bug_class)
    if generator_fn is None:
        raise ValueError(f"No validator generator for bug class {event.bug_class!r}")

    # Domain/entity are interpolated into the generated source (docstring). They
    # come from user-influenced IR, so a quote or triple-quote would break out of
    # the docstring and run as code when load_validators() imports the file.
    event = replace(
        event,
        domain=_SAFE_TEXT.sub("_", str(event.domain))[:80],
        entity=_SAFE_TEXT.sub("_", str(event.entity))[:80],
    )

    source = generator_fn(event)  # type: ignore[call-arg]

    # Validate syntax before returning — hard guard so bad code never lands on disk
    try:
        ast.parse(source)
    except SyntaxError as exc:
        raise ValueError(
            f"generate_validator produced invalid Python for {event.bug_class}: {exc}"
        ) from exc

    return source


# ---------------------------------------------------------------------------
# Learned catalogue: DATA in the state dir, validators rebuilt in-process (KAN-281)
# ---------------------------------------------------------------------------
# The state dir is shared with run dirs and sandboxes, so nothing in it is ever imported or executed: it holds only
# {bug_class, domain, created_at} records. A validator is rebuilt from the fixed template of its bug class with a
# constant domain/entity, so no stored text ever reaches the compiled source.

_MAX_STORE_BYTES = 256 * 1024
_MAX_ENTRIES = 500
_ENTRY_KEYS = frozenset({"bug_class", "domain", "created_at"})
_BUILT: dict = {}


def _store_root() -> Path:
    """The directory the store must resolve inside (the state dir; tests point it at their tmp dir)."""
    return state_dir()


def _store_parent_ok(store: Path) -> bool:
    """The store's directory is a real directory (no symlink) inside the state dir."""
    parent = store.parent
    try:
        if parent.is_symlink() or not parent.resolve().is_relative_to(_store_root().resolve()):
            logger.warning("repair_learning: refusing validator store dir %s (a link, or outside %s)",
                           parent, _store_root())
            return False
    except OSError as exc:
        logger.warning("repair_learning: cannot resolve validator store dir %s: %s", parent, exc)
        return False
    return True


def read_learned_store() -> list[dict]:
    """The validated records of the learned catalogue; [] when absent, a link, too large or malformed.

    Read with O_NOFOLLOW through core/run_app/safe_fs (no check-then-open): a planted link is never followed.
    """
    store = _VALIDATOR_STORE
    if not store.parent.exists() or not _store_parent_ok(store):
        return []
    raw = safe_fs.read_bytes_or_none(store.parent, store.name, _MAX_STORE_BYTES)
    if raw is None:
        if store.is_symlink() or store.exists():
            logger.warning("repair_learning: validator store %s is a link, not a file or over %d bytes: ignored",
                           store, _MAX_STORE_BYTES)
        return []
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        logger.warning("repair_learning: could not parse validator store %s: %s", store, exc)
        return []
    if not isinstance(data, list):
        logger.warning("repair_learning: validator store %s is not a list, ignored", store)
        return []
    return [e for e in data[:_MAX_ENTRIES] if isinstance(e, dict) and set(e) <= _ENTRY_KEYS
            and isinstance(e.get("bug_class"), str) and all(isinstance(v, str) for v in e.values())]


def _record_learned(event: RepairEvent) -> None:
    """Add {bug_class, domain, created_at} to the store (one record per bug class and domain).

    Written to a fresh mkstemp file (O_EXCL, 0600) in the store's directory, then os.replace'd over the store: a
    link planted at the store path is replaced, never written through, and no fixed temp name can be pre-planted.
    """
    entries = read_learned_store()
    domain = _SAFE_TEXT.sub("_", str(event.domain))[:80]
    if any(e["bug_class"] == event.bug_class.value and e.get("domain") == domain for e in entries):
        return
    entries = (entries + [{"bug_class": event.bug_class.value, "domain": domain,
                           "created_at": str(event.timestamp)[:40]}])[-_MAX_ENTRIES:]
    store = _VALIDATOR_STORE
    store.parent.mkdir(parents=True, exist_ok=True)
    if not _store_parent_ok(store):
        raise OSError(f"refusing to write the validator store in {store.parent}")
    fd, tmp = tempfile.mkstemp(dir=store.parent, prefix=".learned_validators.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(entries, indent=2))
        os.replace(tmp, store)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def build_validator(bug_class: BugClass):
    """The `validate(output_dir) -> list[str]` of a bug class, compiled from its fixed template (cached)."""
    if bug_class not in _BUILT:
        source = generate_validator(RepairEvent(bug_class, "learned", "learned", "", "", timestamp="learned"))
        namespace: dict = {"__name__": f"aether_os.learned_validators.{bug_class.value}"}
        exec(compile(source, f"<learned validator {bug_class.value}>", "exec"), namespace)  # nosec B102 - fixed template
        _BUILT[bug_class] = namespace["validate"]
    return _BUILT[bug_class]


class _LearnedValidator:
    """check(source) for pre-write source checks (the directory validators have none) and validate(output_dir)."""

    def __init__(self, bug_class: BugClass):
        self.bug_class = bug_class
        self._validate = build_validator(bug_class)

    def check(self, source: str) -> list:
        return []

    def validate(self, output_dir: str) -> list:
        try:
            return list(self._validate(output_dir))
        except Exception as exc:
            logger.warning("repair_learning: learned validator %s raised: %s", self.bug_class.value, exc)
            return []


def load_validators() -> list:
    """One validator per bug class the catalogue has learned; unknown bug classes are logged and ignored."""
    out: list = []
    seen: set = set()
    for entry in read_learned_store():
        try:
            bc = BugClass(entry["bug_class"])
        except ValueError:
            logger.warning("repair_learning: unknown bug class %r in the validator store, ignored", entry["bug_class"])
            continue
        if bc in seen:
            continue
        seen.add(bc)
        try:
            out.append(_LearnedValidator(bc))
        except Exception as exc:
            logger.warning("repair_learning: could not build the %s validator: %s", bc.value, exc)
    logger.info("repair_learning: %d learned validator(s) rebuilt from %s", len(out), _VALIDATOR_STORE)
    return out


def learn_from_repair(event: RepairEvent) -> Optional[str]:
    """Record a repair's bug class so its validator runs on future builds; the store path, or None on failure.

    Called by quality_helpers (and s03/s05) after each successful repair.
    """
    try:
        if event.bug_class not in _GENERATOR_MAP:
            raise ValueError(f"no validator template for {event.bug_class!r}")
        _record_learned(event)
        logger.info("[repair_learning] learned from repair: bug_class=%s domain=%s entity=%s",
                    event.bug_class.value, event.domain, event.entity)
        return str(_VALIDATOR_STORE)
    except Exception as exc:
        logger.warning("[repair_learning] learn_from_repair failed (non-fatal): bug_class=%s error=%s",
                       event.bug_class.value, exc)
        return None
