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
    mine = {m.name for m in codebase.modules() if not m.name.startswith("__")}
    assert set(arch_check.top_level_stems(codebase.CODE_ROOT)) == mine


@pytest.mark.parametrize("root", ["docs", "tests/fixtures"])
def test_a_scan_of_the_wrong_folder_fails_loudly(monkeypatch, root):
    monkeypatch.setattr(codebase, "CODE_ROOT", f"{codebase.REPO}/{root}")
    with pytest.raises(AssertionError, match="wrong place"):
        codebase.modules()


def test_a_scan_sees_through_the_package_name():
    tree = codebase.parse("from knowledge.privacy import privacy, privacy_store as i\nfrom knowledge.ingest import facts\n"
                          "import knowledge.client.music_store\nfrom knowledge.base.ids import x\n")
    first, second, third, fourth = tree.body
    assert [(a.name, a.asname) for a in first.names] == [("privacy", None), ("privacy_store", "i")]
    assert (second.module, third.names[0].name, fourth.module) == ("ingest", "client.music_store", "ids")
