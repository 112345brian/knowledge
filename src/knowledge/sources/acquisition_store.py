"""Custodial history for sources and vault files (#46): when and how a file came into the collection.

Archival description records a custodial history. We have `url` and `retrieved_date` only when someone typed
them; macOS records the same information for free on downloaded files, as extended attributes:
  com.apple.metadata:kMDItemWhereFroms   a binary plist, usually [download URL, referrer URL]
  com.apple.quarantine                   "flags;<hex unix time>;<app>;<uuid>"; the time is when it was downloaded

Columns on `sources` and `vault_files`: acquired_at, acquired_via (download | manual | export | unknown),
where_from (a URL), acquired_note.

Precedence: values from the DATA come first (frontmatter keys `acquired-at`, `acquired-via`, `where-from`; the
same names with underscores in manual_sources.json). The file attributes only fill gaps, field by field, and
never overwrite anything the data has. A value that came from the attributes is marked: `acquired_note` says
so ("from macOS file attributes: where_from, acquired_at") and `acquired_via` is 'download' unless the data
set it. A source with no data and no attributes keeps NULLs; nothing is invented.

Reading is READ-ONLY and best effort: it asks the C library directly (the `xattr` command only as a fallback, so
a build starts no program per file) and uses plistlib (no new dependency), only on macOS, and every failure
(another platform, no `xattr`, a missing or unreadable file, a plist that does not parse, a timeout) is a silent
no-op that returns nothing. Nothing here ever writes an attribute.

where_from URLs can reveal private interests, so they (and every column here) stay out of the normal-only DB.
"""

__arbor__ = {"ring": "infrastructure"}

import ctypes
import os
import plistlib
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

from knowledge.base import locations
from knowledge.base import validtime
from knowledge.sources.acquisition_rules import COLUMNS, VIA_VALUES, AcquisitionError, normalize_data  # noqa: F401  (defined with the rules)

WHERE_FROMS = "com.apple.metadata:kMDItemWhereFroms"
QUARANTINE = "com.apple.quarantine"
ATTR_NOTE_PREFIX = "from macOS file attributes"
_TIMEOUT = 5


# ------------------------------------------------------------------ reading the file attributes (read-only)

def _default_run(args):
    """Run `xattr` and return stdout text, or None on any failure."""
    try:
        # errors="replace": `xattr -p` prints some values as raw bytes; a decode error must not lose the other attribute
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=_TIMEOUT)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _load_libc():
    """macOS's C library with listxattr/getxattr typed (already loaded in the process, so this is cheap); None
    where it cannot be loaded."""
    try:
        lib = ctypes.CDLL(None, use_errno=True)
        lib.listxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
        lib.listxattr.restype = ctypes.c_ssize_t
        lib.getxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                                 ctypes.c_uint32, ctypes.c_int]
        lib.getxattr.restype = ctypes.c_ssize_t
    except (OSError, AttributeError):
        return None
    return lib


def _c_text(text):
    """`text` as a C string, or None when it holds a NUL (C would silently read only the part before it)."""
    raw = os.fsencode(text)
    return None if b"\0" in raw else raw


def _sized_read(call):
    """Run a listxattr/getxattr-style `call(buffer, size)`: ask for the size, then read; None on any failure."""
    for _ in range(3):                         # the value can grow between the two calls; try again if it did
        size = call(None, 0)
        if size < 0:
            return None
        buf = ctypes.create_string_buffer(size or 1)
        got = call(buf, size)
        if got >= 0:
            return buf.raw[:got]
    return None


def _native_run(args):
    """`_default_run` without starting a program: the three `xattr` forms read_attributes uses ("xattr PATH",
    "xattr -px NAME PATH", "xattr -p NAME PATH") answered through the C library, with the same text the command
    prints. Any other form, or a C library that cannot be loaded, goes to `_default_run`."""
    lib = _load_libc()
    if lib is None or not args or args[0] != "xattr" or len(args) not in (2, 4) or (len(args) == 4 and args[1] not in ("-p", "-px")):
        return _default_run(args)
    path = _c_text(args[-1])
    if path is None:
        return None
    if len(args) == 2:
        names = _sized_read(lambda buf, size: lib.listxattr(path, buf, size, 0))
        return None if names is None else "".join(n.decode("utf-8", "replace") + "\n" for n in names.split(b"\0") if n)
    name = _c_text(args[2])
    if name is None:
        return None
    value = _sized_read(lambda buf, size: lib.getxattr(path, name, buf, size, 0, 0))
    if value is None:
        return None
    return value.hex() if args[1] == "-px" else value.decode("utf-8", "replace") + "\n"


def available():
    return sys.platform == "darwin" and shutil.which("xattr") is not None


def _parse_where_froms(output):
    """The first URL in the kMDItemWhereFroms value (`xattr -px` prints the binary plist as a hex dump), or None."""
    try:
        blob = bytes.fromhex("".join(output.split()))
        urls = plistlib.loads(blob)
    except (ValueError, plistlib.InvalidFileException, OSError):
        return None
    if isinstance(urls, list):
        for u in urls:
            if isinstance(u, str) and u.strip():
                return u.strip()
    return None


def _parse_quarantine(output):
    """The download time (UTC ISO-8601 to the second) from "flags;hex time;app;uuid", or None."""
    m = re.match(r"^[0-9a-fA-F]+;([0-9a-fA-F]+);", output.strip())
    if not m:
        return None
    try:
        ts = datetime.fromtimestamp(int(m.group(1), 16), tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    if not 1990 <= ts.year <= 2200:
        return None
    return ts.replace(microsecond=0).isoformat()


def _expand_home(path):
    home = os.environ.get(locations.HOME_ENV_VAR)     # the same rule as paths.expand
    return os.path.expanduser(locations.expand_home(path, home) if home else path)


def read_attributes(path, run=None, platform_ok=None):
    """{'where_from': url, 'acquired_at': iso} for whatever the file's macOS attributes provide; {} elsewhere.
    `run` (args -> stdout or None) and `platform_ok` exist so tests can simulate the attributes on any platform."""
    if not path:
        return {}
    if platform_ok is None:
        platform_ok = available()
    if not platform_ok:
        return {}
    path = _expand_home(path)
    run = run or _native_run
    names = run(["xattr", path])
    if not names:
        return {}
    have = set(names.split())
    out = {}
    if WHERE_FROMS in have:
        value = run(["xattr", "-px", WHERE_FROMS, path])      # -x: a hex dump, because the value is a binary plist
        url = _parse_where_froms(value) if value else None
        if url:
            out["where_from"] = url
    if QUARANTINE in have:
        value = run(["xattr", "-p", QUARANTINE, path])
        when = _parse_quarantine(value) if value else None
        if when:
            out["acquired_at"] = when
    return out


# ------------------------------------------------------------------ combining data and attributes

def resolve(data, path, run=None, platform_ok=None):
    """Final {acquired_at, acquired_via, where_from, acquired_note} for one file: `data` (already normalized,
    see normalize_data) wins field by field; the file attributes fill the gaps and are marked in acquired_note.
    With no data and no attributes everything stays None."""
    out = dict(data)
    # The attributes only fill gaps: when the data already has both fields there is nothing to read (and no
    # xattr subprocess to start).
    attrs = (read_attributes(path, run=run, platform_ok=platform_ok)
             if any(out.get(k) is None for k in ("where_from", "acquired_at")) else {})
    used = [k for k in ("where_from", "acquired_at") if out.get(k) is None and attrs.get(k)]
    for k in used:
        out[k] = attrs[k]
    if used:
        if out.get("acquired_via") is None:
            out["acquired_via"] = "download"
        marker = f"{ATTR_NOTE_PREFIX}: {', '.join(used)}"
        out["acquired_note"] = f"{out['acquired_note']}; {marker}" if out.get("acquired_note") else marker
    return out
