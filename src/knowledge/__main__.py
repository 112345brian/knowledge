"""`python -m knowledge` is the `know` command."""

__arbor__ = {"ring": "cli"}

import sys

from knowledge.app.cli_main import main

sys.exit(main())
