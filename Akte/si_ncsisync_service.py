# -*- coding: utf-8 -*-
"""
SokoIur NcSiSync - Headless-Statusbox für Hintergrund- und Dienstläufe.
"""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import ttk

class HeadlessStatusBox:
    """Optionale Statusbox für --nogui-Läufe ('x von y Adressen bearbeitet'), die nach Beenden automatisch schließt."""

    def __init__(self, title: str = "SokoIur NcSiSync – Status"):
        self.title = title
        self._queue: list[tuple[str, object]] = []
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._root: tk.Tk | None = None
        self._status_var: tk.StringVar | None = None
        self._detail_var: tk.StringVar | None = None
        self._pbar: ttk.Progressbar | None = None
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def _run_loop(self) -> None:
        try:
            root = tk.Tk()
            root.title(self.title)
            root.attributes("-topmost", True)
            root.resizable(False, False)
            w, h = 480, 130
            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()
            x = max(0, (sw - w) // 2)
            y = max(0, (sh - h) // 2)
            root.geometry(f"{w}x{h}+{x}+{y}")

            frm = ttk.Frame(root, padding=14)
            frm.pack(fill=tk.BOTH, expand=True)

            self._status_var = tk.StringVar(value="0 von 0 Adressen bearbeitet")
            self._detail_var = tk.StringVar(value="Initialisiere...")

            ttk.Label(frm, textvariable=self._status_var, font=("Segoe UI", 10, "bold")).pack(anchor="w")
            self._pbar = ttk.Progressbar(frm, mode="determinate", maximum=100, value=0)
            self._pbar.pack(fill=tk.X, pady=(6, 6))
            ttk.Label(frm, textvariable=self._detail_var, font=("Segoe UI", 9), foreground="#334155").pack(anchor="w")

            self._root = root
            self._ready.set()

            def _poll() -> None:
                if self._closed.is_set():
                    try:
                        root.destroy()
                    except Exception:
                        pass
                    return
                with self._lock:
                    pending = list(self._queue)
                    self._queue.clear()
                for kind, payload in pending:
                    if kind == "update" and isinstance(payload, tuple):
                        done, total, detail = payload
                        if self._status_var is not None:
                            self._status_var.set(f"{done} von {total} Adressen bearbeitet")
                        if self._detail_var is not None:
                            self._detail_var.set(str(detail or ""))
                        if self._pbar is not None:
                            self._pbar.configure(maximum=max(1, int(total)), value=int(done))
                    elif kind == "close":
                        self._closed.set()
                        try:
                            root.destroy()
                        except Exception:
                            pass
                        return
                try:
                    root.after(50, _poll)
                except Exception:
                    pass

            root.after(50, _poll)
            root.mainloop()
        except Exception:
            self._ready.set()

    def update(self, done: int, total: int, detail: str = "") -> None:
        if self._closed.is_set():
            return
        with self._lock:
            self._queue.append(("update", (done, total, detail)))

    def close(self) -> None:
        if self._closed.is_set():
            return
        with self._lock:
            self._queue.append(("close", None))
        self._thread.join(timeout=2.0)


