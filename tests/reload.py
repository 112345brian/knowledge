"""Making the next import of a `knowledge` module load it afresh.

`sys.modules.pop` alone is not enough inside a package: `from knowledge import x` takes the attribute the package
still holds and never looks in `sys.modules`.
"""
import sys


def _attach(full, module):
    parent, _, child = full.rpartition(".")
    package = sys.modules.get(parent)
    if package is None:
        return
    if module is None:
        package.__dict__.pop(child, None)
    else:
        setattr(package, child, module)


def unload(name):
    """Forget `knowledge.<name>` (or a top-level module of that name, such as one a test loaded by path); returns
    what was there."""
    found = None
    inside = [n for n in sys.modules if n.startswith("knowledge.") and n.rsplit(".", 1)[-1] == name]
    for full in (name, *inside, name if name.startswith("knowledge") else "knowledge." + name):
        found = sys.modules.pop(full, None) or found
        _attach(full, None)
    return found


def snapshot():
    return dict(sys.modules)


def restore(saved):
    """Put `sys.modules`, and what each package holds, back as `snapshot` saw them."""
    for name in [n for n in sys.modules if n not in saved]:
        del sys.modules[name]
        _attach(name, None)
    for name, module in saved.items():
        if sys.modules.get(name) is not module:
            sys.modules[name] = module
        if name.startswith("knowledge."):
            _attach(name, module)
