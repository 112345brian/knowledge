"""`python -m knowledge` is the `know` command."""

__arbor__ = {"ring": "cli"}

from knowledge.app.cli_main import run

run()   # not `main`: run() also prepares the console, which the scheduled background rebuild needs on Windows
