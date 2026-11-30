"""KAN-281 x KAN-279/263: the s07 probe's expectations and the generated app's guards come from one source.

Each app is generated with PR #122's real generator path (p04a task_agent, the build helper of the role tests) and
then probed in-process (FastAPI TestClient as the probe's HTTP sender) with the expectations
stages/s07_healing/expected_access.derive() takes from the same spec. A correct app must PASS the probe: if the
probe's rules drifted from core/codegen/permissions.py or the app shape's access policy, a read-only sign-up role
would be expected to write (or the reverse) and these tests fail.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import aether_os

from aether_os.tests.test_app_shapes_backend import BAKERY
from aether_os.tests.test_p04a_agent_and_enum_backends import build, run_in_app
from aether_os.tests.test_roles_reachable import ENTITIES, P02C_MODEL, VARIANT_ROWS

_SCRIPT = r'''
import asyncio
from aether_os.stages.s07_healing.expected_access import derive
from aether_os.stages.s07_healing.run_verdict import probe_endpoints
CTX, IR = json.loads(CTX_JSON), json.loads(IR_JSON)
ents = [{"name": e["name"], "table": e["table"], "fields": e.get("fields", [])} for e in IR["entities"]]
with TestClient(main.app, raise_server_exceptions=False) as c:
    async def send(method, url, body, headers):
        r = c.request(method, url.replace("http://app", ""), json=body, headers=headers or {})
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None
    expect = derive(CTX, IR, ents)
    res = asyncio.run(probe_endpoints("http://app", ents, send, "Probe-pass-9z!xq",
                                      admin={"email": "admin@example.com", "password": os.environ["ADMIN_PASSWORD"]},
                                      expect=expect))
    out.update({"expect": expect, "probe": res})
'''


def _probe(tmp_path, monkeypatch, ir, **extra):
    result, app = build(tmp_path, monkeypatch, ir, **extra)
    assert result.success, result
    ctx = {"permission_model": extra.get("permission_model"), "role_model": result.metadata["role_model"],
           "public_routes": result.metadata.get("public_routes")}
    script = f"CTX_JSON = {json.dumps(json.dumps(ctx))}\nIR_JSON = {json.dumps(json.dumps(ir))}\n" + _SCRIPT
    # the app runs in a subprocess from its own dir: it needs the platform package to import the probe
    return run_in_app(app, script, PYTHONPATH=str(Path(aether_os.__file__).resolve().parents[1]))


@pytest.mark.parametrize("permissions,extra,signup_role", [
    (VARIANT_ROWS, {}, "viewer"),
    ([], {"permission_model": P02C_MODEL}, "readonly"),
    ([], {}, "viewer"),
], ids=["variant-rows", "p02c-model", "default-model"])
def test_probe_passes_a_generated_saas_app_and_checks_the_read_only_sign_up_role(tmp_path, monkeypatch, permissions,
                                                                                 extra, signup_role):
    ir = {"domain": "general", "app_name": "Tracker", "entities": ENTITIES, "business_rules": [],
          "permissions": permissions}
    out = _probe(tmp_path, monkeypatch, ir, **extra)
    probe, expect = out["probe"], out["expect"]
    assert expect["signup_role"] == signup_role and probe["signup_role"] == signup_role
    assert probe["passed"], probe["failures"]
    assert probe["authenticated"] and all(r["ok"] for r in probe["admin"]["round_trips"])
    reads = {c["path"]: (c["status"], c["want"]) for c in probe["checks"] if c["path"].startswith("/api/")}
    for name, table in (("Project", "projects"), ("Task", "tasks")):
        want = expect["entities"][name]["read"]
        assert reads[f"/api/{table}"][1] == want and (reads[f"/api/{table}"][0] == 200) == (want != "denied")
    denied = [w for w in probe["admin"]["user_writes"] if w["want"] == "403"]
    assert denied and all(w["status"] == 403 for w in denied)          # the read-only role really cannot write


def test_probe_passes_a_generated_content_site_with_public_reads_and_forms(tmp_path, monkeypatch):
    out = _probe(tmp_path, monkeypatch, BAKERY)
    probe, expect = out["probe"], out["expect"]
    assert expect["shape"] == "content_site_with_admin" and expect["signup_open"] is False
    assert expect["entities"]["MenuItem"]["read"] == "public" and expect["entities"]["ContactMessage"]["create"] == "public"
    assert probe["passed"], probe["failures"]
    assert {p["path"]: p["status"] for p in probe["public"]}["/api/menu_items"] == 200
    form = [w for w in probe["admin"]["user_writes"] if w["as"].startswith("a visitor")]
    assert form and all(200 <= w["status"] < 300 for w in form)
