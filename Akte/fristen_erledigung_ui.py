# -*- coding: utf-8 -*-
"""Arbeitsmodus 'Erledigung' und Statistik-Dialog für SokoIur Fristen."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
import tkinter as tk
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING

_AKTE_DIR = Path(__file__).resolve().parent
if str(_AKTE_DIR) not in sys.path:
    sys.path.insert(0, str(_AKTE_DIR))

from si_core import (
    WV_TYPEN,
    WiedervorlageEintrag,
    baue_erledigung_queue,
    datum_zu_wv_serial,
    standard_frist_datum_ein_monat,
)
from si_core.siu_io import get_special_folder_26
from si_core.wiedervorlagen_repo import berechne_offene_wv_pro_akte


def _lade_akte_modul(mod_name: str):
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    pkg_name = (__package__ or "").strip()
    if pkg_name:
        fq = f"{pkg_name}.{mod_name}"
        if fq in sys.modules:
            return sys.modules[fq]
    for cand_name in ((f"{pkg_name}.{mod_name}" if pkg_name else ""), mod_name, f"Akte.{mod_name}"):
        if not cand_name:
            continue
        if cand_name in sys.modules:
            sys.modules[mod_name] = sys.modules[cand_name]
            return sys.modules[cand_name]
        try:
            mod = importlib.import_module(cand_name)
            sys.modules[mod_name] = mod
            return mod
        except ImportError:
            continue
    pfad = _AKTE_DIR / f"{mod_name}.py"
    if not pfad.is_file():
        raise ModuleNotFoundError(f"Modul '{mod_name}' nicht gefunden (auch nicht unter {_AKTE_DIR}).")
    spec = importlib.util.spec_from_file_location(mod_name, str(pfad))
    if spec is None or spec.loader is None:
        raise ImportError(f"Konnte Spec für {pfad} nicht erstellen.")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


_helfer = _lade_akte_modul("fristen_ui_helfer")
layout_zeile_umbrechend = _helfer.layout_zeile_umbrechend
typ_als_symbol = _helfer.typ_als_symbol

if TYPE_CHECKING:
    from .fristen import SokoIurFristenApp


def kopiere_logicc_prompt(app: "SokoIurFristenApp", text: str) -> None:
    try:
        app.root.clipboard_clear()
        app.root.clipboard_append(text)
    except Exception:
        pass


def _stats_state_datei(app) -> Path:
    custom = getattr(app, "stats_state_datei", None)
    if custom is not None:
        return Path(custom)
    try:
        base = get_special_folder_26() / "SokoIur"
    except Exception:
        appdata_root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        base = appdata_root / "SokoIur"
    return base / "stats_dialog_state.json"


def _lade_stats_dialog_state(app) -> dict:
    path = _stats_state_datei(app)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _speichere_stats_dialog_state(app, state: dict) -> None:
    path = _stats_state_datei(app)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _zeichne_stats_diagramme(
    canvas: tk.Canvas,
    *,
    heute_erledigt: int,
    tagesziel: int,
    woche_erledigt: int,
    wochenziel: int,
    ueberfaellig: int,
    heute_faellig: int,
    naechste_7: int,
    spaeter: int,
    tage_map: dict,
    referenz_zeit: datetime,
) -> None:
    canvas.delete("all")
    w = max(520, int(canvas.winfo_width() or 740))
    pad_l = 120
    pad_r = 18

    canvas.create_text(10, 14, anchor="w", text="Ziel-Fortschritt", font=("Segoe UI", 9, "bold"), fill="#1f538d")
    for idx, (label, val, ziel, farbe) in enumerate(
        (
            ("Heute", heute_erledigt, max(1, tagesziel), "#16a34a"),
            ("Woche", woche_erledigt, max(1, wochenziel), "#1f538d"),
        )
    ):
        y0 = 28 + idx * 24
        y1 = y0 + 15
        bar_w = max(80, w - pad_l - pad_r - 70)
        canvas.create_text(10, (y0 + y1) / 2, anchor="w", text=label, font=("Segoe UI", 9), fill="#334155")
        canvas.create_rectangle(pad_l, y0, pad_l + bar_w, y1, fill="#e2e8f0", outline="#cbd5e1")
        ratio = min(1.0, max(0.0, val / max(1, ziel)))
        canvas.create_rectangle(pad_l, y0, pad_l + bar_w * ratio, y1, fill=farbe, outline="")
        pct = int(round(val / max(1, ziel) * 100))
        canvas.create_text(
            pad_l + bar_w + 8,
            (y0 + y1) / 2,
            anchor="w",
            text=f"{val}/{ziel} ({pct}%)",
            font=("Segoe UI", 8, "bold"),
            fill="#0f172a",
        )

    y_t0, y_t1 = 86, 104
    bar_t_w = max(120, w - pad_l - pad_r)
    canvas.create_text(10, (y_t0 + y_t1) / 2, anchor="w", text="Terminlage (offen)", font=("Segoe UI", 9, "bold"), fill="#1f538d")
    segmente = (
        ("Überfällig", ueberfaellig, "#dc2626"),
        ("Heute", heute_faellig, "#f59e0b"),
        ("≤7T", naechste_7, "#2563eb"),
        ("Später", spaeter, "#94a3b8"),
    )
    sum_t = sum(s[1] for s in segmente)
    canvas.create_rectangle(pad_l, y_t0, pad_l + bar_t_w, y_t1, fill="#f1f5f9", outline="#cbd5e1")
    if sum_t > 0:
        cur_x = float(pad_l)
        for _name, cnt, col in segmente:
            if cnt <= 0:
                continue
            seg_w = bar_t_w * (cnt / sum_t)
            canvas.create_rectangle(cur_x, y_t0, cur_x + seg_w, y_t1, fill=col, outline="")
            cur_x += seg_w
    leg_txt = "  ".join(f"{n}: {c}" for n, c, _ in segmente)
    canvas.create_text(pad_l, 115, anchor="w", text=leg_txt, font=("Segoe UI", 8), fill="#475569")

    canvas.create_text(10, 142, anchor="w", text="Verschoben (7T)", font=("Segoe UI", 9, "bold"), fill="#1f538d")
    days = [(referenz_zeit - timedelta(days=6 - i)).date() for i in range(7)]
    vals = [int((tage_map.get(d.strftime("%Y-%m-%d")) or {}).get("verschoben") or 0) for d in days]
    max_v = max(1, max(vals))
    slot_w = max(40, (w - pad_l - pad_r) / 7.0)
    for i, (d, v) in enumerate(zip(days, vals)):
        x_center = pad_l + (i + 0.5) * slot_w
        bw = min(28, slot_w * 0.55)
        h_bar = 24 * (v / max_v)
        y_base = 158
        canvas.create_rectangle(x_center - bw / 2, y_base - h_bar, x_center + bw / 2, y_base, fill="#ea580c", outline="")
        canvas.create_text(x_center, y_base + 9, text=f"{d.strftime('%d.%m')} ({v})", font=("Segoe UI", 7), fill="#334155")


def _zaehle_nicht_abgelegte_akten(app, az_kandidaten: list[str]) -> int:
    bereinigt = [str(a).strip() for a in az_kandidaten if str(a or "").strip()]
    if not bereinigt:
        return 0
    gesehen: set[str] = set()
    eindeutige: list[str] = []
    for a in bereinigt:
        low = a.lower()
        if low not in gesehen:
            gesehen.add(low)
            eindeutige.append(a)

    repo_obj = getattr(app, "repo", None) or getattr(app, "wv_repo", None)
    if repo_obj is not None and hasattr(repo_obj, "ist_akte_abgelegt"):
        try:
            return sum(1 for a in eindeutige if not bool(repo_obj.ist_akte_abgelegt(a)))
        except Exception:
            pass
    return len(eindeutige)


def _formatiere_de_dezimal(val: float) -> str:
    return f"{val:.2f}".replace(".", ",")


def _oeffne_akte_aus_stats_zeile(app, az_wert: str, parent_win: tk.Widget | None = None) -> None:
    az_clean = (az_wert or "").strip()
    if not az_clean:
        messagebox.showwarning(
            "Kein Aktenzeichen",
            "Für diesen Eintrag ist kein Aktenzeichen hinterlegt.",
            parent=parent_win or app.root,
        )
        return
    if hasattr(app, "akte_oeffnen"):
        app.akte_oeffnen(az_clean)
        return
    if hasattr(app, "_starte_fristen_programm"):
        app._starte_fristen_programm(["--Akte", az_clean])


def oeffne_stats_dialog(app: "SokoIurFristenApp") -> None:
    win_attr = "_stats_win" if hasattr(app, "_stats_win") else "_fristen_stats_win"
    existing = getattr(app, win_attr, None)
    if existing is not None and existing.winfo_exists():
        existing.lift()
        existing.focus_set()
        return

    saved_state = _lade_stats_dialog_state(app)
    dlg = tk.Toplevel(app.root)
    setattr(app, win_attr, dlg)
    dlg.title("Stats – Wiedervorlagen, Fristen & Abarbeitung")
    dlg.transient(app.root)

    geo_str = str(saved_state.get("geometry") or "").strip()
    if geo_str:
        try:
            dlg.geometry(geo_str)
        except tk.TclError:
            if hasattr(app, "_positioniere_im_hauptfenster"):
                app._positioniere_im_hauptfenster(dlg, 860, 780)
            else:
                dlg.geometry("860x780")
    else:
        if hasattr(app, "_positioniere_im_hauptfenster"):
            app._positioniere_im_hauptfenster(dlg, 860, 780)
        else:
            dlg.geometry("860x780")

    save_after_id: list[str | None] = [None]

    def _save_stats_geom() -> None:
        if not dlg.winfo_exists():
            return
        try:
            if dlg.state() in ("iconic", "zoomed"):
                return
        except Exception:
            pass
        try:
            dlg.update_idletasks()
            w = int(dlg.winfo_width())
            h = int(dlg.winfo_height())
            x = int(dlg.winfo_x())
            y = int(dlg.winfo_y())
            if w < 300 or h < 200 or x < -3000 or y < -3000:
                return
            _speichere_stats_dialog_state(
                app,
                {
                    "geometry": f"{w}x{h}+{x}+{y}",
                    "x": x,
                    "y": y,
                    "breite": w,
                    "hoehe": h,
                },
            )
        except Exception:
            pass

    def _schedule_stats_geom(_event=None) -> None:
        if _event is not None and getattr(_event, "widget", None) is not dlg:
            return
        if save_after_id[0] is not None:
            try:
                dlg.after_cancel(save_after_id[0])
            except Exception:
                pass
        try:
            save_after_id[0] = dlg.after(200, _save_stats_geom)
        except Exception:
            pass

    dlg.bind("<Configure>", _schedule_stats_geom, add="+")

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(0, weight=1)
    frm.rowconfigure(3, weight=1)

    now = datetime.now()
    heute_ende = now.replace(hour=23, minute=59, second=59, microsecond=999999)
    woche_ende = heute_ende + timedelta(days=7)

    store = getattr(app, "stats_store", None)
    if store is None and hasattr(app, "_get_fristen_stats_store"):
        store = app._get_fristen_stats_store()
    raw_stats = store.laden() if store is not None else {}
    summary = store.zusammenfassung(now) if store is not None else {
        "tag_datum": now.strftime("%d.%m.%Y"),
        "woche_von": (now - timedelta(days=now.weekday())).strftime("%d.%m.%Y"),
        "woche_bis": (now - timedelta(days=now.weekday()) + timedelta(days=6)).strftime("%d.%m.%Y"),
        "heute_erstellt": 0,
        "heute_erledigt": 0,
        "heute_verschoben": 0,
        "tagesziel": 10,
        "woche_erstellt": 0,
        "woche_erledigt": 0,
        "woche_verschoben": 0,
        "wochenziel": 45,
        "streak_tage": 0,
        "avg_durchlauf_sek": 0.0,
        "verschiebungen_map": {},
    }

    alle_eintraege = list(getattr(app, "all_items", None) or getattr(app, "aktuelle_fristen", None) or [])
    aeltere_geladen = bool(getattr(app, "aeltere_erledigte_geladen", False))
    db_zeitraum_txt = (
        "alle Erledigten (Archiv geladen)"
        if aeltere_geladen
        else "offen + Erledigte ≤ 12 Monate"
    )

    offene_az: dict[str, int] = {}
    alle_az_kandidaten: list[str] = []
    ueberfaellig = heute_faellig = naechste_7 = spaeter = notiz_cnt = 0
    for it in alle_eintraege:
        az_raw = (it.aktenzeichen or "").strip()
        if az_raw:
            alle_az_kandidaten.append(az_raw)
        if it.ist_notiz_vermerk:
            notiz_cnt += 1
            continue
        if not it.ist_erledigt:
            az = az_raw.lower()
            if az:
                offene_az[az] = offene_az.get(az, 0) + 1
            if it.datum is not None:
                if it.datum < now:
                    ueberfaellig += 1
                elif it.datum <= heute_ende:
                    heute_faellig += 1
                elif it.datum <= woche_ende:
                    naechste_7 += 1
                else:
                    spaeter += 1

    mehrfach_az = sum(1 for c in offene_az.values() if c >= 2)
    t_ziel = max(1, int(summary["tagesziel"]))
    w_ziel = max(1, int(summary["wochenziel"]))
    t_pct = min(100, int(round(summary["heute_erledigt"] / t_ziel * 100)))
    w_pct = min(100, int(round(summary["woche_erledigt"] / w_ziel * 100)))

    def _font(delta: int = 0, weight: str = "normal"):
        if hasattr(app, "_font_tuple"):
            return app._font_tuple(delta, weight)
        fam = str(getattr(getattr(app, "cfg", None), "schriftart", "Segoe UI") or "Segoe UI")
        sz = max(8, int(getattr(getattr(app, "cfg", None), "schriftgroesse", 10) or 10) + delta)
        return (fam, sz, weight)

    kpi_txt = (
        f"Zeitraum Tag: {summary['tag_datum']} | Woche: {summary['woche_von']}–{summary['woche_bis']} | Bestand: {db_zeitraum_txt}\n"
        f"Erstellt Heute/Woche: {summary.get('heute_erstellt', 0)}/{summary.get('woche_erstellt', 0)}  |  "
        f"Erledigt Heute/Woche: {summary['heute_erledigt']}/{summary['woche_erledigt']} (Ziel {t_ziel}/{w_ziel}: {t_pct}%/{w_pct}%)  |  "
        f"Verschoben Heute/Woche: {summary['heute_verschoben']}/{summary['woche_verschoben']}\n"
        f"Streak: {summary['streak_tage']}d  |  Ø Dauer: {summary['avg_durchlauf_sek']}s  |  "
        f"Offene AZ: {len(offene_az)} (davon ≥2 WV: {mehrfach_az})  |  "
        f"Überfällig: {ueberfaellig}  |  Heute: {heute_faellig}  |  ≤7T: {naechste_7}  |  Später: {spaeter}  |  Notiz-WV: {notiz_cnt}"
    )
    ttk.Label(frm, text=kpi_txt, justify=tk.LEFT, font=_font(0, "bold")).grid(
        row=0, column=0, sticky="w", pady=(0, 6)
    )

    chart_canvas = tk.Canvas(frm, height=176, bg="#f8fafc", highlightthickness=1, highlightbackground="#cbd5e1")
    chart_canvas.grid(row=1, column=0, sticky="ew", pady=(0, 8))
    tage_map = raw_stats.get("tage") if isinstance(raw_stats.get("tage"), dict) else {}
    chart_canvas.bind(
        "<Configure>",
        lambda _e: _zeichne_stats_diagramme(
            chart_canvas,
            heute_erledigt=int(summary["heute_erledigt"]),
            tagesziel=t_ziel,
            woche_erledigt=int(summary["woche_erledigt"]),
            wochenziel=w_ziel,
            ueberfaellig=ueberfaellig,
            heute_faellig=heute_faellig,
            naechste_7=naechste_7,
            spaeter=spaeter,
            tage_map=tage_map,
            referenz_zeit=now,
        ),
        add="+",
    )
    dlg.after_idle(
        lambda: _zeichne_stats_diagramme(
            chart_canvas,
            heute_erledigt=int(summary["heute_erledigt"]),
            tagesziel=t_ziel,
            woche_erledigt=int(summary["woche_erledigt"]),
            wochenziel=w_ziel,
            ueberfaellig=ueberfaellig,
            heute_faellig=heute_faellig,
            naechste_7=naechste_7,
            spaeter=spaeter,
            tage_map=tage_map,
            referenz_zeit=now,
        )
    )

    pro_akte = berechne_offene_wv_pro_akte(alle_eintraege, referenz_zeit=now)
    rubrum_map: dict[str, str] = {}
    az_liste = [str(r.get("aktenzeichen") or "").strip() for r in pro_akte if str(r.get("aktenzeichen") or "").strip()]
    repo_obj = getattr(app, "repo", None) or getattr(app, "wv_repo", None)
    if az_liste and repo_obj is not None and hasattr(repo_obj, "rubrum_fuer_akten_batch"):
        try:
            rubrum_map = repo_obj.rubrum_fuer_akten_batch(az_liste)
        except Exception:
            rubrum_map = {}

    sum_offen_akte = sum(int(r.get("offen") or 0) for r in pro_akte)
    sum_ueber_akte = sum(int(r.get("ueberfaellig") or 0) for r in pro_akte)
    nicht_abgelegt_cnt = _zaehle_nicht_abgelegte_akten(app, alle_az_kandidaten + az_liste)
    quote_offen_pro_akte = (sum_offen_akte / nicht_abgelegt_cnt) if nicht_abgelegt_cnt > 0 else 0.0
    quote_ueber_pro_akte = (sum_ueber_akte / nicht_abgelegt_cnt) if nicht_abgelegt_cnt > 0 else 0.0

    ttk.Label(
        frm,
        text=(
            f"Offene WV {sum_offen_akte} | pro Akte: {_formatiere_de_dezimal(quote_offen_pro_akte)} | "
            f"Überfällig {sum_ueber_akte}| {_formatiere_de_dezimal(quote_ueber_pro_akte)} pro Akte"
        ),
        justify=tk.LEFT,
        font=_font(0, "bold"),
    ).grid(row=2, column=0, sticky="w", pady=(0, 4))

    notebook = ttk.Notebook(frm)
    notebook.grid(row=3, column=0, sticky="nsew", pady=(0, 8))

    tab_typ = ttk.Frame(notebook, padding=4)
    tab_typ.columnconfigure(0, weight=1)
    tab_typ.rowconfigure(0, weight=1)
    notebook.add(tab_typ, text="Nach Typ")

    tree = ttk.Treeview(tab_typ, columns=("typ", "offen", "erledigt", "anteil"), show="headings", height=10)
    for col, h, w, anc in (
        ("typ", "Wiedervorlage-Typ / Bereich", 320, "w"),
        ("offen", "Offen", 110, "e"),
        ("erledigt", "Erledigt", 110, "e"),
        ("anteil", "Offen-Anteil", 130, "e"),
    ):
        tree.heading(col, text=h)
        tree.column(col, width=w, anchor=anc)

    typ_counts: dict[str, list[int]] = {t: [0, 0] for t in WV_TYPEN}
    total_offen = 0
    for it in alle_eintraege:
        if it.ist_notiz_vermerk:
            continue
        key = next((t for t in WV_TYPEN if t.lower() == (it.typ or "").strip().lower()), "Sonstiges")
        bucket = typ_counts.setdefault(key, [0, 0])
        if it.ist_erledigt:
            bucket[1] += 1
        else:
            bucket[0] += 1
            total_offen += 1

    for t_name in sorted(typ_counts.keys()):
        o_c, e_c = typ_counts[t_name]
        pct = f"{(o_c / total_offen * 100):.1f}%" if total_offen > 0 else "0.0%"
        tree.insert("", tk.END, values=(t_name, o_c, e_c, pct))

    sb_typ = ttk.Scrollbar(tab_typ, orient=tk.VERTICAL, command=tree.yview)
    tree.configure(yscrollcommand=sb_typ.set)
    tree.grid(row=0, column=0, sticky="nsew")
    sb_typ.grid(row=0, column=1, sticky="ns")

    tab_akte = ttk.Frame(notebook, padding=4)
    tab_akte.columnconfigure(0, weight=1)
    tab_akte.rowconfigure(0, weight=1)
    notebook.add(tab_akte, text="Offene WV pro Akte")

    akte_tree = ttk.Treeview(tab_akte, columns=("aktenzeichen", "rubrum", "offen", "ueberfaellig"), show="headings", height=10)
    akte_tree.heading("aktenzeichen", text="Aktenzeichen")
    akte_tree.heading("rubrum", text="Rubrum")
    akte_tree.heading("offen", text="Offen")
    akte_tree.heading("ueberfaellig", text="Davon überfällig")
    akte_tree.column("aktenzeichen", width=150, anchor="w", stretch=False)
    akte_tree.column("rubrum", width=420, anchor="w", stretch=True)
    akte_tree.column("offen", width=95, anchor="e", stretch=False)
    akte_tree.column("ueberfaellig", width=130, anchor="e", stretch=False)

    sb_akte = ttk.Scrollbar(tab_akte, orient=tk.VERTICAL, command=akte_tree.yview)
    akte_tree.configure(yscrollcommand=sb_akte.set)
    akte_tree.grid(row=0, column=0, sticky="nsew")
    sb_akte.grid(row=0, column=1, sticky="ns")

    for r in pro_akte:
        az_val = str(r.get("aktenzeichen") or "")
        rub_val = rubrum_map.get(az_val.lower(), "")
        off_val = int(r.get("offen") or 0)
        ueb_val = int(r.get("ueberfaellig") or 0)
        akte_tree.insert("", tk.END, values=(az_val, rub_val, off_val, ueb_val))

    def _on_akte_tree_double_click(event: tk.Event) -> None:
        row_iid = akte_tree.identify_row(event.y)
        if not row_iid:
            sel = akte_tree.selection()
            if not sel:
                return
            row_iid = sel[0]
        else:
            akte_tree.selection_set(row_iid)
            akte_tree.focus(row_iid)
        vals = akte_tree.item(row_iid, "values") or ()
        az_geklickt = str(vals[0] if len(vals) > 0 else "").strip()
        _oeffne_akte_aus_stats_zeile(app, az_geklickt, parent_win=dlg)

    akte_tree.bind("<Double-Button-1>", _on_akte_tree_double_click)

    notebook.select(tab_typ)

    gruende = raw_stats.get("verschiebe_gruende") if isinstance(raw_stats.get("verschiebe_gruende"), dict) else {}
    gruende_txt = ", ".join(f"{k}: {v}" for k, v in sorted(gruende.items(), key=lambda x: -int(x[1] or 0))[:5]) or "keine"
    v_map = summary.get("verschiebungen_map") or {}
    top_v = sorted(((k, int(v or 0)) for k, v in v_map.items()), key=lambda x: -x[1])[:3]
    top_txt = ", ".join(f"{k} ({c}x)" for k, c in top_v if c > 0) or "keine"

    footer = ttk.Label(
        frm,
        text=(
            f"Verschiebungen ({summary['tag_datum']} / KW {summary['woche_von']}–{summary['woche_bis']}): "
            f"{summary['heute_verschoben']}/{summary['woche_verschoben']}  |  Gründe (gesamt): {gruende_txt}\n"
            f"Dauerbrenner (gesamt): {top_txt}"
        ),
        justify=tk.LEFT,
        foreground="#334155",
    )
    footer.grid(row=4, column=0, sticky="w", pady=(0, 8))

    def _close() -> None:
        if save_after_id[0] is not None:
            try:
                dlg.after_cancel(save_after_id[0])
            except Exception:
                pass
        _save_stats_geom()
        setattr(app, win_attr, None)
        dlg.destroy()

    btns = ttk.Frame(frm)
    btns.grid(row=5, column=0, sticky="ew")
    if hasattr(app, "oeffne_erledigung_dialog"):
        ttk.Button(btns, text="Erledigung öffnen", command=lambda: (_close(), app.oeffne_erledigung_dialog())).pack(side=tk.LEFT)
    ttk.Button(btns, text="Schließen", command=_close).pack(side=tk.RIGHT)
    dlg.protocol("WM_DELETE_WINDOW", _close)


def oeffne_erledigung_dialog(app: "SokoIurFristenApp") -> None:
    if app._erledigung_win is not None and app._erledigung_win.winfo_exists():
        app._erledigung_win.lift()
        app._erledigung_win.focus_set()
        return

    saved_state = app._lade_erledigung_state()
    dlg = tk.Toplevel(app.root)
    app._erledigung_win = dlg
    dlg.title("Erledigung – Priorisierte Abarbeitung & Fokus")
    dlg.transient(app.root)

    geo_str = str(saved_state.get("geometry") or "").strip()
    if geo_str:
        try:
            dlg.geometry(geo_str)
        except tk.TclError:
            app._positioniere_im_hauptfenster(dlg, 1080, 690)
    else:
        app._positioniere_im_hauptfenster(dlg, 1080, 690)

    item_start_ts = [time.monotonic()]
    fokus_aktiv = [False]
    timer_sek = [25 * 60]
    timer_job: list[str | None] = [None]
    save_after_id: list[str | None] = [None]
    queue_rows: list[dict] = []
    q_sort_col = [str(saved_state.get("sort_col") or "")]
    q_sort_desc = [bool(saved_state.get("sort_desc") or False)]

    top = ttk.Frame(dlg, padding=(12, 8))
    top.pack(fill=tk.X)

    var_kpi = tk.StringVar(value="")
    ttk.Label(top, textvariable=var_kpi, font=app._font_tuple(0, "bold")).pack(side=tk.LEFT)

    var_timer = tk.StringVar(value="Fokus: 25:00")
    ttk.Label(top, textvariable=var_timer, foreground="#1f538d", font=app._font_tuple(1, "bold")).pack(side=tk.RIGHT, padx=(8, 4))

    def _tick_timer() -> None:
        if not dlg.winfo_exists():
            return
        if fokus_aktiv[0]:
            timer_sek[0] = max(0, timer_sek[0] - 1)
            m, s = divmod(timer_sek[0], 60)
            var_timer.set(f"Fokus: {m:02d}:{s:02d}")
            if timer_sek[0] == 0:
                fokus_aktiv[0] = False
                messagebox.showinfo("Fokus-Block beendet", "Kurze Pause einlegen – danach weiter mit der Queue.", parent=dlg)
            timer_job[0] = dlg.after(1000, _tick_timer)

    def _toggle_fokus() -> None:
        fokus_aktiv[0] = not fokus_aktiv[0]
        if fokus_aktiv[0]:
            btn_fokus.configure(text="Fokus pausieren")
            timer_job[0] = dlg.after(1000, _tick_timer)
        else:
            btn_fokus.configure(text="Fokus starten (25m)")
            if timer_job[0] is not None:
                dlg.after_cancel(timer_job[0])
                timer_job[0] = None

    btn_fokus = ttk.Button(top, text="Fokus starten (25m)", command=_toggle_fokus)
    btn_fokus.pack(side=tk.RIGHT, padx=4)

    flt = ttk.Frame(dlg, padding=(12, 0, 12, 6))
    flt.pack(fill=tk.X)
    saved_bucket = str(saved_state.get("bucket") or "ALLE")
    var_bucket = tk.StringVar(value=saved_bucket)
    ttk.Label(flt, text="Queue-Stufe:").pack(side=tk.LEFT)
    cb_bucket = ttk.Combobox(
        flt,
        textvariable=var_bucket,
        values=["ALLE", "ueberfaellig", "heute", "naechste_tage", "notiz_wv", "spaeter"],
        state="readonly",
        width=16,
    )
    cb_bucket.pack(side=tk.LEFT, padx=(4, 12))

    def _ziele_dialog() -> None:
        cur = app.stats_store.laden()
        z_dlg = tk.Toplevel(dlg)
        z_dlg.title("Tages- & Wochenziele (JSON)")
        z_dlg.transient(dlg)
        z_dlg.grab_set()
        app._positioniere_im_hauptfenster(z_dlg, 320, 170)
        frm_z = ttk.Frame(z_dlg, padding=12)
        frm_z.pack(fill=tk.BOTH, expand=True)
        v_tag = tk.StringVar(value=str(cur.get("tagesziel") or 10))
        v_woche = tk.StringVar(value=str(cur.get("wochenziel") or 45))
        ttk.Label(frm_z, text="Tagesziel:").grid(row=0, column=0, sticky="e", padx=4, pady=4)
        ttk.Entry(frm_z, textvariable=v_tag, width=8).grid(row=0, column=1, sticky="w", pady=4)
        ttk.Label(frm_z, text="Wochenziel:").grid(row=1, column=0, sticky="e", padx=4, pady=4)
        ttk.Entry(frm_z, textvariable=v_woche, width=8).grid(row=1, column=1, sticky="w", pady=4)

        def _save_z() -> None:
            try:
                app.stats_store.setze_ziele(int(v_tag.get()), int(v_woche.get()))
            except ValueError:
                return
            z_dlg.destroy()
            _refresh_kpi()

        ttk.Button(frm_z, text="Speichern", command=_save_z).grid(row=2, column=0, columnspan=2, pady=(8, 0))

    ttk.Button(flt, text="Ziele (JSON)", command=_ziele_dialog).pack(side=tk.LEFT)

    body = ttk.PanedWindow(dlg, orient=tk.HORIZONTAL)
    body.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 8))

    left = ttk.Frame(body)
    body.add(left, weight=3)
    default_cols = ("bucket", "score", "az", "rubrum", "typ", "datum", "v", "text")
    q_tree = ttk.Treeview(left, columns=default_cols, show="headings", selectmode="browse")
    col_defaults = {
        "bucket": ("Stufe", 105),
        "score": ("Score", 60),
        "az": ("AZ", 90),
        "rubrum": ("Rubrum", 210),
        "typ": ("Typ", 50),
        "datum": ("Datum", 85),
        "v": ("Versch.", 65),
        "text": ("Vorgang", 320),
    }
    sortable_cols = {"bucket", "score", "az", "rubrum", "typ", "datum", "text"}
    bucket_sort_rank = {
        "ueberfaellig": 0,
        "heute": 1,
        "naechste_tage": 2,
        "notiz_wv": 3,
        "spaeter": 4,
    }
    saved_order = saved_state.get("columns_order")
    if isinstance(saved_order, list) and set(saved_order) == set(default_cols):
        q_tree["displaycolumns"] = tuple(saved_order)

    def _update_q_headings() -> None:
        for c_key, (h_txt, _w) in col_defaults.items():
            label = h_txt
            if c_key in sortable_cols and q_sort_col[0] == c_key:
                label = f"{h_txt} {'▼' if q_sort_desc[0] else '▲'}"
            if c_key in sortable_cols:
                q_tree.heading(c_key, text=label, command=lambda c=c_key: _on_q_heading_click(c))
            else:
                q_tree.heading(c_key, text=label)

    def _on_q_heading_click(col: str) -> None:
        if col not in sortable_cols:
            return
        if q_sort_col[0] == col:
            q_sort_desc[0] = not q_sort_desc[0]
        else:
            q_sort_col[0] = col
            q_sort_desc[0] = False
        _update_q_headings()
        _reload_queue(0)
        _schedule_save_state()

    for col, (_h, w) in col_defaults.items():
        saved_w = (saved_state.get("column_widths") or {}).get(col)
        width_val = int(saved_w) if isinstance(saved_w, (int, float)) and saved_w >= 30 else w
        q_tree.column(col, width=width_val, anchor="w")
    _update_q_headings()
    q_tree.pack(fill=tk.BOTH, expand=True)

    right = ttk.LabelFrame(body, text="Aktueller Vorgang & logicc.com-Prompts", padding=10)
    right.pack_propagate(False)
    body.add(right, weight=2)

    lbl_detail = ttk.Label(right, text="", wraplength=380, justify=tk.LEFT)
    lbl_detail.pack(anchor="w", pady=(0, 6))

    ttk.Label(right, text="Optionaler Erledigungsvermerk:").pack(anchor="w")
    txt_vermerk = tk.Text(right, height=3, wrap="word")
    txt_vermerk.pack(fill=tk.X, pady=(2, 6))

    ttk.Label(right, text="Verschiebe-Grund (gemerkte Vorschläge / Eigeneingabe):").pack(anchor="w")
    vorschlags_liste = app.stats_store.vorgeschlagene_verschiebe_gruende()
    var_grund = tk.StringVar(value=vorschlags_liste[0] if vorschlags_liste else "Rücksprache Mandant")
    cb_grund = ttk.Combobox(right, textvariable=var_grund, values=vorschlags_liste, width=36)
    cb_grund.pack(fill=tk.X, pady=(2, 8))

    def _aktualisiere_grund_vorschlaege() -> None:
        werte = app.stats_store.vorgeschlagene_verschiebe_gruende()
        if cb_grund.winfo_exists():
            cb_grund["values"] = werte

    def _merke_aktuelle_eingabe_als_grund(_event=None) -> None:
        txt_g = " ".join(var_grund.get().split()).strip()
        if txt_g:
            app.stats_store.merke_verschiebe_grund(txt_g, inkrement=False)
            _aktualisiere_grund_vorschlaege()

    cb_grund.bind("<FocusOut>", _merke_aktuelle_eingabe_als_grund)

    act = tk.Frame(right)
    act.pack(fill=tk.X, pady=(0, 8))

    def _aktuelles_row() -> dict | None:
        sel = q_tree.selection()
        if not sel:
            return None
        idx = int(sel[0])
        return queue_rows[idx] if 0 <= idx < len(queue_rows) else None

    def _on_select(_e=None) -> None:
        row = _aktuelles_row()
        item_start_ts[0] = time.monotonic()
        if not row:
            lbl_detail.configure(text="Kein Eintrag ausgewählt.")
            return
        it: WiedervorlageEintrag = row["item"]
        dt_s = it.datum.strftime("%d.%m.%Y") if it.datum else "-"
        rub_s = str(row.get("rubrum") or "").strip()
        rub_part = f" | {rub_s}" if rub_s else ""
        lbl_detail.configure(
            text=f"AZ: {it.aktenzeichen}{rub_part} | Typ: {it.typ} | Datum: {dt_s} | Score: {row['score']}\n{it.text}"
        )
        txt_vermerk.delete("1.0", tk.END)
        if it.erledigungsvermerk:
            txt_vermerk.insert("1.0", it.erledigungsvermerk)

    def _on_double_click(_e=None) -> None:
        row = _aktuelles_row()
        if not row:
            return
        it: WiedervorlageEintrag = row["item"]
        if it.ist_notiz_vermerk and it.notiz_pfad:
            app.oeffne_markdown_editor(it)
        elif it.aktenzeichen:
            app.akte_oeffnen(it.aktenzeichen)

    def _refresh_kpi() -> None:
        s = app.stats_store.zusammenfassung()
        var_kpi.set(
            f"Heute ({s['tag_datum']}): {s['heute_erledigt']}/{s['tagesziel']} (NF:{s['heute_notfristen']} WV:{s['heute_wv']}) | "
            f"Woche: {s['woche_erledigt']}/{s['wochenziel']} | Streak: {s['streak_tage']}d | "
            f"Ø {s['avg_durchlauf_sek']}s | Versch.: {s['heute_verschoben']}"
        )

    def _reload_queue(select_idx: int = 0) -> None:
        nonlocal queue_rows
        summary = app.stats_store.zusammenfassung()
        rows = baue_erledigung_queue(app.all_items, verschiebe_counts=summary["verschiebungen_map"])
        b_flt = var_bucket.get()
        if b_flt != "ALLE":
            rows = [r for r in rows if r["bucket"] == b_flt]

        rubrum_cache = getattr(app.repo, "_rubrum_cache", None)
        cache_is_dict = isinstance(rubrum_cache, dict)
        fehlend_az: list[str] = []
        gesehen_fehlend: set[str] = set()

        for r in rows:
            it: WiedervorlageEintrag = r["item"]
            az_clean = (it.aktenzeichen or "").strip()
            rub_txt = ""
            if az_clean and cache_is_dict:
                az_low = az_clean.lower()
                cached_r = rubrum_cache.get(az_low)
                if cached_r is not None:
                    rub_txt = cached_r[0]
                elif az_low not in gesehen_fehlend:
                    gesehen_fehlend.add(az_low)
                    fehlend_az.append(az_clean)
            r["rubrum"] = rub_txt

        s_col = q_sort_col[0]
        s_desc = q_sort_desc[0]
        if s_col == "bucket":
            rows.sort(
                key=lambda r: (
                    bucket_sort_rank.get(str(r.get("bucket") or ""), 99),
                    str(r.get("bucket") or ""),
                    int(r["item"].id),
                ),
                reverse=s_desc,
            )
        elif s_col == "score":
            rows.sort(key=lambda r: (int(r.get("score") or 0), int(r["item"].id)), reverse=s_desc)
        elif s_col == "az":
            rows.sort(key=lambda r: ((r["item"].aktenzeichen or "").strip().lower(), int(r["item"].id)), reverse=s_desc)
        elif s_col == "rubrum":
            rows.sort(key=lambda r: (str(r.get("rubrum") or "").strip().lower(), int(r["item"].id)), reverse=s_desc)
        elif s_col == "typ":
            rows.sort(
                key=lambda r: (
                    99 if r["item"].ist_notiz_vermerk else app.TYP_SORT_RANK.get((r["item"].typ or "").strip().lower(), 98),
                    (r["item"].typ or "").strip().lower(),
                    int(r["item"].id),
                ),
                reverse=s_desc,
            )
        elif s_col == "datum":
            if s_desc:
                rows.sort(
                    key=lambda r: (
                        r["item"].datum is None,
                        -(r["item"].datum.timestamp()) if r["item"].datum is not None else 0.0,
                        int(r["item"].id),
                    )
                )
            else:
                rows.sort(key=lambda r: (r["item"].datum is None, r["item"].datum or datetime.max, int(r["item"].id)))
        elif s_col == "text":
            rows.sort(key=lambda r: ((r["item"].text or "").strip().lower(), int(r["item"].id)), reverse=s_desc)

        queue_rows = rows
        q_tree.delete(*q_tree.get_children())
        for i, r in enumerate(queue_rows):
            it: WiedervorlageEintrag = r["item"]
            q_tree.insert(
                "",
                tk.END,
                iid=str(i),
                values=(
                    r["bucket"],
                    r["score"],
                    it.aktenzeichen,
                    r.get("rubrum", ""),
                    "📝" if it.ist_notiz_vermerk else typ_als_symbol(it.typ),
                    it.datum.strftime("%d.%m.%y") if it.datum else "",
                    r["verschiebe_count"],
                    it.text,
                ),
            )
        if queue_rows:
            idx = max(0, min(select_idx, len(queue_rows) - 1))
            q_tree.selection_set(str(idx))
            q_tree.focus(str(idx))
            q_tree.see(str(idx))
        _on_select()
        _refresh_kpi()
        _aktualisiere_grund_vorschlaege()

        if fehlend_az and not app.ist_offline_aktiv:
            cur_idx = int(q_tree.selection()[0]) if q_tree.selection() else 0
            app._rubrum_im_hintergrund_nachladen(
                fehlend_az,
                on_complete=lambda idx_keep=cur_idx: _reload_queue(idx_keep) if dlg.winfo_exists() else None,
            )

    def _erledigen_jetzt() -> None:
        row = _aktuelles_row()
        if not row:
            return
        it: WiedervorlageEintrag = row["item"]
        if it.ist_notiz_vermerk:
            app.oeffne_markdown_editor(it)
            return
        if not app._zukunfts_wv_sicherstellen_oder_abbrechen(it, parent_win=dlg):
            return
        now = datetime.now()
        updated = WiedervorlageEintrag.from_dict(it.to_dict())
        updated.erledigt = now
        updated.erledigt_serial = datum_zu_wv_serial(now)
        vermerk = txt_vermerk.get("1.0", tk.END).strip()
        if vermerk:
            updated.erledigungsvermerk = vermerk
        dauer = max(0.0, time.monotonic() - item_start_ts[0])
        app._speichere_eintrag_sicher(updated, is_new=False)
        app.stats_store.registriere_erledigung(updated, dauer_sek=dauer, zeitpunkt=now)
        _reload_queue(int(q_tree.selection()[0]) if q_tree.selection() else 0)

    def _neu_und_erledigen_jetzt() -> None:
        row = _aktuelles_row()
        if not row:
            return
        ziel_item: WiedervorlageEintrag = row["item"]
        if ziel_item.ist_notiz_vermerk:
            app.oeffne_markdown_editor(ziel_item)
            return
        cur_idx = int(q_tree.selection()[0]) if q_tree.selection() else 0
        start_datum = standard_frist_datum_ein_monat()
        draft = WiedervorlageEintrag(
            id=0,
            aktenzeichen=ziel_item.aktenzeichen or app.cli_akte or "",
            datum=start_datum,
            datum_serial=datum_zu_wv_serial(start_datum),
            text="",
            typ="Wiedervorlage",
            sterne=max(1, int(ziel_item.sterne or 3)),
        )

        def _nach_neuanlage(_neu_gespeichert: WiedervorlageEintrag) -> None:
            now = datetime.now()
            updated = WiedervorlageEintrag.from_dict(ziel_item.to_dict())
            updated.erledigt = now
            updated.erledigt_serial = datum_zu_wv_serial(now)
            vermerk = txt_vermerk.get("1.0", tk.END).strip()
            if vermerk:
                updated.erledigungsvermerk = vermerk
            dauer = max(0.0, time.monotonic() - item_start_ts[0])
            app._speichere_eintrag_sicher(updated, is_new=False)
            app.stats_store.registriere_erledigung(updated, dauer_sek=dauer, zeitpunkt=now)
            if dlg.winfo_exists():
                _reload_queue(cur_idx)

        app._eintrag_bearbeiten_dialog(draft, is_new=True, on_saved=_nach_neuanlage)

    def _verschieben() -> None:
        row = _aktuelles_row()
        if not row:
            return
        it: WiedervorlageEintrag = row["item"]
        if it.ist_notiz_vermerk:
            app.oeffne_markdown_editor(it)
            return
        basis = it.datum or datetime.now()
        neu_dt = max(datetime.now() + timedelta(days=3), basis + timedelta(days=7))
        updated = WiedervorlageEintrag.from_dict(it.to_dict())
        updated.datum = neu_dt
        updated.datum_serial = datum_zu_wv_serial(neu_dt)
        grund = " ".join(var_grund.get().split()).strip() or "verschoben"
        app._speichere_eintrag_sicher(updated, is_new=False)
        app.stats_store.registriere_verschiebung(updated, grund=grund)
        _reload_queue(int(q_tree.selection()[0]) if q_tree.selection() else 0)

    def _prompt_vermerk() -> None:
        row = _aktuelles_row()
        if not row:
            return
        it: WiedervorlageEintrag = row["item"]
        prompt = (
            f"Formuliere einen sachlichen, aktenkundigen Erledigungsvermerk (max. 1–2 Sätze, Deutsch):\n"
            f"Typ={it.typ}, Aktenzeichen={it.aktenzeichen}, Text={it.text}"
        )
        kopiere_logicc_prompt(app, prompt)

    def _prompt_blockade() -> None:
        row = _aktuelles_row()
        if not row:
            return
        it: WiedervorlageEintrag = row["item"]
        prompt = (
            f"Diese Wiedervorlage wurde {row['verschiebe_count']}x verschoben (Grund: {var_grund.get()}). "
            f"Schlage 3 konkrete Mikro-Schritte (je max. 10 Min.) vor:\n"
            f"Typ={it.typ}, Aktenzeichen={it.aktenzeichen}, Text={it.text}"
        )
        kopiere_logicc_prompt(app, prompt)

    btn_e_erl = ttk.Button(act, text="Erledigen", command=_erledigen_jetzt)
    btn_e_neu_erl = ttk.Button(act, text="Neu + Erl.", command=_neu_und_erledigen_jetzt)
    btn_e_verschieben = ttk.Button(act, text="Verschieben (+7T)", command=_verschieben)
    btn_e_akte = ttk.Button(
        act,
        text="Akte öffnen",
        command=lambda: app.akte_oeffnen(_aktuelles_row()["item"].aktenzeichen) if _aktuelles_row() else None,
    )
    layout_zeile_umbrechend(act, [btn_e_erl, btn_e_neu_erl, btn_e_verschieben, btn_e_akte], pad_x=3, pad_y=2)

    prompt_row = ttk.Frame(right)
    prompt_row.pack(fill=tk.X, pady=(4, 0))
    prompt_row.columnconfigure(0, weight=1)
    prompt_row.columnconfigure(1, weight=1)
    ttk.Button(prompt_row, text="logicc.com Prompt: Vermerk", command=_prompt_vermerk).grid(row=0, column=0, sticky="ew", padx=(0, 3))
    ttk.Button(prompt_row, text="logicc.com Prompt: Blockade lösen", command=_prompt_blockade).grid(row=0, column=1, sticky="ew", padx=(3, 0))

    q_tree.bind("<<TreeviewSelect>>", _on_select)
    q_tree.bind("<Double-Button-1>", _on_double_click)
    cb_bucket.bind("<<ComboboxSelected>>", lambda _e: (_reload_queue(0), _schedule_save_state()))

    def _save_dialog_state() -> None:
        if not dlg.winfo_exists() or dlg.state() in ("iconic", "zoomed"):
            return
        disp = q_tree["displaycolumns"]
        cols_order = list(disp) if disp and disp != ("#all",) else list(default_cols)
        col_widths = {c: int(q_tree.column(c, "width")) for c in default_cols}
        sash_x: int | None = None
        try:
            sash_x = int(body.sashpos(0))
        except Exception:
            sash_x = None
        state_payload = {
            "geometry": dlg.geometry(),
            "bucket": var_bucket.get(),
            "columns_order": cols_order,
            "column_widths": col_widths,
            "sort_col": q_sort_col[0],
            "sort_desc": q_sort_desc[0],
        }
        if sash_x is not None and sash_x > 0:
            state_payload["sash_pos"] = sash_x
        app._speichere_erledigung_state(state_payload)

    def _schedule_save_state(_event=None) -> None:
        if save_after_id[0] is not None:
            try:
                dlg.after_cancel(save_after_id[0])
            except Exception:
                pass
        try:
            save_after_id[0] = dlg.after(200, _save_dialog_state)
        except Exception:
            pass

    app._erledigung_save_state_fn = _save_dialog_state
    dlg.bind("<Configure>", _schedule_save_state, add="+")
    body.bind("<ButtonRelease-1>", _schedule_save_state, add="+")
    q_tree.bind("<ButtonRelease-1>", _schedule_save_state, add="+")

    saved_sash = saved_state.get("sash_pos")
    if isinstance(saved_sash, (int, float)) and saved_sash > 80:
        def _restore_sash() -> None:
            if not dlg.winfo_exists():
                return
            dlg.update_idletasks()
            total_w = int(body.winfo_width())
            if total_w > 200:
                clamped = max(120, min(total_w - 180, int(saved_sash)))
                try:
                    body.sashpos(0, clamped)
                except Exception:
                    pass
        dlg.after(60, _restore_sash)

    def _close() -> None:
        if save_after_id[0] is not None:
            try:
                dlg.after_cancel(save_after_id[0])
            except Exception:
                pass
        _save_dialog_state()
        app._erledigung_save_state_fn = None
        if timer_job[0] is not None:
            dlg.after_cancel(timer_job[0])
        app._erledigung_win = None
        dlg.destroy()

    dlg.protocol("WM_DELETE_WINDOW", _close)
    _reload_queue(0)
