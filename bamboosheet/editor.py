"""Find a code editor on this computer and open a file in it."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from .codegen import OpError

# Editors with a window. $EDITOR is not used: it is mostly one that needs a terminal, and there is none here.
_COMMANDS = [("code", "VS Code"), ("cursor", "Cursor"), ("windsurf", "Windsurf"), ("codium", "VSCodium"), ("code-insiders", "VS Code Insiders"),
             ("zed", "Zed"), ("zeditor", "Zed"), ("subl", "Sublime Text"), ("pycharm", "PyCharm"), ("charm", "PyCharm"), ("spyder", "Spyder"),
             ("kate", "Kate"), ("gnome-text-editor", "Text Editor"), ("gedit", "gedit")]
_MAC_APPS = [("Visual Studio Code", "VS Code"), ("Cursor", "Cursor"), ("Windsurf", "Windsurf"), ("VSCodium", "VSCodium"), ("Zed", "Zed"),
             ("Sublime Text", "Sublime Text"), ("PyCharm", "PyCharm"), ("PyCharm CE", "PyCharm")]
_WAIT = 1.0  # a command that fails does so at once; one that opened a window may stay


def find() -> tuple[list, str] | None:
    """(command, name to show) of the editor to use: $BAMBOOSHEET_EDITOR, else the first known one that is installed."""
    own = os.environ.get("BAMBOOSHEET_EDITOR", "").strip()
    if own:
        # a path with spaces may be given as it is
        try:
            cmd = [own] if shutil.which(own) else [x.strip('"') for x in shlex.split(own, posix=os.name != "nt")]
        except ValueError:  # a quote that is not closed
            raise OpError(f"BAMBOOSHEET_EDITOR is set to {own}, which cannot be read: a quote is not closed.") from None
        exe = shutil.which(cmd[0]) if cmd else None
        if not exe:
            raise OpError(f"BAMBOOSHEET_EDITOR is set to {own}, which cannot be found.")
        return [exe, *cmd[1:]], Path(cmd[0]).stem
    for command, name in _COMMANDS:
        exe = shutil.which(command)
        if exe:
            return [exe], name
    if sys.platform == "darwin":
        for app, name in _MAC_APPS:
            if any((root / f"{app}.app").exists() for root in (Path("/Applications"), Path.home() / "Applications")):
                return ["open", "-a", app], name
    return None


def launch(command: list, name: str, path: Path) -> None:
    """Open `path`, without waiting for the editor to be closed."""
    if command[0].lower().endswith((".cmd", ".bat")) and set(str(path)) & set('&|<>^%"'):
        raise OpError(f"{name} cannot be started with this path, because of the special characters in it.")  # cmd.exe would run them
    try:
        p = subprocess.Popen([*command, str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             cwd=path.parent, start_new_session=True)
    except OSError as e:
        raise OpError(f"{name} could not be started: {e.strerror or e}.") from None
    try:
        code = p.wait(_WAIT)
    except subprocess.TimeoutExpired:
        threading.Thread(target=p.wait, daemon=True).start()  # collects the process when the editor is closed
        return
    if code:
        raise OpError(f"{name} could not be started (it stopped with code {code}).")
