"""`know build` and registered client tools: commands that run a script (through `ctx.obj.scripts`)."""

__arbor__ = {"ring": "cli"}

import sys
from datetime import datetime

import typer

from knowledge.app import client_bootstrap
from knowledge.autobuild.autobuild_rules import DEFAULT_QUIET_SECONDS

app = typer.Typer(pretty_exceptions_enable=False, rich_markup_mode=None)


@app.command("build", help="Rebuild knowledge.db from schema.sql + scripts + data/.")
def cmd_build(ctx: typer.Context, check: bool = typer.Option(False, "--check", help="Build into a throwaway file and report counts; live DB untouched.")):
    c = ctx.obj
    try:
        code = c.scripts.build(check=check)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        raise typer.Exit(1)
    raise typer.Exit(code)


@app.command("autobuild", help="Wait until the data has been quiet, rebuild once, and repeat while it keeps changing.")
def cmd_autobuild(ctx: typer.Context,
                  quiet_seconds: float = typer.Option(DEFAULT_QUIET_SECONDS, "--quiet-seconds", help="How long the data must go unchanged first."),
                  install: bool = typer.Option(False, "--install", help="Run this from the system's scheduler when the data changes (launchd, systemd or Task Scheduler)."),
                  if_changed: bool = typer.Option(False, "--if-changed", help="Do nothing unless the data changed since the last rebuild (for a scheduler that polls).")):
    c = ctx.obj
    if install:
        try:
            path, code = c.autobuild_install()
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            raise typer.Exit(1)
        print(f"{'installed' if code == 0 else 'wrote, but the system scheduler could not load'} {path}")
        raise typer.Exit(0 if code == 0 else 1)
    try:
        code = c.autobuild.run(quiet_seconds, lambda line: print(f"{datetime.now().isoformat(timespec='seconds')} {line}", flush=True),
                                only_if_changed=if_changed)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        raise typer.Exit(1)
    raise typer.Exit(code)


def _register_tool(tool):
    @app.command(tool.command, help=tool.help or f"Run {tool.module}.")
    def run(ctx: typer.Context):
        c = ctx.obj
        try:
            code = c.scripts.run_tool(tool.module)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            raise typer.Exit(1)
        raise typer.Exit(code)


# The tools the client's bootstrap registers become commands; nothing here names one.
for _tool in client_bootstrap.registry().tools():
    _register_tool(_tool)
