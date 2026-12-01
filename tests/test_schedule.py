"""Settings > Check automatically (Phase 6): the LaunchAgent's content, loading it, and refusing copies that aren't installed."""
import plistlib
import subprocess

import pytest

import install_app
from dealhunter import schedule
from dealhunter.schedule import Schedule

EXE = "/Applications/PC Deal Hunter.app/Contents/MacOS/PC Deal Hunter"


class Mac:
    """A fake for launchctl and xattr."""

    def __init__(self, quarantined=False, bootstrap=(0,)):
        self.calls, self.quarantined, self.bootstrap = [], quarantined, list(bootstrap)

    def __call__(self, cmd, timeout=30):
        self.calls.append(cmd)
        if cmd[0] == "xattr":
            return subprocess.CompletedProcess(cmd, 0 if self.quarantined else 1, "", "")
        if cmd[:2] == ["launchctl", "bootstrap"]:
            code = self.bootstrap.pop(0) if self.bootstrap else 0
            return subprocess.CompletedProcess(cmd, code, "", "Bootstrap failed: 5: Input/output error\n" if code else "")
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def mac():
    return Mac()


def sched(tmp_path, mac):
    return Schedule(home=tmp_path, uid=501, run=mac)


def test_the_job_runs_the_apps_own_program():
    assert schedule.job(EXE, 4) == {"Label": "local.pcdealhunter.check", "ProgramArguments": [EXE, "--background-check"],
                                   "StartInterval": 14400, "RunAtLoad": False, "ProcessType": "Background", "LowPriorityIO": True}
    assert schedule.PLIST == install_app.CHECK_PLIST                                # the installer keeps the same job pointed at new copies


def test_turning_on_and_off(tmp_path, mac):
    s = sched(tmp_path, mac)
    assert s.turn_on(EXE, 2) == "" and s.is_on()
    assert plistlib.loads(s.plist.read_bytes()) == schedule.job(EXE, 2)
    assert s.plist == tmp_path / "Library" / "LaunchAgents" / "local.pcdealhunter.check.plist"
    assert mac.calls == [["launchctl", "bootout", "gui/501/local.pcdealhunter.check"], ["launchctl", "bootstrap", "gui/501", str(s.plist)]]
    mac.calls.clear()
    assert s.turn_on(EXE, 8) == "" and plistlib.loads(s.plist.read_bytes())["StartInterval"] == 28800       # changing it reloads it
    mac.calls.clear()
    assert s.turn_off() == "" and not s.is_on() and mac.calls == [["launchctl", "bootout", "gui/501/local.pcdealhunter.check"]]
    assert s.turn_off() == ""                                                       # already off: fine
    assert "how often" in s.turn_on(EXE, 0) and "how often" in s.turn_on(EXE, 3) and not s.is_on()


def test_launchctl_trouble(tmp_path):
    s = sched(tmp_path, Mac(bootstrap=[5, 0]))
    assert s.turn_on(EXE, 2) == ""                                                  # retried once: launchd can still be unloading
    s = sched(tmp_path, Mac(bootstrap=[5, 5]))
    assert s.turn_on(EXE, 2) == "macOS didn't start the automatic checks (Bootstrap failed: 5: Input/output error)."


@pytest.mark.parametrize("exe,frozen,quarantined,ok", [
    (EXE, True, False, True),
    (EXE, False, False, False),                                                     # run from the source folder, not the app
    ("/opt/pc-deal-hunter/build.noindex/PC Deal Hunter.app/Contents/MacOS/PC Deal Hunter", True, False, False),
    ("/private/var/folders/x/AppTranslocation/ABC/d/PC Deal Hunter.app/Contents/MacOS/PC Deal Hunter", True, False, False),
    (EXE, True, True, False),                                                       # marked as downloaded
    ("/usr/local/bin/python3", True, False, False),
])
def test_only_the_installed_app_can_turn_checks_on(tmp_path, exe, frozen, quarantined, ok):
    why = sched(tmp_path, Mac(quarantined=quarantined)).problem(exe, frozen)
    assert (why == "") == ok and (ok or why.endswith("Install the app first: ./build_app.sh --install"))
