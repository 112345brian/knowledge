"""Adapter for the fact revision log (#30): the entry files, the log file and its lock, the clock and
the db. The rules (keys, freshness, record shape, the next revision) are in `revisions`, the domain;
this module reads and writes, and calls them.

API (the Typer `history` / `show --as-of` commands are thin callers):
    append_revision(source_key, changes, reason, via, session_id=None)  -> revisions.RevisionResult
    get_history(db, fact_id | source_key)                               -> [revision dict, ...]
    get_fact_as_of(db, fact_id | source_key, "YYYY-MM-DD")              -> revision dict | None

Nothing here reads paths.py at import time (defaults resolve lazily), so tests can point every
function at a temp directory.
"""

__arbor__ = {"ring": "infrastructure"}

import contextlib
import json
import os
import sqlite3
import stat
import uuid
from typing import Mapping, Sequence, Tuple

from knowledge.base import build_records as r
from knowledge.facts import fact_save
from knowledge.base import locks
from knowledge.privacy import privacy
from knowledge.entities import privacy_store
from knowledge.facts import revision_apply_rules
from knowledge.facts import revision_apply_service
from knowledge.facts import revisions
from knowledge.subjects import subjects_store
from knowledge.facts.revisions import ENTRY_FILES, REVISIONS_FILENAME, REVISION_KEYS, RevisionError, RevisionResult
from knowledge.base.locations import join_path

_INSERT_REVISION_SQL = (
    "INSERT INTO fact_revisions (fact_id, " + ", ".join(REVISION_KEYS) + ") VALUES (?, "
    + ", ".join("?" for _ in REVISION_KEYS) + ")"
)
# The facts row a revision sets: the rules' STATE_FIELDS, one `col = ?` each, in that order.
_WRITE_BACK_SQL = ("UPDATE facts SET " + ", ".join(f"{c} = ?" for c in revision_apply_rules.STATE_FIELDS)
                   + " WHERE id = ?")
# A citation stores the entry's quote too: correcting the fact's quote corrects that copy (never another citation's).
_CITED_QUOTE_SQL = ("UPDATE fact_sources SET quote = ? WHERE fact_id = ? "
                    "AND quote = (SELECT source_quote FROM facts WHERE id = fact_sources.fact_id)")
_FIRST_COLUMNS = ("changed_at", "freshness", *revisions.LEGACY_INHERITED)
_FIRST_REVISIONS_SQL = ("SELECT source_key, " + ", ".join(_FIRST_COLUMNS) + " FROM fact_revisions WHERE revision = 1")


def read_array(path):
    try:
        with locks.open_retrying(path, encoding="utf-8") as f:
            items = json.load(f)
    except json.JSONDecodeError as e:
        raise RevisionError(f"{path} is not valid JSON ({e})") from e
    return revisions.check_array(items, path)


def load_entries(data_dir):
    """Every fact entry in the data files, in file order, as dicts
    {file, index, key, entry, legacy_date}. Missing files are skipped. A duplicate key fails."""
    files = []
    for name, legacy_date in ENTRY_FILES:
        path = join_path(data_dir, name)
        if os.path.exists(path):
            files.append((name, legacy_date, read_array(path)))
    return revisions.collect_entries(files)


def insert_revision_row(cur, fact_id, rev):
    """One revision snapshot into `fact_revisions`; `cur` is a connection or a cursor (the fact ingest passes
    its connection). The foundation's `RevisionRepository.insert` is this."""
    SqliteRevisionRepository(cur).insert(fact_id, rev)


def entry_base(entries):
    """{source_key: the original state of its inherited-by-legacy-lines fields} for `entries` (load_entries)."""
    out = {}
    for e in entries:
        snap = revisions.implicit_revision(e["key"], e["entry"], e["legacy_date"], e["file"])
        out[e["key"]] = {f: snap[f] for f in revisions.LEGACY_INHERITED}
    return out


def read_log(path, base=None):
    """Parse the log: [(line_number, record)]. Blank lines are skipped. A line that is not a
    valid record raises RevisionError naming `path:line`. Missing file == empty log. `base` is
    {source_key: the fact's original state} and supplies the fields a pre-#39 line lacks (see
    revisions.parse_log); callers that hold the entries or the db pass it."""
    if not os.path.exists(path):
        return []
    with locks.open_retrying(path, encoding="utf-8") as f:
        return revisions.parse_log(f, path, base)


def atomic_write_text(path, text):
    """Write `text` to `path` via a temp file + os.replace (a crash leaves the old or the new
    file, never half). Keeps the file's mode; a new file gets the umask default."""
    # mode 0o666 at creation: the kernel applies the umask (os.umask(0) would change it process-wide)
    tmp = f"{os.path.abspath(path)}.{uuid.uuid4().hex}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(path):
            os.chmod(tmp, stat.S_IMODE(os.stat(path).st_mode))
        locks.replace_file(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def load_current(data_dir):
    """Every fact as the files hold it, for reading: unlike `load_snapshot` (a save's view) it neither validates
    the log's sequence nor needs subjects.json to be readable. Raises RevisionError or OSError."""
    entries = load_entries(data_dir)
    states = {e["key"]: revisions.implicit_revision(e["key"], e["entry"], e["legacy_date"], e["file"])
              for e in entries}
    for _, rec in read_log(join_path(data_dir, REVISIONS_FILENAME), entry_base(entries)):
        if rec["source_key"] in states:
            states[rec["source_key"]] = rec
    try:
        listed = subjects_store.read_file(subjects_store.data_path(data_dir)) or []
    except subjects_store.SubjectsError:
        listed = []
    return _snapshot(entries, states, listed)


def _snapshot(entries, states, listed):
    subjects = {}
    for e in entries:
        name = e["entry"].get("subject")
        subjects[e["key"]] = subjects_store.canonical(name, listed)[0] if isinstance(name, str) else None
    return fact_save.Snapshot(states, subjects, {e["key"]: e["entry"] for e in entries},
                              {s["name"]: s["parent"] for s in listed})


def load_snapshot(data_dir, revisions_path=None):
    """Every fact as the files hold it, with the subject tree of subjects.json. Raises RevisionError,
    subjects_store.SubjectsError or OSError."""
    revisions_path = join_path(data_dir, REVISIONS_FILENAME) if revisions_path is None else revisions_path
    entries = load_entries(data_dir)
    states = revisions.latest_states(entries, read_log(revisions_path, entry_base(entries)), revisions_path)
    listed = subjects_store.read_file(subjects_store.data_path(data_dir)) or []
    return _snapshot(entries, states, listed)


def append_revision(source_key, changes, reason, via, session_id=None, data_dir=None, revisions_path=None, expect=None, *, clock):
    """Append one revision to a fact: locked, validated, atomic. Never raises for bad input and
    never touches the original entry files; returns RevisionResult(ok, errors, revision).

    `changes` maps mutable field names to new values; unchanged fields are carried over from
    the fact's current state, so the stored line is always a full snapshot. A call that
    changes nothing is refused (it would only add noise to the history).

    `expect` (optional dict of mutable field -> value) is a precondition checked under the same
    lock as the write: if the fact's current state differs, nothing is written and the result is
    not ok with error "precondition failed: ...". review.approve uses it so a fact that was
    retracted by another process between the check and the write is never silently re-activated."""
    if data_dir is None:
        raise ValueError("append_revision needs the data dir the entry files and the revision log live in")
    revisions_path = join_path(data_dir, REVISIONS_FILENAME) if revisions_path is None else revisions_path
    changes, errors = fact_save.check(changes, reason, via, session_id, expect)
    if errors:
        return RevisionResult(False, errors)
    try:
        with locks.file_lock(locks.lock_path(revisions_path)):
            rules = privacy_store.load_rules(join_path(data_dir, privacy.RULES_FILENAME))
            result = fact_save.plan(source_key, changes, reason, via, session_id, expect,
                                    load_snapshot(data_dir, revisions_path), rules, clock.now_iso())
            if not result.ok:
                return result
            existing = ""
            if os.path.exists(revisions_path):
                with locks.open_retrying(revisions_path, encoding="utf-8", newline="") as f:
                    existing = f.read()
            if existing and not existing.endswith("\n"):
                existing += "\n"
            atomic_write_text(revisions_path, existing + revisions.log_line(result.revision) + "\n")
    except (RevisionError, privacy.PrivacyRulesError, subjects_store.SubjectsError) as e:
        return RevisionResult(False, [str(e)])
    except OSError as e:
        return RevisionResult(False, [f"could not write {revisions_path}: {e}"])
    return result


class SqliteRevisionRepository:
    """`fact_repository_port.RevisionRepository` over a build connection. It stores and reads what it is told
    and decides nothing: which revisions are valid and what a fact takes from its latest is
    `revision_apply_service` / `revision_apply_rules`. It does not commit (the unit of work does)."""

    def __init__(self, con):
        self._con = con

    def insert(self, fact_id: r.FactId, revision: Mapping[str, object]) -> None:
        self._con.execute(_INSERT_REVISION_SQL, (fact_id, *[revision[k] for k in REVISION_KEYS]))

    def fact_ids_by_source_key(self) -> Mapping[str, r.FactId]:
        return {key: r.FactId(fact_id) for fact_id, key in
                self._con.execute("SELECT id, source_key FROM facts WHERE source_key IS NOT NULL")}

    def first_revisions(self) -> Mapping[str, r.FirstRevision]:
        out = {}
        for key, changed_at, freshness, *inherited in self._con.execute(_FIRST_REVISIONS_SQL):
            out[key] = r.FirstRevision(changed_at, freshness, dict(zip(revisions.LEGACY_INHERITED, inherited)))
        return out

    def read_log(self, path: str, base: Mapping[str, Mapping[str, object]]) -> Sequence[Tuple[int, Mapping[str, object]]]:
        return read_log(path, base)

    def write_back(self, write: r.RevisionWriteBack) -> None:
        values = [write.superseded_by_fact_id if c == "superseded_by_fact_id" else write.record[c]
                  for c in revision_apply_rules.STATE_FIELDS]
        self._con.execute(_CITED_QUOTE_SQL, (write.record["source_quote"], write.fact_id))   # reads the old quote: first
        self._con.execute(_WRITE_BACK_SQL, (*values, write.fact_id))

    def count(self) -> int:
        return self._con.execute("SELECT COUNT(*) FROM fact_revisions").fetchone()[0]


class _ConnectionCommit:
    def __init__(self, con):
        self._con = con

    def commit(self) -> None:
        self._con.commit()


def apply_revisions(con, revisions_path):
    """Validates the log against the facts and revision-1 rows already in `con`, inserts revisions >= 2 and
    writes each touched fact's latest revision into `facts` (the use case is
    revision_apply_service.apply_revision_log; this binds it to SQLite and the log file). Raises
    RevisionError (naming path:line) on any violation. Commits. Returns the number of revisions applied."""
    return revision_apply_service.apply_revision_log(SqliteRevisionRepository(con), _ConnectionCommit(con), revisions_path)


@contextlib.contextmanager
def connection(db):
    if isinstance(db, (str, os.PathLike)):
        con = sqlite3.connect(f"file:{os.fspath(db)}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            yield con
        finally:
            con.close()
    else:
        yield db


def revision_rows(con, ref):
    if isinstance(ref, bool) or not isinstance(ref, (int, str)):
        raise TypeError("ref must be a fact id (int) or a source_key (str)")
    column = "f.id" if isinstance(ref, int) else "f.source_key"
    cur = con.execute(
        f"""SELECT f.id AS fact_id, sub.name AS subject, r.*
            FROM fact_revisions r JOIN facts f ON f.id = r.fact_id JOIN subjects sub ON sub.id = f.subject_id
            WHERE {column} = ? ORDER BY r.revision""", (ref,))
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r)) for r in cur.fetchall()]
    for r in rows:
        r.pop("id", None)
    return rows


def get_history(db, ref):
    """Every revision of a fact in order (revision 1 = the original entry), each a dict with
    fact_id, subject, source_key, revision, changed_at, changed_via, session_id, change_reason
    and the mutable fields. `db` is a sqlite connection (or a path, opened read-only);
    `ref` is a fact id (int) or a source_key (str). Unknown fact -> []."""
    with connection(db) as con:
        return revision_rows(con, ref)


def get_fact_as_of(db, ref, as_of):
    """The fact as it stood at `as_of`: the latest revision whose changed_at is <= that moment,
    or None if the fact did not exist yet (or does not exist). Raises ValueError on a bad date."""
    revisions.parse_as_of(as_of)  # a bad date raises before any query
    with connection(db) as con:
        return revisions.revision_as_of(revision_rows(con, ref), as_of)


def existing_entries(data_dir):
    """{source_key: notes or ''} across every entry file. Raises revisions.RevisionError."""
    out = {}
    for name, _ in revisions.ENTRY_FILES:
        path = join_path(data_dir, name)
        if not os.path.exists(path):
            continue
        for item in read_array(path):
            key = item.get("source_key")
            if isinstance(key, str):
                out[key] = item.get("notes") if isinstance(item.get("notes"), str) else ""
    return out


def subject_parents(db):
    """{subject name: parent name | None} from the db (read-only). Raises on an unreadable db."""
    with connection(db) as con:
        rows = con.execute("SELECT s.name, p.name FROM subjects s LEFT JOIN subjects p ON p.id = s.parent_id").fetchall()
    return {n: p for n, p in rows}
