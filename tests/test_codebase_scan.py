"""The scanning tests are only worth what they see (see tests/codebase.py)."""
import pytest

import arch_check
import codebase


def test_the_scan_reaches_the_base_the_steps_and_the_client():
    found = codebase.modules()
    assert {"", "ingest", "client"} == {m.folder for m in found}
    assert not [m for m in found if m.rel.startswith("tests/")]
    assert [m for m in codebase.modules(tests=True) if m.rel == "tests/test_codebase_scan.py"]


def test_the_import_contracts_see_the_same_modules_as_the_scan():
    """The import-linter shadow is built from its own listing; a module missing there is under no contract."""
    mine = {m.name for m in codebase.modules() if m.name != "__init__"}
    assert set(arch_check.top_level_stems(codebase.CODE_ROOT)) == mine


@pytest.mark.parametrize("root", ["docs", "tests/fixtures"])
def test_a_scan_of_the_wrong_folder_fails_loudly(monkeypatch, root):
    monkeypatch.setattr(codebase, "CODE_ROOT", f"{codebase.REPO}/{root}")
    with pytest.raises(AssertionError, match="wrong place"):
        codebase.modules()
