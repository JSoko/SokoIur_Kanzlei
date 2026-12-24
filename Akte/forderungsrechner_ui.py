# -*- coding: utf-8 -*-
r"""
SokoIur Akte: Forderungsrechner / Forderungsaufstellung (Markdown- und Word-Export).
Unterstuetzt mehrere Hauptforderungen, Nebenforderungen, Zahlungseingaenge
sowie aktenbezogenes Speichern und Laden (inkl. mehrerer Aufstellungen je Akte).
"""
from __future__ import annotations

import json
import platform
import re
import sys
import tkinter as tk
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

_AKTE_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _AKTE_DIR.parent
for _p in (_PROJECT_ROOT, _AKTE_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from akte_config import split_aktenzeichen
from si_core.markdown_word import kopiere_markdown_fuer_word_in_zwischenablage
from si_core.siu_io import (
    SiuManager,
    atomic_write_bytes,
    ermittle_siu_datei_pfad,
    get_ini_ci,
    lese_rubrum_aus_siu,
    read_ini_safe,
    write_ini_cp1252,
)
from si_core.zins_repo import (
    BasiszinssatzEintrag,
    _basiszins_fuer_datum,
    format_de_betrag,
    format_de_prozent,
    lade_basiszins_tabelle,
    parse_de_datum,
    parse_de_decimal,
)

FENSTER_SEKTION = "ForderungsrechnerFenster"


@dataclass
class ForderungsPosten:
    art: str  # "HAUPTFORDERUNG" | "NEBENFORDERUNG"
    bezeichnung: str
    betrag: Decimal
    wertstellung: date
    zinssatz: Decimal
    nach_basiszins: bool
    zins_ab: date


@dataclass
class ZahlungEintrag:
    datum: date
    betrag: Decimal
    verrechnung: str  # "367_BGB" | "HAUPTFORDERUNG" | "NEBENFORDERUNG"
    bezeichnung: str = ""


def _zinsen_im_zeitraum(
    *,
    kapital: Decimal,
    von_dt: date,
    bis_dt: date,
    zinssatz: Decimal,
    nach_basiszins: bool,
    tabelle: list[BasiszinssatzEintrag],
) -> tuple[Decimal, int]:
    if kapital <= 0 or bis_dt <= von_dt:
        return Decimal("0.00"), 0

    tage_gesamt = (bis_dt - von_dt).days
    zinsen = Decimal("0.00")
    cur = von_dt
    while cur < bis_dt:
        naechster_wechsel = date(cur.year, 7, 1) if cur.month < 7 else date(cur.year + 1, 1, 1)
        seg_ende = min(bis_dt, naechster_wechsel)
        seg_tage = (seg_ende - cur).days
        if seg_tage > 0:
            eff_satz = (_basiszins_fuer_datum(tabelle, cur) + zinssatz) if nach_basiszins else zinssatz
            zinsen += (kapital * eff_satz * Decimal(seg_tage)) / Decimal("36500")
        cur = seg_ende
    return zinsen, tage_gesamt


def _tageszins_fuer_datum(
    *,
    kapital: Decimal,
    stichtag: date,
    zinssatz: Decimal,
    nach_basiszins: bool,
    tabelle: list[BasiszinssatzEintrag],
) -> Decimal:
    if kapital <= 0:
        return Decimal("0.00")
    eff_satz = (_basiszins_fuer_datum(tabelle, stichtag) + zinssatz) if nach_basiszins else zinssatz
    return (kapital * eff_satz / Decimal("36500")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def erstelle_forderungsaufstellung_markdown(
    *,
    stand_datum: date,
    forderungen: list[ForderungsPosten],
    zahlungen: list[ZahlungEintrag],
    tabelle: list[BasiszinssatzEintrag],
    aktenzeichen: str = "",
    rubrum: str = "",
) -> str:
    morgen = stand_datum + timedelta(days=1)

    hf_posten = [p for p in forderungen if p.art == "HAUPTFORDERUNG" and p.betrag > 0]
    nf_posten = [p for p in forderungen if p.art == "NEBENFORDERUNG" and p.betrag > 0]

    hf_offen_liste = [p.betrag for p in hf_posten]
    nf_offen_liste = [p.betrag for p in nf_posten]
    hf_zinsen_roh = Decimal("0.00")
    nf_zinsen_roh = Decimal("0.00")

    cur_hf_dates = [max(p.wertstellung, p.zins_ab) for p in hf_posten]
    cur_nf_dates = [max(p.wertstellung, p.zins_ab) for p in nf_posten]

    zahlungen_summe = Decimal("0.00")
    verrechnet_zinsen = Decimal("0.00")

    position_md: list[str] = ["## Positionen", ""]
    if aktenzeichen.strip():
        rub_txt = f" – {rubrum.strip()}" if rubrum.strip() else ""
        position_md.append(f"- **Akte:** {aktenzeichen.strip()}{rub_txt}")

    for p in hf_posten:
        bez = f" ({p.bezeichnung.strip()})" if p.bezeichnung.strip() else ""
        position_md.append(
            f"- **Hauptforderung{bez}:** {format_de_betrag(p.betrag)} € "
            f"(Wertstellung {p.wertstellung.strftime('%d.%m.%Y')}, "
            f"verzinslich mit {format_de_prozent(p.zinssatz)}% "
            f"{'über Basiszinssatz' if p.nach_basiszins else 'Festzins'} ab {p.zins_ab.strftime('%d.%m.%Y')})"
        )

    for p in nf_posten:
        bez = f" ({p.bezeichnung.strip()})" if p.bezeichnung.strip() else ""
        position_md.append(
            f"- **Nebenforderung{bez}:** {format_de_betrag(p.betrag)} € "
            f"(Wertstellung {p.wertstellung.strftime('%d.%m.%Y')}, "
            f"verzinslich mit {format_de_prozent(p.zinssatz)}% "
            f"{'über Basiszinssatz' if p.nach_basiszins else 'Festzins'} ab {p.zins_ab.strftime('%d.%m.%Y')})"
        )

    def _fortschreiben_zinsen(bis_dt: date) -> None:
        nonlocal hf_zinsen_roh, nf_zinsen_roh
        if bis_dt <= date.min:
            return
        for idx, p in enumerate(hf_posten):
            if bis_dt > cur_hf_dates[idx] and p.zinssatz != 0 and hf_offen_liste[idx] > 0:
                z_add, _ = _zinsen_im_zeitraum(
                    kapital=hf_offen_liste[idx],
                    von_dt=cur_hf_dates[idx],
                    bis_dt=bis_dt,
                    zinssatz=p.zinssatz,
                    nach_basiszins=p.nach_basiszins,
                    tabelle=tabelle,
                )
                hf_zinsen_roh += z_add
                cur_hf_dates[idx] = bis_dt
        for idx, p in enumerate(nf_posten):
            if bis_dt > cur_nf_dates[idx] and p.zinssatz != 0 and nf_offen_liste[idx] > 0:
                z_add, _ = _zinsen_im_zeitraum(
                    kapital=nf_offen_liste[idx],
                    von_dt=cur_nf_dates[idx],
                    bis_dt=bis_dt,
                    zinssatz=p.zinssatz,
                    nach_basiszins=p.nach_basiszins,
                    tabelle=tabelle,
                )
                nf_zinsen_roh += z_add
                cur_nf_dates[idx] = bis_dt

    def _tilge_liste(betrag: Decimal, liste: list[Decimal]) -> Decimal:
        rest = betrag
        for i in range(len(liste)):
            if rest <= 0:
                break
            tilg = min(rest, liste[i])
            liste[i] -= tilg
            rest -= tilg
        return betrag - rest

    zahlungs_md: list[str] = []
    events = sorted([z for z in zahlungen if z.betrag > 0], key=lambda z: z.datum)

    for z in events:
        z_dt = min(z.datum, stand_datum)
        _fortschreiben_zinsen(z_dt)

        rest = z.betrag
        zahlungen_summe += z.betrag
        bez_z = f" ({z.bezeichnung.strip()})" if z.bezeichnung.strip() else ""

        if z.verrechnung == "367_BGB":
            zins_pool = max(Decimal("0.00"), hf_zinsen_roh + nf_zinsen_roh - verrechnet_zinsen)
            auf_zins = min(rest, zins_pool)
            verrechnet_zinsen += auf_zins
            rest -= auf_zins

            auf_nf = _tilge_liste(rest, nf_offen_liste)
            rest -= auf_nf

            auf_hf = _tilge_liste(rest, hf_offen_liste)
            rest -= auf_hf

            verr_text = (
                f"§ 367 BGB (Zinsen: {format_de_betrag(auf_zins)} €, "
                f"NF: {format_de_betrag(auf_nf)} €, HF: {format_de_betrag(auf_hf)} €)"
            )
        elif z.verrechnung == "NEBENFORDERUNG":
            auf_nf = _tilge_liste(rest, nf_offen_liste)
            rest -= auf_nf
            auf_hf = _tilge_liste(rest, hf_offen_liste) if rest > 0 else Decimal("0.00")
            verr_text = f"Nebenforderung ({format_de_betrag(auf_nf)} €)"
        else:
            auf_hf = _tilge_liste(rest, hf_offen_liste)
            rest -= auf_hf
            auf_nf = _tilge_liste(rest, nf_offen_liste) if rest > 0 else Decimal("0.00")
            verr_text = f"Hauptforderung ({format_de_betrag(auf_hf)} €)"

        zahlungs_md.append(
            f"- **Zahlung{bez_z}:** -{format_de_betrag(z.betrag)} € "
            f"(Wertstellung {z.datum.strftime('%d.%m.%Y')}, Verrechnung: {verr_text})"
        )

    _fortschreiben_zinsen(stand_datum)

    if zahlungs_md:
        position_md.append("")
        position_md.append("### Zahlungen")
        position_md.extend(zahlungs_md)

    hf_offen_sum = sum(hf_offen_liste, Decimal("0.00"))
    nf_offen_sum = sum(nf_offen_liste, Decimal("0.00"))
    zinsen_offen = max(Decimal("0.00"), (hf_zinsen_roh + nf_zinsen_roh - verrechnet_zinsen)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    hf_q = hf_offen_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    nf_q = nf_offen_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    zahl_q = zahlungen_summe.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    gesamt_q = (hf_q + nf_q + zinsen_offen).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    tageszins_gesamt = Decimal("0.00")
    for idx, p in enumerate(hf_posten):
        tageszins_gesamt += _tageszins_fuer_datum(
            kapital=hf_offen_liste[idx],
            stichtag=morgen,
            zinssatz=p.zinssatz,
            nach_basiszins=p.nach_basiszins,
            tabelle=tabelle,
        )
    for idx, p in enumerate(nf_posten):
        tageszins_gesamt += _tageszins_fuer_datum(
            kapital=nf_offen_liste[idx],
            stichtag=morgen,
            zinssatz=p.zinssatz,
            nach_basiszins=p.nach_basiszins,
            tabelle=tabelle,
        )
    tageszins_gesamt = tageszins_gesamt.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    zusammenfassung = [
        "",
        "---",
        f"Gesamtforderung Stand {stand_datum.strftime('%d.%m.%Y')}:",
        f"- Gesamt: {format_de_betrag(gesamt_q)} €",
        f"- Hauptforderung: {format_de_betrag(hf_q)} €",
        f"- Nebenforderung: {format_de_betrag(nf_q)} €",
        f"- Zinsen: {format_de_betrag(zinsen_offen)} €",
        f"- Zahlungen: -{format_de_betrag(zahl_q)} €",
        "",
        f"Zuzüglich Tageszins in Höhe von {format_de_betrag(tageszins_gesamt)} € ab dem {morgen.strftime('%d.%m.%Y')}",
    ]
    return "\n".join(position_md + zusammenfassung)


def _formatiere_aufzaehlung_deutsch(teile: list[str]) -> str:
    if not teile:
        return ""
    if len(teile) == 1:
        return teile[0]
    if len(teile) == 2:
        return f"{teile[0]} und {teile[1]}"
    return ", ".join(teile[:-1]) + f" und {teile[-1]}"


def erstelle_forderungsaufstellung_tabelle_markdown(
    *,
    stand_datum: date,
    forderungen: list[ForderungsPosten],
    zahlungen: list[ZahlungEintrag],
    tabelle: list[BasiszinssatzEintrag],
    aktenzeichen: str = "",
    rubrum: str = "",
) -> str:
    """Erstellt die Forderungsaufstellung als Tabelle mit Zusammenfassung im Fließtext."""
    morgen = stand_datum + timedelta(days=1)

    hf_posten = [p for p in forderungen if p.art == "HAUPTFORDERUNG" and p.betrag > 0]
    nf_posten = [p for p in forderungen if p.art == "NEBENFORDERUNG" and p.betrag > 0]

    hf_offen_liste = [p.betrag for p in hf_posten]
    nf_offen_liste = [p.betrag for p in nf_posten]
    hf_zinsen_roh = Decimal("0.00")
    nf_zinsen_roh = Decimal("0.00")

    cur_hf_dates = [max(p.wertstellung, p.zins_ab) for p in hf_posten]
    cur_nf_dates = [max(p.wertstellung, p.zins_ab) for p in nf_posten]

    zahlungen_summe = Decimal("0.00")
    verrechnet_zinsen = Decimal("0.00")

    def _esc_cell(txt: str) -> str:
        return (txt or "").replace("|", "/").replace("\r", " ").replace("\n", " ").strip()

    zeilen: list[str] = []
    if aktenzeichen.strip():
        rub_txt = f" – {rubrum.strip()}" if rubrum.strip() else ""
        zeilen.append(f"## Forderungsaufstellung – Akte {_esc_cell(aktenzeichen + rub_txt)}")
        zeilen.append("")

    zeilen.extend([
        "| Art / Position | Wertstellung | Verzinsung / Verrechnung | Betrag € |",
        "| :--- | :---: | :--- | ---: |",
    ])

    for p in hf_posten:
        bez = f" ({_esc_cell(p.bezeichnung)})" if p.bezeichnung.strip() else ""
        zins_txt = (
            f"{format_de_prozent(p.zinssatz)}% "
            f"{'über Basiszinssatz' if p.nach_basiszins else 'Festzins'} ab {p.zins_ab.strftime('%d.%m.%Y')}"
        )
        zeilen.append(
            f"| Hauptforderung{bez} | {p.wertstellung.strftime('%d.%m.%Y')} | {zins_txt} | {format_de_betrag(p.betrag)} |"
        )

    for p in nf_posten:
        bez = f" ({_esc_cell(p.bezeichnung)})" if p.bezeichnung.strip() else ""
        zins_txt = (
            f"{format_de_prozent(p.zinssatz)}% "
            f"{'über Basiszinssatz' if p.nach_basiszins else 'Festzins'} ab {p.zins_ab.strftime('%d.%m.%Y')}"
        )
        zeilen.append(
            f"| Nebenforderung{bez} | {p.wertstellung.strftime('%d.%m.%Y')} | {zins_txt} | {format_de_betrag(p.betrag)} |"
        )

    def _fortschreiben_zinsen(bis_dt: date) -> None:
        nonlocal hf_zinsen_roh, nf_zinsen_roh
        if bis_dt <= date.min:
            return
        for idx, p in enumerate(hf_posten):
            if bis_dt > cur_hf_dates[idx] and p.zinssatz != 0 and hf_offen_liste[idx] > 0:
                z_add, _ = _zinsen_im_zeitraum(
                    kapital=hf_offen_liste[idx],
                    von_dt=cur_hf_dates[idx],
                    bis_dt=bis_dt,
                    zinssatz=p.zinssatz,
                    nach_basiszins=p.nach_basiszins,
                    tabelle=tabelle,
                )
                hf_zinsen_roh += z_add
                cur_hf_dates[idx] = bis_dt
        for idx, p in enumerate(nf_posten):
            if bis_dt > cur_nf_dates[idx] and p.zinssatz != 0 and nf_offen_liste[idx] > 0:
                z_add, _ = _zinsen_im_zeitraum(
                    kapital=nf_offen_liste[idx],
                    von_dt=cur_nf_dates[idx],
                    bis_dt=bis_dt,
                    zinssatz=p.zinssatz,
                    nach_basiszins=p.nach_basiszins,
                    tabelle=tabelle,
                )
                nf_zinsen_roh += z_add
                cur_nf_dates[idx] = bis_dt

    def _tilge_liste(betrag: Decimal, liste: list[Decimal]) -> Decimal:
        rest = betrag
        for i in range(len(liste)):
            if rest <= 0:
                break
            tilg = min(rest, liste[i])
            liste[i] -= tilg
            rest -= tilg
        return betrag - rest

    events = sorted([z for z in zahlungen if z.betrag > 0], key=lambda z: z.datum)
    for z in events:
        z_dt = min(z.datum, stand_datum)
        _fortschreiben_zinsen(z_dt)

        rest = z.betrag
        zahlungen_summe += z.betrag
        bez_z = f" ({_esc_cell(z.bezeichnung)})" if z.bezeichnung.strip() else ""

        if z.verrechnung == "367_BGB":
            zins_pool = max(Decimal("0.00"), hf_zinsen_roh + nf_zinsen_roh - verrechnet_zinsen)
            auf_zins = min(rest, zins_pool)
            verrechnet_zinsen += auf_zins
            rest -= auf_zins

            auf_nf = _tilge_liste(rest, nf_offen_liste)
            rest -= auf_nf

            auf_hf = _tilge_liste(rest, hf_offen_liste)
            rest -= auf_hf

            verr_text = (
                f"§ 367 BGB (Zinsen: {format_de_betrag(auf_zins)} €, "
                f"NF: {format_de_betrag(auf_nf)} €, HF: {format_de_betrag(auf_hf)} €)"
            )
        elif z.verrechnung == "NEBENFORDERUNG":
            auf_nf = _tilge_liste(rest, nf_offen_liste)
            rest -= auf_nf
            auf_hf = _tilge_liste(rest, hf_offen_liste) if rest > 0 else Decimal("0.00")
            verr_text = f"Nebenforderung ({format_de_betrag(auf_nf)} €)"
        else:
            auf_hf = _tilge_liste(rest, hf_offen_liste)
            rest -= auf_hf
            auf_nf = _tilge_liste(rest, nf_offen_liste) if rest > 0 else Decimal("0.00")
            verr_text = f"Hauptforderung ({format_de_betrag(auf_hf)} €)"

        zeilen.append(
            f"| Zahlung{bez_z} | {z.datum.strftime('%d.%m.%Y')} | {verr_text} | -{format_de_betrag(z.betrag)} |"
        )

    _fortschreiben_zinsen(stand_datum)

    hf_offen_sum = sum(hf_offen_liste, Decimal("0.00"))
    nf_offen_sum = sum(nf_offen_liste, Decimal("0.00"))
    zinsen_offen = max(Decimal("0.00"), (hf_zinsen_roh + nf_zinsen_roh - verrechnet_zinsen)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    hf_q = hf_offen_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    nf_q = nf_offen_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    zahl_q = zahlungen_summe.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    gesamt_q = (hf_q + nf_q + zinsen_offen).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    tageszins_gesamt = Decimal("0.00")
    for idx, p in enumerate(hf_posten):
        tageszins_gesamt += _tageszins_fuer_datum(
            kapital=hf_offen_liste[idx],
            stichtag=morgen,
            zinssatz=p.zinssatz,
            nach_basiszins=p.nach_basiszins,
            tabelle=tabelle,
        )
    for idx, p in enumerate(nf_posten):
        tageszins_gesamt += _tageszins_fuer_datum(
            kapital=nf_offen_liste[idx],
            stichtag=morgen,
            zinssatz=p.zinssatz,
            nach_basiszins=p.nach_basiszins,
            tabelle=tabelle,
        )
    tageszins_gesamt = tageszins_gesamt.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    posten_teile: list[str] = []
    if hf_posten:
        hf_label = "Hauptforderungen" if len(hf_posten) > 1 else "Hauptforderung"
        posten_teile.append(f"{hf_label} {format_de_betrag(hf_q)} €")
    if nf_posten:
        nf_label = "Nebenforderungen" if len(nf_posten) > 1 else "Nebenforderung"
        posten_teile.append(f"{nf_label} {format_de_betrag(nf_q)} €")
    if zinsen_offen > 0:
        posten_teile.append(f"Zinsen {format_de_betrag(zinsen_offen)} €")

    zusammenfassung_fließtext = (
        f"Gesamtforderung am {stand_datum.strftime('%d.%m.%Y')}: {format_de_betrag(gesamt_q)} €"
    )
    if posten_teile:
        zusammenfassung_fließtext += f", darin {_formatiere_aufzaehlung_deutsch(posten_teile)}."
    else:
        zusammenfassung_fließtext += "."
    if zahlungen_summe > 0:
        zusammenfassung_fließtext += f" Zahlungen bislang gesamt {format_de_betrag(zahl_q)} €."

    zeilen.extend([
        "",
        zusammenfassung_fließtext,
        f"Zuzüglich Tageszins in Höhe von {format_de_betrag(tageszins_gesamt)} € ab dem {morgen.strftime('%d.%m.%Y')}",
    ])
    return "\n".join(zeilen)


def _markdown_zu_einfachem_html(md_text: str) -> str:
    """Konvertiert Forderungsaufstellungs-Markdown (inkl. Tabellen) sauber in HTML fuer Word."""
    import html as _html

    def _inline(s: str) -> str:
        s_esc = _html.escape(s)
        s_esc = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s_esc)
        return s_esc

    def _split_row(line: str) -> list[str]:
        inner = line.strip()
        if inner.startswith("|"):
            inner = inner[1:]
        if inner.endswith("|"):
            inner = inner[:-1]
        return [c.strip() for c in inner.split("|")]

    def _is_sep_row(cells: list[str]) -> bool:
        return bool(cells) and all(re.fullmatch(r":?-{3,}:?", c.replace(" ", "")) for c in cells)

    lines = (md_text or "").splitlines()
    out: list[str] = []
    in_ul = False
    in_table = False
    table_header_done = False

    def _close_blocks() -> None:
        nonlocal in_ul, in_table, table_header_done
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_table:
            out.append("</tbody></table>")
            in_table = False
            table_header_done = False

    for raw in lines:
        line = raw.strip()
        if not line:
            _close_blocks()
            continue
        if line.startswith("|"):
            cells = _split_row(line)
            if _is_sep_row(cells):
                continue
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_table:
                out.append("<table><thead><tr>")
                for c in cells:
                    out.append(f"<th>{_inline(c)}</th>")
                out.append("</tr></thead><tbody>")
                in_table = True
                table_header_done = True
            else:
                out.append("<tr>")
                for idx, c in enumerate(cells):
                    align = " style='text-align:right;'" if idx == len(cells) - 1 and len(cells) in (2, 4) else ""
                    out.append(f"<td{align}>{_inline(c)}</td>")
                out.append("</tr>")
            continue

        _close_blocks()
        if line == "---":
            out.append("<hr>")
            continue
        if line.startswith("### "):
            out.append(f"<h3>{_inline(line[4:])}</h3>")
            continue
        if line.startswith("## "):
            out.append(f"<h2>{_inline(line[3:])}</h2>")
            continue
        if line.startswith("# "):
            out.append(f"<h1>{_inline(line[2:])}</h1>")
            continue
        if line.startswith("- "):
            out.append(f"<ul><li>{_inline(line[2:])}</li></ul>")
            continue
        out.append(f"<p>{_inline(line)}</p>")

    _close_blocks()

    body = "\n".join(out)
    return (
        "<html><head><meta charset='utf-8'>"
        "<style>"
        "body{font-family:Calibri,Arial,sans-serif;font-size:10.5pt;color:#000;}"
        "h2{font-size:13pt;margin:0 0 6pt 0;}"
        "h3{font-size:11.5pt;margin:8pt 0 4pt 0;}"
        "table{border-collapse:collapse;width:100%;margin:6pt 0 10pt 0;}"
        "th,td{border:1px solid #999;padding:4pt 6pt;vertical-align:top;}"
        "th{background:#f1f5f9;text-align:left;font-weight:bold;}"
        "ul{margin:2pt 0 6pt 18pt;padding:0;}"
        "li{margin:1pt 0;}"
        "p{margin:3pt 0;}"
        "hr{border:none;border-top:1px solid #666;margin:8pt 0;}"
        "</style></head><body><!--StartFragment-->"
        f"{body}"
        "<!--EndFragment--></body></html>"
    )


def _schreibe_html_und_text_in_win32_clipboard(html_doc: str, plain_text: str) -> bool:
    """Schreibt CF_HTML und CF_UNICODETEXT direkt ueber Win32-API in die Zwischenablage."""
    if platform.system() != "Windows":
        return False
    import ctypes
    import ctypes.wintypes as wt

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [wt.HWND]
    user32.OpenClipboard.restype = wt.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wt.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wt.BOOL
    user32.RegisterClipboardFormatW.argtypes = [wt.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wt.UINT
    user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    user32.SetClipboardData.restype = wt.HANDLE

    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wt.HGLOBAL
    kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalUnlock.restype = wt.BOOL

    GMEM_MOVEABLE = 0x0002
    CF_UNICODETEXT = 13

    marker_start = "<!--StartFragment-->"
    marker_end = "<!--EndFragment-->"
    html_bytes = html_doc.encode("utf-8")
    header_template = (
        "Version:0.9\r\n"
        "StartHTML:{start_html:010d}\r\n"
        "EndHTML:{end_html:010d}\r\n"
        "StartFragment:{start_frag:010d}\r\n"
        "EndFragment:{end_frag:010d}\r\n"
    )
    dummy_header = header_template.format(start_html=0, end_html=0, start_frag=0, end_frag=0).encode("ascii")
    start_html = len(dummy_header)
    end_html = start_html + len(html_bytes)
    idx_s = html_bytes.find(marker_start.encode("utf-8"))
    idx_e = html_bytes.find(marker_end.encode("utf-8"))
    start_frag = start_html + (idx_s + len(marker_start) if idx_s >= 0 else 0)
    end_frag = start_html + (idx_e if idx_e >= 0 else len(html_bytes))
    cf_html_payload = header_template.format(
        start_html=start_html,
        end_html=end_html,
        start_frag=start_frag,
        end_frag=end_frag,
    ).encode("ascii") + html_bytes + b"\x00"

    text_payload = (plain_text or "").encode("utf-16-le") + b"\x00\x00"

    cf_html = user32.RegisterClipboardFormatW("HTML Format")
    if not cf_html:
        return False

    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()

        for fmt, data in ((cf_html, cf_html_payload), (CF_UNICODETEXT, text_payload)):
            h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h_mem:
                continue
            ptr = kernel32.GlobalLock(h_mem)
            if not ptr:
                continue
            ctypes.memmove(ptr, data, len(data))
            kernel32.GlobalUnlock(h_mem)
            user32.SetClipboardData(fmt, h_mem)
        return True
    finally:
        user32.CloseClipboard()


def _slugify_label(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", (text or "").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned[:40]


class ForderungsrechnerFenster:
    def __init__(
        self,
        parent: tk.Misc,
        siu: SiuManager | None = None,
        netz_verzeichnis: Path | None = None,
        version: str = "",
        aktenzeichen: str = "",
        rubrum: str = "",
        service: Any = None,
    ) -> None:
        self.parent = parent
        self.siu = siu if siu is not None else SiuManager()
        self.netz_verzeichnis = netz_verzeichnis if netz_verzeichnis is not None else self.siu.pfad_netz
        self.version = (version or "").strip()
        self.aktenzeichen = (aktenzeichen or "").strip()
        self.rubrum = (rubrum or "").strip()
        self.service = service
        self._save_job: str | None = None
        self._erstes_entry: ttk.Entry | None = None
        self._zins_ab_manuell_geaendert = False
        self._sync_zins_ab_aktiv = False

        self.tabelle, self.basiszins_pfad, _ = lade_basiszins_tabelle(self.siu, self.netz_verzeichnis)
        self.forderungen: list[ForderungsPosten] = []
        self.zahlungen: list[ZahlungEintrag] = []

        if self.aktenzeichen and not self.rubrum:
            self.rubrum = self._ermittle_rubrum_fuer_akte(self.aktenzeichen)

        self.win = tk.Toplevel(parent)
        self.win.transient(parent)
        self.win.resizable(True, True)
        self._setze_icon()
        self._stelle_fenster_wieder_her()

        heute_str = date.today().strftime("%d.%m.%Y")
        self.var_akte_kopf = tk.StringVar(value="")
        self.var_stand = tk.StringVar(value=heute_str)
        self.var_art = tk.StringVar(value="Hauptforderung")
        self.var_bez = tk.StringVar(value="")
        self.var_betrag = tk.StringVar(value="0,00")
        self.var_wert = tk.StringVar(value=heute_str)
        self.var_zins = tk.StringVar(value="5,00")
        self.var_modus = tk.StringVar(value="PP")
        self.var_ab = tk.StringVar(value=heute_str)

        self.var_wert.trace_add("write", self._on_wertstellung_geaendert)
        self.var_ab.trace_add("write", self._on_zins_ab_geaendert)

        self.var_z_datum = tk.StringVar(value=heute_str)
        self.var_z_betrag = tk.StringVar(value="0,00")
        self.var_z_bez = tk.StringVar(value="")
        self.var_z_verr = tk.StringVar(value="§ 367 BGB")

        self.var_mehrfach_speichern = tk.BooleanVar(value=False)
        self.var_aufstellung_name = tk.StringVar(value="")
        self.var_als_tabelle = tk.BooleanVar(value=True)

        self._bau_ui()
        self._aktualisiere_akten_kopf()

        if self.aktenzeichen:
            auto_pfad = self._ermittle_akten_speicherpfad(self.aktenzeichen)
            if auto_pfad and auto_pfad.exists():
                self._lade_aus_datei(auto_pfad, still=True, uebernehme_akte=False)
        self.berechnen()

        self.win.bind("<Return>", self._on_enter_rechnen, add="+")
        self.win.bind("<KP_Enter>", self._on_enter_rechnen, add="+")
        self.win.bind("<Configure>", self._on_configure, add="+")
        self.win.protocol("WM_DELETE_WINDOW", self.schliessen)
        self.win.after(50, self._fokus_in_vordergrund)

    def _on_wertstellung_geaendert(self, *_args: object) -> None:
        if self._zins_ab_manuell_geaendert:
            return
        self._sync_zins_ab_aktiv = True
        try:
            self.var_ab.set(self.var_wert.get())
        finally:
            self._sync_zins_ab_aktiv = False

    def _on_zins_ab_geaendert(self, *_args: object) -> None:
        if self._sync_zins_ab_aktiv:
            return
        if self.var_ab.get().strip() != self.var_wert.get().strip():
            self._zins_ab_manuell_geaendert = True

    def _ermittle_basis_daten_verzeichnis(self) -> Path:
        if self.service is not None and hasattr(self.service, "cfg"):
            basis = getattr(self.service.cfg, "effektives_netz_verzeichnis", None)
            if basis:
                return Path(basis)
        if self.netz_verzeichnis and str(self.netz_verzeichnis) != ".":
            return Path(self.netz_verzeichnis)
        return self.siu.pfad_lokal

    def _ermittle_rubrum_fuer_akte(self, az: str) -> str:
        az_clean = (az or "").strip()
        if not az_clean:
            return ""
        if self.service is not None and hasattr(self.service, "akte_laden"):
            try:
                detail = self.service.akte_laden(az_clean)
                rub = str(getattr(detail, "rubrum", "") or "").strip()
                if rub:
                    return rub
            except Exception:
                pass
        jahr, nr = split_aktenzeichen(az_clean)
        if jahr and nr:
            basis = self._ermittle_basis_daten_verzeichnis()
            siu_pfad = ermittle_siu_datei_pfad(str(basis), jahr, nr)
            rub_siu = lese_rubrum_aus_siu(siu_pfad)
            if rub_siu:
                return rub_siu.strip()
        return ""

    def _aktualisiere_akten_kopf(self) -> None:
        az_txt = self.aktenzeichen.strip() or "(keine Akte)"
        rub_txt = self.rubrum.strip()
        if hasattr(self, "var_akte_kopf"):
            self.var_akte_kopf.set(f"Akte: {az_txt}" + (f"  –  {rub_txt}" if rub_txt else ""))
        az_suffix = f" – Akte {az_txt}" + (f" ({rub_txt})" if rub_txt else "")
        ver_suffix = f" V{self.version}" if self.version else ""
        self.win.title(f"SokoIurAkte: Forderungsaufstellung{az_suffix}{ver_suffix}")

    def _fokus_in_vordergrund(self) -> None:
        if not self.win.winfo_exists():
            return
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
            if self._erstes_entry is not None and self._erstes_entry.winfo_exists():
                self._erstes_entry.focus_set()
                self._markiere_entry_inhalt(self._erstes_entry)
        except tk.TclError:
            pass

    @staticmethod
    def _markiere_entry_inhalt(entry: ttk.Entry) -> None:
        def _select() -> None:
            if not entry.winfo_exists():
                return
            try:
                entry.selection_range(0, tk.END)
                entry.icursor(tk.END)
            except tk.TclError:
                pass

        entry.after_idle(_select)

    def _on_enter_rechnen(self, _event=None) -> str:
        self.berechnen()
        return "break"

    def _setze_icon(self) -> None:
        if platform.system() != "Windows":
            return
        for p in (
            _AKTE_DIR / "rvgrech.ico",
            Path(getattr(sys, "_MEIPASS", "")) / "rvgrech.ico" if getattr(sys, "_MEIPASS", None) else Path(),
            _AKTE_DIR / "SokoIur.ico",
        ):
            if p and p.exists() and p.is_file():
                try:
                    self.win.iconbitmap(default=str(p))
                    return
                except tk.TclError:
                    pass

    def _stelle_fenster_wieder_her(self) -> None:
        cp = read_ini_safe(self.siu.lokal_siu_path)
        geom = get_ini_ci(cp, FENSTER_SEKTION, "Geometrie", "").strip()
        if re.fullmatch(r"\d+x\d+[+-]\d+[+-]\d+", geom):
            try:
                self.win.geometry(geom)
                return
            except tk.TclError:
                pass
        self.win.geometry("880x790+60+60")

    def _speichere_fenster_position(self) -> None:
        if not self.win.winfo_exists():
            return
        m = re.match(r"^(\d+)x(\d+)([+-]\d+)([+-]\d+)$", self.win.geometry())
        if not m:
            return
        w, h, x, y = m.groups()
        if int(x) <= -16000 or int(y) <= -16000:
            return
        cp = read_ini_safe(self.siu.lokal_siu_path)
        if not cp.has_section(FENSTER_SEKTION):
            cp.add_section(FENSTER_SEKTION)
        cp.set(FENSTER_SEKTION, "X", x)
        cp.set(FENSTER_SEKTION, "Y", y)
        cp.set(FENSTER_SEKTION, "Breite", w)
        cp.set(FENSTER_SEKTION, "Hoehe", h)
        cp.set(FENSTER_SEKTION, "Geometrie", self.win.geometry())
        try:
            write_ini_cp1252(self.siu.lokal_siu_path, cp)
        except OSError:
            pass

    def _on_configure(self, event=None) -> None:
        if event is not None and event.widget is not self.win:
            return
        if self._save_job is not None:
            try:
                self.win.after_cancel(self._save_job)
            except tk.TclError:
                pass
        self._save_job = self.win.after(250, self._speichere_fenster_position)

    def _bind_select_entry(self, ent: ttk.Entry) -> ttk.Entry:
        ent.bind("<FocusIn>", lambda _e, w=ent: self._markiere_entry_inhalt(w), add="+")
        if self._erstes_entry is None:
            self._erstes_entry = ent
        return ent

    def _bau_ui(self) -> None:
        root = ttk.Frame(self.win, padding=10)
        root.pack(fill=tk.BOTH, expand=True)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(3, weight=1)

        kopf_frm = ttk.Frame(root, padding=(0, 0, 0, 4))
        kopf_frm.grid(row=0, column=0, sticky="ew")
        ttk.Label(
            kopf_frm,
            textvariable=self.var_akte_kopf,
            font=("Segoe UI", 10, "bold"),
            foreground="#0f172a",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        top = ttk.Frame(root)
        top.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(top, text="Stand Datum:").pack(side=tk.LEFT, padx=(0, 6))
        ent_stand = self._bind_select_entry(ttk.Entry(top, textvariable=self.var_stand, width=12))
        ent_stand.pack(side=tk.LEFT)
        ttk.Label(top, text="(dd.mm.yyyy, dd.mm.yy, ddmmyy, dd,mm,yy)", foreground="#475569").pack(side=tk.LEFT, padx=(8, 0))

        ttk.Checkbutton(
            top,
            text="Als Tabelle",
            variable=self.var_als_tabelle,
            command=self.berechnen,
        ).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Checkbutton(
            top,
            text="Zusätzliche Aufstellung speichern",
            variable=self.var_mehrfach_speichern,
        ).pack(side=tk.RIGHT, padx=(8, 0))
        ent_name = self._bind_select_entry(ttk.Entry(top, textvariable=self.var_aufstellung_name, width=22))
        ent_name.pack(side=tk.RIGHT, padx=(4, 0))
        ttk.Label(top, text="Bezeichnung:").pack(side=tk.RIGHT)

        f_frm = ttk.LabelFrame(root, text="Forderung / Nebenforderung hinzufügen", padding=8)
        f_frm.grid(row=2, column=0, sticky="ew", pady=4)
        for c in (1, 3, 5, 7, 9):
            f_frm.columnconfigure(c, weight=1)

        ttk.Label(f_frm, text="Art:").grid(row=0, column=0, sticky="e")
        ttk.Combobox(
            f_frm,
            textvariable=self.var_art,
            values=("Hauptforderung", "Nebenforderung"),
            state="readonly",
            width=15,
        ).grid(row=0, column=1, sticky="ew", padx=3, pady=2)

        ttk.Label(f_frm, text="Bezeichnung:").grid(row=0, column=2, sticky="e")
        self._bind_select_entry(ttk.Entry(f_frm, textvariable=self.var_bez, width=18)).grid(row=0, column=3, sticky="ew", padx=3, pady=2)

        ttk.Label(f_frm, text="Betrag €:").grid(row=0, column=4, sticky="e")
        self._bind_select_entry(ttk.Entry(f_frm, textvariable=self.var_betrag, justify=tk.RIGHT, width=11)).grid(row=0, column=5, sticky="ew", padx=3, pady=2)

        ttk.Label(f_frm, text="Wertstellung:").grid(row=0, column=6, sticky="e")
        self._bind_select_entry(ttk.Entry(f_frm, textvariable=self.var_wert, justify=tk.RIGHT, width=11)).grid(row=0, column=7, sticky="ew", padx=3, pady=2)

        ttk.Label(f_frm, text="Zins %:").grid(row=1, column=0, sticky="e")
        self._bind_select_entry(ttk.Entry(f_frm, textvariable=self.var_zins, justify=tk.RIGHT, width=9)).grid(row=1, column=1, sticky="ew", padx=3, pady=2)

        ttk.Label(f_frm, text="Zins ab:").grid(row=1, column=2, sticky="e")
        self._bind_select_entry(ttk.Entry(f_frm, textvariable=self.var_ab, justify=tk.RIGHT, width=11)).grid(row=1, column=3, sticky="ew", padx=3, pady=2)

        ttk.Radiobutton(f_frm, text="über Basiszinssatz", variable=self.var_modus, value="PP").grid(row=1, column=4, columnspan=2, sticky="w", padx=4)
        ttk.Radiobutton(f_frm, text="Festzins", variable=self.var_modus, value="PCT").grid(row=1, column=6, sticky="w", padx=4)
        ttk.Button(f_frm, text="+ Forderung", command=self._forderung_hinzufuegen).grid(row=1, column=7, columnspan=2, sticky="e", padx=3)

        mid = ttk.Frame(root)
        mid.grid(row=3, column=0, sticky="nsew", pady=4)
        mid.columnconfigure(0, weight=1)
        mid.rowconfigure(1, weight=1)

        z_bar = ttk.LabelFrame(mid, text="Zahlungseingang hinzufügen", padding=6)
        z_bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(z_bar, text="Wertstellung:").pack(side=tk.LEFT, padx=(0, 4))
        self._bind_select_entry(ttk.Entry(z_bar, textvariable=self.var_z_datum, width=11)).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(z_bar, text="Betrag €:").pack(side=tk.LEFT, padx=(0, 4))
        self._bind_select_entry(ttk.Entry(z_bar, textvariable=self.var_z_betrag, width=11, justify=tk.RIGHT)).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(z_bar, text="Vermerk:").pack(side=tk.LEFT, padx=(0, 4))
        self._bind_select_entry(ttk.Entry(z_bar, textvariable=self.var_z_bez, width=16)).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Combobox(
            z_bar,
            textvariable=self.var_z_verr,
            values=("§ 367 BGB", "Hauptforderung", "Nebenforderung"),
            state="readonly",
            width=16,
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(z_bar, text="+ Zahlung", command=self._zahlung_hinzufuegen).pack(side=tk.LEFT)

        split = ttk.PanedWindow(mid, orient=tk.VERTICAL)
        split.grid(row=1, column=0, sticky="nsew")

        lists_frm = ttk.Frame(split)
        lists_frm.columnconfigure(0, weight=3)
        lists_frm.columnconfigure(1, weight=2)
        lists_frm.rowconfigure(0, weight=1)

        f_list_frm = ttk.LabelFrame(lists_frm, text="Erfasste Forderungen / Nebenforderungen", padding=4)
        f_list_frm.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        f_list_frm.columnconfigure(0, weight=1)
        f_list_frm.rowconfigure(0, weight=1)
        self.tree_ford = ttk.Treeview(f_list_frm, columns=("art", "bez", "betrag", "wert", "zins", "ab"), show="headings", height=5)
        for cid, txt, w, anc in (
            ("art", "Art", 95, "w"),
            ("bez", "Bezeichnung", 130, "w"),
            ("betrag", "Betrag €", 90, "e"),
            ("wert", "Wertst.", 80, "w"),
            ("zins", "Zins", 95, "w"),
            ("ab", "Ab", 80, "w"),
        ):
            self.tree_ford.heading(cid, text=txt)
            self.tree_ford.column(cid, width=w, anchor=anc)
        self.tree_ford.grid(row=0, column=0, sticky="nsew")
        ttk.Button(f_list_frm, text="Ausgewählte Forderung entfernen", command=self._forderung_entfernen).grid(row=1, column=0, sticky="w", pady=(4, 0))

        z_list_frm = ttk.LabelFrame(lists_frm, text="Erfasste Zahlungseingänge", padding=4)
        z_list_frm.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        z_list_frm.columnconfigure(0, weight=1)
        z_list_frm.rowconfigure(0, weight=1)
        self.tree_zahl = ttk.Treeview(z_list_frm, columns=("datum", "betrag", "verr", "bez"), show="headings", height=5)
        for cid, txt, w, anc in (
            ("datum", "Wertst.", 80, "w"),
            ("betrag", "Betrag €", 85, "e"),
            ("verr", "Verrechnung", 105, "w"),
            ("bez", "Vermerk", 100, "w"),
        ):
            self.tree_zahl.heading(cid, text=txt)
            self.tree_zahl.column(cid, width=w, anchor=anc)
        self.tree_zahl.grid(row=0, column=0, sticky="nsew")
        ttk.Button(z_list_frm, text="Ausgewählte Zahlung entfernen", command=self._zahlung_entfernen).grid(row=1, column=0, sticky="w", pady=(4, 0))

        split.add(lists_frm, weight=1)

        out_frm = ttk.LabelFrame(split, text="Forderungsaufstellung (Markdown)", padding=6)
        self.txt_md = tk.Text(out_frm, wrap="word", font=("Consolas", 10))
        sb = ttk.Scrollbar(out_frm, orient=tk.VERTICAL, command=self.txt_md.yview)
        self.txt_md.configure(yscrollcommand=sb.set)
        self.txt_md.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        split.add(out_frm, weight=2)

        btm = ttk.Frame(root)
        btm.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(btm, text="Berechnen", command=self.berechnen).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btm, text="Markdown kopieren", command=self._kopiere_markdown).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btm, text="Für Word kopieren", command=self._kopiere_fuer_word).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btm, text="Zur Akte speichern", command=self._speichere_zur_akte).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btm, text="Aus Akte laden", command=self._lade_aus_akte_dialog).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btm, text="Beenden", command=self.schliessen).pack(side=tk.RIGHT)

    def _forderung_hinzufuegen(self) -> None:
        betrag = parse_de_decimal(self.var_betrag.get())
        wert = parse_de_datum(self.var_wert.get())
        zins = parse_de_decimal(self.var_zins.get()) or Decimal("0.00")
        ab = parse_de_datum(self.var_ab.get()) or wert
        if betrag is None or betrag <= 0 or wert is None or ab is None:
            messagebox.showwarning("Ungültige Forderung", "Bitte gültigen Betrag (> 0), Wertstellung und Zinsbeginn eingeben.", parent=self.win)
            return
        art_code = "NEBENFORDERUNG" if self.var_art.get() == "Nebenforderung" else "HAUPTFORDERUNG"
        self.forderungen.append(
            ForderungsPosten(
                art=art_code,
                bezeichnung=self.var_bez.get().strip(),
                betrag=betrag,
                wertstellung=wert,
                zinssatz=zins,
                nach_basiszins=(self.var_modus.get() == "PP"),
                zins_ab=ab,
            )
        )
        self._rendere_listen()
        self._zins_ab_manuell_geaendert = False
        self._on_wertstellung_geaendert()
        self.berechnen()

    def _forderung_entfernen(self) -> None:
        sel = self.tree_ford.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.forderungen):
            self.forderungen.pop(idx)
            self._rendere_listen()
            self.berechnen()

    def _zahlung_hinzufuegen(self) -> None:
        dt = parse_de_datum(self.var_z_datum.get())
        betrag = parse_de_decimal(self.var_z_betrag.get())
        if dt is None or betrag is None or betrag <= 0:
            messagebox.showwarning("Ungültige Zahlung", "Bitte gültiges Datum und einen Betrag > 0 eingeben.", parent=self.win)
            return
        verr_label = self.var_z_verr.get()
        if verr_label == "Hauptforderung":
            code = "HAUPTFORDERUNG"
        elif verr_label == "Nebenforderung":
            code = "NEBENFORDERUNG"
        else:
            code = "367_BGB"
        self.zahlungen.append(
            ZahlungEintrag(datum=dt, betrag=betrag, verrechnung=code, bezeichnung=self.var_z_bez.get().strip())
        )
        self.zahlungen.sort(key=lambda z: z.datum)
        self._rendere_listen()
        self.berechnen()

    def _zahlung_entfernen(self) -> None:
        sel = self.tree_zahl.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.zahlungen):
            self.zahlungen.pop(idx)
            self._rendere_listen()
            self.berechnen()

    def _rendere_listen(self) -> None:
        self.tree_ford.delete(*self.tree_ford.get_children())
        for i, p in enumerate(self.forderungen):
            art_txt = "Nebenforderung" if p.art == "NEBENFORDERUNG" else "Hauptforderung"
            zins_txt = f"{format_de_prozent(p.zinssatz)}% {'BZ' if p.nach_basiszins else 'fest'}"
            self.tree_ford.insert(
                "",
                tk.END,
                iid=str(i),
                values=(
                    art_txt,
                    p.bezeichnung,
                    format_de_betrag(p.betrag),
                    p.wertstellung.strftime("%d.%m.%Y"),
                    zins_txt,
                    p.zins_ab.strftime("%d.%m.%Y"),
                ),
            )

        self.tree_zahl.delete(*self.tree_zahl.get_children())
        labels = {
            "367_BGB": "§ 367 BGB",
            "HAUPTFORDERUNG": "Hauptforderung",
            "NEBENFORDERUNG": "Nebenforderung",
        }
        for i, z in enumerate(self.zahlungen):
            self.tree_zahl.insert(
                "",
                tk.END,
                iid=str(i),
                values=(z.datum.strftime("%d.%m.%Y"), format_de_betrag(z.betrag), labels.get(z.verrechnung, z.verrechnung), z.bezeichnung),
            )

    def _ermittle_akten_verzeichnis(self, az: str) -> Path | None:
        az_clean = (az or "").strip()
        if not az_clean:
            return None
        jahr, nr = split_aktenzeichen(az_clean)
        if not jahr or not nr:
            return None

        kandidaten_basen: list[Path] = []
        if self.service is not None and hasattr(self.service, "cfg"):
            cfg = self.service.cfg
            for attr in ("effektives_netz_verzeichnis", "pfad_daten", "daten_verzeichnis"):
                val = getattr(cfg, attr, None)
                if val:
                    kandidaten_basen.append(Path(val))
        if self.netz_verzeichnis and str(self.netz_verzeichnis) != ".":
            kandidaten_basen.append(Path(self.netz_verzeichnis))

        for basis in kandidaten_basen:
            for cand in (
                basis / "Daten" / jahr / nr,
                basis.parent / "Daten" / jahr / nr,
                basis / jahr / nr,
            ):
                if cand.exists() and cand.is_dir():
                    return cand

        if kandidaten_basen:
            return kandidaten_basen[0] / "Daten" / jahr / nr
        return None

    def _akten_datei_praefix(self, az: str) -> str:
        jahr, nr = split_aktenzeichen(az)
        return f"forderungen_{jahr or 'akte'}_{nr or '0'}"

    def _ermittle_akten_speicherpfad(self, az: str, *, zusaetzliche_bezeichnung: str = "") -> Path | None:
        az_clean = (az or "").strip()
        if not az_clean:
            return None
        praefix = self._akten_datei_praefix(az_clean)
        ordner = self._ermittle_akten_verzeichnis(az_clean)
        ziel_ordner = ordner if ordner is not None else self.siu.pfad_lokal

        extra = (zusaetzliche_bezeichnung or "").strip()
        if not extra:
            return ziel_ordner / f"{praefix}.json"

        slug = _slugify_label(extra) or "variante"
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        kandidat = ziel_ordner / f"{praefix}__{slug}.json"
        if not kandidat.exists():
            return kandidat
        return ziel_ordner / f"{praefix}__{slug}_{ts}.json"

    def _liste_akten_aufstellungen(self, az: str) -> list[Path]:
        az_clean = (az or "").strip()
        if not az_clean:
            return []
        praefix = self._akten_datei_praefix(az_clean)
        ordner = self._ermittle_akten_verzeichnis(az_clean)
        ziel_ordner = ordner if ordner is not None else self.siu.pfad_lokal
        if not ziel_ordner.exists() or not ziel_ordner.is_dir():
            return []

        treffer: list[Path] = []
        haupt = ziel_ordner / f"{praefix}.json"
        if haupt.exists() and haupt.is_file():
            treffer.append(haupt)
        for p in sorted(ziel_ordner.glob(f"{praefix}__*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file() and p not in treffer:
                treffer.append(p)
        return treffer

    def _serialisiere_zustand(self, *, bezeichnung: str = "") -> dict[str, Any]:
        return {
            "aktenzeichen": self.aktenzeichen,
            "rubrum": self.rubrum,
            "bezeichnung": (bezeichnung or "").strip(),
            "gespeichert_am": datetime.now().isoformat(timespec="seconds"),
            "stand_datum": self.var_stand.get().strip(),
            "forderungen": [
                {
                    **asdict(p),
                    "betrag": str(p.betrag),
                    "wertstellung": p.wertstellung.isoformat(),
                    "zinssatz": str(p.zinssatz),
                    "zins_ab": p.zins_ab.isoformat(),
                }
                for p in self.forderungen
            ],
            "zahlungen": [
                {
                    **asdict(z),
                    "betrag": str(z.betrag),
                    "datum": z.datum.isoformat(),
                }
                for z in self.zahlungen
            ],
        }

    def _speichere_zur_akte(self) -> None:
        mehrfach = bool(self.var_mehrfach_speichern.get())
        bez = self.var_aufstellung_name.get().strip()
        if mehrfach and not bez:
            eingabe = simpledialog.askstring(
                "Bezeichnung der Aufstellung",
                "Bitte eine Bezeichnung für diese zusätzliche Forderungsaufstellung eingeben:",
                parent=self.win,
            )
            if not eingabe or not eingabe.strip():
                return
            bez = eingabe.strip()
            self.var_aufstellung_name.set(bez)

        ziel = self._ermittle_akten_speicherpfad(
            self.aktenzeichen,
            zusaetzliche_bezeichnung=bez if mehrfach else "",
        )
        if ziel is None:
            raw = filedialog.asksaveasfilename(
                parent=self.win,
                title="Forderungsaufstellung speichern",
                defaultextension=".json",
                filetypes=[("JSON-Datei", "*.json")],
            )
            if not raw:
                return
            ziel = Path(raw)

        payload = json.dumps(self._serialisiere_zustand(bezeichnung=bez), indent=2, ensure_ascii=False).encode("utf-8")
        try:
            atomic_write_bytes(ziel, payload)
            messagebox.showinfo(
                "Gespeichert",
                f"Forderungsaufstellung zur Akte {self.aktenzeichen or '(ohne AZ)'} gespeichert:\n{ziel}",
                parent=self.win,
            )
        except Exception as exc:
            messagebox.showerror("Fehler beim Speichern", str(exc), parent=self.win)

    def _lade_aus_datei(self, pfad: Path, still: bool = False, uebernehme_akte: bool = True) -> None:
        try:
            daten = json.loads(pfad.read_text(encoding="utf-8"))
        except Exception as exc:
            if not still:
                messagebox.showerror("Fehler beim Laden", str(exc), parent=self.win)
            return

        if uebernehme_akte and not self.aktenzeichen:
            az_file = str(daten.get("aktenzeichen") or "").strip()
            if az_file:
                self.aktenzeichen = az_file
                rub_file = str(daten.get("rubrum") or "").strip()
                self.rubrum = rub_file or self._ermittle_rubrum_fuer_akte(az_file)
                self._aktualisiere_akten_kopf()

        bez_file = str(daten.get("bezeichnung") or "").strip()
        if bez_file:
            self.var_aufstellung_name.set(bez_file)
            self.var_mehrfach_speichern.set(True)
        elif "__" in pfad.stem:
            slug_part = pfad.stem.split("__", 1)[1]
            self.var_aufstellung_name.set(slug_part)
            self.var_mehrfach_speichern.set(True)
        else:
            self.var_mehrfach_speichern.set(False)

        if isinstance(daten.get("stand_datum"), str) and daten["stand_datum"].strip():
            self.var_stand.set(daten["stand_datum"].strip())

        neue_ford: list[ForderungsPosten] = []
        for item in daten.get("forderungen") or []:
            wert = parse_de_datum(item.get("wertstellung", ""))
            ab = parse_de_datum(item.get("zins_ab", "")) or wert
            betrag = parse_de_decimal(item.get("betrag", "0"))
            zins = parse_de_decimal(item.get("zinssatz", "0")) or Decimal("0.00")
            if wert and betrag and betrag > 0:
                neue_ford.append(
                    ForderungsPosten(
                        art=str(item.get("art") or "HAUPTFORDERUNG"),
                        bezeichnung=str(item.get("bezeichnung") or ""),
                        betrag=betrag,
                        wertstellung=wert,
                        zinssatz=zins,
                        nach_basiszins=bool(item.get("nach_basiszins", True)),
                        zins_ab=ab or wert,
                    )
                )

        neue_zahl: list[ZahlungEintrag] = []
        for item in daten.get("zahlungen") or []:
            dt = parse_de_datum(item.get("datum", ""))
            betrag = parse_de_decimal(item.get("betrag", "0"))
            if dt and betrag and betrag > 0:
                neue_zahl.append(
                    ZahlungEintrag(
                        datum=dt,
                        betrag=betrag,
                        verrechnung=str(item.get("verrechnung") or "367_BGB"),
                        bezeichnung=str(item.get("bezeichnung") or ""),
                    )
                )

        self.forderungen = neue_ford
        self.zahlungen = sorted(neue_zahl, key=lambda z: z.datum)
        self._rendere_listen()
        self.berechnen()
        if not still:
            messagebox.showinfo("Geladen", f"Forderungsaufstellung geladen:\n{pfad}", parent=self.win)

    def _waehle_aufstellung_dialog(self, dateien: list[Path]) -> Path | None:
        dlg = tk.Toplevel(self.win)
        dlg.title(f"Forderungsaufstellung wählen – Akte {self.aktenzeichen}")
        dlg.transient(self.win)
        dlg.grab_set()
        dlg.geometry("760x320")

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(0, weight=1)

        cols = ("bez", "stand", "posten", "gespeichert", "datei")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="browse")
        tree.heading("bez", text="Bezeichnung")
        tree.heading("stand", text="Stand")
        tree.heading("posten", text="Forderungen / Zahlungen")
        tree.heading("gespeichert", text="Gespeichert")
        tree.heading("datei", text="Datei")
        tree.column("bez", width=190, anchor="w")
        tree.column("stand", width=95, anchor="w")
        tree.column("posten", width=150, anchor="w")
        tree.column("gespeichert", width=130, anchor="w")
        tree.column("datei", width=175, anchor="w")

        pfad_map: dict[str, Path] = {}
        for idx, p in enumerate(dateien):
            iid = str(idx)
            pfad_map[iid] = p
            bez = "Standard (Akte)"
            stand = ""
            posten_txt = ""
            gesp_txt = ""
            try:
                daten = json.loads(p.read_text(encoding="utf-8"))
                bez = str(daten.get("bezeichnung") or ("Standard (Akte)" if "__" not in p.stem else p.stem.split("__", 1)[1]))
                stand = str(daten.get("stand_datum") or "")
                f_cnt = len(daten.get("forderungen") or [])
                z_cnt = len(daten.get("zahlungen") or [])
                posten_txt = f"{f_cnt} Ford. / {z_cnt} Zahl."
                gesp_raw = str(daten.get("gespeichert_am") or "")
                gesp_txt = gesp_raw.replace("T", " ")[:16]
            except Exception:
                bez = p.stem
            tree.insert("", tk.END, iid=iid, values=(bez, stand, posten_txt, gesp_txt, p.name))

        if dateien:
            tree.selection_set("0")
        tree.grid(row=0, column=0, sticky="nsew")

        auswahl: list[Path | None] = [None]

        def _ok(_e=None) -> None:
            sel = tree.selection()
            if sel:
                auswahl[0] = pfad_map.get(sel[0])
            dlg.destroy()

        def _abbrechen(_e=None) -> None:
            auswahl[0] = None
            dlg.destroy()

        tree.bind("<Double-Button-1>", _ok)
        dlg.bind("<Return>", _ok)
        dlg.bind("<Escape>", _abbrechen)

        btns = ttk.Frame(frm)
        btns.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(btns, text="Laden", command=_ok).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=_abbrechen).pack(side=tk.RIGHT)

        self.win.wait_window(dlg)
        return auswahl[0]

    def _lade_aus_akte_dialog(self) -> None:
        if self.aktenzeichen:
            treffer = self._liste_akten_aufstellungen(self.aktenzeichen)
            if not treffer:
                auto_pfad = self._ermittle_akten_speicherpfad(self.aktenzeichen)
                messagebox.showinfo(
                    "Keine Datei vorhanden",
                    f"Zur Akte {self.aktenzeichen} liegt noch keine gespeicherte Forderungsaufstellung vor:\n{auto_pfad}",
                    parent=self.win,
                )
                return
            if len(treffer) == 1:
                self._lade_aus_datei(treffer[0], still=False, uebernehme_akte=False)
                return
            gewaehlt = self._waehle_aufstellung_dialog(treffer)
            if gewaehlt is not None:
                self._lade_aus_datei(gewaehlt, still=False, uebernehme_akte=False)
            return

        raw = filedialog.askopenfilename(
            parent=self.win,
            title="Forderungsaufstellung laden",
            initialdir=str(self.siu.pfad_lokal),
            filetypes=[("JSON-Datei", "*.json"), ("Alle Dateien", "*.*")],
        )
        if raw:
            self._lade_aus_datei(Path(raw), still=False, uebernehme_akte=True)

    def berechnen(self) -> None:
        stand = parse_de_datum(self.var_stand.get()) or date.today()
        if bool(self.var_als_tabelle.get()):
            md = erstelle_forderungsaufstellung_tabelle_markdown(
                stand_datum=stand,
                forderungen=self.forderungen,
                zahlungen=self.zahlungen,
                tabelle=self.tabelle,
                aktenzeichen=self.aktenzeichen,
                rubrum=self.rubrum,
            )
        else:
            md = erstelle_forderungsaufstellung_markdown(
                stand_datum=stand,
                forderungen=self.forderungen,
                zahlungen=self.zahlungen,
                tabelle=self.tabelle,
                aktenzeichen=self.aktenzeichen,
                rubrum=self.rubrum,
            )
        self.txt_md.delete("1.0", tk.END)
        self.txt_md.insert("1.0", md)

    def _kopiere_markdown(self) -> None:
        self.berechnen()
        md = self.txt_md.get("1.0", tk.END).strip()
        self.win.clipboard_clear()
        self.win.clipboard_append(md)
        messagebox.showinfo("Zwischenablage", "Forderungsaufstellung als Markdown kopiert.", parent=self.win)

    def _kopiere_fuer_word(self) -> None:
        self.berechnen()
        md = self.txt_md.get("1.0", tk.END).strip()
        titel = f"Forderungsaufstellung – Akte {self.aktenzeichen}" if self.aktenzeichen else "Forderungsaufstellung"

        # 1. Direkt als echtes HTML (CF_HTML) + Klartext in die Windows-Zwischenablage
        try:
            html_doc = _markdown_zu_einfachem_html(md)
            plain_clean = re.sub(r"\*\*(.+?)\*\*", r"\1", md)
            plain_clean = re.sub(r"^#{1,6}\s*", "", plain_clean, flags=re.MULTILINE)
            if _schreibe_html_und_text_in_win32_clipboard(html_doc, plain_clean):
                messagebox.showinfo(
                    "Zwischenablage",
                    "Forderungsaufstellung wurde formatiert für Word in die Zwischenablage kopiert.",
                    parent=self.win,
                )
                return
        except Exception:
            pass

        # 2. Fallback: si_core.markdown_word nur mit Pflichtargument aufrufen
        try:
            ok = kopiere_markdown_fuer_word_in_zwischenablage(md)
            if ok:
                messagebox.showinfo(
                    "Zwischenablage",
                    "Forderungsaufstellung wurde für Word in die Zwischenablage kopiert.",
                    parent=self.win,
                )
                return
        except Exception as exc:
            messagebox.showwarning(
                "Word-Export",
                f"Formatierte Übergabe an Word fehlgeschlagen:\n{exc}\n\nEs wird bereinigter Text kopiert.",
                parent=self.win,
            )

        # 3. Letzter Fallback: bereinigter Klartext ohne Markdown-Zeichen
        plain_clean = re.sub(r"\*\*(.+?)\*\*", r"\1", md)
        plain_clean = re.sub(r"^#{1,6}\s*", "", plain_clean, flags=re.MULTILINE)
        self.win.clipboard_clear()
        self.win.clipboard_append(plain_clean)
        messagebox.showinfo(
            "Zwischenablage",
            "Forderungsaufstellung als bereinigter Text in die Zwischenablage kopiert.",
            parent=self.win,
        )

    def schliessen(self) -> None:
        if self._save_job is not None:
            try:
                self.win.after_cancel(self._save_job)
            except tk.TclError:
                pass
            self._save_job = None
        self._speichere_fenster_position()
        self.win.destroy()


def oeffne_forderungsrechner(
    parent: tk.Misc,
    siu: SiuManager | None = None,
    netz_verzeichnis: Path | None = None,
    version: str = "",
    aktenzeichen: str = "",
    rubrum: str = "",
    service: Any = None,
) -> ForderungsrechnerFenster:
    return ForderungsrechnerFenster(
        parent=parent,
        siu=siu,
        netz_verzeichnis=netz_verzeichnis,
        version=version,
        aktenzeichen=aktenzeichen,
        rubrum=rubrum,
        service=service,
    )
