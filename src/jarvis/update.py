"""`jarvis update`: bring an install up to date without starting over.

Two kinds of install exist:

- a git clone (Linux, or anyone who cloned): `git pull --ff-only`;
- an unzipped download (the Windows release zip): fetch the newest code as a
  zip from GitHub and lay it over this folder.

Either way the user's own files are never overwritten: keys, config, memory,
profile, terms and personas. A file of theirs that is missing (say, a persona
a new version ships) is added. The code folders `src/` and `tests/` are
replaced whole, so a file removed upstream does not linger. Afterwards the
package is reinstalled into .venv, in case the dependencies changed.

Downloads come from the newest GitHub release (pre-releases count), so
testers only get versions that were actually released; with no release yet,
the main branch is used. The release tag is written to RELEASE, which the app
compares with GitHub to show an "update available" note.

The app's "update now" button starts `update --wait --relaunch <mode>` in a
new process and closes itself: the updater waits for Hive's port to go quiet,
updates, and opens Hive again. Installs from before that button (v0.1, v0.2)
can run this file on its own (see upgrade.ps1 / upgrade.sh): it needs nothing
but the standard library.

Before a zip update the code it replaces is copied to .update-backup/, and
`update --undo` puts it back.

The private install the beta is built from is never updated: it is the
source, and the public build is a rewritten copy of it.
"""

from __future__ import annotations

import http.client
import io
import json
import re
import socket
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from urllib.request import Request, urlopen

# Theirs: added when missing, never replaced.
KEEP = {".env", "config.toml", "User.md", "User.md.bak", "terms.txt", "personas", "data"}
# Never touched at all.
SKIP = {".git", ".venv", ".beta-build", "__pycache__", ".update-backup"}
# Code: replaced whole, so deleted files go too.
REPLACE = {"src", "tests"}
# Only the private source install has this; the beta build leaves it out.
SOURCE_MARKER = Path("tools") / "make_beta.py"
# The release tag this install came from, e.g. "v0.3".
RELEASE_FILE = "RELEASE"
BACKUP_DIR = ".update-backup"

MAX_ZIP_BYTES = 200 * 1024 * 1024
_VERSION_RE = re.compile(r'__version__\s*=\s*"([^"]+)"')


class UpdateError(RuntimeError):
    """The update could not finish; the message says why in plain words."""


def github_repo(url: str) -> str:
    """'owner/name' from a GitHub URL, or '' when it is not one."""
    match = re.match(r"^(?:https://github\.com/|git@github\.com:)([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url.strip())
    return f"{match.group(1)}/{match.group(2)}" if match else ""


def zip_url(repo: str, branch: str = "main", tag: str = "") -> str:
    if tag:
        return f"https://github.com/{repo}/archive/refs/tags/{tag}.zip"
    return f"https://github.com/{repo}/archive/refs/heads/{branch}.zip"


def read_release(root: Path) -> str:
    try:
        return (root / RELEASE_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _fetch_json(url: str):
    request = Request(url, headers={"User-Agent": "hive-updater", "Accept": "application/vnd.github+json"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read(2 * 1024 * 1024))
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise UpdateError(f"could not ask GitHub for releases: {exc}") from exc


def latest_release(repo: str, fetch_json=_fetch_json) -> dict:
    """The newest published release (pre-releases included), or {} when none.

    Returns {"tag", "name", "url", "notes"}.
    """
    releases = fetch_json(f"https://api.github.com/repos/{repo}/releases?per_page=10")
    if not isinstance(releases, list):
        return {}
    for release in releases:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        tag = str(release.get("tag_name") or "")
        if not re.fullmatch(r"[\w.-]+", tag):
            continue
        return {
            "tag": tag,
            "name": str(release.get("name") or tag),
            "url": str(release.get("html_url") or ""),
            "notes": str(release.get("body") or "")[:4000],
        }
    return {}


def newer(tag: str, than: str) -> bool:
    """True when release tag `tag` (v0.3) is newer than `than` (v0.2)."""
    def parts(text: str) -> tuple[int, ...] | None:
        match = re.fullmatch(r"v?(\d+(?:\.\d+)*)", (text or "").strip())
        return tuple(int(n) for n in match.group(1).split(".")) if match else None

    a, b = parts(tag), parts(than)
    if a is None or b is None:
        return bool(tag) and tag != than
    return a > b


def hive_running(port: int, host: str = "127.0.0.1") -> bool:
    """True when something answers on Hive's port, i.e. Hive is probably open."""
    if not port:
        return False
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def read_version(root: Path) -> str:
    try:
        text = (root / "src" / "jarvis" / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return "unknown"
    match = _VERSION_RE.search(text)
    return match.group(1) if match else "unknown"


def is_source_install(root: Path) -> bool:
    return (root / SOURCE_MARKER).is_file()


def _download(url: str, attempts: int = 3) -> bytes:
    """Fetch the zip. GitHub sometimes cuts a download short, so try a few times."""
    request = Request(url, headers={"User-Agent": "hive-updater"})
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            with urlopen(request, timeout=60) as response:
                data = response.read(MAX_ZIP_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:
            last = exc
            if attempt + 1 < attempts:
                print(f"  download interrupted ({type(exc).__name__}), trying again ...", flush=True)
                time.sleep(2 * (attempt + 1))
            continue
        if len(data) > MAX_ZIP_BYTES:
            raise UpdateError("the download is far bigger than Hive should be; stopped")
        return data
    raise UpdateError(f"could not download {url}: {last}")


def _extract(data: bytes, into: Path) -> Path:
    """Unzip safely and return the single top folder GitHub puts everything in."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise UpdateError("the download is not a zip file") from exc
    with archive:
        for member in archive.namelist():
            path = PurePosixPath(member)
            if path.is_absolute() or ".." in path.parts or "\\" in member:
                raise UpdateError(f"refusing an unsafe path in the zip: {member}")
        archive.extractall(into)
        # zipfile drops Unix permissions; put the executable bit back
        # (./hive, upgrade.sh) or the launcher stops working after an update.
        for info in archive.infolist():
            mode = (info.external_attr >> 16) & 0o777
            if mode & 0o111 and not info.is_dir():
                path = into / info.filename
                path.chmod(path.stat().st_mode | (mode & 0o111))
    tops = [p for p in into.iterdir() if p.is_dir()]
    if len(tops) != 1 or not (tops[0] / "src" / "jarvis").is_dir():
        raise UpdateError("the download does not look like Hive")
    return tops[0]


def _same(a: Path, b: Path) -> bool:
    try:
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def _tree_differs(new: Path, old: Path) -> bool:
    if not old.is_dir():
        return True
    def ours(path: Path, base: Path) -> bool:
        # Made on this machine, not shipped: bytecode and pip's egg-info.
        return path.is_file() and not any(
            part == "__pycache__" or part.endswith(".egg-info") for part in path.relative_to(base).parts
        )

    new_files = {p.relative_to(new) for p in new.rglob("*") if ours(p, new)}
    old_files = {p.relative_to(old) for p in old.rglob("*") if ours(p, old)}
    if new_files != old_files:
        return True
    return any(not _same(new / rel, old / rel) for rel in new_files)


def overlay(source: Path, root: Path) -> list[str]:
    """Lay a fresh copy over the install. Returns what changed."""
    changed: list[str] = []
    for entry in sorted(source.iterdir()):
        name = entry.name
        target = root / name
        if name in SKIP:
            continue
        if name in KEEP:
            # Only fill in what is missing, file by file.
            files = [entry] if entry.is_file() else [p for p in entry.rglob("*") if p.is_file()]
            for path in files:
                dest = root / path.relative_to(source)
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, dest)
                    changed.append(str(path.relative_to(source)).replace("\\", "/") + " (new)")
            continue
        if entry.is_dir():
            if name in REPLACE or not target.exists():
                if not _tree_differs(entry, target):
                    continue
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(entry, target)
                changed.append(name + "/")
            else:
                for path in entry.rglob("*"):
                    if not path.is_file():
                        continue
                    dest = root / path.relative_to(source)
                    if dest.exists() and _same(path, dest):
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, dest)
                    changed.append(str(path.relative_to(source)).replace("\\", "/"))
            continue
        if target.exists() and _same(entry, target):
            continue
        shutil.copy2(entry, target)
        changed.append(name)
    return changed


def _backup(source: Path, root: Path) -> None:
    """Copy what an overlay of `source` would replace into .update-backup/."""
    backup = root / BACKUP_DIR
    if backup.exists():
        shutil.rmtree(backup)
    backup.mkdir()
    added: list[str] = []
    names = {entry.name for entry in source.iterdir()} | {RELEASE_FILE}  # RELEASE is written after
    for name in sorted(names):
        if name in SKIP or name in KEEP:
            continue
        target = root / name
        if not target.exists():
            added.append(name)
        elif target.is_dir():
            shutil.copytree(target, backup / name, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(target, backup / name)
    manifest = {"version": read_version(root), "release": read_release(root), "added": sorted(added)}
    (backup / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def undo(root: Path) -> str:
    """Put back the code from before the last update. Returns the old version."""
    backup = root / BACKUP_DIR
    manifest_path = backup / "manifest.json"
    if not manifest_path.is_file():
        raise UpdateError("there is no earlier version saved to go back to")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for name in manifest.get("added", []):
        target = root / name
        if name in SKIP or name in KEEP or "/" in name or "\\" in name or name in {"", ".", ".."}:
            continue
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    for entry in backup.iterdir():
        if entry.name == "manifest.json":
            continue
        target = root / entry.name
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
        if entry.is_dir():
            shutil.copytree(entry, target)
        else:
            shutil.copy2(entry, target)
    shutil.rmtree(backup)
    return str(manifest.get("version") or "unknown")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, text=True, capture_output=True)


def update_git(root: Path) -> bool:
    """Pull a clone. True when something new arrived."""
    if shutil.which("git") is None:
        raise UpdateError("this is a git clone but git is not installed")
    before = _git(root, "rev-parse", "HEAD").stdout.strip()
    pulled = _git(root, "pull", "--ff-only")
    if pulled.returncode != 0:
        detail = (pulled.stderr or pulled.stdout).strip().splitlines()
        hint = detail[-1] if detail else "git pull failed"
        raise UpdateError(
            f"git pull did not work: {hint}\n"
            "If you edited Hive's own files, `git stash` them first, then update again."
        )
    return _git(root, "rev-parse", "HEAD").stdout.strip() != before


def update_zip(root: Path, repo: str, branch: str = "main", fetch=_download, tag: str = "") -> list[str]:
    """Download the newest code and lay it over this folder.

    With `tag`, that release is fetched; otherwise the branch.
    """
    if is_source_install(root):
        raise UpdateError(
            "this is the source install the beta is built from; it is never "
            "overwritten by a download"
        )
    data = fetch(zip_url(repo, branch, tag))
    with tempfile.TemporaryDirectory(prefix="hive-update-") as tmp:
        source = _extract(data, Path(tmp))
        if not any(True for _ in _changes_preview(source, root)):
            return []
        _backup(source, root)
        changed = overlay(source, root)
    if tag and read_release(root) != tag:
        (root / RELEASE_FILE).write_text(tag + "\n", encoding="utf-8")
    return changed


def _changes_preview(source: Path, root: Path):
    """Yield something when an overlay would change anything."""
    for entry in source.iterdir():
        name = entry.name
        if name in SKIP:
            continue
        target = root / name
        if name in KEEP:
            files = [entry] if entry.is_file() else [p for p in entry.rglob("*") if p.is_file()]
            if any(not (root / p.relative_to(source)).exists() for p in files):
                yield name
            continue
        if entry.is_dir():
            if name in REPLACE or not target.exists():
                if _tree_differs(entry, target):
                    yield name
            elif any(
                p.is_file() and not _same(p, root / p.relative_to(source)) for p in entry.rglob("*")
            ):
                yield name
        elif not (target.exists() and _same(entry, target)):
            yield name


def reinstall(root: Path) -> bool:
    """pip install -e . into the venv this is running from."""
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "-e", "."],
        cwd=root,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        print(result.stdout[-2000:] + result.stderr[-2000:])
    return result.returncode == 0


def find_repo(root: Path, configured: str) -> str:
    """Where updates come from: the config's GitHub repo, else the git remote."""
    repo = github_repo(configured)
    if repo:
        return repo
    if (root / ".git").exists() and shutil.which("git"):
        return github_repo(_git(root, "remote", "get-url", "origin").stdout.strip())
    return ""


def wait_until_closed(port: int, timeout: float = 90.0) -> bool:
    """Wait for Hive to let go of its port. True when it did."""
    deadline = time.monotonic() + timeout
    while hive_running(port):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.5)
    time.sleep(1.0)  # let the old process finish exiting and release its files
    return True


def relaunch(root: Path, mode: str) -> None:
    """Open Hive again the way the user starts it, in its own process."""
    import os

    env = dict(os.environ, HIVE_RESTARTED="1")
    env.pop("HIVE_NO_UTF8_RERUN", None)
    args = [] if mode in {"", "window"} else [mode]
    if os.name == "nt":
        subprocess.Popen(
            ["cmd", "/c", "hive.cmd", *args],
            cwd=root,
            env=env,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
    else:
        # Straight to Python: the `hive` launcher always opens the window.
        env["PYTHONPATH"] = "src"
        subprocess.Popen(
            [sys.executable, "-m", "jarvis", mode or "window"],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


def run(
    root: Path,
    configured_repo: str = "",
    branch: str = "main",
    *,
    port: int = 0,
    undo_last: bool = False,
    force: bool = False,
    wait: bool = False,
    relaunch_mode: str | None = None,
    fetch_json=_fetch_json,
) -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)  # progress shows up in the log as it happens
    except (AttributeError, ValueError):
        pass
    if wait and port:
        print("waiting for Hive to close ...")
        if not wait_until_closed(port):
            print("update failed: Hive did not close. Close it yourself and run the update again.")
            return 1
    try:
        code = _run(root, configured_repo, branch, port=port, undo_last=undo_last, force=force, fetch_json=fetch_json)
    except Exception as exc:  # anything unplanned: still reopen Hive below
        import traceback

        traceback.print_exc()
        print(f"update failed: {type(exc).__name__}: {exc}")
        code = 1
    if relaunch_mode is not None:
        if code != 0 and sys.platform == "win32":
            try:
                input("The update did not finish (see above). Press Enter to open Hive as it was. ")
            except (EOFError, OSError):
                pass
        print("opening Hive again ...")
        try:
            relaunch(root, relaunch_mode)
        except OSError as exc:
            print(f"could not reopen Hive ({exc}); start it the usual way.")
            return 1
    return code


def _run(
    root: Path,
    configured_repo: str,
    branch: str,
    *,
    port: int,
    undo_last: bool,
    force: bool,
    fetch_json,
) -> int:
    old = read_version(root)
    print(f"Hive {old} in {root}")
    try:
        if is_source_install(root):
            raise UpdateError(
                "this is the source install the beta is built from (it has "
                "tools/make_beta.py), so there is nothing to download over it"
            )
        if not force and hive_running(port):
            raise UpdateError(
                f"Hive looks like it is still running (something answers on port {port}). "
                "Close it first, then update again. (Use --force to update anyway.)"
            )
        if undo_last:
            if (root / ".git").exists() and not (root / BACKUP_DIR).exists():
                raise UpdateError("this is a git clone: use `git log` and `git checkout` to go back")
            previous = undo(root)
            print(f"went back to {previous}.")
            changed = True
        elif (root / ".git").exists():
            print("updating the git clone ...")
            changed = update_git(root)
        else:
            repo = find_repo(root, configured_repo)
            if not repo:
                raise UpdateError(
                    "no update source: set [feedback] issues in config.toml to the "
                    "GitHub repo you downloaded Hive from"
                )
            try:
                release = latest_release(repo, fetch_json)
            except UpdateError as exc:
                print(f"  ({exc}; using the {branch} branch)")
                release = {}
            tag = release.get("tag", "")
            what = f"release {tag}" if tag else f"the {branch} branch"
            print(f"downloading {what} from github.com/{repo} ...")
            files = update_zip(root, repo, branch, tag=tag)
            changed = bool(files)
            for name in files[:30]:
                print(f"  updated {name}")
            if len(files) > 30:
                print(f"  ... and {len(files) - 30} more")
    except UpdateError as exc:
        print(f"update failed: {exc}")
        return 1
    if not changed:
        print(f"already up to date ({old}).")
        return 0
    print("refreshing the Python packages ...")
    if not reinstall(root):
        print("the code is updated, but reinstalling packages failed (see above).")
        return 1
    new = read_version(root)
    if undo_last:
        print(f"now on {new}. Your config, keys, memory and personas were not touched.")
    else:
        print(f"updated: {old} -> {new}. Your config, keys, memory and personas were kept.")
        if (root / BACKUP_DIR).exists():
            print("Something wrong with the new version? `update --undo` goes back.")
    print("Start Hive again to use the new version.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """`python update.py [folder] [--repo owner/name]`: for installs without `jarvis update`."""
    import argparse

    parser = argparse.ArgumentParser(description="Update a Hive folder to the newest release.")
    parser.add_argument("root", nargs="?", default=".", help="the Hive folder (default: here)")
    parser.add_argument("--repo", default="", help="GitHub owner/name to download from")
    parser.add_argument("--port", type=int, default=8777, help="Hive's port, to check it is closed")
    parser.add_argument("--force", action="store_true", help="update even if Hive looks open")
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    if not (root / "src" / "jarvis").is_dir():
        print(f"{root} is not a Hive folder (no src/jarvis in it).")
        return 1
    configured = f"https://github.com/{args.repo}" if args.repo else ""
    return run(root, configured, port=args.port, force=args.force)


if __name__ == "__main__":
    raise SystemExit(main())
