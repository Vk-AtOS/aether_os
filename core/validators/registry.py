"""Validator registry — runs the validators repair learning has learned.

The learned catalogue is DATA in the state directory (core/state_paths.learned_validators_store): a JSON list of
{bug_class, domain, created_at}. Each learned bug class is rebuilt in-process from its fixed template in
core/repair_learning (_GENERATOR_MAP). No .py file from any writable directory is imported or executed: the state dir
is shared with run dirs and sandboxes, so a file planted there must never run (KAN-281).

Usage::

    from aether_os.core.validators.registry import run_auto_generated_validators
    violations = run_auto_generated_validators("/tmp/some_output_dir")
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def run_auto_generated_validators(output_dir: str) -> list[str]:
    """Run every learned validator against output_dir; a flat list of violation messages.

    Non-fatal: a validator that raises is logged and skipped (repair_learning._LearnedValidator.validate).
    """
    from aether_os.core.repair_learning import load_validators

    validators = load_validators()
    violations: list[str] = []
    for v in validators:
        violations.extend(v.validate(output_dir))
    if violations:
        logger.info("[validator_registry] %d violation(s) found across %d validators", len(violations), len(validators))
    return violations
