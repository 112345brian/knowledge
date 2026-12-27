"""Adapter for `build_files_port.BuildFiles`: the real disk, sqlite files and module loader. Stateless; the module
is the adapter."""

__arbor__ = {"ring": "infrastructure"}

import importlib.util
import os
import shutil
import sqlite3
import tempfile
import tokenize
import uuid


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def load_module(path):
    """Execute the Python file at `path` as a fresh module (a build step)."""
    spec = importlib.util.spec_from_file_location(os.path.basename(path), path)
    if spec is None:
        raise ImportError(f"could not load build step {path}")
    mod = importlib.util.module_from_spec(spec)
    # Build steps are loaded afresh; the source loader's timestamp/size .pyc cache can otherwise
    # execute stale code when a step is rewritten more than once in the same second.
    with tokenize.open(path) as source_file:
        exec(compile(source_file.read(), path, "exec"), mod.__dict__)
    return mod


def create_exclusive(path):
    """Create an empty file that must not exist yet. The kernel applies the umask; reading it with os.umask(0)
    would change the process-wide setting while other threads may be creating files."""
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
    os.close(fd)


def remove_if_exists(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def join(directory, name):
    return os.path.join(directory, name)


def makedirs(path):
    os.makedirs(path, exist_ok=True)


def exists(path):
    return os.path.exists(path)


def replace(source, target):
    os.replace(source, target)


def copy(source, target):
    shutil.copy2(source, target)


def listdir(path):
    return os.listdir(path)


def remove(path):
    os.remove(path)


def size(path):
    return os.path.getsize(path)


def modified_time(path):
    return os.path.getmtime(path)


def open_database(path):
    return sqlite3.connect(path)


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def application_id(path):
    """`PRAGMA application_id` of the database at `path`, read from its header, so a damaged or busy database is
    still recognised; 0 for a missing file or one that is not an SQLite database."""
    try:
        with open(path, "rb") as f:
            header = f.read(100)
    except FileNotFoundError:
        return 0
    if len(header) < 100 or not header.startswith(b"SQLite format 3\x00"):
        return 0
    return int.from_bytes(header[68:72], "big")


def remove_tree(path):
    shutil.rmtree(path, ignore_errors=True)


def make_temp_dir(prefix):
    return tempfile.mkdtemp(prefix=prefix)


def system_temp_dir():
    return tempfile.gettempdir()


def temporary_directory():
    return tempfile.TemporaryDirectory()


def unique_token():
    return uuid.uuid4().hex
