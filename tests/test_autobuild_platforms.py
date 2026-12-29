"""`know autobuild --install` on each platform, and the other places the code depends on the operating system.

Every platform's installer is driven here with a fake command runner and temporary folders, so all of them are checked
on any machine. None of this proves the real launchd, systemd or Task Scheduler accepts the result."""
import ast
import plistlib

import codebase
import pytest

from knowledge.autobuild import autobuild_rules as rules
from knowledge.autobuild import autobuild_service
from knowledge.autobuild import autobuild_store as store
from test_autobuild import FakeWorld


class FakeBuilder:
    def __init__(self, code=0):
        self.built, self._code = [], code

    def build(self):
        self.built.append(1)
        return self._code


class Commands:
    """Stands in for the command runner: records each argv and answers with the next exit code (default 0)."""

    def __init__(self, *codes):
        self.calls, self._codes = [], list(codes)

    def __call__(self, argv):
        self.calls.append(list(argv))
        return self._codes.pop(0) if self._codes else 0


def job(tmp_path, python="/venv/bin/python"):
    return rules.AutobuildJob(python=python, watch_paths=(str(tmp_path / "my data"),),
                              environment={"KNOWLEDGE_CONFIG": str(tmp_path / "con fig.toml")})


def test_macos_writes_the_launch_agent_and_loads_it(tmp_path):
    run = Commands()
    path, code = store.LaunchdScheduler(str(tmp_path / "home"), run, uid=501).install(job(tmp_path))
    assert code == 0 and path.endswith("LaunchAgents/local.knowledge.autobuild.plist".replace("/", store.os.sep))
    with open(path, "rb") as f:
        written = plistlib.load(f)
    assert written["ProgramArguments"] == ["/venv/bin/python", "-P", "-m", "knowledge", "autobuild"]
    assert written["WatchPaths"] == [str(tmp_path / "my data")]
    assert run.calls == [["launchctl", "bootout", "gui/501/local.knowledge.autobuild"],
                         ["launchctl", "bootstrap", "gui/501", path]]


def test_linux_writes_a_path_unit_and_a_service_and_enables_the_watch(tmp_path):
    run = Commands()
    scheduler = store.SystemdScheduler(str(tmp_path / "config"), str(tmp_path / "state"), run)
    posix = rules.AutobuildJob("/venv/bin/python", ["/home/a/my data"], {"KNOWLEDGE_CONFIG": "/home/a/con fig.toml"})
    path, code = scheduler.install(posix)          # fixed paths: a unit escapes the backslashes of a Windows one
    units = tmp_path / "config" / "systemd" / "user"
    watch = (units / "knowledge-autobuild.path").read_text(encoding="utf-8")
    service = (units / "knowledge-autobuild.service").read_text(encoding="utf-8")
    assert code == 0 and path == str(units / "knowledge-autobuild.path")
    assert "PathChanged=/home/a/my data\n" in watch and "WantedBy=default.target" in watch
    assert 'ExecStart="/venv/bin/python" "-P" "-m" "knowledge" "autobuild"\n' in service
    assert 'Environment="KNOWLEDGE_CONFIG=/home/a/con fig.toml"\n' in service
    assert f"StandardOutput=append:{tmp_path / 'state' / 'knowledge' / 'autobuild.log'}\n" in service
    assert (tmp_path / "state" / "knowledge").is_dir()
    assert run.calls == [["systemctl", "--user", "daemon-reload"],
                         ["systemctl", "--user", "enable", "knowledge-autobuild.path"],
                         ["systemctl", "--user", "restart", "knowledge-autobuild.path"]]


def test_linux_stops_at_the_first_command_that_fails(tmp_path):
    run = Commands(1)
    assert store.SystemdScheduler(str(tmp_path), str(tmp_path), run).install(job(tmp_path))[1] == 1
    assert len(run.calls) == 1


def test_systemd_values_keep_their_specifier_and_variable_characters_literally():
    units = rules.systemd_units(["/p/%h/$x/py", 'a"b\\c'], ["/d/100%", "/in/vault.db"], "/l/o", {"K": "50%$v"})
    service, watch = units["knowledge-autobuild.service"], units["knowledge-autobuild.path"]
    assert 'ExecStart="/p/%%h/$$x/py" "a\\"b\\\\c"\n' in service
    assert 'Environment="K=50%%$v"\n' in service and "PathChanged=/d/100%%\n" in watch
    assert "PathChanged=/in/vault.db\nPathModified=/in/vault.db\n" in watch


def test_a_line_break_in_a_systemd_value_is_refused():
    with pytest.raises(ValueError, match="line break"):
        rules.systemd_units(["py"], ["/d\nExecStart=evil"], "/log", {})


def test_windows_writes_a_launcher_and_schedules_it_every_two_minutes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)                        # relative folders: the temp path alone would pass the task limit
    run = Commands()
    scheduler = store.TaskScheduler("local app data", run)
    path, code = scheduler.install(job(tmp_path, python=store.os.path.join("Scripts", "python.exe")))
    launcher = store.os.path.join("local app data", "knowledge", "autobuild.pyw")
    assert code == 0 and path == launcher and (tmp_path / launcher).is_file()
    (argv,) = run.calls
    assert argv[:8] == ["schtasks", "/Create", "/F", "/TN", "knowledge-autobuild", "/SC", "MINUTE", "/MO"]
    assert argv[8:] == ["2", "/TR", f'"{store.os.path.join("Scripts", "pythonw.exe")}" "{launcher}"']


def test_the_windows_launcher_runs_one_check_with_the_config_and_logs_it(tmp_path, monkeypatch):
    import subprocess
    seen = {}

    def call(argv, **kwargs):
        seen.update(argv=argv, env=kwargs["env"], log=kwargs["stdout"].name)
        return 3

    text = rules.windows_launcher(["C:\\x\\python.exe", "-m", "knowledge"], str(tmp_path / "a.log"),
                                  {"KNOWLEDGE_CONFIG": "C:\\it's\\config.toml"})
    monkeypatch.setattr(subprocess, "call", call)
    with pytest.raises(SystemExit) as exit_:
        exec(compile(text, "autobuild.pyw", "exec"), {})
    assert exit_.value.code == 3
    assert seen["argv"] == ["C:\\x\\python.exe", "-m", "knowledge"] and seen["log"] == str(tmp_path / "a.log")
    assert seen["env"]["KNOWLEDGE_CONFIG"] == "C:\\it's\\config.toml"


def test_a_task_command_too_long_for_schtasks_is_refused(tmp_path):
    with pytest.raises(ValueError, match="261"):
        store.TaskScheduler(str(tmp_path / ("d" * 200)), Commands()).install(job(tmp_path, python="C:\\" + "p" * 80 + "\\python.exe"))


@pytest.mark.parametrize("platform, kind", [("darwin", store.LaunchdScheduler), ("linux", store.SystemdScheduler),
                                            ("win32", store.TaskScheduler)])
def test_each_platform_gets_its_own_scheduler(platform, kind):
    assert isinstance(store.scheduler_for(platform, {}), kind)


def test_another_platform_is_refused_with_what_to_do_instead():
    with pytest.raises(ValueError, match="know autobuild --if-changed"):
        store.scheduler_for("freebsd14", {})


def test_a_missing_scheduler_program_is_an_explanation_not_a_traceback(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("systemctl")
    monkeypatch.setattr(store.subprocess, "run", missing)
    with pytest.raises(ValueError, match="systemctl"):
        store.run_command(["systemctl", "--user", "daemon-reload"])


# ------------------------------------------------------------------ the poll mode Windows uses


def deps(world, builder):
    return autobuild_service.AutobuildDeps(world, builder)


def test_a_poll_does_nothing_when_the_data_has_not_changed_since_the_last_attempt():
    world = FakeWorld(changes=[500.0])
    world.attempt = 600.0
    builder = FakeBuilder()
    assert autobuild_service.run(deps(world, builder), 90.0, only_if_changed=True) == 0
    assert builder.built == []


@pytest.mark.parametrize("last_attempt", [None, 400.0])
def test_a_poll_rebuilds_after_a_change_and_remembers_the_attempt_even_when_it_fails(last_attempt):
    world = FakeWorld(changes=[500.0])
    world.attempt = last_attempt
    builder = FakeBuilder(code=1)
    assert autobuild_service.run(deps(world, builder), 90.0, only_if_changed=True) == 1
    assert len(builder.built) == 1 and world.attempt is not None and world.attempt > 500.0
    autobuild_service.run(deps(world, builder), 90.0, only_if_changed=True)
    assert len(builder.built) == 1


def test_the_attempt_is_kept_between_processes(tmp_path):
    first = store.LocalAutobuildWorld(str(tmp_path), str(tmp_path / "slot"), str(tmp_path / "attempt"))
    assert first.last_attempt() is None
    first.record_attempt(123.5)
    again = store.LocalAutobuildWorld(str(tmp_path), str(tmp_path / "slot"), str(tmp_path / "attempt"))
    assert again.last_attempt() == 123.5
    (tmp_path / "attempt").write_text("garbage", encoding="utf-8")
    assert again.last_attempt() is None


# ------------------------------------------------------------------ text is read and written the same everywhere


def _calls():
    for module in codebase.modules():
        for node in ast.walk(ast.parse(open(module.path, encoding="utf-8").read())):
            if isinstance(node, ast.Call):
                yield module.rel, node


def _keyword(node, name):
    return next((k.value for k in node.keywords if k.arg == name), None)


def _text_write(node):
    """The call opens a file to write or replace text (not append, not binary)."""
    func = ast.unparse(node.func)
    if func not in ("open", "os.fdopen", "io.open") or len(node.args) < 2:
        return False
    mode = node.args[1]
    return isinstance(mode, ast.Constant) and mode.value[0] in "wx" and "b" not in mode.value


def test_every_text_file_write_says_how_lines_end():
    """Without `newline=` Windows writes CRLF, so the data files in git would change on every write there."""
    found = [f"{rel}:{node.lineno}" for rel, node in _calls() if _text_write(node) and _keyword(node, "newline") is None]
    assert found == []


def test_every_program_read_as_text_names_its_encoding():
    """`text=True` alone decodes with the locale's code page, which on Windows cannot read non-ASCII git output."""
    found = [f"{rel}:{node.lineno}" for rel, node in _calls()
             if _keyword(node, "text") is not None and ast.unparse(node.func).startswith("subprocess.")
             and _keyword(node, "encoding") is None]
    assert found == []


def test_output_is_utf8_on_windows_even_when_redirected(monkeypatch):
    import io
    from knowledge.base import console
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(console.sys, "stdout", stream)
    monkeypatch.setattr(console.sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="cp1252"))
    env = {}
    console.use_utf8("nt", env)
    print("\u2192", file=stream, flush=True)
    assert raw.getvalue().startswith("\u2192".encode()) and env == {"PYTHONIOENCODING": "utf-8"}
    console.use_utf8("posix", other := {})
    assert other == {}


# ------------------------------------------------------------------ what the scheduled job runs


def test_python_dash_m_knowledge_prepares_the_console_like_the_know_command(monkeypatch):
    """The scheduled job runs `python -m knowledge`, not the `know` script."""
    import runpy
    from knowledge.app import cli_main, container
    done = []
    monkeypatch.setattr(container.Container, "prepare_console", lambda: done.append("console"))
    monkeypatch.setattr(cli_main, "main", lambda argv=None: done.append("main") or 0)
    with pytest.raises(SystemExit) as exit_:
        runpy.run_module("knowledge", run_name="__main__")
    assert exit_.value.code == 0 and done == ["console", "main"]


def test_the_job_keeps_the_scheduler_s_current_folder_off_the_import_path(tmp_path):
    """systemd starts a user service in the home folder, where a stray `knowledge.py` would shadow the package."""
    assert job(tmp_path).program("--if-changed") == ["/venv/bin/python", "-P", "-m", "knowledge", "autobuild",
                                                     "--if-changed"]
