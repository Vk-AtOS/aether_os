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
    validate_access_policy,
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
    # The policy is the shape's default, overridden only by entries the REQUESTER set (explicit_fields): never by a
    # model's answer. Unknown entities/actions, and "public" outside a public shape or on an account/credential
    # entity, are dropped.
    requested = data.get("access_policy") if "access_policy" in set(data.get("explicit_fields") or []) else {}
    policy, problems = validate_access_policy({**default_access_policy(shape, ir.entities), **(requested or {})},
                                              shape, ir.entities)
    if problems:
        logger.warning("p02b: access policy entries refused: %s", problems)
        data["access_policy_problems"] = problems
    ir.access_policy = policy
    data["access_policy"] = policy
