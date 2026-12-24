# -*- coding: utf-8 -*-
"""Wiederverwendbare UI-Bausteine (Tooltip, umbrechende Button-Leiste) für si_fenster."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any


class _HoverTooltip:
    def __init__(self, widget: tk.Widget, text: str, delay_ms: int = 350) -> None:
        self._widget = widget
        self._text = text
        self._delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip: tk.Toplevel | None = None
        self._widget.bind("<Enter>", self._on_enter, add="+")
        self._widget.bind("<Leave>", self._on_leave, add="+")
        self._widget.bind("<ButtonPress>", self._on_leave, add="+")

    def set_text(self, text: str) -> None:
        self._text = text

    def _on_enter(self, _event: Any = None) -> None:
        self._cancel_timer()
        try:
            self._after_id = self._widget.after(self._delay_ms, self._show)
        except Exception:
            pass

    def _on_leave(self, _event: Any = None) -> None:
        self._cancel_timer()
        self._hide()

    def _cancel_timer(self) -> None:
        if self._after_id is not None:
            try:
                self._widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        if self._tip is not None or not self._widget.winfo_exists():
            return
        try:
            x = int(self._widget.winfo_rootx()) + 8
            y = int(self._widget.winfo_rooty()) - 28
            if y < 0:
                y = int(self._widget.winfo_rooty()) + int(self._widget.winfo_height()) + 4

            tip = tk.Toplevel(self._widget)
            tip.wm_overrideredirect(True)
            try:
                tip.attributes("-topmost", True)
            except tk.TclError:
                pass
            tip.geometry(f"+{x}+{y}")

            lbl = tk.Label(
                tip,
                text=self._text,
                background="#fef9c3",
                foreground="#0f172a",
                relief=tk.SOLID,
                borderwidth=1,
                padx=6,
                pady=2,
                font=("Segoe UI", 9),
            )
            lbl.pack()
            self._tip = tip
        except Exception:
            self._hide()

    def _hide(self) -> None:
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None


class _UmbruchButtonLeiste(ttk.Frame):
    def __init__(self, master: tk.Misc, hgap: int = 4, vgap: int = 4, **kwargs: Any) -> None:
        super().__init__(master, **kwargs)
        self._hgap = hgap
        self._vgap = vgap
        self._items: list[tk.Widget] = []
        self._last_width: int = -1
        self._relayout_job: str | None = None
        self.bind("<Configure>", self._on_configure)

    def clear_and_set_buttons(self, widgets: list[tk.Widget]) -> None:
        for w in self._items:
            try:
                w.destroy()
            except Exception:
                pass
        self._items = list(widgets)
        self._plane_relayout()

    def _on_configure(self, event: tk.Event[Any]) -> None:
        if event.widget is self and event.width != self._last_width:
            self._last_width = event.width
            self._plane_relayout()

    def _plane_relayout(self) -> None:
        if self._relayout_job is not None:
            try:
                self.after_cancel(self._relayout_job)
            except Exception:
                pass
        self._relayout_job = self.after_idle(self.relayout)

    def relayout(self) -> None:
        self._relayout_job = None
        if not self.winfo_exists() or not self._items:
            return
        self.update_idletasks()
        avail_w = int(self.winfo_width())
        if avail_w <= 1:
            try:
                avail_w = max(1, int(self.master.winfo_width()) - 16)
            except Exception:
                avail_w = 300
        x = y = row_h = 0
        for widget in self._items:
            w = max(1, int(widget.winfo_reqwidth()))
            h = max(1, int(widget.winfo_reqheight()))
            if x > 0 and (x + w) > avail_w:
                x = 0
                y += row_h + self._vgap
                row_h = 0
            widget.place(x=x, y=y, width=w, height=h)
            x += w + self._hgap
            if h > row_h:
                row_h = h
        total_h = max(1, y + row_h)
        if int(self.winfo_reqheight()) != total_h:
            self.configure(height=total_h)