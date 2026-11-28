"""P02b: put the app shape and the per-entity access policy into domain_ir.json (KAN-263).

p04a (which routes need a token) and p05 (which pages need a login) read both from the IR, so they always agree.
The shape p01 decided is re-checked against the IR's real entities: a "marketing site" whose IR has content entities
(menu items) becomes a content site with an admin, and the reason says so.
"""
from __future__ import annotations

import logging
from typing import Any, Dict

from aether_os.core.codegen.app_shape import (
    LANDING_PAGE_KEY, ZERO_ENTITY_SHAPES, classify_app_shape, default_access_policy, has_landing_page,
)

logger = logging.getLogger(__name__)


def allows_zero_entities(data: Dict[str, Any]) -> bool:
    return (data or {}).get("app_shape") in ZERO_ENTITY_SHAPES


def apply_shape_to_ir(ir: Any, data: Dict[str, Any], raw_input: str) -> None:
    """Set ir.app_shape / ir.access_policy and mirror a corrected shape back into the run context."""
    previous = data.get("app_shape") or ""
    explicit = previous if "app_shape" in set(data.get("explicit_fields") or []) else None
    shape, reason = classify_app_shape(raw_input, previous or None, ir.entities, explicit_shape=explicit)
    if shape != previous:
        data["app_shape_reason"] = reason
        logger.info("p02b: app_shape %s -> %s (%s)", previous or "-", shape, reason)
    data["app_shape"] = shape
    data[LANDING_PAGE_KEY] = has_landing_page(shape, data.get(LANDING_PAGE_KEY))
    ir.app_shape = shape
    # A policy the requester supplied for an entity wins over the shape's default for it.
    ir.access_policy = {**default_access_policy(shape, ir.entities), **(data.get("access_policy") or {})}
    data["access_policy"] = ir.access_policy
