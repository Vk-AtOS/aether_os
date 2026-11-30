"""Prod support-agent run (28 Nov 2026): entity SupportStaff is `__tablename__ = 'support_staff'`, p04a pluralised
the name for the FK target - ForeignKey('support_staffs.id') - and alembic could not generate the initial migration
(_resolve_column). Every FK target (backend column, relationship class, frontend endpoint) is now the referenced
entity's real table, and the IR validation rejects an FK to something that is no entity of the app."""
from __future__ import annotations

import os
import re
import subprocess
import sys

import pytest

from aether_os.core.codegen.table_names import UnknownFKTarget, canonical_refs, fk_target, resolve_ref
from aether_os.core.domain_ir import DomainIR, IREntity, IRField
from aether_os.phases.p02b_domain_ir.validator import validate_domain_ir
from aether_os.phases.p04a_backend_codegen.ir_generators import generate_models_py
from aether_os.phases.p05_frontend.ir_generators import generate_ir_entity_page, ir_to_p05_entities
from aether_os.tests.test_p04a_generated_backend import generate

F = IRField
# entity -> its real table; the naive plural differs for most of them (support_staffs, persons, status ...)
TABLES = {"SupportStaff": "support_staff", "Person": "people", "Category": "categories", "Status": "statuses",
          "FAQEntry": "faq_entries", "Address": "addresses"}
# references as a model writes them: class names, snake case, table names
REFS = {"staff_id": "SupportStaff", "person_id": "person", "category_id": "categories", "status_id": "Status",
        "faq_entry_id": "faq_entry", "address_id": "Address"}


def _ir() -> DomainIR:
    ir = DomainIR(domain="support", app_name="Agent")
    ir.entities = [IREntity(n, t, [F("name", "string", nullable=False)]) for n, t in TABLES.items()]
    ir.entities.append(IREntity("Ticket", "tickets", [F("subject", "string", nullable=False)]
                                + [F(fn, "fk", ref_entity=ref) for fn, ref in REFS.items()]
                                + [F("owner_id", "fk", ref_entity="SupportStaff")]))
    return ir


def test_every_fk_points_at_the_referenced_entitys_real_table():
    models = generate_models_py(_ir())
    fks = dict(re.findall(r"^\s+(\w+) = Column\(Integer, ForeignKey\('(\w+)\.id'\)", models, re.M))
    for field, ref in REFS.items():
        assert fks[field] == TABLES[resolve_ref(_ir().entities, ref)[0]], (field, fks[field])
    # relationships: real class names, one attribute per FK column (two FKs to SupportStaff no longer collide)
    rels = dict(re.findall(r"^\s+(\w+) = relationship\('(\w+)'", models, re.M))
    assert rels["staff"] == rels["owner"] == "SupportStaff" and rels["person"] == "Person"


def test_resolution_and_the_unknown_reference_error():
    ents = _ir().entities
    assert fk_target(ents, "support_staff") == ("SupportStaff", "support_staff")
    assert fk_target(ents, None) == ("User", "users") and fk_target(ents, "users") == ("User", "users")
    with pytest.raises(UnknownFKTarget, match="'Agentx', which is no entity"):
        fk_target(ents, "Agentx", "Ticket.agent_id")
    assert canonical_refs(ents) and {f.ref_entity for f in ents[-1].fields if f.type == "fk"} == set(TABLES)


def test_ir_validation_rejects_a_dangling_fk_but_accepts_table_and_snake_refs():
    ir = _ir().to_dict()
    assert not [e for e in validate_domain_ir(ir).errors if e.startswith("D7")]
    ir["entities"][-1]["fields"].append({"name": "agent_id", "type": "fk", "ref_entity": "SupportAgent"})
    d7 = [e for e in validate_domain_ir(ir).errors if e.startswith("D7")]
    assert len(d7) == 1 and "'SupportAgent', which is no entity or table" in d7[0]


def test_frontend_fk_dropdowns_query_the_real_endpoint():
    ir = _ir()
    page = generate_ir_entity_page(ir.entities[-1], ir.entities)
    assert "api.get('/support_staff')" in page and "api.get('/people')" in page and "support_staffs" not in page
    ticket = next(e for e in ir_to_p05_entities(ir) if e["name"] == "Ticket")
    assert {f["name"]: f["ref_table"] for f in ticket["fields"] if f["ref_table"]}["status_id"] == "statuses"


def test_the_generated_backend_creates_its_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "test")
    ir = {"domain": "support", "app_name": "Agent", "business_rules": [], "permissions": [],
          "entities": [{"name": n, "table": t, "fields": [{"name": "name", "type": "string", "nullable": False}]}
                       for n, t in TABLES.items()]
          + [{"name": "Ticket", "table": "tickets", "fields": [{"name": "subject", "type": "string", "nullable": False}]
              + [{"name": fn, "type": "fk", "ref_entity": ref} for fn, ref in REFS.items()]}]}
    _res, app = generate(tmp_path, domain="support", monkeypatch=monkeypatch, ir_override=ir)
    models = (app / "src" / "models.py").read_text()
    assert "ForeignKey('support_staff.id')" in models and "support_staffs" not in models
    code = ("import asyncio, models\nfrom database import engine, Base\n"
            "async def m():\n    async with engine.begin() as c:\n        await c.run_sync(Base.metadata.create_all)\n"
            "asyncio.run(m())\nprint('SCHEMA_OK')\n")
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/s.db", "SECRET_KEY": "k" * 40,
           "ENVIRONMENT": "test", "PYTHONPATH": ""}
    done = subprocess.run([sys.executable, "-c", code], cwd=app / "src", env=env, capture_output=True, text=True,
                          timeout=120)
    assert "SCHEMA_OK" in done.stdout, done.stderr[-1500:]
