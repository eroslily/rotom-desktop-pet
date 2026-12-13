"""Start the Rotom pet when a Claude Code session starts, if it is not running.

Called by a SessionStart hook in ~/.claude/settings.json. It never restarts a
running pet: it only checks the pet's lock port (127.0.0.1:47613) and, when
nothing listens there, launches rotom_pet.py detached and returns at once.

Prints nothing, so the hook adds nothing to Claude's context.
Runs fully locally: no network calls, no model calls, no tokens.
"""
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path.home() / ".claude" / "rotom"
PET = ROOT / "rotom_pet.py"
LOCK_PORT = 47613          # same port rotom_pet.py binds while it runs

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000


def pet_running() -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.5)
    try:
        sock.connect(("127.0.0.1", LOCK_PORT))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def interpreter() -> str:
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")
    return str(windowless if windowless.exists() else exe)


def main() -> int:
    if pet_running() or not PET.exists():
        return 0
    subprocess.Popen(
        [interpreter(), str(PET)],
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
