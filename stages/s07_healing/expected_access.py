"""What the s07 probe expects for a signed-up user and for a visitor, from the app's ONE permission source (KAN-281).

No role name and no rule is written here. The generators decide access with core/codegen/permissions.role_model
(who may read/create/update/delete each entity, and the sign-up role) and the app shape's access policy
(core/codegen/app_shape.resolve_shape; per action "public" | "authenticated" | [roles], merged into the role model by
phases/p04a_backend_codegen/public_access.entity_access). This module calls exactly those functions, so the probe and
the generated guards cannot drift:

    {"signup_role": "reader", "shape": "saas_app", "source": "ir" | "permission_model" | "default" | ...,
     "entities": {"Task": {"read": "allowed" | "denied" | "public", "create": ..., "update": ..., "delete": ...}}}

"public" = must work WITHOUT a token; "allowed" = must work for the signed-up user's token; "denied" = must answer
403 to that token. An `expected_access` override ({entity or table: bool | {action: bool}}) from the context wins.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from aether_os.core.codegen.app_shape import AUTHENTICATED, PUBLIC, PUBLIC_SHAPES, resolve_shape
from aether_os.core.codegen.permissions import ACTIONS, UnusablePermissions, role_model
from aether_os.phases.p04a_backend_codegen.public_access import entity_access

logger = logging.getLogger(__name__)

ALLOWED, DENIED = "allowed", "denied"


def _usable_model(model: Any) -> bool:
    return isinstance(model, dict) and isinstance(model.get("grants"), dict) and bool(model.get("default_role"))


def derive(ctx: Dict[str, Any], ir: Dict[str, Any], entities: List[Dict[str, Any]],
           override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The probe's expectations for this app (see the module docstring). Never raises."""
    model = ctx.get("role_model")            # the model p04a generated the guards from, when the context has it
    source = "p04a role_model"
    if not _usable_model(model):
        try:
            model = role_model(ir.get("permissions") or [], ctx.get("permission_model"), ir.get("entities") or entities)
            source = model["source"]
        except UnusablePermissions as e:      # p04a refuses to generate this app; nothing to expect
            logger.warning("[s07] the permission model is unusable, access not derived: %s", e)
            return {"signup_role": None, "shape": None, "source": f"unusable: {e}", "entities": {}}
    shape, policy = resolve_shape(ctx, ir or None, entities)
    role = str(model["default_role"])
    out: Dict[str, Dict[str, str]] = {}
    for e in entities:
        name = str(e["name"])
        grants = model["grants"].get(name) or {a: ["admin"] for a in ACTIONS}
        access = entity_access(policy, SimpleNamespace(name=name), grants)
        out[name] = {a: PUBLIC if v == PUBLIC else ALLOWED if v == AUTHENTICATED or role in (v or []) else DENIED
                     for a, v in access.items()}
        _apply_override(out[name], e, override)
    return {"signup_role": role, "shape": shape, "source": source, "entities": out,
            # a public site has no self sign-up (public_access.PUBLIC_ACCESS_PY sets ALLOW_SIGNUP=false)
            "signup_open": shape not in PUBLIC_SHAPES}


def _apply_override(acc: Dict[str, str], entity: Dict[str, Any], override: Optional[Dict[str, Any]]) -> None:
    keys = {str(entity.get("name") or "").lower(), str(entity.get("table") or "").lower()}
    for k, v in (override or {}).items():
        if str(k).lower() not in keys:
            continue
        per = v if isinstance(v, dict) else {"read": v}
        for a, allowed in per.items():
            a = "read" if a == "default_user" else a
            if a in acc and acc[a] != PUBLIC:
                acc[a] = ALLOWED if allowed else DENIED
