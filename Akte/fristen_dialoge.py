# -*- coding: utf-8 -*-
"""CRUD- und Einstellungsdialoge für SokoIur Fristen."""
from __future__ import annotations

import calendar
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING

from si_core import (
    WV_TYPEN,
    WiedervorlageEintrag,
    datum_zu_wv_serial,
    finde_wv_typ_fuer_taste,
    parse_wv_datum_flexibel,
    standard_frist_datum_ein_monat,
)
from si_core.markdown_tk import (
    MarkdownAnsichtEditorWidget,
    drucke_markdown_dokument,
    lade_markdown_schrift_einstellungen,
    oeffne_markdown_schrift_dialog,
    oeffne_markdown_suche_dialog,
)

if TYPE_CHECKING:
    from .fristen import SokoIurFristenApp


def akte_programm_dialog(app: "SokoIurFristenApp") -> None:
    dlg = tk.Toplevel(app.root)
    dlg.title("Akte-Programm einstellen (lokal.siu)")
    dlg.transient(app.root)
    dlg.grab_set()
    app._positioniere_im_hauptfenster(dlg, 440, 210)

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)

    ttk.Label(
        frm,
        text="Welches Programm soll beim Öffnen einer Akte gestartet werden?",
        wraplength=410,
        justify=tk.LEFT,
    ).pack(anchor="w", pady=(0, 8))

    var_prog = tk.StringVar(value=app._normalisiere_akte_programm(app.akte_programm))
    ttk.Radiobutton(frm, text="aktes.exe (Python – Standard)", variable=var_prog, value="aktes.exe").pack(anchor="w", pady=2)
    ttk.Radiobutton(frm, text="Akte.exe (cX-Programm)", variable=var_prog, value="Akte.exe").pack(anchor="w", pady=2)

    def speichern_und_schliessen(_event=None):
        app.akte_programm = app._normalisiere_akte_programm(var_prog.get())
        app.speichere_akte_programm_einstellung()
        app._aktualisiere_statusleiste()
        dlg.destroy()
        return "break"

    btns = ttk.Frame(frm)
    btns.pack(fill=tk.X, side=tk.BOTTOM)
    ttk.Button(btns, text="Speichern", command=speichern_und_schliessen).pack(side=tk.LEFT)
    ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
    dlg.bind("<Return>", speichern_und_schliessen)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())


def darstellung_einstellungen_dialog(app: "SokoIurFristenApp") -> None:
    dlg = tk.Toplevel(app.root)
    dlg.title("Darstellung & Schriftart")
    dlg.transient(app.root)
    dlg.grab_set()
    app._positioniere_im_hauptfenster(dlg, 430, 215)

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)

    try:
        familien = sorted(set(tkfont.families(app.root)))
    except Exception:
        familien = []
    for fallback in ("Segoe UI", "Calibri", "Arial", "Tahoma", "Consolas"):
        if fallback not in familien:
            familien.append(fallback)

    var_fam = tk.StringVar(value=app.font_family)
    var_sz = tk.StringVar(value=str(app.font_size))
    var_pad = tk.StringVar(value=str(app.field_ipady))
    orig_fam, orig_sz, orig_pad = app.font_family, app.font_size, app.field_ipady

    def vorschau_anwenden(*_args) -> None:
        app.font_family = var_fam.get().strip() or app.DEFAULT_FONT_FAMILY
        try:
            sz_val = int(var_sz.get().strip())
            if 7 <= sz_val <= 28:
                app.font_size = sz_val
        except ValueError:
            pass
        try:
            pad_val = int(var_pad.get().strip())
            if 0 <= pad_val <= 14:
                app.field_ipady = pad_val
        except ValueError:
            pass
        app._font_anwenden()

    ttk.Label(frm, text="Schriftart:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=5)
    cb_fam = ttk.Combobox(frm, textvariable=var_fam, values=familien)
    cb_fam.grid(row=0, column=1, sticky="ew", pady=5)
    cb_fam.bind("<<ComboboxSelected>>", vorschau_anwenden)

    ttk.Label(frm, text="Schriftgröße:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=5)
    cb_sz = ttk.Combobox(frm, textvariable=var_sz, values=["8", "9", "10", "11", "12", "13", "14", "16", "18"], width=8)
    cb_sz.grid(row=1, column=1, sticky="w", pady=5)
    cb_sz.bind("<<ComboboxSelected>>", vorschau_anwenden)

    ttk.Label(frm, text="Zeilen-/Feldabstand:").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=5)
    cb_pad = ttk.Combobox(frm, textvariable=var_pad, values=["0", "1", "2", "3", "4", "6", "8"], width=8)
    cb_pad.grid(row=2, column=1, sticky="w", pady=5)
    cb_pad.bind("<<ComboboxSelected>>", vorschau_anwenden)

    def speichern_und_schliessen(_event=None):
        vorschau_anwenden()
        app.speichere_darstellung_einstellungen()
        dlg.destroy()
        return "break"

    def abbrechen(_event=None):
        app.font_family, app.font_size, app.field_ipady = orig_fam, orig_sz, orig_pad
        app._font_anwenden()
        dlg.destroy()
        return "break"

    btns = ttk.Frame(frm)
    btns.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(14, 0))
    ttk.Button(btns, text="Speichern", command=speichern_und_schliessen).pack(side=tk.LEFT)
    ttk.Button(btns, text="Abbrechen", command=abbrechen).pack(side=tk.RIGHT)
    dlg.bind("<Return>", speichern_und_schliessen)
    dlg.bind("<Escape>", abbrechen)


def filter_speichern_oder_bearbeiten_dialog(app: "SokoIurFristenApp") -> None:
    dlg = tk.Toplevel(app.root)
    dlg.title("Gespeicherte Suchfilter verwalten")
    dlg.transient(app.root)
    dlg.grab_set()
    app._positioniere_im_hauptfenster(dlg, 540, 390)

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)

    namen = sorted(app.gespeicherte_filter.keys())
    akt_name = app.var_gespeicherter_filter.get().strip()
    init_name = akt_name if akt_name in app.gespeicherte_filter else (namen[0] if namen else "Mein Filter")
    auswahl_var = tk.StringVar(value=init_name if namen else "")
    name_var = tk.StringVar(value=init_name)

    zeitraum_labels = [lbl for _key, lbl in app.ZEITRAUM_OPTIONEN]
    akt_zr_key = app._normalisiere_zeitraum_key(app.var_flt_zeitraum.get())
    zeitraum_var = tk.StringVar(value=app.ZEITRAUM_LABELS.get(akt_zr_key, "Alle"))

    typen_liste = list(WV_TYPEN)
    typ_vars: dict[str, tk.BooleanVar] = {typ: tk.BooleanVar(value=False) for typ in typen_liste}
    alle_typen_var = tk.BooleanVar(value=False)
    _syncing_typen = [False]

    def _aktualisiere_alle_checkbox() -> None:
        if _syncing_typen[0]:
            return
        _syncing_typen[0] = True
        try:
            alle_typen_var.set(all(v.get() for v in typ_vars.values()) if typ_vars else False)
        finally:
            _syncing_typen[0] = False

    def _on_alle_typen_toggle() -> None:
        if _syncing_typen[0]:
            return
        _syncing_typen[0] = True
        try:
            ziel = bool(alle_typen_var.get())
            for v in typ_vars.values():
                v.set(ziel)
        finally:
            _syncing_typen[0] = False

    def _lade_filter_in_dialog(fname: str) -> None:
        f = app.gespeicherte_filter.get(fname)
        if not isinstance(f, dict):
            return
        name_var.set(fname)
        zr_key = app._normalisiere_zeitraum_key(str(f.get("zeitraum", "ALLE")))
        zeitraum_var.set(app.ZEITRAUM_LABELS.get(zr_key, "Alle"))

        typen_raw = f.get("typen")
        typen_set = {str(t).strip().lower() for t in typen_raw if str(t).strip()} if isinstance(typen_raw, list) else set()
        if not typen_set:
            typ_einzeln = str(f.get("typ", "ALLE")).strip()
            if typ_einzeln and typ_einzeln.upper() != "ALLE":
                typen_set = {typ_einzeln.lower()}

        _syncing_typen[0] = True
        try:
            for typ, var in typ_vars.items():
                var.set(typ.lower() in typen_set)
            alle_typen_var.set(bool(typ_vars) and all(v.get() for v in typ_vars.values()))
        finally:
            _syncing_typen[0] = False

    ttk.Label(frm, text="Vorhandener Filter:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=4)
    cb = ttk.Combobox(frm, textvariable=auswahl_var, values=namen, state="readonly")
    cb.grid(row=0, column=1, sticky="ew", pady=4)
    cb.bind("<<ComboboxSelected>>", lambda _e: _lade_filter_in_dialog(auswahl_var.get()))

    ttk.Label(frm, text="Filtername:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
    ttk.Entry(frm, textvariable=name_var).grid(row=1, column=1, sticky="ew", pady=4)

    ttk.Label(frm, text="Zeitraum:").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=4)
    cb_zr = ttk.Combobox(frm, textvariable=zeitraum_var, values=zeitraum_labels, state="readonly")
    cb_zr.grid(row=2, column=1, sticky="ew", pady=4)

    typ_box = ttk.LabelFrame(frm, text="Typen", padding=8)
    typ_box.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=(8, 4))
    frm.rowconfigure(3, weight=1)

    ttk.Checkbutton(typ_box, text="Alle", variable=alle_typen_var, command=_on_alle_typen_toggle).grid(
        row=0, column=0, columnspan=2, sticky="w", pady=(0, 6)
    )
    for idx, typ in enumerate(typen_liste):
        r_i = 1 + (idx // 2)
        c_i = idx % 2
        ttk.Checkbutton(typ_box, text=typ, variable=typ_vars[typ], command=_aktualisiere_alle_checkbox).grid(
            row=r_i, column=c_i, sticky="w", padx=(0, 18), pady=2
        )

    # Initiale Typ-Auswahl aus aktuellem Filter übernehmen
    init_dict = app.gespeicherte_filter.get(init_name) or app._aktueller_filter_dict()
    _lade_filter_in_dialog(init_name if init_name in app.gespeicherte_filter else "")
    if init_name not in app.gespeicherte_filter:
        zr_key = app._normalisiere_zeitraum_key(str(init_dict.get("zeitraum", "ALLE")))
        zeitraum_var.set(app.ZEITRAUM_LABELS.get(zr_key, "Alle"))
        typen_raw = init_dict.get("typen")
        typen_set = {str(t).strip().lower() for t in typen_raw if str(t).strip()} if isinstance(typen_raw, list) else set()
        _syncing_typen[0] = True
        try:
            for typ, var in typ_vars.items():
                var.set(typ.lower() in typen_set)
            alle_typen_var.set(bool(typ_vars) and all(v.get() for v in typ_vars.values()))
        finally:
            _syncing_typen[0] = False

    def speichern_als():
        fname = name_var.get().strip()
        if not fname:
            return
        gewaehlte_typen = [typ for typ, var in typ_vars.items() if var.get()]
        if alle_typen_var.get() or len(gewaehlte_typen) == len(typen_liste):
            typen_payload: list[str] = []
        else:
            typen_payload = gewaehlte_typen

        zr_key = app._normalisiere_zeitraum_key(zeitraum_var.get())
        filter_payload = app._aktueller_filter_dict(
            typen_kombination=typen_payload,
            zeitraum_override=zr_key,
        )
        app.gespeicherte_filter[fname] = filter_payload
        app._speichere_gespeicherte_filter()
        app.cb_gespeicherte_filter["values"] = sorted(app.gespeicherte_filter.keys())
        app.var_gespeicherter_filter.set(fname)
        app._filter_dict_anwenden_auf_ui(filter_payload, apply_now=True)
        dlg.destroy()

    btns = ttk.Frame(frm)
    btns.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(10, 0))
    ttk.Button(btns, text="Aktuellen Filter speichern", command=speichern_als).pack(side=tk.LEFT)
    ttk.Button(btns, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())


def oeffne_markdown_editor(app: "SokoIurFristenApp", item: WiedervorlageEintrag) -> None:
    pfad = Path(item.notiz_pfad or "")
    if not pfad.exists() or not pfad.is_file():
        messagebox.showwarning(
            "Notiz nicht gefunden",
            f"Die Notizdatei wurde nicht gefunden:\n{pfad}",
            parent=app.root,
        )
        return
    try:
        inhalt = pfad.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        inhalt = pfad.read_text(encoding="cp1252", errors="replace")

    dlg = tk.Toplevel(app.root)
    try:
        import sys as _sys
        import platform as _platform
        if _platform.system() == "Windows":
            _ico_candidates = [
                Path(__file__).resolve().parent / "notiz.ico",
                Path(__file__).resolve().parent.parent / "Akte" / "notiz.ico",
                Path(__file__).resolve().parent.parent / "akte" / "notiz.ico",
            ]
            _meipass = getattr(_sys, "_MEIPASS", None)
            if _meipass:
                _ico_candidates.insert(0, Path(_meipass) / "notiz.ico")
            for _ico in _ico_candidates:
                if _ico.exists() and _ico.is_file():
                    dlg.iconbitmap(str(_ico))
                    break
    except Exception:
        pass
    dlg.transient(app.root)
    dlg.grab_set()
    app._positioniere_im_hauptfenster(dlg, 780, 540)

    frm = ttk.Frame(dlg, padding=10)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(0, weight=1)
    frm.rowconfigure(2, weight=1)

    md_fam, md_sz = lade_markdown_schrift_einstellungen(
        default_schriftart=app.font_family,
        default_schriftgroesse=max(10, app.font_size),
    )

    kopf_bar = ttk.Frame(frm)
    kopf_bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
    kopf_bar.columnconfigure(0, weight=1)
    ttk.Label(kopf_bar, text=str(pfad), foreground="#475569").grid(row=0, column=0, sticky="w")
    btn_suche_fd = ttk.Button(kopf_bar, text="🔍", width=3, command=lambda: oeffne_markdown_suche_dialog(dlg, viewer_editor.text, titel="Suchen in Notiz"))
    btn_suche_fd.grid(row=0, column=1, sticky="e", padx=(8, 4))
    btn_schrift_fd = ttk.Button(kopf_bar, text="⚙", width=3)
    btn_schrift_fd.grid(row=0, column=2, sticky="e", padx=(0, 4))
    btn_modus = ttk.Button(kopf_bar, text="Bearbeiten (Strg+E)")
    btn_modus.grid(row=0, column=3, sticky="e")
    dlg.bind("<Control-f>", lambda _e: (oeffne_markdown_suche_dialog(dlg, viewer_editor.text, titel="Suchen in Notiz"), "break")[1])
    dlg.bind("<Control-F>", lambda _e: (oeffne_markdown_suche_dialog(dlg, viewer_editor.text, titel="Suchen in Notiz"), "break")[1])

    toolbar = ttk.Frame(frm)

    def _on_mode_change(ist_edit: bool) -> None:
        if ist_edit:
            toolbar.grid(row=1, column=0, sticky="ew", pady=(0, 6))
            btn_modus.configure(text="Ansicht (Markdown ausblenden)")
            dlg.title(f"Notiz (Bearbeiten) – {pfad.name}")
        else:
            toolbar.grid_remove()
            btn_modus.configure(text="Bearbeiten (Strg+E)")
            dlg.title(f"Notiz (Ansicht) – {pfad.name}")

    viewer_editor = MarkdownAnsichtEditorWidget(
        frm,
        initial_text=inhalt,
        schriftart=md_fam,
        schriftgroesse=md_sz,
        mono_schriftart="Consolas",
        start_im_bearbeiten_modus=False,
        on_mode_change=_on_mode_change,
    )

    def _schrift_einstellen_fd() -> None:
        nonlocal md_fam, md_sz
        res = oeffne_markdown_schrift_dialog(
            dlg,
            aktuelle_schriftart=md_fam,
            aktuelle_schriftgroesse=md_sz,
        )
        if res is not None:
            md_fam, md_sz = res
            viewer_editor.set_font_settings(md_fam, md_sz)

    btn_schrift_fd.configure(command=_schrift_einstellen_fd)
    viewer_editor.frame.grid(row=2, column=0, sticky="nsew")

    ttk.Button(toolbar, text="# H1", width=6, command=lambda: viewer_editor.wrap_selection("# ", "")).pack(side=tk.LEFT, padx=2)
    ttk.Button(toolbar, text="## H2", width=6, command=lambda: viewer_editor.wrap_selection("## ", "")).pack(side=tk.LEFT, padx=2)
    ttk.Button(toolbar, text="Fett", width=6, command=lambda: viewer_editor.wrap_selection("**", "**")).pack(side=tk.LEFT, padx=2)
    ttk.Button(toolbar, text="Kursiv", width=7, command=lambda: viewer_editor.wrap_selection("*", "*")).pack(side=tk.LEFT, padx=2)
    ttk.Button(toolbar, text="Liste", width=6, command=lambda: viewer_editor.wrap_selection("- ", "")).pack(side=tk.LEFT, padx=2)
    btn_toc_fd = ttk.Button(toolbar, text="TOC", width=5, command=lambda: viewer_editor.insert_toc(parent_dialog=dlg))
    btn_toc_fd.pack(side=tk.LEFT, padx=2)

    def _show_toc_tip(_e=None) -> None:
        w = tk.Toplevel(dlg)
        w.wm_overrideredirect(True)
        w.wm_geometry(f"+{btn_toc_fd.winfo_rootx() + 8}+{btn_toc_fd.winfo_rooty() + btn_toc_fd.winfo_height() + 4}")
        tk.Label(w, text="Inhaltsverzeichnis aus Überschriften einfügen", background="#ffffe0", foreground="#111827", relief=tk.SOLID, borderwidth=1, padx=6, pady=3, font=("Segoe UI", 9)).pack()
        btn_toc_fd._tip_win = w  # type: ignore[attr-defined]

    def _hide_toc_tip(_e=None) -> None:
        w = getattr(btn_toc_fd, "_tip_win", None)
        if w is not None:
            try:
                w.destroy()
            except Exception:
                pass
            btn_toc_fd._tip_win = None  # type: ignore[attr-defined]

    btn_toc_fd.bind("<Enter>", _show_toc_tip, add="+")
    btn_toc_fd.bind("<Leave>", _hide_toc_tip, add="+")

    def _modus_umschalten(_event=None) -> str:
        viewer_editor.toggle_mode()
        return "break"

    btn_modus.configure(command=_modus_umschalten)

    def _speichern(_event=None) -> bool:
        neuer_text = viewer_editor.get_markdown().rstrip("\n") + "\n"
        try:
            app.notizen_repo.speichere_notiz(pfad, neuer_text)
        except OSError as exc:
            messagebox.showerror("Fehler beim Speichern", f"Notiz konnte nicht gespeichert werden:\n{exc}", parent=dlg)
            return False
        viewer_editor.set_modified(False)
        if viewer_editor.is_edit_mode:
            viewer_editor.set_edit_mode(False)
        else:
            viewer_editor.set_markdown(neuer_text, mark_clean=True)
        app._daten_neu_laden_async()
        return True

    def _speichern_und_schliessen() -> None:
        if _speichern():
            dlg.destroy()

    def _schliessen() -> None:
        if viewer_editor.is_modified():
            wahl = messagebox.askyesnocancel(
                "Ungespeicherte Änderungen",
                "Sollen die Änderungen an der Notiz gespeichert werden?",
                parent=dlg,
            )
            if wahl is None:
                return
            if wahl and not _speichern():
                return
        dlg.destroy()

    def _drucken(_event=None) -> str:
        drucke_markdown_dokument(
            viewer_editor.get_markdown(),
            titel=pfad.name,
            parent=dlg,
            schriftart=app.font_family,
            schriftgroesse_pt=max(10, app.font_size),
        )
        return "break"

    btns = ttk.Frame(frm)
    btns.grid(row=3, column=0, sticky="ew", pady=(8, 0))
    ttk.Button(btns, text="Speichern (Strg+S)", command=_speichern).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(btns, text="Speichern & Schließen", command=_speichern_und_schliessen).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(btns, text="Drucken", command=_drucken).pack(side=tk.LEFT)
    ttk.Button(btns, text="Schließen", command=_schliessen).pack(side=tk.RIGHT)

    dlg.bind("<Control-e>", _modus_umschalten)
    dlg.bind("<Control-E>", _modus_umschalten)
    dlg.bind("<Control-p>", _drucken)
    dlg.bind("<Control-P>", _drucken)
    dlg.bind("<Control-s>", _speichern)
    dlg.bind("<Control-S>", _speichern)
    dlg.bind("<Escape>", lambda _e: _schliessen())
    dlg.protocol("WM_DELETE_WINDOW", _schliessen)
    _on_mode_change(False)


def eintrag_bearbeiten_dialog(
    app: "SokoIurFristenApp",
    draft: WiedervorlageEintrag,
    is_new: bool,
    on_saved=None,
) -> None:
    dlg = tk.Toplevel(app.root)
    az_vorhanden = bool((draft.aktenzeichen or "").strip())
    if is_new:
        titel = "Neue Wiedervorlage / Frist - Akte" if az_vorhanden else "Neue Wiedervorlage / Frist anlegen"
    else:
        titel = f"Eintrag #{draft.id} bearbeiten"
    dlg.title(titel)
    dlg.transient(app.root)
    dlg.grab_set()
    app._positioniere_im_hauptfenster(dlg, 610, 435)

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)

    typen_liste = list(WV_TYPEN)
    var_az = tk.StringVar(value=draft.aktenzeichen)
    var_typ = tk.StringVar(value=draft.typ if draft.typ in typen_liste else "Wiedervorlage")
    init_datum_str = (
        draft.datum.strftime("%d.%m.%Y")
        if draft.datum
        else (draft.datum_serial or standard_frist_datum_ein_monat().strftime("%d.%m.%Y"))
    )
    var_datum = tk.StringVar(value=init_datum_str)
    var_text = tk.StringVar(value=draft.text)
    var_verm = tk.StringVar(value=draft.erledigungsvermerk)
    var_sterne = tk.StringVar(value=str(draft.sterne or 0))

    cb_typ_ref: list[ttk.Combobox | None] = [None]

    fields = [
        ("AZ:", var_az),
        ("Typ:", var_typ),
        ("Datum:", var_datum),
        ("Text:", var_text),
        ("Vermerk:", var_verm),
        ("Sterne:", var_sterne),
    ]
    for idx, (lbl, var) in enumerate(fields):
        ttk.Label(frm, text=lbl).grid(row=idx, column=0, sticky="e", padx=(0, 8), pady=4)
        if lbl == "Typ:":
            cb_typ = ttk.Combobox(frm, textvariable=var, values=typen_liste, state="readonly")
            cb_typ.grid(row=idx, column=1, sticky="ew", pady=4)
            cb_typ_ref[0] = cb_typ
        elif lbl == "Sterne:":
            ttk.Combobox(frm, textvariable=var, values=["0", "1", "2", "3", "4", "5"], state="readonly", width=8).grid(
                row=idx, column=1, sticky="w", pady=4
            )
        elif lbl == "Datum:":
            wrap_d, _ = app._datum_feld_mit_picker(frm, var)
            wrap_d.grid(row=idx, column=1, sticky="ew", pady=4)
        else:
            ttk.Entry(frm, textvariable=var).grid(row=idx, column=1, sticky="ew", pady=4)

    schnell_row = len(fields)
    zr_box = ttk.LabelFrame(frm, text="Schnellzeitraum ab heute", padding=6)
    zr_box.grid(row=schnell_row, column=0, columnspan=2, sticky="ew", pady=(6, 2))

    def _setze_schnell_zeitraum(tage: int = 0, monate: int = 0) -> None:
        basis = datetime.now()
        if monate:
            jahr_gesamt = (basis.year * 12 + (basis.month - 1)) + int(monate)
            ziel_jahr = jahr_gesamt // 12
            ziel_monat = (jahr_gesamt % 12) + 1
            max_tag = calendar.monthrange(ziel_jahr, ziel_monat)[1]
            ziel_dt = basis.replace(year=ziel_jahr, month=ziel_monat, day=min(basis.day, max_tag))
        else:
            ziel_dt = basis + timedelta(days=tage)
        var_datum.set(ziel_dt.strftime("%d.%m.%Y"))

    alle_zeitraeume: tuple[tuple[str, int, int], ...] = (
        ("Heute", 0, 0),
        ("Morgen", 1, 0),
    ) + app.SCHNELL_ZEITRAEUME

    for idx_z, (lbl_z, t_z, m_z) in enumerate(alle_zeitraeume):
        btn_w = 6 if len(lbl_z) > 2 else 3
        ttk.Button(
            zr_box,
            text=lbl_z,
            width=btn_w,
            command=lambda t=t_z, m=m_z: _setze_schnell_zeitraum(tage=t, monate=m),
        ).grid(row=idx_z // 6, column=idx_z % 6, padx=2, pady=2, sticky="ew")
    for c_i in range(6):
        zr_box.columnconfigure(c_i, weight=1)

    def _on_alt_buchstabe(event: tk.Event) -> str | None:
        taste = (getattr(event, "char", "") or "").strip()
        if not taste or not taste.isalpha():
            ks = (getattr(event, "keysym", "") or "").strip()
            if len(ks) == 1 and ks.isalpha():
                taste = ks
        treffer = finde_wv_typ_fuer_taste(taste, typen_liste)
        if not treffer:
            return None
        var_typ.set(treffer)
        if cb_typ_ref[0] is not None and cb_typ_ref[0].winfo_exists():
            cb_typ_ref[0].set(treffer)
        return "break"

    for kuerzel in ("a", "p", "n", "s", "v", "w", "z", "A", "P", "N", "S", "V", "W", "Z"):
        dlg.bind(f"<Alt-{kuerzel}>", _on_alt_buchstabe, add="+")

    def speichern(_event=None):
        az_val = var_az.get().strip()
        if not az_val:
            messagebox.showwarning("Aktenzeichen fehlt", "Bitte ein Aktenzeichen angeben.", parent=dlg)
            return
        dt_d, ser_d = parse_wv_datum_flexibel(var_datum.get().strip())
        try:
            st_val = max(0, min(5, int(var_sterne.get() or "0")))
        except ValueError:
            st_val = 0
        updated = WiedervorlageEintrag(
            id=draft.id,
            aktenzeichen=az_val,
            datum=dt_d,
            datum_serial=ser_d,
            erledigt=draft.erledigt,
            erledigt_serial=draft.erledigt_serial,
            text=var_text.get(),
            erledigungsvermerk=var_verm.get(),
            typ=var_typ.get().strip() or "Wiedervorlage",
            sterne=st_val,
            notiz_pfad=draft.notiz_pfad,
            sync_uuid=draft.sync_uuid,
        )
        dlg.destroy()
        gespeichert = app._speichere_eintrag_sicher(updated, is_new=is_new)
        if callable(on_saved):
            on_saved(gespeichert)

    btns = ttk.Frame(frm)
    btns.grid(row=schnell_row + 1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
    ttk.Button(btns, text="Speichern", command=speichern).pack(side=tk.LEFT)
    ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
    dlg.bind("<Return>", speichern)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())
