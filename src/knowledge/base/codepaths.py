"""Where the program's own files are. The one module that works paths out from `__file__`.

Infrastructure ring (tach layer `infrastructure`): it only reads this module's own location. Two questions that have the same answer today and will not once the code is an installed package:
`code_dir()` is the folder the modules and their `.sql` files are in; `repo_dir()` is the checkout, with the
entry-point scripts, the docs and the README. Ask for the one you mean.
"""

__arbor__ = {"ring": "infrastructure"}

import os


def code_dir():
    """The folder that holds the program's modules and `.sql` files."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def repo_dir():
    """The checkout: the folder with `docs/`, the README and `mcp_server.py`. Two above the package (`src/knowledge`)."""
    return os.path.dirname(os.path.dirname(code_dir()))
