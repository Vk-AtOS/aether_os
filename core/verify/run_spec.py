"""The parts of the run's spec that verification compares the running app against (KAN-281).

The context carries the domain IR either inline (context["domain_ir"], a dict) or as the file p02b wrote
(context["domain_ir_path"]); the probe and the requirement coverage gate read it the same way through here.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


def load_domain_ir(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """The domain IR dict, {} when the context has none (or its file cannot be read)."""
    ir = ctx.get("domain_ir")
    if isinstance(ir, dict) and ir:
        return ir
    raw = ctx.get("domain_ir_path")
    if not raw:
        return {}
    try:
        data = json.loads(Path(str(raw)).read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("verify: could not read the domain IR at %s: %s", raw, e)
        return {}
    return data if isinstance(data, dict) else {}


def spec_entities(ctx: Dict[str, Any]) -> List[Any]:
    """The spec's entities, with fields when the IR has them (needed to build request bodies)."""
    ir_entities = [e for e in load_domain_ir(ctx).get("entities") or [] if isinstance(e, dict) and e.get("name")]
    return ir_entities or list(ctx.get("entities") or [])
