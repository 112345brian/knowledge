"""Adapter: the plugins installed packages register through entry points. Stateless; the module is the adapter.

tach layer `infrastructure`."""

__arbor__ = {"ring": "infrastructure"}

from importlib.metadata import entry_points


def installed_plugins(group: str):
    """The modules installed packages name in the entry-point group `group`, in the order of the entry names."""
    return [point.load() for point in sorted(entry_points(group=group), key=lambda point: point.name)]
