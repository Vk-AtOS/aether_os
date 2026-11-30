"""KAN-263: p04a builds the backend the app shape asks for, and serves its access policy.

Bakery run 1fad9473 "completed" with every one of its 24 routes behind a login: a visitor could not read the menu or
send the contact form. Each spec below is generated with the real generators (no model), imported in a subprocess and
called with FastAPI's TestClient: public reads answer 200 without a token, admin reads 401, a public form answers 201,
refuses fields a visitor may not set (422) and is rate limited (429). The SaaS tracker must stay login-gated.
"""
from __future__ import annotations

import ast

import pytest

from aether_os.core.codegen.app_shape import default_access_policy
from aether_os.tests.test_p04a_agent_and_enum_backends import build, run_in_app


def _f(name, type_="string", **kw):
    return {"name": name, "type": type_, "nullable": kw.pop("nullable", False), **kw}


def _ir(shape, entities, domain="general", name="App"):
    ir = {"domain": domain, "app_name": name, "app_shape": shape, "entities": entities,
          "business_rules": [], "permissions": []}
    ir["access_policy"] = default_access_policy(shape, entities)
    return ir


BAKERY = _ir("content_site_with_admin", [
    {"name": "MenuItem", "table": "menu_items", "fields": [
        _f("name"), _f("price", "decimal"), _f("owner_id", "integer", nullable=True), _f("chef_email", "email", nullable=True),
        _f("Internal_Notes", "text", nullable=True)]},          # mixed case: a denylist compared by name let it out
    {"name": "ContactMessage", "table": "contact_messages", "fields": [
        _f("name"), _f("email", "email"), _f("message", "text"),
        _f("status", "enum", enum_values=["new", "answered"])]},
], domain="restaurant", name="Bakery")

CLINIC = _ir("content_site_with_admin", [
    {"name": "Service", "table": "services", "fields": [_f("title"), _f("duration_minutes", "integer")]},
    {"name": "Booking", "table": "bookings", "fields": [
        _f("patient_name"), _f("phone", "phone"), _f("day", "date"),
        _f("status", "enum", enum_values=["requested", "confirmed", "cancelled"]),
        _f("party_size", "integer", nullable=True), _f("deposit_amount", "decimal", nullable=True),
        _f("service_id", "fk", nullable=True, ref_entity="Service")]},
], domain="healthcare", name="Clinic")
CLINIC["business_rules"] = [{"name": "positive_party", "expression": "party_size > 0", "entity": "Booking",
                             "error_message": "party size must be positive"}]

TRACKER = _ir("saas_app", [
    {"name": "Project", "table": "projects", "fields": [_f("name")]},
    {"name": "Task", "table": "tasks", "fields": [_f("title"), _f("status", "enum", enum_values=["todo", "done"])]},
], domain="saas", name="Tracker")

_POLICY_SCRIPT = r'''
import itertools
with TestClient(main.app, raise_server_exceptions=False) as c:
    r = c.post("/api/auth/login", json={"email": "admin@example.com", "password": os.environ["ADMIN_PASSWORD"]})
    admin = {"Authorization": "Bearer " + r.json()["access_token"]}
    out["admin_content_create"] = c.post(PUBLIC_LIST, headers=admin, json=CONTENT).status_code   # no demo seed rows
    out["public_list"] = c.get(PUBLIC_LIST).status_code
    out["public_item_keys"] = sorted(c.get(PUBLIC_LIST).json()["items"][0]) if c.get(PUBLIC_LIST).json()["items"] else []
    out["admin_list_anon"] = c.get(FORM).status_code
    out["admin_list_admin"] = c.get(FORM, headers=admin).status_code
    out["anon_content_write"] = c.post(PUBLIC_LIST, json={}).status_code
    out["anon_update"] = c.patch(FORM + "/1", json={}).status_code
    out["anon_delete"] = c.delete(FORM + "/1").status_code
    out["mass_assign"] = c.post(FORM, json={**BODY, "status": STOLEN}).status_code
    first = c.post(FORM, json=BODY)
    out["create"] = first.status_code
    out["create_body"] = first.json()
    stored = c.get(FORM + "/" + str(first.json().get("id")), headers=admin).json()
    out["stored_status"] = stored.get("status")
    codes = [c.post(FORM, json=BODY).status_code for _ in range(8)]
    out["limited"] = 429 in codes
    out["signup"] = c.post("/api/auth/register", json={"email": "v@example.com", "password": "Visitor-pass-9z!"}).status_code
    out["users_anon"] = c.get("/api/users").status_code
import routers.crud as crud
out["public_routes"] = [list(r) for r in crud.PUBLIC_ROUTES]
'''


_CONTENT = {"/api/menu_items": {"name": "Rye", "price": "4.50", "owner_id": 7, "chef_email": "chef@example.com"},
            "/api/services": {"title": "Checkup", "duration_minutes": 30}}


def _policy(app, public_list, form, body, stolen):
    head = (f"PUBLIC_LIST, FORM, BODY, STOLEN, CONTENT = {public_list!r}, {form!r}, {body!r}, {stolen!r}, "
            f"{_CONTENT[public_list]!r}\n")
    return run_in_app(app, head + _POLICY_SCRIPT)


@pytest.mark.parametrize("ir,public_list,form,body,stolen,default", [
    (BAKERY, "/api/menu_items", "/api/contact_messages",
     {"name": "Ann", "email": "ann@example.com", "message": "Do you bake rye?"}, "answered", "new"),
    (CLINIC, "/api/services", "/api/bookings",
     {"patient_name": "Bo", "phone": "555-0100", "day": "2026-12-01"}, "confirmed", "requested"),
], ids=["bakery", "clinic"])
def test_content_site_serves_its_access_policy(tmp_path, monkeypatch, ir, public_list, form, body, stolen, default):
    result, app = build(tmp_path, monkeypatch, ir)
    assert result.success, result
    assert result.metadata["app_shape"] == "content_site_with_admin"
    out = _policy(app, public_list, form, body, stolen)
    assert out["admin_content_create"] == 201
    assert out["public_list"] == 200                       # a visitor reads the menu / the services
    assert out["admin_list_anon"] == 401 and out["admin_list_admin"] == 200     # submissions are the admin's
    assert out["anon_content_write"] == 401 and out["anon_update"] == 401 and out["anon_delete"] == 401
    assert out["mass_assign"] == 422                       # a visitor cannot submit status=confirmed/answered
    assert out["create"] == 201 and set(out["create_body"]) == {"id", "status"}   # a receipt, not the stored row
    assert out["create_body"]["status"] == "received"
    assert out["stored_status"] == default                 # the server set the workflow field
    assert out["limited"]                                  # 429 after PUBLIC_FORM_RATE_LIMIT
    assert out["signup"] == 403 and out["users_anon"] == 401    # a public site has no self sign-up
    assert ["POST", form] in out["public_routes"] and ["GET", public_list] in out["public_routes"]
    assert result.metadata["public_routes"] == out["public_routes"]


def test_public_responses_never_carry_internal_fields(tmp_path, monkeypatch):
    result, app = build(tmp_path, monkeypatch, BAKERY)
    crud = (app / "src" / "routers" / "crud.py").read_text()
    view = (app / "src" / "schemas.py").read_text().split("class MenuItemPublicResponse")[1].split("\nclass ")[0]
    assert "name:" in view and "price:" in view                   # an allowlist of visitor-safe fields
    assert not any(f in view for f in ("owner_id", "chef_email", "Internal_Notes"))
    assert "schemas.MenuItemPublicResponse" in crud
    out = _policy(app, "/api/menu_items", "/api/contact_messages",
                  {"name": "A", "email": "a@example.com", "message": "m"}, "answered")
    keys = out["public_item_keys"]
    assert keys and "name" in keys and not {"owner_id", "chef_email", "Internal_Notes"} & set(keys)
    tree = ast.parse(crud)
    marked = {n.name for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
              and any(isinstance(d, ast.Name) and d.id == "public_route" for d in n.decorator_list)}
    assert marked == {"list_menu_items", "get_menuitem", "create_contactmessage"}   # nothing else lost its auth
    env = (app / ".env.example").read_text()
    assert "\nALLOW_SIGNUP=false" in env


def test_saas_tracker_stays_login_gated(tmp_path, monkeypatch):
    result, app = build(tmp_path, monkeypatch, TRACKER)
    assert result.success, result
    crud = (app / "src" / "routers" / "crud.py").read_text()
    assert "\n@public_route" not in crud and "from public_access" not in crud and "PUBLIC_ROUTES: list = []" in crud
    out = run_in_app(app, r'''
with TestClient(main.app, raise_server_exceptions=False) as c:
    out["anon"] = [c.get(p).status_code for p in ("/api/projects", "/api/tasks", "/api/stats")]
    out["anon_create"] = c.post("/api/tasks", json={"title": "x", "status": "todo"}).status_code
    r = c.post("/api/auth/login", json={"email": "admin@example.com", "password": os.environ["ADMIN_PASSWORD"]})
    a = {"Authorization": "Bearer " + r.json()["access_token"]}
    out["admin"] = c.get("/api/tasks", headers=a).status_code
''')
    assert out["anon"] == [401, 401, 401] and out["anon_create"] == 401 and out["admin"] == 200
    assert "# ALLOW_SIGNUP=true" in (app / ".env.example").read_text()


def test_marketing_site_without_forms_gets_a_health_only_backend(tmp_path, monkeypatch):
    result, app = build(tmp_path, monkeypatch, _ir("marketing_site", [], name="Studio"))
    assert result.success and result.metadata["backend_kind"] == "health_only"
    assert result.metadata["backend_skipped_reason"] == "skipped: no backend needed for marketing_site"
    assert not (app / "src" / "models.py").exists() and not (app / "src" / "auth.py").exists()
    out = run_in_app(app, r'''
with TestClient(main.app) as c:
    out["health"] = c.get("/health").status_code
    out["api_health"] = c.get("/api/health").json()["status"]
    out["login"] = c.post("/api/auth/login", json={}).status_code
''')
    assert out == {"health": 200, "api_health": "healthy", "login": 404}


def test_agent_app_keeps_the_agent_behind_a_login(tmp_path, monkeypatch):
    ir = _ir("agent_app", [{"name": "Note", "table": "notes", "fields": [_f("title")]}])
    result, app = build(tmp_path, monkeypatch, ir, build_types=["agentic_ai"])
    assert result.success and result.metadata["app_shape"] == "agent_app"
    assert "include_router(_agent_router" in (app / "src" / "main.py").read_text()
    out = run_in_app(app, r'''
with TestClient(main.app, raise_server_exceptions=False) as c:
    out["run"] = c.post("/api/agent/run", json={"messages": [{"role": "user", "content": "hi"}]}).status_code
    out["notes"] = c.get("/api/notes").status_code
''')
    assert out == {"run": 401, "notes": 401}


def test_public_form_takes_visitor_fields_only_and_applies_the_business_rules(tmp_path, monkeypatch):
    result, app = build(tmp_path, monkeypatch, CLINIC)
    form = (app / "src" / "schemas.py").read_text().split("class BookingPublicCreate")[1].split("\nclass ")[0]
    assert "patient_name" in form and "party_size" in form
    assert not any(f in form for f in ("deposit_amount", "service_id", "status"))    # money, FK, workflow: server-set
    assert "check_positive_party_0" in form                                         # same validator as BookingCreate
    out = run_in_app(app, r'''
with TestClient(main.app, raise_server_exceptions=False) as c:
    body = {"patient_name": "Bo", "phone": "555-0100", "day": "2026-12-01"}
    out["money"] = c.post("/api/bookings", json={**body, "deposit_amount": "0.01"}).status_code
    out["fk"] = c.post("/api/bookings", json={**body, "service_id": 1}).status_code
    out["rule"] = c.post("/api/bookings", json={**body, "party_size": 0}).status_code
    out["ok"] = c.post("/api/bookings", json={**body, "party_size": 2}).status_code
''')
    assert out == {"money": 422, "fk": 422, "rule": 422, "ok": 201}


def test_public_shape_with_multi_tenancy_opens_no_route(tmp_path, monkeypatch):
    # the stricter reading wins when a public shape meets tenant scoping: nothing is served anonymously
    result, app = build(tmp_path, monkeypatch, BAKERY, multi_tenancy=True)
    crud = (app / "src" / "routers" / "crud.py").read_text()
    assert "\n@public_route" not in crud and result.metadata["public_routes"] == []
