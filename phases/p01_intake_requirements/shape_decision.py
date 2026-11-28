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
    GATEWAY_DEFAULTS, LANDING_PAGE_KEY, PUBLIC_SHAPES, SAAS_APP, classify_app_shape, derive_build_types,
    has_account_signal, has_landing_page,
)
from aether_os.core.context_helpers import record_decision

logger = logging.getLogger(__name__)


# Never copied from the model: the shape/landing flag are decided below, and the access policy and the list of
# requester-set fields can only come from the requester (a model must not open routes or fake "explicit" values).
_DECIDED_KEYS = frozenset({"app_shape", LANDING_PAGE_KEY, "requires_landing_page", "access_policy",
                           "explicit_fields", "app_shape_explicit", "public_routes", "permission_model"})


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
    data["app_shape_explicit"] = bool(explicit)
    landing_flag = (intake or {}).get(LANDING_PAGE_KEY, (intake or {}).get("requires_landing_page", False))
    data[LANDING_PAGE_KEY] = has_landing_page(shape, data.get(LANDING_PAGE_KEY) or landing_flag)
    data["build_types"] = derive_build_types(raw_input, shape, data.get("build_types") or [])
    record_decision(data, key="app_shape", value=shape, reason=reason, phase="p01")
    logger.info("[p01] app_shape=%s (%s) landing=%s build_types=%s", shape, reason, data[LANDING_PAGE_KEY],
                data["build_types"])
    return shape


def apply_shape_to_contract(data: Dict[str, Any], contract: Dict[str, Any], shape: str, raw_input: str = "") -> str:
    """Reconcile a public shape with multi-tenancy; return the (possibly corrected) shape.

    Tenancy is turned off only when the REQUESTER chose the public shape, or the request has no account/tenant
    signal at all. When the public shape came from the model or a heuristic while the request mentions accounts or
    tenants, the stricter reading wins: tenancy stays on, the app becomes login-gated (saas_app), and the conflict
    is recorded."""
    if shape not in PUBLIC_SHAPES or not contract.get("commercial_defaults", {}).get("multi_tenancy"):
        return shape
    signal = has_account_signal(raw_input)
    if data.get("app_shape_explicit") or not signal:
        contract["commercial_defaults"]["multi_tenancy"] = False
        contract["commercial_defaults"]["tenant_isolation_model"] = "none"
        data["tenant_isolation_model"] = "none"
        logger.info("[p01] multi_tenancy=False: app_shape=%s serves anonymous visitors", shape)
        return shape
    reason = (f"model/heuristic shape {shape} conflicts with multi-tenancy and the request's '{signal}': "
              "kept multi-tenancy, built a login-gated app")
    data["app_shape"], data["app_shape_reason"] = SAAS_APP, reason
    data[LANDING_PAGE_KEY] = False      # it was on only because of the public shape
    record_decision(data, key="app_shape_conflict", value=SAAS_APP, reason=reason, phase="p01")
    logger.warning("[p01] %s", reason)
    return SAAS_APP
