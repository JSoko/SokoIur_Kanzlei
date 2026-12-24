# -*- coding: utf-8 -*-
r"""
UI-Dialog für den Markdown-zu-Word-Konverter in SokoIur Akte.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from si_core.markdown_word import kopiere_markdown_fuer_word_in_zwischenablage


class AkteMarkdownWordUiMixin:
    """Stellt das Fenster zum Einfügen von Markdown und Kopieren für Word bereit."""

    def dialog_markdown_word_konverter(self) -> None:
        """Öffnet den Markdown-Konverter zum direkten Kopieren formatierter Inhalte nach Word."""
        bestehend = getattr(self, "_win_markdown_word", None)
        if bestehend is not None:
            try:
                if bestehend.winfo_exists():
                    bestehend.deiconify()
                    bestehend.lift()
                    bestehend.focus_force()
                    return
            except tk.TclError:
                pass

        win = tk.Toplevel(self.root)
        self._win_markdown_word = win
        win.title("Markdown-Konverter für Word")
        win.transient(self.root)
        win.minsize(560, 400)
        if hasattr(self, "_positioniere_im_hauptfenster"):
            self._positioniere_im_hauptfenster(win, 780, 560)
        else:
            win.geometry("780x560")

        schriftart = getattr(getattr(self, "cfg", None), "schriftart", "Segoe UI")
        schriftgroesse = int(getattr(getattr(self, "cfg", None), "schriftgroesse", 10))

        frm = ttk.Frame(win, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        header = ttk.Frame(frm)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        header.columnconfigure(0, weight=1)

        ttk.Label(
            header,
            text="Markdown-Text einfügen oder eingeben (inkl. Überschriften, Listen, Fett/Kursiv und Tabellen):",
            font=(schriftart, schriftgroesse, "bold"),
        ).grid(row=0, column=0, sticky="w")

        def _aus_zwischenablage_einfuegen() -> None:
            try:
                clip = win.clipboard_get()
            except tk.TclError:
                messagebox.showinfo(
                    "Zwischenablage leer",
                    "Die Zwischenablage enthält aktuell keinen Text.",
                    parent=win,
                )
                return
            txt_md.delete("1.0", tk.END)
            txt_md.insert("1.0", clip)
            txt_md.focus_set()
            var_hinweis.set("Text aus der Zwischenablage eingefügt.")

        def _leeren() -> None:
            txt_md.delete("1.0", tk.END)
            txt_md.focus_set()
            var_hinweis.set("")

        top_btns = ttk.Frame(header)
        top_btns.grid(row=0, column=1, sticky="e")
        ttk.Button(top_btns, text="Aus Zwischenablage", command=_aus_zwischenablage_einfuegen).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(top_btns, text="Leeren", command=_leeren).pack(side=tk.LEFT)

        txt_md = tk.Text(
            frm,
            wrap="word",
            font=("Consolas", max(9, schriftgroesse)),
            background="#ffffff",
            foreground="#0f172a",
            undo=True,
            padx=8,
            pady=8,
        )
        sb_y = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=txt_md.yview)
        txt_md.configure(yscrollcommand=sb_y.set)
        txt_md.grid(row=1, column=0, sticky="nsew")
        sb_y.grid(row=1, column=1, sticky="ns")

        var_hinweis = tk.StringVar(
            value="Tipp: Nach Klick auf „Für Word kopieren“ im Word-Dokument einfach Strg+V drücken."
        )
        lbl_hinweis = ttk.Label(frm, textvariable=var_hinweis, foreground="#475569")
        lbl_hinweis.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 6))

        def _fuer_word_kopieren(_event=None) -> str | None:
            raw_md = txt_md.get("1.0", "end-1c")
            if not raw_md.strip():
                messagebox.showwarning(
                    "Kein Text vorhanden",
                    "Bitte fügen Sie zuerst einen Markdown-formatierten Text ein.",
                    parent=win,
                )
                txt_md.focus_set()
                return "break"
            try:
                kopiere_markdown_fuer_word_in_zwischenablage(
                    raw_md,
                    tk_widget=win,
                    schriftart="Calibri",
                    schriftgroesse_pt=11,
                )
            except Exception as exc:
                messagebox.showerror(
                    "Fehler beim Kopieren",
                    f"Der Text konnte nicht für Word in die Zwischenablage kopiert werden:\n{exc}",
                    parent=win,
                )
                return "break"

            msg = "Formatiert für Word in die Zwischenablage kopiert – jetzt in Word mit Strg+V einfügen."
            var_hinweis.set(msg)
            if hasattr(self, "var_status"):
                self.var_status.set(msg)
            return "break"

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(4, 0))

        btn_word = tk.Button(
            btn_bar,
            text="Für Word kopieren",
            bg="#1d4ed8",
            activebackground="#1e40af",
            fg="#ffffff",
            activeforeground="#ffffff",
            font=(schriftart, schriftgroesse, "bold"),
            relief=tk.RAISED,
            bd=1,
            padx=14,
            pady=4,
            cursor="hand2",
            command=_fuer_word_kopieren,
        )
        btn_word.pack(side=tk.LEFT)

        ttk.Button(btn_bar, text="Schließen", command=win.destroy).pack(side=tk.RIGHT)

        win.bind("<Control-Return>", _fuer_word_kopieren)
        win.bind("<Escape>", lambda _e: win.destroy())
        txt_md.focus_set()
