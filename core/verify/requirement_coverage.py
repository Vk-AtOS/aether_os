"""Requirement coverage: requirement -> backend route(s) -> frontend route -> test that exercised it (KAN-281).

A run reached "completed" when its app started and its lists answered, whatever the user had asked for. This builds,
deterministically (no model), one row per requirement from the p01 requirements and the domain IR:

  * which spec entities the text names (entity name / table, singular or plural) and which actions it asks for
    (create / read / update / delete, sign-up and log-in), by a fixed verb list;
  * the backend routes that serve them (the running app's OpenAPI when the probe got it, else the routes found in
    the backend source), the frontend routes whose path names the entity (the router's route table), and the
    probe / e2e results that exercised them (stages/s07_healing/probe_access.py);
  * status "covered" (every asked action has a route, a page and a test), "gap" (the missing pieces are named) or
    "not_verifiable" (nothing in the text maps to an entity or action, or it is about notifications, real-time,
    business rules or non-functional qualities that no deterministic check here exercises). Parts of a covered row
    that cannot be checked (filters, ownership rules) are listed under "not_verifiable", never guessed.

Must-have rows are the functional requirements and the IR's entities, workflows and pages; a must-have gap keeps the
run from "completed" (s07 lists it under not_verified, see orchestrator/stage_gate.release_blockers).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from aether_os.core.codegen.entities import normalise_entities

logger = logging.getLogger(__name__)

FILE_NAME = "requirement_coverage.json"

ACTIONS: Dict[str, Tuple[str, ...]] = {
    "create": ("create", "creates", "add", "adds", "new", "submit", "submits", "book", "books", "post", "upload"),
    "read": ("view", "views", "see", "sees", "list", "lists", "browse", "display", "displays", "show", "shows",
             "read", "track", "tracks", "visibility", "overview", "board"),
    "update": ("edit", "edits", "update", "updates", "change", "changes", "modify", "move", "moves", "drag", "drop",
               "assign", "assigns", "reassign", "transition", "transitions", "rename", "mark", "complete", "progress"),
    "delete": ("delete", "deletes", "remove", "removes", "archive", "archives"),
}
AUTH_PHRASES = ("register", "sign up", "signup", "log in", "login", "log out", "logout", "sign in", "signin",
                "authenticate", "authentication", "authorization")
# Aspects no deterministic check here exercises: reported, never counted as covered or as a gap.
UNVERIFIABLE: Dict[str, Tuple[str, ...]] = {
    "notifications": ("notification", "notifications", "notified", "notify", "email", "emails", "alert", "remind"),
    "real-time updates": ("real-time", "realtime", "websocket", "websockets", "live update", "live updates"),
    "filter / search parameters": ("filter", "filters", "search", "sort", "keyword"),
    "ownership / role rule": ("they created", "assigned to", "their own", "only the", "only admins", "own "),
    "drag-and-drop interaction": ("drag", "drop"),
}
# A requirement whose subject is one of these is not_verifiable as a whole, whatever CRUD words it also uses.
CORE_UNVERIFIABLE = {"notifications", "real-time updates"}
_METHOD_OF = {"create": ("POST",), "read": ("GET",), "update": ("PATCH", "PUT"), "delete": ("DELETE",)}
_API_PREFIX = re.compile(r"^/api(/v\d+)?(?=/|$)")
_ROUTE_PATH = re.compile(r"""\bpath\s*[:=]\s*\{?\s*['"`]([^'"`]*)['"`]""")


# ── route tables ─────────────────────────────────────────────────────────────

def _norm(path: str) -> str:
    """/api/v1/tasks/{item_id}/ -> /tasks/{}"""
    bare = _API_PREFIX.sub("", path.strip().rstrip("/")) or "/"
    return re.sub(r"\{[^}]*\}|:\w+", "{}", bare)


def backend_routes(openapi_paths: Optional[Dict[str, Iterable[str]]], backend_dir: Optional[str]) -> List[str]:
    """"METHOD /path" of the app: from the running app's OpenAPI when present, else from its source (rulepacks)."""
    if openapi_paths:
        return sorted({f"{m.upper()} {p}" for p, ms in openapi_paths.items() for m in ms
                       if m.upper() in ("GET", "POST", "PUT", "PATCH", "DELETE")})
    if not backend_dir or not Path(backend_dir).is_dir():
        return []
    try:
        from aether_os.core.rulepacks.base import Project
        from aether_os.core.rulepacks.pyroutes import collect_routes
        return sorted({f"{r.method} {r.path}" for r in collect_routes(Project.load(backend_dir))})
    except Exception as e:
        logger.warning("coverage: could not read the backend routes in %s: %s", backend_dir, e)
        return []


def frontend_routes(frontend_dir: Optional[str]) -> List[str]:
    """Route paths declared in the frontend's router (createRoute({path}), <Route path=...>, {path: ...})."""
    if not frontend_dir or not Path(frontend_dir).is_dir():
        return []
    try:
        from aether_os.core.rulepacks.base import Project, is_test_path
        proj = Project.load(frontend_dir)
        found: Set[str] = set()
        for rel in proj.files:
            if not rel.endswith((".tsx", ".ts", ".jsx", ".js")) or "node_modules/" in rel or rel.startswith("dist/") \
                    or is_test_path(rel):
                continue
            text = proj.text(rel)
            if "Route" not in text and "router" not in text.lower():
                continue
            found.update(m.group(1) or "/" for m in _ROUTE_PATH.finditer(text))
        return sorted(found)
    except Exception as e:
        logger.warning("coverage: could not read the frontend routes in %s: %s", frontend_dir, e)
        return []


# ── matching ─────────────────────────────────────────────────────────────────

def _words(text: str) -> Tuple[Set[str], str]:
    low = " " + re.sub(r"[^a-z0-9\- ]+", " ", text.lower()) + " "
    return set(low.split()), re.sub(r"\s+", " ", low)


def _forms(entity: Dict[str, Any]) -> Set[str]:
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(entity["name"])).lower()
    table = str(entity["table"]).replace("_", " ").lower()
    return {name, table, name + "s", table.rstrip("s")}


def _has(words: Set[str], padded: str, phrases: Iterable[str]) -> bool:
    return any((p in words) if " " not in p and "-" not in p else (f" {p.strip()} " in padded or p in padded)
               for p in phrases)


def match(text: str, entities: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The entities, actions, auth and unverifiable aspects one requirement text names."""
    words, padded = _words(text)
    ents = [e for e in entities if any(f" {f} " in padded for f in _forms(e))]
    actions = [a for a, verbs in ACTIONS.items() if _has(words, padded, verbs)]
    return {"entities": ents, "actions": actions, "auth": _has(words, padded, AUTH_PHRASES),
            "aspects": [k for k, phrases in UNVERIFIABLE.items() if _has(words, padded, phrases)]}


# ── evidence ─────────────────────────────────────────────────────────────────

def _evidence(endpoints: Dict[str, Any], e2e_status: str) -> Dict[Tuple[str, str], List[str]]:
    """(table, action) -> tests that exercised it; ("auth", "auth") and ("ui", "home") for sign-in and the page."""
    ev: Dict[Tuple[str, str], List[str]] = {}
    tok = bool(endpoints.get("authenticated"))
    for c in endpoints.get("checks") or []:
        st, path = c.get("status"), str(c.get("path") or "")
        if tok and isinstance(st, int) and 200 <= st < 300 and path.startswith("/api/"):
            ev.setdefault((path[5:].strip("/"), "read"), []).append(f"probe: signed-up user GET {path} -> {st}")
    admin = endpoints.get("admin") or {}
    for c in admin.get("checks") or []:
        st, path = c.get("status"), str(c.get("path") or "")
        if isinstance(st, int) and 200 <= st < 300:
            ev.setdefault((path[5:].strip("/"), "read"), []).append(f"probe: admin GET {path} -> {st}")
    for r in admin.get("round_trips") or []:
        table = str(r.get("path") or "")[5:].strip("/")
        if r.get("ok"):
            ev.setdefault((table, "create"), []).append(f"probe: admin created {r['entity']} id={r.get('id')} "
                                                        "and read it back")
            for action, key in (("update", "update_status"), ("delete", "delete_status")):
                st = r.get(key)
                if isinstance(st, int) and 200 <= st < 300:
                    ev.setdefault((table, action), []).append(f"probe: admin {action} {r['entity']} -> {st}")
    if tok:
        ev[("auth", "auth")] = ["probe: sign-up + log-in returned a token"]
    if e2e_status == "passed":
        ev[("ui", "home")] = ["e2e: the playwright specs passed against the built frontend"]
    return ev


def _routes_for(entity: Dict[str, Any], action: str, routes: Set[Tuple[str, str]]) -> List[str]:
    coll = "/" + str(entity["table"])
    want = coll if action in ("create", "read") else coll + "/{}"
    return [f"{m} {want}" for m in _METHOD_OF[action] if (m, want) in routes]


def _pages_for(entity: Dict[str, Any], fe: List[str]) -> List[str]:
    keys = {str(entity["table"]).lower(), str(entity["table"]).replace("_", "-").lower(), str(entity["name"]).lower()}
    return [p for p in fe if keys & set(re.split(r"[/_]", p.lower()))]


def _row(rid: str, source: str, text: str, must: bool, m: Dict[str, Any], routes: Set[Tuple[str, str]],
         fe: List[str], ev: Dict[Tuple[str, str], List[str]], has_fe: bool) -> Dict[str, Any]:
    row: Dict[str, Any] = {"id": rid, "source": source, "text": text[:300], "must": must,
                           "entities": [e["name"] for e in m["entities"]], "actions": list(m["actions"]),
                           "backend_routes": [], "frontend_routes": [], "tests": [], "gaps": [],
                           "not_verifiable": list(m["aspects"])}
    if CORE_UNVERIFIABLE & set(m["aspects"]):
        # The requirement is about the notification / live update itself: a working CRUD route proves nothing.
        row["status"] = "not_verifiable"
        return row
    if m["auth"]:
        row["actions"].append("auth")
        auth_be = sorted(f"{meth} {p}" for meth, p in routes if meth == "POST" and re.search(r"login|register|signin|signup|token", p))
        auth_fe = [p for p in fe if re.search(r"login|sign-?in|register|sign-?up", p)]
        row["backend_routes"] += auth_be
        row["frontend_routes"] += auth_fe
        row["tests"] += ev.get(("auth", "auth"), [])
        if not auth_be:
            row["gaps"].append("no sign-up / log-in route in the backend")
        if has_fe and not auth_fe:
            row["gaps"].append("no log-in page in the frontend route table")
        if not ev.get(("auth", "auth")):
            row["gaps"].append("sign-up + log-in was not exercised successfully")
    explicit = [a for a in m["actions"] if a in _METHOD_OF]
    if m["entities"] and not explicit and m["aspects"]:
        row["status"] = "not_verifiable" if not m["auth"] else ("gap" if row["gaps"] else "covered")
        return row
    for e in m["entities"]:
        pages = _pages_for(e, fe)
        row["frontend_routes"] += [p for p in pages if p not in row["frontend_routes"]]
        if has_fe and not pages:
            row["gaps"].append(f"no frontend route for {e['name']}")
        for action in explicit or ["read"]:
            be = _routes_for(e, action, routes)
            row["backend_routes"] += be
            tests = ev.get((str(e["table"]), action), [])
            row["tests"] += tests
            if not be:
                row["gaps"].append(f"no backend route to {action} {e['name']}")
            elif not tests:
                row["gaps"].append(f"{action} {e['name']} was not exercised by any test")
    if not m["entities"] and not m["auth"]:
        row["status"] = "not_verifiable"
        row["not_verifiable"].append("names no spec entity or checkable action")
        return row
    row["status"] = "gap" if row["gaps"] else "covered"
    return row


def _texts(value: Any) -> List[str]:
    return [str(x.get("description") or x.get("text") or x.get("name") or "") if isinstance(x, dict) else str(x)
            for x in (value or []) if x]


def build_matrix(requirements: Any, ir: Dict[str, Any], raw_entities: Any, backend: List[str],
                 frontend: List[str], endpoints: Optional[Dict[str, Any]], e2e_status: str) -> Dict[str, Any]:
    """The coverage matrix and its summary (must_have_gaps: "<id>: <text>: <first gaps>")."""
    req = requirements if isinstance(requirements, dict) else {}
    entities = [e for e in normalise_entities(ir.get("entities") or raw_entities, drop_auth_user=True)
                if e.get("table")]
    routes = {(r.split(" ", 1)[0].upper(), _norm(r.split(" ", 1)[1])) for r in backend if " " in r}
    ev = _evidence(endpoints or {}, e2e_status)
    has_fe = bool(frontend)
    rows: List[Dict[str, Any]] = []

    functional = _texts(req.get("functional_requirements")) or _texts(req.get("user_stories")) \
        or _texts((req.get("intake") or {}).get("key_features"))
    for i, text in enumerate(functional, 1):
        rows.append(_row(f"FR-{i}", "p01 functional requirement", text, True, match(text, entities), routes,
                         frontend, ev, has_fe))
    for e in entities:
        m = {"entities": [e], "actions": ["create", "read"], "auth": False, "aspects": []}
        rows.append(_row(f"IR-ENTITY-{e['name']}", "IR entity", f"manage {e['name']} records", True, m, routes,
                         frontend, ev, has_fe))
    for wf in ir.get("workflows") or []:
        if not isinstance(wf, dict):
            continue
        ents = [e for e in entities if e["name"] == wf.get("entity")]
        m = {"entities": ents, "actions": ["update"], "auth": False, "aspects": []}
        text = f"workflow {wf.get('name')}: move {wf.get('entity')} through its states"
        row = _row(f"IR-WORKFLOW-{wf.get('name')}", "IR workflow", text, True, m, routes, frontend, ev, has_fe)
        row["not_verifiable"].append("the individual state transitions are not exercised")
        rows.append(row)
    for page in ir.get("pages") or []:
        name = str(page.get("path") or page.get("name") or "") if isinstance(page, dict) else str(page)
        hits = [p for p in frontend if name and (p == name or name.strip("/").lower() in p.lower())]
        gaps = [] if hits else [f"no frontend route for page {name}"]
        if hits and not ev.get(("ui", "home")):
            gaps.append(f"page {name} was not exercised by a passing e2e run")
        rows.append({"id": f"IR-PAGE-{name}", "source": "IR page", "text": name, "must": True, "entities": [],
                     "actions": ["view"], "backend_routes": [], "frontend_routes": hits,
                     "tests": ev.get(("ui", "home"), []) if hits else [], "gaps": gaps, "not_verifiable": [],
                     "status": "gap" if gaps else "covered"})
    for kind, key in (("IR business rule", "business_rules"), ("IR notification", "notifications"),
                      ("non-functional requirement", "non_functional_requirements")):
        src = ir.get(key) if key != "non_functional_requirements" else req.get(key)
        for i, item in enumerate(src or [], 1):
            text = (item.get("error_message") or item.get("name") or item.get("event") or "") \
                if isinstance(item, dict) else str(item)
            rows.append({"id": f"{key.upper()}-{i}", "source": kind, "text": str(text)[:300], "must": False,
                         "entities": [], "actions": [], "backend_routes": [], "frontend_routes": [], "tests": [],
                         "gaps": [], "status": "not_verifiable",
                         "not_verifiable": ["no deterministic check exercises it on the running app"]})

    must_gaps = [f"{r['id']}: {r['text'][:80]}: {'; '.join(r['gaps'][:2])}" for r in rows
                 if r["must"] and r["status"] == "gap"]
    counts = {s: sum(r["status"] == s for r in rows) for s in ("covered", "gap", "not_verifiable")}
    return {"rows": rows, "summary": {"total": len(rows), **counts, "must_have_gaps": must_gaps,
                                      "backend_route_source": "openapi" if endpoints and
                                      (endpoints.get("admin") or {}).get("openapi_paths") else "source",
                                      "has_frontend": has_fe}}


def coverage_for_run(ctx: Dict[str, Any], endpoints: Optional[Dict[str, Any]], e2e_status: str,
                     run_dir: Path) -> Dict[str, Any]:
    """Build the matrix for this run, write it to <run_dir>/requirement_coverage.json, return its summary."""
    import json

    from aether_os.core.run_app.safe_fs import safe_write_text
    from aether_os.core.verify.run_spec import load_domain_ir

    openapi_paths = ((endpoints or {}).get("admin") or {}).get("openapi_paths")
    backend = backend_routes(openapi_paths, ctx.get("backend_output_path"))
    frontend = frontend_routes(ctx.get("frontend_output_path"))
    matrix = build_matrix(ctx.get("requirements"), load_domain_ir(ctx), ctx.get("entities"), backend, frontend,
                          endpoints, e2e_status)
    path = run_dir / FILE_NAME
    try:
        # The run dir also holds the generated app, which ran: never follow a link it may have planted.
        safe_write_text(run_dir, path, json.dumps(matrix, indent=2, default=str))
    except Exception as e:
        logger.warning("coverage: could not write %s: %s", path, e)
    return {**matrix["summary"], "path": str(path)}
