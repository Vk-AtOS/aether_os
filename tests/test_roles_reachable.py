"""KAN-279: a generated app is usable by its non-admin users.

Prod run a39aae26: the model wrote six permission rows with other key names, p02b saved six EMPTY rows, p04a
denied by default and all 15 guards of the tracker said `not in ['admin']`: a registered user got 403 everywhere.
Each tracker below is generated with the real generators and called with TestClient: sign-up gets the least
privileged role (never a role with delete rights, never one it asks for), the admin assigns roles from the app's
model only, the assigned user lists and creates tasks but cannot delete them or change their own role, and a
read-only user cannot create. Permissions that are specified but unusable fail the phase instead of guessing.
"""
from __future__ import annotations

import pytest

from aether_os.core.codegen.permissions import UnusablePermissions, normalise_permissions, role_model
from aether_os.core.errors import PipelineBlockedError
from aether_os.tests.test_p04a_agent_and_enum_backends import build, run_in_app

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


def test_deny_rows_and_negations_are_never_grants_and_a_role_string_is_one_role():
    rows, dropped = normalise_permissions([
        {"role": "Staff", "entity": "Task", "actions": "read, not delete"},
        {"role": "Staff", "entity": "Task", "actions": ["delete"], "effect": "deny"},
        {"role": "Staff", "entity": "Task", "actions": ["delete"], "allowed": False},
        {"role": "Staff", "entity": "Task", "actions": "read only"},          # no split on whitespace
        {"role": "Store Manager", "entity": "Task", "actions": "read|create"},
    ], ENTITIES)
    assert rows == [{"role": "store manager", "entity": "Task", "actions": ["read", "create"]}]
    assert len(dropped) == 4 and sum("deny" in d for d in dropped) == 3


def test_empty_rows_use_the_p02c_model_and_unusable_permissions_fail():
    m = role_model(EMPTY_ROWS, P02C_MODEL, ENTITIES)
    assert m["source"] == "permission_model" and m["grants"]["Task"]["read"] != ["admin"]
    assert "staff" in m["grants"]["Task"]["create"] and "manager" in m["roles"]
    with pytest.raises(UnusablePermissions, match="no role"):
        role_model(EMPTY_ROWS, None, ENTITIES)                       # specified but unusable: never a guess
    assert role_model([], None, ENTITIES)["source"] == "default"     # nothing specified: the D1 default


def test_sign_up_role_is_never_privileged():
    # superadmin gets nothing from its name; only admin (the platform's bootstrap role) has full access
    m = role_model([], P02C_MODEL, ENTITIES)
    assert "superadmin" in m["grants"]["Task"]["delete"]          # from its explicit '*' grant
    m = role_model([{"role": "SuperAdmin", "entity": "Task", "actions": ["read"]},
                    {"role": "Editor", "entity": "Task", "actions": "crud"}], None, ENTITIES)
    assert m["grants"]["Task"]["delete"] == ["admin", "editor"] and m["grants"]["Project"]["read"] == ["admin"]
    assert m["grants"]["Task"]["read"] == ["admin", "editor", "reader", "superadmin"]   # (c) reads what a plain role reads
    assert m["default_role"] == "reader" and m["grants"]["Task"]["create"] == ["admin", "editor"]   # (c) read-only
    m = role_model([{"role": "Owner", "entity": "Task", "actions": ["read"]},
                    {"role": "Clerk", "entity": "Task", "actions": ["read", "create"]},
                    {"role": "Reader", "entity": "Task", "actions": ["read"]}], None, ENTITIES)
    assert m["default_role"] == "reader"                          # (b) subset of every other plain role, no delete
    declared = {"default_role": "Clerk", "permissions": {"Clerk": {"Task": ["read", "create"]}, "Boss": {"Task": "crud"}}}
    assert role_model([], declared, ENTITIES)["default_role"] == "clerk"          # (a) declared by the spec
    declared["default_role"] = "Boss"                                             # a declared role with delete: refused
    assert role_model([], declared, ENTITIES)["default_role"] != "boss"
    for perms, pm in ((VARIANT_ROWS, None), ([], P02C_MODEL), ([], None)):
        m = role_model(perms, pm, ENTITIES)
        assert all(m["default_role"] not in g["delete"] for g in m["grants"].values())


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
    out["signup_list"] = c.get("/api/tasks", headers=bo).status_code
    out["signup_delete"] = c.delete("/api/tasks/1", headers=bo).status_code
    out["make_worker"] = c.patch("/api/users/" + str(me["id"]), headers=admin, json={"role": WORKER}).status_code
    bo = {"Authorization": "Bearer " + c.post("/api/auth/login", json={"email": "bo@example.com", "password": pw}).json()["access_token"]}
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


@pytest.mark.parametrize("permissions,extra,signup_role,worker,readonly", [
    (VARIANT_ROWS, {}, "viewer", "member", "viewer"),
    (EMPTY_ROWS, {"permission_model": P02C_MODEL}, "readonly", "staff", "readonly"),
    ([], {}, "viewer", "member", "viewer"),
], ids=["variant-rows", "empty-rows+p02c", "no-permissions-default"])
def test_registered_user_can_use_the_app(tmp_path, monkeypatch, permissions, extra, signup_role, worker, readonly):
    ir = {"domain": "general", "app_name": "Tracker", "entities": ENTITIES, "business_rules": [],
          "permissions": permissions}
    result, app = build(tmp_path, monkeypatch, ir, **extra)
    assert result.success, result
    crud = (app / "src" / "routers" / "crud.py").read_text()
    assert crud.count("not in ['admin']") < crud.count("not in [")       # not every guard is admin-only
    out = run_in_app(app, f"READONLY, WORKER = {readonly!r}, {worker!r}\n" + _SCRIPT)
    assert out["register"] == 201 and out["role"] == signup_role      # sign-up ignores the requested role
    assert out["signup_list"] == 200 and out["signup_delete"] == 403 and out["make_worker"] == 200
    assert (out["list"], out["create"]) == (200, 201)
    assert out["delete"] == 403 and out["own_role"] == 403
    assert out["bad_role"] == 422 and out["assign"] == 200 and out["ro_role"] == readonly
    assert out["ro_list"] == 200 and out["ro_create"] == 403


def test_unusable_permissions_fail_the_phase(tmp_path, monkeypatch):
    ir = {"domain": "general", "app_name": "Tracker", "entities": ENTITIES, "business_rules": [],
          "permissions": EMPTY_ROWS}
    with pytest.raises(PipelineBlockedError, match="none is usable"):
        build(tmp_path, monkeypatch, ir)
