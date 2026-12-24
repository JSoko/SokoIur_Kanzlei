# -*- coding: utf-8 -*-
r"""
Hilfe- und Markdown-Dokumentations-Mixin für SokoIur Akte.
"""
# Datei: si/Akte/akte_doku_dialoge_ui.py
from __future__ import annotations

import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk

from si_core.markdown_tk import (
    drucke_markdown_dokument,
    lade_markdown_schrift_einstellungen,
    oeffne_markdown_schrift_dialog,
    oeffne_markdown_suche_dialog,
    rendere_markdown_in_tk_text,
)
from si_core.siu_io import get_bundled_resource

_AKTE_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _AKTE_DIR.parent


class AkteDokuDialogeUiMixin:
    """Mixin für HTML-Hilfe sowie Markdown-Viewer für Changelog und Kommandozeile."""

    def _hilfe_oeffnen(self, _event=None) -> None:
        cand = get_bundled_resource(self.HELP_REL_PATH, extra_dirs=[_AKTE_DIR, _PROJECT_ROOT])
        if cand and cand.exists():
            webbrowser.open(cand.resolve().as_uri())

    def _finde_md_datei(self, dateiname: str) -> Path | None:
        cand = get_bundled_resource(dateiname, extra_dirs=[_AKTE_DIR, _PROJECT_ROOT])
        if cand and cand.exists():
            return cand

        extra_candidates: list[Path] = [
            Path.cwd() / dateiname,
            _PROJECT_ROOT / dateiname,
            _PROJECT_ROOT / "Akte" / dateiname,
        ]
        pfad_prog = getattr(getattr(self, "cfg", None), "pfad_prog", None)
        if pfad_prog:
            extra_candidates.extend([
                Path(pfad_prog) / dateiname,
                Path(pfad_prog).parent / dateiname,
            ])

        for p in extra_candidates:
            try:
                if p.exists() and p.is_file():
                    return p
            except OSError:
                continue
        return None

    def _markdown_datei_anzeigen(self, fenstertitel: str, dateiname: str) -> None:
        pfad = self._finde_md_datei(dateiname)
        if pfad is None:
            messagebox.showwarning(
                fenstertitel,
                f"Die Datei '{dateiname}' wurde nicht gefunden.",
                parent=self.root,
            )
            return

        try:
            inhalt = pfad.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            inhalt = pfad.read_text(encoding="cp1252", errors="replace")
        except OSError as exc:
            messagebox.showerror(
                fenstertitel,
                f"Die Datei '{pfad}' konnte nicht gelesen werden:\n{exc}",
                parent=self.root,
            )
            return

        win = tk.Toplevel(self.root)
        win.title(f"{fenstertitel} – {pfad.name}")
        win.transient(self.root)
        self._positioniere_im_hauptfenster(win, 780, 560)

        frm = ttk.Frame(win, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        def_fam = str(getattr(getattr(self, "cfg", None), "schriftart", "Segoe UI") or "Segoe UI")
        def_sz = max(9, int(self.cfg.schriftgroesse))
        schrift_art, schrift_groesse = lade_markdown_schrift_einstellungen(
            default_schriftart=def_fam,
            default_schriftgroesse=def_sz,
        )

        md_kopf = ttk.Frame(frm)
        md_kopf.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        md_kopf.columnconfigure(0, weight=1)
        ttk.Label(md_kopf, text=str(pfad), foreground="#475569").grid(row=0, column=0, sticky="w")
        btn_suche_md = ttk.Button(md_kopf, text="🔍", width=3, command=lambda: oeffne_markdown_suche_dialog(win, txt, titel=f"Suchen – {pfad.name}"))
        btn_suche_md.grid(row=0, column=1, sticky="e", padx=(0, 4))
        btn_schrift_md = ttk.Button(md_kopf, text="⚙", width=3)
        btn_schrift_md.grid(row=0, column=2, sticky="e")
        win.bind("<Control-f>", lambda _e: (oeffne_markdown_suche_dialog(win, txt, titel=f"Suchen – {pfad.name}"), "break")[1])
        win.bind("<Control-F>", lambda _e: (oeffne_markdown_suche_dialog(win, txt, titel=f"Suchen – {pfad.name}"), "break")[1])
        txt = tk.Text(
            frm,
            wrap="word",
            font=(schrift_art, schrift_groesse),
            background="#f8fafc",
            padx=10,
            pady=8,
        )
        rendere_markdown_in_tk_text(
            txt,
            inhalt,
            schriftart=schrift_art,
            schriftgroesse=schrift_groesse,
            mono_schriftart="Consolas",
            disable_after=True,
        )

        def _schrift_einstellen_md() -> None:
            nonlocal schrift_art, schrift_groesse
            res = oeffne_markdown_schrift_dialog(
                win,
                aktuelle_schriftart=schrift_art,
                aktuelle_schriftgroesse=schrift_groesse,
            )
            if res is not None:
                schrift_art, schrift_groesse = res
                rendere_markdown_in_tk_text(
                    txt,
                    inhalt,
                    schriftart=schrift_art,
                    schriftgroesse=schrift_groesse,
                    mono_schriftart="Consolas",
                    disable_after=True,
                )

        btn_schrift_md.configure(command=_schrift_einstellen_md)

        sb_y = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=txt.yview)
        txt.configure(yscrollcommand=sb_y.set)
        txt.grid(row=1, column=0, sticky="nsew")
        sb_y.grid(row=1, column=1, sticky="ns")

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(
            btn_bar,
            text="Drucken",
            command=lambda: drucke_markdown_dokument(
                inhalt,
                titel=f"{fenstertitel} - {pfad.name}",
                parent=win,
                schriftart=schrift_art,
                schriftgroesse_pt=schrift_groesse,
            ),
        ).pack(side=tk.LEFT)
        ttk.Button(btn_bar, text="Schließen", command=win.destroy).pack(side=tk.RIGHT)

        win.bind("<Escape>", lambda _e: win.destroy())

    def _kommandozeile_oeffnen(self, _event=None) -> None:
        self._markdown_datei_anzeigen("Kommandozeile", self.CLI_DOC_MD_FILE)

    def _aenderungen_oeffnen(self, _event=None) -> None:
        self._markdown_datei_anzeigen("Änderungen", self.CHANGELOG_MD_FILE)
