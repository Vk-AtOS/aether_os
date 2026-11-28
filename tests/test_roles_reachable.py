"""KAN-279: a generated app is usable by its non-admin users.

Prod run a39aae26: the model wrote six permission rows with other key names, p02b saved six EMPTY rows, p04a
denied by default and all 15 guards of the tracker said `not in ['admin']`: a registered user got 403 everywhere.
Each tracker below is generated with the real generators and called with TestClient: a registered user lists and
creates tasks, cannot delete them or change their own role, sign-up never accepts a role, the admin assigns roles
from the app's model only, and a read-only user cannot create.
"""
from __future__ import annotations

import pytest

from aether_os.core.codegen.permissions import normalise_permissions, role_model
from tests.test_p04a_agent_and_enum_backends import build, run_in_app

ENTITIES = [
    {"name": "Project", "table": "projects", "fields": [{"name": "name", "type": "string", "nullable": False}]},
    {"name": "Task", "table": "tasks", "fields": [{"name": "title", "type": "string", "nullable": False}]},
]
VARIANT_ROWS = [      # what models write instead of {"role", "entity", "actions"}
    {"resource": "tasks", "roles": ["Admin", "Member"], "operations": "read,create,update"},
    {"actor": "Viewer", "table": "Task", "allowed": ["view"]},
    {"roles": "Member", "entities": ["Project"], "can": {"read": True, "create": True, "delete": False}},
    {"resource": "Ghost", "role": "Member", "actions": ["read"]},     # unknown entity: dropped
]
EMPTY_ROWS = [{"role": "", "entity": "", "actions": []}] * 6              # prod run a39aae26
P02C_MODEL = {"roles": ["SuperAdmin", "Admin", "Manager", "Staff", "ReadOnly"], "permissions": {
    "SuperAdmin": {"*": ["*"]},
    "Admin": {"Project": ["read", "create", "update", "delete"], "Task": ["read", "create", "update", "delete"]},
    "Manager": {"Project": ["read", "create", "update"], "Task": ["read", "create", "update"]},
    "Staff": {"Project": ["read"], "Task": ["read", "create"]},
    "ReadOnly": {"Project": ["read"], "Task": ["read"]}}}


def test_variant_rows_are_normalised_and_unusable_rows_dropped():
    rows, dropped = normalise_permissions(VARIANT_ROWS, ENTITIES)
    assert {"role": "member", "entity": "Task", "actions": ["read", "create", "update"]} in rows
    assert {"role": "viewer", "entity": "Task", "actions": ["read"]} in rows
    assert {"role": "member", "entity": "Project", "actions": ["read", "create"]} in rows
    assert len(dropped) == 1 and "Ghost" in dropped[0]
    rows, dropped = normalise_permissions({"Staff": {"tasks": "crud"}}, ENTITIES)       # dict-of-roles shape
    assert rows == [{"role": "staff", "entity": "Task", "actions": ["read", "create", "update", "delete"]}]
    assert normalise_permissions(EMPTY_ROWS, ENTITIES) == ([], ["no role: {'role': '', 'entity': '', 'actions': []}"] * 6)


def test_empty_rows_fall_back_to_the_p02c_model_never_admin_only():
    m = role_model(EMPTY_ROWS, P02C_MODEL, ENTITIES)
    assert m["source"] == "permission_model" and m["default_role"] == "staff"
    assert m["grants"]["Task"]["read"] != ["admin"] and "staff" in m["grants"]["Task"]["create"]
    assert "manager" in m["roles"] and "readonly" in m["roles"]
    m = role_model(EMPTY_ROWS, None, ENTITIES)
    assert m["source"] == "default" and "user" in m["grants"]["Task"]["read"]


_SCRIPT = r'''
with TestClient(main.app, raise_server_exceptions=False) as c:
    r = c.post("/api/auth/login", json={"email": "admin@example.com", "password": os.environ["ADMIN_PASSWORD"]})
    admin = {"Authorization": "Bearer " + r.json()["access_token"]}
    pw = "Second-user-pass-9z!"
    r = c.post("/api/auth/register", json={"email": "bo@example.com", "password": pw, "role": "admin"})
    out["register"] = r.status_code
    bo = {"Authorization": "Bearer " + r.json()["access_token"]}
    me = c.get("/api/auth/me", headers=bo).json()
    out["role"] = me.get("role")
    out["list"] = c.get("/api/tasks", headers=bo).status_code
    t = c.post("/api/tasks", headers=bo, json={"title": "write report"})
    out["create"] = t.status_code
    out["delete"] = c.delete("/api/tasks/" + str(t.json().get("id")), headers=bo).status_code
    out["own_role"] = c.patch("/api/users/" + str(me["id"]), headers=bo, json={"role": "admin"}).status_code
    out["bad_role"] = c.patch("/api/users/" + str(me["id"]), headers=admin, json={"role": "wizard"}).status_code
    out["assign"] = c.patch("/api/users/" + str(me["id"]), headers=admin, json={"role": READONLY}).status_code
    bo = {"Authorization": "Bearer " + c.post("/api/auth/login", json={"email": "bo@example.com", "password": pw}).json()["access_token"]}
    out["ro_role"] = c.get("/api/auth/me", headers=bo).json().get("role")
    out["ro_list"] = c.get("/api/tasks", headers=bo).status_code
    out["ro_create"] = c.post("/api/tasks", headers=bo, json={"title": "x"}).status_code
'''


@pytest.mark.parametrize("permissions,extra,signup_role,readonly", [
    (VARIANT_ROWS, {}, "member", "viewer"),
    (EMPTY_ROWS, {"permission_model": P02C_MODEL}, "staff", "readonly"),
    (EMPTY_ROWS, {}, "member", "viewer"),
], ids=["variant-rows", "empty-rows+p02c", "empty-rows-default"])
def test_registered_user_can_use_the_app(tmp_path, monkeypatch, permissions, extra, signup_role, readonly):
    ir = {"domain": "general", "app_name": "Tracker", "entities": ENTITIES, "business_rules": [],
          "permissions": permissions}
    result, app = build(tmp_path, monkeypatch, ir, **extra)
    assert result.success, result
    crud = (app / "src" / "routers" / "crud.py").read_text()
    assert crud.count("not in ['admin']") < crud.count("not in [")       # not every guard is admin-only
    out = run_in_app(app, f"READONLY = {readonly!r}\n" + _SCRIPT)
    assert out["register"] == 201 and out["role"] == signup_role      # sign-up ignores the requested role
    assert (out["list"], out["create"]) == (200, 201)
    assert out["delete"] == 403 and out["own_role"] == 403
    assert out["bad_role"] == 422 and out["assign"] == 200 and out["ro_role"] == readonly
    assert out["ro_list"] == 200 and out["ro_create"] == 403
