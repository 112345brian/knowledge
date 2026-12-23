"""The two adapters of `fact_repository_port.FactRepository`, and the files one of `FactRepositories`. What may be saved
is `fact_save`'s alone; these load, lock and store."""

__arbor__ = {"ring": "infrastructure"}

import os
import sqlite3
from contextlib import closing, nullcontext

from knowledge.facts import add_fact_store
from knowledge.database import migration_rules
from knowledge.facts import fact_save
from knowledge.database import live_schema_store
from knowledge.privacy import privacy
from knowledge.entities import privacy_store
from knowledge.facts import revision_apply_rules
from knowledge.facts import revisions
from knowledge.facts import revisions_store
from knowledge.subjects import subjects_store
from knowledge.facts.new_fact import DataFileError
from knowledge.facts.fact_entry import REVISION_KEYS, RevisionError
from knowledge.facts.fact_repository_port import (Added, Begun, Fetched, FloorContext, Found, History, Loaded, Published, Recorded,
                                  SubjectTree)
from knowledge.base.locations import FACTS_FILENAME, join_path

_HISTORY = ("SELECT " + ", ".join(REVISION_KEYS) + " FROM fact_revisions WHERE source_key = ? ORDER BY revision")
_LATEST = ("SELECT " + ", ".join(f"r.{k}" for k in REVISION_KEYS) + " FROM fact_revisions r WHERE r.revision = "
           "(SELECT MAX(revision) FROM fact_revisions WHERE source_key = r.source_key)")
_SUBJECTS = "SELECT s.name, p.name FROM subjects s LEFT JOIN subjects p ON p.id = s.parent_id"
_ALIASES = "SELECT s.name, a.alias FROM subject_aliases a JOIN subjects s ON s.id = a.subject_id"
_DEPRECATIONS = ("SELECT s.name, s.deprecated, r.name FROM subjects s "
                 "LEFT JOIN subjects r ON r.id = s.replaced_by_subject_id")
# Each fact as first recorded: what an entry file holds.
_ORIGINALS = ("SELECT f.source_key, s.name AS subject, r.statement, r.notes FROM facts f "
              "JOIN subjects s ON s.id = f.subject_id JOIN fact_revisions r ON r.fact_id = f.id AND r.revision = 1 "
              "ORDER BY f.id")
_STORED_TEXT = ("SELECT f.source_key, s.name, f.source_quote, "
                "(SELECT group_concat(COALESCE(fs.locator, '') || ' ' || COALESCE(fs.quote, ''), char(10)) "
                "FROM fact_sources fs WHERE fs.fact_id = f.id) "
                "FROM facts f JOIN subjects s ON s.id = f.subject_id WHERE f.source_key IS NOT NULL")


def _rows(con, sql):
    cursor = con.execute(sql)
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def _comparable(items, filename, canonical=None):
    """The facts in one fact file's array as a repeat check compares them, the same three fields the database
    answers with. `filename` is what a missing source key is derived from. Give `canonical` for the array new facts
    are added to: the build files its entries under the canonical subject (#43), so the comparison does too."""
    out = []
    for item, key in zip(items, revisions.derive_keys(items, filename)):
        if not (isinstance(item, dict) and isinstance(item.get("subject"), str)
                and isinstance(item.get("statement"), str)):
            continue
        subject = item["subject"].strip()
        if canonical is not None:
            subject = canonical(subject)
        out.append({"subject": subject, "statement": item["statement"], "source_key": key})
    return out


def _recorded_elsewhere(data_dir, facts_file):
    """The facts of every fact file but `facts_file`."""
    out = []
    for name, _ in revisions.ENTRY_FILES:
        path = join_path(data_dir, name)
        if os.path.abspath(path) == os.path.abspath(facts_file):
            continue
        out += _comparable(add_fact_store.read_array(path), name)
    return out


def _latest(history):
    return Fetched(history.ok, history.revisions[-1] if history.revisions else None, history.errors)


class FileFactRepository:
    """The entry files and the revision log in `data_dir`; publishing commits what was written with `git` (a
    PrivateGit). `db` is the built database, for fact ids, sources and the subject tree; `facts_file` is where new
    facts are appended. `guard()` is held around each write and yields why the files may not be written, or None."""

    def __init__(self, data_dir, db=None, git=None, facts_file=None, guard=nullcontext):
        self._dir, self._db, self._git, self._guard = data_dir, db, git, guard
        self._facts = facts_file or join_path(data_dir, FACTS_FILENAME)

    def citekey_problem(self, citekey):
        return add_fact_store.citekey_problem(self._db, citekey)

    def canonical_subject(self, subject):
        return add_fact_store.canonical_subject(self._facts, subject)

    def subject_tree(self):
        parents, known = add_fact_store.subject_tree(self._db)
        if known is not None:
            try:
                known |= add_fact_store.file_subjects(self._facts)
            except DataFileError as e:
                return SubjectTree(problem=str(e))
        return SubjectTree(parents, known)

    def recorded(self):
        try:
            return Recorded(True, _recorded_elsewhere(self._dir, self._facts)
                            + _comparable(add_fact_store.read_array(self._facts), os.path.basename(self._facts),
                                          add_fact_store.canonical_names(self._facts)))
        except (DataFileError, RevisionError) as e:
            return Recorded(False, errors=[str(e)])

    def source_notes(self):
        try:
            notes = revisions_store.existing_entries(self._dir)
        except (RevisionError, OSError) as e:
            return Recorded(False, errors=[str(e)])
        return Recorded(True, [{"source_key": k, "notes": n} for k, n in notes.items()])

    def get(self, source_key):
        return _latest(self.history(source_key))

    def history(self, source_key):
        try:
            return History(True, self._revisions(source_key))
        except (RevisionError, OSError, ValueError) as e:
            return History(False, errors=[str(e)])

    def _revisions(self, source_key):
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
            return FloorContext(rules, revisions_store.subject_parents(self._db))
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
        return Begun(True, _FileChange(self._dir, self._facts, self._git, repo, self._guard), notes, repo=repo)


class _FileChange:
    def __init__(self, data_dir, facts_file, git, repo, guard):
        self._dir, self._facts, self._git, self._repo, self._guard = data_dir, facts_file, git, repo, guard
        self._written: list = []

    def _log(self):
        return join_path(self._dir, revisions_store.REVISIONS_FILENAME)

    def _wrote(self, path):
        if path not in self._written:
            self._written.append(path)

    def append_records(self, records, reject=None):
        with self._guard() as refused:
            return Added(False, errors=[refused]) if refused else self._append_records(records, reject)

    def _append_records(self, records, reject):
        try:
            check = None
            if reject is not None:      # a repeat is a repeat of any recorded fact, whichever file holds it
                recorded = _recorded_elsewhere(self._dir, self._facts)
                canonical = add_fact_store.canonical_names(self._facts)
                seen = 0            # how much of the growing array is already in `recorded`

                def check(existing, record):
                    nonlocal seen
                    recorded.extend(_comparable(existing[seen:], os.path.basename(self._facts), canonical))
                    seen = len(existing)
                    return reject(recorded, record)
            total, rejected = add_fact_store.append_records(self._facts, records, reject=check)
        except (DataFileError, RevisionError) as e:
            return Added(False, errors=[str(e)])
        except OSError as e:
            return Added(False, errors=[f"could not write {self._facts}: {e}"])
        if len(rejected) < len(records):
            self._wrote(self._facts)
        return Added(True, rejected, total)

    def append_revision(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        with self._guard() as refused:
            if refused:
                return revisions.RevisionResult(False, [refused])
            result = revisions_store.append_revision(source_key, changes, reason, via, session_id, data_dir=self._dir,
                                                     expect=expect, clock=clock)
        if result.ok:
            self._wrote(self._log())
        return result

    def publish(self, message):
        where = self._written[0] if self._written else self._log()
        if self._repo is None or not self._written:
            return Published(where)
        commit = None
        try:
            commit = self._git.commit_private_change(list(self._written), message, self._repo)
            return Published(where, commit, self._git.is_detached(self._repo))
        except (self._git.PrivateGitError, OSError) as e:
            return Published(where, commit, problem=f"NOT committed: {e}", detail=str(e))


class FileFactRepositories:
    def __init__(self, git):
        self._git = git

    def open(self, data_dir, db=None, facts_file=None):
        return FileFactRepository(data_dir, db, self._git, facts_file)


class SqliteFactRepository:
    """A database that is the source of truth: the revision, the fact row and the privacy floor change in one
    transaction. It refuses a database built from files, whose next build would drop the write. `ingest(con,
    entry)` inserts one new entry the way a build does (fact, subject, citation, revision 1) without committing, and
    returns why it could not or None; without it the repository cannot add."""

    def __init__(self, path, rules, rules_path, ingest=None):
        self.path, self._rules, self._rules_path, self._ingest = path, rules, rules_path, ingest

    def _read(self, sql, *args):
        with closing(self._connect()) as con:
            return con.execute(sql, args).fetchall()

    def citekey_problem(self, citekey):
        try:
            found = self._read("SELECT 1 FROM sources WHERE citekey = ?", citekey)
        except sqlite3.Error as e:
            return f"could not check --source-citekey against {self.path}: {e}", None
        return (None, None) if found else (f"--source-citekey {citekey!r} not found in sources table", None)

    def canonical_subject(self, subject):
        try:
            aliases: dict = {}
            for name, alias in self._read(_ALIASES):
                aliases.setdefault(name, []).append(alias)
            entries = [{"name": name, "aliases": aliases.get(name, []), "deprecated": bool(deprecated),
                        "replaced_by": replaced_by} for name, deprecated, replaced_by in self._read(_DEPRECATIONS)]
        except sqlite3.Error as e:
            return subject, [], str(e)
        canon, notes, error = subjects_store.check_new_fact(subject, entries)
        return (subject if error else canon), notes, error

    def subject_tree(self):
        try:
            parents = dict(self._read(_SUBJECTS))
        except sqlite3.Error as e:
            return SubjectTree(problem=str(e))
        return SubjectTree(parents, set(parents))

    def _records(self, sql):
        try:
            with closing(self._connect()) as con:
                return Recorded(True, _rows(con, sql))
        except sqlite3.Error as e:
            return Recorded(False, errors=[str(e)])

    def recorded(self):
        return self._records(_ORIGINALS)

    def source_notes(self):
        return self._records(_ORIGINALS)

    def add(self, records, reject=None):
        """New facts in one transaction."""
        if self._ingest is None:
            return Added(False, errors=["this repository was composed without the means to add facts"])
        try:
            rules = self._rules.load_rules(self._rules_path)     # a bad rules file fails closed
            with closing(self._connect()) as con:
                return self._add(con, rules, records, reject)
        except (RevisionError, privacy.PrivacyRulesError, sqlite3.Error, ValueError) as e:
            return Added(False, errors=[str(e)])

    def _add(self, con, rules, records, reject):
        con.execute("BEGIN IMMEDIATE")           # closing without COMMIT undoes everything
        if con.execute("PRAGMA application_id").fetchone()[0] != migration_rules.LIVE_APPLICATION_ID:
            return Added(False, errors=["this database is built from files; change the fact there"])
        first = records[0] if records else {}
        with live_schema_store.writing_as(con, first.get("captured_via") or "add-fact", first.get("session_id")):
            recorded, rejected = _rows(con, _ORIGINALS), []
            for index, entry in enumerate(records):
                reason = reject(recorded, entry) if reject is not None else None
                if reason:
                    rejected.append((index, reason))
                    continue
                problem = self._ingest(con, entry)
                if problem:
                    return Added(False, errors=[problem])
                live_schema_store.record_entry(con, entry)
                recorded.append(entry)
            privacy_store.SqlitePrivacyRepository(con).raise_history_of_private_facts()
        total = con.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
        con.execute("COMMIT")
        return Added(True, rejected, total)

    def _connect(self):
        con = sqlite3.connect(self.path, isolation_level=None)
        con.execute("PRAGMA foreign_keys = ON")
        return con

    def get(self, source_key):
        return _latest(self.history(source_key))

    def _snapshot(self, con):
        states = {row[0]: dict(zip(REVISION_KEYS, row)) for row in con.execute(_LATEST)}
        rows = con.execute(_STORED_TEXT).fetchall()
        return fact_save.Snapshot(states, {key: subject for key, subject, _, _ in rows},
                                  {key: {"source_quote": quote, "source_locator": cited}
                                   for key, _, quote, cited in rows},
                                  dict(con.execute(_SUBJECTS)))

    def history(self, source_key):
        try:
            with closing(self._connect()) as con:
                return History(True, [dict(zip(REVISION_KEYS, row)) for row in con.execute(_HISTORY, (source_key,))])
        except sqlite3.Error as e:
            return History(False, errors=[str(e)])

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
        return Begun(True, _SqliteChange(self), stored_in=str(self.path))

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
        if con.execute("PRAGMA application_id").fetchone()[0] != migration_rules.LIVE_APPLICATION_ID:
            return revisions.RevisionResult(False, ["this database is built from files; change the fact there"])
        result = fact_save.plan(source_key, changes, reason, via, session_id, expect, self._snapshot(con), rules,
                                clock.now_iso())
        if not result.ok:
            return result
        rev = result.revision
        assert rev is not None          # an ok result always carries one
        with live_schema_store.writing_as(con, via, session_id):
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

    def append_records(self, records, reject=None):
        return self._repository.add(records, reject)

    def append_revision(self, source_key, changes, reason, via, session_id=None, expect=None, *, clock):
        return self._repository.save(source_key, changes, reason, via, session_id, expect, clock=clock)

    def publish(self, message):
        return Published(str(self._repository.path))
