# -*- coding: utf-8 -*-
"""UI-Dialoge fuer SI RVG (zentrierte Meldungen, Katalog, Gebuehren, Positionen, Einstellungen)."""
from __future__ import annotations

import tkinter as tk
from decimal import Decimal
from tkinter import ttk
from typing import TYPE_CHECKING

from si_core import GebuehrenEintrag, berechne_dateien_pauschale, berechne_kopien_pauschale, berechne_ptp_pauschale, ermittle_erech_profile
from rvg_katalog import ART_ZU_FASSUNG, GUELTIGE_KATALOG_ARTEN, berechne_wertgebuehr_aus_json, dec, fmt2, r2

if TYPE_CHECKING:
    from rvg import SiRvgApp


def msg_info(app: SiRvgApp, titel: str, text: str, kind: str = "info") -> None:
    if not app.root.winfo_exists():
        return
    dlg = tk.Toplevel(app.root)
    dlg.title(titel)
    dlg.transient(app.root)
    dlg.grab_set()
    dlg.resizable(False, False)

    frm = ttk.Frame(dlg, padding=14)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(0, weight=1)

    prefix = "⚠ " if kind == "warn" else ("✖ " if kind == "error" else "")
    ttk.Label(
        frm,
        text=f"{prefix}{text}",
        wraplength=440,
        justify=tk.LEFT,
        font=(app.schrift_art, app.schrift_groesse),
    ).grid(row=0, column=0, sticky="w", pady=(0, 12))

    btns = ttk.Frame(frm)
    btns.grid(row=1, column=0, sticky="ew")
    btn_ok = ttk.Button(btns, text="OK", command=dlg.destroy)
    btn_ok.pack(side=tk.RIGHT)

    app.root.update_idletasks()
    dlg.update_idletasks()
    w = max(360, min(500, int(dlg.winfo_reqwidth()) + 24))
    h = max(130, min(320, int(dlg.winfo_reqheight()) + 24))
    app._positioniere_im_hauptfenster(dlg, w, h)
    btn_ok.focus_set()
    dlg.bind("<Return>", lambda _e: dlg.destroy())
    dlg.bind("<Escape>", lambda _e: dlg.destroy())
    app.root.wait_window(dlg)


def msg_ja_nein(app: SiRvgApp, titel: str, text: str) -> bool:
    if not app.root.winfo_exists():
        return False
    dlg = tk.Toplevel(app.root)
    dlg.title(titel)
    dlg.transient(app.root)
    dlg.grab_set()
    dlg.resizable(False, False)
    res = {"val": False}

    frm = ttk.Frame(dlg, padding=14)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(0, weight=1)

    ttk.Label(
        frm,
        text=text,
        wraplength=460,
        justify=tk.LEFT,
        font=(app.schrift_art, app.schrift_groesse),
    ).grid(row=0, column=0, sticky="w", pady=(0, 12))

    def _set(v: bool) -> None:
        res["val"] = v
        dlg.destroy()

    btns = ttk.Frame(frm)
    btns.grid(row=1, column=0, sticky="ew")
    btn_ja = ttk.Button(btns, text="Ja", command=lambda: _set(True))
    btn_ja.pack(side=tk.LEFT, padx=(0, 6))
    btn_nein = ttk.Button(btns, text="Nein", command=lambda: _set(False))
    btn_nein.pack(side=tk.RIGHT)

    app.root.update_idletasks()
    dlg.update_idletasks()
    w = max(380, min(520, int(dlg.winfo_reqwidth()) + 24))
    h = max(140, min(340, int(dlg.winfo_reqheight()) + 24))
    app._positioniere_im_hauptfenster(dlg, w, h)
    btn_ja.focus_set()
    dlg.bind("<Return>", lambda _e: _set(True))
    dlg.bind("<Escape>", lambda _e: _set(False))
    app.root.wait_window(dlg)
    return res["val"]


def frage_text_zentriert(app: SiRvgApp, titel: str, prompt: str, initial: str = "") -> str | None:
    if not app.root.winfo_exists():
        return None
    dlg = tk.Toplevel(app.root)
    dlg.title(titel)
    dlg.transient(app.root)
    dlg.grab_set()
    dlg.resizable(False, False)
    res: dict[str, str | None] = {"val": None}

    frm = ttk.Frame(dlg, padding=14)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(0, weight=1)

    ttk.Label(
        frm,
        text=prompt,
        wraplength=460,
        justify=tk.LEFT,
        font=(app.schrift_art, app.schrift_groesse),
    ).grid(row=0, column=0, sticky="w", pady=(0, 8))

    var = tk.StringVar(value=initial)
    ent = ttk.Entry(frm, textvariable=var, font=(app.schrift_art, app.schrift_groesse))
    ent.grid(row=1, column=0, sticky="ew", pady=(0, 12))

    def _ok(_e=None) -> None:
        res["val"] = var.get()
        dlg.destroy()

    def _cancel(_e=None) -> None:
        res["val"] = None
        dlg.destroy()

    btns = ttk.Frame(frm)
    btns.grid(row=2, column=0, sticky="ew")
    ttk.Button(btns, text="OK", command=_ok).pack(side=tk.LEFT)
    ttk.Button(btns, text="Abbrechen", command=_cancel).pack(side=tk.RIGHT)

    app.root.update_idletasks()
    dlg.update_idletasks()
    w = max(420, min(540, int(dlg.winfo_reqwidth()) + 24))
    h = max(165, min(260, int(dlg.winfo_reqheight()) + 24))
    app._positioniere_im_hauptfenster(dlg, w, h)
    ent.focus_set()
    ent.select_range(0, tk.END)
    ent.bind("<Return>", _ok)
    dlg.bind("<Escape>", _cancel)
    dlg.protocol("WM_DELETE_WINDOW", _cancel)
    app.root.wait_window(dlg)
    return res["val"]


def frage_leistungszeitraum_zentriert(
    app: SiRvgApp,
    von_initial: str = "",
    bis_initial: str = "",
) -> tuple[str, str] | None:
    if not app.root.winfo_exists():
        return None
    dlg = tk.Toplevel(app.root)
    dlg.title("Leistungszeitraum")
    dlg.transient(app.root)
    dlg.grab_set()
    dlg.resizable(False, False)
    res: dict[str, tuple[str, str] | None] = {"val": None}

    frm = ttk.Frame(dlg, padding=14)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)

    ttk.Label(
        frm,
        text="Bitte den Leistungszeitraum pruefen und ggf. korrigieren",
        wraplength=460,
        justify=tk.LEFT,
        font=(app.schrift_art, app.schrift_groesse),
    ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))

    var_von = tk.StringVar(value=von_initial)
    var_bis = tk.StringVar(value=bis_initial)

    ttk.Label(frm, text="Von:", font=(app.schrift_art, app.schrift_groesse)).grid(row=1, column=0, sticky="e", padx=(0, 8), pady=(0, 8))
    ent_von = ttk.Entry(frm, textvariable=var_von, width=20, font=(app.schrift_art, app.schrift_groesse))
    ent_von.grid(row=1, column=1, sticky="ew", pady=(0, 8))

    ttk.Label(frm, text="Bis:", font=(app.schrift_art, app.schrift_groesse)).grid(row=2, column=0, sticky="e", padx=(0, 8), pady=(0, 12))
    ent_bis = ttk.Entry(frm, textvariable=var_bis, width=20, font=(app.schrift_art, app.schrift_groesse))
    ent_bis.grid(row=2, column=1, sticky="ew", pady=(0, 12))

    def _ok(_e=None) -> None:
        res["val"] = (var_von.get().strip(), var_bis.get().strip())
        dlg.destroy()

    def _cancel(_e=None) -> None:
        res["val"] = None
        dlg.destroy()

    btns = ttk.Frame(frm)
    btns.grid(row=3, column=0, columnspan=2, sticky="ew")
    ttk.Button(btns, text="OK", command=_ok).pack(side=tk.LEFT)
    ttk.Button(btns, text="Abbrechen", command=_cancel).pack(side=tk.RIGHT)

    app.root.update_idletasks()
    dlg.update_idletasks()
    w = max(420, min(520, int(dlg.winfo_reqwidth()) + 24))
    h = max(195, min(280, int(dlg.winfo_reqheight()) + 24))
    app._positioniere_im_hauptfenster(dlg, w, h)
    ent_von.focus_set()
    ent_von.select_range(0, tk.END)
    ent_von.bind("<Return>", lambda _e: ent_bis.focus_set())
    ent_bis.bind("<Return>", _ok)
    dlg.bind("<Escape>", _cancel)
    dlg.protocol("WM_DELETE_WINDOW", _cancel)
    app.root.wait_window(dlg)
    return res["val"]


def waehle_erech_profil_dialog(app: SiRvgApp, profile: list[str], titel: str = "SI RVG - eRech-Profil waehlen") -> str | None:
    if not app.root.winfo_exists() or not profile:
        return None
    dlg = tk.Toplevel(app.root)
    dlg.title(titel)
    dlg.transient(app.root)
    dlg.grab_set()
    dlg.resizable(False, False)
    res: dict[str, str | None] = {"val": None}

    frm = ttk.Frame(dlg, padding=14)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(0, weight=1)

    ttk.Label(
        frm,
        text="Bitte waehlen Sie das in eRech angelegte Profil fuer diese Arbeitsstation:",
        wraplength=420,
        justify=tk.LEFT,
        font=(app.schrift_art, app.schrift_groesse),
    ).grid(row=0, column=0, sticky="w", pady=(0, 8))

    start_val = app.erech_profil if app.erech_profil in profile else profile[0]
    var_prof = tk.StringVar(value=start_val)
    cmb = ttk.Combobox(frm, textvariable=var_prof, values=profile, state="readonly", font=(app.schrift_art, app.schrift_groesse))
    cmb.grid(row=1, column=0, sticky="ew", pady=(0, 12))

    def _ok(_e=None) -> None:
        chosen = (var_prof.get() or "").strip()
        if chosen:
            res["val"] = chosen
        dlg.destroy()

    def _cancel(_e=None) -> None:
        res["val"] = None
        dlg.destroy()

    btns = ttk.Frame(frm)
    btns.grid(row=2, column=0, sticky="ew")
    ttk.Button(btns, text="Uebernehmen", command=_ok).pack(side=tk.LEFT)
    ttk.Button(btns, text="Abbrechen", command=_cancel).pack(side=tk.RIGHT)

    app.root.update_idletasks()
    dlg.update_idletasks()
    app._positioniere_im_hauptfenster(dlg, max(440, int(dlg.winfo_reqwidth()) + 24), max(175, int(dlg.winfo_reqheight()) + 24))
    cmb.focus_set()
    dlg.bind("<Return>", _ok)
    dlg.bind("<Escape>", _cancel)
    dlg.protocol("WM_DELETE_WINDOW", _cancel)
    app.root.wait_window(dlg)
    return res["val"]


def dialog_info_bearbeiten(app: SiRvgApp) -> None:
    if not app.aktuell_gebuehren_id or app.katalog_json_pfad is None:
        return

    dlg = tk.Toplevel(app.root)
    dlg.title(f"SI RVG - Anmerkung ({app.aktuell_gebuehren_id})")
    dlg.transient(app.root)
    dlg.grab_set()
    app._positioniere_im_hauptfenster(dlg, 620, 360)

    txt = tk.Text(dlg, wrap="word", font=(app.schrift_art, app.schrift_groesse))
    txt.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
    txt.insert("1.0", app.gebuehren_info_text)

    def ok() -> None:
        neu_val = txt.get("1.0", tk.END).strip()
        node = app.katalog_knoten_map.get(app.aktuell_gebuehren_id)
        if node is not None:
            node["info"] = neu_val
            if not app._speichere_katalog_json():
                return
        dlg.destroy()
        gid_merk = app.aktuell_gebuehren_id
        app._lade_baum_und_gebuehren()
        if app.tree_baum.exists(gid_merk):
            app.tree_baum.selection_set(gid_merk)
            app.tree_baum.see(gid_merk)
        app._on_baum_auswahl()

    bar = ttk.Frame(dlg, padding=(10, 0, 10, 10))
    bar.pack(side=tk.BOTTOM, fill=tk.X)
    ttk.Button(bar, text="OK", command=ok).pack(side=tk.LEFT)
    ttk.Button(bar, text="Abbruch", command=dlg.destroy).pack(side=tk.RIGHT)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())


def dialog_knoten_bearbeiten(app: SiRvgApp) -> None:
    if not app.aktuell_gebuehren_id or app.katalog_json_pfad is None:
        return
    node = app.katalog_knoten_map.get(app.aktuell_gebuehren_id)
    if node is None:
        return
    geb = node.setdefault("gebuehr", {})

    dlg = tk.Toplevel(app.root)
    dlg.title(f"SI RVG - Katalogeintrag bearbeiten ({app.aktuell_gebuehren_id})")
    dlg.transient(app.root)
    dlg.grab_set()
    app._positioniere_im_hauptfenster(dlg, 680, 560)

    bar = ttk.Frame(dlg, padding=(12, 6, 12, 12))
    bar.pack(side=tk.BOTTOM, fill=tk.X)

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)
    frm.rowconfigure(5, weight=1)

    var_titel = tk.StringVar(value=str(node.get("titel") or ""))
    var_art = tk.StringVar(value=str(geb.get("art") or ""))
    var_min = tk.StringVar(value=str(geb.get("min") or "").replace(".", ","))
    var_mit = tk.StringVar(value=str(geb.get("mit") or "").replace(".", ","))
    var_max = tk.StringVar(value=str(geb.get("max") or "").replace(".", ","))
    var_fst = tk.StringVar(value=str(geb.get("fst") or "").replace(".", ","))
    var_pv = tk.StringVar(value=str(geb.get("pv") or "").replace(".", ","))

    ttk.Label(frm, text="Titel im Baum:").grid(row=0, column=0, sticky="e", padx=6, pady=4)
    ttk.Entry(frm, textvariable=var_titel).grid(row=0, column=1, sticky="ew", pady=4)

    ttk.Label(frm, text="Berechnungsart (Art):").grid(row=1, column=0, sticky="e", padx=6, pady=4)
    ttk.Combobox(frm, textvariable=var_art, values=list(GUELTIGE_KATALOG_ARTEN), state="readonly", width=18).grid(row=1, column=1, sticky="w", pady=4)

    werte_frm = ttk.LabelFrame(frm, text="Saetze / Betraege (Dezimalwert)", padding=8)
    werte_frm.grid(row=2, column=0, columnspan=2, sticky="ew", pady=6)
    for col_i, (lbl_t, v_obj) in enumerate((
        ("Min:", var_min),
        ("Mittel / Satz:", var_mit),
        ("Max:", var_max),
        ("Fest (FST):", var_fst),
        ("PV / PKH:", var_pv),
    )):
        ttk.Label(werte_frm, text=lbl_t).grid(row=0, column=col_i * 2, sticky="e", padx=(6, 2))
        ttk.Entry(werte_frm, textvariable=v_obj, width=10).grid(row=0, column=col_i * 2 + 1, sticky="w", padx=(0, 6))

    ttk.Label(frm, text="Gesetzestext:").grid(row=4, column=0, sticky="w", pady=(6, 2))
    txt_ges = tk.Text(frm, wrap="word", height=12, font=(app.schrift_art, app.schrift_groesse))
    txt_ges.grid(row=5, column=0, columnspan=2, sticky="nsew")
    txt_ges.insert("1.0", str(geb.get("gesetzestext") or ""))

    def _norm_dec(raw_s: str) -> str | None:
        s = raw_s.strip()
        if not s:
            return None
        d = dec(s, "NaN")
        if not d.is_finite():
            raise ValueError(f"Ungueltige Zahl: {raw_s}")
        return format(d.normalize(), "f")

    def speichern() -> None:
        try:
            min_n = _norm_dec(var_min.get())
            mit_n = _norm_dec(var_mit.get())
            max_n = _norm_dec(var_max.get())
            fst_n = _norm_dec(var_fst.get())
            pv_n = _norm_dec(var_pv.get())
        except ValueError as err:
            app._msg_info("Eingabefehler", str(err), kind="warn")
            return

        if min_n is not None and max_n is not None and Decimal(min_n) > Decimal(max_n):
            app._msg_info("Plausibilitaetsfehler", "Der Mindestwert (Min) darf nicht groesser als der Hoechstwert (Max) sein.", kind="warn")
            return

        node["titel"] = var_titel.get().strip() or node.get("titel", "")
        art_val = var_art.get().strip()
        geb["art"] = art_val if art_val else None
        geb["min"] = min_n
        geb["mit"] = mit_n
        geb["max"] = max_n
        geb["fst"] = fst_n
        geb["pv"] = pv_n
        geb["gesetzestext"] = txt_ges.get("1.0", tk.END).strip()

        if not app._speichere_katalog_json():
            return

        gid_merk = app.aktuell_gebuehren_id
        dlg.destroy()
        app._lade_baum_und_gebuehren()
        if app.tree_baum.exists(gid_merk):
            app.tree_baum.selection_set(gid_merk)
            app.tree_baum.see(gid_merk)
        app._on_baum_auswahl()

    ttk.Button(bar, text="Speichern", command=speichern).pack(side=tk.LEFT)
    ttk.Button(bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())


def dialog_gebuehr_erfassen(app: SiRvgApp, eintrag: GebuehrenEintrag, here: object) -> None:
    art = eintrag.art.strip()
    art_low = art.lower()
    ist_pkh = bool(app.var_pkh.get())
    streitwert = dec(app.var_streitwert.get(), "0")

    dlg = tk.Toplevel(app.root)
    dlg.title(f"SI RVG - {eintrag.gebuehren_id}")
    dlg.transient(app.root)
    dlg.withdraw()
    dlg.resizable(False, False)

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)

    var_text = tk.StringVar(value=app.aktuell_gebuehren_text)
    var_anz = tk.StringVar(value="1")
    var_betrag = tk.StringVar(value="0,00")
    var_auslage = tk.StringVar(value="0,00")
    var_ust = tk.StringVar(value="19")
    var_bem = tk.StringVar(value="")
    var_km = tk.StringVar(value="")
    var_kopien = tk.StringVar(value="")
    var_kopien_bb = tk.StringVar(value="51")
    var_dateien = tk.StringVar(value="")
    var_ptp = tk.StringVar(value="")

    hinweis_zeilen = [app.aktuell_gebuehren_text]
    betrag_readonly = False

    if art_low == "f":
        fst_val = r2(eintrag.fst_wert)
        var_betrag.set(fmt2(fst_val).replace(".", ","))
        hinweis_zeilen.append(f"Festbetrag: {fmt2(fst_val).replace('.', ',')} €")
        betrag_readonly = True
    elif art_low == "r":
        pv_val = dec(eintrag.pv_wert, "0")
        if ist_pkh and pv_val > 0:
            var_text.set(f"{app.aktuell_gebuehren_text} Pflichtverteidiger / PKH")
            var_betrag.set(fmt2(pv_val).replace(".", ","))
            hinweis_zeilen.append(f"Pflichtverteidiger / PKH: {fmt2(pv_val).replace('.', ',')} €")
            betrag_readonly = True
        else:
            mit_val = r2(eintrag.mit_wert or eintrag.min_wert or "0")
            var_betrag.set(fmt2(mit_val).replace(".", ","))
            hinweis_zeilen.append(
                f"Min: {eintrag.min_wert or '-'} € | Mittel: {eintrag.mit_wert or '-'} € | Max: {eintrag.max_wert or '-'} €"
                + (f" | PV: {eintrag.pv_wert} €" if eintrag.pv_wert else "")
            )
    elif art_low in ("w25", "w21", "w13", "w"):
        anz_def = dec(eintrag.mit_wert or eintrag.min_wert or "1", "1")
        var_anz.set(str(anz_def).replace(".", ","))
        fassung = ART_ZU_FASSUNG.get(art_low, "R25")
        einzel = berechne_wertgebuehr_aus_json(app.wertgebuehren_daten, fassung, streitwert, pkh=ist_pkh)
        var_betrag.set(fmt2(einzel * anz_def).replace(".", ","))
        hinweis_zeilen.append(f"Streitwert: {fmt2(streitwert).replace('.', ',')} € | Satz: {anz_def}")
    elif art_low == "freifrei":
        var_text.set("")
        var_betrag.set("0,00")
    elif art_low == "freifreiaus":
        var_text.set("Gebuehr Aktenversand durch Behoerde")
        var_auslage.set("0,00")
    elif art_low in ("kmgeld", "kmgeld21", "kmgeld25"):
        var_km.set("0")
        satz_km = "0,30 € / km" if art_low == "kmgeld" else "0,42 € / km"
        hinweis_zeilen.append(f"Kilometer eingeben ({satz_km})")
    elif art_low in ("kopien", "farbkopien"):
        var_kopien.set("0")
        var_kopien_bb.set("51")
        hinweis_zeilen.append("Kopienanzahl (und ggf. bereits berechnete Seiten) eingeben")
    elif art_low in ("dateien", "dateien13", "dateien21", "dateien25"):
        var_dateien.set("0")
        hinweis_zeilen.append("Anzahl Dateien eingeben")
    elif art_low == "ptp":
        var_ptp.set(fmt2(app.summe_gebuehren).replace(".", ","))
        hinweis_zeilen.append("Nettobetrag fuer Auslagenpauschale (20 %, max. 20,00 €)")
    elif art_low != "frei":
        dlg.destroy()
        app._msg_info("PROGRAMMFEHLER", f"Die Gebuehrenart '{art}' ist unbekannt!\nBitte pruefen Sie den Gebuehrenschluessel!", kind="warn")
        return

    ttk.Label(frm, text="\n".join(hinweis_zeilen), wraplength=480).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

    row_idx = 1
    if art_low in ("w25", "w21", "w13", "w"):
        ttk.Label(frm, text="Anzahl Gebuehren:").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=var_anz, width=12).grid(row=row_idx, column=1, sticky="w", pady=3)
        row_idx += 1
    elif art_low in ("kmgeld", "kmgeld21", "kmgeld25"):
        ttk.Label(frm, text="Gefahrene km:").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=var_km, width=12).grid(row=row_idx, column=1, sticky="w", pady=3)
        row_idx += 1
    elif art_low in ("kopien", "farbkopien"):
        ttk.Label(frm, text="Anzahl Kopien:").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=var_kopien, width=12).grid(row=row_idx, column=1, sticky="w", pady=3)
        row_idx += 1
        ttk.Label(frm, text="Bereits berechnet:").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=var_kopien_bb, width=12).grid(row=row_idx, column=1, sticky="w", pady=3)
        row_idx += 1
    elif art_low in ("dateien", "dateien13", "dateien21", "dateien25"):
        ttk.Label(frm, text="Anzahl Dateien:").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=var_dateien, width=12).grid(row=row_idx, column=1, sticky="w", pady=3)
        row_idx += 1
    elif art_low == "ptp":
        ttk.Label(frm, text="Nettobetrag (€):").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=var_ptp, width=14).grid(row=row_idx, column=1, sticky="w", pady=3)
        row_idx += 1

    if art_low == "freifreiaus":
        ttk.Label(frm, text="Bezeichnung:").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=var_text).grid(row=row_idx, column=1, sticky="ew", pady=3)
        row_idx += 1
        ttk.Label(frm, text="Auslage (€):").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=var_auslage, width=14).grid(row=row_idx, column=1, sticky="w", pady=3)
        row_idx += 1
    elif art_low not in ("w25", "w21", "w13", "w", "kmgeld", "kmgeld21", "kmgeld25", "kopien", "farbkopien", "dateien", "dateien13", "dateien21", "dateien25", "ptp"):
        if art_low == "freifrei":
            ttk.Label(frm, text="Bezeichnung:").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
            ttk.Entry(frm, textvariable=var_text).grid(row=row_idx, column=1, sticky="ew", pady=3)
            row_idx += 1
        ttk.Label(frm, text="Betrag (€):").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=var_betrag, width=14, state="readonly" if betrag_readonly else "normal").grid(row=row_idx, column=1, sticky="w", pady=3)
        row_idx += 1

    ttk.Label(frm, text="USt (%):").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
    ttk.Combobox(frm, textvariable=var_ust, values=["19", "16", "0"], width=8, state="readonly").grid(row=row_idx, column=1, sticky="w", pady=3)
    row_idx += 1

    ttk.Label(frm, text="Bemerkung:").grid(row=row_idx, column=0, sticky="e", padx=6, pady=3)
    ttk.Entry(frm, textvariable=var_bem).grid(row=row_idx, column=1, sticky="ew", pady=3)
    row_idx += 1

    def ok(_e=None) -> None:
        bez = var_text.get().strip()
        wert_spalte = ""
        anz_spalte = ""
        geb_val = Decimal("0.00")
        ausl_val = Decimal("0.00")

        if art_low in ("w25", "w21", "w13", "w"):
            anz_d = dec(var_anz.get(), "0")
            if anz_d != 0:
                fassung = ART_ZU_FASSUNG.get(art_low, "R25")
                einzel = berechne_wertgebuehr_aus_json(app.wertgebuehren_daten, fassung, streitwert, pkh=ist_pkh)
                geb_val = r2(einzel * anz_d)
                wert_spalte = fmt2(streitwert).replace(".", ",")
                anz_spalte = str(anz_d).replace(".", ",")
        elif art_low in ("kmgeld", "kmgeld21", "kmgeld25"):
            km_d = dec(var_km.get(), "0")
            eur_km = Decimal("0.30") if art_low == "kmgeld" else Decimal("0.42")
            geb_val = r2(km_d * eur_km)
            bez = f"7003 VV RVG Pauschale fuer {str(km_d).replace('.', ',')} mit dem eigenen PKW gefahrene km"
        elif art_low in ("kopien", "farbkopien"):
            k_cnt = int(dec(var_kopien.get(), "0"))
            bb_cnt = int(dec(var_kopien_bb.get(), "0"))
            geb_val, bez = berechne_kopien_pauschale(k_cnt, bereits_berechnet=bb_cnt, farbig=(art_low == "farbkopien"))
        elif art_low == "dateien":
            d_cnt = int(dec(var_dateien.get(), "0"))
            geb_val = r2(Decimal(d_cnt) * Decimal("2.50"))
            bez = f"7000 Nr. 2 VV RVG Pauschale fuer {d_cnt} ueberlassene Dateien"
        elif art_low in ("dateien13", "dateien21", "dateien25"):
            d_cnt = int(dec(var_dateien.get(), "0"))
            tarif = 25 if art_low == "dateien25" else (21 if art_low == "dateien21" else 13)
            geb_val, bez = berechne_dateien_pauschale(d_cnt, tarif_jahr=tarif)
        elif art_low == "ptp":
            ptp_basis = dec(var_ptp.get(), "0")
            geb_val, ptp_txt = berechne_ptp_pauschale(ptp_basis)
            bez = f"{bez} {ptp_txt}".strip()
        elif art_low == "freifreiaus":
            ausl_val = r2(var_auslage.get())
        else:
            geb_val = r2(var_betrag.get())

        bem = var_bem.get().strip()
        if bem:
            bez = f"{bez}: {bem}".strip()

        ust_p = dec(var_ust.get(), "19")
        netto_pos = geb_val + ausl_val
        ust_betrag = r2(netto_pos * ust_p / Decimal("100"))

        app.positionen.append([
            bez,
            wert_spalte,
            anz_spalte,
            fmt2(geb_val).replace(".", ","),
            fmt2(ausl_val).replace(".", ","),
            str(ust_p).replace(".", ","),
            fmt2(ust_betrag).replace(".", ","),
        ])
        app._summen_neu_berechnen()
        app._liste_rendern()
        dlg.destroy()

    ttk.Button(frm, text="OK", command=ok).grid(row=row_idx, column=1, sticky="e", pady=(10, 0))
    dlg.bind("<Return>", ok)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())
    dlg.update_idletasks()
    dlg_w = max(520, int(dlg.winfo_reqwidth()) + 16)
    dlg_h = max(310, int(dlg.winfo_reqheight()) + 16)
    app._positioniere_im_hauptfenster(dlg, dlg_w, dlg_h)
    dlg.deiconify()
    app._positioniere_im_hauptfenster(dlg, dlg_w, dlg_h)
    dlg.grab_set()


def dialog_position_bearbeiten(app: SiRvgApp, row_id: str) -> None:
    try:
        idx = int(row_id) - 1
    except ValueError:
        return
    if not (0 <= idx < len(app.positionen)):
        return

    zeile = (app.positionen[idx] + [""] * 7)[:7]

    dlg = tk.Toplevel(app.root)
    dlg.title(f"SI RVG - Position {idx + 1} bearbeiten")
    dlg.transient(app.root)
    dlg.grab_set()
    dlg.resizable(False, False)

    bar = ttk.Frame(dlg, padding=(12, 6, 12, 12))
    bar.pack(side=tk.BOTTOM, fill=tk.X)

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)

    var_bez = tk.StringVar(value=zeile[0])
    var_wert = tk.StringVar(value=zeile[1])
    var_anz = tk.StringVar(value=zeile[2])
    var_geb = tk.StringVar(value=zeile[3])
    var_ausl = tk.StringVar(value=zeile[4])
    var_ust_p = tk.StringVar(value=zeile[5] or "19")
    var_ust = tk.StringVar(value=zeile[6])

    def _rechne_ust_live(*_args) -> None:
        netto = dec(var_geb.get(), "0") + dec(var_ausl.get(), "0")
        ust_satz = dec(var_ust_p.get(), "0")
        var_ust.set(fmt2(r2(netto * ust_satz / Decimal("100"))).replace(".", ","))

    var_geb.trace_add("write", _rechne_ust_live)
    var_ausl.trace_add("write", _rechne_ust_live)
    var_ust_p.trace_add("write", _rechne_ust_live)

    ttk.Label(frm, text="Bezeichnung:").grid(row=0, column=0, sticky="e", padx=6, pady=4)
    ent_bez = ttk.Entry(frm, textvariable=var_bez, width=48)
    ent_bez.grid(row=0, column=1, sticky="ew", pady=4)

    ttk.Label(frm, text="Wert (€):").grid(row=1, column=0, sticky="e", padx=6, pady=4)
    ttk.Entry(frm, textvariable=var_wert, width=16).grid(row=1, column=1, sticky="w", pady=4)

    ttk.Label(frm, text="Anzahl:").grid(row=2, column=0, sticky="e", padx=6, pady=4)
    ttk.Entry(frm, textvariable=var_anz, width=16).grid(row=2, column=1, sticky="w", pady=4)

    ttk.Label(frm, text="Gebuehr (€):").grid(row=3, column=0, sticky="e", padx=6, pady=4)
    ttk.Entry(frm, textvariable=var_geb, width=16).grid(row=3, column=1, sticky="w", pady=4)

    ttk.Label(frm, text="Auslagen (€):").grid(row=4, column=0, sticky="e", padx=6, pady=4)
    ttk.Entry(frm, textvariable=var_ausl, width=16).grid(row=4, column=1, sticky="w", pady=4)

    ttk.Label(frm, text="USt (%):").grid(row=5, column=0, sticky="e", padx=6, pady=4)
    ttk.Combobox(frm, textvariable=var_ust_p, values=["19", "16", "0"], width=10, state="readonly").grid(row=5, column=1, sticky="w", pady=4)

    ttk.Label(frm, text="USt (€):").grid(row=6, column=0, sticky="e", padx=6, pady=4)
    ttk.Entry(frm, textvariable=var_ust, width=16).grid(row=6, column=1, sticky="w", pady=4)

    def speichern(_e=None) -> None:
        geb_d = r2(var_geb.get())
        ausl_d = r2(var_ausl.get())
        ust_p_d = dec(var_ust_p.get(), "19")
        ust_raw = var_ust.get().strip()
        if ust_raw:
            ust_d = r2(ust_raw)
        else:
            ust_d = r2((geb_d + ausl_d) * ust_p_d / Decimal("100"))

        app.positionen[idx] = [
            var_bez.get().strip(),
            var_wert.get().strip(),
            var_anz.get().strip(),
            fmt2(geb_d).replace(".", ","),
            fmt2(ausl_d).replace(".", ","),
            str(ust_p_d).replace(".", ","),
            fmt2(ust_d).replace(".", ","),
        ]
        app._summen_neu_berechnen()
        app._liste_rendern()
        ziel_iid = str(idx + 1)
        if app.tree_liste.exists(ziel_iid):
            app.tree_liste.selection_set(ziel_iid)
            app.tree_liste.focus(ziel_iid)
            app.tree_liste.see(ziel_iid)
        dlg.destroy()

    ttk.Button(bar, text="Speichern", command=speichern).pack(side=tk.LEFT)
    ttk.Button(bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)

    app.root.update_idletasks()
    dlg.update_idletasks()
    app._positioniere_im_hauptfenster(dlg, max(500, int(dlg.winfo_reqwidth()) + 20), max(330, int(dlg.winfo_reqheight()) + 20))
    ent_bez.focus_set()
    dlg.bind("<Return>", speichern)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())
    app.root.wait_window(dlg)


def dialog_einstellungen(app: SiRvgApp, here: object) -> None:
    dlg = tk.Toplevel(app.root)
    dlg.title("SI RVG - Einstellungen")
    dlg.transient(app.root)
    dlg.grab_set()
    dlg.resizable(False, False)

    bar = ttk.Frame(dlg, padding=(12, 6, 12, 12))
    bar.pack(side=tk.BOTTOM, fill=tk.X)

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)

    profile = ermittle_erech_profile(here)  # type: ignore[arg-type]
    schriftarten = app._verfuegbare_schriftarten()
    var_prof = tk.StringVar(value=app.erech_profil)
    var_font = tk.StringVar(value=app.schrift_art if app.schrift_art in schriftarten else schriftarten[0])
    var_schrift = tk.StringVar(value=str(app.schrift_groesse))

    ttk.Label(frm, text="eRech-Profil:").grid(row=0, column=0, sticky="e", padx=6, pady=6)
    ttk.Combobox(frm, textvariable=var_prof, values=profile, state="readonly").grid(row=0, column=1, sticky="ew", pady=6)

    ttk.Label(frm, text="Schriftart:").grid(row=1, column=0, sticky="e", padx=6, pady=6)
    ttk.Combobox(frm, textvariable=var_font, values=schriftarten, state="readonly").grid(row=1, column=1, sticky="ew", pady=6)

    ttk.Label(frm, text="Schriftgroesse:").grid(row=2, column=0, sticky="e", padx=6, pady=6)
    ttk.Entry(frm, textvariable=var_schrift, width=8).grid(row=2, column=1, sticky="w", pady=6)

    def speichern() -> None:
        app.erech_profil = var_prof.get().strip() or app.erech_profil
        app._erech_profil_explizit_gespeichert = True
        gewaehlte_schrift = var_font.get().strip()
        if gewaehlte_schrift:
            app.schrift_art = gewaehlte_schrift
        try:
            app.schrift_groesse = max(8, min(18, int(var_schrift.get().strip())))
        except ValueError:
            pass
        app._speichere_sirvg_lokal_konfig()
        app._wende_schrift_auf_ui_an()
        dlg.destroy()

    ttk.Button(bar, text="Speichern", command=speichern).pack(side=tk.LEFT)
    ttk.Button(bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)

    app.root.update_idletasks()
    dlg.update_idletasks()
    app._positioniere_im_hauptfenster(dlg, max(460, int(dlg.winfo_reqwidth()) + 20), max(240, int(dlg.winfo_reqheight()) + 20))
    dlg.bind("<Escape>", lambda _e: dlg.destroy())