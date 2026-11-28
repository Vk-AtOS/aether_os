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
# A role whose name contains one of these is admin-like: never a sign-up role. It gets NO grant from its name:
# only "admin" (the bootstrap role the platform creates) has full access; others get what the model grants.
_ADMIN_LIKE = ("admin", "root", "owner", "super")
# The platform's read-only sign-up role (rule c). Not "member": hand-written patterns (pipeline triggers,
# multi-tenant invites, rbac hierarchy) grant "member" rights by name, so a fallback "member" would inherit them.
SIGNUP_FALLBACK_ROLE = "reader"


class UnusablePermissions(ValueError):
    """Permissions were specified (IR or p02c) but none of them can be used: generating would guess access."""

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


def is_admin_like(role: str) -> bool:
    return any(w in str(role).lower() for w in _ADMIN_LIKE)


_NEGATION = re.compile(r"\b(no|not|cannot|can't|deny|denied|except|never|without|forbid|forbidden)\b", re.I)


def _denies(row: Any) -> bool:
    """A row that says what a role may NOT do is skipped, never turned into a grant."""
    if not isinstance(row, dict):
        return False
    if str(row.get("effect", "")).lower() in ("deny", "denied", "forbid") or row.get("deny") or row.get("denied"):
        return True
    if any(row.get(k) is False for k in ("allowed", "allow", "grant", "granted", "permitted")):
        return True
    return any(isinstance(v, str) and _NEGATION.search(v) for v in row.values())


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, str):      # split on ',' and '|' only: "read only" is not two actions
        return [v.strip() for v in re.split(r"[,|]", value) if v.strip()]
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
        negated = any(isinstance(x, str) and _NEGATION.search(x)
                      for x in (actions if isinstance(actions, (list, tuple, set)) else [actions]))
        if _denies(src if isinstance(src, dict) else {}) or negated:
            dropped.append(f"deny/negated row skipped: {str(src)[:120]}")
            return
        # A role string is ONE role name ("Store Manager"); a list names several.
        roles = [str(r).strip().lower() for r in (role if isinstance(role, (list, tuple, set)) else [role])
                 if r is not None and str(r).strip()]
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
                    add(role, ent, acts, {"role": role, "entity": ent, "actions": acts})
            elif isinstance(grants, list) and grants and all(isinstance(g, dict) for g in grants):
                for g in grants:                # {role: [{entity, actions}, ...]}
                    add(role, _first(g, _ENTITY_KEYS), _first(g, _ACTION_KEYS), {"role": role, **g})
            else:
                add(role, "*", grants, {"role": role, "actions": grants})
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
    """{"source", "roles", "default_role", "grants": {Entity: {action: [roles]}}, "dropped"} for an app.

    Source: usable IR rows, else a usable p02c model, else - only when NO permissions were specified anywhere -
    DEFAULT_ROLE_MODEL. Specified but unusable everywhere raises UnusablePermissions (never a silent guess)."""
    ents = [e for e in (entities or [])
            if str(e.get("name") if isinstance(e, dict) else getattr(e, "name", "")) not in ("", "User")]
    names = [str(e.get("name") if isinstance(e, dict) else getattr(e, "name", "")) for e in ents]
    pm_perms = (permission_model or {}).get("permissions")
    rows, dropped = normalise_permissions(ir_permissions, ents)
    source = "ir"
    if not rows and pm_perms:
        rows, more = normalise_permissions(pm_perms, ents)
        dropped += more
        source = "permission_model"
    specified = bool(ir_permissions) or bool(pm_perms)
    if not rows and specified:
        raise UnusablePermissions("permissions were specified but none is usable (unknown entities, no role, "
                                  f"no known action or deny rows): {dropped[:8]}")
    grants: Dict[str, Dict[str, List[str]]] = {n: {a: ["admin"] for a in ACTIONS} for n in names}
    declared = None
    if rows:
        listed = {str(r.get("name") if isinstance(r, dict) else r).strip().lower()
                  for r in ((permission_model or {}).get("roles") or []) if source == "permission_model"} - {""}
        roles = ["admin"] + sorted(({r["role"] for r in rows} | listed) - {"admin"})
        for r in rows:
            for a in r["actions"]:
                if r["role"] not in grants[r["entity"]][a]:
                    grants[r["entity"]][a].append(r["role"])
        declared = next((str((permission_model or {}).get(k) or "").strip().lower()
                         for k in ("default_role", "signup_role") if (permission_model or {}).get(k)), None)
    else:
        source = "default"
        roles = ["admin", "member", "user", "viewer"]
        grants = {n: {a: list(DEFAULT_ROLE_MODEL[a]) for a in ACTIONS} for n in names}
    default = _default_role(roles, grants, declared)
    if default not in roles:              # (c) the platform's sign-up role: read only, and only what a plain role reads
        plain = [r for r in roles if not is_admin_like(r)]
        roles.append(default)
        for n in names:
            if any(r in grants[n]["read"] for r in plain):
                grants[n]["read"].append(default)
    for n in names:
        for a in ACTIONS:
            grants[n][a] = sorted(set(grants[n][a]))
    return {"source": source, "roles": roles, "default_role": default, "grants": grants, "dropped": dropped}


def _grant_set(role: str, grants: Dict[str, Dict[str, List[str]]]) -> set:
    return {(n, a) for n, g in grants.items() for a in ACTIONS if role in g[a]}


def _default_role(roles: List[str], grants: Dict[str, Dict[str, List[str]]], declared: Optional[str]) -> str:
    """The sign-up role. Never admin-like, never one with a delete right anywhere:
    (a) the role the spec declares, (b) the role whose grants are a subset of every other non-admin role's (and
    that can read something), else (c) SIGNUP_FALLBACK_ROLE with read-only grants (added by the caller)."""
    plain = [r for r in roles if not is_admin_like(r)]
    no_delete = [r for r in plain if not any(a == "delete" for _, a in _grant_set(r, grants))]
    if declared and declared in no_delete:
        return declared
    sets = {r: _grant_set(r, grants) for r in plain}
    for r in sorted(no_delete, key=lambda x: (len(sets[x]), roles.index(x))):
        if sets[r] and any(a == "read" for _, a in sets[r]) and all(sets[r] <= sets[o] for o in plain if o != r):
            return r
    return SIGNUP_FALLBACK_ROLE if SIGNUP_FALLBACK_ROLE not in roles else "signup_reader"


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
