"""Read the normal-tier database and capture candidates through Knowledge's existing MCP service."""

import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path

# The installer points this at the user's existing checkout; it never copies the database.
sys.path.insert(0, str(Path(sys.argv[1]) / "src"))

from knowledge.app import container, mcp
from knowledge.base import paths
from knowledge.mcp import mcp_rules
from knowledge.normaltier.normal_rules import FACT_COLS, NORMAL_DB_NAME, check_objects


def connection(locations):
    database = Path(locations.db_dir) / NORMAL_DB_NAME
    if not database.is_file():
        raise ValueError("The normal-only knowledge database is missing. Run the existing knowledge build or refresh command.")
    db = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only = ON")
        objects = db.execute("SELECT name, type FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
        check_objects([row["name"] for row in objects if row["type"] in ("table", "view")],
                      sum(row["type"] == "trigger" for row in objects))
        columns = {row["name"] for row in db.execute("PRAGMA table_info(facts)")}
        if columns != set(FACT_COLS.split(", ")):
            raise ValueError("The knowledge normal-tier schema is incompatible with this connector.")
        return db
    except BaseException:
        db.close()
        raise


FACT_FIELDS = """f.source_key, f.id, sub.name AS subject, f.statement, f.trust_level,
    f.kind, f.freshness, f.recheck_by, f.valid_from, f.valid_to, f.applies_to"""
# Never looser than normal mode (tests/test_learnharness_visibility.py). Private subjects and their children are
# not in the normal database at all; pending and retired facts are, so the status test is needed here.
VISIBLE = "f.visibility = 'normal' AND f.status = 'active'"


def search(db, arguments):
    terms = arguments["terms"].strip()
    if not terms:
        raise ValueError("Enter one or more search terms.")
    limit = arguments.get("limit", 10)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 25:
        raise ValueError("Search limit must be between 1 and 25.")
    sql = f"""SELECT {FACT_FIELDS} FROM facts_fts JOIN facts f ON f.id = facts_fts.rowid
        JOIN subjects sub ON sub.id = f.subject_id WHERE facts_fts MATCH ? AND {VISIBLE}"""
    values = [terms]
    if arguments.get("subject"):
        sql += " AND (sub.name = ? OR sub.id IN (SELECT subject_id FROM subject_aliases WHERE alias = ?))"
        values += [arguments["subject"], arguments["subject"]]
    sql += " ORDER BY rank LIMIT ?"
    values.append(limit)
    try:
        return [dict(row) for row in db.execute(sql, values)]
    except sqlite3.OperationalError:
        raise ValueError("Knowledge search failed. Use searchable words or valid SQLite FTS5 terms.") from None


def get_fact(db, arguments):
    fact = db.execute(f"""SELECT {FACT_FIELDS}, f.trust_rationale, f.recheck_rationale
        FROM facts f JOIN subjects sub ON sub.id = f.subject_id
        WHERE f.source_key = ? AND {VISIBLE}""", (arguments["source_key"],)).fetchone()
    if fact is None:
        return None
    result = dict(fact)
    result["sources"] = [dict(row) for row in db.execute("""SELECT s.citekey, s.name, s.url,
        s.source_type, s.status, s.published_date, fs.locator, fs.quote
        FROM fact_sources fs JOIN sources s ON s.id = fs.source_id WHERE fs.fact_id = ?
        ORDER BY s.name, fs.locator""", (fact["id"],))]
    return result


def subjects(db, arguments):
    limit = arguments.get("limit", 40)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("Subject limit must be between 1 and 100.")
    term = arguments.get("term", "")
    return [dict(row) for row in db.execute(f"""SELECT sub.name, sub.domain, COUNT(f.id) AS active_facts
        FROM subjects sub JOIN facts f ON f.subject_id = sub.id WHERE {VISIBLE}
        AND (instr(lower(sub.name), lower(?)) > 0 OR instr(lower(coalesce(sub.domain,'')), lower(?)) > 0)
        GROUP BY sub.id ORDER BY active_facts DESC, sub.name LIMIT ?""", (term, term, limit))]


READS = {"search": search, "get_fact": get_fact, "subjects": subjects}


def submit(locations, arguments, chat_id):
    # Deliberately omit source_url from the MCP request: the existing server then always
    # queues a candidate for human review. Preserve the URL in provenance notes instead.
    args = dict(arguments)
    source = args.pop("source_description", "").strip()
    url = args.pop("source_url", "").strip()
    if not source:
        raise ValueError("A real source description is required.")
    if args.get("trust_level") == "verified":
        raise ValueError("Only the reviewer may mark a fact verified.")
    if args.get("is_personal", True) or args.get("is_original_claim"):
        args["visibility"] = "private"
    args.setdefault("visibility", "private")
    notes = [f"Submitted by LearnHarness; source: {source}"]
    if url:
        notes.append(f"Source URL: {url}")
    if args.get("source_locator") and not args.get("source_citekey"):
        notes.append(f"Source locator: {args.pop('source_locator')}")
    if args.get("notes"):
        notes.append(args["notes"])
    args["notes"] = "\n".join(notes)
    args["session_id"] = f"learnharness:{chat_id}"[:200]
    _, problems = mcp_rules.parse_add_fact(args, args["session_id"])
    if problems:
        raise ValueError("; ".join(problems))
    app = container.Container(locations=replace(locations, mcp_mode="normal"))
    service = mcp.compose(app.mcp_capture, app.mcp_lookup, args["session_id"], app.mcp_source_pages)
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "add_fact", "arguments": args}}
    response = json.loads(service.handle_line(json.dumps(request)))
    result = response.get("result", {})
    if result.get("isError") or "error" in response:
        # The upstream duplicate diagnostic can mention a private/pending source key.
        # Do not send these diagnostics to the model. A partial write must not be retried blindly.
        diagnostic = "\n".join(item.get("text", "") for item in result.get("content", []))
        if "IS saved" in diagnostic or "IS in the facts file" in diagnostic:
            raise ValueError("Knowledge saved the candidate but reported a follow-up error. Check your review queue before retrying.")
        raise ValueError("Knowledge refused this candidate. It may be a duplicate, the source reference may be invalid, or the existing review store may need attention. Check the review queue before retrying.")
    content = "\n".join(item.get("text", "") for item in result.get("content", []))
    if "pending review" not in content:
        raise ValueError("Unexpected Knowledge response. Check your review queue before retrying.")
    return {"status": "pending review", "message": content.splitlines()[0]}


def run(request):
    locations = paths.load()
    if locations.mcp_mode == "off":
        raise ValueError("Knowledge MCP access is turned off in your existing configuration.")
    action = request["action"]
    arguments = request.get("arguments", {})
    if action in READS:
        with closing(connection(locations)) as db:
            return READS[action](db, arguments)
    if action == "submit":
        return submit(locations, arguments, request["chat_id"])
    if action == "check":
        with closing(connection(locations)) as db:
            count = db.execute("SELECT COUNT(*) FROM facts WHERE visibility='normal' AND status='active'").fetchone()[0]
            if not Path(locations.db_path).is_file():
                raise ValueError("The live knowledge database is missing.")
            return {"normal_active_facts": count, "review_service": "available", "mode": "normal"}
    raise ValueError("Unsupported Knowledge operation.")


def main():
    try:
        request = json.load(sys.stdin)
        result = {"ok": True, "result": run(request)}
    except ValueError as error:
        result = {"ok": False, "error": str(error)}
    except Exception:
        # Config, I/O and database internals can contain private machine details.
        result = {"ok": False, "error": "Knowledge could not complete the request. Check the local configuration and database; for writes, inspect the review queue before retrying."}
    json.dump(result, sys.stdout, ensure_ascii=False, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
