"""Apply or revert an approved self-dev commit while Ultron is closed."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import psutil

ROOT = Path(__file__).resolve().parents[1]


def _ultron_running() -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.4)
        if sock.connect_ex(("127.0.0.1", 8001)) == 0:
            return True
    for process in psutil.process_iter(["pid", "cmdline"]):
        try:
            if process.pid != os.getpid() and "ultron.ultron_desktop" in " ".join(
                process.info.get("cmdline") or []
            ):
                return True
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
    return False


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("apply", "rollback"):
        print("Uso: python scripts/apply_self_dev_offline.py apply|rollback")
        return 2
    if _ultron_running():
        print("Cierra Ultrón desde la bandeja antes de aplicar o revertir cambios.")
        return 2
    desktop_python = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if not desktop_python.is_file():
        print("No encuentro el ejecutable de escritorio de Ultrón.")
        return 2
    os.environ.setdefault(
        "OPENJARVIS_HOME", str(Path(os.environ["LOCALAPPDATA"]) / "OpenUltronData")
    )
    os.environ["ULTRON_SELF_DEV_OFFLINE_APPLY"] = "1"
    sys.path.insert(0, str(ROOT / "src"))
    from ultron.server import self_dev

    action = sys.argv[1]
    result = (
        self_dev.apply("apply it")
        if action == "apply"
        else self_dev.rollback("revertir el cambio")
    )
    print(result)
    if not result.startswith(("Apliqué", "Revertí")):
        return 1
    subprocess.Popen(
        [str(desktop_python), "-m", "ultron.ultron_desktop"],
        cwd=ROOT,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )
    for _ in range(30):
        time.sleep(1)
        try:
            with urlopen("http://127.0.0.1:8001/health", timeout=1) as response:
                if json.load(response).get("status") == "ok":
                    print("Ultrón volvió a iniciar.")
                    return 0
        except (OSError, ValueError, URLError):
            pass
    print("Los archivos se aplicaron, pero no pude confirmar el reinicio de Ultrón.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
