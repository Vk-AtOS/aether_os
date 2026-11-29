"""KAN-263 / KAN-265: the app shape is decided upstream and survives every gate.

* p01 merged the model's answer only into EMPTY keys, so the gateway's domain="general" overrode the model; the
  landing flag was written as requires_landing_page (p05 read has_landing_page); build_types was never written.
* a marketing site has 0 entities: p02 invented CRUD "items", p02b invented a stub entity and its validator,
  the s01/s02 gates and p02b all refused it; s03 failed on the missing models/CRUD files.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aether_os.core.codegen import app_shape as shp
from aether_os.core.domain_ir import DomainIR
from aether_os.phases.base import TaskResult
from aether_os.phases.p01_intake_requirements import task_agent as p01
from aether_os.phases.p01_intake_requirements.shape_decision import merge_intake
from aether_os.phases.p02_architecture.helpers import build_static_site_architecture
from aether_os.phases.p02b_domain_ir.shape_policy import apply_shape_to_ir
from aether_os.phases.p02b_domain_ir.validator import validate_domain_ir


@pytest.mark.parametrize("raw,ents,shape", [
    ("A website for our bakery with the menu, opening hours and a contact form",
     [{"name": "MenuItem", "table": "menu_items"}, {"name": "ContactMessage", "table": "contact_messages"}],
     shp.CONTENT_SITE),
    ("A one-page marketing site for a design studio", [], shp.MARKETING_SITE),
    ("An AI agent that answers questions with tools", [], shp.AGENT_APP),
    ("An internal tool for our warehouse staff", [{"name": "Item", "table": "items"}], shp.INTERNAL_TOOL),
    ("A team task tracker where users sign up and manage projects", [{"name": "Task", "table": "tasks"}], shp.SAAS_APP),
])
def test_heuristic_shape_when_the_model_gives_none(raw, ents, shape):
    got, reason = shp.classify_app_shape(raw, None, ents)
    assert got == shape and "no model classification" in reason


def test_model_wins_explicit_wins_over_model_and_entities_correct_the_model():
    assert shp.classify_app_shape("x", "agent_app", [])[0] == shp.AGENT_APP
    assert shp.classify_app_shape("x", "agent_app", [], explicit_shape="saas_app")[0] == shp.SAAS_APP
    shape, reason = shp.classify_app_shape("x", "marketing_site", [{"name": "MenuItem", "table": "menu_items"}])
    assert shape == shp.CONTENT_SITE and "MenuItem" in reason


def test_default_policy_by_shape():
    ents = [{"name": "MenuItem", "table": "menu_items"}, {"name": "ContactMessage", "table": "contact_messages"},
            {"name": "Booking", "table": "bookings"}]
    pol = shp.default_access_policy(shp.CONTENT_SITE, ents)
    assert pol["MenuItem"] == {"read": "public", "create": ["admin"], "update": ["admin"], "delete": ["admin"]}
    assert pol["ContactMessage"]["create"] == "public" and pol["ContactMessage"]["read"] == ["admin"]
    assert pol["Booking"]["create"] == "public"
    assert shp.default_access_policy(shp.SAAS_APP, ents) == {}          # login-gated role model, unchanged


def test_model_domain_replaces_the_gateway_default_but_not_a_requester_value():
    data = {"domain": "general", "project_name": ""}
    merge_intake(data, {"domain": "restaurant", "project_name": "Crumbs", "app_shape": "marketing_site"})
    assert data["domain"] == "restaurant" and data["project_name"] == "Crumbs" and "app_shape" not in data
    data = {"domain": "healthcare"}
    merge_intake(data, {"domain": "restaurant"})
    assert data["domain"] == "healthcare"
    data = {"domain": "general", "explicit_fields": ["domain"]}
    merge_intake(data, {"domain": "restaurant"})
    assert data["domain"] == "general"


class _FakeLLM:
    def __init__(self, combined):
        self.combined = combined

    async def call_json(self, prompt, **kw):
        assert "app_shape" in prompt and "has_landing_page" in prompt and "requires_landing_page" not in prompt
        return self.combined

    async def call(self, prompt, **kw):
        return "YES"


def _run_p01(tmp_path, monkeypatch, combined, raw):
    monkeypatch.setattr("aether_os.core.llm.client.get_llm_client", lambda: _FakeLLM(combined))
    pi = SimpleNamespace(input_data={"raw_input": raw, "domain": "general", "autonomous_mode": True}, run_id="r")
    result = asyncio.run(p01.run(pi, [], tmp_path))
    return result, pi.input_data


def test_p01_writes_shape_landing_flag_build_types_and_drops_tenancy_for_a_public_site(tmp_path, monkeypatch):
    combined = {"intake": {"project_name": "Crumbs", "domain": "restaurant", "app_shape": "content_site_with_admin",
                           "has_landing_page": False},
                "contract": {"multi_tenancy": True, "tenant_isolation_model": "org_id_filter"},
                "requirements": {"entities": [{"name": "MenuItem", "table": "menu_items"},
                                              {"name": "ContactMessage", "table": "contact_messages"}],
                                 "user_personas": [{"name": "Customer", "type": "customer"}]}}
    result, data = _run_p01(tmp_path, monkeypatch, combined, "A website for my bakery with a menu and contact form")
    assert result.success
    assert data["domain"] == "restaurant"                     # the model's classification survives the gateway default
    assert data["app_shape"] == shp.CONTENT_SITE and "model classified" in data["app_shape_reason"]
    assert data[shp.LANDING_PAGE_KEY] is True and "requires_landing_page" not in data
    assert data["build_types"] == []
    assert data["project_contract"]["commercial_defaults"]["multi_tenancy"] is False
    assert data["tenant_isolation_model"] == "none"
    saved = json.loads((tmp_path / "requirements.json").read_text())
    assert saved["app_shape"] == shp.CONTENT_SITE and saved[shp.LANDING_PAGE_KEY] is True


def test_p01_agent_app_gets_the_agentic_build_type(tmp_path, monkeypatch):
    combined = {"intake": {"project_name": "Helper", "app_shape": "agent_app"}, "contract": {},
                "requirements": {"entities": []}}
    _, data = _run_p01(tmp_path, monkeypatch, combined, "An assistant that plans my week, with a kanban board")
    assert data["app_shape"] == shp.AGENT_APP and data["build_types"] == ["agentic_ai", "kanban"]


def test_zero_entities_pass_the_ir_validator_only_for_shapes_that_allow_them():
    assert validate_domain_ir({"entities": []}, app_shape="marketing_site").passed
    assert validate_domain_ir({"entities": []}, app_shape="agent_app").passed
    assert not validate_domain_ir({"entities": []}, app_shape="saas_app").passed
    one = {"entities": [{"name": "ContactMessage", "fields": [{"name": "id", "type": "integer"},
                                                              {"name": "message", "type": "text"}]}]}
    assert not any(e.startswith("D1") for e in validate_domain_ir(one, app_shape="content_site_with_admin").errors)


def test_p02_static_architecture_has_no_invented_crud():
    arch = build_static_site_architecture([], "general")
    assert arch["database_schema"] == [] and [e["path"] for e in arch["api_endpoints"]] == ["/health"]
    arch = build_static_site_architecture([{"table": "contact_messages", "fields": ["name", "message"]}])
    assert {"method": "POST", "path": "/contact_messages", "description": "Submit contact_messages", "auth": False} in arch["api_endpoints"]


def test_p02b_puts_shape_and_policy_into_the_ir_and_corrects_a_wrong_shape():
    ir = DomainIR(domain="restaurant", app_name="Crumbs")
    ir.entities = [shp_entity("MenuItem", "menu_items")]
    data = {"app_shape": "marketing_site"}
    apply_shape_to_ir(ir, data, "bakery website")
    assert ir.app_shape == data["app_shape"] == shp.CONTENT_SITE and "corrected" in data["app_shape_reason"]
    assert ir.access_policy["MenuItem"]["read"] == "public" and data[shp.LANDING_PAGE_KEY] is True
    assert DomainIR._from_dict(json.loads(ir.to_json())).access_policy == ir.access_policy


def shp_entity(name, table):
    from aether_os.core.domain_ir import IREntity, IRField
    return IREntity(name, table, [IRField("name", "string")])


def test_stage_gates_accept_a_zero_entity_marketing_site(tmp_path):
    from aether_os.stages.s01_intake.supervisor import IntakeStageSupervisor
    from aether_os.stages.s02_architecture.supervisor import ArchitectureStageSupervisor  # noqa: F401
    ok = TaskResult(output_path="x", confidence=0.9, success=True)
    data = {"app_shape": "marketing_site", "entities": [], "project_contract": {"a": 1}}
    gate = asyncio.run(IntakeStageSupervisor.validate_gate(object.__new__(IntakeStageSupervisor), ok,
                                                           SimpleNamespace(input_data=data)))
    assert gate.passed
    data["app_shape"] = "saas_app"
    assert not asyncio.run(IntakeStageSupervisor.validate_gate(object.__new__(IntakeStageSupervisor), ok,
                                                               SimpleNamespace(input_data=data))).passed
    ir = tmp_path / "domain_ir.json"
    ir.write_text(json.dumps({"entities": [], "app_shape": "marketing_site"}))
    s02 = object.__new__(ArchitectureStageSupervisor)
    gate = asyncio.run(ArchitectureStageSupervisor.validate_gate(s02, ok, SimpleNamespace(input_data={"domain_ir_path": str(ir)})))
    assert gate.passed


def test_s03_reports_skipped_for_a_marketing_site_backend(tmp_path, monkeypatch):
    from aether_os.phases.p04a_backend_codegen.health_only import write_health_only_backend
    from aether_os.stages.s03_backend import supervisor as s03

    async def fake_p04(phase_input, memory_ctx, out):
        meta = write_health_only_backend(out / "backend_codegen", "Studio")
        phase_input.input_data.update(meta, backend_output_path=str(out / "backend_codegen"))
        return TaskResult(output_path=str(out), confidence=0.85, success=True, metadata={})

    monkeypatch.setattr("aether_os.phases.p04_backend.task_agent.run", fake_p04)

    async def boom(*a, **k):
        raise AssertionError("p04b must not run for a health-only backend")
    sup = object.__new__(s03.BackendStageSupervisor)
    monkeypatch.setattr(sup, "_run_p04b_business_logic", boom, raising=False)
    monkeypatch.setattr("aether_os.core.projects.get_project_manager",
                        lambda: SimpleNamespace(get_output_dir=lambda pid, name: Path(tmp_path) / name))
    pi = SimpleNamespace(input_data={"app_shape": "marketing_site"}, project_id="p")
    result = asyncio.run(sup.run_task(pi, []))
    assert result.success and result.issues == ["skipped: no backend needed for marketing_site"]
    gate = asyncio.run(sup.validate_gate(result, pi))
    assert gate.passed and gate.issues == ["skipped: no backend needed for marketing_site"]


def test_the_model_cannot_set_the_access_policy_or_explicit_fields():
    data = {"domain": "general"}
    merge_intake(data, {"access_policy": {"Task": {"read": "public"}}, "explicit_fields": ["domain"], "domain": "x"})
    assert "access_policy" not in data and "explicit_fields" not in data and data["domain"] == "x"


def test_requester_policy_only_and_validated():
    ir = DomainIR(domain="restaurant", app_name="Crumbs")
    ir.entities = [shp_entity("MenuItem", "menu_items"), shp_entity("UserCredential", "user_credentials")]
    data = {"app_shape": "content_site_with_admin", "access_policy": {"MenuItem": {"create": "public"}}}
    apply_shape_to_ir(ir, data, "bakery website")                      # not in explicit_fields: ignored
    assert ir.access_policy["MenuItem"]["create"] == ["admin"] and "UserCredential" not in ir.access_policy
    data = {"app_shape": "content_site_with_admin", "explicit_fields": ["access_policy"],
            "access_policy": {"MenuItem": {"create": "authenticated"}, "UserCredential": {"read": "public"},
                              "Ghost": {"read": "public"}, "menuitem": {"fly": "public"}}}
    apply_shape_to_ir(ir, data, "bakery website")
    assert ir.access_policy["MenuItem"]["create"] == "authenticated"     # the requester's own entry
    assert "UserCredential" not in ir.access_policy                      # never public: credentials
    assert len(data["access_policy_problems"]) == 3
    saas = DomainIR(domain="saas", app_name="T")
    saas.entities = [shp_entity("Task", "tasks")]
    data = {"app_shape": "saas_app", "explicit_fields": ["access_policy"], "access_policy": {"Task": {"read": "public"}}}
    apply_shape_to_ir(saas, data, "a team task tracker")
    assert saas.access_policy == {} and "saas_app" in data["access_policy_problems"][0]


def test_model_public_shape_never_switches_off_tenancy_when_the_request_has_accounts(tmp_path, monkeypatch):
    combined = {"intake": {"project_name": "Shop", "app_shape": "content_site_with_admin"},
                "contract": {"multi_tenancy": True}, "requirements": {"entities": [{"name": "Product", "table": "products"}]}}
    _, data = _run_p01(tmp_path, monkeypatch, combined, "A website where each customer has accounts per company")
    assert data["project_contract"]["commercial_defaults"]["multi_tenancy"] is True
    assert data["app_shape"] == shp.SAAS_APP and "conflicts" in data["app_shape_reason"]
    assert any(d.get("key") == "app_shape_conflict" for d in data.get("decisions", []))


def test_requester_chosen_public_shape_switches_off_tenancy(tmp_path, monkeypatch):
    combined = {"intake": {"project_name": "Shop"}, "contract": {"multi_tenancy": True},
                "requirements": {"entities": [{"name": "Product", "table": "products"}]}}
    monkeypatch.setattr("aether_os.core.llm.client.get_llm_client", lambda: _FakeLLM(combined))
    pi = SimpleNamespace(input_data={"raw_input": "A website with accounts per company", "domain": "general",
                                     "autonomous_mode": True, "app_shape": "content_site_with_admin",
                                     "explicit_fields": ["app_shape"]}, run_id="r")
    asyncio.run(p01.run(pi, [], tmp_path))
    assert pi.input_data["app_shape"] == shp.CONTENT_SITE
    assert pi.input_data["project_contract"]["commercial_defaults"]["multi_tenancy"] is False
