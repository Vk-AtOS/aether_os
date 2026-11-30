"""KAN-263 / KAN-265: p05 builds the router the app shape asks for.

Every page used to sit under the login guard, LandingPage.tsx was never routed and the landing flag was misspelled
upstream. Five specs are generated with the real generators (no model): public pages must be outside the guarded
layout, the landing page must be at '/', admin pages under the guard, and the SaaS tracker must stay login-gated.
With AETHER_TSC_E2E=1 (node 20 + npm registry) each generated frontend must also type-check with 0 errors.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from aether_os.core.codegen.app_shape import default_access_policy
from aether_os.core.domain_ir import DomainIR, IREntity, IRField
from aether_os.tests.test_p05_generated_frontend import build_frontend

F = IRField
SPECS = {
    "bakery": ("content_site_with_admin", "restaurant", [
        IREntity("MenuItem", "menu_items", [F("name", "string", nullable=False), F("description", "text"),
                                            F("price", "decimal"), F("owner_id", "integer")]),
        IREntity("ContactMessage", "contact_messages", [F("name", "string", nullable=False), F("email", "email", nullable=False),
                                                         F("message", "text", nullable=False),
                                                         F("status", "enum", enum_values=["new", "answered"])]),
    ]),
    "marketing": ("marketing_site", "general", []),
    "clinic": ("content_site_with_admin", "healthcare", [
        IREntity("Service", "services", [F("title", "string", nullable=False), F("duration_minutes", "integer")]),
        IREntity("Booking", "bookings", [F("patient_name", "string", nullable=False), F("day", "date", nullable=False),
                                          F("status", "enum", enum_values=["requested", "confirmed"])]),
    ]),
    "tracker": ("saas_app", "saas", [
        IREntity("Project", "projects", [F("name", "string"), F("status", "enum", enum_values=["active", "archived"])]),
        IREntity("Task", "tasks", [F("title", "string"), F("project_id", "fk", ref_entity="project")]),
    ]),
    "agent": ("agent_app", "general", [IREntity("Note", "notes", [F("title", "string")])]),
}
SPECS["tracker_landing"] = SPECS["tracker"]          # same spec, the requester asked for a landing page
_EXTRA = {"tracker_landing": {"has_landing_page": True}}


def _generate(tmp_path: Path, monkeypatch, spec: str) -> Path:
    shape, domain, ents = SPECS[spec]
    ir = DomainIR(domain=domain, app_name=spec, entities=list(ents), app_shape=shape,
                  access_policy=default_access_policy(shape, ents))
    tmp_path.mkdir(parents=True, exist_ok=True)
    ir.save(tmp_path / "domain_ir.json")
    arch = [{"table": e.table, "columns": ["id"] + [f.name for f in e.fields]} for e in ents]
    extra = {"architecture_json": {"database_schema": arch}, "domain_ir_path": str(tmp_path / "domain_ir.json"),
             "app_shape": shape, "key_features": ["Fresh bread every morning", "Order cakes online"],
             "build_types": ["agentic_ai"] if shape == "agent_app" else [], **_EXTRA.get(spec, {})}
    return build_frontend(tmp_path / "fe", domain, monkeypatch, project_name=spec.title(), extra=extra)


def _routes(app: str) -> dict:
    """route variable -> (parent variable, path) for every createRoute with a path."""
    out = {}
    for m in re.finditer(r"const (\w+) = createRoute\(\{\s*getParentRoute: \(\) => (\w+),\s*(?:path|id): '([^']*)'", app):
        out[m.group(1)] = (m.group(2), m.group(3))
    return out


def _guarded(app: str) -> set:
    """Layout routes that redirect to /login."""
    return {m.group(1) for m in re.finditer(r"const (\w+) = createRoute\(\{(?:(?!createRoute).)*?redirect\(\{ to: '/login' \}\)",
                                            app, re.S)}


@pytest.mark.parametrize("spec", ["bakery", "clinic"])
def test_content_site_public_pages_are_outside_the_login_guard(tmp_path, monkeypatch, spec):
    root = _generate(tmp_path, monkeypatch, spec)
    app = (root / "src" / "App.tsx").read_text()
    routes, guarded = _routes(app), _guarded(app)
    assert guarded == {"adminLayoutRoute"}
    by_path = {path: parent for parent, path in routes.values()}
    assert by_path["/"] == "publicLayoutRoute" and routes["landingRoute"][1] == "/"     # the landing page is '/'
    read, form = ("menu-items", "contact-messages") if spec == "bakery" else ("services", "bookings")
    assert by_path[f"/{read}"] == "publicLayoutRoute"            # the menu / services: no login
    assert by_path[f"/{form}/new"] == "publicLayoutRoute"         # the contact / booking form: no login
    assert f"/{form}" not in by_path                              # submissions are never listed publicly
    assert by_path[f"/admin/{read}"] == "adminLayoutRoute" and by_path[f"/admin/{form}"] == "adminLayoutRoute"
    pages = root / "src" / "pages"
    assert not (pages / "CustomerHome.tsx").exists() and not (pages / "customer").exists()
    form_page = next(pages.glob("*FormPage.tsx")).read_text()
    assert f"apiClient.post('/{form.replace('-', '_')}'" in form_page and "'status'" not in form_page
    assert "429" in form_page
    if spec == "bakery":
        listing = (pages / "PublicMenuItemPage.tsx").read_text()
        assert "'/menu_items'" in listing and "owner_id" not in listing
        assert "Fresh bread every morning" in (pages / "LandingPage.tsx").read_text()


def test_marketing_site_without_entities_is_frontend_only(tmp_path, monkeypatch):
    root = _generate(tmp_path, monkeypatch, "marketing")
    app = (root / "src" / "App.tsx").read_text()
    assert _guarded(app) == set() and "getToken" not in app and "/login" not in app
    assert _routes(app)["landingRoute"] == ("publicLayoutRoute", "/")
    pages = {p.name for p in (root / "src" / "pages").iterdir()}
    assert "LandingPage.tsx" in pages and "LoginPage.tsx" not in pages and "Dashboard.tsx" not in pages
    assert not (root / "src" / "__tests__" / "LoginPage.test.tsx").exists()


def test_saas_tracker_stays_login_gated(tmp_path, monkeypatch):
    root = _generate(tmp_path, monkeypatch, "tracker")
    app = (root / "src" / "App.tsx").read_text()
    assert "PublicLayout" not in app and "LandingPage" not in app
    routes, guarded = _routes(app), _guarded(app)
    assert guarded                                                 # every page under a login guard
    for var, (parent, path) in routes.items():
        if path not in ("/login",) and var not in guarded:
            assert parent in guarded, f"{var} {path} is reachable without a login"


def test_saas_with_landing_page_routes_it_at_root_and_moves_the_app(tmp_path, monkeypatch):
    root = _generate(tmp_path, monkeypatch, "tracker_landing")
    app = (root / "src" / "App.tsx").read_text()
    routes = _routes(app)
    assert routes["landingRoute"] == ("rootRoute", "/") and routes["dashboardRoute"] == ("layoutRoute", "/dashboard")
    assert "to: '/dashboard' as const, label: 'Dashboard'" in (root / "src" / "components" / "Layout.tsx").read_text()
    assert "'/signup'" not in (root / "src" / "pages" / "LandingPage.tsx").read_text()


def test_agent_app_has_a_chat_page_over_the_agent_api(tmp_path, monkeypatch):
    root = _generate(tmp_path, monkeypatch, "agent")
    app = (root / "src" / "App.tsx").read_text()
    assert _routes(app)["chatRoute"] == ("layoutRoute", "/chat") and "layoutRoute" in _guarded(app)
    chat = (root / "src" / "pages" / "ChatPage.tsx").read_text()
    assert "'/agent/run'" in chat and "conversation_id" in chat and "getToken()" in chat
    assert "'/chat'" in (root / "src" / "components" / "Layout.tsx").read_text()


@pytest.mark.skipif(not (os.environ.get("AETHER_TSC_E2E") and shutil.which("npm")),
                    reason="set AETHER_TSC_E2E=1 (needs node 20, npm and the registry)")
def test_every_shape_type_checks_with_zero_errors(tmp_path, monkeypatch):
    roots = {s: _generate(tmp_path / s, monkeypatch, s) for s in SPECS}
    first = roots["bakery"]
    subprocess.run(["npm", "install", "--no-audit", "--no-fund"], cwd=first, check=True, capture_output=True, timeout=900)
    failures = {}
    for spec, root in roots.items():
        if root != first:
            shutil.copytree(first / "node_modules", root / "node_modules", symlinks=True)
        out = subprocess.run(["npx", "tsc", "--noEmit"], cwd=root, capture_output=True, text=True, timeout=600)
        if out.returncode != 0:
            failures[spec] = out.stdout.splitlines()[:12]
    assert failures == {}


def test_non_admin_roles_get_the_pages_their_role_can_read(tmp_path, monkeypatch):
    # KAN-279: the app area was `role !== 'admin' -> redirect('/')`, so a registered user saw nothing. The nav and the
    # route guards now come from the same role model as the API guards (lib/permissions.ts).
    import json as _json

    from aether_os.core.codegen.permissions import role_model
    shape, domain, ents = SPECS["tracker"]
    pm = {"roles": ["Admin", "Staff", "ReadOnly"], "permissions": {
        "Staff": {"Project": ["read"], "Task": ["read", "create"]}, "ReadOnly": {"Task": ["read"]}}}
    ir = DomainIR(domain=domain, app_name="t", entities=list(ents), app_shape=shape)
    tmp_path.mkdir(parents=True, exist_ok=True)
    ir.save(tmp_path / "ir.json")
    root = build_frontend(tmp_path / "fe", domain, monkeypatch, project_name="Tracker", extra={
        "domain_ir_path": str(tmp_path / "ir.json"), "app_shape": shape, "permission_model": pm})
    perms = (root / "src" / "lib" / "permissions.ts").read_text()
    grants = _json.loads(perms.split("Record<Action, string[]>> = ")[1].split("\n// Roles")[0])
    model = role_model([], pm, ents)
    assert grants["tasks"] == model["grants"]["Task"] and grants["projects"] == model["grants"]["Project"]
    assert grants["users"]["read"] == ["admin"]
    app = (root / "src" / "App.tsx").read_text()
    assert "role !== 'admin'" not in app and "canUseApp()" in app
    assert "if (!can('read', 'tasks')) throw redirect({ to: '/admin' })" in app
    layout = (root / "src" / "components" / "AdminLayout.tsx").read_text()
    assert "NAV.filter(item => !item.table || can('read', item.table))" in layout and "table: 'tasks'" in layout
    assert "canUseApp() ? '/admin' : '/'" in (root / "src" / "pages" / "LoginPage.tsx").read_text()
