"""python -m jarvis"""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__
from .config import load_config
from .loop import run_text


def _utf8_on_windows(argv: list[str] | None) -> int | None:
    """Windows Pythons before 3.15 read and write files as cp1252 unless UTF-8
    mode is on. Rather than risk mangled personas and memory, rerun in it."""
    if os.name != "nt" or sys.flags.utf8_mode or os.environ.get("HIVE_NO_UTF8_RERUN"):
        return None
    import subprocess

    env = dict(os.environ, PYTHONUTF8="1", HIVE_NO_UTF8_RERUN="1")
    command = [sys.executable, "-X", "utf8", "-m", "jarvis", *(sys.argv[1:] if argv is None else argv)]
    try:
        return subprocess.call(command, env=env)
    except KeyboardInterrupt:
        return 130


def main(argv: list[str] | None = None) -> int:
    rerun = _utf8_on_windows(argv)
    if rerun is not None:
        return rerun
    parser = argparse.ArgumentParser(
        prog="jarvis", description="Personal assistant: terminal, voice, or web"
    )
    parser.add_argument(
        "mode",
        nargs="?",
        choices=["run", "serve", "window", "update"],
        default="run",
        help=(
            "run the terminal (default), serve in a browser, open the app window, "
            "or update Hive to the newest version"
        ),
    )
    parser.add_argument("--text", action="store_true", help="text only (default)")
    parser.add_argument(
        "--voice",
        action="store_true",
        help="voice first: Enter records, Enter again stops",
    )
    parser.add_argument("--host", default=None, help="bind address for the service")
    parser.add_argument("--port", type=int, default=None, help="port for the service")
    parser.add_argument("--quiet", action="store_true", help="no request logging")
    parser.add_argument(
        "--dir",
        default=None,
        help="working directory for new sessions (default: [tools] workdir or the first root)",
    )
    parser.add_argument("--undo", action="store_true", help="update: go back to the version before the last update")
    parser.add_argument("--force", action="store_true", help="update: even if Hive looks like it is running")
    parser.add_argument("--wait", action="store_true", help=argparse.SUPPRESS)  # update: wait for Hive to close
    parser.add_argument("--relaunch", default=None, help=argparse.SUPPRESS)  # update: then reopen it in this mode
    parser.add_argument("--version", action="version", version=f"jarvis {__version__}")
    args = parser.parse_args(argv)

    if args.mode == "update":
        # Runs even when config.toml is broken: a fix may be in the update.
        from pathlib import Path

        from .update import run as run_update

        root = Path(__file__).resolve().parents[2]
        try:
            update_cfg = load_config()
            repo, port = update_cfg.feedback.issues, update_cfg.server.port
        except Exception:
            repo, port = "", 8777
        return run_update(
            root,
            repo,
            port=port,
            undo_last=args.undo,
            force=args.force,
            wait=args.wait,
            relaunch_mode=args.relaunch,
        )

    cfg = load_config()
    # The app's "update now" button reopens Hive the way it was started.
    os.environ["HIVE_LAUNCH_MODE"] = args.mode
    if args.dir:
        from dataclasses import replace
        from pathlib import Path

        workdir = Path(args.dir).expanduser().resolve()
        roots = [Path(root).resolve() for root in cfg.tools.roots]
        if workdir.is_dir() and any(workdir == r or r in workdir.parents for r in roots):
            cfg = replace(cfg, tools=replace(cfg.tools, workdir=workdir))
        else:
            print(f"--dir {workdir} is not a directory inside the allowed roots; ignored")
    if args.mode == "window":
        from .window import run_window

        return run_window(
            cfg,
            host=args.host or cfg.server.host,
            port=args.port or cfg.server.port,
            quiet=args.quiet or cfg.server.quiet,
        )
    if args.mode == "serve":
        from .server import serve

        return serve(
            cfg,
            host=args.host or cfg.server.host,
            port=args.port or cfg.server.port,
            quiet=args.quiet or cfg.server.quiet,
        )
    return run_text(cfg, voice_mode=args.voice)


if __name__ == "__main__":
    sys.exit(main())
