"""P07d E2E Testing — generates and runs Playwright end-to-end tests."""
from __future__ import annotations
import json
import logging
import re
import textwrap
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from aether_os.core.codegen.entities import normalise_entities
from aether_os.core.run_app import safe_fs
from aether_os.core.sandbox import phase_exec
from aether_os.core.sandbox.browser_job import run_browser_job
from aether_os.core.sandbox.runner import SandboxUnavailable, sandbox_dirs
from aether_os.phases.base import TaskResult
from aether_os.phases.p07c_accessibility_testing.task_agent import dist_dir_for

# Inside the browser sandbox "localhost" is only what the job itself starts: the built frontend on 5173 and,
# when there is one, the generated backend on 8000 (both on the container's loopback, no network).
FRONTEND_PORT, BACKEND_PORT = 5173, 8000

logger = logging.getLogger(__name__)

# run_browser_job's shape: (job, *, project, timeout) -> reply dict. Injectable so tests drive the phase with a fake.
BrowserRunner = Callable[..., Awaitable[Dict[str, Any]]]


def _build_fallback_e2e(project_name: str, frontend_url: str, entities: list) -> str:
    """The deterministic spec: the page loads, /health answers, and a signed-up user can read every list.

    The list checks log in first: the generated backend guards /api/<table>, so an anonymous GET answering 401 is
    the expected behaviour and asserting "< 400" without a token failed on every app that had auth.
    """
    tables = json.dumps([e["table"] for e in entities if e.get("table")])
    return textwrap.dedent(f"""\
        import {{ test, expect }} from '@playwright/test';

        const BASE = '{frontend_url}';
        const API = 'http://localhost:{BACKEND_PORT}';
        const TABLES: string[] = {tables};

        test('homepage loads', async ({{ page }}) => {{
          const resp = await page.goto(BASE);
          expect(resp && resp.status()).toBeLessThan(400);
          await expect(page.locator('body')).not.toBeEmpty();
        }});

        test('health endpoint responds', async ({{ request }}) => {{
          const resp = await request.get(`${{API}}/health`);
          expect(resp.status()).toBe(200);
        }});

        test('a signed-up user can read every list', async ({{ request }}) => {{
          const creds = {{ email: 'e2e-user@example.com', password: 'E2e-Check-2030!', name: 'E2E' }};
          await request.post(`${{API}}/api/auth/register`, {{ data: creds }});
          const login = await request.post(`${{API}}/api/auth/login`, {{ data: {{ email: creds.email, password: creds.password }} }});
          expect(login.status()).toBe(200);
          const body = await login.json();
          const token = body.access_token || body.token;
          expect(token).toBeTruthy();
          for (const table of TABLES) {{
            const resp = await request.get(`${{API}}/api/${{table}}`, {{ headers: {{ Authorization: `Bearer ${{token}}` }} }});
            expect(resp.status(), `GET /api/${{table}}`).toBe(200);
          }}
        }});
    """)


def _backend_spec(data: Dict[str, Any], root: Path):
    """How to start the generated backend inside the sandbox, or None when there is none to start."""
    raw = data.get("backend_output_path")
    if not raw:
        return None
    backend = Path(raw)
    try:
        rel = backend.relative_to(root)
    except ValueError:
        return None
    for sub, ref in (("src/main.py", "src.main:app"), ("main.py", "main:app")):
        if safe_fs.stat_or_none(root, rel / sub) is not None:
            db = Path(sandbox_dirs(root)["TMPDIR"]) / "e2e.db"
            return {"cwd": str(backend), "port": BACKEND_PORT,
                    "argv": ["python3", "-m", "uvicorn", ref, "--host", "127.0.0.1", "--port", str(BACKEND_PORT)],
                    "env": {"DATABASE_URL": f"sqlite+aiosqlite:///{db}", "ENVIRONMENT": "test"}}
    return None


async def run(phase_input: Any, memory_ctx: List[Dict], output_dir: Path,
              browser_runner: Optional[BrowserRunner] = None) -> TaskResult:
    output_dir.mkdir(parents=True, exist_ok=True)
    runner = browser_runner or run_browser_job

    data = phase_input.input_data if hasattr(phase_input, "input_data") else {}

    # Defer: the specs need a built frontend to serve in the browser sandbox (a URL on the host is not
    # reachable from it: the sandbox has no network).
    dist = dist_dir_for(data)
    if dist is None:
        result = {
            "success": True,
            "skipped": True,
            "reason": "deferred: needs a built frontend (dist/) — nothing to serve in the browser sandbox",
        }
        (output_dir / "e2e_results.json").write_text(json.dumps(result, indent=2))
        return TaskResult(
            output_path=str(output_dir / "e2e_results.json"),
            confidence=1.0,
            metadata={"phase": "p07d_e2e_testing", "skipped": True, "data": result},
        )

    project_name: str = data.get("project_name", "App")
    # The context's "entities" may hold bare table names (s04 used to put p05's ["tasks", ...] there): read them
    # through normalise_entities, never as dicts, or `.get` on a str crashes the phase (KAN-281, run a39aae26).
    entities: list = normalise_entities(data.get("entities"), drop_auth_user=True)
    frontend_url = f"http://127.0.0.1:{FRONTEND_PORT}"

    # ── Generate e2e tests via LLM ────────────────────────────────────────────
    test_code = ""
    try:
        from aether_os.core.llm.client import get_llm_client
        llm = get_llm_client()
        entity_names = [e.get("name", "Item") for e in entities[:5]]
        prompt = (
            f"Generate Playwright TypeScript e2e tests for '{project_name}' "
            f"(frontend at {frontend_url}, backend at http://localhost:8000). "
            f"Entities: {json.dumps(entity_names)}.\n\n"
            "Tests should: load the homepage, check the API /health endpoint, "
            "verify list pages render without 500 errors, test basic navigation. "
            "The API list endpoints (/api/<table>) need a bearer token: POST /api/auth/register then "
            "POST /api/auth/login ({email, password}) and send 'Authorization: Bearer <access_token>'. "
            "Use @playwright/test with async/await. No external imports.\n\n"
            "Return ONLY the TypeScript test file. No markdown."
        )
        result = await llm.call(prompt, task_type="code_generation")
        if result and len(result.strip()) > 100:
            m = re.search(r"```(?:typescript|ts)?\s*\n(.*?)```", result, re.DOTALL)
            test_code = m.group(1).strip() if m else result.strip()
    except Exception as exc:
        logger.warning("[p07d] LLM e2e gen failed: %s", exc)

    if not test_code:
        test_code = _build_fallback_e2e(project_name, frontend_url, entities)

    test_file = output_dir / "e2e.spec.ts"
    test_file.write_text(test_code)

    # ── Write playwright config ───────────────────────────────────────────────
    pw_config = textwrap.dedent(f"""\
        import {{ defineConfig }} from '@playwright/test';
        export default defineConfig({{
          testDir: '.',
          timeout: 30000,
          use: {{
            baseURL: '{frontend_url}',
            headless: true,
          }},
        }});
    """)
    (output_dir / "playwright.config.ts").write_text(pw_config)

    # ── Run playwright if available ───────────────────────────────────────────
    run_results: Dict = {"test_file": str(test_file), "passed": 0, "failed": 0, "skipped": False}
    issues: List[str] = []

    try:
        # The generated e2e spec is untrusted code and so is the app it drives: both run in the browser
        # sandbox, which serves the build and the backend on its own loopback (no network at all).
        root = phase_exec.project_root(output_dir)
        out_json = Path(sandbox_dirs(root)["TMPDIR"]) / "playwright_output.json"
        job = {"action": "playwright_test", "spec": str(test_file), "cwd": str(output_dir), "out": str(out_json),
               "timeout": 100, "serve": {"dir": str(dist), "port": FRONTEND_PORT}}
        backend = _backend_spec(data, root)
        if backend:
            job["backend"] = backend
        reply = await runner(job, project=output_dir, timeout=150)
        if not reply.get("ok"):
            raise RuntimeError(reply.get("error") or "the browser job failed")
        output_text = safe_fs.read_text_or_none(root, out_json) or ""
        (output_dir / "playwright_output.json").write_text(output_text)

        try:
            report = json.loads(output_text)
            stats = report.get("stats", {})
            run_results["passed"] = stats.get("expected", 0)
            run_results["failed"] = stats.get("unexpected", 0)
        except Exception as e:
            logger.warning("p07d_e2e: could not parse playwright report JSON: %s", e)
            run_results["raw_output"] = output_text[-500:]
            raise RuntimeError(f"no readable playwright report: {e}") from e
        if run_results["passed"] + run_results["failed"] == 0:
            raise RuntimeError("playwright ran no test")

        logger.info("[p07d] playwright done: %d passed, %d failed", run_results["passed"], run_results["failed"])
    except SandboxUnavailable:
        raise  # the generated spec was not run, and never will be on the host
    except Exception as exc:
        # The specs did not run: that is a failure with its cause, never "skipped" (skipped is only the declared
        # no-frontend deferral above), or s07 reads an e2e layer that never ran as nothing to worry about.
        logger.warning("[p07d] the e2e specs did not run: %s", exc)
        run_results["error"] = f"the e2e specs did not run: {exc}"
        issues.append(run_results["error"])
    if run_results["failed"]:
        issues.append(f"{run_results['failed']} of {run_results['passed'] + run_results['failed']} e2e test(s) failed")

    (output_dir / "e2e_summary.json").write_text(json.dumps(run_results, indent=2))

    return TaskResult(
        output_path=str(test_file),
        confidence=0.72,
        metadata=run_results,
        success=not issues,
        issues=issues,
    )
