"""The two adapters of `fact_repository_port.FactRepository`, and the files one of `FactRepositories`. What may be saved
is `fact_save`'s alone; these load, lock and store."""

__arbor__ = {"ring": "infrastructure"}

import sqlite3
from contextlib import closing

import build_rules
import fact_save
import privacy
import privacy_store
import revision_apply_rules
import revisions
import revisions_store
from fact_entry import REVISION_KEYS, RevisionError
from locations import join_path

_HISTORY = ("SELECT " + ", ".join(REVISION_KEYS) + " FROM fact_revisions WHERE source_key = ? ORDER BY revision")
_LATEST = ("SELECT " + ", ".join(f"r.{k}" for k in REVISION_KEYS) + " FROM fact_revisions r WHERE r.revision = "
           "(SELECT MAX(revision) FROM fact_revisions WHERE source_key = r.source_key)")
_SUBJECTS = "SELECT s.name, p.name FROM subjects s LEFT JOIN subjects p ON p.id = s.parent_id"
_STORED_TEXT = ("SELECT f.source_key, s.name, f.source_quote, "
                "(SELECT group_concat(COALESCE(fs.locator, '') || ' ' || COALESCE(fs.quote, ''), char(10)) "
                "FROM fact_sources fs WHERE fs.fact_id = f.id) "
                "FROM facts f JOIN subjects s ON s.id = f.subject_id WHERE f.source_key IS NOT NULL")


class FileFactRepository:
    """The entry files and the revision log in `data_dir`."""

    def __init__(self, data_dir):
        self._dir = data_dir

    def get(self, source_key):
        history = self.history(source_key)
        return history[-1] if history else None

    def history(self, source_key):
        entries = revisions_store.load_entries(self._dir)
        entry = next((e for e in entries if e["key"] == source_key), None)
        if entry is None:
            return []
        log = revisions_store.read_log(join_path(self._dir, revisions_store.REVISIONS_FILENAME),
                                       revisions_store.entry_base(entries))
        first = revisions.implicit_revision(source_key, entry["entry"], entry["legacy_date"], entry["file"])
        return [first] + [r for _, r in log if r["source_key"] == source_key]

    def append_revision(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        return revisions_store.append_revision(source_key, changes, reason, via, session_id, data_dir=self._dir,
                                               expect=expect, clock=clock)


class FileFactRepositories:
    def in_data_dir(self, data_dir):
        return FileFactRepository(data_dir)


class SqliteFactRepository:
    """A database that is the source of truth: the revision, the fact row and the privacy floor change in one
    transaction. It refuses a database built from files, whose next build would drop the write."""

    def __init__(self, path, rules, rules_path):
        self.path, self._rules, self._rules_path = path, rules, rules_path

    def _connect(self):
        con = sqlite3.connect(self.path, isolation_level=None)
        con.execute("PRAGMA foreign_keys = ON")
        return con

    def get(self, source_key):
        history = self.history(source_key)
        return history[-1] if history else None

    def _snapshot(self, con):
        states = {row[0]: dict(zip(REVISION_KEYS, row)) for row in con.execute(_LATEST)}
        rows = con.execute(_STORED_TEXT).fetchall()
        return fact_save.Snapshot(states, {key: subject for key, subject, _, _ in rows},
                                  {key: {"source_quote": quote, "source_locator": cited}
                                   for key, _, quote, cited in rows},
                                  dict(con.execute(_SUBJECTS)))

    def history(self, source_key):
        with closing(self._connect()) as con:
            return [dict(zip(REVISION_KEYS, row)) for row in con.execute(_HISTORY, (source_key,))]

    def append_revision(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        changes, errors = fact_save.check(changes, reason, via, session_id, expect)
        if errors:
            return revisions.RevisionResult(False, errors)
        try:
            rules = self._rules.load_rules(self._rules_path)     # a bad rules file fails closed
            with closing(self._connect()) as con:
                return self._save(con, rules, source_key, changes, reason, via, session_id, expect, clock)
        except (RevisionError, privacy.PrivacyRulesError, sqlite3.Error) as e:
            return revisions.RevisionResult(False, [str(e)])

    def _save(self, con, rules, source_key, changes, reason, via, session_id, expect, clock):
        con.execute("BEGIN IMMEDIATE")           # closing without COMMIT undoes everything
        if con.execute("PRAGMA application_id").fetchone()[0] != build_rules.LIVE_APPLICATION_ID:
            return revisions.RevisionResult(False, ["this database is built from files; change the fact there"])
        result = fact_save.plan(source_key, changes, reason, via, session_id, expect, self._snapshot(con), rules,
                                clock.now_iso())
        if not result.ok:
            return result
        rev = result.revision
        assert rev is not None          # an ok result always carries one
        ids = dict(con.execute("SELECT source_key, id FROM facts WHERE source_key IS NOT NULL"))
        repository = revisions_store.SqliteRevisionRepository(con)
        repository.insert(ids[source_key], rev)
        repository.write_back(revision_apply_rules.write_back(ids[source_key], rev, ids))
        floor = privacy_store.SqlitePrivacyRepository(con)
        outcome = floor.apply_rules(rules)
        floor.raise_history_of_private_facts()
        if ids[source_key] in {fact_id for fact_id, _ in outcome.raised}:      # report what was stored
            rev = {**rev, "visibility": "private"}
        con.execute("COMMIT")
        return revisions.RevisionResult(True, revision=rev)
