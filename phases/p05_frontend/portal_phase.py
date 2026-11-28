"""P05 Phases 8-9: the customer portal home and the generated tests (split from task_agent.py for size).

KAN-265: the customer portal pages (pages/customer/Home.tsx, AboutPage.tsx) were written for every app and the
model-written Home.tsx was imported by nothing. They are now written only where a router uses them — the dual
layout's customer portal — and CustomerHome.tsx (the page at '/') shows the model-written home when there is one.
A public site has its own LandingPage instead, and a site without an admin area gets no login/dashboard tests.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, List

from aether_os.phases.p05_frontend.public_site import shape_context

logger = logging.getLogger(__name__)

# CustomerHome.tsx when the model wrote the portal home: the router's '/' page is that home.
_MODEL_HOME_REEXPORT = "// '/' of the customer portal is the model-written home page (pages/customer/Home.tsx)\n" \
                       "export { default } from './customer/Home'\n"


async def write_portal_and_tests(*, src_dir: Path, frontend_dir: Path, data: Dict[str, Any], entities: List[dict],
                                 layout_mode: str, domain: str, design_brief: dict, route_map: dict,
                                 user_personas: list, project_name: str, app_brand: dict, app_tagline: str,
                                 phase_start: float, phase_timeout: float, llm_count: int,
                                 template_surfaces: List[str], page_fallbacks: Dict[str, str], fns: Dict[str, Any]) -> int:
    """Write the portal (dual layout only) and the tests; return the updated model-written page count."""
    ctx = shape_context(data, entities)
    if layout_mode == "dual" and not ctx["public"] and asyncio.get_event_loop().time() - phase_start < phase_timeout:
        logger.info("p05: generating customer portal for %s", domain)
        await fns["generate_customer_portal"](
            domain, design_brief, route_map, src_dir / "pages", user_personas=user_personas,
            project_name=project_name, app_brand=app_brand, app_tagline=app_tagline,
        )
        # LLM-first portal home: overwrite template Home.tsx if LLM succeeds
        home_llm = await fns["write_portal_home_llm"](
            domain=domain, project_name=project_name, raw_input=data.get("raw_input", ""),
            design_tokens=fns["get_design_tokens"](domain), fallbacks=page_fallbacks,
        )
        if home_llm:
            fns["write_model_file"](src_dir / "pages" / "customer" / "Home.tsx", home_llm, frontend_dir)
            (src_dir / "pages" / "CustomerHome.tsx").write_text(_MODEL_HOME_REEXPORT)
            llm_count += 1
            logger.info("p05: LLM portal home written for %s and routed at '/'", project_name)
        else:
            template_surfaces.append("pages/customer/Home.tsx")     # the template stayed: it was counted as nothing
        template_surfaces.append("pages/customer/AboutPage.tsx")
    elif layout_mode == "dual" and not ctx["public"]:
        logger.warning("p05: phase watchdog — skipping customer portal generation")

    # ── Phase 9: Tests ──
    write = fns["write_with_guard"]
    tests_dir = src_dir / "__tests__"
    tests_dir.mkdir(parents=True, exist_ok=True)
    write(tests_dir / "setup.ts", fns["generate_test_setup"]())
    if ctx["has_admin"]:
        write(tests_dir / "LoginPage.test.tsx", fns["generate_login_test"](project_name))
        write(tests_dir / "Dashboard.test.tsx", fns["generate_dashboard_test"]())
    write(frontend_dir / "vitest.config.ts", fns["generate_vitest_config"]())
    return llm_count
