"""What the s07 endpoint probe expects of each status, and the bootstrap-admin probe (KAN-281).

Run a39aae26 logged in a user and got 403 on GET /api/teams, /api/members and /api/tasks, yet the probe reported no
failure: only a 5xx or 404 counted. A user who signs up and cannot read any list does not have a working app. So:

  * the signed-up user's expectations come from the app's ONE permission source (stages/s07_healing/expected_access:
    core/codegen/permissions.role_model + the app shape's access policy, the functions the generators use): a read the
    sign-up role may do must answer 2xx (401 = the app rejects its own token, 403 = a broken guard), one it may not
    must answer 403, a create it may / may not do must answer 2xx / 403, and an update or delete it may not do must
    answer 403 on a row the admin created;
  * a public route (access policy "public", or context public_routes) must answer 2xx WITHOUT a token;
  * the bootstrap admin (ADMIN_EMAIL / ADMIN_PASSWORD the probe started the app with) must get 2xx on every list
    and complete one create + read-back round trip per entity, the body built from the app's OpenAPI schema
    (core/verify/openapi_samples) or, without one, from the IR fields. Update and delete are tried once on the
    created row and recorded (the requirement coverage matrix reads them); they do not fail the probe.

Pure: the HTTP sender is injected, so tests drive it with fakes.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from aether_os.core.verify.openapi_samples import body_for, resolve_schema

logger = logging.getLogger(__name__)

Sender = Callable[[str, str, Optional[Any], Optional[Dict[str, str]]], Awaitable[Tuple[int, Any]]]

_API_PREFIX = re.compile(r"^/api(/v\d+)?(?=/|$)")


def _bare(path: str) -> str:
    return _API_PREFIX.sub("", path.rstrip("/")) or "/"


def public_get_paths(public_routes: Any, list_paths: List[str]) -> List[str]:
    """Concrete GET paths for the spec's declared public routes ('/p', 'GET /p', '/p/*'), mounted like the lists."""
    out: List[str] = []
    for entry in public_routes or []:
        if isinstance(entry, (list, tuple)) and len(entry) == 2:      # p04a's PUBLIC_ROUTES: [method, path]
            entry = f"{entry[0]} {entry[1]}"
        if not isinstance(entry, str) or not entry.strip():
            continue
        meth, _, pat = entry.strip().rpartition(" ")
        if meth and meth.upper() not in ("GET", "HEAD"):
            continue
        pat = pat.rstrip("/") or "/"
        base = pat[:-2] if pat.endswith("/*") else pat
        if "{" in base or "*" in base:
            continue  # a parameterised public route needs a real id: not probed blind
        mounted = next((p for p in list_paths if _bare(p) == _bare(base)), base)
        if mounted not in out:
            out.append(mounted)
    return out


def _token(status: int, body: Any) -> str:
    if status == 200 and isinstance(body, dict):
        return str(body.get("access_token") or body.get("token") or "")
    return ""


async def admin_token(base_url: str, send: Sender, admin: Optional[Dict[str, str]]) -> Tuple[str, str]:
    """(token, why-none) for the bootstrap admin."""
    if not admin or not admin.get("email") or not admin.get("password"):
        return "", "the platform passed no ADMIN_EMAIL / ADMIN_PASSWORD for this run"
    try:
        status, body = await send("POST", f"{base_url}/api/auth/login",
                                  {"email": admin["email"], "password": admin["password"]}, None)
    except Exception as exc:
        logger.warning("[s07] admin login got no answer: %s", exc)
        return "", f"admin login got no answer ({exc})"
    tok = _token(status, body)
    return (tok, "") if tok else ("", f"admin login answered {status}")


async def load_openapi(base_url: str, send: Sender) -> Optional[dict]:
    try:
        status, body = await send("GET", f"{base_url}/openapi.json", None, None)
    except Exception as exc:
        logger.warning("[s07] no OpenAPI document: %s", exc)
        return None
    return body if status == 200 and isinstance(body, dict) and "paths" in body else None


def _openapi_path(spec: Optional[dict], list_path: str, method: str, item: bool) -> Optional[str]:
    """The OpenAPI path for this entity's collection (item=False) or item (item=True) endpoint offering `method`."""
    if not spec:
        return None
    base = list_path.rstrip("/")
    for p, ops in (spec.get("paths") or {}).items():
        if method.lower() not in (ops or {}):
            continue
        q = p.rstrip("/")
        if (not item and q == base) or (item and re.fullmatch(re.escape(base) + r"/\{[^}/]+\}", q)):
            return p
    return None


_SAMPLES = {"integer": 1, "int": 1, "float": 1.0, "number": 1.0, "decimal": 1.0, "boolean": True, "bool": True,
            "date": "2030-01-01", "datetime": "2030-01-01T10:00:00", "timestamp": "2030-01-01T10:00:00"}


def _ir_body(entity: Dict[str, Any]) -> Dict[str, Any]:
    """Required fields from the IR (not nullable, no default, not the id or a timestamp) when there is no OpenAPI."""
    body: Dict[str, Any] = {}
    for f in entity.get("fields") or []:
        if not isinstance(f, dict) or not f.get("name"):
            continue
        name, typ = str(f["name"]), str(f.get("type") or "string").lower()
        if name in ("id", "created_at", "updated_at") or f.get("nullable", True) or f.get("default") is not None:
            continue
        if f.get("enum_values"):
            body[name] = f["enum_values"][0]
        elif "email" in name:
            body[name] = "probe-row@example.com"
        else:
            body[name] = _SAMPLES.get(typ, "Probe check")
    return body


def _ref_overrides(entity: Dict[str, Any], created: Dict[str, Any], body: Any) -> Dict[str, Any]:
    """Foreign keys filled with the ids of rows this probe already created (IR ref_entity, else <entity>_id)."""
    out: Dict[str, Any] = {}
    by_name = {k.lower(): v for k, v in created.items()}
    for f in entity.get("fields") or []:
        if isinstance(f, dict) and f.get("ref_entity") and str(f["ref_entity"]).lower() in by_name:
            out[str(f["name"])] = by_name[str(f["ref_entity"]).lower()]
    for key in body if isinstance(body, dict) else {}:
        if key.endswith("_id") and key not in out and key[:-3].lower() in by_name:
            out[key] = by_name[key[:-3].lower()]
    return out


def _depends_on(entity: Dict[str, Any]) -> List[str]:
    return [str(f["ref_entity"]) for f in entity.get("fields") or [] if isinstance(f, dict) and f.get("ref_entity")]


def _update_body(spec: Optional[dict], item_path: Optional[str], method: str, created_body: Any) -> Dict[str, Any]:
    """One string field to change: from the update schema when there is one, else from the create body."""
    props: Dict[str, Any] = {}
    if spec and item_path:
        op = (spec["paths"][item_path] or {}).get(method.lower()) or {}
        schema = (((op.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("schema")
        props = resolve_schema(schema, spec).get("properties") or {}
    for k, v in (props.items() if props else (created_body or {}).items()):
        sample = resolve_schema(v, spec or {}) if props else {"type": "string" if isinstance(v, str) else "x"}
        if sample.get("type") == "string" and not sample.get("enum") and not sample.get("format") \
                and not k.endswith("_id") and "email" not in k:
            return {k: "Probe check (updated)"}
    return {}


async def round_trip(base_url: str, send: Sender, token: str, entity: Dict[str, Any], list_path: str,
                     spec: Optional[dict], created: Dict[str, Any]) -> Dict[str, Any]:
    """Create one row as the admin, read it back, then try one update on it (probe_admin deletes it later)."""
    hdr = {"Authorization": f"Bearer {token}"}
    rec: Dict[str, Any] = {"entity": entity["name"], "path": list_path, "ok": False}
    post_path = _openapi_path(spec, list_path, "post", item=False)
    if spec is not None and post_path is None:
        rec["reason"] = f"the app's OpenAPI has no POST {list_path}"
        return rec
    body = body_for(spec, post_path, "post") if spec else _ir_body(entity)
    if isinstance(body, dict):
        body.update(_ref_overrides(entity, created, body))
    rec["body_from"] = "openapi" if spec else "ir_fields"
    try:
        status, resp = await send("POST", f"{base_url}{post_path or list_path}", body, hdr)
    except Exception as exc:
        rec["reason"] = f"create: no answer ({exc})"
        return rec
    rec["create_status"] = status
    rid = resp.get("id") if isinstance(resp, dict) else None
    if not 200 <= status < 300 or rid is None:
        rec["reason"] = f"create: POST {list_path} as the admin answered {status}" + ("" if rid is not None or
                                                                                    status >= 300 else " without an id")
        return rec
    created[entity["name"]] = rid
    item_url = f"{base_url}{list_path.rstrip('/')}/{rid}"
    try:
        status, got = await send("GET", item_url, None, hdr)
        if not (200 <= status < 300 and isinstance(got, dict) and str(got.get("id")) == str(rid)):
            status, rows = await send("GET", f"{base_url}{list_path}", None, hdr)
            rows = rows if isinstance(rows, list) else (rows or {}).get("items", []) if isinstance(rows, dict) else []
            if not any(isinstance(r, dict) and str(r.get("id")) == str(rid) for r in rows):
                rec["reason"] = f"read back: the created {entity['name']} id={rid} was not returned"
                return rec
    except Exception as exc:
        rec["reason"] = f"read back: no answer ({exc})"
        return rec
    rec.update({"ok": True, "id": rid})
    for method in ("patch", "put"):
        item_path = _openapi_path(spec, list_path, method, item=True)
        if spec is None or item_path:
            upd = _update_body(spec, item_path, method, body)
            if upd:
                rec["update_status"] = await _status(send, method.upper(), item_url, upd, hdr)
            break
    rec["item_url"] = item_url  # deleted by probe_admin once every child row exists (a parent goes last)
    return rec


async def _status(send: Sender, method: str, url: str, body: Any, hdr: Dict[str, str]) -> Optional[int]:
    try:
        return (await send(method, url, body, hdr))[0]
    except Exception as exc:
        logger.warning("[s07] %s %s got no answer: %s", method, url, exc)
        return None


async def probe_admin(base_url: str, send: Sender, admin: Optional[Dict[str, str]],
                      entities: List[Dict[str, Any]], user_token: str = "",
                      expect: Optional[Dict[str, Dict[str, str]]] = None) -> Dict[str, Any]:
    """The bootstrap admin reads every list (2xx) and round-trips one row per entity; then, on those rows, the
    signed-up user's and the visitor's writes are checked against `expect` (expected_access.derive). failures: why."""
    out: Dict[str, Any] = {"authenticated": False, "checks": [], "round_trips": [], "failures": []}
    token, why = await admin_token(base_url, send, admin)
    if not token:
        out["failures"].append(f"admin probe: {why}")
        return out
    out["authenticated"] = True
    hdr = {"Authorization": f"Bearer {token}"}
    for e in entities:
        path = f"/api/{e['table']}"
        status = await _status(send, "GET", f"{base_url}{path}", None, hdr)
        out["checks"].append({"path": path, "status": status})
        if status is None or not 200 <= status < 300:
            out["failures"].append(f"GET {path} as the admin returned {status if status is not None else 'no answer'}")
    spec = await load_openapi(base_url, send)
    out["openapi"] = spec is not None
    if spec:  # the requirement coverage matrix matches requirements against the routes the app really serves
        out["openapi_paths"] = {p: sorted(m for m in (ops or {}) if m.upper() in ("GET", "POST", "PUT", "PATCH",
                                                                                  "DELETE"))
                                for p, ops in (spec.get("paths") or {}).items()}
    created: Dict[str, Any] = {}
    # Parents first: a row whose required foreign key points at an entity not created yet can only fail.
    pending = list(entities)
    for _ in range(len(entities)):
        ready = [e for e in pending if all(d not in {p["name"] for p in pending} or d == e["name"]
                                           for d in _depends_on(e))] or pending[:1]
        for e in ready:
            out["round_trips"].append(await round_trip(base_url, send, token, e, f"/api/{e['table']}", spec, created))
            pending.remove(e)
        if not pending:
            break
    out["user_writes"] = await _user_writes(base_url, send, entities, spec, created, user_token, expect or {})
    out["failures"] += [w["failure"] for w in out["user_writes"] if w.get("failure")]
    for rec in reversed(out["round_trips"]):  # children before parents: a delete must not fail on a foreign key
        if rec.get("item_url"):
            rec["delete_status"] = await _status(send, "DELETE", rec.pop("item_url"), None, hdr)
    out["failures"] += [f"round trip {r['entity']}: {r.get('reason')}" for r in out["round_trips"] if not r["ok"]]
    return out


def _check(method: str, path: str, who: str, want: str, status: Optional[int]) -> Dict[str, Any]:
    """One write expectation: want "2xx" or "403"."""
    rec: Dict[str, Any] = {"method": method, "path": path, "as": who, "want": want, "status": status}
    ok = status is not None and (200 <= status < 300 if want == "2xx" else status == 403)
    if not ok:
        rec["failure"] = f"{method} {path} as {who} returned {status if status is not None else 'no answer'}, the " \
                         f"permission model says {want}"
    return rec


async def _user_writes(base_url: str, send: Sender, entities: List[Dict[str, Any]], spec: Optional[dict],
                       created: Dict[str, Any], user_token: str, expect: Dict[str, Dict[str, str]]) -> List[Dict]:
    """Writes of the signed-up user (token) and of a visitor (no token) against what the model says they may do.

    An allowed update/delete is not sent: it would change the admin's rows the other checks read.
    """
    from aether_os.stages.s07_healing.expected_access import ALLOWED, DENIED, PUBLIC

    out: List[Dict[str, Any]] = []
    hdr = {"Authorization": f"Bearer {user_token}"} if user_token else None
    for e in entities:
        acc = expect.get(e["name"]) or {}
        path = f"/api/{e['table']}"
        post_path = _openapi_path(spec, path, "post", item=False) or path
        body = body_for(spec, post_path, "post") if spec else _ir_body(e)
        if isinstance(body, dict):
            body.update(_ref_overrides(e, created, body))
        if acc.get("create") == PUBLIC:
            out.append(_check("POST", path, "a visitor (no token)", "2xx",
                              await _status(send, "POST", f"{base_url}{post_path}", body, {})))
        if not hdr:
            continue
        if acc.get("create") in (ALLOWED, DENIED):
            want = "2xx" if acc["create"] == ALLOWED else "403"
            out.append(_check("POST", path, "the signed-up user", want,
                              await _status(send, "POST", f"{base_url}{post_path}", body, hdr)))
        rid = created.get(e["name"])
        if rid is None:
            continue
        item = f"{path.rstrip('/')}/{rid}"
        if acc.get("update") == DENIED:
            out.append(_check("PATCH", item, "the signed-up user", "403",
                              await _status(send, "PATCH", f"{base_url}{item}", {}, hdr)))
        if acc.get("delete") == DENIED:
            out.append(_check("DELETE", item, "the signed-up user", "403",
                              await _status(send, "DELETE", f"{base_url}{item}", None, hdr)))
    return out
