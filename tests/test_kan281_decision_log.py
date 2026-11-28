"""KAN-281 (4): an autonomous gate's auto-approval is logged as such, not as "Approval requested"."""
import asyncio
import logging

from aether_os.core.decisions.decision_engine import Decision, DecisionEngine


def _log(monkeypatch, caplog, decision):
    async def save(self, d):
        return None
    monkeypatch.setattr(DecisionEngine, "_db_save", save)
    with caplog.at_level(logging.INFO, logger="aether_os.core.decisions.decision_engine"):
        asyncio.run(DecisionEngine().request_approval(decision))
    return " ".join(r.getMessage() for r in caplog.records)


def test_auto_approved_decision_is_not_logged_as_an_approval_request(monkeypatch, caplog):
    text = _log(monkeypatch, caplog, Decision(run_id="r", title="Spec", status="approved", human_choice="autonomous"))
    assert "Auto-approved" in text and "Approval requested" not in text


def test_pending_decision_is_logged_as_an_approval_request(monkeypatch, caplog):
    assert "Approval requested" in _log(monkeypatch, caplog, Decision(run_id="r", title="Spec"))
