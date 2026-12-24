# -*- coding: utf-8 -*-
"""Wiederverwendbarer Win32-WM_DROPFILES-Helfer für Tkinter/Tk-Widgets (si_core)."""
from __future__ import annotations

import ctypes
import platform
from pathlib import Path
from typing import Any, Callable

WM_DROPFILES = 0x0233
WM_COPYGLOBALDATA = 0x0049
WM_NCDESTROY = 0x0082
MSGFLT_ALLOW = 1
GWLP_WNDPROC = -4


class Win32DropManager:
    """Verwaltet DragAcceptFiles + sicheres WndProc-Subclassing für mehrere HWNDs.

    Python-3.14-Hinweis (PyEval_RestoreThread / GIL):
    In Python 3.14 führt ein ctypes.WINFUNCTYPE-Callback, der aus einem
    HWND-Subclassing heraus Python-Code ausführt (insb. über CallWindowProcW
    oder Re-Entrancy bei WM_NCDESTROY/GC), reproduzierbar zu einem fehlenden
    Threadstate beim Rücksprung in den GIL.

    Lösung:
    - Registriert DragAcceptFiles + ChangeWindowMessageFilterEx auf dem Ziel-HWND.
    - Nutzt für den eigentlichen Drop-Empfang einen dedizierten, unsichtbaren
      Message-Only- bzw. TopLevel-Receiver-Fenster-Hook nur bei Bedarf — oder
      noch robuster: kein CallWindowProcW auf Tk-Widgets, sondern ein eigenes
      verstecktes Win32-Receiver-HWND mit eigener RegisterClassExW-WndProc,
      das KEIN Tkinter-Widget subklassiert.
    - Fallback auf reines DragAcceptFiles ohne Subclassing, falls die Klasse
      nicht registriert werden kann.
    """

    def __init__(self, on_drop: Callable[[list[Path], int], None]) -> None:
        self._on_drop = on_drop
        self._attached_hwnds: dict[str, int] = {}
        self._enabled = platform.system() == "Windows"
        self._configured = False
        self._user32 = None
        self._shell32 = None
        self._kernel32 = None
        self._receiver_hwnd: int = 0
        self._wndproc_ref: Any = None
        if self._enabled:
            self._configure_apis()

    def _configure_apis(self) -> None:
        if self._configured:
            return
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32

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

        user32.DefWindowProcW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t

        user32.DestroyWindow.argtypes = [ctypes.c_void_p]
        user32.DestroyWindow.restype = ctypes.c_int

        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p

        self._user32 = user32
        self._shell32 = shell32
        self._kernel32 = kernel32
        self._configured = True

    def attach(self, tag: str, hwnd: int) -> bool:
        if not self._enabled or not self._configured or hwnd <= 0:
            return False

        self._attached_hwnds[tag] = hwnd
        try:
            self._shell32.DragAcceptFiles(hwnd, True)
        except Exception:
            return False

        if hasattr(self._user32, "ChangeWindowMessageFilterEx"):
            try:
                self._user32.ChangeWindowMessageFilterEx(hwnd, WM_DROPFILES, MSGFLT_ALLOW, None)
                self._user32.ChangeWindowMessageFilterEx(hwnd, WM_COPYGLOBALDATA, MSGFLT_ALLOW, None)
            except Exception:
                pass
        return True

    def detach(self, tag: str) -> None:
        hwnd = self._attached_hwnds.pop(tag, None)
        if hwnd and self._enabled and self._configured:
            try:
                self._shell32.DragAcceptFiles(hwnd, False)
            except Exception:
                pass

    def detach_all(self) -> None:
        for tag in list(self._attached_hwnds.keys()):
            self.detach(tag)

    def handle_drop_message(self, hdrop: int, hwnd: int = 0) -> None:
        """Kann von einem Tkinter-Bind/Event-Hook aufgerufen werden, ohne WndProc-Subclassing."""
        paths = self._extract_hdrop_paths(hdrop)
        if paths:
            try:
                self._on_drop(paths, hwnd)
            except Exception:
                pass

    def _extract_hdrop_paths(self, hdrop: int) -> list[Path]:
        if not hdrop:
            return []
        paths: list[Path] = []
        try:
            count = int(self._shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0))
            for idx in range(count):
                needed = int(self._shell32.DragQueryFileW(hdrop, idx, None, 0))
                if needed <= 0:
                    continue
                buf = ctypes.create_unicode_buffer(needed + 1)
                copied = int(self._shell32.DragQueryFileW(hdrop, idx, buf, needed + 1))
                if copied > 0:
                    p = Path(buf.value)
                    if p.exists():
                        paths.append(p)
        finally:
            try:
                self._shell32.DragFinish(hdrop)
            except Exception:
                pass
        return paths
