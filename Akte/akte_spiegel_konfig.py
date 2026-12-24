# -*- coding: utf-8 -*-
"""Einrichtung des Spiegeldämons"""

# Datei: si/Akte/akte_spiegel_konfig.py
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

from si_core import SiuManager, get_int_flexible, read_ini_safe, write_ini_cp1252
from si_core.akten_repo import (
    AKTEN_LOG_AUFBEWAHRUNG_TAGE,
    bereinige_und_lese_fehlerlog,
    ermittle_akten_spiegel_log_pfad,
)


def lade_spiegel_einstellungen(siu: SiuManager) -> dict[str, object]:
    netz_file = Path(siu.pfad_netz) / "netz.siu"
    cp = read_ini_safe(netz_file)
    arbeitsplaetze = ""
    for sec in cp.sections():
        if sec.lower() == "aktenspiegel":
            for k, v in cp.items(sec):
                if k.lower() in ("arbeitsplaetze", "hosts", "rechner"):
                    arbeitsplaetze = str(v).strip()
                    break
    return {
        "intervall": max(1, get_int_flexible(cp, "AktenSpiegel", "IntervallSek", 10)),
        "debounce": max(0, get_int_flexible(cp, "AktenSpiegel", "DebounceSek", 1)),
        "log_tage": max(1, get_int_flexible(cp, "AktenSpiegel", "LogTage", AKTEN_LOG_AUFBEWAHRUNG_TAGE)),
        "arbeitsplaetze": arbeitsplaetze,
        "ping_intervall": max(10, get_int_flexible(cp, "AktenSpiegel", "PingIntervallSek", 300)),
    }


def speichere_spiegel_einstellungen(
    siu: SiuManager,
    intervall: int,
    debounce: int,
    log_tage: int,
    arbeitsplaetze: str = "",
    ping_intervall: int = 300,
) -> Path:
    netz_file = Path(siu.pfad_netz) / "netz.siu"
    cp = read_ini_safe(netz_file)
    if not cp.has_section("AktenSpiegel"):
        cp.add_section("AktenSpiegel")
    cp.set("AktenSpiegel", "IntervallSek", str(max(1, int(intervall))))
    cp.set("AktenSpiegel", "DebounceSek", str(max(0, int(debounce))))
    cp.set("AktenSpiegel", "LogTage", str(max(1, int(log_tage))))
    cp.set(
        "AktenSpiegel",
        "Arbeitsplaetze",
        ";".join(p.strip() for p in (arbeitsplaetze or "").replace(",", ";").split(";") if p.strip()),
    )
    cp.set("AktenSpiegel", "PingIntervallSek", str(max(10, int(ping_intervall))))
    write_ini_cp1252(netz_file, cp)
    return netz_file


def oeffne_spiegel_logabruf_dialog(parent: tk.Misc, siu: SiuManager) -> None:
    cfg = lade_spiegel_einstellungen(siu)
    tage = int(cfg["log_tage"])
    log_pfad = ermittle_akten_spiegel_log_pfad(siu)

    dlg = tk.Toplevel(parent)
    dlg.title(f"Spiegel-Logabruf (Fehler der letzten {tage} Tage)")
    dlg.geometry("760x420")
    dlg.transient(parent)

    frm = ttk.Frame(dlg, padding=10)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(0, weight=1)
    frm.rowconfigure(1, weight=1)

    ttk.Label(frm, text=f"Logdatei: {log_pfad}").grid(row=0, column=0, sticky="w", pady=(0, 6))
    txt = scrolledtext.ScrolledText(frm, wrap="word", font=("Consolas", 9), state="disabled")
    txt.grid(row=1, column=0, sticky="nsew")

    def laden() -> None:
        zeilen = bereinige_und_lese_fehlerlog(log_pfad, tage=tage)
        txt.configure(state="normal")
        txt.delete("1.0", tk.END)
        txt.insert("1.0", "\n".join(zeilen) if zeilen else f"Keine Fehler in den letzten {tage} Tagen vorhanden.")
        txt.configure(state="disabled")

    def log_leeren() -> None:
        if not log_pfad.exists():
            return
        if messagebox.askyesno("Log leeren", "Gesamtes Fehlerprotokoll wirklich löschen?", parent=dlg):
            log_pfad.write_text("", encoding="utf-8")
            laden()

    btns = ttk.Frame(frm)
    btns.grid(row=2, column=0, sticky="ew", pady=(8, 0))
    ttk.Button(btns, text="Neu laden", command=laden).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(btns, text="Log leeren", command=log_leeren).pack(side=tk.LEFT)
    ttk.Button(btns, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)

    laden()
