"""Settings > Check automatically: a LaunchAgent that runs the installed app's own program with --background-check every few hours,
so its notifications come from the app. Turning it off unloads the job and deletes the file. install_app.py keeps it pointing at
the installed copy after each update.

`Agent` is the shared part (writing, loading and removing one LaunchAgent), also used by phone access (dealhunter/phone.py)."""
from __future__ import annotations

import os
import plistlib
import subprocess
from pathlib import Path

LABEL = "local.pcdealhunter.check"
PLIST = LABEL + ".plist"
EVERY = (0, 2, 4, 8, 12)                  # hours; 0 = off
INSTALL_FIRST = "Install the app first: ./build_app.sh --install"


def _run(cmd: list[str], timeout: float = 30) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "it didn't answer in time")
    except OSError as e:
        return subprocess.CompletedProcess(cmd, 127, "", e.strerror or str(e))


def last_line(r: subprocess.CompletedProcess) -> str:
    lines = (r.stderr or r.stdout or "").strip().splitlines()
    return lines[-1].strip().rstrip(".") if lines else f"exit code {r.returncode}"


def job(exe: str, hours: int) -> dict:
    return {"Label": LABEL, "ProgramArguments": [exe, "--background-check"], "StartInterval": hours * 3600, "RunAtLoad": False,
            "ProcessType": "Background", "LowPriorityIO": True}


def app_of(exe: str) -> Path | None:
    """The .app bundle that holds this program (…/Name.app/Contents/MacOS/Name), or None."""
    p = Path(exe)
    return p.parents[2] if len(p.parts) > 3 and p.parent.name == "MacOS" and p.parents[2].suffix == ".app" else None


def copy_problem(exe: str, frozen: bool, run=_run, needs: str = "Automatic checks need") -> str:
    """Why this copy of the app can't set up a LaunchAgent, or ''. Only the installed app can: a build in build.noindex/, a copy
    macOS runs from a temporary place (App Translocation) or one marked as downloaded would leave a job pointing at something
    that moves, or that macOS blocks."""
    app = app_of(exe) if frozen else None
    if not app or "/build.noindex/" in exe or "/AppTranslocation/" in exe:
        return f"{needs} the installed app. {INSTALL_FIRST}"
    if run(["xattr", "-p", "com.apple.quarantine", str(app)], 10).returncode == 0:
        return f"This copy of the app is marked as downloaded and can't run on its own. {INSTALL_FIRST}"
    return ""


class Agent:
    """One LaunchAgent in ~/Library/LaunchAgents: written, (re)loaded, unloaded and deleted."""
    label = LABEL
    what = "the automatic checks"         # for messages

    def __init__(self, home: Path | None = None, uid: int | None = None, run=_run):
        self.home, self.uid, self.run = home or Path.home(), os.getuid() if uid is None else uid, run

    @property
    def plist(self) -> Path:
        return self.home / "Library" / "LaunchAgents" / (self.label + ".plist")

    def is_on(self) -> bool:
        return self.plist.exists()

    def load(self, content: dict) -> str:
        """Write the job and (re)load it. Returns what went wrong, or ''."""
        try:
            self.plist.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.plist.with_suffix(".tmp")
            tmp.write_bytes(plistlib.dumps(content))
            os.replace(tmp, self.plist)
        except OSError as e:
            return f"Couldn't set up {self.what} ({e.strerror or e})."
        self.run(["launchctl", "bootout", f"gui/{self.uid}/{self.label}"])          # fails harmlessly if it wasn't loaded
        r = self.run(["launchctl", "bootstrap", f"gui/{self.uid}", str(self.plist)])
        if r.returncode != 0:
            r = self.run(["launchctl", "bootstrap", f"gui/{self.uid}", str(self.plist)])   # launchd can still be unloading the old one
        if r.returncode != 0:
            return f"macOS didn't start {self.what} ({last_line(r)})."
        return ""

    def turn_off(self) -> str:
        self.run(["launchctl", "bootout", f"gui/{self.uid}/{self.label}"])
        try:
            self.plist.unlink(missing_ok=True)
        except OSError as e:
            return f"Couldn't turn off {self.what} ({e.strerror or e})."
        return ""


class Schedule(Agent):
    def problem(self, exe: str, frozen: bool) -> str:
        """Why automatic checks can't be turned on from this copy of the app, or ''."""
        return copy_problem(exe, frozen, self.run, "Automatic checks need")

    def turn_on(self, exe: str, hours: int) -> str:
        if hours not in EVERY or not hours:
            return "Pick how often to check."
        return self.load(job(exe, hours))
