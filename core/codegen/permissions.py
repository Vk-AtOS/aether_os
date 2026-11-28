"""One role model for every generator: who may read/create/update/delete each entity (KAN-279).

Prod run a39aae26: the model wrote six permission rows with other key names; p02b read p.get("role", "") etc. and
saved six EMPTY rows. p04a saw "the IR defines permissions" and denied by default, so every action of every entity
was admin-only and a registered user got 403 everywhere. Now:

1. normalise_permissions() reads the variants models write (role/roles/actor, entity/resource/table, actions/
   allowed/operations, a {role: {entity: [actions]}} dict, "crud"/"manage"/"*"), and DROPS rows that are still
   empty or name an unknown entity (each drop is logged).
2. role_model() picks ONE source: valid IR permissions, else the p02c permission_model, else DEFAULT_ROLE_MODEL -
   never "admin only". p04a (IR and fallback CRUD), the generated roles.py (sign-up role, role validation) and the
   p05 nav/route guards all read its result.
3. default_role is the lowest-privilege non-admin role that can read and create something: sign-up gets it, and
   every role a guard names is one the admin can assign.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from aether_os.core.codegen.table_names import resolve_ref

logger = logging.getLogger(__name__)

ACTIONS = ("read", "create", "update", "delete")
ADMIN_ROLES = frozenset({"admin", "superadmin", "super_admin", "owner"})

# decision D1: admin everything, member/user read+create+update, viewer read, delete admin-only.
DEFAULT_ROLE_MODEL = {
    "read": ["admin", "member", "user", "viewer"],
    "create": ["admin", "member", "user"],
    "update": ["admin", "member", "user"],
    "delete": ["admin"],
}

_ROLE_KEYS = ("role", "roles", "role_name", "user_role", "actor", "actors", "who", "principal")
_ENTITY_KEYS = ("entity", "entities", "resource", "resources", "table", "model", "object", "entity_name", "target")
_ACTION_KEYS = ("actions", "action", "allowed", "allowed_actions", "operations", "permissions", "can", "verbs",
                "access", "rights")
_ALL = list(ACTIONS)
_ACTION_ALIASES = {
    "read": ["read"], "view": ["read"], "list": ["read"], "get": ["read"], "see": ["read"],
    "create": ["create"], "add": ["create"], "insert": ["create"], "post": ["create"],
    "update": ["update"], "edit": ["update"], "modify": ["update"], "patch": ["update"], "put": ["update"],
    "delete": ["delete"], "remove": ["delete"], "destroy": ["delete"],
    "write": ["create", "update"], "crud": _ALL, "manage": _ALL, "all": _ALL, "*": _ALL, "full": _ALL,
}


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v for v in re.split(r"[,\s/|]+", value) if v]
    if isinstance(value, dict):
        return [k for k, v in value.items() if v]          # {"read": true, "delete": false}
    return list(value) if isinstance(value, (list, tuple, set)) else [value]


def _actions(value: Any) -> List[str]:
    out: List[str] = []
    for a in _as_list(value):
        for norm in _ACTION_ALIASES.get(str(a).strip().lower(), []):
            if norm not in out:
                out.append(norm)
    return out


def _first(d: dict, keys: Tuple[str, ...]) -> Any:
    return next((d[k] for k in keys if k in d and d[k] not in (None, "", [])), None)


def _entity_names(entities: Iterable[Any], ref: Any) -> List[str]:
    ents = list(entities or [])
    if str(ref).strip() in ("*", "all"):
        return [str(e.get("name") if isinstance(e, dict) else getattr(e, "name", "")) for e in ents]
    hit = resolve_ref(ents, str(ref))
    return [hit[0]] if hit and any((e.get("name") if isinstance(e, dict) else getattr(e, "name", "")) == hit[0]
                                   for e in ents) else []


def normalise_permissions(raw: Any, entities: Iterable[Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """([{role, entity, actions}], [why each dropped row was dropped]). Roles are lower case."""
    ents = list(entities or [])
    rows: List[Dict[str, Any]] = []
    dropped: List[str] = []

    def add(role: Any, entity: Any, actions: Any, src: Any) -> None:
        roles = [str(r).strip().lower() for r in _as_list(role) if str(r).strip()]
        names = [n for ref in _as_list(entity) for n in _entity_names(ents, ref)]
        acts = _actions(actions)
        if not roles or not names or not acts:
            why = "no role" if not roles else "unknown/missing entity" if not names else "no known action"
            dropped.append(f"{why}: {str(src)[:120]}")
            return
        for r in roles:
            for n in names:
                rows.append({"role": r, "entity": n, "actions": acts})

    if isinstance(raw, dict):            # {role: {entity: [actions]}} or {role: [actions]} (all entities)
        for role, grants in raw.items():
            if isinstance(grants, dict):
                for ent, acts in grants.items():
                    add(role, ent, acts, {role: {ent: acts}})
            elif isinstance(grants, list) and grants and all(isinstance(g, dict) for g in grants):
                for g in grants:                # {role: [{entity, actions}, ...]}
                    add(role, _first(g, _ENTITY_KEYS), _first(g, _ACTION_KEYS), {role: g})
            else:
                add(role, "*", grants, {role: grants})
    else:
        for p in raw or []:
            if isinstance(p, dict):
                add(_first(p, _ROLE_KEYS), _first(p, _ENTITY_KEYS), _first(p, _ACTION_KEYS), p)
            else:
                role, entity, acts = (getattr(p, "role", ""), getattr(p, "entity", ""), getattr(p, "actions", []))
                add(role, entity, acts, p)
    if dropped:
        logger.warning("permissions: dropped %d unusable row(s): %s", len(dropped), dropped[:6])
    return rows, dropped


def role_model(ir_permissions: Any, permission_model: Optional[dict], entities: Iterable[Any]) -> Dict[str, Any]:
    """{"source", "roles", "default_role", "grants": {Entity: {action: [roles]}}, "dropped"} for an app."""
    ents = [e for e in (entities or [])
            if str(e.get("name") if isinstance(e, dict) else getattr(e, "name", "")) not in ("", "User")]
    names = [str(e.get("name") if isinstance(e, dict) else getattr(e, "name", "")) for e in ents]
    rows, dropped = normalise_permissions(ir_permissions, ents)
    source = "ir"
    if not rows and isinstance((permission_model or {}).get("permissions"), (dict, list)):
        rows, more = normalise_permissions(permission_model["permissions"], ents)
        dropped += more
        source = "permission_model"
    grants: Dict[str, Dict[str, List[str]]] = {n: {a: ["admin"] for a in ACTIONS} for n in names}
    if rows:
        listed = {str(r.get("name") if isinstance(r, dict) else r).strip().lower()
                  for r in ((permission_model or {}).get("roles") or []) if source == "permission_model"} - {""}
        roles = ["admin"] + sorted(({r["role"] for r in rows} | listed) - {"admin"})
        for r in rows:
            for a in r["actions"]:
                if r["role"] not in grants[r["entity"]][a]:
                    grants[r["entity"]][a].append(r["role"])
        for n in names:                     # an admin-like role (superadmin) may do whatever admin may
            for a in ACTIONS:
                for extra in sorted({r for r in roles if r in ADMIN_ROLES} - set(grants[n][a])):
                    grants[n][a].append(extra)
    else:
        source = "default"
        roles = ["admin", "member", "user", "viewer"]
        grants = {n: {a: list(DEFAULT_ROLE_MODEL[a]) for a in ACTIONS} for n in names}
    for n in names:
        for a in ACTIONS:
            grants[n][a] = sorted(set(grants[n][a]))
    return {"source": source, "roles": roles, "default_role": _default_role(roles, grants),
            "grants": grants, "dropped": dropped}


def _default_role(roles: List[str], grants: Dict[str, Dict[str, List[str]]]) -> str:
    """The lowest-privilege non-admin role that can read and create something (else read something)."""
    weight = {r: sum(r in g[a] for g in grants.values() for a in ACTIONS) for r in roles}
    candidates = [r for r in roles if r not in ADMIN_ROLES]
    for need in (("read", "create"), ("read",)):
        ok = [r for r in candidates if any(all(r in g[a] for a in need) for g in grants.values())]
        if ok:
            return min(ok, key=lambda r: (weight[r], roles.index(r)))
    return candidates[0] if candidates else "user"


def readable_roles(model: Dict[str, Any]) -> List[str]:
    """Roles that can read at least one entity: they get the signed-in app area."""
    return sorted({r for g in model["grants"].values() for r in g.get("read", [])})


def generated_roles_py(model: Dict[str, Any]) -> str:
    """src/roles.py of the generated app: the assignable roles and the sign-up role."""
    roles = list(model["roles"]) + ([model["default_role"]] if model["default_role"] not in model["roles"] else [])
    return (
        '"""Roles of this app, from the spec\'s permission model (generated by AetherOS).\n\n'
        "Every role a route guard names is in ROLES, so an admin can assign it; sign-up always gets DEFAULT_ROLE and\n"
        'no self-service path accepts a role."""\n'
        f"ROLES = {roles!r}\n"
        f"DEFAULT_ROLE = {model['default_role']!r}\n\n\n"
        "def normalise_role(role) -> str:\n"
        "    value = str(role or '').strip().lower()\n"
        "    if value not in ROLES:\n"
        "        raise ValueError('role must be one of: ' + ', '.join(ROLES))\n"
        "    return value\n"
    )
