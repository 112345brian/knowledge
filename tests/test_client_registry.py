"""The client registry: a client source is data the client directory registers, so adding one changes no base file."""
import types
import codebase
import os

import pytest

from knowledge.build import build_rules
from knowledge.app import client_bootstrap
from knowledge.build.client_registry import ClientRegistry, ClientSource, Input, Step

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def own_source():
    return ClientSource(
        "my_feed", steps=(Step("client/my_feed.py", after="ingest/facts.py", order=5),
                          Step("client/my_feed_links.py", after="client/my_feed.py")),
        schema=("client/my_feed.sql",), inputs=(Input("MY_FEED_JSON", "my-feed-json", required=True),),
        report_tables=("my_feed_rows",), data_files=("my_feed_hints.json",))


def test_a_source_the_client_adds_gets_its_steps_schema_inputs_and_report_tables_without_a_base_change():
    registry = client_bootstrap.registry()
    registry.add(own_source())
    steps = registry.steps_for(("my_feed",))
    assert steps.index("client/my_feed.py") == steps.index("ingest/facts.py") + 1
    assert steps.index("client/my_feed_links.py") == steps.index("client/my_feed.py") + 1
    assert [s for s in steps if not s.startswith("client/")] == list(build_rules.CORE_PIPELINE)
    assert registry.schema_files(("my_feed",)) == ["schema.sql", "client/my_feed.sql"]
    assert registry.missing_inputs(("my_feed",), []) == [("my_feed", "MY_FEED_JSON")]
    assert registry.missing_inputs(("my_feed",), ["MY_FEED_JSON"]) == []
    assert "my_feed_rows" in registry.report_tables(["facts", "my_feed_rows"], build_rules.CORE_REPORT_TABLES)
    assert "my_feed_hints.json" in registry.data_files()
    assert "client/my_feed.py" not in registry.steps_for(())          # not enabled: not run


def test_the_shipped_sources_are_unchanged_by_a_client_addition():
    plain = client_bootstrap.registry()
    extended = client_bootstrap.registry()
    extended.add(own_source())
    for name in plain.names:
        assert extended.steps_for((name,)) == plain.steps_for((name,))
    assert "measurement_metric_link" in plain.personal_fact_keys()


def test_bad_registrations_are_refused():
    registry = ClientRegistry(build_rules.CORE_PIPELINE)
    with pytest.raises(ValueError, match="not a pipeline step"):
        registry.add(ClientSource("x", steps=(Step("client/x.py", after="ingest/nope.py"),)))
    with pytest.raises(ValueError, match="core step"):
        registry.add(ClientSource("y", steps=(Step("ingest/facts.py", after=None),)))
    registry.add(ClientSource("a", steps=(Step("client/s.py", after="ingest/facts.py"),)))
    with pytest.raises(ValueError, match="registered twice"):
        registry.add(ClientSource("a"))
    with pytest.raises(ValueError, match="differently"):
        registry.add(ClientSource("b", steps=(Step("client/s.py", after="ingest/facts.py", order=9),)))

    registry = ClientRegistry(build_rules.CORE_PIPELINE)
    registry.add(ClientSource("a", inputs=(Input("A", "shared"),), tools=()))
    with pytest.raises(ValueError, match="input keys"):
        registry.add(ClientSource("b", inputs=(Input("B", "shared"),)))

    registry = ClientRegistry(build_rules.CORE_PIPELINE)
    registry.add(ClientSource("a", report_tables=("rows",), report_after={"rows": "facts"}))
    with pytest.raises(ValueError, match="report table"):
        registry.add(ClientSource("b", report_tables=("rows",)))


def test_enabled_steps_cannot_disappear_behind_disabled_sources_or_cycle():
    registry = ClientRegistry(build_rules.CORE_PIPELINE)
    registry.add(ClientSource("first", steps=(Step("client/first.py", after="ingest/facts.py"),)))
    registry.add(ClientSource("second", steps=(Step("client/second.py", after="client/first.py"),)))
    with pytest.raises(ValueError, match="disabled or unknown"):
        registry.steps_for(("second",))

    cyclic = ClientRegistry(build_rules.CORE_PIPELINE)
    cyclic.add(ClientSource("loop", steps=(Step("client/a.py", after="client/b.py"),
                                             Step("client/b.py", after="client/a.py"))))
    with pytest.raises(ValueError, match="cycle|not reachable"):
        cyclic.steps_for(("loop",))


def test_client_report_tables_can_keep_the_existing_interleaved_order():
    registry = client_bootstrap.registry()
    tables = registry.report_tables(
        ["sources", "publishers", "metrics", "measurements", "facts", "fact_revisions", "fact_measurements",
         "exercises", "muscle_volume_weekly", "artists", "artist_members", "scrobbles"],
        build_rules.CORE_REPORT_TABLES)
    assert tables == ["sources", "publishers", "metrics", "measurements", "facts", "fact_revisions",
                      "fact_measurements", "exercises", "muscle_volume_weekly", "artists", "artist_members",
                      "scrobbles"]


def test_with_no_client_package_the_build_is_core_only():
    registry = client_bootstrap.registry(plugins=())
    assert registry.names == () and registry.steps_for(()) == list(build_rules.CORE_PIPELINE)


def test_the_installed_client_package_is_found_by_its_entry_point():
    import knowledge_client.bootstrap
    from knowledge.build import local_plugins
    assert knowledge_client.bootstrap in local_plugins.installed_plugins(client_bootstrap.GROUP)


def test_a_plugin_names_its_files_by_a_prefix_that_stands_for_its_folder(tmp_path):
    def register(registry):
        registry.add(ClientSource("mine", steps=(Step("mine/step.py", after="ingest/facts.py"),)))
    plugin = types.SimpleNamespace(register=register, PREFIX="mine", __file__=str(tmp_path / "bootstrap.py"))
    registry = client_bootstrap.registry(plugins=(plugin,))
    assert registry.names == ("mine",) and "mine/step.py" in registry.steps_for(("mine",))
    assert registry.locate("core", "mine/step.py") == (str(tmp_path), "step.py")
    assert registry.locate("core", "ingest/facts.py") == ("core", "ingest/facts.py")


def test_a_plugin_without_register_or_with_a_taken_prefix_is_refused(tmp_path):
    with pytest.raises(AttributeError, match="register"):
        client_bootstrap.registry(plugins=(types.SimpleNamespace(__name__="empty"),))
    two = [types.SimpleNamespace(register=lambda registry: None, __file__=str(tmp_path / d / "b.py")) for d in "ab"]
    with pytest.raises(ValueError, match="prefix"):
        client_bootstrap.registry(plugins=two)


def test_no_base_module_names_a_shipped_client_source():
    """The base asks the registry; the names below live only in client/ (and in the tests and docs)."""
    names = ("concerts_csv", "rym_export_csv", "scrobbles_json", "CONCERTS_CSV", "RYM_EXPORT_CSV", "SCROBBLES_JSON",
             "MUSIC_SOURCES", "bodybuilding.db", "measurement_metric_link", "concerts.py", "measurements.py",
             "link_fact_measurements.py", "music.sql", "measurements.sql", "clean-concerts")
    offenders = []
    for m in codebase.modules():
        if m.folder != "client":
            text = open(m.path, encoding="utf-8").read()
            offenders += [f"{m.rel}: {n}" for n in names if n in text]
    assert offenders == []


def test_data_tables_and_schema_files_for_tables_name_what_a_backup_needs():
    registry = ClientRegistry(build_rules.CORE_PIPELINE)
    registry.add(ClientSource("a", schema=("client/a.sql",), report_tables=("rows_b", "rows_a")))
    registry.add(ClientSource("b", schema=("client/a.sql", "client/b.sql"), report_tables=("rows_a", "other")))
    registry.add(ClientSource("c"))                                    # no tables: contributes nothing
    assert registry.data_tables() == ["other", "rows_a", "rows_b"]      # each once, sorted
    assert registry.schema_files_for_tables([]) == ["schema.sql"]
    assert registry.schema_files_for_tables(["rows_b"]) == ["schema.sql", "client/a.sql"]
    assert registry.schema_files_for_tables(["other"]) == ["schema.sql", "client/a.sql", "client/b.sql"]
    assert registry.schema_files_for_tables(["unknown"]) == ["schema.sql"]
    assert ClientRegistry(build_rules.CORE_PIPELINE).data_tables() == []


def test_a_checkout_whose_entry_point_is_not_registered_is_refused_instead_of_losing_its_sources(monkeypatch):
    """A checkout used without `uv sync`: the code imports, the entry point is unknown. An empty registry would build,
    export and leak-test without any client table and say nothing."""
    from knowledge.build import local_plugins
    monkeypatch.setattr(local_plugins, "entry_points", lambda group: ())
    with pytest.raises(RuntimeError, match="uv sync"):
        client_bootstrap.registry()


def test_without_the_client_package_there_is_nothing_to_miss(monkeypatch):
    from knowledge.build import local_plugins
    monkeypatch.setattr(local_plugins, "entry_points", lambda group: ())
    monkeypatch.setattr(local_plugins, "find_spec", lambda name: None)
    assert client_bootstrap.registry().names == ()
