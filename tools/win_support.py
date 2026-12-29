"""Small Windows helpers for the unattended observation: encrypted token hand-over, one process group, power facts and one
Task Scheduler entry. Nothing here changes a Windows setting."""
from __future__ import annotations

import base64
import ctypes
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

NO_WINDOW = 0x08000000


# ------------------------------------------------------------------ DPAPI: only this Windows user on this PC can decrypt

class _Blob(ctypes.Structure):
    _fields_ = [("n", ctypes.c_uint32), ("p", ctypes.POINTER(ctypes.c_char))]


def _dpapi(name: str, data: bytes) -> bytes:
    fn = getattr(ctypes.WinDLL("crypt32", use_last_error=True), name)
    fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_uint32, ctypes.POINTER(_Blob)]
    fn.restype = ctypes.c_int
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):          # 1: never show a dialog
        raise OSError(f"{name} failed (Windows error {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(out.p, out.n)
    finally:
        k = ctypes.WinDLL("kernel32")
        k.LocalFree.argtypes = [ctypes.c_void_p]
        k.LocalFree(ctypes.cast(out.p, ctypes.c_void_p))


def protect(text: str) -> bytes:
    return base64.b64encode(_dpapi("CryptProtectData", text.encode("utf-8")))


def unprotect(raw: bytes) -> str:
    return _dpapi("CryptUnprotectData", base64.b64decode(raw)).decode("utf-8")


# ------------------------------------------------------------------ processes

def own_children() -> int:
    """Put this process in a job that Windows closes when it ends, however it ends: no child process survives it."""
    class Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("flags", ctypes.c_uint32), ("c", ctypes.c_size_t),
                    ("d", ctypes.c_size_t), ("e", ctypes.c_uint32), ("f", ctypes.c_size_t), ("g", ctypes.c_uint32),
                    ("h", ctypes.c_uint32)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("m", ctypes.c_size_t * 4)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = k.GetCurrentProcess.restype = ctypes.c_void_p
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    job, info = k.CreateJobObjectW(None, None), Extended()
    info.basic.flags = 0x2000                                   # kill on close
    if not job or not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) or \
            not k.AssignProcessToJobObject(job, k.GetCurrentProcess()):
        raise OSError(f"no process group (Windows error {ctypes.get_last_error()})")
    return job                                                  # the handle stays open until the process ends


def keep_awake() -> bool:
    """No idle sleep until this process ends. It cannot prevent closing the lid, the power button or an empty battery."""
    return bool(ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001))


# ------------------------------------------------------------------ facts about this PC

def on_mains() -> bool | None:
    class S(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte), ("x", ctypes.c_ubyte),
                    ("a", ctypes.c_uint32), ("b", ctypes.c_uint32)]
    s = S()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)) or s.ac not in (0, 1):
        return None
    return s.ac == 1


def lid_action_on_mains() -> int | None:
    """0 nothing, 1 sleep, 2 hibernate, 3 shut down; None when unknown."""
    r = subprocess.run(["powercfg", "/qh", "SCHEME_CURRENT", "SUB_BUTTONS", "LIDACTION"], capture_output=True, text=True,
                       creationflags=NO_WINDOW)
    x = re.findall(r"0x([0-9a-fA-F]{8})\s*$", r.stdout, re.M)
    return int(x[-2], 16) if len(x) >= 2 else None               # the last two values are mains and battery


def update_restart_pending() -> bool:
    import winreg
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                       r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"))
        return True
    except OSError:
        return False


# ------------------------------------------------------------------ Task Scheduler

def task_xml(*, command: str, arguments: str, folder: str, start: datetime, end: datetime, every_minutes: int,
             user: str) -> str:
    """Runs only for this signed-in user, without administrator rights and without a stored password. While the workflow
    runs, repeats are ignored; if it died, the next repeat starts it again. Windows removes the task after `end`."""
    f = "%Y-%m-%dT%H:%M:%S"
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>NSE Trader: observe-only market day. No trading.</Description></RegistrationInfo>
  <Triggers><TimeTrigger>
    <Repetition><Interval>PT{every_minutes}M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    <StartBoundary>{start:{f}}</StartBoundary><EndBoundary>{end:{f}}</EndBoundary><Enabled>true</Enabled>
  </TimeTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{escape(user)}</UserId><LogonType>InteractiveToken</LogonType>
    <RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate><StartWhenAvailable>true</StartWhenAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand><Enabled>true</Enabled>
    <DeleteExpiredTaskAfter>PT1H</DeleteExpiredTaskAfter><ExecutionTimeLimit>PT12H</ExecutionTimeLimit>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>{escape(command)}</Command><Arguments>{escape(arguments)}</Arguments>
    <WorkingDirectory>{escape(folder)}</WorkingDirectory></Exec></Actions>
</Task>
"""


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, creationflags=NO_WINDOW)


def create_task(name: str, xml: str, folder: Path) -> None:
    p = Path(folder) / "task.xml"
    p.write_text(xml, encoding="utf-16")
    try:
        r = _schtasks("/create", "/tn", name, "/xml", str(p), "/f")
    finally:
        p.unlink(missing_ok=True)
    if r.returncode:
        raise OSError(f"Task Scheduler refused the task: {(r.stderr or r.stdout).strip()}")


def run_task(name: str) -> None:
    r = _schtasks("/run", "/tn", name)
    if r.returncode:
        raise OSError(f"Task Scheduler could not start the task: {(r.stderr or r.stdout).strip()}")


def end_task(name: str) -> None:
    _schtasks("/end", "/tn", name)


def delete_task(name: str) -> bool:
    return _schtasks("/delete", "/tn", name, "/f").returncode == 0


def task_exists(name: str) -> bool:
    return _schtasks("/query", "/tn", name).returncode == 0


def is_windows() -> bool:
    return sys.platform == "win32"
