"""Hive as a window instead of a tab.

The client is the same HTML/CSS/JS the browser gets, rendered by WebKitGTK
inside a GTK window. No second UI, no Electron, no bundle: the page is served by
the in-process server on loopback, exactly like `jarvis serve`, so the terminal,
the browser and this window all see one service and one session store.

Two things a browser could not give us: the window (own taskbar entry, own icon,
Ctrl+Q) and the microphone. The mic is not a WebView permission here; the page
talks to `/api/mic`, and the server records with `arecord` and transcribes with
whisper, the same code the terminal uses.

GTK3 and WebKitGTK live in the system interpreter, not the venv. Appending the
system site-packages is enough: the ABI is the same Python 3.14, and venv
packages still win because they come first on sys.path.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
import webbrowser
from urllib.request import urlopen

from .config import Config
from .server import RemoteListener, Server, Service

WEB_ROOT = Path(__file__).with_name("web")
SHUTDOWN_BUDGET_S = 12.0


def _gtk():
    """Import GTK from the system interpreter without a second venv."""
    library = f"/usr/lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    for candidate in (library, "/usr/lib/python3/dist-packages"):
        if Path(candidate).is_dir() and candidate not in sys.path:
            sys.path.append(candidate)
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gdk, GLib, Gtk, WebKit2

    return Gdk, GLib, Gtk, WebKit2


def _answering(url: str, name: str, timeout: float = 0.6) -> bool:
    try:
        with urlopen(f"{url}/api/state", timeout=timeout) as response:
            body = response.read(2048)
    except OSError:
        return False
    return name.encode() in body


def _wait_for(url: str, name: str, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _answering(url, name):
            return True
        time.sleep(0.1)
    return False


def _app_browser() -> str | None:
    """A Chromium-family browser that can open a page as its own app window."""
    names = ["msedge", "chrome", "google-chrome", "chromium", "chromium-browser", "brave"]
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        for base in filter(None, (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA"))):
            for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
                path = Path(base) / rel
                if path.is_file():
                    return str(path)
    return None


def open_app_window(url: str) -> None:
    browser = _app_browser()
    if browser:
        try:
            subprocess.Popen([browser, f"--app={url}", "--window-size=1200,840"])
            return
        except OSError:
            pass
    webbrowser.open(url)


def run_browser_app(cfg: Config, host: str = "127.0.0.1", port: int = 8777, quiet: bool = False) -> int:
    """No GTK (Windows, macOS, a bare Linux): the server plus an app-style browser window."""
    from .server import serve

    base = f"http://{host}:{port}"
    if _answering(base, cfg.identity.name):
        open_app_window(base)  # one server per machine: just another window
        return 0

    def opener() -> None:
        if _wait_for(base, cfg.identity.name, timeout=60):
            open_app_window(base)

    # After "update now" the old window is still open and reloads by itself.
    if not os.environ.pop("HIVE_RESTARTED", ""):
        threading.Thread(target=opener, daemon=True).start()
    print(f"{cfg.identity.name} opens in a browser window. Keep this window open: closing it stops {cfg.identity.name}.")
    return serve(cfg, host=host, port=port, quiet=quiet)


def run_window(cfg: Config, host: str = "127.0.0.1", port: int = 8777, quiet: bool = False) -> int:
    try:
        Gdk, GLib, Gtk, WebKit2 = _gtk()
    except (ImportError, ValueError, OSError):
        return run_browser_app(cfg, host, port, quiet)

    base = f"http://{host}:{port}"
    service: Service | None = None
    httpd: Server | None = None

    # One server per machine: a second launch is another window on the same one.
    if not _answering(base, cfg.identity.name):
        service = Service(cfg)
        httpd = Server((host, port), service, quiet=quiet)
        # The phone door belongs to whichever process owns the service.
        service.remote_listener = RemoteListener(service, quiet=quiet)
        if cfg.remote.enabled and not service.remote_listener.start():
            print(f"phone app: {service.remote_listener.error}", file=sys.stderr)
        port = httpd.server_address[1]
        service.port = port
        base = f"http://{host}:{port}"
        threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            daemon=True,
        ).start()
        if not _wait_for(base, cfg.identity.name):
            print(f"could not start the service on {base}", file=sys.stderr)
            return 1
        if cfg.voice.warm:
            service.warm_voice()
        print(f"{cfg.identity.name} is open at {base}")

    state = {"closing": False}

    def stop_service() -> None:
        if service is None:
            return
        if service.remote_listener is not None:
            service.remote_listener.stop()
        try:
            service.shutdown()  # one exit summary per touched session
        finally:
            if httpd is not None:
                httpd.shutdown()

    def close_window(*_args) -> None:
        window.hide()
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        if not state["closing"]:
            state["closing"] = True
            if service is not None:
                thread = threading.Thread(target=stop_service, daemon=True)
                thread.start()
                thread.join(SHUTDOWN_BUDGET_S)
        Gtk.main_quit()

    GLib.set_prgname("hive")
    GLib.set_application_name(cfg.identity.name)

    window = Gtk.Window()
    window.set_title(cfg.identity.name)
    window.set_wmclass("hive", "hive")
    window.set_default_size(1200, 840)
    window.set_size_request(880, 560)
    icon = WEB_ROOT / "icon.svg"
    if icon.is_file():
        try:
            window.set_icon_from_file(str(icon))
        except Exception:  # a missing loader must not stop the app
            pass
    window.connect("destroy", close_window)

    view = WebKit2.WebView()
    settings = view.get_settings()
    settings.set_enable_developer_extras(True)
    settings.set_enable_javascript(True)
    if os.environ.get("HIVE_SOFTWARE"):
        settings.set_hardware_acceleration_policy(
            WebKit2.HardwareAccelerationPolicy.NEVER
        )
    view.load_uri(base + "/")
    window.add(view)

    def on_key(_widget, event) -> bool:
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        key = event.keyval
        if ctrl and key in (Gdk.KEY_q, Gdk.KEY_w):
            close_window()
            return True
        if ctrl and key == Gdk.KEY_r:
            view.reload()
            return True
        if ctrl and shift and key in (Gdk.KEY_i, Gdk.KEY_I):
            view.get_inspector().show()
            return True
        if key == Gdk.KEY_F11:
            if window.get_window() is not None and window.is_maximized():
                window.unmaximize()
            else:
                window.fullscreen()
            return True
        return False

    window.connect("key-press-event", on_key)

    window.show_all()

    # Docs and layout checks without photographing the user's desktop:
    # HIVE_SHOT=/tmp/x.png renders the page and quits.
    shot = os.environ.get("HIVE_SHOT")
    if shot:
        def save_snapshot(view_, result) -> None:
            try:
                surface = view_.get_snapshot_finish(result)
                surface.write_to_png(shot)
                print(f"saved {shot}")
            except Exception as exc:
                print(f"snapshot failed: {exc}", file=sys.stderr)
            Gtk.main_quit()

        def take_snapshot(*_args) -> bool:
            view.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.NONE, None, save_snapshot)
            return False

        view.connect("load-changed", lambda _v, event: (
            GLib.timeout_add(1500, take_snapshot)
            if event == WebKit2.LoadEvent.FINISHED else None
        ))

    Gtk.main()

    if httpd is not None:
        httpd.server_close()
    return 0
