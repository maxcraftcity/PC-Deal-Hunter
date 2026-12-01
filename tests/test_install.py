"""./build_app.sh --install, with a fake Mac: nothing real is quit, moved or opened."""
import errno
import json
import plistlib
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import install_app
from install_app import APP, CHECK_PLIST, EXE, LSREGISTER, Failed

ROOT = Path(__file__).parents[1]


def make_app(path: Path, version: str, marker: str) -> Path:
    (path / "Contents" / "MacOS").mkdir(parents=True)
    (path / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "local.pcdealhunter", "CFBundleShortVersionString": version}))
    (path / EXE).write_text(marker)
    return path


def marker(app: Path) -> str:
    return (app / EXE).read_text()


class Mac:
    """Answers the commands install_app runs. Time only moves when the installer sleeps."""

    def __init__(self):
        self.t, self.calls, self.said, self.found, self.open = 0.0, [], [], [], set()
        self.quits_after, self.quit_at = 0.5, None      # None: the app never quits
        self.ditto_fails = self.never_starts = False
        self.osascript_err, self.bootstrap = "", []
        self.trash, self.finder_fails = None, False     # the fake Finder moves things here
        self.registered = []                            # what Launch Services lists under the app's bundle id

    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s
        if self.quit_at is not None and self.t >= self.quit_at:
            self.open.clear()

    def run(self, cmd, timeout=60):
        self.calls.append(cmd)

        def done(rc=0, out="", err=""):
            return subprocess.CompletedProcess(cmd, rc, out, err)
        name = cmd[0]
        if name == "mdfind":
            return done(out="\n".join(map(str, self.found)) + "\n")
        if name == "lsappinfo":
            return done(out='ASN:0x0-0x845845-"PC_Deal_Hunter":\n' if self.open else "")
        if name == "osascript" and 'tell application "Finder" to delete' in cmd[-1]:
            if self.finder_fails:
                return done(1, err="execution error: Not authorized to send Apple events to Finder. (-1743)\n")
            src = Path(json.loads(cmd[-1].split("POSIX file ", 1)[1].rsplit(" as alias", 1)[0]))
            self.trash.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(self.trash / f"{len(list(self.trash.iterdir()))}-{src.name}"))
            return done()
        if name == "osascript":
            if self.osascript_err:
                return done(1, err=self.osascript_err)
            if self.quits_after is not None and self.quit_at is None:
                self.quit_at = self.t + self.quits_after
            return done()
        if name == "ditto":
            if self.ditto_fails:
                return done(1, err="ditto: /Applications/.PC Deal Hunter.app.installing: Permission denied\n")
            shutil.copytree(cmd[1], cmd[2], symlinks=True)
            return done()
        if name == "open":
            if not self.never_starts:
                self.quit_at = None
                self.open.add(cmd[1])
            return done()
        if name == "ps":
            return done(out="".join(f"{p}/{EXE}\n" for p in self.open) + "/usr/libexec/something else\n")
        if name == LSREGISTER and cmd[1] == "-dump":
            return done(out="".join(f"--------\npath:                       {p} (0x3b{i:02x})\nidentifier:                 local.pcdealhunter\n"
                                    for i, p in enumerate(self.registered)) + "path:   /Applications/Safari.app (0x1)\nidentifier:   com.apple.Safari\n")
        if name == LSREGISTER and cmd[1] == "-u" and cmd[2] in self.registered:
            self.registered.remove(cmd[2])               # one listing at a time, like the real thing
            return done()
        if name == LSREGISTER and cmd[1] == "-f" and cmd[2] not in self.registered:
            self.registered.append(cmd[2])
            return done()
        if name == "launchctl" and cmd[1] == "bootstrap" and self.bootstrap:
            return done(self.bootstrap.pop(0), err="Bootstrap failed: 5: Input/output error\n")
        return done()                            # codesign, launchctl

    def ran(self, name):
        return [c for c in self.calls if c[0] == name]


@pytest.fixture
def mac(tmp_path):
    proj, apps, home = tmp_path / "proj", tmp_path / "Applications", tmp_path / "home"
    new = make_app(proj / "build.noindex" / APP, "3.0.0", "new")
    old = make_app(apps / APP, "2.0", "old")
    make_app(proj / "build.noindex" / "previous" / APP, "1.0", "older")       # the backup from last time
    m = Mac()
    m.trash = tmp_path / "Trash"
    m.found, m.open = [new, old, proj / "build" / APP], {str(old)}
    inst = install_app.Installer(proj, run=m.run, sleep=m.sleep, clock=m.clock, home=home, apps=apps, uid=501, say=m.said.append)
    inst.temp = ()                               # pytest's own folders are temporary ones
    return SimpleNamespace(m=m, inst=inst, new=new, old=old, proj=proj, apps=apps, home=home, tmp=tmp_path)


def no_force(m):
    assert not [c for c in m.calls if c[0] in ("kill", "pkill", "killall") or "kill" in " ".join(c)]


def test_update_quits_swaps_backs_up_and_opens(mac):
    msg = mac.inst.update(mac.new)
    assert msg == f"Installed PC Deal Hunter 3.0.0 at {mac.old} and opened it. The previous version is in {mac.proj / 'build.noindex' / 'previous'}."
    assert marker(mac.old) == "new" and marker(mac.proj / "build.noindex" / "previous" / APP) == "old"    # last time's backup replaced
    assert marker(mac.new) == "new"                                                          # the build itself is kept
    assert mac.m.ran("osascript") == [["osascript", "-e", 'tell application id "local.pcdealhunter" to quit']]
    assert mac.m.ran("open") == [["open", str(mac.old)]] and mac.m.open == {str(mac.old)}
    assert sorted(p.name for p in mac.apps.iterdir()) == [APP]                               # no half-copied leftovers
    no_force(mac.m)


def test_closed_app_is_not_asked_to_quit(mac):
    mac.m.open = set()
    mac.inst.update(mac.new)
    assert not mac.m.ran("osascript") and marker(mac.old) == "new" and mac.m.ran("open")


def test_slow_quit_is_waited_for(mac):
    mac.m.quits_after = 7
    mac.inst.update(mac.new)
    assert 7 <= mac.m.t < 40 and marker(mac.old) == "new"
    assert len(mac.m.ran("osascript")) == 3                                                  # asked again every 3 seconds


def test_app_that_wont_quit_is_left_alone(mac):
    mac.m.quits_after = None
    with pytest.raises(Failed, match=r"^PC Deal Hunter didn't quit within 10 seconds, so the old version was left in place\."):
        mac.inst.update(mac.new)
    assert 10 <= mac.m.t < 10.5
    assert marker(mac.old) == "old" and marker(mac.proj / "build.noindex" / "previous" / APP) == "older"
    assert not mac.m.ran("ditto") and not mac.m.ran("open")
    no_force(mac.m)


def test_terminal_not_allowed_to_quit_it(mac):
    mac.m.osascript_err = "0:43: execution error: Not authorized to send Apple events to PC Deal Hunter. (-1743)\n"
    with pytest.raises(Failed, match="didn't let this Terminal quit PC Deal Hunter, so the old version was left in place"):
        mac.inst.update(mac.new)
    assert marker(mac.old) == "old" and not mac.m.ran("ditto")


def test_failed_copy_leaves_old_app_and_backup(mac):
    mac.m.ditto_fails = True
    with pytest.raises(Failed) as e:
        mac.inst.update(mac.new)
    assert str(e.value) == f"Couldn't copy the new app into {mac.apps} (ditto: /Applications/.PC Deal Hunter.app.installing: Permission denied), so the old version was left in place."
    assert marker(mac.old) == "old" and marker(mac.proj / "build.noindex" / "previous" / APP) == "older"
    assert sorted(p.name for p in mac.apps.iterdir()) == [APP]


def test_failed_swap_puts_old_app_back(mac, monkeypatch):
    real = install_app.os.rename

    def deny(a, b, *k, **kw):                    # only the final swap fails; moving the old copy aside still works
        if str(a).endswith(".installing"):
            raise OSError(errno.EACCES, "Permission denied")
        return real(a, b, *k, **kw)
    monkeypatch.setattr(install_app.os, "rename", deny)
    with pytest.raises(Failed, match=r"^Couldn't put the new app in place \(Permission denied\), so the old version was put back\.$"):
        mac.inst.update(mac.new)
    assert marker(mac.old) == "old" and sorted(p.name for p in mac.apps.iterdir()) == [APP]


def test_new_version_that_wont_start_is_rolled_back(mac):
    mac.m.never_starts = True
    with pytest.raises(Failed, match=r"^The new version couldn't be opened \(it didn't start\), so the old version was put back\.$"):
        mac.inst.update(mac.new)
    assert marker(mac.old) == "old"
    assert mac.m.ran("open") == [["open", str(mac.old)]] * 2                                # the old one is reopened, since it was open


def test_missing_build(mac):
    shutil.rmtree(mac.new)
    with pytest.raises(Failed, match="There's no finished build at .*, so nothing was installed"):
        mac.inst.update(mac.new)
    assert marker(mac.old) == "old" and not mac.m.ran("osascript")


def test_where_it_installs(mac):
    other = make_app(mac.home / "Applications" / APP, "2.0", "user copy")
    trash = make_app(mac.home / ".Trash" / APP, "1.0", "trash")
    hidden = make_app(mac.home / ".cache" / "old" / APP, "1.0", "hidden")
    temp = make_app(mac.tmp / "tmp" / APP, "1.0", "temp")
    translocated = make_app(mac.tmp / "AppTranslocation" / "X" / "d" / APP, "1.0", "translocated")
    built = make_app(mac.proj / "build" / "x" / APP, "3.0.0", "build folder")
    mac.inst.temp = (str(mac.tmp / "tmp") + "/",)
    mac.m.found = [mac.new, trash, hidden, temp, translocated, other, mac.old, built, mac.tmp / "gone" / APP]
    assert mac.inst.find_installed() == mac.old                                              # /Applications first
    assert mac.inst.extra == [other]                                                         # removed later by tidy()
    mac.m.found = [mac.new, trash, hidden, temp, translocated, built]
    assert mac.inst.find_installed() == mac.apps / APP                                       # nothing installed: /Applications
    mac.m.found = [mac.new, other]
    assert mac.inst.find_installed() == other                                                # wherever it was put


def test_first_install(mac):
    shutil.rmtree(mac.old)
    mac.m.found, mac.m.open = [mac.new], set()
    assert mac.inst.update(mac.new) == f"Installed PC Deal Hunter 3.0.0 at {mac.apps / APP} and opened it."
    assert marker(mac.apps / APP) == "new" and marker(mac.proj / "build.noindex" / "previous" / APP) == "older"


def test_background_checks_follow_the_new_copy(mac):
    agents = mac.home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    plist = agents / CHECK_PLIST
    plist.write_bytes(plistlib.dumps({"Label": "local.pcdealhunter.check", "StartInterval": 7200,
                                      "ProgramArguments": [f"/opt/old-place/{APP}/{EXE}", "--background-check"]}))
    mac.inst.update(mac.new)
    job = plistlib.loads(plist.read_bytes())
    assert job["ProgramArguments"] == [str(mac.old / EXE), "--background-check"] and job["StartInterval"] == 7200
    assert mac.m.ran("launchctl") == [["launchctl", "bootout", "gui/501/local.pcdealhunter.check"],
                                      ["launchctl", "bootstrap", "gui/501", str(plist)]]
    assert mac.m.said == []


def test_background_check_restart_retries_then_warns(mac):
    agents = mac.home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (agents / CHECK_PLIST).write_bytes(plistlib.dumps({"Label": "local.pcdealhunter.check", "ProgramArguments": [str(mac.old / EXE)]}))
    mac.m.bootstrap = [5, 0]
    mac.inst.update(mac.new)
    assert len(mac.m.ran("launchctl")) == 3 and mac.m.said == []
    mac.m.calls.clear()
    mac.m.bootstrap = [5, 5, 5]
    assert mac.inst.update(mac.new).startswith("Installed PC Deal Hunter 3.0.0")             # installed anyway
    assert mac.m.said == ["The app was installed, but the automatic checks couldn't be restarted (Bootstrap failed: 5: "
                          "Input/output error). Turn them off and on again in Settings."]


def test_no_background_job_no_launchctl(mac):
    mac.inst.update(mac.new)
    assert not mac.m.ran("launchctl")


def test_version_file_and_build_script():
    assert re.fullmatch(r"\d+\.\d+\.\d+\n?", (ROOT / "VERSION").read_text())
    script = (ROOT / "build_app.sh").read_text()
    assert 'CFBundleShortVersionString -string "$VERSION"' in script and 'CFBundleVersion -string "$VERSION"' in script
    assert "-string 2.0" not in script and '--add-data "$PWD/VERSION:."' in script
    assert script.rstrip().endswith("exec .venv/bin/python install_app.py\nfi")


def test_build_script_refuses_unknown_options():
    r = subprocess.run(["bash", str(ROOT / "build_app.sh"), "--instal"], capture_output=True, text=True, timeout=20)
    assert r.returncode == 2 and r.stderr == 'Unknown option "--instal". Use ./build_app.sh, ./build_app.sh --install, or ./build_app.sh --tidy.\n'


# ---------------------------------------------------------------- only ever one app

def old_layout(proj):
    """Builds left by versions before 3.0.1, in dist/."""
    make_app(proj / "dist" / APP, "3.0.0", "old build")
    make_app(proj / "dist" / "previous" / APP, "2.0", "old backup")
    (proj / "dist" / "PC Deal Hunter").mkdir()
    (proj / "dist" / ".DS_Store").write_text("x")
    return proj / "dist"


def test_install_moves_every_other_copy_to_the_trash(mac):
    other = make_app(mac.home / "Applications" / APP, "2.0", "user copy")
    dist = old_layout(mac.proj)
    mac.m.found = [mac.new, mac.old, other, dist / APP, dist / "previous" / APP]
    mac.inst.update(mac.new)
    assert marker(mac.old) == "new" and not other.exists() and not dist.exists()
    assert sorted(marker(p) for p in mac.m.trash.iterdir() if p.suffix == ".app") == ["old backup", "old build", "user copy"]
    assert mac.m.said == [f"Moved 4 old copies of the app to the Trash: {other}; {dist / APP}; {dist / 'previous' / APP}; {dist / 'PC Deal Hunter'}."]
    assert [LSREGISTER, "-u", str(mac.new)] in mac.m.calls                                   # the build itself is forgotten by Open With
    assert marker(mac.new) == "new"                                                          # but kept, inside build.noindex
    no_force(mac.m)


def test_the_newest_copy_is_the_one_kept(mac):
    newer = make_app(mac.home / "Applications" / APP, "3.0.0", "user copy")
    mac.m.found = [mac.old, newer]
    assert mac.inst.find_installed() == newer and mac.inst.extra == [mac.old]


def test_trash_without_finder_uses_the_trash_folder(mac):
    other = make_app(mac.home / "Applications" / APP, "2.0", "user copy")
    make_app(mac.home / ".Trash" / APP, "1.0", "already in the trash")
    mac.m.found, mac.m.finder_fails = [mac.old, other], True
    mac.inst.update(mac.new)
    assert not other.exists() and marker(mac.home / ".Trash" / "PC Deal Hunter 2.app") == "user copy"


def test_copies_that_cant_be_moved_are_named(mac, monkeypatch):
    other = make_app(mac.home / "Applications" / APP, "2.0", "user copy")
    mac.m.found, mac.m.finder_fails = [mac.old, other], True

    def stuck(*a, **k):
        raise OSError(errno.EPERM, "Operation not permitted")
    monkeypatch.setattr(install_app.Installer, "install", lambda self, new, target: None)
    monkeypatch.setattr(install_app.shutil, "move", stuck)
    mac.inst.update(mac.new)
    assert other.exists() and mac.m.said == [f"Couldn't move these to the Trash, so please delete them yourself: {other}."]


def test_tidy_only(mac):
    other = make_app(mac.home / "Applications" / APP, "2.0", "user copy")
    old_layout(mac.proj)
    mac.m.found, mac.m.open = [mac.old, other], {str(other)}               # the copy being removed is the open one
    msg = mac.inst.tidy_only()
    assert msg.startswith("Moved 4 old copies of the app to the Trash") and not other.exists()
    assert mac.m.ran("osascript")[0] == ["osascript", "-e", 'tell application id "local.pcdealhunter" to quit']
    assert mac.m.ran("open") == [["open", str(mac.old)]] and marker(mac.old) == "old"     # nothing new installed
    mac.m.calls.clear()
    mac.m.found = [mac.old]
    assert mac.inst.tidy_only() == f"There's only one copy, at {mac.old}. Nothing to tidy."
    assert not mac.m.ran("osascript") and not mac.m.ran("open")


def test_tidy_never_removes_the_only_copy(mac):
    shutil.rmtree(mac.old)
    dist = old_layout(mac.proj)
    mac.m.found = [dist / APP]
    with pytest.raises(Failed, match="There's no installed copy yet, so nothing was removed"):
        mac.inst.tidy_only()
    assert (dist / APP).exists() and not mac.m.trash.exists()


def test_builds_go_where_spotlight_doesnt_look():
    script = (ROOT / "build_app.sh").read_text()
    assert "--distpath build.noindex --workpath build.noindex/work" in script and '"dist/' not in script
    assert 'exec "$PY" install_app.py --tidy' in script
    assert "build.noindex/" in (ROOT / ".gitignore").read_text()


def test_macos_only_knows_the_installed_copy(mac):
    """Several copies under one bundle id made a click on Allow (notifications) go to a backup and fail."""
    target = str(mac.old)
    stale = "/opt/test-project/build.noindex/previous/PC Deal Hunter.app"     # the project folder was renamed since
    mac.m.registered = [target, str(mac.proj / "build.noindex" / "previous" / APP), str(mac.proj / "build.noindex" / "previous" / APP), stale, stale]
    mac.inst.update(mac.new)
    assert mac.m.registered == [target]
    calls = mac.m.ran(LSREGISTER)
    assert calls.index([LSREGISTER, "-u", target]) < calls.index([LSREGISTER, "-f", target])   # the old copy is forgotten before it moves
    mac.m.registered += [stale]
    mac.inst.tidy_only()
    assert mac.m.registered == [target]


def test_phone_access_follows_the_new_copy(mac):
    agents = mac.home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    plist = agents / install_app.SERVE_PLIST
    plist.write_bytes(plistlib.dumps({"Label": "local.pcdealhunter.serve", "KeepAlive": True, "RunAtLoad": True,
                                      "ProgramArguments": [f"/opt/old-place/{APP}/{EXE}", "--serve"]}))
    mac.inst.update(mac.new)
    job = plistlib.loads(plist.read_bytes())
    assert job["ProgramArguments"] == [str(mac.old / EXE), "--serve"] and job["KeepAlive"] is True
    assert mac.m.ran("launchctl") == [["launchctl", "bootout", "gui/501/local.pcdealhunter.serve"],
                                      ["launchctl", "bootstrap", "gui/501", str(plist)]]
    assert mac.m.said == []


def test_both_jobs_reload_and_each_warns_on_its_own(mac):
    agents = mac.home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    for name, label in ((CHECK_PLIST, "local.pcdealhunter.check"), (install_app.SERVE_PLIST, "local.pcdealhunter.serve")):
        (agents / name).write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": [str(mac.old / EXE)]}))
    mac.m.bootstrap = [5, 5, 5, 5, 5, 5]
    assert mac.inst.update(mac.new).startswith("Installed PC Deal Hunter 3.0.0")
    said = "\n".join(mac.m.said)
    assert "the automatic checks couldn't be restarted" in said and "phone access couldn't be restarted" in said
    assert "Turn them off and on again" in said and "Turn it off and on again" in said


def test_background_jobs_arent_taken_for_the_window(tmp_path):
    target = tmp_path / APP

    def ps(lines):
        return lambda cmd, timeout=60: subprocess.CompletedProcess(cmd, 0, "".join(f"{target / EXE}{x}\n" for x in lines), "")
    assert not install_app.Installer(tmp_path, run=ps([" --serve", " --background-check"])).started(target)
    assert install_app.Installer(tmp_path, run=ps([" --serve", ""])).started(target)
