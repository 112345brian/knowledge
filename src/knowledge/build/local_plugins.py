"""Adapter: the plugins installed packages register through entry points. Stateless; the module is the adapter.

tach layer `infrastructure`."""

__arbor__ = {"ring": "infrastructure"}

from importlib.metadata import entry_points
from importlib.util import find_spec


def installed_plugins(group: str, shipped: str = None):
    """The modules installed packages name in the entry-point group `group`, in the order of the entry names.

    `shipped` is a package this checkout carries: if it can be imported but names no module in the group, the
    installation is older than the code, and RuntimeError says so instead of returning without it."""
    modules = [point.load() for point in sorted(entry_points(group=group), key=lambda point: point.name)]
    if shipped and find_spec(shipped) and not any(m.__name__.split(".")[0] == shipped for m in modules):
        raise RuntimeError(f"the package {shipped} is here but not registered in the {group!r} entry points: "
                           "run `uv sync` in the checkout (for an installed `know`, `uv tool install -e .` again)")
    return modules
