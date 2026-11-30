"""KAN-281 (3): requirement -> backend route -> frontend route -> test matrix; a must-have gap keeps the run from
"completed" and reaches the delivery council. Deterministic: no model, no running app (probe results are dicts)."""
import json

from aether_os.core.council.delivery_evidence import build_delivery_evidence
from aether_os.core.verify import requirement_coverage as rc
from aether_os.orchestrator.stage_gate import final_run_status
from aether_os.phases.base import TaskResult
from aether_os.stages.s07_healing import supervisor as s07

REQS = {"functional_requirements": [
    "Users can register and log in.",
    "Users can create tasks with a title.",
    "Users can delete projects they own.",
    "Task assignees receive email notifications.",
    "Users can filter tasks by status.",
], "non_functional_requirements": ["p95 under 200ms"]}
IR = {"entities": [{"name": "Task", "table": "tasks"}, {"name": "Project", "table": "projects"}],
      "business_rules": [{"name": "due_future", "error_message": "Due date cannot be in the past"}]}
BACKEND = ["POST /api/auth/login", "POST /api/auth/register", "GET /api/tasks", "POST /api/tasks",
           "GET /api/projects", "POST /api/projects"]                      # no DELETE /api/projects/{id}
FRONTEND = ["/", "/login", "/tasks"]                                        # no projects page
ENDPOINTS = {"authenticated": True, "checks": [{"path": "/api/tasks", "status": 200},
                                               {"path": "/api/projects", "status": 200}],
             "admin": {"checks": [{"path": "/api/tasks", "status": 200}],
                       "round_trips": [{"entity": "Task", "path": "/api/tasks", "ok": True, "id": 1},
                                       {"entity": "Project", "path": "/api/projects", "ok": True, "id": 2}]}}


def _rows(**kw):
    args = dict(requirements=REQS, ir=IR, raw_entities=[], backend=BACKEND, frontend=FRONTEND, endpoints=ENDPOINTS,
                e2e_status="passed")
    args.update(kw)
    m = rc.build_matrix(**args)
    return {r["id"]: r for r in m["rows"]}, m["summary"]


def test_each_requirement_is_matched_to_routes_pages_and_the_test_that_exercised_it():
    rows, summary = _rows()
    assert rows["FR-1"]["status"] == "covered" and "probe: sign-up + log-in returned a token" in rows["FR-1"]["tests"]
    assert rows["FR-2"]["status"] == "covered" and rows["FR-2"]["backend_routes"] == ["POST /tasks"]
    assert rows["FR-2"]["frontend_routes"] == ["/tasks"] and "created Task" in rows["FR-2"]["tests"][0]
    gaps = rows["FR-3"]["gaps"]
    assert rows["FR-3"]["status"] == "gap" and "no backend route to delete Project" in gaps
    assert "no frontend route for Project" in gaps and "ownership / role rule" in rows["FR-3"]["not_verifiable"]
    # never guessed: notifications and filter parameters are marked separately, not covered and not a gap
    assert rows["FR-4"]["status"] == rows["FR-5"]["status"] == "not_verifiable"
    assert rows["BUSINESS_RULES-1"]["status"] == "not_verifiable" and not rows["BUSINESS_RULES-1"]["must"]
    assert rows["IR-ENTITY-Project"]["status"] == "gap" and rows["IR-ENTITY-Task"]["status"] == "covered"
    assert [g.split(":")[0] for g in summary["must_have_gaps"]] == ["FR-3", "IR-ENTITY-Project"]


def test_an_action_with_a_route_but_no_test_is_a_gap():
    rows, _ = _rows(endpoints={"authenticated": True, "checks": [{"path": "/api/tasks", "status": 403}]})
    assert rows["FR-2"]["status"] == "gap" and "create Task was not exercised by any test" in rows["FR-2"]["gaps"]


def test_route_tables_come_from_the_openapi_or_the_frontend_router(tmp_path):
    assert rc.backend_routes({"/api/tasks": ["get", "post"], "/api/tasks/{id}": ["delete"]}, None) == [
        "DELETE /api/tasks/{id}", "GET /api/tasks", "POST /api/tasks"]
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "App.tsx").write_text(
        "const r = createRoute({ getParentRoute: () => root, path: '/teams', component: T })\n"
        "<Route path=\"/login\" element={<Login/>} />\n")
    assert rc.frontend_routes(str(tmp_path)) == ["/login", "/teams"]


def _heal_meta():
    endpoints = {**ENDPOINTS, "passed": True, "failures": []}
    tests = {"phases": {k: {"success": True, "issues": []} for k in
                        ("performance_testing", "accessibility_testing", "e2e_testing")},
             "e2e_results": {"passed": 3, "failed": 0}}
    return {"status": "all_tests_passing", "attempts": 1,
            "quality_probe": {"l1_passed": True, "live_tests": {"endpoints": endpoints, "tests": tests}}}


def test_s07_writes_the_matrix_and_a_must_have_gap_keeps_the_run_from_completed(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "backend_routes", lambda *a: BACKEND)
    monkeypatch.setattr(rc, "frontend_routes", lambda *a: FRONTEND)
    out = tmp_path / "s07_healing"
    out.mkdir()
    ctx = {"requirements": REQS, "domain_ir": IR}
    r = s07._finish(TaskResult(success=True, output_path=str(out), confidence=0.9, metadata=_heal_meta()), out, "run1", ctx)
    matrix = json.loads((tmp_path / "requirement_coverage.json").read_text())
    assert {row["id"] for row in matrix["rows"]} >= {"FR-1", "FR-3", "IR-ENTITY-Project"}
    assert r.metadata["healing_passed"] is True
    assert any(n.startswith("requirement gap: FR-3") for n in r.metadata["not_verified"])
    status, why = final_run_status({"s07_healing": {"status": "passed", "metadata": r.metadata}}, None)
    assert status == "needs_review" and "requirement gap" in why
    ev = json.loads(build_delivery_evidence({"s07_healing": {"status": "passed", "metadata": r.metadata}}))
    assert ev["requirement_coverage"]["must_have_gaps"][0].startswith("FR-3")
