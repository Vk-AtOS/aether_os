"""KAN-281: learned validators are DATA in the state dir; nothing from a writable dir is ever imported or executed.

The state dir is shared with run dirs and sandboxes. Repair learning used to write validator .py files (first into
the package, where a test run left them in the source tree) and the registry imported every *.py it found.
"""
import importlib
import json
from pathlib import Path

import aether_os
from aether_os.core import repair_learning as rl
from aether_os.core import state_paths
from aether_os.core.validators import registry, run_all_validators
from aether_os.phases.p07b_self_healing.quality_helpers import fix_crud_relative_imports


def test_the_store_lives_in_the_state_dir_not_the_package(tmp_path, monkeypatch):
    monkeypatch.setenv("AETHER_STATE_DIR", str(tmp_path))
    assert state_paths.learned_validators_store() == tmp_path / "knowledge_graph" / "learned_validators.json"
    pkg = Path(aether_os.__file__).resolve().parent
    try:
        assert not importlib.reload(rl)._VALIDATOR_STORE.resolve().is_relative_to(pkg)
    finally:
        monkeypatch.delenv("AETHER_STATE_DIR")
        importlib.reload(rl)


def test_a_repair_records_data_only_and_writes_no_python(tmp_path):
    assert fix_crud_relative_imports("from .models import Task\n") is not None
    entries = json.loads(rl._VALIDATOR_STORE.read_text())
    assert [e["bug_class"] for e in entries] == ["relative_import"] and set(entries[0]) == {
        "bug_class", "domain", "created_at"}
    assert not list(tmp_path.rglob("*.py"))


def test_a_json_entry_rebuilds_a_working_validator(tmp_path):
    rl._VALIDATOR_STORE.write_text(json.dumps([{"bug_class": "relative_import", "domain": "x", "created_at": "t"}]))
    app = tmp_path / "app"
    app.mkdir()
    (app / "crud.py").write_text("from .models import Task\n")
    found = registry.run_auto_generated_validators(str(app))
    assert len(found) == 1 and "relative import detected" in found[0]
    assert run_all_validators(str(app)) == found


def test_a_planted_py_file_in_the_state_dir_is_never_executed(tmp_path):
    marker = tmp_path / "PWNED"
    planted = tmp_path / "validators" / "auto_generated"
    planted.mkdir(parents=True)
    (planted / "evil.py").write_text(f"open({str(marker)!r}, 'w').write('x')\ndef validate(o):\n    return ['evil']\n")
    # even a store entry naming the file (the old format) does not load it
    rl._VALIDATOR_STORE.write_text(json.dumps([{"bug_class": "bare_except", "validator_path": str(planted / "evil.py")},
                                               {"bug_class": "bare_except", "domain": "d", "created_at": "t"}]))
    validators = rl.load_validators()
    assert [v.bug_class.value for v in validators] == ["bare_except"]
    assert "evil" not in registry.run_auto_generated_validators(str(tmp_path)) and not marker.exists()


def test_unknown_bug_class_malformed_oversized_or_symlinked_store_is_ignored(tmp_path, monkeypatch):
    rl._VALIDATOR_STORE.write_text(json.dumps([{"bug_class": "made_up", "domain": "d", "created_at": "t"}]))
    assert rl.load_validators() == []
    rl._VALIDATOR_STORE.write_text("{not json")
    assert rl.load_validators() == []
    rl._VALIDATOR_STORE.write_text(json.dumps([{"bug_class": "bare_except"}] * 20000))
    assert rl.load_validators() == []                       # over the size cap
    real = tmp_path / "real.json"
    real.write_text(json.dumps([{"bug_class": "bare_except", "domain": "d", "created_at": "t"}]))
    link = tmp_path / "link.json"
    link.symlink_to(real)
    monkeypatch.setattr(rl, "_VALIDATOR_STORE", link)
    assert rl.load_validators() == []


def test_a_link_planted_at_the_store_is_replaced_never_written_through(tmp_path):
    target = tmp_path / "elsewhere.txt"
    target.write_text("keep")
    rl._VALIDATOR_STORE.symlink_to(target)
    assert rl.load_validators() == []                       # read with O_NOFOLLOW: the link is not followed
    assert fix_crud_relative_imports("from .models import Task\n") is not None
    assert target.read_text() == "keep" and not rl._VALIDATOR_STORE.is_symlink()
    assert json.loads(rl._VALIDATOR_STORE.read_text())[0]["bug_class"] == "relative_import"


def test_a_link_planted_at_a_temp_name_is_never_used(tmp_path):
    target = tmp_path / "elsewhere.txt"
    target.write_text("keep")
    for name in ("_learned_validators.json.tmp", ".learned_validators.tmp"):
        (tmp_path / name).symlink_to(target)
    assert fix_crud_relative_imports("from .models import Task\n") is not None
    assert target.read_text() == "keep" and len(rl.read_learned_store()) == 1


def test_a_store_dir_that_is_a_link_or_outside_the_state_dir_is_refused(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "linkdir").symlink_to(real)
    monkeypatch.setattr(rl, "_VALIDATOR_STORE", tmp_path / "linkdir" / "store.json")
    assert rl.learn_from_repair(rl.RepairEvent(rl.BugClass.BARE_EXCEPT, "d", "e", "f", "x")) is None
    assert not list(real.iterdir())
    monkeypatch.setattr(rl, "_store_root", lambda: tmp_path / "state")
    monkeypatch.setattr(rl, "_VALIDATOR_STORE", real / "store.json")
    assert rl.learn_from_repair(rl.RepairEvent(rl.BugClass.BARE_EXCEPT, "d", "e", "f", "x")) is None
