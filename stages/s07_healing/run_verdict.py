"""Stage 7 verdict: did the generated app actually start and answer HTTP (KAN-247).

A run used to reach "completed" without the app ever starting: a static quality score >= 80 made s07 skip the app
start, record healing_passed=True and pass its gate unconditionally. These rules decide s07 from what happened to the
running app instead, and are pure (the HTTP sender is injected) so tests can drive them without the docker sandbox:

  * the app started: the probe's L1 (/health 200) passed;
  * every spec list (GET /api/<table>) answered the signed-up user as the app's permission model says (2xx where its
    role may read, 403 where not; expected_access.derive), public routes answered without a token, the signed-up
    user's writes got 2xx/403 as the model says, and the bootstrap admin read every list and round-tripped one row
    per entity (KAN-281: run a39aae26 passed with 403 on every list);
  * the healing loop did not end exhausted (unit tests still failing);
  * the e2e tests, when they ran, passed (a phase that raised counts as failed, with the exception as reason);
  * the other live tests that s06 defers here (performance, accessibility) ran and passed. One that did not run or
    failed does not block the gate, but is listed under "not_verified" so the run is never reported as fully passed.
"""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

from aether_os.core.codegen.entities import normalise_entities
from aether_os.stages.s07_healing import probe_access as access
from aether_os.stages.s07_healing.expected_access import ALLOWED, DENIED, PUBLIC

logger = logging.getLogger(__name__)

# send(method, url, json_body, headers) -> (status code, parsed JSON body or None); raises when nothing answers.
Sender = Callable[[str, str, Optional[Any], Optional[Dict[str, str]]], Awaitable[Tuple[int, Any]]]

# The s06 layers that need the running app, and the key their metadata has in the consolidated live-test dict.
LIVE_LAYERS = {
    "performance_testing": "perf_results",
    "accessibility_testing": "a11y_results",
    "e2e_testing": "e2e_results",
}

_PROBE_EMAIL = "s07-probe@example.com"


_MAX_REDIRECTS = 3


def _same_origin(a: str, b: str) -> bool:
    ua, ub = urlsplit(a), urlsplit(b)
    return (ua.scheme, ua.hostname, ua.port) == (ub.scheme, ub.hostname, ub.port)


async def httpx_sender(method: str, url: str, body: Optional[Any] = None,
                       headers: Optional[Dict[str, str]] = None, transport: Any = None) -> Tuple[int, Any]:
    """The real sender: one HTTP request with httpx.

    Redirects are followed by hand and only to the probed app itself (same scheme, host and port), for the
    /api/x -> /api/x/ 307 the backend sends. The app is generated code: httpx's follow_redirects would let it send
    the platform's probe (with its bearer token) to any host, e.g. a cloud metadata address. Any other redirect is
    returned as the 3xx response.
    """
    import httpx

    async with httpx.AsyncClient(timeout=10.0, follow_redirects=False, transport=transport) as client:
        resp = await client.request(method, url, json=body, headers=headers or {})
        for _ in range(_MAX_REDIRECTS):
            location = resp.headers.get("location")
            if not (resp.is_redirect and location):
                break
            target = urljoin(str(resp.request.url), location)
            if not _same_origin(target, url):
                logger.warning("[s07] probe not following a redirect off the app: %s -> %s", url, target)
                break
            resp = await client.request(method, target, json=body, headers=headers or {})
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, None


async def _login_token(base_url: str, send: Sender, password: str) -> str:
    """Register + log in a throw-away account so the list probes reach the handlers, not just the auth guard."""
    creds = {"email": _PROBE_EMAIL, "password": password, "name": "Probe"}
    try:
        await send("POST", f"{base_url}/api/auth/register", creds, None)
        status, body = await send("POST", f"{base_url}/api/auth/login",
                                  {"email": _PROBE_EMAIL, "password": password}, None)
    except Exception as exc:
        logger.warning("[s07] probe login failed: %s", exc)
        return ""
    if status == 200 and isinstance(body, dict):
        return str(body.get("access_token") or body.get("token") or "")
    return ""


async def probe_endpoints(base_url: str, raw_entities: Any, send: Sender, password: str, *,
                          admin: Optional[Dict[str, str]] = None, public_routes: Any = None,
                          expect: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """GET /health and every spec'd list endpoint on the running app; passed only if each one answered properly.

    `expect` is stages/s07_healing/expected_access.derive(): what the app's permission model lets the signed-up user
    and a visitor do. Without it every list is expected readable by a signed-up user and no write is checked.
    """
    checks: List[Dict[str, Any]] = []
    failures: List[str] = []
    expect = expect or {}
    per_entity = expect.get("entities") or {}
    role = expect.get("signup_role") or "the sign-up role"

    async def _get(path: str, headers: Optional[Dict[str, str]]) -> Optional[int]:
        try:
            status, _ = await send("GET", f"{base_url}{path}", None, headers)
            return status
        except Exception as exc:
            failures.append(f"GET {path}: no answer ({exc})")
            checks.append({"path": path, "status": None})
            return None

    health = await _get("/health", None)
    if health is not None:
        checks.append({"path": "/health", "status": health})
        if health != 200:
            failures.append(f"GET /health returned {health}")

    signup_open = expect.get("signup_open", True)
    token = await _login_token(base_url, send, password) if signup_open else ""
    headers = {"Authorization": f"Bearer {token}"} if token else None
    entities = [e for e in normalise_entities(raw_entities, drop_auth_user=True) if e.get("table")]
    paths = [f"/api/{e['table']}" for e in entities]
    for entity, path in zip(entities, paths):
        want = (per_entity.get(entity["name"]) or {}).get("read", ALLOWED)
        if not signup_open:
            continue        # a public site has no self sign-up: its reads are checked as a visitor below
        status = await _get(path, headers)
        if status is None:
            continue
        checks.append({"path": path, "status": status, "want": want})
        if status >= 500 or status == 404:
            failures.append(f"GET {path} returned {status}")
        elif not token:
            if status in (401, 403):
                failures.append(f"GET {path} returned {status}: the probe could not sign up and log in a user")
        elif status == 401:
            failures.append(f"GET {path} returned 401 with a fresh login token: the app does not accept its own token")
        elif want == DENIED:
            if status != 403:
                failures.append(f"GET {path} returned {status} to {role}; the permission model says it may not read "
                                f"{entity['name']} (403)")
        elif not 200 <= status < 300:
            failures.append(f"GET {path} returned {status} to {role}; the permission model says it may read "
                            f"{entity['name']}")

    public: List[Dict[str, Any]] = []
    public_paths = [p for e, p in zip(entities, paths) if (per_entity.get(e["name"]) or {}).get("read") == PUBLIC]
    for path in public_paths + [p for p in access.public_get_paths(public_routes, paths) if p not in public_paths]:
        status = await _get(path, None)
        public.append({"path": path, "status": status})
        if status is not None and not 200 <= status < 300:
            failures.append(f"public route GET {path} returned {status} without a token (the spec makes it public)")

    admin_probe = await access.probe_admin(base_url, send, admin, entities, token, per_entity)
    failures += admin_probe["failures"]
    return {"passed": not failures, "checks": checks, "failures": failures, "authenticated": bool(token),
            "signup_role": expect.get("signup_role"), "access_source": expect.get("source"),
            "spec_paths": paths, "public": public, "admin": admin_probe}


def live_layer_status(consolidated: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """{layer: "passed" | "failed: why" | "not run: why"} for the three live test layers."""
    consolidated = consolidated or {}
    if consolidated.get("skipped"):
        why = consolidated.get("reason") or "skipped"
        return {key: f"not run: {why}" for key in LIVE_LAYERS}
    # A layer listed here RAISED (s06's consolidation calls these "skipped_phases"; s07 also writes them as
    # "errored_phases"): it is failed with the exception as the reason. Read as "not run", the e2e phase crashing on
    # every run (KAN-281, run a39aae26) looked like a test nobody needed.
    errored = [str(i) for i in (consolidated.get("errored_phases") or consolidated.get("skipped_phases") or [])]
    per_layer = consolidated.get("phases") or {}
    out: Dict[str, str] = {}
    for key, meta_key in LIVE_LAYERS.items():
        crash = next((i for i in errored if i.startswith(key)), None)
        meta = consolidated.get(meta_key) or {}
        data = meta.get("data") if isinstance(meta.get("data"), dict) else {}
        if crash:
            out[key] = f"failed: {crash}"
        elif key not in per_layer:
            out[key] = "not run: no result"
        elif meta.get("skipped") or data.get("skipped"):
            out[key] = f"not run: {data.get('reason') or meta.get('reason') or 'the test reported itself skipped'}"
        elif (not per_layer[key].get("success") or meta.get("passed") is False
              or int(meta.get("failed") or 0) > 0):
            issues = "; ".join(str(i) for i in per_layer[key].get("issues") or [])[:200]
            out[key] = f"failed: {issues or 'see the test output'}"
        else:
            out[key] = "passed"
    return out


def decide(heal_meta: Dict[str, Any]) -> Dict[str, Any]:
    """The s07 verdict from the healer's metadata (self_healing.json shape, quality_probe included).

    passed: the app started, its spec'd endpoints answered and healing did not end exhausted.
    """
    probe = heal_meta.get("quality_probe") or {}
    hook = probe.get("live_tests") if isinstance(probe.get("live_tests"), dict) else {}
    endpoints = hook.get("endpoints") if isinstance(hook.get("endpoints"), dict) else None
    reasons: List[str] = []

    if heal_meta.get("self_healing_exhausted") or heal_meta.get("status") in ("max_attempts_reached", "phase_timeout"):
        reasons.append(f"healing did not get the unit tests passing ({heal_meta.get('status')})")
    app_started = bool(probe.get("l1_passed"))
    if not app_started:
        why = probe.get("reason") or ("the probe never ran: unit tests were not passing"
                                      if not probe else "/health did not return 200")
        reasons.append(f"the generated app did not start and answer HTTP: {why}")
    elif endpoints is None:
        reasons.append("the spec'd endpoints were not probed on the running app")
    elif not endpoints.get("passed"):
        reasons.append("spec'd endpoints failed on the running app: " + "; ".join(endpoints.get("failures") or [])[:400])

    layers = live_layer_status(hook.get("tests") if app_started else
                               {"skipped": True, "reason": "the app did not start"})
    # e2e is the one live layer that drives the app the way its user does: when it ran and failed (or crashed),
    # the app does not work for the user, so the verdict fails. perf / a11y failures stay "not verified".
    if layers["e2e_testing"].startswith("failed"):
        reasons.append(f"the end-to-end tests did not pass on the running app: {layers['e2e_testing'][8:300]}")
    not_verified = [f"{key}: {status}" for key, status in layers.items() if status != "passed"]
    return {
        "passed": not reasons,
        "app_started": app_started,
        "endpoints": endpoints,
        "live_layers": layers,
        "reasons": reasons,
        "not_verified": not_verified,
    }
