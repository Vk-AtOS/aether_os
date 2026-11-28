"""Which table (and model class) a foreign key points to: the referenced entity's own, never a guessed plural.

Prod support-agent run (28 Nov 2026): entity SupportStaff has `__tablename__ = 'support_staff'`, but p04a derived the
FK target by pluralising the name, wrote ForeignKey('support_staffs.id'), and alembic could not generate the initial
migration (_resolve_column: no such table). The frontend derived API paths the same way (`/support_staffs`). Every
generator now asks this module, which looks the reference up among the app's entities.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional, Tuple

# The account model p04a always emits (_USER_MODEL) when the IR does not list one.
_USER = ("User", "users")


class UnknownFKTarget(ValueError):
    """An FK references something that is no entity of this app."""


def entity_key(name: str) -> str:
    """'SupportStaff', 'support_staff' and 'Support Staff' are one key."""
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def _get(e: Any, attr: str) -> str:
    return str((e.get(attr) if isinstance(e, dict) else getattr(e, attr, "")) or "")


def resolve_ref(entities: Iterable[Any], ref: str) -> Optional[Tuple[str, str]]:
    """(class name, table) of the entity `ref` names - by entity name or table name, case/underscore-insensitive -
    or None. `user`/`users` resolve to the account model when the IR lists none."""
    key = entity_key(ref)
    if not key:
        return None
    ents = list(entities or [])
    for e in ents:                       # an entity's name wins over another entity's table
        if entity_key(_get(e, "name")) == key:
            return _get(e, "name"), _get(e, "table")
    for e in ents:
        if entity_key(_get(e, "table")) == key:
            return _get(e, "name"), _get(e, "table")
    if key in ("user", "users"):
        return _USER
    return None


def fk_target(entities: Iterable[Any], ref: Optional[str], where: str = "") -> Tuple[str, str]:
    """(class name, table) for an FK; a missing ref means the account table. Raises UnknownFKTarget, naming the
    field, instead of writing a ForeignKey to a table that does not exist."""
    if not ref:
        return _USER
    hit = resolve_ref(entities, ref)
    if hit is None or not hit[1]:
        known = sorted(_get(e, "name") for e in entities or [])
        raise UnknownFKTarget(f"FK {where or ref!r} references {ref!r}, which is no entity of this app "
                              f"(entities: {', '.join(known)})")
    return hit


def canonical_refs(entities: Iterable[Any]) -> list:
    """Rewrite every resolvable FK ref_entity to the referenced entity's class name (in place); returns
    "Entity.field: 'old' -> 'New'" notes. Seed ordering, relationships and page lookups compare names exactly."""
    ents = list(entities or [])
    notes = []
    for e in ents:
        for f in getattr(e, "fields", []) or []:
            ref = getattr(f, "ref_entity", None)
            if getattr(f, "type", "") != "fk" or not ref:    # AetherType is a str enum: == "fk" holds
                continue
            hit = resolve_ref(ents, ref)
            if hit and hit[0] != ref:
                notes.append(f"{_get(e, 'name')}.{f.name}: {ref!r} -> {hit[0]!r}")
                f.ref_entity = hit[0]
    return notes
