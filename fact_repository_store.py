"""The two adapters of `fact_repository_port.FactRepository`, and the files one of `FactRepositories`. What may be saved
is `fact_save`'s alone; these load, lock and store."""

__arbor__ = {"ring": "infrastructure"}

import os
import sqlite3
from contextlib import closing

import build_rules
import fact_save
import privacy
import privacy_store
import review_store
import revision_apply_rules
import revisions
import revisions_store
import subjects_store
from fact_entry import REVISION_KEYS, RevisionError
from fact_repository_port import Begun, FloorContext, Found, Loaded, Published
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
    """The entry files and the revision log in `data_dir`; publishing commits the log with `git` (a PrivateGit).
    `db` is the built database, for fact ids and the subject tree."""

    def __init__(self, data_dir, db=None, git=None):
        self._dir, self._db, self._git = data_dir, db, git

    def get(self, source_key):
        history = self.history(source_key)
        return history[-1] if history else None

    def history(self, source_key):
        entries = revisions_store.load_entries(self._dir)
        entry = next((e for e in entries if e["key"] == source_key), None)
        if entry is None:
            return []
        log = revisions_store.read_log(self._log(), revisions_store.entry_base(entries))
        first = revisions.implicit_revision(source_key, entry["entry"], entry["legacy_date"], entry["file"])
        return [first] + [r for _, r in log if r["source_key"] == source_key]

    def _log(self):
        return join_path(self._dir, revisions_store.REVISIONS_FILENAME)

    def load(self):
        try:
            return Loaded(True, revisions_store.load_current(self._dir))
        except (RevisionError, OSError, ValueError) as e:
            return Loaded(False, errors=[str(e)])

    def key_for_id(self, fact_id):
        if self._db is None:
            return Found(problem="fact ids need a database to resolve; pass the source_key instead")
        try:
            with revisions_store.connection(self._db) as con:
                row = con.execute("SELECT source_key FROM facts WHERE id = ?", (fact_id,)).fetchone()
        except sqlite3.Error as e:
            return Found(problem=f"could not read the database to resolve fact id {fact_id}: {e}")
        return Found() if row is None else Found(True, row[0])

    def floor_context(self, require_tree):
        if require_tree and self._db is None:
            return FloorContext(problem="lowering to normal needs the built db (for the subject tree the privacy "
                                        "rules apply to); build it, or pass db=")
        try:
            rules = privacy_store.load_rules(join_path(self._dir, privacy.RULES_FILENAME))
        except privacy.PrivacyRulesError as e:
            return FloorContext(problem=f"cannot check the privacy rules: {e}" if require_tree else str(e))
        if self._db is None:
            return FloorContext(rules)
        try:
            return FloorContext(rules, review_store.subject_parents(self._db))
        except sqlite3.Error as e:
            if require_tree:
                return FloorContext(problem=f"cannot read the subject tree from the db: {e} (rebuild it)")
            return FloorContext(rules)          # a missing or odd db only means less context

    def begin(self, publish=True, allow_dirty=False):
        repo, notes = None, []
        if publish:
            try:
                repo = self._git.find_repo(self._dir)
                if repo is None:
                    notes.append(f"{self._dir} is not inside a git repository; the change will not be committed.")
                elif not allow_dirty:
                    self._git.ensure_clean_tree(repo)
            except self._git.PrivateGitError as e:
                return Begun(False, errors=[str(e)])
        return Begun(True, _FileChange(self._dir, self._git, repo), notes)


class _FileChange:
    def __init__(self, data_dir, git, repo):
        self._dir, self._git, self._repo = data_dir, git, repo

    def append_revision(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        return revisions_store.append_revision(source_key, changes, reason, via, session_id, data_dir=self._dir,
                                               expect=expect, clock=clock)

    def publish(self, message):
        log = join_path(self._dir, revisions_store.REVISIONS_FILENAME)
        if self._repo is None:
            return Published(log)
        commit = None
        try:
            commit = self._git.commit_private_change([log], message, self._repo)
            return Published(log, commit, self._git.is_detached(self._repo))
        except (self._git.PrivateGitError, OSError) as e:
            return Published(log, commit, problem=f"NOT committed: {e}")


class FileFactRepositories:
    def __init__(self, git):
        self._git = git

    def open(self, data_dir, db=None):
        return FileFactRepository(data_dir, db, self._git)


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

    def load(self):
        try:
            with closing(self._connect()) as con:
                return Loaded(True, self._snapshot(con))
        except sqlite3.Error as e:
            return Loaded(False, errors=[str(e)])

    def key_for_id(self, fact_id):
        try:
            with closing(self._connect()) as con:
                row = con.execute("SELECT source_key FROM facts WHERE id = ?", (fact_id,)).fetchone()
        except sqlite3.Error as e:
            return Found(problem=f"could not read the database to resolve fact id {fact_id}: {e}")
        return Found() if row is None else Found(True, row[0])

    def floor_context(self, require_tree):
        try:
            rules = self._rules.load_rules(self._rules_path)
            with closing(self._connect()) as con:
                return FloorContext(rules, dict(con.execute(_SUBJECTS)))
        except (privacy.PrivacyRulesError, sqlite3.Error) as e:
            return FloorContext(problem=f"cannot check the privacy rules: {e}")

    def begin(self, publish=True, allow_dirty=False):
        """A save is its own transaction and there is nothing to commit afterwards."""
        return Begun(True, _SqliteChange(self))

    def save(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        """One revision in one transaction."""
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


class _SqliteChange:
    def __init__(self, repository):
        self._repository = repository

    def append_revision(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        return self._repository.save(source_key, changes, reason, via, session_id, expect, clock=clock)

    def publish(self, message):
        return Published(str(self._repository.path))
