"""Whether this machine's shell really runs commands.

Wine ships a PowerShell stub that prints nothing and always exits 0; the shell
tests skip there instead of failing. Real Windows and Linux run them.
"""

import functools
import subprocess

from jarvis.tools.files import shell_argv


@functools.lru_cache(maxsize=1)
def shell_works() -> bool:
    try:
        done = subprocess.run(
            shell_argv("echo hive-probe"), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return "hive-probe" in done.stdout
