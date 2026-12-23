#!/usr/bin/env python3
"""Rebuild the configured knowledge database from scratch: schema + every
seed/ingest script in this directory, in order. This is the ONLY sanctioned
way to change knowledge.db's structure or bulk contents -- edit a script
here and rerun, never ALTER/INSERT by hand against the live file.

Usage:
    know build            # rebuilds knowledge.db (backs up the old one first)
    know build --check    # builds into a temp file and reports counts, doesn't touch the live DB

After the swap, knowledge-normal.db (#21: only visibility='normal' facts and what hangs off them, see
normal_db.py) is built the same atomic way into the same directory and leak-checked. If that fails the
main build stays in place, a stale knowledge-normal.db is removed, and the exit code is non-zero.

The rebuild goes into a temp file next to the live DB and is os.replace()d onto
it only after every step succeeds, so a failing step (exit 1, naming the step)
leaves the previous knowledge.db byte-identical, and a reader holding the old
file open keeps a consistent snapshot.
"""

__arbor__ = {"ring": "pipeline"}

import sys

from knowledge.build import build_rules
from knowledge.base import locks
from knowledge.app.normal_outputs import NormalOutputs
from knowledge.build.build_rules import BuildError, NormalBuildError


def compose(locations, clock, files=None):
    """The build use case for these `locations` and `clock`, wired to the real adapters through the container."""
    from knowledge.app import container
    if files is None:
        from knowledge.build import local_buildfiles
        files = local_buildfiles
    return container.Container(locations, clock).build_use_case(NormalOutputs(files, locations), files=files)


def build(target_path, locations, clock, files, sources=None):
    """Build a fresh knowledge.db at `target_path`: the core schema and steps, plus the optional client sources
    in `sources` (default: the ones these `locations` enable). Raises BuildError(stage)."""
    compose(locations, clock, files).build_database(target_path, sources, print)


def rebuild_lock_path(locations):
    """The lock every rebuild of `locations`' database holds, so two never run at once (a check build, which
    touches nothing live, takes none)."""
    return locks.lock_path(locations.db_path)


def main(locations=None, argv=None, clock=None, files=None, app=None):
    """Entry point. `locations` is read from the private checkout (paths.load()) and `clock` from the environment
    (KNOWLEDGE_FROZEN_NOW, else the system clock) unless the caller gives them; `app` is a composed build use case
    (`compose`) for a caller that wants other adapters."""
    if app is None:
        if locations is None:
            from knowledge.base import paths
            locations = paths.load()
        if clock is None:
            from knowledge.base import clock as clocks
            clock = clocks.from_environment()
        app = compose(locations, clock, files)
    argv = sys.argv[1:] if argv is None else argv
    try:
        if "--check" in argv:
            app.check(print)
        elif locations is None:
            app.rebuild(print)
        else:
            with locks.file_lock(rebuild_lock_path(locations)):    # a second rebuild waits for the first
                app.rebuild(print)
    except NormalBuildError as e:
        if e.published:
            print(f"error: knowledge.db was rebuilt, but the normal-only DB failed: {e.cause}; "
                  f"any previous knowledge-normal.db was removed", file=sys.stderr)
        else:
            print(f"error: normal DB build failed: {e.cause}", file=sys.stderr)
        sys.exit(1)
    except BuildError as e:
        print(f"error: build failed in {e.stage}: {e.cause!r}; live DB left untouched", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
