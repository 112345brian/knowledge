"""Adapter for `switch_back_port.SwitchBackStore`. Infrastructure ring (tach layer `infrastructure`). The builds, the
normal database outputs and the writers' lock are handed in by the composition root.

A fact added since the switch is written to general_facts.json as the entry it was added from (`added_entries`); a
later revision goes to fact_revisions.jsonl; entities.json and subjects.json are rewritten from their tables; and an
entry filed under a subject that has since been renamed or merged is filed under its new name.
"""

__arbor__ = {"ring": "infrastructure"}

import contextlib
import dataclasses
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing

from knowledge.facts import add_fact_store
from knowledge.build import build_rules
from knowledge.database import migration_rules
from knowledge.cutover import compare_store
from knowledge.entities import entities_store
from knowledge.entities import entity_repository_store
from knowledge.base import locks
from knowledge.facts import revisions
from knowledge.subjects import subject_repository_store
from knowledge.subjects import subjects_store
from knowledge.database.snapshot_store import SqliteSnapshots
from knowledge.facts.fact_entry import ENTRY_FILES, REVISION_KEYS, Revision
from knowledge.base.locations import FACTS_FILENAME, REVISIONS_FILENAME
from knowledge.base.private_git_port import PrivateGit, PrivateGitError
from knowledge.cutover.switch_back_port import SwitchBackError


def _read_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_text(path, text):
    partial = path + ".partial"
    with open(partial, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    locks.replace_file(partial, path)


class SwitchBackFiles:
    """`build_for(locations)` is the build use case for other locations; `outputs` writes the normal database."""

    def __init__(self, locations, build_for, outputs, files, write_lock, git: PrivateGit, emit=lambda line: None):
        self._locations, self._build_for, self._outputs, self._files = locations, build_for, outputs, files
        self._write_lock, self._git, self._emit = write_lock, git, emit

    @contextlib.contextmanager
    def locked(self):
        """The writers' lock, then the rebuild lock that live writes hold."""
        with locks.file_lock(self._write_lock), locks.file_lock(locks.lock_path(self._locations.db_path)):
            yield

    def _marked(self):
        return self._files.application_id(self._locations.db_path) == migration_rules.LIVE_APPLICATION_ID

    def interrupted(self):
        """The database is already a build, and only the marker beside it says otherwise."""
        marker = self._locations.live_markers[1]
        if not os.path.exists(marker) or not os.path.exists(self._locations.db_path) or self._marked():
            return False
        try:
            return bool(_read_json(marker, {}).get("returning"))
        except (ValueError, OSError):
            return False

    def finish(self):
        """Remove the marker beside the database."""
        self._files.remove_if_exists(self._locations.live_markers[1])

    def require_live(self):
        """The database is the truth and the data directory is committed."""
        if not self._marked():
            raise SwitchBackError("the database is not the source of truth; there is nothing to go back from")
        try:
            repo = self._git.find_repo(self._locations.data_dir)
            if repo is None:
                raise SwitchBackError(f"{self._locations.data_dir} is not in a git repository")
            self._git.ensure_clean_tree(repo)
        except PrivateGitError as e:
            raise SwitchBackError(str(e)) from e

    def draft(self):
        """A copy of the data directory."""
        draft = os.path.join(tempfile.mkdtemp(prefix="knowledge-switch-back-"), "data")
        shutil.copytree(str(self._locations.data_dir), draft, symlinks=True)
        return draft

    def write_changes(self, draft):
        """Facts, revisions, entities, subjects and new subject names, in that order."""
        db = self._locations.db_path
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
            return {"facts added": self._add_facts(con, draft), "revisions": self._add_revisions(con, draft),
                    "entity files": self._entities(draft), "subject files": self._subjects(con, draft),
                    "entries refiled": self._refile(con, draft)}

    def _add_facts(self, con, draft):
        path = os.path.join(draft, FACTS_FILENAME)
        have = {e.get("source_key") for e in _read_json(path, [])}
        entries = [json.loads(text) for key, text in
                   con.execute("SELECT source_key, entry_json FROM added_entries ORDER BY rowid") if key not in have]
        if entries:
            add_fact_store.append_records(path, entries)
        return len(entries)

    def _add_revisions(self, con, draft):
        path = os.path.join(draft, REVISIONS_FILENAME)
        text = ""
        if os.path.exists(path):
            with open(path, encoding="utf-8", newline="") as f:
                text = f.read()
        have = {(r["source_key"], r["revision"]) for r in (json.loads(x) for x in text.splitlines() if x.strip())}
        columns = ", ".join(REVISION_KEYS)
        new = [dict(zip(REVISION_KEYS, row)) for row in
               con.execute(f"SELECT {columns} FROM fact_revisions WHERE revision > 1 ORDER BY id")]
        lines = [Revision(r).log_line() for r in new if (r["source_key"], r["revision"]) not in have]
        if lines:
            if text and not text.endswith("\n"):
                text += "\n"
            _write_text(path, text + "".join(line + "\n" for line in lines))
        return len(lines)

    def _entities(self, draft):
        path = self._locations.entities_file(draft)
        stored = entity_repository_store.read_database(self._locations.db_path)
        current = entity_repository_store.read_file(path) or []
        if sorted(current, key=lambda e: e.id) == sorted(stored, key=lambda e: e.id):
            return 0
        entities_store.save([e.to_dict() for e in stored], path)
        return 1

    def _subjects(self, con, draft):
        path = self._locations.subjects_file(draft)
        before = subjects_store.read_file(path) or []
        named = {s["name"] for s in before}
        listed = {r[0] for r in con.execute("SELECT name FROM subjects WHERE listed = 1")}
        entries = [e for e in subject_repository_store.read_entries(con)
                   if e["name"] in listed or e["name"] in named or e["parent"] or e["description"]
                   or e["aliases"] or e["deprecated"]]
        wanted = subjects_store.parse({"version": subjects_store.VERSION, "subjects": entries}, path)
        if sorted(before, key=lambda s: s["name"]) == sorted(wanted, key=lambda s: s["name"]):
            return 0
        subjects_store.save(wanted, path)
        return 1

    def _refile(self, con, draft):
        old = subjects_store.read_file(self._locations.subjects_file(str(self._locations.data_dir))) or []
        known = {alias for subject in old for alias in subject["aliases"]}
        renamed = {alias: name for alias, name in con.execute(
            "SELECT a.alias, s.name FROM subject_aliases a JOIN subjects s ON s.id = a.subject_id") if alias not in known}
        count = 0
        for name in [f for f, _ in ENTRY_FILES]:
            path = os.path.join(draft, name)
            entries = _read_json(path, [])
            keys = revisions.derive_keys(entries, name)     # before any change: a key without one comes from the subject
            moved = [(e, key) for e, key in zip(entries, keys) if e.get("subject") in renamed]
            for entry, key in moved:
                entry["source_key"], entry["subject"] = key, renamed[entry["subject"]]
            if moved:
                _write_text(path, json.dumps(entries, indent=2, ensure_ascii=False) + "\n")
            count += len(moved)
        return count

    def build(self, draft):
        """A build from the copy."""
        build = self._build_for(dataclasses.replace(self._locations, private_data_dir=draft))
        path, _steps = build.build_to_temp(os.path.dirname(draft), self._emit)
        return path

    def differences(self, built):
        """The database against the build."""
        return compare_store.differences(self._locations.db_path, built)

    def exposed(self, built):
        """What the database keeps private and the build would show or lose."""
        return compare_store.exposed(self._locations.db_path, built)

    def commit_files(self, draft, record):
        """The changed files, without the data marker."""
        data = str(self._locations.data_dir)
        data_marker, db_marker = self._locations.live_markers
        changed = []
        for name in (FACTS_FILENAME, REVISIONS_FILENAME, os.path.basename(self._locations.entities_file()),
                     os.path.basename(self._locations.subjects_file()), *[f for f, _ in ENTRY_FILES]):
            source, target = os.path.join(draft, name), os.path.join(data, name)
            if not os.path.exists(source):
                continue
            with open(source, "rb") as f:
                new = f.read()
            old = None
            if os.path.exists(target):
                with open(target, "rb") as f:
                    old = f.read()
            if new != old and target not in changed:
                _write_text(target, new.decode("utf-8"))
                changed.append(target)
        if os.path.exists(data_marker):
            os.remove(data_marker)
            changed.append(data_marker)
        try:
            repo = self._git.find_repo(data)
            if not changed:
                return self._git.describe_repo(data)["commit"]
            return self._git.commit_private_change(changed, "switch back: the files are the source of truth", repo)
        except PrivateGitError as e:
            raise SwitchBackError(f"the files were written to {data} but not committed ({e}); commit them, then run "
                                  "`db switch-back` again") from e

    def keep_previous(self, stamp):
        """The live database, copied aside."""
        directory = str(self._locations.snapshot_dir)
        path = os.path.join(directory, f"before-switch-back-{stamp}.db")
        SqliteSnapshots(self._locations.db_path, directory).copy_new(self._locations.db_path, path)
        return path

    def replace_database(self):
        """Build from the committed files, then swap."""
        build = self._build_for(self._locations)
        path, _steps = build.build_to_temp(str(self._locations.db_dir), self._emit)
        marker = self._locations.live_markers[1]
        try:
            _write_text(marker, json.dumps({"returning": True}) + "\n")
            locks.replace_file(path, self._locations.db_path)
        finally:
            build_rules.remove_db_files(self._files.remove_if_exists, path)
        self._files.remove_if_exists(marker)
        try:
            self._outputs.build_normal(self._locations.db_path, self._locations.db_dir)
        except Exception as e:
            self._outputs.discard_normal(self._locations.db_dir)
            return f"knowledge-normal.db could not be built and was removed (run `know build`): {e}"
        return None

    def discard(self, draft, built):
        """Remove the copy and the trial build."""
        shutil.rmtree(os.path.dirname(draft), ignore_errors=True)
