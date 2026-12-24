# -*- coding: utf-8 -*-
"""Eigenständiges Win32-Drop-Fenster für SokoIur Akte (ohne Tk-HWND-Subclassing)."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

WM_DROPFILES = 0x0233
WM_COPYGLOBALDATA = 0x0049
WM_DESTROY = 0x0002
WM_NCDESTROY = 0x0082
WM_PAINT = 0x000F
WM_SIZE = 0x0005
WM_MOVE = 0x0003
WM_CLOSE = 0x0010
WM_QUIT = 0x0012
MSGFLT_ALLOW = 1

WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_THICKFRAME = 0x00040000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_ACCEPTFILES = 0x00000010

DT_CENTER = 0x00000001
DT_VCENTER = 0x00000004
DT_WORDBREAK = 0x00000010
DT_NOPREFIX = 0x00000800
PM_REMOVE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_SHOWWINDOW = 0x0040
HWND_TOPMOST = -1

LOG_FILE = Path(tempfile.gettempdir()) / "sokoiur_dropwin_debug.log"


def _log(msg: str) -> None:
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class POINT(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", ctypes.c_void_p),
        ("fErase", ctypes.c_int),
        ("rcPaint", RECT),
        ("fRestore", ctypes.c_int),
        ("fIncUpdate", ctypes.c_int),
        ("rgbReserved", ctypes.c_ubyte * 32),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("style", ctypes.c_uint),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
        ("hIconSm", ctypes.c_void_p),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint),
        ("pt", POINT),
    ]


def _configure_win32() -> tuple[Any, Any, Any, Any]:
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32
    gdi32 = ctypes.windll.gdi32

    shell32.DragAcceptFiles.argtypes = [ctypes.c_void_p, ctypes.c_int]
    shell32.DragAcceptFiles.restype = None

    shell32.DragQueryFileW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_wchar_p,
        ctypes.c_uint,
    ]
    shell32.DragQueryFileW.restype = ctypes.c_uint

    shell32.DragFinish.argtypes = [ctypes.c_void_p]
    shell32.DragFinish.restype = None

    if hasattr(user32, "ChangeWindowMessageFilterEx"):
        user32.ChangeWindowMessageFilterEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_void_p,
        ]
        user32.ChangeWindowMessageFilterEx.restype = ctypes.c_int

    user32.CreateWindowExW.argtypes = [
        ctypes.c_uint,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_uint,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = ctypes.c_void_p

    user32.DefWindowProcW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t

    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None

    user32.DestroyWindow.argtypes = [ctypes.c_void_p]
    user32.DestroyWindow.restype = ctypes.c_int

    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
    user32.GetWindowRect.restype = ctypes.c_int

    user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
    user32.GetClientRect.restype = ctypes.c_int

    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.ShowWindow.restype = ctypes.c_int

    user32.SetWindowPos.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = ctypes.c_int

    kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p

    return user32, shell32, kernel32, gdi32


def _extract_hdrop(shell32: Any, hdrop: int) -> list[str]:
    paths: list[str] = []
    if not hdrop:
        _log("WM_DROPFILES mit leerem hdrop")
        return paths
    try:
        count = int(shell32.DragQueryFileW(ctypes.c_void_p(hdrop), 0xFFFFFFFF, None, 0))
        _log(f"DragQueryFileW count={count}, hdrop={hex(hdrop)}")
        for idx in range(count):
            needed = int(shell32.DragQueryFileW(ctypes.c_void_p(hdrop), idx, None, 0))
            if needed <= 0:
                continue
            buf = ctypes.create_unicode_buffer(needed + 2)
            copied = int(shell32.DragQueryFileW(ctypes.c_void_p(hdrop), idx, buf, needed + 2))
            if copied > 0 and buf.value:
                paths.append(buf.value)
                _log(f"  [{idx}] {buf.value}")
    except Exception as exc:
        _log(f"Fehler in _extract_hdrop: {exc!r}")
    finally:
        try:
            shell32.DragFinish(ctypes.c_void_p(hdrop))
        except Exception:
            pass
    return paths


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _clamp_to_virtual_screen(x: int, y: int, w: int, h: int) -> tuple[int, int]:
    user32 = ctypes.windll.user32
    vx = int(user32.GetSystemMetrics(76))
    vy = int(user32.GetSystemMetrics(77))
    vw = int(user32.GetSystemMetrics(78))
    vh = int(user32.GetSystemMetrics(79))
    if vw <= 0 or vh <= 0:
        vw = int(user32.GetSystemMetrics(0))
        vh = int(user32.GetSystemMetrics(1))
        vx, vy = 0, 0
    max_x = vx + vw - w
    max_y = vy + vh - h
    cx = max(vx, min(x, max_x)) if max_x >= vx else vx
    cy = max(vy, min(y, max_y)) if max_y >= vy else vy
    return cx, cy


def run_drop_window(
    out_file: Path,
    geom_file: Path,
    bereich: str,
    az: str,
    pid_to_watch: int,
    x: int = -1,
    y: int = -1,
    w: int = 380,
    h: int = 190,
) -> int:
    if sys.platform != "win32":
        return 1

    user32, shell32, kernel32, gdi32 = _configure_win32()
    _log(f"Starte Drop-Fenster: bereich={bereich!r}, az={az!r}, x={x}, y={y}, w={w}, h={h}, pid={pid_to_watch}")

    wndproc_type = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    )

    hinstance = kernel32.GetModuleHandleW(None)
    class_name = f"SokoIurDropFenster_{os.getpid()}"
    win_w = max(240, int(w))
    win_h = max(120, int(h))
    if x < -16000 or y < -16000:
        pos_x, pos_y = 200, 200
    else:
        pos_x, pos_y = _clamp_to_virtual_screen(int(x), int(y), win_w, win_h)

    state: dict[str, Any] = {
        "running": True,
        "x": pos_x,
        "y": pos_y,
        "w": win_w,
        "h": win_h,
    }

    def _save_geom(h_wnd: int) -> None:
        if not h_wnd:
            return
        rect = RECT()
        if user32.GetWindowRect(ctypes.c_void_p(h_wnd), ctypes.byref(rect)):
            nw = max(240, int(rect.right - rect.left))
            nh = max(120, int(rect.bottom - rect.top))
            state["x"] = int(rect.left)
            state["y"] = int(rect.top)
            state["w"] = nw
            state["h"] = nh
            try:
                _write_json_atomic(
                    geom_file,
                    {"x": state["x"], "y": state["y"], "w": state["w"], "h": state["h"]},
                )
            except Exception:
                pass

    def _wnd_proc(h_wnd, msg, w_param, l_param):
        try:
            if msg == WM_DROPFILES:
                _log(f"WM_DROPFILES empfangen auf hwnd={h_wnd}, wParam={w_param}")
                paths = _extract_hdrop(shell32, int(w_param or 0))
                _save_geom(int(h_wnd or 0))
                try:
                    _write_json_atomic(
                        out_file,
                        {
                            "ts": time.time(),
                            "bereich": bereich,
                            "az": az,
                            "paths": paths,
                        },
                    )
                    _log(f"Payload geschrieben: {len(paths)} Pfad(e)")
                except Exception as exc:
                    _log(f"Fehler beim Schreiben von out_file: {exc!r}")
                state["running"] = False
                user32.PostQuitMessage(0)
                return 0
            if msg in (WM_MOVE, WM_SIZE):
                _save_geom(int(h_wnd or 0))
                return 0
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(ctypes.c_void_p(h_wnd), ctypes.byref(ps))
                if hdc:
                    rc = RECT()
                    user32.GetClientRect(ctypes.c_void_p(h_wnd), ctypes.byref(rc))
                    brush = gdi32.CreateSolidBrush(0x00DCFCE7)
                    user32.FillRect(hdc, ctypes.byref(rc), brush)
                    gdi32.DeleteObject(brush)
                    gdi32.SetBkMode(hdc, 1)
                    gdi32.SetTextColor(hdc, 0x00166534)
                    txt = (
                        "Dateien / E-Mails hier ablegen\n"
                        f"Akte: {az or '-'}  ->  {bereich}\n"
                        "(Schliesst automatisch nach Drop)"
                    )
                    user32.DrawTextW(
                        hdc,
                        txt,
                        -1,
                        ctypes.byref(rc),
                        DT_CENTER | DT_VCENTER | DT_WORDBREAK | DT_NOPREFIX,
                    )
                    user32.EndPaint(ctypes.c_void_p(h_wnd), ctypes.byref(ps))
                return 0
            if msg in (WM_CLOSE, WM_DESTROY, WM_NCDESTROY):
                _save_geom(int(h_wnd or 0))
                state["running"] = False
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(
                ctypes.c_void_p(h_wnd),
                ctypes.c_uint(msg),
                ctypes.c_size_t(w_param),
                ctypes.c_ssize_t(l_param),
            )
        except Exception as exc:
            _log(f"Exception in _wnd_proc (msg={hex(msg)}): {exc!r}")
            return 0

    wndproc_cb = wndproc_type(_wnd_proc)
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.style = 0
    wc.lpfnWndProc = ctypes.cast(wndproc_cb, ctypes.c_void_p).value
    wc.cbClsExtra = 0
    wc.cbWndExtra = 0
    wc.hInstance = hinstance
    wc.hIcon = None
    wc.hCursor = user32.LoadCursorW(None, 32512)
    wc.hbrBackground = gdi32.CreateSolidBrush(0x00DCFCE7)
    wc.lpszMenuName = None
    wc.lpszClassName = class_name
    wc.hIconSm = None

    atom = user32.RegisterClassExW(ctypes.byref(wc))
    if not atom:
        _log(f"RegisterClassExW fehlgeschlagen: err={ctypes.GetLastError()}")
        return 2

    style = (WS_POPUP | WS_CAPTION | WS_SYSMENU | WS_THICKFRAME | WS_VISIBLE) & 0xFFFFFFFF
    ex_style = (WS_EX_TOPMOST | WS_EX_ACCEPTFILES) & 0xFFFFFFFF
    hwnd = user32.CreateWindowExW(
        ex_style,
        class_name,
        f"Drop -> {bereich} ({az})",
        style,
        pos_x,
        pos_y,
        win_w,
        win_h,
        None,
        None,
        hinstance,
        None,
    )
    if not hwnd:
        _log(f"CreateWindowExW fehlgeschlagen: err={ctypes.GetLastError()}")
        return 3

    user32.ShowWindow(ctypes.c_void_p(hwnd), 5)
    user32.SetWindowPos(
        ctypes.c_void_p(hwnd),
        ctypes.c_void_p(HWND_TOPMOST),
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
    )
    _log(f"Drop-Fenster sichtbar: hwnd={hwnd}, pos=({pos_x},{pos_y}), size=({win_w}x{win_h})")

    shell32.DragAcceptFiles(ctypes.c_void_p(hwnd), True)
    if hasattr(user32, "ChangeWindowMessageFilterEx"):
        try:
            r1 = user32.ChangeWindowMessageFilterEx(ctypes.c_void_p(hwnd), WM_DROPFILES, MSGFLT_ALLOW, None)
            r2 = user32.ChangeWindowMessageFilterEx(ctypes.c_void_p(hwnd), WM_COPYGLOBALDATA, MSGFLT_ALLOW, None)
            _log(f"ChangeWindowMessageFilterEx hwnd={hwnd}: r1={r1}, r2={r2}")
        except Exception as exc:
            _log(f"ChangeWindowMessageFilterEx Fehler: {exc!r}")

    msg = MSG()
    last_watch = 0.0

    while state["running"]:
        now = time.monotonic()
        if now - last_watch >= 0.4 and pid_to_watch > 0:
            last_watch = now
            h_proc = kernel32.OpenProcess(0x00100000, False, pid_to_watch)
            if not h_proc:
                _log("Elternprozess nicht mehr vorhanden -> beende Drop-Fenster")
                break
            wait_res = kernel32.WaitForSingleObject(h_proc, 0)
            kernel32.CloseHandle(h_proc)
            if wait_res == 0:
                _log("Elternprozess beendet -> schließe Drop-Fenster")
                break

        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            if msg.message == WM_QUIT:
                state["running"] = False
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        time.sleep(0.02)

    _save_geom(int(hwnd))
    try:
        shell32.DragAcceptFiles(ctypes.c_void_p(hwnd), False)
        user32.DestroyWindow(ctypes.c_void_p(hwnd))
    except Exception:
        pass
    _log("Drop-Fenster beendet")
    return 0


class DropWindowLauncher:
    """Startet das kurzlebige Win32-Drop-Fenster und liest Geometrie/Drop-Ergebnis."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        base = Path(tempfile.gettempdir()) / f"sokoiur_dropwin_{os.getpid()}"
        self._out_file = base.with_suffix(".json")
        self._geom_file = base.with_suffix(".geom.json")

    def open_window(
        self,
        bereich: str,
        az: str,
        x: int = -1,
        y: int = -1,
        w: int = 380,
        h: int = 190,
    ) -> bool:
        if sys.platform != "win32":
            return False
        self.close_window()
        try:
            if self._out_file.exists():
                self._out_file.unlink()
        except Exception:
            pass

        payload_args = [
            "--drop-window",
            str(self._out_file),
            str(self._geom_file),
            bereich,
            az,
            str(os.getpid()),
            str(x),
            str(y),
            str(w),
            str(h),
        ]
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, *payload_args]
        else:
            cmd = [sys.executable, str(Path(__file__).resolve()), *payload_args]

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            err_fh = LOG_FILE.open("a", encoding="utf-8")
        except Exception:
            err_fh = subprocess.DEVNULL
        self._proc = subprocess.Popen(
            cmd,
            creationflags=creationflags,
            stdout=err_fh,
            stderr=err_fh,
        )
        return True

    def poll_result(self) -> tuple[str, list[Path] | None]:
        if self._out_file.exists():
            try:
                data = json.loads(self._out_file.read_text(encoding="utf-8"))
                paths = [Path(p) for p in (data.get("paths") or []) if p]
                try:
                    self._out_file.unlink()
                except Exception:
                    pass
                return ("dropped", paths)
            except Exception:
                return ("pending", None)

        if self._proc is not None and self._proc.poll() is not None:
            self._proc = None
            return ("closed", None)

        return ("pending", None)

    def read_saved_geometry(self) -> tuple[int, int, int, int] | None:
        if not self._geom_file.exists():
            return None
        try:
            data = json.loads(self._geom_file.read_text(encoding="utf-8"))
            return (
                int(data.get("x", 200)),
                int(data.get("y", 200)),
                max(240, int(data.get("w", 380))),
                max(120, int(data.get("h", 190))),
            )
        except Exception:
            return None

    def close_window(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def extract_drop_window_args(argv: list[str] | None = None) -> list[str] | None:
    """Extrahiert die Argumente ab '--drop-window' (auch bei vorangestelltem Skriptpfad)."""
    args = list(sys.argv[1:] if argv is None else argv)
    for idx, token in enumerate(args):
        if token.strip() == "--drop-window":
            tail = args[idx + 1 :]
            if len(tail) >= 4:
                return tail
            return []
    return None


def run_drop_window_from_argv(argv: list[str] | None = None) -> int | None:
    """Führt das Drop-Fenster aus, falls '--drop-window' in argv enthalten ist."""
    tail = extract_drop_window_args(argv)
    if tail is None:
        return None
    if len(tail) < 4:
        _log(f"Ungültige --drop-window-Argumente: {tail!r}")
        return 2
    out_file = Path(tail[0])
    geom_file = Path(tail[1])
    bereich = tail[2]
    az = tail[3]
    pid_to_watch = int(tail[4]) if len(tail) > 4 and str(tail[4]).lstrip("-").isdigit() else 0
    x = int(tail[5]) if len(tail) > 5 and str(tail[5]).lstrip("-").isdigit() else -1
    y = int(tail[6]) if len(tail) > 6 and str(tail[6]).lstrip("-").isdigit() else -1
    w = int(tail[7]) if len(tail) > 7 and str(tail[7]).lstrip("-").isdigit() else 380
    h = int(tail[8]) if len(tail) > 8 and str(tail[8]).lstrip("-").isdigit() else 190
    return run_drop_window(out_file, geom_file, bereich, az, pid_to_watch, x, y, w, h)


def main(argv: list[str] | None = None) -> int:
    rc = run_drop_window_from_argv(argv)
    return 0 if rc is None else rc


if __name__ == "__main__":
    sys.exit(main())