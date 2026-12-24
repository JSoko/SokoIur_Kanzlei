# -*- coding: utf-8 -*-
# Datei: si/Akte/akte_spiegel_daemon.py
from __future__ import annotations

import argparse
import sys
import threading
import tkinter as tk
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from tkinter import scrolledtext, ttk

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
if _SI_CORE_DIR.exists() and str(_SI_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(_SI_CORE_DIR))
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from si_core import SiuManager, get_int_flexible, read_ini_safe
from si_core.akten_repo import (
    AKTEN_LOG_AUFBEWAHRUNG_TAGE,
    GesamtSpiegelBericht,
    bereinige_und_lese_fehlerlog,
    ermittle_akten_spiegel_log_pfad,
    schreibe_fehler_in_log,
    spiegle_alle_bereiche_nach_postgres,
)
from si_core.fibu_repo import lade_db_config_aus_siu


@dataclass
class SpiegelLaufStatus:
    status_text: str = "Bereit (nur manueller Abgleich MDB <-> PostgreSQL)"
    letzter_lauf_zeit: str = "-"
    letztes_ergebnis: str = "Noch kein manueller Spiegellauf ausgeführt."
    letzte_fehler: list[str] = field(default_factory=list)


def _log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def _lese_netz_aktenindex(netz_siu: Path) -> int:
    if not netz_siu.exists():
        return 0
    cp = read_ini_safe(netz_siu)
    return get_int_flexible(cp, "Aktenindex", "letzte", 0)


def _formatiere_ergebnis(bericht: GesamtSpiegelBericht, idx: int) -> str:
    details = (
        f"Gesamt: {bericht.gesamt_sync} "
        f"(Akten: {bericht.akten_sync}, Adressen: {bericht.adressen_sync}, "
        f"WV: {bericht.wiedervorlagen_sync}, Fibu: {bericht.fibu_sync}) | "
        f"Konflikte: {bericht.konflikte} | [Aktenindex] letzte: {idx}"
    )
    if bericht.fehler:
        return f"{details} | Letzter Fehler: {bericht.fehler[-1]}"
    return f"{details} | Fehler: keine"


def _einmal_spiegeln(status: SpiegelLaufStatus, lock: threading.Lock) -> int:
    siu = SiuManager()
    siu.reload()

    if siu.offline_aktiv:
        with lock:
            status.status_text = "Offline (manueller Spiegel inaktiv)"
            status.letztes_ergebnis = "Offlinemodus aktiv – kein MDB/PostgreSQL-Spiegel."
        _log("Offlinemodus aktiv: Manueller Spiegel wird nicht ausgeführt.")
        return 0

    db_cfg = lade_db_config_aus_siu(siu)
    netz_pfad = Path(db_cfg.effektiver_netz_pfad) if hasattr(db_cfg, "effektiver_netz_pfad") else siu.pfad_netz
    log_pfad = ermittle_akten_spiegel_log_pfad(siu)
    akt_idx = _lese_netz_aktenindex(netz_pfad / "netz.siu")

    with lock:
        status.status_text = "Spiegelt MDB <-> PostgreSQL..."

    bericht = spiegle_alle_bereiche_nach_postgres(siu=siu, cfg=db_cfg, offline_modus=False)
    jetzt_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")

    if bericht.fehler:
        schreibe_fehler_in_log(log_pfad, bericht.fehler, tage=AKTEN_LOG_AUFBEWAHRUNG_TAGE)

    with lock:
        status.letzter_lauf_zeit = jetzt_str
        status.letzte_fehler = list(bericht.fehler)
        status.letztes_ergebnis = _formatiere_ergebnis(bericht, akt_idx)
        status.status_text = (
            "Abgeschlossen mit Konflikten/Fehlern (Wartet auf manuellen Start)"
            if bericht.fehler
            else "Abgeschlossen (Wartet auf manuellen Start)"
        )

    _log(_formatiere_ergebnis(bericht, akt_idx))
    for err in bericht.fehler:
        _log(f"WARNUNG: {err}")

    return 0 if not bericht.fehler else 1


def _starte_gui(
    status: SpiegelLaufStatus,
    lock: threading.Lock,
    stop_event: threading.Event,
) -> int:
    root = tk.Tk()
    root.title("SokoIur – Manueller MDB <-> PostgreSQL Spiegel")
    root.geometry("820x460")

    frm = ttk.Frame(root, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)
    frm.rowconfigure(3, weight=1)

    v_status = tk.StringVar(value=status.status_text)
    v_zeit = tk.StringVar(value=status.letzter_lauf_zeit)
    v_erg = tk.StringVar(value=status.letztes_ergebnis)
    v_logpfad = tk.StringVar(value="")

    ttk.Label(frm, text="Aktueller Status:", font=("Segoe UI", 10, "bold")).grid(row=0, column=0, sticky="w", pady=3)
    ttk.Label(frm, textvariable=v_status).grid(row=0, column=1, sticky="w", pady=3)

    ttk.Label(frm, text="Letzter Lauf:", font=("Segoe UI", 10, "bold")).grid(row=1, column=0, sticky="w", pady=3)
    ttk.Label(frm, textvariable=v_zeit).grid(row=1, column=1, sticky="w", pady=3)

    ttk.Label(frm, text="Letztes Ergebnis:", font=("Segoe UI", 10, "bold")).grid(row=2, column=0, sticky="w", pady=3)
    ttk.Label(frm, textvariable=v_erg, wraplength=620).grid(row=2, column=1, sticky="w", pady=3)

    lf_log = ttk.LabelFrame(frm, text=f"Fehlerprotokoll (letzte {AKTEN_LOG_AUFBEWAHRUNG_TAGE} Tage)", padding=8)
    lf_log.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=(8, 8))
    lf_log.columnconfigure(0, weight=1)
    lf_log.rowconfigure(1, weight=1)

    ttk.Label(lf_log, textvariable=v_logpfad, foreground="#475569").grid(row=0, column=0, sticky="w", pady=(0, 4))
    txt_log = scrolledtext.ScrolledText(lf_log, height=10, wrap="word", font=("Consolas", 9), state="disabled")
    txt_log.grid(row=1, column=0, sticky="nsew")

    def log_aktualisieren() -> None:
        siu = SiuManager()
        siu.reload()
        lp = ermittle_akten_spiegel_log_pfad(siu)
        v_logpfad.set(f"Logdatei: {lp}")
        zeilen = bereinige_und_lese_fehlerlog(lp, tage=AKTEN_LOG_AUFBEWAHRUNG_TAGE)
        txt_log.configure(state="normal")
        txt_log.delete("1.0", tk.END)
        txt_log.insert("1.0", "\n".join(zeilen) if zeilen else "Keine Fehler in den letzten 10 Tagen.")
        txt_log.configure(state="disabled")

    def jetzt_spiegeln_klick() -> None:
        def _run() -> None:
            _einmal_spiegeln(status, lock)
            if root.winfo_exists():
                root.after(0, log_aktualisieren)

        threading.Thread(target=_run, daemon=True).start()

    def ui_tick() -> None:
        with lock:
            v_status.set(status.status_text)
            v_zeit.set(status.letzter_lauf_zeit)
            v_erg.set(status.letztes_ergebnis)
        if root.winfo_exists():
            root.after(500, ui_tick)

    def on_close() -> None:
        stop_event.set()
        root.destroy()

    btns = ttk.Frame(frm)
    btns.grid(row=4, column=0, columnspan=2, sticky="ew")
    ttk.Button(btns, text="Jetzt spiegeln", command=jetzt_spiegeln_klick).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(btns, text="Log (10 Tage) neu laden", command=log_aktualisieren).pack(side=tk.LEFT)
    ttk.Button(btns, text="Schließen", command=on_close).pack(side=tk.RIGHT)

    root.protocol("WM_DELETE_WINDOW", on_close)
    log_aktualisieren()
    ui_tick()
    root.mainloop()
    stop_event.set()
    return 0


def run_daemon(
    intervall_sek: float = 0.0,
    einmalig: bool = True,
    debounce_sek: float = 0.0,
    mit_gui: bool = False,
) -> int:
    _ = (intervall_sek, debounce_sek)
    status = SpiegelLaufStatus()
    lock = threading.Lock()
    stop_event = threading.Event()

    if mit_gui:
        return _starte_gui(status, lock, stop_event)

    return _einmal_spiegeln(status, lock)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SokoIur Manueller Spiegel (MDB <-> PostgreSQL)")
    parser.add_argument("--once", action="store_true", help="Manuellen Spiegellauf einmalig ausführen und beenden")
    parser.add_argument("--gui", action="store_true", help="Fenster für manuellen Spiegelstart und Log anzeigen")
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args(sys.argv[1:])
    return run_daemon(einmalig=True, mit_gui=args.gui)


if __name__ == "__main__":
    sys.exit(main())
