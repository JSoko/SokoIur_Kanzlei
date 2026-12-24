# -*- coding: utf-8 -*-
"""
Bedarfsweiser Abgleich-Dialog fuer si_konfig (Dateibeschreibungen, Rollen/Form,
Spesen & Ablage-Historie) mit expliziter Konfliktabfrage (kein Hintergrund-Daemon).
"""
from __future__ import annotations

import os
import platform
import re
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from si_core import DbConfig, SiuManager
from si_core.akten_meta_abgleich import AbgleichEintrag, AktenMetadatenAbgleich


def _extrahierbare_siu_pfade_aus_fehler(exc: Exception, netz_pfad: Path | None = None) -> list[Path]:
    """Ermittelt moegliche *.siu-Dateipfade aus der Fehlermeldung."""
    msg = str(exc or "")
    rohe_treffer: list[str] = []

    for m in re.finditer(r"([A-Za-z]:[\\/][^\r\n\x22\x27<>|]+?\.siu)", msg, flags=re.IGNORECASE):
        rohe_treffer.append(m.group(1).strip())
    for m in re.finditer(r"([^\s\r\n\x22\x27<>|]+?\.siu)", msg, flags=re.IGNORECASE):
        rohe_treffer.append(m.group(1).strip())

    kandidaten: list[Path] = []
    gesehen: set[str] = set()
    for raw in rohe_treffer:
        for base in ([None] + ([Path(netz_pfad), Path(netz_pfad) / "Akten" / "Daten"] if netz_pfad else [])):
            cand = Path(raw) if base is None else (base / raw.lstrip("\\/"))
            key = str(cand).lower()
            if key not in gesehen:
                gesehen.add(key)
                kandidaten.append(cand)
    return kandidaten


def _oeffne_siu_bei_parsing_fehler(
    parent: tk.Misc,
    exc: Exception,
    netz_pfad: Path | None = None,
) -> Path | None:
    """Oeffnet bei einem Source Parsing Error rund um eine *.siu-Datei die betroffene Datei."""
    msg = str(exc or "")
    low = msg.lower()
    if "source parsing error" not in low and ".siu" not in low:
        return None

    for cand in _extrahierbare_siu_pfade_aus_fehler(exc, netz_pfad=netz_pfad):
        try:
            if cand.exists() and cand.is_file():
                if platform.system() == "Windows":
                    os.startfile(str(cand))  # type: ignore[attr-defined]
                else:
                    subprocess.Popen(["xdg-open", str(cand)])
                return cand
        except Exception:
            continue
    return None


def _frage_konflikte_im_dialog(
    parent: tk.Misc,
    konflikte: list[AbgleichEintrag],
) -> dict[str, str] | None:
    if not konflikte:
        return {}

    entscheidungen: dict[str, str] = {k.schluessel: "skip" for k in konflikte}
    abgebrochen = {"cancel": False}
    idx_box = {"idx": 0}

    dlg = tk.Toplevel(parent)
    dlg.title("Konfliktabfrage – Dateibeschreibungen, Rollen/Form, Spesen & Ablage-Historie")
    dlg.transient(parent.winfo_toplevel())
    dlg.grab_set()
    dlg.geometry("740x390")

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(0, weight=1)
    frm.rowconfigure(2, weight=1)

    lbl_kopf = ttk.Label(frm, text="", font=("Segoe UI", 10, "bold"), wraplength=700)
    lbl_kopf.grid(row=0, column=0, sticky="w", pady=(0, 6))

    lbl_pfad = ttk.Label(frm, text="", foreground="#475569", wraplength=700)
    lbl_pfad.grid(row=1, column=0, sticky="w", pady=(0, 8))

    vergleich_frm = ttk.LabelFrame(frm, text="Abweichende Werte", padding=10)
    vergleich_frm.grid(row=2, column=0, sticky="nsew", pady=(0, 10))
    vergleich_frm.columnconfigure(1, weight=1)

    var_siu = tk.StringVar()
    var_db = tk.StringVar()
    ttk.Label(vergleich_frm, text="SIU-Datei:").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
    ttk.Entry(vergleich_frm, textvariable=var_siu, state="readonly").grid(row=0, column=1, sticky="ew", pady=4)
    ttk.Label(vergleich_frm, text="PostgreSQL:").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
    ttk.Entry(vergleich_frm, textvariable=var_db, state="readonly").grid(row=1, column=1, sticky="ew", pady=4)

    var_wahl = tk.StringVar(value="skip")
    radio_frm = ttk.Frame(frm)
    radio_frm.grid(row=3, column=0, sticky="w", pady=(0, 10))
    ttk.Radiobutton(radio_frm, text="Überspringen (sicher, nichts ändern)", variable=var_wahl, value="skip").pack(anchor="w")
    ttk.Radiobutton(radio_frm, text="SIU-Wert in PostgreSQL übernehmen", variable=var_wahl, value="siu").pack(anchor="w")
    ttk.Radiobutton(radio_frm, text="DB-Wert in SIU-Datei übernehmen", variable=var_wahl, value="db").pack(anchor="w")

    def _lade_konflikt(i: int) -> None:
        item = konflikte[i]
        lbl_kopf.configure(text=f"Konflikt {i + 1} von {len(konflikte)}: {item.beschreibung}")
        lbl_pfad.configure(text=f"SIU-Datei: {item.siu_pfad}")
        var_siu.set(item.siu_wert)
        var_db.set(item.db_wert)
        var_wahl.set(entscheidungen.get(item.schluessel, "skip"))

    def _weiter() -> None:
        cur_item = konflikte[idx_box["idx"]]
        entscheidungen[cur_item.schluessel] = var_wahl.get()
        if idx_box["idx"] + 1 < len(konflikte):
            idx_box["idx"] += 1
            _lade_konflikt(idx_box["idx"])
        else:
            dlg.destroy()

    def _alle_restlichen(wahl_wert: str) -> None:
        for j in range(idx_box["idx"], len(konflikte)):
            entscheidungen[konflikte[j].schluessel] = wahl_wert
        dlg.destroy()

    def _abbrechen() -> None:
        abgebrochen["cancel"] = True
        dlg.destroy()

    btn_row = ttk.Frame(frm)
    btn_row.grid(row=4, column=0, sticky="ew")
    ttk.Button(btn_row, text="Weiter", command=_weiter).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(btn_row, text="Alle restlichen: SIU -> DB", command=lambda: _alle_restlichen("siu")).pack(side=tk.LEFT, padx=3)
    ttk.Button(btn_row, text="Alle restlichen: DB -> SIU", command=lambda: _alle_restlichen("db")).pack(side=tk.LEFT, padx=3)
    ttk.Button(btn_row, text="Abbrechen", command=_abbrechen).pack(side=tk.RIGHT)

    dlg.protocol("WM_DELETE_WINDOW", _abbrechen)
    _lade_konflikt(0)
    parent.winfo_toplevel().wait_window(dlg)
    return None if abgebrochen["cancel"] else entscheidungen


def oeffne_akten_metadaten_abgleich_dialog(
    parent: tk.Misc,
    siu: SiuManager,
    db_cfg: DbConfig,
    netz_pfad: Path | None = None,
) -> None:
    dlg = tk.Toplevel(parent)
    dlg.title("Manueller Abgleich: Dateibeschreibungen, Rollen/Form, Spesen & Ablage-Historie")
    dlg.transient(parent.winfo_toplevel())
    dlg.grab_set()
    dlg.geometry("920x500")

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(0, weight=1)
    frm.rowconfigure(2, weight=1)

    var_az = tk.StringVar(value="")
    var_dok = tk.BooleanVar(value=True)
    var_rf = tk.BooleanVar(value=True)
    var_sp = tk.BooleanVar(value=True)
    var_ah = tk.BooleanVar(value=True)

    flt_frm = ttk.Frame(frm)
    flt_frm.grid(row=0, column=0, sticky="ew", pady=(0, 8))
    ttk.Label(flt_frm, text="Aktenzeichen (leer = alle):").pack(side=tk.LEFT, padx=(0, 6))
    ttk.Entry(flt_frm, textvariable=var_az, width=14).pack(side=tk.LEFT, padx=(0, 10))
    ttk.Checkbutton(flt_frm, text="Dateibeschreibungen", variable=var_dok).pack(side=tk.LEFT, padx=5)
    ttk.Checkbutton(flt_frm, text="Rollen / Fremdzeichen / Form", variable=var_rf).pack(side=tk.LEFT, padx=5)
    ttk.Checkbutton(flt_frm, text="Spesen (Kopien/Porto/Reisen)", variable=var_sp).pack(side=tk.LEFT, padx=5)
    ttk.Checkbutton(flt_frm, text="Ablage-Historie", variable=var_ah).pack(side=tk.LEFT, padx=5)

    tree = ttk.Treeview(
        frm,
        columns=("status", "bereich", "beschreibung", "siu", "db"),
        show="headings",
        selectmode="browse",
    )
    for cid, title, w in (
        ("status", "Status", 95),
        ("bereich", "Bereich", 135),
        ("beschreibung", "Eintrag", 260),
        ("siu", "SIU-Wert", 180),
        ("db", "DB-Wert", 180),
    ):
        tree.heading(cid, text=title)
        tree.column(cid, width=w, anchor="w")
    tree.grid(row=2, column=0, sticky="nsew", pady=(0, 8))

    var_info = tk.StringVar(value="Klicken Sie auf 'Vorschau prüfen', um Unterschiede zwischen SIU und PostgreSQL zu ermitteln.")
    ttk.Label(frm, textvariable=var_info, wraplength=880).grid(row=1, column=0, sticky="w", pady=(0, 6))

    akt_plan: list[AbgleichEintrag] = []

    def _vorschau_laden() -> bool:
        nonlocal akt_plan
        if not (var_dok.get() or var_rf.get() or var_sp.get() or var_ah.get()):
            messagebox.showwarning("Bereich wählen", "Bitte mindestens einen Bereich aktivieren.", parent=dlg)
            return False

        abgleich = AktenMetadatenAbgleich(siu=siu, db_cfg=db_cfg, netz_pfad=netz_pfad)
        plan: list[AbgleichEintrag] | None = None

        while True:
            try:
                plan = abgleich.ermittle_abgleichsplan(
                    az_filter=var_az.get().strip(),
                    include_dateibeschreibungen=var_dok.get(),
                    include_rollen_form=var_rf.get(),
                    include_spesen=var_sp.get(),
                    include_ablage_historie=var_ah.get(),
                )
                break
            except Exception as exc:
                geoeffnete_siu = _oeffne_siu_bei_parsing_fehler(dlg, exc, netz_pfad=netz_pfad)
                if geoeffnete_siu is not None:
                    messagebox.showerror(
                        "Fehler beim Lesen (*.siu geöffnet)",
                        f"{exc}\n\nDie betroffene Datei wurde geöffnet:\n{geoeffnete_siu}\n\n"
                        f"Bitte korrigieren und speichern Sie die Datei und klicken Sie danach auf OK, "
                        f"um die Prüfung fortzusetzen.",
                        parent=dlg,
                    )
                    try:
                        abgleich.ermittle_abgleichsplan(
                            az_filter=var_az.get().strip(),
                            include_dateibeschreibungen=var_dok.get(),
                            include_rollen_form=var_rf.get(),
                            include_spesen=var_sp.get(),
                            include_ablage_historie=var_ah.get(),
                        )
                    except Exception:
                        pass
                    continue

                messagebox.showerror("Fehler beim Lesen", str(exc), parent=dlg)
                return False

        assert plan is not None
        akt_plan = plan
        tree.delete(*tree.get_children())
        diffs = [e for e in plan if e.status != "gleich"]
        for i, e in enumerate(diffs):
            tree.insert("", tk.END, iid=str(i), values=(e.status, e.bereich, e.beschreibung, e.siu_wert, e.db_wert))

        n_siu = sum(1 for e in diffs if e.status == "nur_siu")
        n_db = sum(1 for e in diffs if e.status == "nur_db")
        n_konf = sum(1 for e in diffs if e.status == "konflikt")
        var_info.set(
            f"Geprüft: {len(plan)} Einträge | Abweichungen: {len(diffs)} "
            f"(Nur SIU: {n_siu}, Nur DB: {n_db}, Konflikte: {n_konf})"
        )
        return True

    def _abgleich_starten() -> None:
        nonlocal akt_plan
        if not akt_plan:
            if not _vorschau_laden():
                return
        if not akt_plan:
            return

        diffs = [e for e in akt_plan if e.status != "gleich"]
        if not diffs:
            messagebox.showinfo("Bereits aktuell", "Keine Abweichungen zwischen SIU und PostgreSQL gefunden.", parent=dlg)
            return

        konflikte = [e for e in diffs if e.status == "konflikt"]
        entscheidungen = _frage_konflikte_im_dialog(dlg, konflikte)
        if entscheidungen is None:
            return

        try:
            abgleich = AktenMetadatenAbgleich(siu=siu, db_cfg=db_cfg, netz_pfad=netz_pfad)
            erg = abgleich.fuehre_abgleich_aus(diffs, konflikt_entscheidungen=entscheidungen)
        except Exception as exc:
            messagebox.showerror("Fehler beim Abgleich", str(exc), parent=dlg)
            return

        hinweis = ""
        if erg.fehler:
            hinweis = "\n\nFehlerhinweise:\n- " + "\n- ".join(erg.fehler[:10])
        messagebox.showinfo(
            "Abgleich abgeschlossen",
            f"In PostgreSQL übernommen: {erg.uebernommen_in_db}\n"
            f"In SIU-Dateien übernommen: {erg.uebernommen_in_siu}\n"
            f"Konflikte gelöst: {erg.konflikte_geloest}\n"
            f"Übersprungen: {erg.uebersprungen}{hinweis}",
            parent=dlg,
        )
        _vorschau_laden()

    btn_frm = ttk.Frame(frm)
    btn_frm.grid(row=3, column=0, sticky="ew")
    ttk.Button(btn_frm, text="Vorschau prüfen", command=_vorschau_laden).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(btn_frm, text="Abgleich durchführen (mit Konfliktabfrage)", command=_abgleich_starten).pack(side=tk.LEFT)
    ttk.Button(btn_frm, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
