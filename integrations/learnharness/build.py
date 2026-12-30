"""Build or install the LearnHarness integration from a Knowledge checkout.

Building needs only the Python standard library and never opens a database. Installing
uses the existing Knowledge environment to verify the configured normal and live stores.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PLUGIN_ID = "knowledge-bridge"
PLUGIN_FILES = ("manifest.json", "backend.cjs", "assets/knowledge_bridge.py")
DEFAULT_OUTPUT = REPO / "dist" / "learnharness-knowledge-bridge.zip"


def learning_data_directory() -> Path:
    """Locate LearnHarness's documented packaged desktop data directory."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "LearnHarness" / "data"
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        root = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return root / "LearnHarness" / "data"


def build(output: Path) -> None:
    """Package just the version-controlled runtime files, reproducibly and atomically."""
    output = output.expanduser().absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / "plugin.zip"
        with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name in PLUGIN_FILES:
                info = zipfile.ZipInfo(f"{PLUGIN_ID}/dist/{name}", (1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o644 << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, (HERE / "plugin" / name).read_bytes())
        staged.replace(output)
    print(f"Built {output}")


def prepare_config(project: Path, python: Path, knowledge_config: Path | None) -> dict[str, str]:
    """Bind the integration to a local checkout, its Python environment and optional config."""
    project = project.expanduser().resolve()
    # Preserve the virtual environment interpreter path even if its binary is a symlink.
    python = python.expanduser().absolute()
    if not (project / "mcp_server.py").is_file() or not (project / "src" / "knowledge").is_dir():
        raise ValueError("The Knowledge checkout is missing or incompatible.")
    if not python.is_file():
        raise ValueError("The Knowledge Python environment is missing. Run `uv sync` in that checkout first.")
    config = {"project": str(project), "python": str(python)}
    if knowledge_config is not None:
        resolved = knowledge_config.expanduser().absolute()
        if not resolved.is_file():
            raise ValueError("The specified Knowledge configuration file does not exist.")
        config["knowledge_config"] = str(resolved)
    return config


def check(config: dict[str, str]) -> None:
    """Verify the local database and capture service are available without reading fact text."""
    env = os.environ.copy()
    if "knowledge_config" in config:
        env["KNOWLEDGE_CONFIG"] = config["knowledge_config"]
    process = subprocess.run(
        [config["python"], str(HERE / "plugin" / "assets" / "knowledge_bridge.py"), config["project"]],
        input=json.dumps({"action": "check"}), text=True, capture_output=True,
        cwd=config["project"], env=env, timeout=60, check=False,
    )
    if process.returncode:
        raise ValueError("The Knowledge Python environment could not start the bridge. Run `uv sync` first.")
    try:
        response = json.loads(process.stdout)
    except ValueError:
        raise ValueError("The Knowledge health check did not return a valid result.") from None
    if not response.get("ok"):
        raise ValueError(response.get("error", "The Knowledge health check failed."))
    print(f"Knowledge ready ({response['result']['normal_active_facts']} active normal facts).")


def _stage_runtime(stage: Path) -> None:
    for name in PLUGIN_FILES:
        destination = stage / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE / "plugin" / name, destination)


def install(data: Path, config: dict[str, str]) -> None:
    """Install or upgrade the runtime, preserving plugin-owned data and setting this machine’s binding."""
    data = data.expanduser().absolute()
    if not data.is_dir():
        raise ValueError("Open LearnHarness once first, or pass its existing learning-data directory.")
    check(config)
    plugins = data / "plugins"
    plugins.mkdir(exist_ok=True)
    target = plugins / PLUGIN_ID
    dist = target / "dist"
    plugin_data = target / "data"
    config_file = plugin_data / "config.json"
    for directory in (target, dist, plugin_data):
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise ValueError(f"Refusing a symlink or non-directory at {directory}.")
    if config_file.is_symlink() or (config_file.exists() and not config_file.is_file()):
        raise ValueError("Refusing an invalid plugin configuration file.")
    plugin_data.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".knowledge-bridge-", dir=plugins) as directory:
        stage = Path(directory)
        staged_dist = stage / "dist"
        _stage_runtime(staged_dist)
        staged_config = stage / "config.json"
        staged_config.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        staged_config.chmod(0o600)
        previous_dist = stage / "previous-dist"
        if dist.exists():
            dist.replace(previous_dist)
        try:
            staged_dist.replace(dist)
            staged_config.replace(config_file)
        except OSError:
            if dist.exists():
                dist.replace(staged_dist)
            if previous_dist.exists():
                previous_dist.replace(dist)
            raise
    print(f"Installed {target}")
    print("Open LearnHarness Settings → Community plugins, refresh the list, and enable Knowledge Database. Restart when upgrading an already loaded plugin.")


def _configuration_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--knowledge-checkout", type=Path, default=REPO,
                        help="Existing Knowledge checkout (default: this repository).")
    parser.add_argument("--python", type=Path, default=Path(sys.executable),
                        help="Interpreter in the checkout's Knowledge environment (default: current interpreter).")
    config = os.environ.get("KNOWLEDGE_CONFIG") or None
    parser.add_argument("--knowledge-config", type=Path, default=Path(config) if config else None,
                        help="Optional configuration path to retain for desktop launches (defaults to KNOWLEDGE_CONFIG).")


def main(argv: list[str] | None = None) -> int:
    """Expose the integration's build, install and read-only health-check targets."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build_parser = sub.add_parser("build", help="Build a deterministic ZIP of the LearnHarness runtime files.")
    build_parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    check_parser = sub.add_parser("check", help="Check the existing Knowledge database and review service.")
    _configuration_options(check_parser)
    install_parser = sub.add_parser("install", help="Install the plugin and configure it for this machine.")
    _configuration_options(install_parser)
    install_parser.add_argument("--learning-data", type=Path, default=learning_data_directory(),
                                help="Existing LearnHarness learning-data directory (platform default if omitted).")
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            build(args.output)
        else:
            config = prepare_config(args.knowledge_checkout, args.python, args.knowledge_config)
            if args.command == "check":
                check(config)
            else:
                install(args.learning_data, config)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
