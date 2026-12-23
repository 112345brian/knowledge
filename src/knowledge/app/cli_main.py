#!/usr/bin/env python3
"""Single entry point for this repo (Typer CLI; run `uv sync` once, then `uv run know --help`).

    know build [--check]
    know add-fact "statement" --subject x --trust medium ...
    know search "some terms" [--subject x] [--trust high] [--personal-only|--not-personal] [--status S] [--include-pending] [--limit N] [--json]
    know show <fact_id> [--as-of DATE] [--json]
    know history <fact_id|source_key> [--json]
    know audit-claims [--json]
    know audit-sources [--json]
    know source ids CITEKEY [--json]
    know build-info [--compare OTHER.db] [--json]
    know audit-source-status [--json]
    know subject list|show|alias|describe|deprecate ...  [--json]  (subjects.json; see cli_subjects.py)
    know entity list|show|add|alias|tag|untag|migrate-keywords ...  [--json]  (entities.json; see cli_entities.py)
    know privacy check "statement" --subject s [--requested normal|private] [--json]
    know privacy rules [--json]
    know privacy tag|untag <subject> / add-keyword|remove-keyword <word>  [--allow-dirty] [--dry-run]
    know subjects [--include-pending] [--json]
    know facts [--subject x] [--trust high] [--status active|pending|...] [--include-pending] [--personal-only|--not-personal] [--limit N] [--json]
    know review-pending [--json]
    know approve REF... | --all [--reason TEXT] [--allow-dirty] [--json]
    know reject REF... --reason TEXT [--allow-dirty] [--json]

Convention (issue #34), for every later command: the library function comes
first (pure, importable, returns data, never prints or exits), the Typer
command second (a thin printer, with `--json` on every read command), the MCP
tool / inbox handler third. `cli_parity.py` registers each action's CLI
command and tests/test_cli_parity.py fails when a registered command is
missing or a future MCP tool / inbox action has no registry entry.

`build` and `add-fact` are thin dispatches to the existing standalone scripts, while client tools are
registered by the client's bootstrap -- those
still run fine on their own, without typer; this just gives one name to
remember. `search`, `show`, `subjects`, and `facts` query knowledge.db.
"""

__arbor__ = {"ring": "cli"}

import sys

import typer

from knowledge.database import migration_rules
from knowledge.recall.fact_reads_port import FactQueryError

from knowledge.app import container


# The commands live in the cli_* modules, one concern each; this module assembles them under one app.

app = typer.Typer(help=__doc__, pretty_exceptions_enable=False, rich_markup_mode=None)


@app.callback()
def _entry(ctx: typer.Context):
    """The one place a command line is turned into a wired application: every command reads `ctx.obj`."""
    ctx.obj = container.Container()


from knowledge.app import cli_facts_batch; cli_facts_batch.register(app)  # `add-facts` (#32)
from knowledge.app import cli_add_fact; cli_add_fact.register(app)  # `add-fact` (#7)


from knowledge.app import cli_build; app.add_typer(cli_build.app)  # build and registered client tools
from knowledge.app import cli_facts; app.add_typer(cli_facts.app)  # search, show, history, subjects, facts
from knowledge.app import cli_audits; app.add_typer(cli_audits.app)  # audit-claims, build-info, audit-source-status, audit-sources
from knowledge.app import cli_review; app.add_typer(cli_review.app)  # review-pending, approve, reject (#6)
from knowledge.app import cli_privacy; app.add_typer(cli_privacy.app, name="privacy")  # privacy check|rules|tag|untag|add-keyword|remove-keyword (#31)
from knowledge.app import cli_sources; app.add_typer(cli_sources.app, name="source")  # source ids (#48)
from knowledge.app import cli_entities; app.add_typer(cli_entities.app, name="entity")  # entity list|show|add|alias|tag|untag|migrate-keywords (#42)
from knowledge.app import cli_subjects; app.add_typer(cli_subjects.app, name="subject")  # subject list|show|alias|describe|deprecate (#43)
from knowledge.app import cli_lifecycle; app.add_typer(cli_lifecycle.app)  # supersede, retract, set-visibility (#8, #23)


from knowledge.app import cli_migrate; cli_migrate.register(app)  # migrate-memory (#29)


from knowledge.app.cli_inbox import register as _register_inbox; _register_inbox(app)  # inbox, edit (#33)

from knowledge.app import cli_docs; app.add_typer(cli_docs.app, name="docs")  # docs build|check
from knowledge.app import cli_export; app.add_typer(cli_export.app, name="db")  # db export|verify|import
from knowledge.app import cli_snapshot; cli_snapshot.register(cli_export.app)  # db snapshot|snapshots|restore|restore-tables (added to the db group)


def main(argv=None):
    """Run the CLI and return the exit code instead of exiting (used by tests)."""
    try:
        # click would otherwise glob-expand `*` and `~` in arguments on Windows (cmd has no globbing), which corrupts
        # a search term like `protei*`; the same command line must mean the same thing on every OS.
        app(args=argv, prog_name="know", windows_expand_args=False)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except migration_rules.LiveDatabaseError as e:       # every command that writes or decides can meet it
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (container.Container.DATABASE_ERROR, FactQueryError) as e:               # a damaged or absent database, met by a command that reads it
        if not (container.Container.database_unreadable(e.__cause__ or e) or container.Container().database_is_empty()):
            raise
        print(f"error: the database cannot be read ({e}). Rebuild it (`know build`); if it is the source of "
              "truth that refuses and says how to restore it", file=sys.stderr)
        return 1
    return 0


def run():
    """The `know` entry point: `main`'s exit code becomes the process's."""
    container.Container.prepare_console()
    sys.exit(main())


if __name__ == "__main__":
    run()
