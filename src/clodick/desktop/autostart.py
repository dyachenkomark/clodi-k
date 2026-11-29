"""Запуск вместе с Windows: ярлык в папке «Автозагрузка» этого пользователя.

Раньше была запись в HKCU\\...\\Run. Её включали из процессов, запущенных внутри
приложения Claude: оно упаковано (MSIX), и его процессы пишут в свою копию HKCU,
которую Windows при входе не видит. Ярлык создаёт сам енот, запущенный из Проводника.
Старую запись убираем, если она видна, чтобы не было двух способов.

Права администратора не нужны. Выключить — снять галочку в меню или удалить ярлык
из shell:startup.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "cloDICK"
SHORTCUT_NAME = "cloDICK.lnk"

# Ярлык создаёт COM-объект WScript.Shell: так .lnk пишется без лишних библиотек.
# Пути приходят через переменные окружения, чтобы не возиться с кавычками.
_CREATE = (
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:CLODICK_LNK); "
    "$s.TargetPath = $env:CLODICK_TARGET; $s.Arguments = $env:CLODICK_ARGS; "
    "$s.WorkingDirectory = $env:CLODICK_DIR; $s.Save()"
)


def supported() -> bool:
    return sys.platform == "win32"


def target() -> tuple[Path, str]:
    """Чем запускать: оконный clodick-gui.exe рядом с интерпретатором, без консоли."""
    scripts = Path(sys.executable).parent
    gui = scripts / "clodick-gui.exe"
    if gui.is_file():
        return gui, ""
    pythonw = scripts / "pythonw.exe"
    runner = pythonw if pythonw.is_file() else Path(sys.executable)
    return runner, '-c "from clodick.app import gui_main; gui_main()"'


def command() -> str:
    path, args = target()
    return f'"{path}" {args}'.strip()


def shortcut_path() -> Path:
    startup = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"
    return startup / SHORTCUT_NAME


def is_enabled() -> bool:
    return supported() and shortcut_path().is_file()


def set_enabled(on: bool) -> None:
    if not supported():
        return
    _remove_run_entry()
    link = shortcut_path()
    if not on:
        link.unlink(missing_ok=True)
        return
    path, args = target()
    link.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ | {
        "CLODICK_LNK": str(link),
        "CLODICK_TARGET": str(path),
        "CLODICK_ARGS": args,
        "CLODICK_DIR": str(path.parent),
    }
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _CREATE],
        env=env,
        check=True,
        timeout=30,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if not link.is_file():
        raise OSError(f"Shortcut was not created: {link}")


def migrate() -> bool:
    """Была запись в Run: заменить её ярлыком. True — заменили."""
    if not supported() or not _has_run_entry():
        return False
    set_enabled(True)
    return True


def _has_run_entry() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, VALUE_NAME)
        return True
    except OSError:
        return False


def _remove_run_entry() -> None:
    import winreg

    with (
        contextlib.suppress(OSError),
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key,
    ):
        winreg.DeleteValue(key, VALUE_NAME)
