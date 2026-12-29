"""The background rebuild: waits for quiet, batches changes into one rebuild, never runs two waiters, never drops a
change that lands while it finishes."""

import contextlib
import os
import plistlib
import threading
import time
from types import SimpleNamespace

import pytest

from knowledge.app import autobuild
from knowledge.autobuild import autobuild_rules as rules
from knowledge.autobuild import autobuild_service
from knowledge.autobuild import autobuild_store
from knowledge.base import locks
from knowledge.base.locations import Locations
from knowledge.autobuild.autobuild_service import AutobuildDeps


class FakeWorld:
    """A clock that only moves when slept, and data whose change times are scripted."""

    def __init__(self, changes=(), slot_free=True, now=1000.0):
        self.t = now
        self.changes = list(changes)          # times at which the data changed
        self.slot_free = slot_free
        self.slept = []
        self.slot_entries = 0
        self.attempt = None

    def last_attempt(self):
        return self.attempt

    def record_attempt(self, started):
        self.attempt = started

    def newest_change(self):
        past = [c for c in self.changes if c <= self.t]
        return max(past) if past else None

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds

    @contextlib.contextmanager
    def waiting_slot(self):
        self.slot_entries += 1
        yield self.slot_free


def builder(rebuild):
    return SimpleNamespace(build=rebuild)


def run(world, rebuild, quiet=90):
    lines = []
    code = autobuild_service.run(AutobuildDeps(world, builder(rebuild)), quiet, lines.append)
    return code, lines


def test_quiet_data_rebuilds_once_without_waiting():
    world = FakeWorld(changes=[500.0])
    builds = []
    code, _ = run(world, lambda: builds.append(world.t) or 0)
    assert code == 0 and builds == [1000.0] and world.slept == []


def test_waits_until_the_data_has_been_quiet():
    world = FakeWorld(changes=[990.0])
    builds = []
    run(world, lambda: builds.append(world.t) or 0)
    assert world.slept == [80.0] and builds == [1080.0]


def test_a_change_while_waiting_extends_the_wait():
    world = FakeWorld(changes=[990.0, 1050.0])
    builds = []
    run(world, lambda: builds.append(world.t) or 0)
    assert builds == [1140.0] and len(builds) == 1


def test_a_change_during_the_rebuild_means_one_more_rebuild():
    world = FakeWorld(changes=[500.0])
    builds = []
    def rebuild():
        builds.append(world.t)
        if len(builds) == 1:
            world.changes.append(world.t)       # a fact added while the first rebuild ran
            world.t += 5
        return 0
    run(world, rebuild)
    assert builds == [1000.0, 1090.0]          # the second waits 90 s from the change at 1000


def test_another_waiter_means_this_one_does_nothing():
    world = FakeWorld(changes=[500.0], slot_free=False)
    builds = []
    code, lines = run(world, lambda: builds.append(1) or 0)
    assert code == 0 and builds == [] and "already waiting" in lines[0]


def test_a_failed_rebuild_is_not_retried():
    world = FakeWorld(changes=[500.0])
    builds = []
    def rebuild():
        builds.append(1)
        world.changes.append(world.t)
        return 3
    code, _ = run(world, rebuild)
    assert code == 3 and builds == [1]


def test_a_change_after_the_last_check_is_not_dropped():
    """The data changes between the holder's last check and its letting go of the slot (another autobuild started
    then would have found the slot taken and exited): the holder goes round again."""
    world = FakeWorld(changes=[500.0])
    builds = []
    real_slot = world.waiting_slot
    @contextlib.contextmanager
    def slot():
        with real_slot() as held:
            yield held
        if world.slot_entries == 1:
            world.changes.append(world.t)       # lands just as the slot is released
    world.waiting_slot = slot
    run(world, lambda: builds.append(world.t) or 0)
    assert len(builds) == 2 and world.slot_entries == 2


def test_missing_data_folder_still_tries_one_rebuild():
    world = FakeWorld(changes=[])
    builds = []
    run(world, lambda: builds.append(1) or 0)
    assert builds == [1]


# ------------------------------------------------------------------ rules

def test_rules_edges():
    assert rules.seconds_until_quiet(None, 10, 90) == 0
    assert rules.seconds_until_quiet(10, 10, 90) == 90
    assert rules.seconds_until_quiet(10, 200, 90) == 0
    assert rules.seconds_until_quiet(10, 10, 0) == 0
    assert rules.changed_since(None, 5) is False
    assert rules.changed_since(5, 5) is True
    assert rules.changed_since(4.9, 5) is False


def test_launch_agent_watches_the_data_and_runs_in_the_background():
    job = rules.launch_agent("x.label", ["/py", "/k.py", "autobuild"], ["/data"], "/log", {"KNOWLEDGE_CONFIG": "/c.toml"})
    assert job["WatchPaths"] == ["/data"] and job["ProgramArguments"][-1] == "autobuild"
    assert job["RunAtLoad"] is False and job["EnvironmentVariables"] == {"KNOWLEDGE_CONFIG": "/c.toml"}
    plistlib.dumps(job)        # a valid plist


# ------------------------------------------------------------------ the adapter

def test_newest_change_sees_edits_additions_and_a_missing_folder(tmp_path):
    world = autobuild_store.LocalAutobuildWorld(str(tmp_path), str(tmp_path / "slot.lock"), str(tmp_path) + ".attempt")
    (tmp_path / "a.json").write_text("{}")
    os.utime(tmp_path, (100, 100))
    os.utime(tmp_path / "a.json", (200, 200))
    assert world.newest_change() == 200
    os.utime(tmp_path / "a.json", (300, 300))
    assert world.newest_change() == 300
    assert autobuild_store.LocalAutobuildWorld(str(tmp_path / "missing"), "x", str(tmp_path) + ".attempt").newest_change() is None


def test_a_client_input_outside_the_data_folder_is_watched_too(tmp_path):
    data, vault = tmp_path / "data", tmp_path / "vault.db"
    data.mkdir()
    vault.write_text("x")
    os.utime(data, (100, 100))
    os.utime(vault, (500, 500))
    locations = Locations(knowledge_db_dir=str(tmp_path), private_data_dir=str(data), config_file="/c.toml",
                          client_inputs={"VAULT_DB": str(vault), "GONE_CSV": str(tmp_path / "gone.csv")})
    world = autobuild_store.LocalAutobuildWorld(str(data), "x", "y", autobuild._input_files(locations))
    assert world.newest_change() == 500

    class Scheduler:
        def install(self, job):
            return job, 0
    job, _ = autobuild.install(locations, Scheduler())
    assert list(job.watch_paths) == [str(data), str(tmp_path / "gone.csv"), str(vault)]


def test_only_one_process_holds_the_waiting_slot(tmp_path):
    path = str(tmp_path / "slot.lock")
    a = autobuild_store.LocalAutobuildWorld(str(tmp_path), path, str(tmp_path) + ".attempt")
    b = autobuild_store.LocalAutobuildWorld(str(tmp_path), path, str(tmp_path) + ".attempt")
    with a.waiting_slot() as first:
        with b.waiting_slot() as second:
            assert first is True and second is False
    with b.waiting_slot() as again:
        assert again is True


def test_try_file_lock_does_not_wait_for_a_blocking_holder(tmp_path):
    path = str(tmp_path / "x.lock")
    with locks.file_lock(path):
        started = time.monotonic()
        with locks.try_file_lock(path) as held:
            assert held is False
        assert time.monotonic() - started < 1


def test_try_file_lock_blocks_a_blocking_waiter_while_held(tmp_path):
    path = str(tmp_path / "x.lock")
    order = []
    with locks.try_file_lock(path) as held:
        assert held
        t = threading.Thread(target=lambda: (locks.file_lock(path).__enter__(), order.append("waiter")))
        t.daemon = True
        t.start()
        time.sleep(0.2)
        order.append("released")
    t.join(5)
    assert order == ["released", "waiter"]


def test_service_runs_against_the_real_adapter(tmp_path):
    (tmp_path / "facts.json").write_text("[]")
    os.utime(tmp_path / "facts.json", (time.time() - 10, time.time() - 10))
    os.utime(tmp_path, (time.time() - 10, time.time() - 10))
    world = autobuild_store.LocalAutobuildWorld(str(tmp_path), str(tmp_path / "slot.lock"), str(tmp_path) + ".attempt")
    builds = []
    code = autobuild_service.run(AutobuildDeps(world, builder(lambda: builds.append(1) or 0)), 0.5)
    assert code == 0 and builds == [1]


def test_the_container_composes_it_against_the_real_ports(tmp_path):
    """The composition root's port check runs at composition: a dependency it does not know fails here, not in
    the launch agent."""
    from knowledge.app import container
    app = container.Container(Locations(knowledge_db_dir=str(tmp_path), private_data_dir=str(tmp_path)))
    assert callable(app.autobuild.run)
    assert isinstance(app.autobuild.deps.builder, autobuild.ScriptBuild)


def test_the_launch_agent_keeps_the_label_installed_machines_already_have():
    """The label names the plist file: a new one would install a second agent beside the one already there and leave
    the old one running. A rename of the modules must not reach it."""
    from knowledge.autobuild import autobuild_rules
    assert autobuild_rules.LAUNCH_AGENT_LABEL == "local.knowledge.autobuild"
