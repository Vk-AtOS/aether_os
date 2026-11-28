"""P01: merge the model's intake answer into the run context and decide the app shape (KAN-263, KAN-265).

Split from task_agent.py (size). Two bugs lived in the inline version:
* the model's answer was merged only into EMPTY keys, and the gateway always fills domain="general", so the model's
  classification (bakery -> restaurant) was thrown away. Now a model value replaces a gateway default; a value the
  requester set (listed in input_data["explicit_fields"], or any non-default value) still wins;
* the landing-page flag was written as requires_landing_page while p05 read has_landing_page, and build_types was
  read by p04a/p05 but written nowhere.
"""
from __future__ import annotations

import logging
from typing import Any, Dict

from aether_os.core.codegen.app_shape import (
    GATEWAY_DEFAULTS, LANDING_PAGE_KEY, PUBLIC_SHAPES, classify_app_shape, derive_build_types, has_landing_page,
)
from aether_os.core.context_helpers import record_decision

logger = logging.getLogger(__name__)


_DECIDED_KEYS = frozenset({"app_shape", LANDING_PAGE_KEY, "requires_landing_page"})


def _is_unset(data: Dict[str, Any], key: str) -> bool:
    if key in set(data.get("explicit_fields") or []):
        return False
    value = data.get(key)
    return not value or (key in GATEWAY_DEFAULTS and value == GATEWAY_DEFAULTS[key])


def merge_intake(data: Dict[str, Any], intake: Dict[str, Any]) -> None:
    """Copy the model's intake fields into the context unless the requester set them.

    The shape and the landing flag are not copied: decide_app_shape owns them (it must still see whether the
    requester set app_shape)."""
    for key, value in (intake or {}).items():
        if key in _DECIDED_KEYS or value in (None, "", [], {}):
            continue
        if _is_unset(data, key):
            data[key] = value


def decide_app_shape(data: Dict[str, Any], intake: Dict[str, Any], entities: list, raw_input: str) -> str:
    """Write app_shape (+ reason), the landing flag and build_types into the context; return the shape."""
    explicit = data.get("app_shape") if not _is_unset(data, "app_shape") else None
    shape, reason = classify_app_shape(raw_input, (intake or {}).get("app_shape"), entities, explicit_shape=explicit)
    data["app_shape"] = shape
    data["app_shape_reason"] = reason
    landing_flag = (intake or {}).get(LANDING_PAGE_KEY, (intake or {}).get("requires_landing_page", False))
    data[LANDING_PAGE_KEY] = has_landing_page(shape, data.get(LANDING_PAGE_KEY) or landing_flag)
    data["build_types"] = derive_build_types(raw_input, shape, data.get("build_types") or [])
    record_decision(data, key="app_shape", value=shape, reason=reason, phase="p01")
    logger.info("[p01] app_shape=%s (%s) landing=%s build_types=%s", shape, reason, data[LANDING_PAGE_KEY],
                data["build_types"])
    return shape


def apply_shape_to_contract(data: Dict[str, Any], contract: Dict[str, Any], shape: str) -> None:
    """A public site has anonymous visitors and one owner: tenant scoping would hide its content from them."""
    if shape in PUBLIC_SHAPES and contract.get("commercial_defaults", {}).get("multi_tenancy"):
        contract["commercial_defaults"]["multi_tenancy"] = False
        contract["commercial_defaults"]["tenant_isolation_model"] = "none"
        data["tenant_isolation_model"] = "none"
        logger.info("[p01] multi_tenancy=False: app_shape=%s serves anonymous visitors", shape)
