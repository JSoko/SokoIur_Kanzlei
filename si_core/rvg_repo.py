# -*- coding: utf-8 -*-
r"""
Gemeinsamer RVG-Gebuehren-, Baum- und Buchungsbaustein fuer SokoIur (si_core).
Liest Gebuehrenbaum.siu, Gebuehren.siu und GebuehrenInfo.siu (cp1252/utf-8),
berechnet Wert- und Rahmengebuehren nach RVG 2021 und RVG 2025 mit Decimal
und kapselt die Rechnungsnummernvergabe, eRech-Transfer/Rueckgabe sowie Buchung in PostgreSQL.
"""
from __future__ import annotations

import configparser
import csv
import io
import json
import math
import os
import re
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from .db_repo import DbConfig
from .fibu_repo import buche_aktenkonto_postgres
from .siu_io import (
    SiuManager,
    detect_and_decode,
    get_ini_ci,
    get_int_flexible,
    get_special_folder_26,
    read_ini_safe,
    write_ini_cp1252,
)


def _q2(val: Decimal | float | int | str) -> Decimal:
    if isinstance(val, Decimal):
        d = val
    elif isinstance(val, (int, float)):
        d = Decimal(str(val))
    else:
        s = str(val or "").strip().replace("€", "").replace("EUR", "").strip()
        if not s:
            d = Decimal("0")
        elif "," in s and "." in s:
            d = Decimal(s.replace(".", "").replace(",", "."))
        elif "," in s:
            d = Decimal(s.replace(",", "."))
        else:
            d = Decimal(s)
    if not d.is_finite():
        return Decimal("0.00")
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _to_dec(raw: Any, default: str = "0") -> Decimal:
    if raw is None or isinstance(raw, bool):
        return Decimal(default)
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else Decimal(default)
    if isinstance(raw, (int, float)):
        d = Decimal(str(raw))
        return d if d.is_finite() else Decimal(default)
    s = str(raw).strip().replace("€", "").replace("EUR", "").strip()
    if not s:
        return Decimal(default)
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        d = Decimal(s)
        return d if d.is_finite() else Decimal(default)
    except Exception:
        return Decimal(default)


def parse_leistungszeitraum_datum(raw: str, *, fallback_dd_yy_mm: bool = True) -> date:
    """Parst Datumsangaben fuer den Leistungszeitraum in verschiedenen Formaten.

    Unterstuetzte Formate:
    - dd.mm.yy / dd.mm.yyyy
    - ddmmyy
    - dd,mm,yy / dd,mm,yyyy
    - dd.yy.mm (Fallback, falls Monat/Tag plausibel sind)
    """
    s = (raw or "").strip()
    if not s:
        raise ValueError("Leeres Datum")

    def _build_date(day: int, month: int, year: int) -> date:
        if year < 100:
            year += 2000 if year <= 69 else 1900
        return date(year, month, day)

    if re.fullmatch(r"\d{6}", s):
        d = int(s[0:2])
        m = int(s[2:4])
        y = int(s[4:6])
        return _build_date(d, m, y)

    m_sep = re.fullmatch(r"(\d{1,2})[.,](\d{1,2})[.,](\d{2}|\d{4})", s)
    if not m_sep:
        raise ValueError(f"Ungueltiges Datumsformat: {raw!r}")

    p1 = int(m_sep.group(1))
    p2 = int(m_sep.group(2))
    p3_raw = m_sep.group(3)
    p3 = int(p3_raw)

    if len(p3_raw) == 4:
        return date(p3, p2, p1)

    try:
        return _build_date(p1, p2, p3)
    except ValueError:
        if not fallback_dd_yy_mm:
            raise

    return _build_date(p1, p3, p2)


def format_leistungszeitraum_pipe(von: date, bis: date) -> str:
    """Formatiert Von/Bis als 'yyyy-mm-dd|yyyy-mm-dd'."""
    if bis < von:
        raise ValueError("Bis-Datum liegt vor dem Von-Datum")
    return f"{von.strftime('%Y-%m-%d')}|{bis.strftime('%Y-%m-%d')}"


_RVG21_REGEL_STAFFEL: tuple[tuple[Decimal, Decimal], ...] = (
    (Decimal("470000"), Decimal("3539")),
    (Decimal("440000"), Decimal("3407")),
    (Decimal("410000"), Decimal("3275")),
    (Decimal("380000"), Decimal("3143")),
    (Decimal("350000"), Decimal("3011")),
    (Decimal("320000"), Decimal("2879")),
    (Decimal("290000"), Decimal("2747")),
    (Decimal("260000"), Decimal("2615")),
    (Decimal("230000"), Decimal("2483")),
    (Decimal("200000"), Decimal("2351")),
    (Decimal("185000"), Decimal("2219")),
    (Decimal("170000"), Decimal("2125")),
    (Decimal("155000"), Decimal("2031")),
    (Decimal("140000"), Decimal("1937")),
    (Decimal("125000"), Decimal("1843")),
    (Decimal("110000"), Decimal("1749")),
    (Decimal("95000"), Decimal("1655")),
    (Decimal("80000"), Decimal("1561")),
    (Decimal("65000"), Decimal("1467")),
    (Decimal("50000"), Decimal("1373")),
    (Decimal("45000"), Decimal("1279")),
    (Decimal("40000"), Decimal("1198")),
    (Decimal("35000"), Decimal("1117")),
    (Decimal("30000"), Decimal("1036")),
    (Decimal("25000"), Decimal("955")),
    (Decimal("22000"), Decimal("874")),
    (Decimal("19000"), Decimal("822")),
    (Decimal("16000"), Decimal("770")),
    (Decimal("13000"), Decimal("718")),
    (Decimal("10000"), Decimal("666")),
    (Decimal("9000"), Decimal("614")),
    (Decimal("8000"), Decimal("558")),
    (Decimal("7000"), Decimal("502")),
    (Decimal("6000"), Decimal("446")),
    (Decimal("5000"), Decimal("390")),
    (Decimal("4000"), Decimal("334")),
    (Decimal("3000"), Decimal("278")),
    (Decimal("2000"), Decimal("222")),
    (Decimal("1500"), Decimal("166")),
    (Decimal("1000"), Decimal("127")),
    (Decimal("500"), Decimal("88")),
)

_RVG21_PKH_STAFFEL: tuple[tuple[Decimal, Decimal], ...] = (
    (Decimal("50000"), Decimal("659")),
    (Decimal("45000"), Decimal("609")),
    (Decimal("40000"), Decimal("570")),
    (Decimal("35000"), Decimal("531")),
    (Decimal("30000"), Decimal("492")),
    (Decimal("25000"), Decimal("453")),
    (Decimal("22000"), Decimal("414")),
    (Decimal("19000"), Decimal("399")),
    (Decimal("16000"), Decimal("384")),
    (Decimal("13000"), Decimal("369")),
    (Decimal("10000"), Decimal("354")),
    (Decimal("9000"), Decimal("339")),
    (Decimal("8000"), Decimal("328")),
    (Decimal("7000"), Decimal("317")),
    (Decimal("6000"), Decimal("306")),
    (Decimal("5000"), Decimal("295")),
    (Decimal("4000"), Decimal("284")),
    (Decimal("3000"), Decimal("278")),
    (Decimal("2000"), Decimal("222")),
    (Decimal("1500"), Decimal("166")),
    (Decimal("1000"), Decimal("127")),
    (Decimal("500"), Decimal("88")),
)

_RVG25_REGEL_STAFFEL: tuple[tuple[Decimal, Decimal], ...] = (
    (Decimal("470000"), Decimal("3752")),
    (Decimal("440000"), Decimal("3612")),
    (Decimal("410000"), Decimal("3472")),
    (Decimal("380000"), Decimal("3332")),
    (Decimal("350000"), Decimal("3192")),
    (Decimal("320000"), Decimal("3052")),
    (Decimal("290000"), Decimal("2912")),
    (Decimal("260000"), Decimal("2772")),
    (Decimal("230000"), Decimal("2632")),
    (Decimal("200000"), Decimal("2492")),
    (Decimal("185000"), Decimal("2352")),
    (Decimal("170000"), Decimal("2252.50")),
    (Decimal("155000"), Decimal("2153")),
    (Decimal("140000"), Decimal("2053.50")),
    (Decimal("125000"), Decimal("1954")),
    (Decimal("110000"), Decimal("1854.50")),
    (Decimal("95000"), Decimal("1755")),
    (Decimal("80000"), Decimal("1655.50")),
    (Decimal("65000"), Decimal("1556")),
    (Decimal("50000"), Decimal("1456.50")),
    (Decimal("45000"), Decimal("1357")),
    (Decimal("40000"), Decimal("1271")),
    (Decimal("35000"), Decimal("1185")),
    (Decimal("30000"), Decimal("1099")),
    (Decimal("25000"), Decimal("1013")),
    (Decimal("22000"), Decimal("927")),
    (Decimal("19000"), Decimal("872")),
    (Decimal("16000"), Decimal("817")),
    (Decimal("13000"), Decimal("762")),
    (Decimal("10000"), Decimal("707")),
    (Decimal("9000"), Decimal("652")),
    (Decimal("8000"), Decimal("592.50")),
    (Decimal("7000"), Decimal("533")),
    (Decimal("6000"), Decimal("473.50")),
    (Decimal("5000"), Decimal("414")),
    (Decimal("4000"), Decimal("354.50")),
    (Decimal("3000"), Decimal("295")),
    (Decimal("2000"), Decimal("236")),
    (Decimal("1500"), Decimal("176")),
    (Decimal("1000"), Decimal("134.50")),
    (Decimal("500"), Decimal("93")),
)

_RVG25_PKH_STAFFEL: tuple[tuple[Decimal, Decimal], ...] = (
    (Decimal("80000"), Decimal("786")),
    (Decimal("65000"), Decimal("739")),
    (Decimal("50000"), Decimal("692")),
    (Decimal("45000"), Decimal("644")),
    (Decimal("40000"), Decimal("605")),
    (Decimal("35000"), Decimal("566")),
    (Decimal("30000"), Decimal("527")),
    (Decimal("25000"), Decimal("488")),
    (Decimal("22000"), Decimal("449")),
    (Decimal("19000"), Decimal("434")),
    (Decimal("16000"), Decimal("419")),
    (Decimal("13000"), Decimal("404")),
    (Decimal("10000"), Decimal("389")),
    (Decimal("9000"), Decimal("374")),
    (Decimal("8000"), Decimal("363")),
    (Decimal("7000"), Decimal("352")),
    (Decimal("6000"), Decimal("341")),
    (Decimal("5000"), Decimal("330")),
    (Decimal("4000"), Decimal("319")),
    (Decimal("3000"), Decimal("295")),
    (Decimal("2000"), Decimal("235")),
    (Decimal("1500"), Decimal("176")),
    (Decimal("1000"), Decimal("134.50")),
    (Decimal("500"), Decimal("93")),
)


def _berechne_staffel(
    gw: Decimal,
    ist_pkh: bool,
    staffel_regel: tuple[tuple[Decimal, Decimal], ...],
    staffel_pkh: tuple[tuple[Decimal, Decimal], ...],
    basis_500k: Decimal,
    schritt_500k: Decimal,
    basis_wert_500k: Decimal,
    schritt_geb_500k: Decimal,
) -> Decimal:
    if gw <= Decimal("0"):
        return Decimal("0.00")
    if ist_pkh:
        for grenze, betrag in staffel_pkh:
            if gw > grenze:
                return _q2(betrag)
        return _q2(staffel_pkh[-1][1] if staffel_pkh else Decimal("0"))

    if gw > basis_500k:
        rest = gw - basis_500k
        schritte = int(math.ceil(rest / schritt_500k))
        return _q2(basis_wert_500k + (Decimal(schritte) * schritt_geb_500k))

    for grenze, betrag in staffel_regel:
        if gw > grenze:
            return _q2(betrag)
    return _q2(staffel_regel[-1][1] if staffel_regel else Decimal("0"))


def berechne_rvg21_wertgebuehr(streitwert: Any, pkh: bool = False) -> Decimal:
    gw = _to_dec(streitwert, "0")
    return _berechne_staffel(
        gw=gw,
        ist_pkh=bool(pkh),
        staffel_regel=_RVG21_REGEL_STAFFEL,
        staffel_pkh=_RVG21_PKH_STAFFEL,
        basis_500k=Decimal("500000"),
        schritt_500k=Decimal("50000"),
        basis_wert_500k=Decimal("3539"),
        schritt_geb_500k=Decimal("150"),
    )


def berechne_rvg25_wertgebuehr(streitwert: Any, pkh: bool = False) -> Decimal:
    gw = _to_dec(streitwert, "0")
    return _berechne_staffel(
        gw=gw,
        ist_pkh=bool(pkh),
        staffel_regel=_RVG25_REGEL_STAFFEL,
        staffel_pkh=_RVG25_PKH_STAFFEL,
        basis_500k=Decimal("500000"),
        schritt_500k=Decimal("50000"),
        basis_wert_500k=Decimal("3752"),
        schritt_geb_500k=Decimal("175"),
    )


def berechne_kopien_pauschale(anzahl: int, bereits_berechnet: int = 0, farbig: bool = False) -> tuple[Decimal, str]:
    n = max(0, int(anzahl))
    bb = max(0, int(bereits_berechnet))
    if n <= 0:
        return Decimal("0.00"), ""
    gesamt = n + bb
    p_erste = Decimal("1.00") if farbig else Decimal("0.50")
    p_weitere = Decimal("0.30") if farbig else Decimal("0.15")
    art_bez = "Farbdrucke" if farbig else "Kopien"

    if gesamt > 50:
        rest_frei = 50 - bb
        if rest_frei > 0:
            n_erste = min(n, rest_frei)
            n_weitere = max(0, n - n_erste)
            betrag = _q2(Decimal(n_erste) * p_erste + Decimal(n_weitere) * p_weitere)
            if n_weitere > 0:
                txt = f"7000 Nr. 1 VV RVG {n} {art_bez}: {n_erste} à {p_erste:.2f} €, {n_weitere} à {p_weitere:.2f} €".replace(".", ",")
            else:
                txt = f"7000 Nr. 1 VV RVG {n} {art_bez} à {p_erste:.2f} €".replace(".", ",")
            return betrag, txt
        betrag = _q2(Decimal(n) * p_weitere)
        txt = f"7000 Nr. 1 VV RVG {n} {art_bez} à {p_weitere:.2f} €".replace(".", ",")
        return betrag, txt

    betrag = _q2(Decimal(n) * p_erste)
    txt = f"7000 Nr. 1 VV RVG {n} {art_bez} à {p_erste:.2f} €".replace(".", ",")
    return betrag, txt


def berechne_dateien_pauschale(anzahl: int, tarif_jahr: int = 25) -> tuple[Decimal, str]:
    n = max(0, int(anzahl))
    if n <= 0:
        return Decimal("0.00"), ""
    if int(tarif_jahr) in (21, 25):
        betrag = min(Decimal("5.00"), _q2(Decimal(n) * Decimal("1.50")))
    else:
        betrag = _q2(Decimal(n) * Decimal("2.50"))
    return _q2(betrag), f"7000 Nr. 2 VV RVG Pauschale für {n} Dateien"


def berechne_ptp_pauschale(basis_gebuehren_netto: Any) -> tuple[Decimal, str]:
    basis = max(Decimal("0.00"), _to_dec(basis_gebuehren_netto, "0"))
    betrag = min(Decimal("20.00"), _q2(basis * Decimal("0.20")))
    basis_fmt = f"{_q2(basis):.2f}".replace(".", ",")
    return betrag, f"7002 VV RVG Auslagenpauschale aus {basis_fmt} €"


@dataclass
class GebuehrenBaumKnoten:
    text: str
    knoten_id: str
    icon: str = ""
    index: str = ""
    ziel: str = ""
    kinder: list["GebuehrenBaumKnoten"] = field(default_factory=list)


@dataclass
class GebuehrenEintrag:
    gebuehren_id: str
    gesetzestext: str = ""
    art: str = ""
    min_wert: str = ""
    mit_wert: str = ""
    max_wert: str = ""
    pv_wert: str = ""
    fst_wert: str = ""
    info_text: str = ""


def _finde_siu_datei(netz_pfad: Path, basis_dir: Path, *namen: str) -> Path | None:
    kandidaten: list[Path] = []
    for root_dir in (netz_pfad, netz_pfad / "update" / "netz", basis_dir):
        if not root_dir or str(root_dir) == ".":
            continue
        for name in namen:
            kandidaten.append(root_dir / name)
    for p in kandidaten:
        if p.exists() and p.is_file():
            return p
    return None


def lade_gebuehrenbaum(netz_pfad: Path, basis_dir: Path | None = None) -> tuple[list[GebuehrenBaumKnoten], dict[str, GebuehrenBaumKnoten]]:
    pfad = _finde_siu_datei(netz_pfad, basis_dir or Path(__file__).resolve().parent, "Gebührenbaum.siu", "gebührenbaum.siu", "gebuehrenbaum.siu")
    wurzeln: list[GebuehrenBaumKnoten] = []
    by_id: dict[str, GebuehrenBaumKnoten] = {}
    if pfad is None:
        return wurzeln, by_id

    text, _ = detect_and_decode(pfad.read_bytes())
    nachzuegler: list[GebuehrenBaumKnoten] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(":") or line.startswith(";"):
            continue
        teile = line.split(";")
        if len(teile) < 2:
            continue
        k_text = teile[0].strip()
        k_id = teile[1].strip()
        k_icon = teile[2].strip() if len(teile) > 2 else ""
        k_idx = teile[3].strip() if len(teile) > 3 else ""
        k_ziel = teile[4].strip() if len(teile) > 4 else ""
        if not k_id:
            continue

        knoten = GebuehrenBaumKnoten(
            text=k_text or k_id,
            knoten_id=k_id,
            icon=k_icon,
            index=k_idx,
            ziel=k_ziel,
        )
        by_id[k_id] = knoten
        if not k_ziel:
            wurzeln.append(knoten)
        elif k_ziel in by_id:
            by_id[k_ziel].kinder.append(knoten)
        else:
            nachzuegler.append(knoten)

    for knoten in nachzuegler:
        if knoten.ziel in by_id:
            by_id[knoten.ziel].kinder.append(knoten)
        else:
            wurzeln.append(knoten)

    return wurzeln, by_id


def _parse_gebuehren_cp(pfad: Path | None) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    if pfad is None or not pfad.exists():
        return cp
    raw_text, _ = detect_and_decode(pfad.read_bytes())
    bereinigt: list[str] = []
    for line in raw_text.splitlines():
        s = line.strip()
        if not s or s.startswith((";", "#")):
            bereinigt.append(line)
            continue
        if s.startswith("[") and s.endswith("]"):
            bereinigt.append(line)
            continue
        if "=" in line:
            bereinigt.append(line)
        else:
            if bereinigt and not bereinigt[-1].strip().startswith("["):
                bereinigt[-1] = f"{bereinigt[-1]}~cr{line.strip()}"
    try:
        cp.read_string("\n".join(bereinigt), source=str(pfad))
    except configparser.ParsingError:
        cp = read_ini_safe(pfad)
    return cp


def lade_gebuehren_und_info(
    netz_pfad: Path,
    basis_dir: Path | None = None,
) -> tuple[dict[str, GebuehrenEintrag], Path | None, Path | None]:
    b_dir = basis_dir or Path(__file__).resolve().parent
    geb_pfad = _finde_siu_datei(netz_pfad, b_dir, "Gebühren.siu", "gebühren.siu", "gebuehren.siu")
    info_pfad = _finde_siu_datei(netz_pfad, b_dir, "GebührenInfo.siu", "gebühreninfo.siu", "gebuehreninfo.siu")

    geb_cp = _parse_gebuehren_cp(geb_pfad)
    info_cp = _parse_gebuehren_cp(info_pfad)

    eintraege: dict[str, GebuehrenEintrag] = {}
    alle_sektionen: list[str] = list(geb_cp.sections())
    for sec in info_cp.sections():
        if sec not in eintraege and sec not in alle_sektionen:
            alle_sektionen.append(sec)

    for sec in alle_sektionen:
        ges_raw = get_ini_ci(geb_cp, sec, "Gesetzestext", "")
        art_raw = get_ini_ci(geb_cp, sec, "Art", "")
        min_raw = get_ini_ci(geb_cp, sec, "Min", "")
        mit_raw = get_ini_ci(geb_cp, sec, "Mit", "")
        max_raw = get_ini_ci(geb_cp, sec, "Max", "")
        pv_raw = get_ini_ci(geb_cp, sec, "PV", "")
        fst_raw = get_ini_ci(geb_cp, sec, "Fst", "") or get_ini_ci(geb_cp, sec, "FST", "")
        info_raw = get_ini_ci(info_cp, sec, "Info", "")

        eintraege[sec] = GebuehrenEintrag(
            gebuehren_id=sec,
            gesetzestext=ges_raw.replace("~cr", "\n"),
            art=art_raw.strip(),
            min_wert=min_raw.strip(),
            mit_wert=mit_raw.strip(),
            max_wert=max_raw.strip(),
            pv_wert=pv_raw.strip(),
            fst_wert=fst_raw.strip(),
            info_text=info_raw.replace("~cr", "\n"),
        )

    return eintraege, geb_pfad, info_pfad


def speichere_gebuehren_feld(pfad: Path, gebuehren_id: str, schluessel: str, wert: str) -> None:
    cp = _parse_gebuehren_cp(pfad)
    if not cp.has_section(gebuehren_id):
        cp.add_section(gebuehren_id)
    cp.set(gebuehren_id, schluessel, wert.replace("\r\n", "\n").replace("\n", "~cr"))
    write_ini_cp1252(pfad, cp)


def vergib_naechste_rechnungsnummer_und_buche(
    siu: SiuManager,
    db_cfg: DbConfig,
    netz_pfad: Path,
    *,
    az: str,
    rubrum: str,
    sachbearbeiter: str,
    betrag_brutto_eur: Decimal,
    ust_satz: Decimal = Decimal("19"),
    buchungs_datum: date | None = None,
    buchungstext_prefix: str = "RNr",
) -> tuple[str, int]:
    dt_buch = buchungs_datum or date.today()
    brutto_q = _q2(betrag_brutto_eur)
    ust_q = _q2(ust_satz)

    fibu_siu = netz_pfad / "Fibu" / "fibu.siu"
    if not fibu_siu.exists() and (netz_pfad / "fibu" / "fibu.siu").exists():
        fibu_siu = netz_pfad / "fibu" / "fibu.siu"

    cp_fibu = read_ini_safe(fibu_siu)
    letzte_nr = get_int_flexible(cp_fibu, "LetzteRechnung", "Nr", 0)
    neue_nr_int = letzte_nr + 1
    neue_nr_str = str(neue_nr_int)

    if not cp_fibu.has_section("LetzteRechnung"):
        cp_fibu.add_section("LetzteRechnung")
    cp_fibu.set("LetzteRechnung", "Nr", neue_nr_str)
    write_ini_cp1252(fibu_siu, cp_fibu)

    rnr_siu = fibu_siu.parent / "rechnungsnummern.siu"
    cp_rnr = read_ini_safe(rnr_siu)
    if not cp_rnr.has_section(neue_nr_str):
        cp_rnr.add_section(neue_nr_str)
    cp_rnr.set(neue_nr_str, "Datum", datetime.now().strftime("%d.%m.%Y"))
    cp_rnr.set(neue_nr_str, "Az", az.strip())
    cp_rnr.set(neue_nr_str, "Rubrum", rubrum.strip())
    write_ini_cp1252(rnr_siu, cp_rnr)

    az_jahr_int: int | None = None
    az_nr_int: int | None = None
    if "/" in az:
        j_s, n_s = az.split("/", 1)
        if j_s.strip().isdigit():
            az_jahr_int = int(j_s.strip())
        if n_s.strip().isdigit():
            az_nr_int = int(n_s.strip())

    buchungs_id = buche_aktenkonto_postgres(
        siu=siu,
        db_cfg=db_cfg,
        wert_datum=dt_buch,
        betrag_signed=float(-abs(brutto_q)),
        ust_satz=float(ust_q),
        finanzkonto=8400,
        gegenkonto=2000,
        text=f"{buchungstext_prefix}{neue_nr_str}",
        eu_umsatz=0,
        sachbearbeiter=sachbearbeiter.strip(),
        rechnungsnr=neue_nr_str,
        azjahr=az_jahr_int,
        aznr=az_nr_int,
    )
    return neue_nr_str, buchungs_id


def buche_rechnung_ohne_nr_postgres(
    siu: SiuManager,
    db_cfg: DbConfig,
    *,
    az: str,
    sachbearbeiter: str,
    betrag_brutto_eur: Decimal,
    ust_satz: Decimal = Decimal("19"),
    buchungs_datum: date | None = None,
) -> int:
    dt_buch = buchungs_datum or date.today()
    brutto_q = _q2(betrag_brutto_eur)
    ust_q = _q2(ust_satz)

    az_jahr_int: int | None = None
    az_nr_int: int | None = None
    if "/" in az:
        j_s, n_s = az.split("/", 1)
        if j_s.strip().isdigit():
            az_jahr_int = int(j_s.strip())
        if n_s.strip().isdigit():
            az_nr_int = int(n_s.strip())

    return buche_aktenkonto_postgres(
        siu=siu,
        db_cfg=db_cfg,
        wert_datum=dt_buch,
        betrag_signed=float(-abs(brutto_q)),
        ust_satz=float(ust_q),
        finanzkonto=8400,
        gegenkonto=2000,
        text=f"Rechnung{dt_buch.strftime('%d.%m.%Y')}",
        eu_umsatz=0,
        sachbearbeiter=sachbearbeiter.strip(),
        rechnungsnr="",
        azjahr=az_jahr_int,
        aznr=az_nr_int,
    )


def ermittle_erech_profile(basis_dir: Path | None = None) -> list[str]:
    """Ermittelt angelegte Profile aus SokoIur eRechnung (local_config.json -> shared_firms.json + Fallbacks)."""
    profile: list[str] = []
    gesehen: set[str] = set()

    def _add(p_name: Any) -> None:
        s = str(p_name or "").strip()
        if s and s.lower() not in gesehen:
            gesehen.add(s.lower())
            profile.append(s)

    here_dir = Path(basis_dir) if basis_dir is not None else Path(__file__).resolve().parent
    parent_dir = here_dir.parent

    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    erech_local_cfg = Path(local_app_data) / "SokoIur_eRechnung" / "local_config.json"

    base_data_paths: list[Path] = []
    if erech_local_cfg.exists() and erech_local_cfg.is_file():
        try:
            loc_data = json.loads(erech_local_cfg.read_text(encoding="utf-8-sig"))
            if isinstance(loc_data, dict):
                bdp = str(loc_data.get("base_data_path") or "").strip()
                if bdp:
                    base_data_paths.append(Path(bdp))
        except Exception:
            pass

    for bdp in base_data_paths:
        shared_firms = bdp / "shared_firms.json"
        if shared_firms.exists() and shared_firms.is_file():
            try:
                firms = json.loads(shared_firms.read_text(encoding="utf-8-sig"))
                if isinstance(firms, list):
                    for item in firms:
                        if isinstance(item, dict):
                            _add(item.get("profil_name"))
            except Exception:
                pass

    kandidaten_json: list[Path] = [
        get_special_folder_26() / "SokoIur_eRechnung" / "config.json",
        get_special_folder_26() / "SokoIur" / "eRechnung" / "config.json",
        parent_dir / "eRech" / "config.json",
    ]
    for cfg_file in kandidaten_json:
        if cfg_file.exists() and cfg_file.is_file():
            try:
                daten = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
                if isinstance(daten, dict):
                    for p_item in daten.get("profiles") or []:
                        if isinstance(p_item, dict):
                            _add(p_item.get("profil_name"))
            except Exception:
                pass

    _add("RA_Sokolowski")
    _add("RASokolowski")
    return profile


def _ermittle_fibu_siu_pfad(netz_pfad: Path) -> Path:
    fibu_siu = netz_pfad / "Fibu" / "fibu.siu"
    if not fibu_siu.exists() and (netz_pfad / "fibu" / "fibu.siu").exists():
        fibu_siu = netz_pfad / "fibu" / "fibu.siu"
    return fibu_siu


def reserviere_naechste_rechnungsnummer(
    netz_pfad: Path,
    *,
    az: str,
    rubrum: str,
) -> str:
    """Vergibt die naechste Rechnungsnummer in fibu.siu / rechnungsnummern.siu ohne Buchung."""
    fibu_siu = _ermittle_fibu_siu_pfad(netz_pfad)
    cp_fibu = read_ini_safe(fibu_siu)
    letzte_nr = get_int_flexible(cp_fibu, "LetzteRechnung", "Nr", 0)
    neue_nr_int = letzte_nr + 1
    neue_nr_str = str(neue_nr_int)

    if not cp_fibu.has_section("LetzteRechnung"):
        cp_fibu.add_section("LetzteRechnung")
    cp_fibu.set("LetzteRechnung", "Nr", neue_nr_str)
    write_ini_cp1252(fibu_siu, cp_fibu)

    rnr_siu = fibu_siu.parent / "rechnungsnummern.siu"
    cp_rnr = read_ini_safe(rnr_siu)
    if not cp_rnr.has_section(neue_nr_str):
        cp_rnr.add_section(neue_nr_str)
    cp_rnr.set(neue_nr_str, "Datum", datetime.now().strftime("%d.%m.%Y"))
    cp_rnr.set(neue_nr_str, "Az", (az or "").strip())
    cp_rnr.set(neue_nr_str, "Rubrum", (rubrum or "").strip())
    write_ini_cp1252(rnr_siu, cp_rnr)
    return neue_nr_str


def buche_erstellte_erechnung_postgres(
    siu: SiuManager,
    db_cfg: DbConfig,
    *,
    rechnungsnr: str,
    az: str,
    sachbearbeiter: str,
    betrag_brutto_eur: Decimal,
    ust_satz: Decimal = Decimal("19"),
    buchungs_datum: date | None = None,
    buchungstext_prefix: str = "RNr",
) -> int:
    """Bucht eine in eRech erstellte Rechnung in public.aktenkonto (PostgreSQL)."""
    dt_buch = buchungs_datum or date.today()
    brutto_q = _q2(betrag_brutto_eur)
    ust_q = _q2(ust_satz)
    rnr_clean = str(rechnungsnr or "").strip()

    az_jahr_int: int | None = None
    az_nr_int: int | None = None
    if "/" in (az or ""):
        j_s, n_s = az.split("/", 1)
        if j_s.strip().isdigit():
            az_jahr_int = int(j_s.strip())
        if n_s.strip().isdigit():
            az_nr_int = int(n_s.strip())

    return buche_aktenkonto_postgres(
        siu=siu,
        db_cfg=db_cfg,
        wert_datum=dt_buch,
        betrag_signed=float(-abs(brutto_q)),
        ust_satz=float(ust_q),
        finanzkonto=8400,
        gegenkonto=2000,
        text=f"{buchungstext_prefix}{rnr_clean}" if rnr_clean else f"Rechnung{dt_buch.strftime('%d.%m.%Y')}",
        eu_umsatz=0,
        sachbearbeiter=(sachbearbeiter or "").strip(),
        rechnungsnr=rnr_clean,
        azjahr=az_jahr_int,
        aznr=az_nr_int,
    )


def schreibe_erech_transfer_csv(
    ziel_csv: Path,
    *,
    rechnungsnummer: str,
    rechnungsdatum: str,
    faelligkeitsdatum: str,
    empfaenger: dict[str, Any],
    aktenzeichen: str,
    kunde_aktenzeichen: str,
    leistungszeitraum_kopf: str,
    positionen: list[list[str]],
    ratenzahlung: bool = False,
) -> Path:
    """Schreibt die Übergabe-CSV für SokoIur_eRechnung.exe inkl. Rechnungsempfänger-Daten."""
    header = [
        "Rechnungsnummer",
        "Rechnungsdatum",
        "Faelligkeitsdatum",
        "KundeName",
        "KundeStrasse",
        "KundePLZ",
        "KundeOrt",
        "KundeLand",
        "KundeEmail",
        "KundeEndpoint",
        "KundeEndpointScheme",
        "KundeNr",
        "Aktenzeichen",
        "KundeAktenzeichen",
        "IhrZeichen",
        "LeistungszeitraumKopf",
        "Ratenzahlung",
        "PosNr",
        "Menge",
        "Einheit",
        "Bezeichnung",
        "EinzelpreisNetto",
        "Steuersatz",
        "Zusatztext",
        "LeistungszeitraumPos",
        "KundeAnrede",
        "KundeZusatz",
        "KundeTelefon",
        "KundeUStId",
        "KundeBankverbindung",
    ]

    def _pick(d: dict[str, Any], *ks: str) -> str:
        low_d = {str(k).strip().lower(): v for k, v in (d or {}).items()}
        for k in ks:
            v = low_d.get(str(k).strip().lower())
            if v is not None and str(v).strip() != "" and str(v).strip().lower() != "none":
                return str(v).strip()
        return ""

    kd_anrede = _pick(empfaenger, "anrede")
    kd_vorname = _pick(empfaenger, "vorname", "first_name")
    kd_nachname = _pick(empfaenger, "nachname", "last_name")
    kd_name = (" ".join(p for p in (kd_vorname, kd_nachname) if p).strip()
               or _pick(empfaenger, "name", "kundenname", "kunde_name"))
    ihr_zeichen = (_pick(empfaenger, "ihr_zeichen", "zeichen", "fremdzeichen") or (kunde_aktenzeichen or "").strip() or "-")
    kd_zusatz = _pick(empfaenger, "zusatz")
    kd_strasse = _pick(empfaenger, "strasse", "straße", "str", "kundestrasse", "kunde_strasse", "street")
    kd_plz = _pick(empfaenger, "plz", "kundeplz", "kunde_plz", "postleitzahl", "zip")
    kd_ort = _pick(empfaenger, "ort", "kundeort", "kunde_ort", "stadt", "city")
    kd_land = _pick(empfaenger, "land") or "DE"
    kd_email = _pick(empfaenger, "email", "e_mail", "mail", "kundeemail", "kunde_email", "email_geschaeftl", "email_privat")
    kd_tel = str(empfaenger.get("telefon") or "").strip()
    kd_ustid = str(empfaenger.get("ust_id") or "").strip()
    kd_bank = str(empfaenger.get("bankverbindung") or "").strip()
    kd_endpoint = str(empfaenger.get("endpoint") or kd_email).strip()
    kd_scheme = str(empfaenger.get("endpoint_scheme") or "EM").strip() or "EM"
    kd_nr = str(empfaenger.get("kunde_nr") or "0").strip() or "0"
    rate_str = "True" if ratenzahlung else "False"

    empf_info_teile = [
        t
        for t in (
            f"Anrede: {kd_anrede}" if kd_anrede else "",
            f"Zusatz: {kd_zusatz}" if kd_zusatz else "",
            f"Tel.: {kd_tel}" if kd_tel else "",
            f"USt-IdNr.: {kd_ustid}" if kd_ustid else "",
            f"Bank: {kd_bank}" if kd_bank else "",
        )
        if t
    ]
    empf_zusatztext = " | ".join(empf_info_teile)

    ziel_csv.parent.mkdir(parents=True, exist_ok=True)
    with ziel_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";", lineterminator="\n")
        writer.writerow(header)
        for idx, r in enumerate(positionen or [], start=1):
            v = (list(r) + [""] * 7)[:7]
            bez = str(v[0] or "").strip()
            anz_d = _to_dec(v[2], "0")
            if anz_d > 0:
                bez = f"{bez} | {v[2]} Gebühren aus {v[1]} €"
            netto_pos = _q2(_to_dec(v[3], "0") + _to_dec(v[4], "0"))
            ust_pos = _to_dec(v[5], "19")
            writer.writerow([
                rechnungsnummer,
                rechnungsdatum,
                faelligkeitsdatum,
                kd_name,
                kd_strasse,
                kd_plz,
                kd_ort,
                kd_land,
                kd_email,
                kd_endpoint,
                kd_scheme,
                kd_nr,
                aktenzeichen,
                kunde_aktenzeichen or ihr_zeichen,
                ihr_zeichen,
                leistungszeitraum_kopf,
                rate_str,
                idx,
                1,
                "C62",
                bez,
                f"{netto_pos:.2f}",
                str(ust_pos),
                empf_zusatztext if idx == 1 else "",
                "",
                kd_anrede,
                kd_zusatz,
                kd_tel,
                kd_ustid,
                kd_bank,
            ])
    return ziel_csv


def lese_erech_rueckgabe_json(pfad: Path) -> dict[str, Any] | None:
    """Liest und validiert eine optionale JSON-Rückgabedatei von SokoIur_eRechnung.exe."""
    if not pfad or not pfad.exists() or not pfad.is_file():
        return None
    try:
        raw = pfad.read_text(encoding="utf-8-sig").strip()
        if not raw:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        return data
    except Exception:
        return None


def _pdf_enthaelt_zugferd_xml(pdf_pfad: Path) -> bool:
    """Prüft, ob eine PDF-Datei eingebettete ZUGFeRD-/Factur-X-XML-Daten enthält."""
    if not pdf_pfad.exists() or not pdf_pfad.is_file():
        return False
    try:
        data = pdf_pfad.read_bytes()
    except OSError:
        return False

    lower_data = data.lower()
    if any(
        marker in lower_data
        for marker in (b"factur-x.xml", b"zugferd", b"crossindustryinvoice", b"urn:factur-x.eu")
    ):
        return True

    if b"pk\x03\x04" in data:
        idx = data.find(b"pk\x03\x04")
        while idx != -1:
            try:
                with zipfile.ZipFile(io.BytesIO(data[idx:])) as zf:
                    for name in zf.namelist():
                        if name.lower().endswith(".xml"):
                            return True
            except Exception:
                pass
            idx = data.find(b"pk\x03\x04", idx + 4)
    return False


def pruefe_zugferd_erstellt(
    such_ordner: list[Path],
    start_ts: float,
    rechnungsnummer: str = "",
) -> Path | None:
    """
    Prüft nach Aufruf von SokoIur_eRechnung.exe, ob ab `start_ts` eine ZUGFeRD-PDF
    erstellt/aktualisiert wurde. Gibt den Pfad zur gefundenen PDF zurück oder None.
    """
    rnr_clean = (rechnungsnummer or "").strip().lower()
    treffer: list[tuple[float, Path]] = []
    gesehen: set[Path] = set()

    for ordner in such_ordner:
        if not ordner or not ordner.exists() or not ordner.is_dir():
            continue
        try:
            for pdf_file in ordner.rglob("*.pdf"):
                resolved = pdf_file.resolve()
                if resolved in gesehen:
                    continue
                gesehen.add(resolved)
                try:
                    st = pdf_file.stat()
                except OSError:
                    continue
                if st.st_mtime < (start_ts - 2.0):
                    continue
                if _pdf_enthaelt_zugferd_xml(pdf_file):
                    prio = 1.0 if (rnr_clean and rnr_clean in pdf_file.name.lower()) else 0.0
                    treffer.append((st.st_mtime + prio, pdf_file))
        except Exception:
            continue

    if not treffer:
        return None
    treffer.sort(key=lambda item: item[0], reverse=True)
    return treffer[0][1]


def _normalisiere_siu_text(raw: str) -> str:
    """Bereinigt ~cr-Marker und Zeilenumbrueche aus SIU-Texten."""
    txt = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    txt = re.sub(r"~cr(?:\n)?", "\n", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def _parse_siu_sektionen_roh(pfad: Path | None, feld_name: str) -> dict[str, str]:
    """Liest Sektionen aus einer SIU-Datei case-insensitive (inkl. Fallback fuer fehlende Praefixe)."""
    ergebnis: dict[str, str] = {}
    if pfad is None or not pfad.exists() or not pfad.is_file():
        return ergebnis

    raw_text, _ = detect_and_decode(pfad.read_bytes())
    akt_sec = ""
    akt_lines: list[str] = []

    def _flush() -> None:
        nonlocal akt_sec, akt_lines
        if not akt_sec:
            return
        key = akt_sec.strip().lower()
        joined = "\n".join(akt_lines).strip()
        joined = re.sub(rf"^(?:{re.escape(feld_name)}\s*=\s*)+", "", joined, flags=re.IGNORECASE)
        cleaned = _normalisiere_siu_text(joined)
        if cleaned:
            vorhanden = ergebnis.get(key, "")
            if not vorhanden:
                ergebnis[key] = cleaned
            elif cleaned not in vorhanden and len(cleaned) > len(vorhanden):
                ergebnis[key] = cleaned
        akt_sec = ""
        akt_lines = []

    for raw_line in raw_text.splitlines():
        s = raw_line.strip()
        if s.startswith("[") and s.endswith("]"):
            _flush()
            akt_sec = s[1:-1].strip()
            akt_lines = []
            continue
        if not akt_sec:
            continue
        if not s or s.startswith(";"):
            continue
        low_s = s.lower()
        if low_s.startswith(("art=", "min=", "mit=", "max=", "pv=", "fst=")):
            continue
        if low_s.startswith(f"{feld_name.lower()}="):
            val = s.split("=", 1)[1]
            akt_lines.append(val)
        elif "=" not in s or akt_lines:
            akt_lines.append(s)

    _flush()
    return ergebnis


def lade_gebuehren_und_info_ci(
    netz_pfad: Path,
    basis_dir: Path | None = None,
) -> tuple[dict[str, GebuehrenEintrag], Path | None, Path | None]:
    """Wie lade_gebuehren_und_info, jedoch mit case-insensitiver Zuordnung und Duplikat-Merge."""
    eintraege, geb_pfad, info_pfad = lade_gebuehren_und_info(netz_pfad, basis_dir)
    geb_roh = _parse_siu_sektionen_roh(geb_pfad, "Gesetzestext")
    info_roh = _parse_siu_sektionen_roh(info_pfad, "Info")

    ci_map: dict[str, GebuehrenEintrag] = {}
    for k, v in eintraege.items():
        lk = k.strip().lower()
        if lk not in ci_map:
            ci_map[lk] = v
        else:
            if not ci_map[lk].gesetzestext.strip() and v.gesetzestext.strip():
                ci_map[lk].gesetzestext = v.gesetzestext
            if not ci_map[lk].info_text.strip() and v.info_text.strip():
                ci_map[lk].info_text = v.info_text

    alle_keys = set(ci_map.keys()) | set(geb_roh.keys()) | set(info_roh.keys())
    for lk in alle_keys:
        entry = ci_map.get(lk)
        if entry is None:
            entry = GebuehrenEintrag(gebuehren_id=lk)
            ci_map[lk] = entry
        if not entry.gesetzestext.strip() and geb_roh.get(lk):
            entry.gesetzestext = geb_roh[lk]
        if not entry.info_text.strip() and info_roh.get(lk):
            entry.info_text = info_roh[lk]

    return ci_map, geb_pfad, info_pfad


def wiederherstelle_katalog_texte_aus_siu(
    katalog_daten: dict[str, Any],
    netz_pfad: Path,
    basis_dir: Path | None = None,
) -> dict[str, int]:
    """Ergaenzt bei bestehenden Katalogknoten nur leere/fehlende gesetzestext- und info-Felder aus SIU.

    JSON-Texte behalten bei Konflikten immer Vorrang. Es werden keine neuen Knoten angelegt.
    """
    stats = {"gesetzestext_ergaenzt": 0, "info_ergaenzt": 0, "knoten_geprueft": 0}
    if not isinstance(katalog_daten, dict):
        return stats
    wurzeln = katalog_daten.get("wurzeln")
    if not isinstance(wurzeln, list):
        return stats

    ci_map, _, _ = lade_gebuehren_und_info_ci(netz_pfad, basis_dir)
    if not ci_map:
        return stats

    def _walk(knoten: Any) -> None:
        if not isinstance(knoten, dict):
            return
        stats["knoten_geprueft"] += 1
        kid = str(knoten.get("id") or "").strip().lower()
        treffer = ci_map.get(kid) if kid else None

        geb = knoten.get("gebuehr")
        if not isinstance(geb, dict):
            geb = {}
            knoten["gebuehr"] = geb

        if treffer is not None:
            ges_akt = str(geb.get("gesetzestext") or "").strip()
            if not ges_akt and treffer.gesetzestext.strip():
                geb["gesetzestext"] = treffer.gesetzestext.strip()
                stats["gesetzestext_ergaenzt"] += 1

            info_akt = str(knoten.get("info") or "").strip()
            if not info_akt and treffer.info_text.strip():
                knoten["info"] = treffer.info_text.strip()
                stats["info_ergaenzt"] += 1

        for ch in knoten.get("children") or []:
            _walk(ch)

    for w in wurzeln:
        _walk(w)

    return stats


# =====================================================================
# Additive Erweiterung: RVG Anlage 1 (gesetze-im-internet.de) & Cache
# =====================================================================

RVG_ANLAGE1_URL = "https://www.gesetze-im-internet.de/rvg/anlage_1.html"
RVG_ANLAGE1_CACHE_HTML = "rvg_anlage_1.html"
RVG_ANLAGE1_CACHE_META = "rvg_anlage_1.meta.json"


@dataclass
class Anlage1Auszug:
    """Ergebnis einer Extraktion aus dem lokalen Cache von RVG Anlage 1."""

    nummer: str
    gefunden: bool
    text: str
    quelle_url: str = RVG_ANLAGE1_URL
    cache_pfad: Path | None = None
    cache_stand: str = ""
    warnung: str = ""


def extrahiere_vv_nummer(gebuehren_id: str, titel: str = "") -> str:
    """Extrahiert die fuehrende VV-Gebuehrennummer ohne Fassungssuffix (z. B. R25/R21).

    Beispiele:
    - ('vv4100R25', '4100 VV RVG Grundgebühr') -> '4100'
    - ('vv23021R25', '2302.1 VV RVG Geschäftsgebühr Sozialrecht') -> '2302.1'
    - ('vv3106aR25', '3106 VV RVG Terminsgebühr Sozialgericht') -> '3106'
    - ('AllgemeinR25', 'Allgemeine Gebühren 1000 ff.') -> ''
    """
    t = (titel or "").strip()
    if t:
        m_titel = re.match(r"^(\d{4}(?:\.\d+)?[a-zA-Z]?)\b", t)
        if m_titel:
            return m_titel.group(1)

    gid = (gebuehren_id or "").strip()
    if not gid:
        return ""

    # Fuehrendes vv/VV und nachgestellte Fassungssuffixe (z. B. R25, R21, R13, R04) entfernen
    if gid.lower().startswith("vv"):
        rest = gid[2:]
        rest = re.sub(r"R\d{2}$", "", rest, flags=re.IGNORECASE)
        m_id = re.match(r"^(\d{4}(?:\.\d+)?[a-zA-Z]?)", rest)
        if m_id:
            return m_id.group(1)

    return ""


def baue_rvg_anlage1_url(
    gebuehren_id: str,
    titel: str = "",
    *,
    base_url: str = RVG_ANLAGE1_URL,
    anchor_mode: str = "none",
    custom_template: str = "",
) -> str:
    """Erzeugt die Ziel-URL fuer RVG Anlage 1 (standardmaessig ohne unsicheren Anker)."""
    nr = extrahiere_vv_nummer(gebuehren_id, titel)
    if anchor_mode == "custom_template" and custom_template.strip() and nr:
        nr_digits = re.sub(r"\D", "", nr)
        return custom_template.format(nr=nr, nr_digits=nr_digits, base_url=base_url)
    return base_url


def _erzeuge_anlage1_html_parser() -> Any:
    """Erzeugt den HTML-Parser fuer Anlage 1 erst bei Bedarf (Lazy-Import)."""
    from html.parser import HTMLParser

    class _Anlage1HTMLParser(HTMLParser):
        """Konvertiert HTML von gesetze-im-internet.de in bereinigte Textzeilen."""

        _SKIP_TAGS = {"script", "style", "head", "noscript"}
        _BLOCK_TAGS = {
            "p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6",
            "dt", "dd", "section", "article", "table", "thead", "tbody", "tfoot",
        }
        _CELL_TAGS = {"td", "th"}

        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self._skip_depth = 0
            self._parts: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            t = tag.lower()
            if t in self._SKIP_TAGS:
                self._skip_depth += 1
                return
            if self._skip_depth > 0:
                return
            if t in self._BLOCK_TAGS:
                self._parts.append("\n")
            elif t in self._CELL_TAGS:
                if self._parts and not self._parts[-1].endswith(("\n", " | ")):
                    self._parts.append(" | ")

        def handle_endtag(self, tag: str) -> None:
            t = tag.lower()
            if t in self._SKIP_TAGS and self._skip_depth > 0:
                self._skip_depth -= 1
                return
            if self._skip_depth > 0:
                return
            if t in self._BLOCK_TAGS:
                self._parts.append("\n")

        def handle_data(self, data: str) -> None:
            if self._skip_depth > 0 or not data:
                return
            self._parts.append(data)

        def get_lines(self) -> list[str]:
            raw = "".join(self._parts)
            lines: list[str] = []
            for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
                cleaned = re.sub(r"[ \t\xa0]+", " ", line).strip()
                cleaned = re.sub(r"^\|\s*", "", cleaned).strip()
                cleaned = re.sub(r"\s*\|$", "", cleaned).strip()
                if cleaned:
                    lines.append(cleaned)
            return lines

    return _Anlage1HTMLParser()


def ermittle_anlage1_cache_pfade(cache_dir: Path) -> tuple[Path, Path]:
    """Liefert (html_pfad, meta_pfad) fuer den lokalen Anlage-1-Cache."""
    return cache_dir / RVG_ANLAGE1_CACHE_HTML, cache_dir / RVG_ANLAGE1_CACHE_META


def aktualisiere_anlage1_cache(
    cache_dir: Path,
    *,
    url: str = RVG_ANLAGE1_URL,
    timeout_sek: float = 15.0,
) -> tuple[bool, str, Path, str]:
    """Laedt RVG Anlage 1 manuell herunter und speichert HTML + Meta-Daten atomar im Cache.

    Rueckgabe: (erfolg, meldung, html_pfad, cache_stand)
    """
    html_pfad, meta_pfad = ermittle_anlage1_cache_pfade(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "SokoIur/RVG (https://sokolowski.org; lokaler Kanzlei-Cache)",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sek) as resp:
            raw_bytes = resp.read()
            status = getattr(resp, "status", 200)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, f"Abruf fehlgeschlagen: {exc}", html_pfad, ""

    if not raw_bytes:
        return False, "Der Server hat eine leere Antwort geliefert.", html_pfad, ""

    decoded, encoding = detect_and_decode(raw_bytes)
    stand_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")

    tmp_html = html_pfad.with_suffix(".html.tmp")
    tmp_html.write_text(decoded, encoding="utf-8")
    os.replace(tmp_html, html_pfad)

    meta = {
        "quelle_url": url,
        "abgerufen_am": stand_str,
        "http_status": int(status),
        "bytes": len(raw_bytes),
        "encoding_quelle": encoding,
    }
    tmp_meta = meta_pfad.with_suffix(".json.tmp")
    tmp_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_meta, meta_pfad)

    return True, f"Cache aktualisiert ({len(raw_bytes)} Bytes, Stand: {stand_str}).", html_pfad, stand_str


def extrahiere_anlage1_abschnitt(
    html_text: str,
    vv_nummer: str,
    *,
    quelle_url: str = RVG_ANLAGE1_URL,
    cache_pfad: Path | None = None,
    cache_stand: str = "",
) -> Anlage1Auszug:
    """Extrahiert den Text einer VV-Nummer inkl. Anmerkungen/Absaetzen bis zur naechsten Nummer."""
    nr_clean = (vv_nummer or "").strip()
    if not nr_clean:
        return Anlage1Auszug(
            nummer="",
            gefunden=False,
            text="",
            quelle_url=quelle_url,
            cache_pfad=cache_pfad,
            cache_stand=cache_stand,
            warnung="Keine gueltige VV-Gebuehrennummer vorhanden.",
        )

    parser = _erzeuge_anlage1_html_parser()
    parser.feed(html_text or "")
    lines = parser.get_lines()

    def _such_kandidaten(ziel: str) -> list[str]:
        kands = [ziel]
        m_basis = re.match(r"^(\d{4})", ziel)
        if m_basis and m_basis.group(1) != ziel:
            kands.append(m_basis.group(1))
        return kands

    kandidaten = _such_kandidaten(nr_clean)
    start_idx: int | None = None
    verwendete_nr = nr_clean
    warnung = ""

    for kand in kandidaten:
        pat_start = re.compile(rf"^(?:Nr\.?\s+)?{re.escape(kand)}(?:\b|\s|\||$)", re.IGNORECASE)
        for idx, line in enumerate(lines):
            if pat_start.match(line):
                start_idx = idx
                verwendete_nr = kand
                break
        if start_idx is not None:
            if kand != nr_clean:
                warnung = f"Exakte Unternummer '{nr_clean}' nicht als eigener Kopf gefunden; Auszug zeigt Block '{kand}'."
            break

    if start_idx is None:
        return Anlage1Auszug(
            nummer=nr_clean,
            gefunden=False,
            text="",
            quelle_url=quelle_url,
            cache_pfad=cache_pfad,
            cache_stand=cache_stand,
            warnung=f"Gebuehrennummer '{nr_clean}' wurde im lokalen Anlage-1-Cache nicht gefunden.",
        )

    basis_ziel = re.match(r"^(\d{4})", verwendete_nr)
    basis_nr = basis_ziel.group(1) if basis_ziel else verwendete_nr

    pat_naechste_nr = re.compile(r"^(?:Nr\.?\s+)?(\d{4})(?:\b|\s|\||$)")
    pat_abschnitt = re.compile(r"^(?:Vorbemerkung\s+\d|Teil\s+\d|Abschnitt\s+\d|Unterabschnitt\s+\d)\b")

    block: list[str] = [lines[start_idx]]
    for line in lines[start_idx + 1:]:
        m_next = pat_naechste_nr.match(line)
        if m_next and m_next.group(1) != basis_nr:
            break
        if pat_abschnitt.match(line):
            break
        block.append(line)

    return Anlage1Auszug(
        nummer=verwendete_nr,
        gefunden=True,
        text="\n".join(block).strip(),
        quelle_url=quelle_url,
        cache_pfad=cache_pfad,
        cache_stand=cache_stand,
        warnung=warnung,
    )


def lese_anlage1_auszug_aus_cache(
    cache_dir: Path,
    gebuehren_id: str,
    titel: str = "",
    *,
    url: str = RVG_ANLAGE1_URL,
) -> Anlage1Auszug:
    """Liest den Auszug ausschliesslich aus dem lokalen Cache (kein automatischer Netzabruf)."""
    nr = extrahiere_vv_nummer(gebuehren_id, titel)
    html_pfad, meta_pfad = ermittle_anlage1_cache_pfade(cache_dir)
    if not html_pfad.exists() or not html_pfad.is_file():
        return Anlage1Auszug(
            nummer=nr,
            gefunden=False,
            text="",
            quelle_url=url,
            cache_pfad=html_pfad,
            cache_stand="",
            warnung="Noch kein lokaler Cache vorhanden. Bitte 'Cache aktualisieren' anklicken.",
        )

    cache_stand = ""
    if meta_pfad.exists() and meta_pfad.is_file():
        try:
            meta = json.loads(meta_pfad.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                cache_stand = str(meta.get("abgerufen_am") or "").strip()
        except Exception:
            pass

    try:
        html_text = html_pfad.read_text(encoding="utf-8")
    except OSError as exc:
        return Anlage1Auszug(
            nummer=nr,
            gefunden=False,
            text="",
            quelle_url=url,
            cache_pfad=html_pfad,
            cache_stand=cache_stand,
            warnung=f"Lokaler Cache konnte nicht gelesen werden: {exc}",
        )

    return extrahiere_anlage1_abschnitt(
        html_text,
        nr,
        quelle_url=url,
        cache_pfad=html_pfad,
        cache_stand=cache_stand,
    )


def haenge_anlage1_block_an(
    bestehender_text: str,
    auszug: Anlage1Auszug,
    *,
    ersetzen: bool = False,
) -> tuple[str, bool]:
    """Haengt einen Anlage-1-Auszug idempotent als Block an gesetzestext an (oder ersetzt ihn).

    Rueckgabe: (neuer_text, wurde_geaendert)
    """
    stand = auszug.cache_stand or datetime.now().strftime("%d.%m.%Y")
    marker = f"--- Anlage 1 (gesetze-im-internet.de, Nr. {auszug.nummer}, Stand: {stand}) ---"
    neuer_block = f"{marker}\n{auszug.text.strip()}".strip()

    if ersetzen:
        return neuer_block, True

    alt = (bestehender_text or "").strip()
    if marker in alt:
        return alt, False
    if not alt:
        return neuer_block, True
    return f"{alt}\n\n{neuer_block}", True
