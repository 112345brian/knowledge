"""Typer commands for the subject hierarchy (#43): `subject list|show|alias|describe|deprecate`.

Thin printers over subjects.py (which never prints or exits). Registered in cli_main.py with
`app.add_typer(cli_subjects.app, name="subject")`; this module must not import knowledge at import time
(knowledge imports it), so the db is opened through a lazy import.

`list` and `show` read the BUILT db (like `subjects`); `alias`, `describe` and `deprecate` edit
subjects.json in knowledge-private through the same git flow as `privacy tag` (clean tree required unless
--allow-dirty, one commit of that file only, --dry-run writes nothing) and take effect in knowledge.db
after the next rebuild. Exit codes: 0 done or no change, 1 refused / error, 3 written but not committed.
"""

__arbor__ = {"ring": "cli"}

import json
import sys

import typer

from knowledge.recall.fact_reads_port import DatabaseNotFound

app = typer.Typer(help="The subject hierarchy: relation types, descriptions, aliases, deprecation. "
                       "Edits go to subjects.json in knowledge-private (rebuild to apply).",
                  pretty_exceptions_enable=False, rich_markup_mode=None)

JSON_OPT = typer.Option(False, "--json", help="Print machine-readable JSON instead of text.")
ALLOW_DIRTY_OPT = typer.Option(False, "--allow-dirty", help="Skip the clean-tree check on knowledge-private (the commit still holds only subjects.json).")
DRY_RUN_OPT = typer.Option(False, "--dry-run", help="Report what would change and commit; write nothing.")


def _fail(msg, code=1):
    print(f"error: {msg}", file=sys.stderr)
    raise typer.Exit(code)


def _known(c):
    """{subject name: domain} from the built db, or {} when there is none."""
    return c.subjects.known()


def _rows(c, db):
    """Query subject rows using an already-open connection (also used by fixture tests)."""
    return c.subjects.rows(db)


@app.command("list", help="List subjects with parent, relation type, deprecation, aliases and fact counts (from the built db).")
def cmd_list(ctx: typer.Context, as_json: bool = JSON_OPT):
    c = ctx.obj
    try:
        rows = c.subjects.rows()
    except DatabaseNotFound as e:
        _fail(e)
    if as_json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    for r in rows:
        bits = [f"{r['n_facts']} fact{'' if r['n_facts'] == 1 else 's'}"]
        if r["parent"]:
            bits.append(f"{r['relation']} of {r['parent']}")
        if r["aliases"]:
            bits.append("aka " + ", ".join(r["aliases"]))
        if r["deprecated"]:
            bits.append("DEPRECATED" + (f" -> {r['replaced_by']}" if r["replaced_by"] else ""))
        print(f"{r['name']}  [{r['domain']}]  " + "; ".join(bits))


@app.command("show", help="One subject in full: description, relation, aliases, children, deprecation. NAME may be an alias.")
def cmd_show(ctx: typer.Context, name: str, as_json: bool = JSON_OPT):
    c = ctx.obj
    try:
        r = c.subjects.detail(name)
    except DatabaseNotFound as e:
        _fail(e)
    if r is None:
        _fail(f"unknown subject {name!r}")
    if as_json:
        print(json.dumps(r, indent=2, ensure_ascii=False))
        return
    print(f"{r['name']}  [{r['domain']}]" + ("  (resolved from an alias)" if r["resolved_from_alias"] else ""))
    if r["description"]:
        print(f"Description: {r['description']}")
    if r["parent"]:
        print(f"Parent: {r['parent']} ({r['relation']})")
    if r["children"]:
        print("Children: " + ", ".join(r["children"]))
    if r["aliases"]:
        print("Aliases: " + ", ".join(r["aliases"]))
    if r["deprecated"]:
        print("DEPRECATED" + (f"; use {r['replaced_by']} instead" if r["replaced_by"] else "; no replacement named"))
    print(f"Facts: {r['n_facts']}")


def _report(res, as_json):
    if as_json:
        print(json.dumps(res.to_json(), indent=2, ensure_ascii=False))
    else:
        for n in res.notes:
            print(f"note: {n}", file=sys.stderr)
        for e in res.errors:
            print(f"error: {e}", file=sys.stderr)
        if res.ok and res.dry_run:
            print(f"dry run: would {res.what} in {res.path}" + (f" and commit {res.message!r}" if res.message else "") + "; nothing written")
        elif res.ok and res.changed:
            stored = getattr(res, "stored_in", None) == "database"
            print(f"Updated {res.path}: {res.what}." + ("" if stored else " Rebuild to update knowledge.db."))
            if res.commit:
                print(f"Committed {res.commit}: {res.message}")
            if res.detached:
                print("warning: HEAD is detached in knowledge-private; that commit is not on any branch.", file=sys.stderr)
        if res.commit_error:
            print(f"error: {res.commit_error}", file=sys.stderr)
    if res.commit_error:
        raise typer.Exit(3)
    if not res.ok:
        raise typer.Exit(1)


@app.command("merge", help="Make OLD part of INTO: facts, measurements, children and aliases move and OLD becomes an alias. Needs a database that is the source of truth; a snapshot is taken first.")
def cmd_merge(ctx: typer.Context, old: str, into: str, dry_run: bool = DRY_RUN_OPT, as_json: bool = JSON_OPT):
    _report(ctx.obj.subjects.merge(old, into, dry_run), as_json)


@app.command("parent", help="Put a subject under another (it inherits that one's private tag); --none takes it out. Refused if a private subject would stop being private.")
def cmd_parent(ctx: typer.Context, name: str, parent: str = typer.Argument(None),
               none: bool = typer.Option(False, "--none", help="Remove the parent."),
               relation: str = typer.Option(None, "--relation", help="broader (default), part-of, subtype-of or member-of."),
               allow_dirty: bool = ALLOW_DIRTY_OPT, dry_run: bool = DRY_RUN_OPT, as_json: bool = JSON_OPT):
    if (parent is None) != none:
        raise typer.BadParameter("name a parent, or pass --none")
    c = ctx.obj
    _report(c.subjects.parent(name, parent, relation, _known(c), allow_dirty, dry_run), as_json)


@app.command("rename", help="Rename a subject; the old name stays as an alias. Refused if a private subject would stop being private.")
def cmd_rename(ctx: typer.Context, old: str, new: str, allow_dirty: bool = ALLOW_DIRTY_OPT, dry_run: bool = DRY_RUN_OPT, as_json: bool = JSON_OPT):
    c = ctx.obj
    _report(c.subjects.rename(old, new, _known(c), allow_dirty, dry_run), as_json)


@app.command("alias", help="Give a subject another name. New facts filed under the alias are stored under the subject.")
def cmd_alias(ctx: typer.Context, name: str, alias: str, allow_dirty: bool = ALLOW_DIRTY_OPT, dry_run: bool = DRY_RUN_OPT, as_json: bool = JSON_OPT):
    c = ctx.obj
    known = _known(c)
    res = c.subjects.alias(name, alias, known, allow_dirty, dry_run)
    _report(res, as_json)


@app.command("describe", help="Set a subject's scope note (blank text clears it).")
def cmd_describe(ctx: typer.Context, name: str, text: str, allow_dirty: bool = ALLOW_DIRTY_OPT, dry_run: bool = DRY_RUN_OPT, as_json: bool = JSON_OPT):
    c = ctx.obj
    known = _known(c)
    res = c.subjects.describe(name, text, known, allow_dirty, dry_run)
    _report(res, as_json)


@app.command("deprecate", help="Refuse a subject for NEW facts (existing facts keep it); --replaced-by names the one to use instead.")
def cmd_deprecate(ctx: typer.Context, name: str, replaced_by: str = typer.Option(None, "--replaced-by", help="The subject to use instead."),
                  allow_dirty: bool = ALLOW_DIRTY_OPT, dry_run: bool = DRY_RUN_OPT, as_json: bool = JSON_OPT):
    c = ctx.obj
    known = _known(c)
    res = c.subjects.deprecate(name, replaced_by, known, allow_dirty, dry_run)
    _report(res, as_json)
