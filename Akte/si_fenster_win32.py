# -*- coding: utf-8 -*-
"""Win32-Fensterhelfer, Icon-Extraktion und PhotoImage-Generatoren für si_fenster."""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import platform
import tkinter as tk
from pathlib import Path

from Akte.si_fenster_modelle import FENSTER_TITEL, SW_RESTORE, SW_SHOW


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", ctypes.wintypes.WORD),
        ("biBitCount", ctypes.wintypes.WORD),
        ("biCompression", ctypes.wintypes.DWORD),
        ("biSizeImage", ctypes.wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", ctypes.wintypes.DWORD),
        ("biClrImportant", ctypes.wintypes.DWORD),
    ]


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", ctypes.wintypes.BOOL),
        ("xHotspot", ctypes.wintypes.DWORD),
        ("yHotspot", ctypes.wintypes.DWORD),
        ("hbmMask", ctypes.wintypes.HBITMAP),
        ("hbmColor", ctypes.wintypes.HBITMAP),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint),
        ("flags", ctypes.c_uint),
        ("showCmd", ctypes.c_uint),
        ("ptMinPosition", _POINT),
        ("ptMaxPosition", _POINT),
        ("rcNormalPosition", _RECT),
    ]


class _Win32FensterHelfer:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    WM_GETICON = 0x007F
    ICON_SMALL = 0
    ICON_BIG = 1
    ICON_SMALL2 = 2
    GCLP_HICON = -14
    GCLP_HICONSM = -34
    SMTO_ABORTIFHUNG = 0x0002
    DI_NORMAL = 0x0003
    BI_RGB = 0
    DIB_RGB_COLORS = 0

    def __init__(self) -> None:
        self.ist_windows = platform.system() == "Windows"
        self._user32 = ctypes.windll.user32 if self.ist_windows else None
        self._kernel32 = ctypes.windll.kernel32 if self.ist_windows else None
        self._gdi32 = ctypes.windll.gdi32 if self.ist_windows else None
        self._shell32 = ctypes.windll.shell32 if self.ist_windows else None
        if self._user32 is not None:
            self._enum_proc = ctypes.WINFUNCTYPE(
                ctypes.c_bool,
                ctypes.wintypes.HWND,
                ctypes.wintypes.LPARAM,
            )
            self._configure_win32_signatures()

    def _configure_win32_signatures(self) -> None:
        if self._user32 is not None:
            self._user32.GetDC.argtypes = [ctypes.wintypes.HWND]
            self._user32.GetDC.restype = ctypes.c_void_p

            self._user32.ReleaseDC.argtypes = [ctypes.wintypes.HWND, ctypes.c_void_p]
            self._user32.ReleaseDC.restype = ctypes.c_int

            self._user32.DestroyIcon.argtypes = [ctypes.c_void_p]
            self._user32.DestroyIcon.restype = ctypes.wintypes.BOOL

            self._user32.DrawIconEx.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.wintypes.UINT,
                ctypes.c_void_p,
                ctypes.wintypes.UINT,
            ]
            self._user32.DrawIconEx.restype = ctypes.wintypes.BOOL

        if self._gdi32 is not None:
            self._gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
            self._gdi32.CreateCompatibleDC.restype = ctypes.c_void_p

            self._gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
            self._gdi32.DeleteDC.restype = ctypes.wintypes.BOOL

            self._gdi32.CreateDIBSection.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_BITMAPINFOHEADER),
                ctypes.wintypes.UINT,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_void_p,
                ctypes.wintypes.DWORD,
            ]
            self._gdi32.CreateDIBSection.restype = ctypes.c_void_p

            self._gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            self._gdi32.SelectObject.restype = ctypes.c_void_p

            self._gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
            self._gdi32.DeleteObject.restype = ctypes.wintypes.BOOL

    def normal_rect_fuer_hwnd(self, hwnd: int) -> tuple[int, int, int, int] | None:
        if not self.ist_windows or self._user32 is None or not hwnd:
            return None
        try:
            wp = _WINDOWPLACEMENT()
            wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
            if not self._user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
                return None
            rc = wp.rcNormalPosition
            w = int(rc.right - rc.left)
            h = int(rc.bottom - rc.top)
            if w < 120 or h < 180:
                return None
            return (int(rc.left), int(rc.top), w, h)
        except Exception:
            return None

    def alle_sichtbaren_fenster(self) -> list[tuple[int, str]]:
        if not self.ist_windows or self._user32 is None:
            return []

        ergebnis: list[tuple[int, str]] = []

        def _callback(hwnd: int, _lparam: int) -> bool:
            if not self._user32.IsWindowVisible(hwnd):
                return True
            length = self._user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            self._user32.GetWindowTextW(hwnd, buf, length + 1)
            titel = buf.value.strip()
            if titel:
                ergebnis.append((int(hwnd), titel))
            return True

        self._user32.EnumWindows(self._enum_proc(_callback), 0)
        return ergebnis

    def prozesspfad_fuer_hwnd(self, hwnd: int) -> str:
        if not self.ist_windows or self._user32 is None or self._kernel32 is None or not hwnd:
            return ""
        pid = ctypes.wintypes.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = self._kernel32.OpenProcess(self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return ""
        try:
            size = ctypes.wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if hasattr(self._kernel32, "QueryFullProcessImageNameW"):
                ok = self._kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
                if ok:
                    return str(buf.value)
        finally:
            self._kernel32.CloseHandle(handle)
        return ""

    def prozessname_fuer_hwnd(self, hwnd: int) -> str:
        pfad = self.prozesspfad_fuer_hwnd(hwnd)
        return Path(pfad).name.lower() if pfad else ""

    def _get_class_long_ptr(self, hwnd: int, index: int) -> int:
        if self._user32 is None:
            return 0
        fn = getattr(self._user32, "GetClassLongPtrW", None) or getattr(self._user32, "GetClassLongW", None)
        if fn is None:
            return 0
        fn.restype = ctypes.c_void_p
        fn.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
        res = fn(hwnd, index)
        return int(res or 0)

    def _hole_hicon_fuer_hwnd(self, hwnd: int) -> tuple[int, bool]:
        if not self.ist_windows or self._user32 is None or not hwnd:
            return (0, False)

        result_ptr = ctypes.c_void_p(0)
        self._user32.SendMessageTimeoutW.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.UINT,
            ctypes.wintypes.WPARAM,
            ctypes.wintypes.LPARAM,
            ctypes.wintypes.UINT,
            ctypes.wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._user32.SendMessageTimeoutW.restype = ctypes.c_void_p

        for icon_typ in (self.ICON_SMALL2, self.ICON_SMALL, self.ICON_BIG):
            result_ptr.value = 0
            ok = self._user32.SendMessageTimeoutW(
                hwnd,
                self.WM_GETICON,
                icon_typ,
                0,
                self.SMTO_ABORTIFHUNG,
                60,
                ctypes.byref(result_ptr),
            )
            if ok and result_ptr.value:
                return (int(result_ptr.value), False)

        for idx in (self.GCLP_HICONSM, self.GCLP_HICON):
            hicon = self._get_class_long_ptr(hwnd, idx)
            if hicon:
                return (hicon, False)

        exe_pfad = self.prozesspfad_fuer_hwnd(hwnd)
        if exe_pfad and self._shell32 is not None:
            small_icon = ctypes.c_void_p(0)
            large_icon = ctypes.c_void_p(0)
            self._shell32.ExtractIconExW.argtypes = [
                ctypes.wintypes.LPCWSTR,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.wintypes.UINT,
            ]
            self._shell32.ExtractIconExW.restype = ctypes.wintypes.UINT
            count = self._shell32.ExtractIconExW(
                exe_pfad,
                0,
                ctypes.byref(large_icon),
                ctypes.byref(small_icon),
                1,
            )
            if count > 0:
                if small_icon.value:
                    if large_icon.value:
                        self._user32.DestroyIcon(ctypes.c_void_p(large_icon.value))
                    return (int(small_icon.value), True)
                if large_icon.value:
                    return (int(large_icon.value), True)

        return (0, False)

    def photoimage_fuer_hwnd(self, hwnd: int, size: int = 16) -> tk.PhotoImage | None:
        if not self.ist_windows or self._user32 is None or self._gdi32 is None:
            return None

        hicon, own_icon = self._hole_hicon_fuer_hwnd(hwnd)
        if not hicon:
            return None

        hdc_screen = 0
        hdc_mem = 0
        hbmp = 0
        old_bmp = 0
        try:
            hdc_screen = int(self._user32.GetDC(None) or 0)
            if not hdc_screen:
                return None
            hdc_mem = int(self._gdi32.CreateCompatibleDC(ctypes.c_void_p(hdc_screen)) or 0)
            if not hdc_mem:
                return None

            bmi = _BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.biWidth = size
            bmi.biHeight = -size
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = self.BI_RGB

            bits_ptr = ctypes.c_void_p()
            hbmp = int(
                self._gdi32.CreateDIBSection(
                    ctypes.c_void_p(hdc_mem),
                    ctypes.byref(bmi),
                    self.DIB_RGB_COLORS,
                    ctypes.byref(bits_ptr),
                    None,
                    0,
                )
                or 0
            )
            if not hbmp or not bits_ptr.value:
                return None

            old_bmp = int(
                self._gdi32.SelectObject(
                    ctypes.c_void_p(hdc_mem),
                    ctypes.c_void_p(hbmp),
                )
                or 0
            )

            buf_len = size * size * 4
            ctypes.memset(bits_ptr.value, 0, buf_len)

            ok = self._user32.DrawIconEx(
                ctypes.c_void_p(hdc_mem),
                0,
                0,
                ctypes.c_void_p(hicon),
                size,
                size,
                0,
                None,
                self.DI_NORMAL,
            )
            if not ok:
                return None

            raw_bytes = (ctypes.c_ubyte * buf_len).from_address(bits_ptr.value)
            data = bytes(raw_bytes)

            has_alpha = any(data[i + 3] != 0 for i in range(0, buf_len, 4))
            has_rgb = any(
                (data[i] != 0 or data[i + 1] != 0 or data[i + 2] != 0)
                for i in range(0, buf_len, 4)
            )
            if not has_alpha and not has_rgb:
                return None

            img = tk.PhotoImage(width=size, height=size)
            rows: list[str] = []
            for y in range(size):
                row_colors: list[str] = []
                row_offset = y * size * 4
                for x in range(size):
                    idx = row_offset + x * 4
                    b, g, r, a = data[idx], data[idx + 1], data[idx + 2], data[idx + 3]
                    if has_alpha:
                        row_colors.append("" if a < 64 else f"#{r:02x}{g:02x}{b:02x}")
                    else:
                        row_colors.append("" if (r == 0 and g == 0 and b == 0) else f"#{r:02x}{g:02x}{b:02x}")
                rows.append("{" + " ".join(row_colors) + "}")
            img.put(" ".join(rows))
            return img
        except Exception:
            return None
        finally:
            if old_bmp and hdc_mem:
                self._gdi32.SelectObject(ctypes.c_void_p(hdc_mem), ctypes.c_void_p(old_bmp))
            if hbmp:
                self._gdi32.DeleteObject(ctypes.c_void_p(hbmp))
            if hdc_mem:
                self._gdi32.DeleteDC(ctypes.c_void_p(hdc_mem))
            if hdc_screen:
                self._user32.ReleaseDC(None, ctypes.c_void_p(hdc_screen))
            if own_icon and hicon:
                self._user32.DestroyIcon(ctypes.c_void_p(hicon))

    def suche_rechner_fenster(self) -> int | None:
        if not self.ist_windows or self._user32 is None:
            return None
        for hwnd, titel in self.alle_sichtbaren_fenster():
            proc = self.prozessname_fuer_hwnd(hwnd)
            titel_low = titel.lower()
            if proc in ("calc.exe", "calculatorapp.exe", "applicationframehost.exe"):
                if proc != "applicationframehost.exe" or titel_low in ("rechner", "calculator"):
                    return hwnd
            if titel_low in ("rechner", "calculator") and proc in (
                "",
                "applicationframehost.exe",
                "calculatorapp.exe",
                "calc.exe",
            ):
                return hwnd
        return None

    def in_vordergrund_holen(self, hwnd: int) -> bool:
        if not self.ist_windows or self._user32 is None or not hwnd:
            return False
        if not self._user32.IsWindow(hwnd):
            return False
        try:
            if self._user32.IsIconic(hwnd):
                self._user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                self._user32.ShowWindow(hwnd, SW_SHOW)

            fg_hwnd = self._user32.GetForegroundWindow()
            cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
            fg_tid = self._user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            target_tid = self._user32.GetWindowThreadProcessId(hwnd, None)

            attached_fg = attached_target = False
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(self._user32.AttachThreadInput(cur_tid, fg_tid, True))
            if target_tid and target_tid != cur_tid and target_tid != fg_tid:
                attached_target = bool(self._user32.AttachThreadInput(cur_tid, target_tid, True))

            try:
                self._user32.BringWindowToTop(hwnd)
                self._user32.SetForegroundWindow(hwnd)
            finally:
                if attached_fg:
                    self._user32.AttachThreadInput(cur_tid, fg_tid, False)
                if attached_target:
                    self._user32.AttachThreadInput(cur_tid, target_tid, False)
            return True
        except Exception:
            return False


def bring_existing_fensteruebersicht_to_front(own_hwnd: int | None = None) -> bool:
    helfer = _Win32FensterHelfer()
    if not helfer.ist_windows:
        return False
    for hwnd, titel in helfer.alle_sichtbaren_fenster():
        if own_hwnd and hwnd == own_hwnd:
            continue
        if titel == FENSTER_TITEL:
            return helfer.in_vordergrund_holen(hwnd)
    return False


def _erstelle_rechner_icon_photoimage() -> tk.PhotoImage:
    img = tk.PhotoImage(width=16, height=16)
    rahmen, hell, display_bg, taste, taste_akzent = "#334155", "#f8fafc", "#bae6fd", "#64748b", "#0284c7"
    for y in range(1, 15):
        for x in range(2, 14):
            img.put(hell, (x, y))
    for x in range(2, 14):
        img.put(rahmen, (x, 1))
        img.put(rahmen, (x, 14))
    for y in range(1, 15):
        img.put(rahmen, (2, y))
        img.put(rahmen, (13, y))
    for y in range(3, 6):
        for x in range(4, 12):
            img.put(display_bg, (x, y))
    img.put(rahmen, (4, 3))
    img.put(rahmen, (11, 5))
    for row_y in (7, 10):
        for col_x in (4, 7, 10):
            for dy in range(2):
                for dx in range(2):
                    farbe = taste_akzent if (row_y == 10 and col_x == 10) else taste
                    img.put(farbe, (col_x + dx, row_y + dy))
    return img


def _erstelle_speichern_icon_photoimage() -> tk.PhotoImage:
    img = tk.PhotoImage(width=16, height=16)
    rahmen, koerper, etikett, metall = "#334155", "#0284c7", "#f8fafc", "#cbd5e1"
    for y in range(2, 15):
        for x in range(2, 15):
            img.put(koerper, (x, y))
    for x in range(2, 15):
        img.put(rahmen, (x, 2))
        img.put(rahmen, (x, 14))
    for y in range(2, 15):
        img.put(rahmen, (2, y))
        img.put(rahmen, (14, y))
    for y in range(3, 7):
        for x in range(5, 12):
            img.put(metall, (x, y))
    for y in range(3, 6):
        for x in range(9, 11):
            img.put(rahmen, (x, y))
    for y in range(9, 14):
        for x in range(4, 13):
            img.put(etikett, (x, y))
    return img


def _erstelle_bearbeiten_icon_photoimage() -> tk.PhotoImage:
    img = tk.PhotoImage(width=16, height=16)
    dunkel, stift, spitze, radierer = "#1e293b", "#d97706", "#fde68a", "#f43f5e"
    for step in range(10):
        x, y = 3 + step, 12 - step
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                px, py = x + dx, y + dy
                if 1 <= px <= 14 and 1 <= py <= 14 and (abs(dx) + abs(dy) <= 1):
                    farbe = spitze if step == 0 else dunkel if step <= 1 else radierer if step >= 8 else stift
                    img.put(farbe, (px, py))
    img.put(dunkel, (3, 12))
    return img


def _erstelle_standard_programm_icon_photoimage() -> tk.PhotoImage:
    img = tk.PhotoImage(width=16, height=16)
    rahmen, titelleiste, flaeche = "#475569", "#0284c7", "#f8fafc"
    for y in range(2, 14):
        for x in range(2, 14):
            img.put(flaeche, (x, y))
    for y in range(2, 5):
        for x in range(2, 14):
            img.put(titelleiste, (x, y))
    for x in range(2, 14):
        img.put(rahmen, (x, 2))
        img.put(rahmen, (x, 13))
    for y in range(2, 14):
        img.put(rahmen, (2, y))
        img.put(rahmen, (13, y))
    return img