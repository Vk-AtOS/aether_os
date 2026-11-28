"""Shared fixture for the gateway hardening tests (test_refresh_rotation, test_scim_auth,
test_portal_auth, test_saml_relay_state, test_provider_test_endpoint, test_prune_artifacts).

Same approach as test_security_fixes.py: the real FastAPI app through TestClient, a
throwaway SQLite database, real registered users. Nothing in the gateway is mocked.
"""
from __future__ import annotations

import os
import sqlite3
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

_PASSWORD = "TestPass@123!"
_ENV = {
    "AETHER_SECRET_KEY": "test-secret-key-12345678901234567890",
    "MAX_LOGIN_ATTEMPTS_PER_IP": "1000",
    "MAX_REGISTRATIONS_PER_IP": "1000",
    "EMAIL_ENABLED": "false",
}


@pytest.fixture(scope="module")
def gw(tmp_path_factory):
    import aether_os.core.db as db_mod
    import aether_os.core.pipeline_state as ps_mod
    import aether_os.core.rate_limiter as rl_mod
    from aether_os.gateway.api import create_app
    from aether_os.gateway.auth import decode_access_token

    db_file = str(tmp_path_factory.mktemp("gw") / "gw.db")
    saved = {k: os.environ.get(k) for k in (*_ENV, "DATABASE_URL")}
    os.environ.update(_ENV, DATABASE_URL=f"sqlite+aiosqlite:///{db_file}")
    db_mod._engine = None
    db_mod._session_factory = None
    rl_mod._mem = rl_mod._MemoryStore()
    rl_mod._instance = None
    rl_mod._redis_available = False
    rl_mod._async_redis_client = None
    # The Redis client is cached per process but bound to the event loop that made it;
    # each TestClient has its own loop, so start this module with a fresh client.
    ps_mod._redis = None

    def sql(stmt, args=()):
        conn = sqlite3.connect(db_file)
        try:
            rows = conn.execute(stmt, args).fetchall()
            conn.commit()
            return rows
        finally:
            conn.close()

    # The password shield asks an outside breach service; tests make no network calls.
    safe = dict(new_callable=AsyncMock, return_value=(True, ""))
    with patch("aether_os.gateway.routers.auth_router.check_password_safety", **safe), \
         patch("aether_os.gateway.routers.auth_password_router.check_password_safety", **safe), \
         TestClient(create_app()) as client:

        def session_of(body, email):
            claims = decode_access_token(body["access_token"])
            return SimpleNamespace(
                email=email, token=body["access_token"], refresh=body["refresh_token"],
                org_id=claims["org_id"], org_slug=claims["org_slug"], user_id=claims["user_id"],
                claims=claims, auth={"Authorization": f"Bearer {body['access_token']}"},
            )

        def register(name):
            email = f"{name}_{uuid.uuid4().hex[:10]}@test.com".lower()      # the API stores e-mails lower case
            resp = client.post("/auth/register", json={
                "email": email, "password": _PASSWORD, "org_name": name,
                "terms_accepted": True, "dpa_accepted": True,
            })
            assert resp.status_code == 200, resp.text
            sql("UPDATE users SET email_verified = 1 WHERE email = ?", (email,))
            return session_of(resp.json(), email)

        def login(email, password=_PASSWORD):
            resp = client.post("/auth/login", json={"email": email, "password": password})
            assert resp.status_code == 200, resp.text
            return session_of(resp.json(), email)

        def user_with_role(role, org_id):
            """A real user moved into `org_id` with `role`, signed in after the change."""
            email = register("tmp").email
            sql("UPDATE users SET role = ?, org_id = ? WHERE email = ?", (role, org_id, email))
            return login(email)

        yield SimpleNamespace(client=client, app=client.app, sql=sql, password=_PASSWORD,
                              register=register, login=login, user_with_role=user_with_role)

    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    db_mod._engine = None
    db_mod._session_factory = None
    ps_mod._redis = None


@pytest.fixture(autouse=True)
def _platform_llm_budget_bypassed(request, monkeypatch):
    """Platform-owned LLM calls (no org) are charged to a budget row in the database. Most tests have no migrated
    database, so the check is bypassed unless a test opts in with @pytest.mark.platform_budget."""
    if request.node.get_closest_marker("platform_budget"):
        return
    from aether_os.core.llm import budget
    from aether_os.core.llm.plans import PLATFORM_ORG
    real = budget.TokenBudgetManager.check_budget

    async def check(self, org_id, plan, projected_cost_usd=0.0, cap_usd=None, token_cap=None):
        if org_id == PLATFORM_ORG:
            return True, "ok", "sonnet"
        return await real(self, org_id, plan, projected_cost_usd, cap_usd, token_cap)
    monkeypatch.setattr(budget.TokenBudgetManager, "check_budget", check)


@pytest.fixture(autouse=True)
def _model_admission_bypassed(request, monkeypatch):
    """POST /factory/start refuses a run when no model provider is usable (KAN-207). Test environments have no provider,
    so the check passes unless a test opts in with @pytest.mark.model_admission."""
    if request.node.get_closest_marker("model_admission"):
        return
    from aether_os.core import model_admission

    async def usable(org_id):
        return model_admission.ModelAdmission(usable=True, provider="test")
    monkeypatch.setattr(model_admission, "check_model_admission", usable)


@pytest.fixture(autouse=True)
def _llm_provider_health_isolated():
    """Each test starts with no provider marked dead or degraded.

    The router keeps provider health in process-global tables (circuit breakers with a 600 s TTL, AHM health
    scores). A test whose code reached an unreachable Ollama left it dead/degraded, and test_pipeline (which mocks
    Ollama) was then routed to Anthropic only and failed with a 401 in CI (PR #107: s07 now really runs the app
    checks, so more pipeline code reaches the router).
    """
    from aether_os.core import model_router_providers as mrp
    from aether_os.core.llm.ahm import default_ahm

    def _clear():
        mrp._DEAD_PROVIDERS.clear()
        mrp._DEAD_MODELS.clear()
        mrp._SERVER_FAILURES.clear()
        default_ahm._health.clear()
    _clear()
    yield
    _clear()


@pytest.fixture(autouse=True)
def _ollama_probe_bypassed(request, monkeypatch):
    """The router skips an Ollama chain entry that is not reachable or lacks the model (KAN-260). Tests that patch the
    Ollama call have no server, so the probe passes unless a test opts in with @pytest.mark.ollama_probe."""
    if request.node.get_closest_marker("ollama_probe"):
        return
    from aether_os.core import model_router

    async def available(model):
        return ""
    monkeypatch.setattr(model_router, "ollama_model_unavailable", available)


@pytest.fixture(autouse=True)
def _learned_validators_isolated(tmp_path, monkeypatch):
    """Repair learning records a learned validator whenever a repair helper runs (e.g. fix_crud_relative_imports).
    Every test writes that record under its tmp dir: a test run left relative_import_*.py in the source tree (KAN-281)."""
    from aether_os.core import repair_learning

    monkeypatch.setattr(repair_learning, "_VALIDATOR_STORE", tmp_path / "_learned_validators.json")
    monkeypatch.setattr(repair_learning, "_store_root", lambda: tmp_path)
