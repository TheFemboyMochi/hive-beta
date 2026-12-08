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

The private install the beta is built from is never updated: it is the
source, and the public build is a rewritten copy of it.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.request import Request, urlopen

# Theirs: added when missing, never replaced.
KEEP = {".env", "config.toml", "User.md", "User.md.bak", "terms.txt", "personas", "data"}
# Never touched at all.
SKIP = {".git", ".venv", ".beta-build", "__pycache__"}
# Code: replaced whole, so deleted files go too.
REPLACE = {"src", "tests"}
# Only the private source install has this; the beta build leaves it out.
SOURCE_MARKER = Path("tools") / "make_beta.py"

MAX_ZIP_BYTES = 200 * 1024 * 1024
_VERSION_RE = re.compile(r'__version__\s*=\s*"([^"]+)"')


class UpdateError(RuntimeError):
    """The update could not finish; the message says why in plain words."""


def github_repo(url: str) -> str:
    """'owner/name' from a GitHub URL, or '' when it is not one."""
    match = re.match(r"^(?:https://github\.com/|git@github\.com:)([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url.strip())
    return f"{match.group(1)}/{match.group(2)}" if match else ""


def zip_url(repo: str, branch: str = "main") -> str:
    return f"https://github.com/{repo}/archive/refs/heads/{branch}.zip"


def read_version(root: Path) -> str:
    try:
        text = (root / "src" / "jarvis" / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return "unknown"
    match = _VERSION_RE.search(text)
    return match.group(1) if match else "unknown"


def is_source_install(root: Path) -> bool:
    return (root / SOURCE_MARKER).is_file()


def _download(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "hive-updater"})
    try:
        with urlopen(request, timeout=60) as response:
            data = response.read(MAX_ZIP_BYTES + 1)
    except OSError as exc:
        raise UpdateError(f"could not download {url}: {exc}") from exc
    if len(data) > MAX_ZIP_BYTES:
        raise UpdateError("the download is far bigger than Hive should be; stopped")
    return data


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
    new_files = {p.relative_to(new) for p in new.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    old_files = {p.relative_to(old) for p in old.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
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


def update_zip(root: Path, repo: str, branch: str = "main", fetch=_download) -> list[str]:
    """Download the newest code and lay it over this folder."""
    if is_source_install(root):
        raise UpdateError(
            "this is the source install the beta is built from; it is never "
            "overwritten by a download"
        )
    data = fetch(zip_url(repo, branch))
    with tempfile.TemporaryDirectory(prefix="hive-update-") as tmp:
        source = _extract(data, Path(tmp))
        return overlay(source, root)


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


def run(root: Path, configured_repo: str = "", branch: str = "main") -> int:
    old = read_version(root)
    print(f"Hive {old} in {root}")
    try:
        if is_source_install(root):
            raise UpdateError(
                "this is the source install the beta is built from (it has "
                "tools/make_beta.py), so there is nothing to download over it"
            )
        if (root / ".git").exists():
            print("updating the git clone ...")
            changed = update_git(root)
        else:
            repo = find_repo(root, configured_repo)
            if not repo:
                raise UpdateError(
                    "no update source: set [feedback] issues in config.toml to the "
                    "GitHub repo you downloaded Hive from"
                )
            print(f"downloading the newest Hive from github.com/{repo} ...")
            files = update_zip(root, repo, branch)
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
    print(f"updated: {old} -> {new}. Your config, keys, memory and personas were kept.")
    print("Close Hive if it is running and start it again to use the new version.")
    return 0
