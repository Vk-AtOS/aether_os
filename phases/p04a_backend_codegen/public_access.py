"""P04a: routes a visitor may call without a token, from the spec's access policy (KAN-263).

Every generated route used to require a login (bakery run 1fad9473: the menu and the contact form were unusable).
An entity action whose policy is "public" now gets a handler with no auth dependency:
  * public read  — list/get, the response drops internal fields (owner/tenant ids, emails, credentials);
  * public create — rate limited per source IP, answers {"id", "status"} only (never echoes stored rows).
Public update/delete are never generated: an anonymous edit is downgraded to "authenticated".

Each public handler carries the @public_route marker and crud.py exports PUBLIC_ROUTES, so the security scanners
(p06b INV-001, s05 missing-auth) can tell a route that is public by design from one that lost its auth.
"""
from __future__ import annotations

import ast
import logging
from typing import Any, Dict, List

from aether_os.core.codegen.app_shape import (
    AUTHENTICATED, PUBLIC, action_access, internal_field_names, is_visitor_fillable,
)

logger = logging.getLogger(__name__)

# src/public_access.py of the generated app.
PUBLIC_ACCESS_PY = '''\
"""Helpers for the routes this app serves without a token (decided by the spec's access policy).

public_route   marks a handler as public BY DESIGN; security scanners skip auth findings for marked handlers only.
limit_public_form  per-IP rate limit for anonymous submissions (PUBLIC_FORM_RATE_LIMIT, default 5/minute).
public_view    a response row without the fields a visitor must never see.
"""
from __future__ import annotations
import os

from rate_limiter import ip_key, limiter

# A public site has anonymous visitors and one owner: no self sign-up unless the deployer turns it on.
os.environ.setdefault("ALLOW_SIGNUP", "false")

PUBLIC_FORM_RATE_LIMIT = os.environ.get("PUBLIC_FORM_RATE_LIMIT", "5/minute")


def public_route(fn):
    fn.__public_route__ = True
    return fn


def limit_public_form(fn):
    return limiter.limit(PUBLIC_FORM_RATE_LIMIT, key_func=ip_key)(fn)


def public_view(item, hidden) -> dict:
    return item.model_dump(exclude=set(hidden))
'''


def entity_access(policy: Dict[str, Any], entity: Any, role_map: Dict[str, List[str]]) -> Dict[str, Any]:
    """action -> "public" | "authenticated" | [roles]; the role model fills every action the policy leaves out."""
    out: Dict[str, Any] = {}
    for action in ("read", "create", "update", "delete"):
        value = action_access(policy, entity.name, action)
        if value == PUBLIC and action in ("update", "delete"):
            logger.warning("[p04a] %s.%s=public refused: anonymous %s is never generated; requires a login",
                           entity.name, action, action)
            value = AUTHENTICATED
        if value is None or (isinstance(value, list) and not value):
            value = role_map.get(action, [])
        elif isinstance(value, str) and value not in (PUBLIC, AUTHENTICATED):
            value = [value]
        out[action] = value
    return out


def hidden_fields_const(entity: Any) -> str:
    return f"_PUBLIC_HIDE_{entity.table.upper()}"


def public_read_lines(entity: Any, router_var: str) -> List[str]:
    n, t, var = entity.name, entity.table, entity.name.lower()
    hide = hidden_fields_const(entity)
    return [
        f"{hide} = {sorted(set(internal_field_names(entity.fields)))!r}",
        "",
        f"@{router_var}.get('', response_model=schemas.PaginatedResponse)",
        "@public_route",
        f"async def list_{t}(",
        "    page: int = Query(1, ge=1),",
        "    page_size: int = Query(20, ge=1, le=200),",
        "    limit: Optional[int] = Query(None, ge=1, le=200),",
        "    db: AsyncSession = Depends(get_db),",
        "):",
        "    size = limit or page_size",
        "    offset = (page - 1) * size",
        f"    total = (await db.execute(select(func.count()).select_from(models.{n}))).scalar_one()",
        f"    result = await db.execute(select(models.{n}).order_by(models.{n}.id).offset(offset).limit(size))",
        f"    items = [public_view(schemas.{n}Response.model_validate(o), {hide}) for o in result.scalars().all()]",
        "    return {'items': items, 'total': total, 'page': page, 'page_size': size, 'limit': size}",
        "",
        f"@{router_var}.get('/{{item_id}}')",
        "@public_route",
        f"async def get_{var}(item_id: int, db: AsyncSession = Depends(get_db)) -> dict:",
        f"    obj = (await db.execute(select(models.{n}).where(models.{n}.id == item_id))).scalar_one_or_none()",
        "    if not obj:",
        f"        raise HTTPException(status_code=404, detail='{n} not found')",
        f"    return public_view(schemas.{n}Response.model_validate(obj), {hide})",
        "",
    ]


def _server_default(f: Any) -> Any:
    """The value the server stores in a field a visitor may not set (None: leave it to the column)."""
    ftype, default = str(getattr(f, "type", "")).lower(), getattr(f, "default", None)
    if ftype == "enum" and getattr(f, "enum_values", None):
        return str(default) if default is not None else str(f.enum_values[0])
    if ftype == "boolean":
        return bool(default) if default is not None else False
    if default is not None:
        return default
    if getattr(f, "nullable", True):
        return None
    return {"integer": 0, "decimal": 0, "float": 0, "string": "", "text": ""}.get(ftype)


def server_set_defaults(entity: Any) -> Dict[str, Any]:
    seen, out = set(), {}
    for f in entity.fields:
        key = f.name.lower()
        if key in seen or is_visitor_fillable(f) or key in ("id", "created_at", "updated_at", "deleted_at"):
            continue
        seen.add(key)
        value = _server_default(f)
        if value is not None:
            out[f.name] = value
    return out


def public_create_lines(entity: Any, router_var: str) -> List[str]:
    """Anonymous create: the body is {Name}PublicCreate (visitor fields only, extra fields refused with 422), and
    every field a visitor may not set (status, owner, workflow) gets the server's initial value."""
    n, var = entity.name, entity.name.lower()
    defaults = f"_PUBLIC_DEFAULTS_{entity.table.upper()}"
    return [
        f"{defaults} = {server_set_defaults(entity)!r}",
        "",
        f"@{router_var}.post('', status_code=201)",
        "@public_route",
        "@limit_public_form",
        f"async def create_{var}(request: Request, data: schemas.{n}PublicCreate, db: AsyncSession = Depends(get_db)) -> dict:",
        f"    obj = models.{n}(**{{**data.model_dump(exclude_unset=True), **{defaults}}})",
        "    db.add(obj)",
        "    await db.flush()",
        f"    await _log_action(db, 'anonymous', 'CREATE', '{n}', str(obj.id))",
        "    return {'id': obj.id, 'status': 'received'}      # a visitor gets a receipt, never the stored row",
        "",
    ]


def public_routes_lines(public: List[tuple]) -> List[str]:
    """PUBLIC_ROUTES: (method, path) of every route served without a token, for scanners and reviewers."""
    body = "".join(f"\n    ({m!r}, {p!r})," for m, p in public)
    return ["# Routes reachable without a token, by the spec's access policy (each handler is marked @public_route).",
            f"PUBLIC_ROUTES = [{body}\n]" if public else "PUBLIC_ROUTES: list = []", ""]


def read_public_routes(crud_code: str) -> List[List[str]]:
    """The PUBLIC_ROUTES list of a generated crud.py, as [[method, path], ...] (the spec's `public_routes`)."""
    try:
        tree = ast.parse(crud_code)
    except SyntaxError as e:
        logger.warning("[p04a] crud.py does not parse, no PUBLIC_ROUTES read: %s", e)
        return []
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        if any(isinstance(t, ast.Name) and t.id == "PUBLIC_ROUTES" for t in targets) and node.value is not None:
            return [list(r) for r in ast.literal_eval(node.value)]
    return []
