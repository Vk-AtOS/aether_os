"""P05 Frontend — helper functions extracted from task_agent.py.

Contains:
  - _write_with_guard          file-write helper with SSE progress logging
  - _generate_file             single LLM call with timeout
  - _generate_domain_component LLM-powered domain-specific React widget
  - CUSTOMER_TO_ADMIN_MAP      mapping of customer flows → admin features
  - _derive_admin_features     derive admin features from customer flows
  - _generate_customer_portal  generate customer-facing portal pages
  - _generate_sse_hook         generate SSE/EventSource React hook (realtime_features)
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from aether_os.core.codegen.entities import templates_first_enabled
from aether_os.core.llm import client as _llm_client
from aether_os.phases.p05_frontend.dashboard_stats import fallback_widget, widget_reason
from aether_os.phases.p05_frontend.design_brief import entity_widget_brief
from aether_os.phases.p05_frontend.prompts import get_domain_color_hint
from aether_os.phases.p05_frontend.theme_tokens import page_rules_block
from aether_os.phases.p05_frontend.ui_primitives import write_fixed_primitive_set
from aether_os.phases.p05_frontend.sse_hook import _generate_sse_hook  # noqa: F401  (re-export)

logger = logging.getLogger(__name__)


def _write_with_guard(path: Path, content: str) -> None:
    """Write file if it doesn't already exist; logs progress for the SSE live-log stream."""
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    try:
        parts = path.parts
        rel = path.name
        if "frontend" in parts:
            idx = parts.index("frontend")
            rel = "/".join(parts[idx + 1:])
        logger.info("p05: wrote %s (%d bytes)", rel, len(content))
    except Exception as exc:
        logger.warning("p05: _write_with_guard progress log failed: %s", exc)


async def _generate_file(
    filename: str,
    prompt: str,
    task_type: str = "code_generation",
    timeout: float = 90.0,
) -> Optional[str]:
    """Single LLM call with hard per-file timeout — returns None on timeout/error so callers skip gracefully."""
    client = _llm_client.get_llm_client()
    try:
        return await asyncio.wait_for(
            client.call(prompt, task_type=task_type),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        logger.warning("p05: LLM call for %s timed out after %.0fs", filename, timeout)
        return None
    except Exception as exc:
        logger.warning("p05: LLM call for %s failed: %s", filename, exc)
        return None


def _build_rag_context_p05(accumulated_context: dict, domain: str) -> str:
    """Retrieve ranked KG/RAG context for p05 frontend generation.
    Returns a formatted section string (or empty string if unavailable).
    Mirrors the pattern used in p04a_backend_codegen/prompts.py.
    """
    try:
        from aether_os.core.llm.retrieval_ranker import retrieve_for_phase, format_for_prompt
        from aether_os.core.llm.context_compressor import compress_context
        compressed_ctx = compress_context("p05_frontend", accumulated_context)
        ranked = retrieve_for_phase("p05_frontend", domain, compressed_ctx)
        return format_for_prompt(ranked, max_items=4)
    except Exception as exc:
        logger.debug("p05: KG/RAG context unavailable (non-fatal): %s", exc)
        return ""


async def _generate_domain_component(
    domain: str, entities: List[dict], project_name: str, mem_hint: str = "",
    primary_hex: str = "",
    secondary_hex: str = "",
    background_hex: str = "",
    surface_hex: str = "",
    font_pairing: str = "",
    border_radius: str = "",
    density: str = "",
    accumulated_context: Optional[dict] = None,
) -> Optional[str]:
    """Generate a domain-specific React component via one LLM call with hardcoded fallback."""

    # Check fallback first to ensure we have one

    # the model's design brief when there is one, else a description built from this app's own entities
    component_desc = (accumulated_context or {}).get("widget_description") or entity_widget_brief(domain, entities)
    entity_names = [e.get("name", "") or e.get("table", "") for e in entities[:5]] if entities else []

    # Inject KG/RAG architecture context from knowledge graph
    rag_context = _build_rag_context_p05(accumulated_context, domain) if accumulated_context else ""

    # Inject golden few-shot examples for this domain
    golden_hint = ""
    try:
        from aether_os.core.learning.golden_retriever import format_golden_hint_p05
        from aether_os.prime.learning.adapters import golden_for_prompt
        # Tenant data: only this org's (and platform-owned) builds may reach the prompt. KAN-229: retired examples
        # are left out and each one used is recorded; the run's build outcome says whether it helped.
        _examples = await golden_for_prompt(
            domain, 2, (accumulated_context or {}).get("org_id") or None, "p05_frontend",
        )
        golden_hint = format_golden_hint_p05(_examples)
    except Exception as exc:
        logger.debug("p05: golden retriever unavailable: %s", exc)

    # The designer's / brief's colours are already the run's design tokens (theme_tokens.py, KAN-243): the widget uses the
    # semantic classes, so it follows the theme in light and dark mode. It used to be told to paste hex values.
    _color_hint = get_domain_color_hint(domain)

    _rag_section = (
        f"## Architecture Context (from knowledge graph)\n{rag_context}\n\n"
        if rag_context else ""
    )
    prompt = (
        f'Generate a React functional component for a {domain} application called "{project_name}".\n\n'
        f"The component should render: {component_desc}\n\n"
        f"{_rag_section}"
        f"{mem_hint}"
        f"{golden_hint}"
        "Hard requirements:\n"
        f"- Tailwind CSS only — use the domain colour scheme: {_color_hint}\n"
        "- Use lucide-react icons (import at top: import {{ ... }} from 'lucide-react')\n"
        "- Numbers come ONLY from the backend: import { stats } from '@/lib/api' and read it with useQuery({ queryKey: ['stats'], queryFn: stats }) "
        "(keys total_<table>, overdue_<table>, stage_<value>). Never write a numeric literal, a mock array or an invented name as data; "
        "show a skeleton while loading and an empty state when a key is missing. Zero props\n"
        "- Export: export default function DomainWidget() {{}}\n"
        "- Maximum 250 lines — use the space for rich, domain-appropriate visuals\n"
        f"- Entities available in this app (for label inspiration): {', '.join(entity_names)}\n"
        "- Use shadcn/ui primitives (Button, Card, Badge, Input, Table) imported from '@/components/ui/*'\n"
        + (f"- Density: {density}\n" if density else "")
        + "\n" + page_rules_block() + "\n"
        + "\nReturn ONLY the React component code. No markdown fences, no explanation."
    )

    if os.environ.get("ENVIRONMENT") == "test":  # like the other page writers; this one stalled every test run 90 s
        return None
    client = _llm_client.get_llm_client()
    try:
        result = await asyncio.wait_for(
            client.call(prompt, task_type="ui_component"),
            timeout=90.0
        )
        if (
            result
            and "export default" in result
            and "function" in result
            and "return" in result
            and len(result) > 200
        ):
            # Strip accidental markdown fences
            result = re.sub(r"^```[a-z]*\n?", "", result.strip())
            result = re.sub(r"\n?```$", "", result.strip())
            reason = widget_reason(result)
            if reason is None:
                return result
            logger.warning("p05: LLM DomainWidget refused (%s)", reason)
    except asyncio.TimeoutError:
        logger.warning("p05: LLM DomainWidget generation timed out after 90s")
    except Exception as exc:
        logger.warning("p05: LLM DomainWidget generation failed: %s", exc)

    kind, code = fallback_widget(domain, entities)
    logger.info("p05: Using %s DomainWidget fallback built from the %s entities", kind, domain)
    return code


# ── Admin Derivation ─────────────────────────────────────────────────────────

CUSTOMER_TO_ADMIN_MAP = {
    "browse products":           ["product catalog CRUD", "category management", "inventory tracking"],
    "place orders":              ["order management", "order status updates", "fulfillment workflow"],
    "book appointments":         ["appointment calendar", "availability management", "provider schedules"],
    "register/enroll":           ["member/student management", "enrollment approval"],
    "make payments":             ["billing dashboard", "payment history", "refund management"],
    "leave reviews":             ["review moderation queue", "response management"],
    "upload documents":          ["document review", "approval workflow"],
    "track deliveries":          ["driver management", "route tracking", "delivery status"],
    "book rooms/tables":         ["availability calendar", "booking management", "check-in/out"],
}


def _derive_admin_features(customer_flows: List[str]) -> List[str]:
    """Derive list of admin management sections based on customer actions."""
    admin_features = ["User Management", "Settings", "Analytics"]
    for flow in customer_flows:
        for action, features in CUSTOMER_TO_ADMIN_MAP.items():
            if action in flow.lower():
                admin_features.extend(features)
    return sorted(list(set(admin_features)))


# ── Customer Portal Generation ────────────────────────────────────────────────

async def _generate_customer_portal(
    domain: str,
    design_brief: dict,
    route_map: dict,
    target_dir: Path,
    user_personas: Optional[List[dict]] = None,
    project_name: str = "",
    app_brand: Optional[Dict[str, Any]] = None,
    app_tagline: str = "",
) -> Dict[str, str]:
    """Generate rich customer-facing portal pages based on design brief and domain."""
    (target_dir / "customer").mkdir(parents=True, exist_ok=True)
    pages: Dict[str, str] = {}
    _app_brand = app_brand or {}
    _personas = user_personas or []

    # Layout and design tokens from brief
    primary_color = "primary"   # the run's token (KAN-243); a brief colour reaches it through the design tokens

    # Derive hero copy — prefer app_brand fields, fall back to domain-generic copy
    _display_name = project_name or domain.replace("_", " ").capitalize()
    hero_heading = (
        _app_brand.get("headline")
        or project_name
        or f"{domain.replace('_', ' ').capitalize()} Platform"
    )
    hero_sub = (
        _app_brand.get("tagline")
        or app_tagline
        or f"Experience the next generation of {domain.replace('_', ' ')} management. Built for scale, speed, and reliability."
    )

    # Derive persona-aware CTA label from first customer-facing persona (if provided)
    _customer_persona = next(
        (p for p in _personas if isinstance(p, dict) and p.get("role", "").lower() not in ("admin", "staff", "manager", "operator")),
        None,
    )
    _cta_label = "Get Started"
    if _customer_persona:
        _role_name = _customer_persona.get("role", "")
        _key_action = (_customer_persona.get("key_actions") or [""])[0]
        if _key_action:
            _cta_label = _key_action.replace("_", " ").title()
        elif _role_name:
            _cta_label = f"Start as {_role_name}"

    # 1. Home Page (Rich Hero + Features)
    home_code = f"""\
// Auto-generated by AetherOS p05_frontend — customer portal Home
import React from 'react';
import {{ Link }} from '@tanstack/react-router';
import {{ ArrowRight, Star, Shield, Zap }} from 'lucide-react';

export default function Home() {{
  return (
    <div className="min-h-screen bg-card">
      {{/* Hero Section */}}
      <div className="relative pt-16 pb-32 flex content-center items-center justify-center min-h-[75vh]">
        <div className="container relative mx-auto">
          <div className="items-center flex flex-wrap">
            <div className="w-full lg:w-6/12 px-4 ml-auto mr-auto text-center">
              <h1 className="text-5xl font-semibold text-foreground leading-tight">
                {hero_heading}
              </h1>
              <p className="mt-4 text-lg text-muted-foreground">
                {hero_sub}
              </p>
              <div className="mt-10 flex justify-center gap-x-6">
                <Link to="/login" className="rounded-md bg-{primary_color} px-6 py-3 text-sm font-semibold text-primary-foreground shadow-sm hover:opacity-90 transition-all flex items-center gap-2">
                  {_cta_label} <ArrowRight size={{16}} />
                </Link>
              </div>
            </div>
          </div>
        </div>
      </div>

      {{/* Features Section */}}
      <div className="py-24 bg-muted">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
          <div className="text-center">
            <h2 className="text-3xl font-bold text-foreground">Why Choose {_display_name}?</h2>
          </div>
          <div className="mt-20 grid grid-cols-1 gap-12 sm:grid-cols-2 lg:grid-cols-3">
            <div className="bg-card p-8 rounded-2xl shadow-sm border border-border">
              <Zap className="text-{primary_color} mb-4" size={{32}} />
              <h3 className="text-xl font-bold mb-2">Lightning Fast</h3>
              <p className="text-muted-foreground">Optimized performance for the best user experience in the {domain.replace('_', ' ')} industry.</p>
            </div>
            <div className="bg-card p-8 rounded-2xl shadow-sm border border-border">
              <Shield className="text-{primary_color} mb-4" size={{32}} />
              <h3 className="text-xl font-bold mb-2">Secure by Design</h3>
              <p className="text-muted-foreground">Enterprise-grade security protecting your sensitive {domain.replace('_', ' ')} data.</p>
            </div>
            <div className="bg-card p-8 rounded-2xl shadow-sm border border-border">
              <Star className="text-{primary_color} mb-4" size={{32}} />
              <h3 className="text-xl font-bold mb-2">Built for {domain.replace('_', ' ')}</h3>
              <p className="text-muted-foreground">Designed around the way {domain.replace('_', ' ')} teams actually work.</p>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}}
"""
    (target_dir / "customer" / "Home.tsx").write_text(home_code)
    pages["Home.tsx"] = home_code

    # 2. About Page
    about_code = f"""\
// Auto-generated by AetherOS p05_frontend — customer portal About
export default function About() {{
  return (
    <div className="max-w-4xl mx-auto py-20 px-4">
      <h1 className="text-4xl font-bold mb-8">About {_display_name}</h1>
      <p className="text-lg text-muted-foreground mb-4">
        We are dedicated to providing the best {domain.replace('_', ' ')} management experience.
        Our mission is to empower business owners with the tools they need to succeed in a digital world.
      </p>
    </div>
  );
}}
"""
    (target_dir / "customer" / "AboutPage.tsx").write_text(about_code)
    pages["AboutPage.tsx"] = about_code

    return pages


# ── Premium UI component scaffold ────────────────────────────────────────────

def write_ui_components(src_dir: "Path") -> None:  # type: ignore[name-defined]
    """Write the full shadcn/ui-compatible component library to src/components/ui/.

    Called from task_agent.py Phase 2b. Each component file is written only if it
    does not already exist (via _write_with_guard) so incremental runs are idempotent.
    """
    from pathlib import Path as _Path
    from aether_os.phases.p05_frontend.code_writer import (
        generate_ui_button, generate_ui_input, generate_ui_card,
        generate_ui_badge, generate_ui_skeleton, generate_ui_modal,
        generate_ui_select, generate_ui_toast, generate_ui_tooltip,
        generate_ui_table,
    )
    _ui_dir = _Path(src_dir) / "components" / "ui"
    _ui_dir.mkdir(parents=True, exist_ok=True)
    _write_with_guard(_ui_dir / "Button.tsx",  generate_ui_button())
    _write_with_guard(_ui_dir / "Input.tsx",   generate_ui_input())
    _write_with_guard(_ui_dir / "Card.tsx",    generate_ui_card())
    _write_with_guard(_ui_dir / "Badge.tsx",   generate_ui_badge())
    _write_with_guard(_ui_dir / "Skeleton.tsx",generate_ui_skeleton())
    _write_with_guard(_ui_dir / "Modal.tsx",   generate_ui_modal())
    _write_with_guard(_ui_dir / "Select.tsx",  generate_ui_select())
    _write_with_guard(_ui_dir / "Toast.tsx",   generate_ui_toast())
    _write_with_guard(_ui_dir / "Tooltip.tsx", generate_ui_tooltip())
    _write_with_guard(_ui_dir / "Table.tsx",   generate_ui_table())
    logger.info("p05: wrote 10 shadcn/ui-compatible components to %s", _ui_dir)
    if templates_first_enabled():
        # Dialog, Label, Textarea, Separator, Tabs and lib/utils: the rest of the fixed set, so missing_modules adds nothing.
        logger.info("p05: wrote fixed primitives %s", write_fixed_primitive_set(_Path(src_dir)))


# ── SSE / Realtime Hook Generation ───────────────────────────────────────────
