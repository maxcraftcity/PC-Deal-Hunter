"""Puts a fresh build in place of the installed PC Deal Hunter and opens it. `./build_app.sh --install` runs this.

Every step either finishes or leaves the old app where it was, and a failure prints one plain sentence.
The running app is asked to quit and given 10 seconds. It is never force-killed.
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

BUNDLE_ID = "local.pcdealhunter"
APP = "PC Deal Hunter.app"
EXE = "Contents/MacOS/PC Deal Hunter"
CHECK_PLIST = "local.pcdealhunter.check.plist"     # written by Settings > Check automatically
SERVE_PLIST = "local.pcdealhunter.serve.plist"     # written by Settings > iPhone (phone access)
JOBS = ((CHECK_PLIST, "the automatic checks", "them"), (SERVE_PLIST, "phone access", "it"))
BACKGROUND = ("--background-check", "--serve")     # the app's own program, run by those jobs without a window
OUT = "build.noindex"     # builds and the backup live here. Spotlight and Launchpad skip folders ending in .noindex, so they never show as extra apps
OLD_OUT = "dist"          # where builds went before 3.0.1; anything left there is moved to the Trash
LSREGISTER = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
QUIT_WAIT = 10                                     # seconds the app gets to quit
START_WAIT = 20                                    # seconds the new copy gets to start


class Failed(Exception):
    """What went wrong, as one sentence for the person running the script."""


def why(r: subprocess.CompletedProcess) -> str:
    lines = (r.stderr or r.stdout or "").strip().splitlines()
    return lines[-1].strip().rstrip(".") if lines else f"exit code {r.returncode}"


def _run(cmd: list[str], timeout: float = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=max(timeout, 1), check=False)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "it didn't answer in time")
    except OSError as e:
        return subprocess.CompletedProcess(cmd, 127, "", e.strerror or str(e))


def version_of(app: Path) -> str:
    try:
        with open(app / "Contents" / "Info.plist", "rb") as fh:
            return str(plistlib.load(fh)["CFBundleShortVersionString"])
    except (OSError, KeyError, ValueError, plistlib.InvalidFileException):
        raise Failed(f"There's no finished build at {app}, so nothing was installed.") from None


def _version_key(app: Path) -> tuple:
    try:
        return tuple(int(x) for x in version_of(app).split(".") if x.isdigit())
    except Failed:
        return ()


def _inside(p: Path, folder: Path) -> bool:
    try:
        p.resolve().relative_to(folder.resolve())
        return True
    except ValueError:
        return False


class Installer:
    temp = ("/private/tmp/", "/tmp/", "/private/var/folders/", "/var/folders/")     # copies in here aren't installs

    def __init__(self, project: Path, run=_run, sleep=time.sleep, clock=time.monotonic, home: Path | None = None,
                 apps: Path = Path("/Applications"), uid: int | None = None, say=print):
        self.project, self.run, self.sleep, self.clock, self.say = project, run, sleep, clock, say
        self.home, self.apps = home or Path.home(), apps
        self.uid = os.getuid() if uid is None else uid
        self.backups = project / OUT / "previous"
        self.extra: list[Path] = []              # other installed copies, removed by tidy()

    # ------------------------------------------------------------ where it goes

    def _skip(self, p: Path) -> bool:
        """Copies that aren't the installed app: builds, backups, the Trash, disk images, temporary and hidden folders."""
        if any(_inside(p, self.project / d) for d in (OUT, OLD_OUT, "build")):
            return True
        s = str(p)
        if "/AppTranslocation/" in s or s.startswith(("/Volumes/",) + tuple(self.temp)):
            return True
        return any(part.startswith(".") for part in p.parts[1:-1])      # also catches ~/.Trash

    def find_installed(self) -> Path:
        r = self.run(["mdfind", f"kMDItemCFBundleIdentifier == '{BUNDLE_ID}'"], 30)
        found = []
        for line in (r.stdout or "").splitlines() if r.returncode == 0 else []:
            p = Path(line.strip())
            if line.strip() and p.suffix == ".app" and p.is_dir() and not self._skip(p) and p not in found:
                found.append(p)
        if not found:
            self.extra = []
            return self.apps / APP
        rank = {self.apps.resolve(): 0, (self.home / "Applications").resolve(): 1}
        newest = max(map(_version_key, found))
        # The newest copy is the one kept; among equally new ones, /Applications, then ~/Applications.
        found.sort(key=lambda p: (_version_key(p) != newest, rank.get(p.parent.resolve(), 2)))
        self.extra = found[1:]
        return found[0]

    # ------------------------------------------------------------ quitting

    def running(self) -> bool:
        """The app is open (any copy). Asking Launch Services doesn't send the app anything."""
        r = self.run(["lsappinfo", "find", f"bundleid={BUNDLE_ID}"], 10)
        return "ASN:" in (r.stdout or "")

    def quit_app(self) -> bool:
        """Asks the open app to quit and waits up to QUIT_WAIT seconds. True if it was open."""
        if not self.running():
            return False
        end, ask_at = self.clock() + QUIT_WAIT, 0.0
        while True:
            now = self.clock()
            if now >= ask_at:                    # asked again every few seconds, in case two copies are open
                r = self.run(["osascript", "-e", f'tell application id "{BUNDLE_ID}" to quit'], min(5, max(end - now, 1)))
                if r.returncode and "-1743" in (r.stderr or ""):
                    raise Failed("macOS didn't let this Terminal quit PC Deal Hunter, so the old version was left in place. "
                                 "Quit the app yourself and run the command again.")
                ask_at = now + 3
            self.sleep(0.25)
            if not self.running():
                return True
            if self.clock() >= end:
                raise Failed(f"PC Deal Hunter didn't quit within {QUIT_WAIT} seconds, so the old version was left in place. "
                             "Cancel any search, quit the app yourself, and run the command again.")

    # ------------------------------------------------------------ swapping

    def install(self, new: Path, target: Path) -> Path | None:
        """Copies the new app in next to the old one, then swaps them. Returns where the old copy went."""
        r = self.run(["codesign", "--verify", "--deep", "--strict", str(new)], 120)
        if r.returncode:
            raise Failed(f"The new build isn't signed properly ({why(r)}), so nothing was installed.")
        stage = target.with_name(f".{target.name}.installing")     # same folder, so the swap is a quick rename
        shutil.rmtree(stage, ignore_errors=True)
        r = self.run(["ditto", str(new), str(stage)], 600)
        if r.returncode or not (stage / EXE).exists():
            shutil.rmtree(stage, ignore_errors=True)
            raise Failed(f"Couldn't copy the new app into {target.parent} ({why(r)}), so the old version was left in place.")
        old = None
        if target.exists():
            old = self.backups / target.name
            try:
                shutil.rmtree(self.backups, ignore_errors=True)       # replaces the backup from last time
                self.backups.mkdir(parents=True, exist_ok=True)
                self.run([LSREGISTER, "-u", str(target)], 30)    # forget the old copy while it's still where macOS knows it
                shutil.move(str(target), str(old))
            except OSError as e:
                shutil.rmtree(stage, ignore_errors=True)
                if not target.exists() and old.exists():
                    shutil.move(str(old), str(target))
                raise Failed(f"Couldn't move the old app out of the way ({e.strerror or e}), so it was left in place.") from None
        try:
            os.rename(stage, target)
        except OSError as e:
            shutil.rmtree(stage, ignore_errors=True)
            if old:
                shutil.move(str(old), str(target))
            raise Failed(f"Couldn't put the new app in place ({e.strerror or e}), so the old version was put back.") from None
        self.run([LSREGISTER, "-f", str(target)], 30)
        return old

    def put_back(self, target: Path, old: Path | None) -> None:
        if old and old.exists():
            shutil.rmtree(target, ignore_errors=True)
            shutil.move(str(old), str(target))

    # ------------------------------------------------------------ starting

    def started(self, target: Path) -> bool:
        """The window app at this exact path is running (not a background check or the phone server)."""
        exe = str(target / EXE)
        r = self.run(["ps", "-axo", "command="], 10)
        return any(line.strip().startswith(exe) and not any(a in line for a in BACKGROUND) for line in (r.stdout or "").splitlines())

    def open_app(self, target: Path, old: Path | None, was_open: bool) -> None:
        r = self.run(["open", str(target)], 30)
        end = self.clock() + START_WAIT
        while not r.returncode and not self.started(target) and self.clock() < end:
            self.sleep(0.5)
        if not r.returncode and self.started(target):
            self.sleep(2)                        # still there a moment later, so it didn't crash on launch
            if self.started(target):
                return
        problem = why(r) if r.returncode else "it didn't start"
        if not old:
            raise Failed(f"The new version was installed at {target}, but it couldn't be opened ({problem}).")
        self.put_back(target, old)
        if was_open:
            self.run(["open", str(target)], 30)
        raise Failed(f"The new version couldn't be opened ({problem}), so the old version was put back.")

    # ------------------------------------------------------------ only one copy

    def trash(self, p: Path) -> bool:
        """Moves p to the Trash, where it can be put back from. True if it's gone from where it was."""
        r = self.run(["osascript", "-e", f'tell application "Finder" to delete (POSIX file {json.dumps(str(p))} as alias)'], 60)
        if r.returncode == 0 and not p.exists():
            return True
        try:                                     # Finder said no (or isn't allowed): move it into the Trash folder directly
            trash = self.home / ".Trash"
            trash.mkdir(exist_ok=True)
            dest, n = trash / p.name, 2
            while dest.exists():
                dest, n = trash / f"{p.stem} {n}{p.suffix}", n + 1
            shutil.move(str(p), str(dest))
            return True
        except OSError:
            return False

    def tidy(self, keep: Path) -> list[str]:
        """Leaves one app: other installed copies and builds left in the old dist/ folder go to the Trash. Returns what to tell the person running it."""
        old = self.project / OLD_OUT
        leftovers = [old / APP, old / "previous" / APP, old / APP[:-4]]
        gone, stuck = [], []
        for p in [*self.extra, *leftovers]:
            if p.exists() and p.resolve() != keep.resolve():
                (gone if self.trash(p) else stuck).append(p)
        for d in (old / "previous", old):        # remove the old folder once it's empty
            try:
                (d / ".DS_Store").unlink(missing_ok=True)
                d.rmdir()
            except OSError:
                pass
        for p in (self.project / OUT / APP, self.backups / APP, *gone):
            self.run([LSREGISTER, "-u", str(p)], 30)      # so builds, backups and trashed copies don't show in "Open With"
        self.forget_others(keep)
        self.extra = []
        said = []
        if gone:
            said.append(f"Moved {len(gone)} old {'copy' if len(gone) == 1 else 'copies'} of the app to the Trash: " + "; ".join(map(str, gone)) + ".")
        if stuck:
            said.append("Couldn't move these to the Trash, so please delete them yourself: " + "; ".join(map(str, stuck)) + ".")
        return said

    def registered(self) -> list[str]:
        """Every place macOS (Launch Services) has this app's bundle id registered. A place can be listed more than once."""
        r = self.run([LSREGISTER, "-dump"], 120)
        out, path = [], ""
        for line in (r.stdout or "").splitlines():
            if line.startswith("path:"):
                path = re.sub(r"\s+\(0x[0-9a-f]+\)$", "", line[5:].strip())
            elif path and re.fullmatch(r"identifier:\s+" + re.escape(BUNDLE_ID), line.strip()):
                out.append(path)
        return out

    def forget_others(self, keep: Path) -> None:
        """Leaves macOS knowing only the installed copy. Backups, builds and copies under an old folder name otherwise stay
        registered under the same bundle id, and macOS may pick one of them for notifications: a click on Allow can go to a
        backup and fail."""
        for _ in range(3):                       # macOS can list a copy twice, and forgets one listing at a time
            others = [p for p in self.registered() if Path(p) != keep]
            if not others:
                break
            for p in dict.fromkeys(others):
                self.run([LSREGISTER, "-u", p], 30)
        self.run([LSREGISTER, "-f", str(keep)], 30)

    def tidy_only(self) -> str:
        """./build_app.sh --tidy: the cleanup without a new build."""
        target = self.find_installed()
        if not target.exists():
            raise Failed("There's no installed copy yet, so nothing was removed. Run ./build_app.sh --install first.")
        was_open = self.running() and bool(self.extra) and self.quit_app()   # a copy being removed might be the open one
        said = self.tidy(target)
        if was_open:
            self.run(["open", str(target)], 30)
        return " ".join(said) or f"There's only one copy, at {target}. Nothing to tidy."

    # ------------------------------------------------------------ background checks

    def reload_checks(self, target: Path) -> str:
        """Points each background job that's turned on (automatic checks, phone access) at this copy and reloads it.
        Returns the warnings, one per line, or ''."""
        return "\n".join(w for w in (self.reload_job(target, *j) for j in JOBS) if w)

    def reload_job(self, target: Path, name: str, what: str, them: str) -> str:
        plist = self.home / "Library" / "LaunchAgents" / name
        if not plist.exists():
            return ""
        try:
            job = plistlib.loads(plist.read_bytes())
            args, exe = list(job.get("ProgramArguments") or []), str(target / EXE)
            if args and args[0] != exe and args[0].endswith("/" + EXE):
                job["ProgramArguments"] = [exe] + args[1:]
                tmp = plist.with_suffix(".tmp")
                tmp.write_bytes(plistlib.dumps(job))
                os.replace(tmp, plist)
            label = str(job.get("Label") or plist.stem)
        except (OSError, ValueError, AttributeError, plistlib.InvalidFileException) as e:
            return f"The app was installed, but {what} couldn't be updated ({e}). Turn {them} off and on again in Settings."
        self.run(["launchctl", "bootout", f"gui/{self.uid}/{label}"], 30)     # fails harmlessly if it wasn't loaded
        for _ in range(3):
            r = self.run(["launchctl", "bootstrap", f"gui/{self.uid}", str(plist)], 30)
            if r.returncode == 0:
                return ""
            self.sleep(1)                       # launchd can still be unloading the old job
        return f"The app was installed, but {what} couldn't be restarted ({why(r)}). Turn {them} off and on again in Settings."

    # ------------------------------------------------------------ all of it

    def update(self, new: Path) -> str:
        version = version_of(new)
        target = self.find_installed()
        was_open = self.quit_app()
        old = self.install(new, target)
        tidied = self.tidy(target)
        warning = self.reload_checks(target)
        self.open_app(target, old, was_open)
        for line in tidied + ([warning] if warning else []):
            self.say(line)
        kept = f" The previous version is in {old.parent}." if old else ""
        return f"Installed PC Deal Hunter {version} at {target} and opened it.{kept}"


def main() -> int:
    project = Path(__file__).resolve().parent
    try:
        inst = Installer(project)
        print(inst.tidy_only() if "--tidy" in sys.argv[1:] else inst.update(project / OUT / APP))
        return 0
    except Failed as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
