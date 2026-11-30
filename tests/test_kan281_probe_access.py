"""KAN-281 (2): the s07 endpoint probe fails an app a signed-up user cannot use.

Run a39aae26: the probe logged in (authenticated=true), GET /api/teams, /api/members and /api/tasks all answered 403,
and the probe reported `failures: []` because only a 5xx or 404 counted. The app here is a fake sender with an
in-memory store and an OpenAPI document; Task requires team_id, so the admin round trip must create a Team first.
"""
import asyncio

from aether_os.stages.s07_healing import probe_access as pa
from aether_os.stages.s07_healing import run_verdict as rv

ADMIN = {"email": "admin@example.com", "password": "x" * 16}
ENTITIES = [
    {"name": "Task", "table": "tasks", "fields": [{"name": "id", "type": "string", "nullable": False, "default": "u"},
                                                  {"name": "title", "type": "string", "nullable": False},
                                                  {"name": "team_id", "type": "string", "nullable": False,
                                                   "ref_entity": "Team"}]},
    {"name": "Team", "table": "teams", "fields": [{"name": "name", "type": "string", "nullable": False}]},
]


def _schema(props, required):
    return {"type": "object", "properties": {k: {"type": "string"} for k in props}, "required": required}


OPENAPI = {"paths": {
    "/api/teams": {"get": {}, "post": {"requestBody": {"content": {"application/json": {
        "schema": {"$ref": "#/components/schemas/TeamCreate"}}}}}},
    "/api/teams/{item_id}": {"get": {}, "patch": {"requestBody": {"content": {"application/json": {
        "schema": _schema(["name"], [])}}}}, "delete": {}},
    "/api/tasks": {"get": {}, "post": {"requestBody": {"content": {"application/json": {
        "schema": _schema(["title", "team_id"], ["title", "team_id"])}}}}},
    "/api/tasks/{item_id}": {"get": {}, "patch": {}, "delete": {}},
}, "components": {"schemas": {"TeamCreate": _schema(["name"], ["name"])}}}


class FakeApp:
    """user_list: status a signed-up user gets on a list; public: path -> status without a token."""

    def __init__(self, user_list=200, admin_ok=True, openapi=True, public=None, anon_list=401, user_write=403):
        self.user_list, self.admin_ok, self.openapi, self.public = user_list, admin_ok, openapi, public or {}
        self.anon_list, self.user_write = anon_list, user_write
        self.rows = {"teams": {}, "tasks": {}}
        self.calls = []

    async def send(self, method, url, body, headers):
        path = url.split("http://app", 1)[1]
        auth = (headers or {}).get("Authorization", "")
        self.calls.append((method, path, auth))
        if path == "/health":
            return 200, {"status": "ok"}
        if path == "/openapi.json":
            return (200, OPENAPI) if self.openapi else (404, None)
        if path == "/api/auth/register":
            return 201, {}
        if path == "/api/auth/login":
            if body["email"] == ADMIN["email"]:
                return (200, {"access_token": "admin-tok"}) if self.admin_ok and body["password"] == ADMIN["password"] \
                    else (401, {})
            return 200, {"access_token": "user-tok"}
        if path in self.public:
            return (self.public[path], []) if not auth else (200, [])
        parts = path.strip("/").split("/")          # api, table[, id]
        table = parts[1]
        if not auth:
            return self.anon_list, {}
        if auth == "Bearer user-tok":
            return (self.user_list, []) if method == "GET" else (self.user_write, {})
        store = self.rows[table]
        if method == "POST":
            if table == "tasks" and body.get("team_id") not in self.rows["teams"]:
                return 422, {"detail": "team_id must reference a team"}
            rid = f"{table}-{len(store) + 1}"
            store[rid] = {**body, "id": rid}
            return 201, store[rid]
        if len(parts) == 3:
            if method == "DELETE":
                store.pop(parts[2], None)
                return 204, None
            if method == "PATCH":
                store[parts[2]].update(body or {})
            return (200, store[parts[2]]) if parts[2] in store else (404, {})
        return 200, list(store.values())


def _probe(app, **kw):
    kw.setdefault("admin", ADMIN)
    return asyncio.run(rv.probe_endpoints("http://app", ENTITIES, app.send, "pw", **kw))


def test_a_working_app_passes_and_the_admin_round_trips_parents_first():
    app = FakeApp()
    out = _probe(app)
    assert out["passed"], out["failures"]
    trips = {r["entity"]: r for r in out["admin"]["round_trips"]}
    assert trips["Team"]["ok"] and trips["Task"]["ok"] and trips["Task"]["body_from"] == "openapi"
    assert trips["Team"]["update_status"] == 200 and trips["Team"]["delete_status"] == 204
    assert [c for c in app.calls if c[0] == "POST" and "/auth/" not in c[1]] == [
        ("POST", "/api/teams", "Bearer admin-tok"), ("POST", "/api/tasks", "Bearer admin-tok")]


def _expect(read="allowed", create="denied", update="denied", delete="denied", **extra):
    acc = {"read": read, "create": create, "update": update, "delete": delete}
    return {"signup_role": "reader", "signup_open": True, "source": "test",
            "entities": {"Task": dict(acc), "Team": dict(acc)}, **extra}


def test_403_on_every_list_for_a_role_the_model_lets_read_fails_run_a39aae26():
    out = _probe(FakeApp(user_list=403), expect=_expect())
    assert not out["passed"] and out["authenticated"]
    assert sum("returned 403 to reader; the permission model says it may read" in f for f in out["failures"]) == 2


def test_401_with_a_fresh_token_fails():
    out = _probe(FakeApp(user_list=401))
    assert not out["passed"] and "does not accept its own token" in out["failures"][0]


def test_a_read_only_sign_up_role_reads_2xx_and_its_writes_answer_403():
    out = _probe(FakeApp(), expect=_expect())
    assert out["passed"], out["failures"]
    writes = {(w["method"], w["path"].split("/")[2]): w["status"] for w in out["admin"]["user_writes"]}
    assert writes[("POST", "tasks")] == writes[("PATCH", "tasks")] == writes[("DELETE", "tasks")] == 403
    # a write the model forbids that the app lets through is a failure (a broken guard)
    out = _probe(FakeApp(user_write=200), expect=_expect())
    assert not out["passed"] and any("the permission model says 403" in f for f in out["failures"])
    # a create the model allows must work for that role
    out = _probe(FakeApp(user_write=403), expect=_expect(create="allowed"))
    assert any("POST /api/teams as the signed-up user returned 403, the permission model says 2xx" in f
               for f in out["failures"])


def test_a_read_the_model_denies_must_answer_403():
    assert _probe(FakeApp(user_list=403), expect=_expect(read="denied"))["passed"]
    out = _probe(FakeApp(user_list=200), expect=_expect(read="denied"))
    assert not out["passed"] and "may not read" in out["failures"][0]


def test_public_reads_and_forms_work_without_a_token_and_no_sign_up_on_a_public_site():
    app = FakeApp(public={"/api/teams": 200, "/api/tasks": 401})
    out = _probe(app, expect=_expect(read="public", create="public", signup_open=False))
    assert not out["authenticated"] and {p["path"]: p["status"] for p in out["public"]} == {
        "/api/teams": 200, "/api/tasks": 401}
    assert any("public route GET /api/tasks returned 401" in f for f in out["failures"])
    assert not any(c[1] == "/api/auth/register" for c in app.calls)


def test_public_routes_must_answer_200_without_a_token():
    out = _probe(FakeApp(public={"/catalog": 401}), public_routes=["GET /catalog/*", "POST /api/contact"])
    assert out["public"] == [{"path": "/catalog", "status": 401}]
    assert any("public route GET /catalog returned 401" in f for f in out["failures"])
    out = _probe(FakeApp(public={"/catalog": 200}), public_routes=["GET /catalog/*"])
    assert out["passed"], out["failures"]


def test_public_route_matching_a_spec_list_is_probed_where_the_backend_mounts_it():
    assert pa.public_get_paths([["GET", "/tasks"], ["POST", "/api/contact"]], ["/api/tasks"]) == ["/api/tasks"]
    assert pa.public_get_paths(["/tasks/*", "GET /api/teams", "POST /x", "/items/{id}"],
                               ["/api/tasks", "/api/teams"]) == ["/api/tasks", "/api/teams"]


def test_the_admin_must_log_in_read_every_list_and_round_trip():
    out = _probe(FakeApp(), admin=None)
    assert not out["passed"] and "ADMIN_EMAIL" in out["failures"][0]
    out = _probe(FakeApp(admin_ok=False))
    assert not out["passed"] and "admin login answered 401" in out["failures"][0]


def test_without_openapi_the_round_trip_body_comes_from_the_ir_fields():
    out = _probe(FakeApp(openapi=False))
    assert out["passed"], out["failures"]
    assert {r["body_from"] for r in out["admin"]["round_trips"]} == {"ir_fields"}


def test_a_failed_create_fails_the_probe():
    entities = [ENTITIES[0]]                      # Task without Team: the required team_id cannot be filled
    out = asyncio.run(rv.probe_endpoints("http://app", entities, FakeApp().send, "pw", admin=ADMIN))
    assert not out["passed"] and any("round trip Task: create" in f and "422" in f for f in out["failures"])
