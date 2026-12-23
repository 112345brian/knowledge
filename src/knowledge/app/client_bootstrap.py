"""Composition: the one place the base looks for client sources, and the only place that does.

`registry()` returns a `ClientRegistry` over the core pipeline. Each installed package that names a module in the
`knowledge.client_sources` entry-point group has that module's `register(registry)` called; with none the build is core
only. A source names its step and schema files as `<prefix>/...` (the module's `PREFIX`, "client" if it has none), and
they are read from that module's folder. So nothing in the base imports a client or knows where one is.

tach layer `composition`.
"""

__arbor__ = {"ring": "composition"}


import os

from knowledge.build import build_rules
from knowledge.build.client_registry import ClientRegistry
from knowledge.build import local_plugins


GROUP = "knowledge.client_sources"
SHIPPED = "knowledge_client"   # this checkout's own client package: never silently left out


def registry(plugins=None) -> ClientRegistry:
    """The registry of the client sources in `plugins` (default: the installed ones)."""
    found = ClientRegistry(build_rules.CORE_PIPELINE)
    for module in local_plugins.installed_plugins(GROUP, SHIPPED) if plugins is None else plugins:
        register = getattr(module, "register", None)
        if register is None:
            raise AttributeError(f"{module.__name__} defines no register(registry)")
        register(found)
        found.add_root(getattr(module, "PREFIX", "client"), os.path.dirname(os.path.abspath(module.__file__)))
    return found
