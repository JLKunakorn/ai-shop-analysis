"""Opening the page to the internet with a free Cloudflare quick tunnel: `cloudflared` makes a random
https://<words>.trycloudflare.com address that forwards to this computer. No Cloudflare account, no open port on
the router, and the traffic between the phone and Cloudflare is encrypted (HTTPS). The address changes every time
the tunnel starts. The page stays behind the shop's PIN; going online needs a PIN of MIN_PIN characters or more."""
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

MIN_PIN = 8
URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
PLACES = [r"C:\Program Files (x86)\cloudflared\cloudflared.exe", r"C:\Program Files\cloudflared\cloudflared.exe",
          "/usr/local/bin/cloudflared", "/opt/homebrew/bin/cloudflared", "/usr/bin/cloudflared"]
HOW = ("ยังไม่ได้ติดตั้ง cloudflared: Windows ใช้คำสั่ง winget install --id Cloudflare.cloudflared "
       "(Mac: brew install cloudflared) แล้วเปิดโปรแกรมใหม่")


def binary() -> str:
    """Where cloudflared is: CLOUDFLARED, then PATH, then the usual install folders. "" = not installed."""
    for p in [os.environ.get("CLOUDFLARED", ""), shutil.which("cloudflared") or ""] + PLACES:
        if p and Path(p).exists():
            return p
    return ""


def _dies_with_us(proc):
    """Windows: put cloudflared in a job that closes with this program, so closing the window (✕) or a crash never
    leaves the link running. Returns the job handle, which must be kept. Elsewhere: nothing to do (None)."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = k32.CreateJobObjectW(None, None)
    info = Extended()
    info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if job and k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # 9 = extended limit info
        k32.AssignProcessToJobObject(job, int(proc._handle))
    return job


class Tunnel:
    def __init__(self, port: int):
        self.port, self.proc = port, None
        self.state = {"running": False, "url": "", "message": ""}

    def start(self, pin: str) -> dict:
        if self.proc and self.proc.poll() is None:
            return self.state
        if len(pin) < MIN_PIN:
            raise ValueError(f"ก่อนเปิดออนไลน์ ต้องตั้ง PIN ยาวอย่างน้อย {MIN_PIN} ตัว (ตั้งด้วย SHOPCRM_PIN แล้วเปิดโปรแกรมใหม่) "
                             "เพราะใครที่ได้ลิงก์ก็จะเห็นหน้าใส่ PIN")
        exe = binary()
        if not exe:
            raise ValueError(HOW)
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0  # no black console window on Windows
        self.proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                     errors="replace", creationflags=flags)
        self.job = _dies_with_us(self.proc)
        self.state.update(running=True, url="", message="กำลังเปิดลิงก์ออนไลน์…")
        threading.Thread(target=self._watch, args=(self.proc,), daemon=True).start()
        return self.state

    def _watch(self, proc) -> None:
        """cloudflared prints its address (and its errors) on stderr."""
        last = ""
        for line in proc.stderr:
            last = line.strip() or last
            m = URL.search(line)
            if m and not self.state["url"]:
                self.state.update(url=m.group(0), message="ออนไลน์แล้ว เปิดลิงก์นี้ได้จากทุกที่ (ลิงก์จะเปลี่ยนทุกครั้งที่เปิดใหม่)")
            elif " ERR " in line and not self.state["url"]:
                self.state["message"] = "Cloudflare: " + line.strip()[-200:]
        if self.proc is proc:  # it ended by itself (not stop()): say why, from what it printed last
            got = self.state["url"]
            self.state.update(running=False, url="", message="ลิงก์ออนไลน์ปิดไปเอง กดเปิดใหม่ได้" if got
                              else f"เปิดลิงก์ไม่สำเร็จ ลองกดใหม่อีกครั้ง ({last[-160:] or 'Cloudflare ไม่ตอบ'})")

    def stop(self) -> dict:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        self.state.update(running=False, url="", message="ปิดลิงก์ออนไลน์แล้ว")
        return self.state
