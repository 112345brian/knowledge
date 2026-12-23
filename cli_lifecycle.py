"""Typer commands for the fact lifecycle (#8, #23): supersede, retract, set-visibility.

Thin printers over lifecycle.py (which never prints or exits). Registered in knowledge.py by one
line, `app.add_typer(cli_lifecycle.app)`; this module must not import knowledge at import time
(knowledge imports it), so the db is opened through a lazy import.

Exit codes (same as review): 0 changed or already in the requested state, 1 refused / unknown ref /
any error, 3 the revision was written but the commit failed. `--json` prints LifecycleResult.to_json().
Where the database is built from files, a change takes effect after the next rebuild (`knowledge.py build`).
"""

__arbor__ = {"ring": "cli"}

import enum
import json
import sys

import typer


app = typer.Typer(pretty_exceptions_enable=False, rich_markup_mode=None)

JSON_OPT = typer.Option(False, "--json", help="Print machine-readable JSON instead of text.")
ALLOW_DIRTY_OPT = typer.Option(False, "--allow-dirty", help="Skip the clean-tree check on knowledge-private (the commit still holds only the revision log).")
REASON_OPT = typer.Option(..., "--reason", help="Why (required; recorded in the revision history).")


class Visibility(str, enum.Enum):
    normal = "normal"
    private = "private"


def _report(res, as_json):
    if as_json:
        print(json.dumps(res.to_json(), indent=2, ensure_ascii=False))
    else:
        for n in res.notes:
            print(f"note: {n}", file=sys.stderr)
        if res.errors:
            for e in res.errors:
                print(f"error: {e}", file=sys.stderr)
        elif res.outcome == "unchanged":
            print(f"no change: {res.source_key}: {res.reason}")
        elif res.changed:
            r = res.revision
            where = f", committed {res.commit}" if res.commit else ""
            hint = "" if res.stored_in is not None else " Rebuild to update knowledge.db."
            print(f"{res.verb}: {res.source_key} -> revision {r['revision']}{where}.{hint}")
            if res.detached:
                print("note: HEAD is detached in knowledge-private; that commit is easy to lose.", file=sys.stderr)
        else:
            print(f"error: {res.outcome}: {res.reason}", file=sys.stderr)
        if res.commit_error:
            print(f"error: {res.commit_error}", file=sys.stderr)
    if res.commit_error:
        raise typer.Exit(3)
    if not res.ok:
        raise typer.Exit(1)


def _call(c, fn, *args, as_json, **kw):
    res = fn(*args, db=c.queries.existing_db_path(), **kw)
    _report(res, as_json)


@app.command("supersede", help="Mark a fact superseded by another (appends a revision; never edits the entry).")
def cmd_supersede(ctx: typer.Context, ref: str, by: str = typer.Option(..., "--by", help="The replacement fact (id or source_key)."),
                  reason: str = REASON_OPT, allow_dirty: bool = ALLOW_DIRTY_OPT, as_json: bool = JSON_OPT):
    c = ctx.obj
    _call(c, c.lifecycle.supersede, ref, by, reason, allow_dirty=allow_dirty, as_json=as_json)


@app.command("retract", help="Mark a fact retracted (appends a revision; never edits the entry).")
def cmd_retract(ctx: typer.Context, ref: str, reason: str = REASON_OPT, allow_dirty: bool = ALLOW_DIRTY_OPT, as_json: bool = JSON_OPT):
    c = ctx.obj
    _call(c, c.lifecycle.retract, ref, reason, allow_dirty=allow_dirty, as_json=as_json)


@app.command("set-visibility", help="Promote to normal or demote to private (appends a revision). Lowering to normal is refused when the privacy rules keep the fact private.")
def cmd_set_visibility(ctx: typer.Context, ref: str, visibility: Visibility, reason: str = REASON_OPT,
                       allow_dirty: bool = ALLOW_DIRTY_OPT, as_json: bool = JSON_OPT):
    c = ctx.obj
    _call(c, c.lifecycle.set_visibility, ref, visibility.value, reason, allow_dirty=allow_dirty, as_json=as_json)
