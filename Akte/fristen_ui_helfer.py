# -*- coding: utf-8 -*-
"""Gemeinsame Tkinter-UI-Helfer und Start-Cache für SokoIur Fristen."""
from __future__ import annotations

import calendar
import json
import os
import platform
import socket
import subprocess
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import ttk

from si_core import (
    STANDARD_ARCHIV_MONATE,
    WV_TYP_SYMBOLE,
    WiedervorlageEintrag,
    ist_eintrag_im_erledigt_zeitraum,
    parse_wv_datum_flexibel,
    standard_archiv_stichtag_monate,
)

TYP_SYMBOLE_ALLGEMEIN: dict[str, str] = dict(WV_TYP_SYMBOLE)


def typ_als_symbol(typ_wert: str) -> str:
    raw = (typ_wert or "").strip()
    if not raw:
        return ""
    return TYP_SYMBOLE_ALLGEMEIN.get(raw.lower(), raw)


def layout_zeile_umbrechend(
    parent: tk.Widget,
    widgets: list[tk.Widget],
    pad_x: int = 4,
    pad_y: int = 3,
) -> None:
    state = {"last_w": -1, "scheduled": False}

    def _apply_layout() -> None:
        state["scheduled"] = False
        if not parent.winfo_exists():
            return
        avail_w = int(parent.winfo_width())
        if avail_w <= 1:
            avail_w = int(parent.winfo_reqwidth())
        if avail_w <= 1:
            return
        if abs(avail_w - state["last_w"]) < 6:
            return
        state["last_w"] = avail_w

        parent.update_idletasks()
        rows: list[list[tuple[tk.Widget, int]]] = [[]]
        cur_w = 0

        for w in widgets:
            if not w.winfo_exists():
                continue
            req_w = int(w.winfo_reqwidth()) + pad_x * 2
            if rows[-1] and (cur_w + req_w > avail_w):
                rows.append([])
                cur_w = 0
            rows[-1].append((w, req_w))
            cur_w += req_w

        row_h = max(
            (int(w.winfo_reqheight()) for line in rows for w, _ in line),
            default=24,
        )
        for r_idx, row_items in enumerate(rows):
            x_pos = 0
            y_pos = r_idx * (row_h + pad_y * 2) + pad_y
            for w, span_w in row_items:
                w.place(x=x_pos + pad_x, y=y_pos, width=max(1, span_w - pad_x * 2), height=row_h)
                x_pos += span_w

        total_h = len(rows) * (row_h + pad_y * 2)
        parent.configure(height=max(28, total_h))

    def _on_configure(_event=None) -> None:
        if not state["scheduled"] and parent.winfo_exists():
            state["scheduled"] = True
            parent.after_idle(_apply_layout)

    parent.bind("<Configure>", _on_configure, add="+")
    parent.after_idle(_apply_layout)


class SingleInstanceFristenGuard:
    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._srv_sock: socket.socket | None = None
        self._port: int = 0

    def try_acquire_or_focus_existing(self, on_activate_akte, akte: str = "") -> bool:
        existing = self._read_lock()
        if existing:
            pid = existing.get("pid")
            port = existing.get("port")
            if self._is_pid_running(pid) and isinstance(port, int) and port > 0:
                if self._send_focus_signal(port, akte=akte):
                    return False
        return self._start_listener(on_activate_akte)

    def _read_lock(self) -> dict | None:
        if not self.lock_path.exists():
            return None
        try:
            data = json.loads(self.lock_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    @staticmethod
    def _is_pid_running(pid: object) -> bool:
        if not isinstance(pid, int) or pid <= 0:
            return False
        if platform.system() == "Windows":
            try:
                out = subprocess.check_output(
                    ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                )
                return str(pid) in out
            except Exception:
                return False
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    @staticmethod
    def _send_focus_signal(port: int, akte: str = "") -> bool:
        try:
            payload = json.dumps({"cmd": "focus", "akte": akte}, ensure_ascii=False).encode("utf-8")
            with socket.create_connection(("127.0.0.1", port), timeout=0.6) as sock:
                sock.sendall(payload)
            return True
        except OSError:
            return False

    def _start_listener(self, on_activate_akte) -> bool:
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            srv.listen(4)
            srv.settimeout(0.5)
            self._srv_sock = srv
            self._port = int(srv.getsockname()[1])

            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            self.lock_path.write_text(
                json.dumps({"pid": os.getpid(), "port": self._port}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            return True

        def _accept_loop() -> None:
            while self._srv_sock is not None:
                try:
                    conn, _addr = self._srv_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    raw = conn.recv(4096).decode("utf-8", errors="ignore").strip()
                    akte_val = ""
                    if raw.startswith("{"):
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            akte_val = str(parsed.get("akte") or "").strip()
                    if callable(on_activate_akte):
                        on_activate_akte(akte_val)
                except Exception:
                    pass
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass

        threading.Thread(target=_accept_loop, daemon=True).start()
        return True

    def release(self) -> None:
        if self._srv_sock is not None:
            try:
                self._srv_sock.close()
            except Exception:
                pass
            self._srv_sock = None
        try:
            if self.lock_path.exists():
                cur = self._read_lock()
                if not cur or cur.get("pid") == os.getpid():
                    self.lock_path.unlink()
        except Exception:
            pass


class HoverTooltip:
    def __init__(self, widget: tk.Widget, text: str, delay_ms: int = 450) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip_win: tk.Toplevel | None = None
        self.widget.bind("<Enter>", self._schedule, add="+")
        self.widget.bind("<Leave>", self._hide, add="+")
        self.widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._hide()
        if self.widget.winfo_exists():
            self._after_id = self.widget.after(self.delay_ms, self._show)

    def _show(self) -> None:
        self._after_id = None
        if not self.widget.winfo_exists() or self._tip_win is not None:
            return
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        win = tk.Toplevel(self.widget)
        win.wm_overrideredirect(True)
        win.wm_geometry(f"+{x}+{y}")
        lbl = tk.Label(
            win,
            text=self.text,
            justify=tk.LEFT,
            background="#fffbeb",
            foreground="#1e293b",
            relief=tk.SOLID,
            borderwidth=1,
            padx=6,
            pady=4,
            font=("Segoe UI", 9),
        )
        lbl.pack()
        self._tip_win = win

    def _hide(self, _event=None) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except Exception:
                pass
            self._tip_win = None


class DatumPickerPopup:
    WOCHENTAGE = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
    MONATE = (
        "Januar", "Februar", "März", "April", "Mai", "Juni",
        "Juli", "August", "September", "Oktober", "November", "Dezember",
    )

    def __init__(self, parent: tk.Widget, target_var: tk.StringVar, anchor_widget: tk.Widget) -> None:
        self.parent = parent
        self.target_var = target_var
        self.anchor_widget = anchor_widget
        self._closed = False

        parsed_dt, _ = parse_wv_datum_flexibel(target_var.get().strip())
        base_dt = parsed_dt or datetime.now()
        self.year = base_dt.year
        self.month = base_dt.month
        self.selected_day = base_dt.day

        self.win = tk.Toplevel(parent)
        self.win.withdraw()
        self.win.wm_overrideredirect(True)
        try:
            self.win.transient(parent.winfo_toplevel())
        except Exception:
            pass

        self.frm = ttk.Frame(self.win, padding=8, relief=tk.SOLID, borderwidth=1)
        self.frm.pack(fill=tk.BOTH, expand=True)

        nav = ttk.Frame(self.frm)
        nav.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(nav, text="◀", width=3, command=self._prev_month).pack(side=tk.LEFT)
        self.lbl_monat = ttk.Label(nav, text="", anchor="center", font=("Segoe UI", 9, "bold"))
        self.lbl_monat.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(nav, text="▶", width=3, command=self._next_month).pack(side=tk.RIGHT)

        self.grid_frm = ttk.Frame(self.frm)
        self.grid_frm.pack(fill=tk.BOTH, expand=True)

        bot = ttk.Frame(self.frm)
        bot.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(bot, text="Heute", command=self._waehle_heute).pack(side=tk.LEFT)
        ttk.Button(bot, text="Schließen", command=self.close).pack(side=tk.RIGHT)

        self._render_kalender()
        self.win.update_idletasks()

        w_pop = max(250, int(self.win.winfo_reqwidth()))
        h_pop = max(235, int(self.win.winfo_reqheight()))
        x = int(anchor_widget.winfo_rootx())
        y = int(anchor_widget.winfo_rooty()) + int(anchor_widget.winfo_height()) + 2
        sw = int(self.win.winfo_screenwidth())
        sh = int(self.win.winfo_screenheight())
        if x + w_pop > sw:
            x = max(0, sw - w_pop)
        if y + h_pop > sh:
            y = max(0, int(anchor_widget.winfo_rooty()) - h_pop - 2)
        self.win.geometry(f"{w_pop}x{h_pop}+{x}+{y}")

        self.win.deiconify()
        self.win.lift()
        self.win.focus_set()

        self.win.bind("<Escape>", lambda _e: self.close())
        self.win.bind("<FocusOut>", self._on_focus_out)

    def _on_focus_out(self, _event=None) -> None:
        if self._closed or not self.win.winfo_exists():
            return
        self.win.after(80, self._check_focus_left)

    def _check_focus_left(self) -> None:
        if self._closed or not self.win.winfo_exists():
            return
        try:
            focused = self.win.focus_get()
        except Exception:
            focused = None
        if focused is None:
            self.close()
            return
        cur: tk.Widget | None = focused
        while cur is not None:
            if cur is self.win:
                return
            parent_name = cur.winfo_parent()
            cur = cur._nametowidget(parent_name) if parent_name else None
        self.close()

    def _prev_month(self) -> None:
        if self.month == 1:
            self.month = 12
            self.year -= 1
        else:
            self.month -= 1
        self._render_kalender()

    def _next_month(self) -> None:
        if self.month == 12:
            self.month = 1
            self.year += 1
        else:
            self.month += 1
        self._render_kalender()

    def _waehle_heute(self) -> None:
        heute = datetime.now()
        self._setze_datum(heute.year, heute.month, heute.day)

    def _setze_datum(self, jahr: int, monat: int, tag: int) -> None:
        try:
            chosen = datetime(jahr, monat, tag)
        except ValueError:
            return
        self.target_var.set(chosen.strftime("%d.%m.%Y"))
        self.close()

    def _render_kalender(self) -> None:
        for child in self.grid_frm.winfo_children():
            child.destroy()

        self.lbl_monat.config(text=f"{self.MONATE[self.month - 1]} {self.year}")

        for col_i, wt in enumerate(self.WOCHENTAGE):
            ttk.Label(self.grid_frm, text=wt, anchor="center", foreground="#475569").grid(
                row=0, column=col_i, padx=1, pady=1, sticky="nsew"
            )

        cal = calendar.Calendar(firstweekday=0)
        for row_i, week in enumerate(cal.monthdayscalendar(self.year, self.month), start=1):
            for col_i, day_num in enumerate(week):
                if day_num == 0:
                    ttk.Label(self.grid_frm, text="", width=3).grid(row=row_i, column=col_i, padx=1, pady=1)
                else:
                    btn = tk.Button(
                        self.grid_frm,
                        text=str(day_num),
                        width=3,
                        relief=tk.FLAT,
                        background="#e0f2fe" if day_num == self.selected_day else "#ffffff",
                        command=lambda d=day_num: self._setze_datum(self.year, self.month, d),
                    )
                    btn.grid(row=row_i, column=col_i, padx=1, pady=1, sticky="nsew")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.win.winfo_exists():
                self.win.destroy()
        except Exception:
            pass


class FristenStartCache:
    def __init__(self, cache_path: Path) -> None:
        self.cache_path = cache_path
        self._last_sig: tuple[int, tuple[tuple[int, str, str], ...]] | None = None

    def laden(
        self,
        *,
        include_archiv: bool = True,
        archiv_monate: int = STANDARD_ARCHIV_MONATE,
    ) -> list[WiedervorlageEintrag]:
        if not self.cache_path.exists():
            return []
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            items = [WiedervorlageEintrag.from_dict(row) for row in raw if isinstance(row, dict)]
            if not include_archiv:
                stichtag = standard_archiv_stichtag_monate(archiv_monate)
                items = [x for x in items if ist_eintrag_im_erledigt_zeitraum(x, stichtag)]
            return items
        except Exception:
            return []

    def speichern(self, items: list[WiedervorlageEintrag]) -> None:
        try:
            sig = (
                len(items),
                tuple(
                    (
                        int(it.id),
                        str(it.datum_serial or ""),
                        str(it.erledigt_serial or ""),
                    )
                    for it in items
                ),
            )
            if sig == self._last_sig and self.cache_path.exists():
                return
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = [it.to_dict() for it in items]
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
            os.replace(tmp, self.cache_path)
            self._last_sig = sig
        except Exception:
            pass