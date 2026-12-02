"""Installs a downloaded update after the app has exited, and undoes it if the new version does not start.

Built as its own small EXE (``SensorzUpdateHelper.exe``, standard library only) and
bundled with both apps. The running app copies it into its update folder, writes
a plan (see ``app_update.Updater.prepare_install``) and starts it, then exits. The
helper never runs from the folder it updates, so the files it replaces are free.

Steps: wait for the app (and every other copy of the same EXE) to exit; check the
package again against the signed SHA-256 and hold it open so it cannot change; for
a portable EXE copy it beside the old one and swap it in atomically, keeping the
old EXE as ``.previous``; for an installed copy run the signed Inno Setup installer
silently in the same scope (Windows asks for permission only when the
installation needs it); start the new version once with ``--update-selftest``, and,
when the user chose "Restart and update", start it normally and wait for its window.
Any failure puts the previous version back (the ``.previous`` EXE, or the previous
version's own signed installer) together with the settings backed up beforehand,
writes the outcome for the app to show once, and never retries by itself.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path

SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
WAIT_OBJECT_0 = 0
GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x1
OPEN_EXISTING = 3
INVALID_HANDLE = wintypes.HANDLE(-1).value
ERROR_CANCELLED = 1223
ERROR_ALREADY_EXISTS = 183
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
SEE_MASK_NOCLOSEPROCESS = 0x00000040
SEE_MASK_NOASYNC = 0x00000100
SEE_MASK_FLAG_NO_UI = 0x00000400

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.K32EnumProcesses.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", wintypes.LPVOID), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
    ]


shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]


class StepFailed(Exception):
    """A step failed; the message is shown to the user (short)."""


class Deferred(StepFailed):
    """Nothing was changed and the cause is temporary (file in use, app still open, disk full): try again later."""


class Declined(Exception):
    """Windows permission (UAC) was not given."""


# ---------------------------------------------------------------------------
# Small Win32 helpers
# ---------------------------------------------------------------------------
def wait_pid(pid: int, timeout_s: float) -> bool:
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
    if not handle:
        return True  # already gone
    try:
        return kernel32.WaitForSingleObject(handle, int(timeout_s * 1000)) == WAIT_OBJECT_0
    finally:
        kernel32.CloseHandle(handle)


def process_image(pid: int) -> str:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def pids_running(image: Path) -> list[int]:
    """Processes started from exactly this EXE (both halves of a one-file app count)."""
    wanted = os.path.normcase(str(image))
    count = 4096
    while True:
        arr = (wintypes.DWORD * count)()
        used = wintypes.DWORD()
        if not kernel32.K32EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(used)):
            return []
        n = used.value // ctypes.sizeof(wintypes.DWORD)
        if n < count:
            break
        count *= 2
    me = os.getpid()
    return [pid for pid in arr[:n] if pid and pid != me and os.path.normcase(process_image(pid)) == wanted]


def shell_run(path: str, params: str, *, verb: str = "open", timeout_s: float = 3600) -> int:
    """Run through ShellExecuteEx (so Windows shows its normal permission prompt when needed) and wait."""
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI
    info.lpVerb = verb
    info.lpFile = path
    info.lpParameters = params
    info.lpDirectory = str(Path(path).parent)
    info.nShow = 0
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        if error == ERROR_CANCELLED:
            raise Declined()
        raise StepFailed(f"Windows could not start {Path(path).name} (error {error})")
    if not info.hProcess:
        return 0
    try:
        if kernel32.WaitForSingleObject(info.hProcess, int(timeout_s * 1000)) != WAIT_OBJECT_0:
            raise StepFailed(f"{Path(path).name} did not finish in time")
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        kernel32.CloseHandle(info.hProcess)


def hold_read_only(path: Path):
    """Open `path` so nobody can change or replace it while it is in use; returns the handle."""
    handle = kernel32.CreateFileW(str(path), GENERIC_READ, FILE_SHARE_READ, None, OPEN_EXISTING, 0, None)
    if not handle or handle == INVALID_HANDLE:
        raise StepFailed(f"{path.name} cannot be opened (error {ctypes.get_last_error()})")
    return handle


def folder_writable(folder: Path) -> bool:
    probe = folder / f".sensorz_update_probe_{os.getpid()}"
    try:
        with open(probe, "wb"):
            pass
        probe.unlink()
        return True
    except OSError:
        return False


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def detached(args: list[str], cwd: Path) -> subprocess.Popen:
    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        return subprocess.Popen(args, cwd=str(cwd), creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, close_fds=True)
    except OSError:
        return subprocess.Popen(args, cwd=str(cwd), creationflags=flags, close_fds=True)


# ---------------------------------------------------------------------------
# The update
# ---------------------------------------------------------------------------
class Run:
    def __init__(self, plan_path: Path):
        self.plan_path = plan_path
        self.plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.work = Path(self.plan["work_dir"])
        self.target = Path(self.plan["target_exe"])
        self.package = Path(self.plan["package"])
        self.log_path = Path(self.plan["log_path"])
        self.new_proc: subprocess.Popen | None = None

    def log(self, text: str) -> None:
        stamp = datetime.now().isoformat(timespec="seconds")
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(f"{stamp} [{self.plan['product']} {self.plan['from_version']}->{self.plan['to_version']}] {text}\n")
        except OSError:
            pass

    def outcome(self, result: str, message: str = "") -> None:
        data = {
            "result": result, "from": self.plan["from_version"], "to": self.plan["to_version"], "message": message,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        path = Path(self.plan["outcome_path"])
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        self.log(f"outcome: {result} {message}".rstrip())

    # ----------------------------------------------------------------- steps
    def wait_for_app(self) -> None:
        pid = int(self.plan.get("app_pid") or 0)
        if pid and not wait_pid(pid, float(self.plan.get("wait_exit_s", 900))):
            raise Deferred("the app did not close")
        deadline = time.monotonic() + 120
        while pids_running(self.target):
            if time.monotonic() > deadline:
                raise Deferred("another copy of the app is still open")
            time.sleep(1.0)

    def check_package(self):
        handle = hold_read_only(self.package)
        if self.package.stat().st_size != int(self.plan["size"]) or sha256(self.package) != self.plan["sha256"]:
            kernel32.CloseHandle(handle)
            raise StepFailed("the downloaded update does not match its signed checksum")
        return handle

    def backup_restore(self) -> None:
        for item in self.plan.get("backups") or []:
            try:
                shutil.copy2(item["copy"], item["source"])
            except OSError as exc:
                self.log(f"could not restore {item.get('source')}: {exc}")

    # Portable --------------------------------------------------------------
    def file_op(self, op: str) -> None:
        """Run a file step here, or once more with Windows permission when the folder needs it."""
        try:
            getattr(self, f"_{op}")()
            return
        except PermissionError as exc:
            # A file another program holds open also gives "access denied"; permission is asked only
            # when the folder itself cannot be changed.
            if getattr(exc, "winerror", None) == 32 or folder_writable(self.target.parent):
                raise Deferred(f"{self.target.name} is in use by another program") from exc
            self.log(f"{op}: no write access ({exc}); asking Windows for permission")
        result = self.work / f"fileop-{op}.json"
        result.unlink(missing_ok=True)
        helper = Path(sys.executable)
        params = subprocess.list2cmdline(["--plan", str(self.plan_path), "--file-op", op])
        code = shell_run(str(helper), params, verb="runas", timeout_s=600)
        data = json.loads(result.read_text(encoding="utf-8")) if result.exists() else {}
        if code != 0 or not data.get("ok"):
            raise StepFailed(data.get("error") or f"the elevated {op} did not complete")

    def _swap(self) -> None:
        new = self.target.with_name(self.target.name + ".new")
        previous = self.target.with_name(self.target.name + ".previous")
        free = shutil.disk_usage(self.target.parent).free
        if free < 2 * int(self.plan["size"]) + 50 * 1024 * 1024:
            raise Deferred(f"not enough free space beside {self.target.name}")
        replaced = False
        try:
            shutil.copyfile(self.package, new)
            if sha256(new) != self.plan["sha256"]:
                raise StepFailed("the copied update does not match its checksum")
            shutil.copy2(self.target, previous)
            os.replace(new, self.target)  # atomic: the EXE is never missing
            replaced = True
        except OSError as exc:
            if isinstance(exc, PermissionError):
                raise
            raise StepFailed(f"{self.target.name} could not be replaced ({exc.strerror or exc})") from exc
        finally:
            new.unlink(missing_ok=True)
            if not replaced:
                previous.unlink(missing_ok=True)

    def _restore(self) -> None:
        previous = self.target.with_name(self.target.name + ".previous")
        if previous.exists():
            os.replace(previous, self.target)

    # Installed -------------------------------------------------------------
    def run_installer(self, package: Path, expected_sha: str, label: str) -> None:
        handle = hold_read_only(package)
        try:
            if sha256(package) != expected_sha:
                raise StepFailed(f"the {label} installer does not match its signed checksum")
            scope = "/ALLUSERS" if self.plan.get("scope") == "allusers" else "/CURRENTUSER"
            log = self.work / f"setup-{label}.log"
            params = subprocess.list2cmdline(
                ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOCLOSEAPPLICATIONS", "/SP-", scope, f"/LOG={log}"]
            )
            self.log(f"running the {label} installer {package.name} {scope}")
            code = shell_run(str(package), params, timeout_s=1800)
        finally:
            kernel32.CloseHandle(handle)
        if code != 0:
            raise StepFailed(f"the installer stopped with code {code}")

    # New version -----------------------------------------------------------
    def selftest(self) -> None:
        out = self.work / "selftest.json"
        out.unlink(missing_ok=True)
        try:
            done = subprocess.run(
                [str(self.target), "--update-selftest", str(out)],
                cwd=str(self.target.parent), timeout=float(self.plan.get("selftest_timeout_s", 240)),
                creationflags=CREATE_NO_WINDOW, capture_output=True,
            )
        except subprocess.TimeoutExpired as exc:
            raise StepFailed("the new version did not start in time") from exc
        except OSError as exc:
            raise StepFailed(f"the new version could not be started ({exc})") from exc
        data = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
        if done.returncode != 0 or data.get("version") != self.plan["to_version"] or data.get("product") != self.plan["product"]:
            raise StepFailed(f"the new version failed its start check (exit code {done.returncode})")

    def start_new(self) -> None:
        marker = Path(self.plan["startup_marker"])
        marker.unlink(missing_ok=True)
        args = [str(self.target), *self.plan.get("app_args", []), "--update-done", self.plan["token"]]
        self.new_proc = detached(args, self.target.parent)
        deadline = time.monotonic() + float(self.plan.get("startup_timeout_s", 180))
        while time.monotonic() < deadline:
            if marker.exists():
                marker.unlink(missing_ok=True)
                return
            if self.new_proc.poll() is not None:
                raise StepFailed(f"the new version closed while starting (exit code {self.new_proc.returncode})")
            time.sleep(0.5)
        raise StepFailed("the new version did not finish starting")

    def stop_new(self) -> None:
        for pid in pids_running(self.target):
            handle = kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
            if handle:
                kernel32.TerminateProcess(handle, 1)
                kernel32.WaitForSingleObject(handle, 10000)
                kernel32.CloseHandle(handle)

    def start_previous(self, flag: str) -> None:
        try:
            detached([str(self.target), *self.plan.get("app_args", []), flag], self.target.parent)
        except OSError as exc:
            self.log(f"could not start the previous version: {exc}")

    # ----------------------------------------------------------------- main
    def run(self) -> int:
        kind = self.plan["kind"]
        restart = bool(self.plan.get("restart"))
        changed = False
        try:
            self.log("waiting for the app to close")
            self.wait_for_app()
            handle = self.check_package()
            try:
                if kind == "portable":
                    self.file_op("swap")
                else:
                    kernel32.CloseHandle(handle)
                    handle = None
                    try:
                        self.run_installer(self.package, self.plan["sha256"], "new")
                    except Declined:
                        raise
                    except StepFailed:
                        changed = True  # an installer that stopped partway may have replaced files
                        raise
                changed = True
            finally:
                if handle:
                    kernel32.CloseHandle(handle)
            self.log("installed; checking that the new version starts")
            self.selftest()
            if restart:
                self.start_new()
            if kind == "portable" and restart:
                self.target.with_name(self.target.name + ".previous").unlink(missing_ok=True)
            self.outcome("updated")
            return 0
        except Declined:
            if changed:
                self.rollback("Windows permission was not given")
                return 1
            self.outcome("declined", "Windows permission was not given")
            if restart:
                self.start_previous("--update-failed")
            return 1
        except Exception as exc:  # noqa: BLE001 - every failure must end in a restored app
            message = str(exc) if isinstance(exc, StepFailed) else f"unexpected error: {exc}"
            self.log(traceback.format_exc())
            if changed:
                self.rollback(message)
            else:
                self.outcome("deferred" if isinstance(exc, Deferred) else "failed", message)
                if restart:
                    self.start_previous("--update-failed")
            return 1

    def rollback(self, message: str) -> None:
        self.log(f"undoing the update: {message}")
        self.stop_new()
        try:
            if self.plan["kind"] == "portable":
                self.file_op("restore")
            else:
                rollback = self.plan.get("rollback") or {}
                self.run_installer(Path(rollback["path"]), rollback["sha256"], "previous")
            self.backup_restore()
            self.outcome("rolled_back", message)
        except Exception as exc:  # noqa: BLE001
            self.log(traceback.format_exc())
            self.outcome("failed", f"{message}; the previous version could not be put back ({exc})")
        if self.plan.get("restart"):
            self.start_previous("--update-failed")


def main(argv: list[str]) -> int:
    if "--plan" not in argv:
        return 2
    plan_path = Path(argv[argv.index("--plan") + 1])
    run = Run(plan_path)
    if "--file-op" in argv:
        op = argv[argv.index("--file-op") + 1]
        result = run.work / f"fileop-{op}.json"
        try:
            getattr(run, f"_{op}")()
            result.write_text(json.dumps({"ok": True}), encoding="utf-8")
            return 0
        except Exception as exc:  # noqa: BLE001
            result.write_text(json.dumps({"ok": False, "error": str(exc)}), encoding="utf-8")
            return 1
    mutex = kernel32.CreateMutexW(None, False, f"Local\\SensorzUpdate.{run.plan['product']}")
    if mutex and ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        run.log("another update is already being installed; this one stops")
        return 3
    return run.run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
