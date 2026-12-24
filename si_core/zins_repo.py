# -*- coding: utf-8 -*-
r"""
Gemeinsamer Kernbaustein fuer Basiszinssaetze und Zinsberechnung (si_core).
Verwaltet die netzweite basiszins.siu (CP1252) sowie die Berechnung nach
cX5-Vorlage (si_zinsrechnercx5.txt).
"""
from __future__ import annotations

import configparser
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from si_core.siu_io import SiuManager, read_ini_safe, write_ini_cp1252

OLE_EPOCH = date(1899, 12, 30)
BASISZINS_DATEINAME = "basiszins.siu"
BASISZINS_SEKTION = "Basiszinssaetze"
META_SEKTION = "Meta"

DEFAULT_BASISZINS_ENTRIES: list[tuple[date, Decimal, bool]] = [
    (date(2002, 1, 1), Decimal("2.57"), False),
    (date(2002, 7, 1), Decimal("2.47"), False),
    (date(2003, 1, 1), Decimal("1.97"), False),
    (date(2003, 7, 1), Decimal("1.22"), False),
    (date(2004, 1, 1), Decimal("1.14"), False),
    (date(2004, 7, 1), Decimal("1.13"), False),
    (date(2005, 1, 1), Decimal("1.21"), False),
    (date(2005, 7, 1), Decimal("1.17"), False),
    (date(2006, 1, 1), Decimal("1.37"), False),
    (date(2006, 7, 1), Decimal("1.95"), False),
    (date(2007, 1, 1), Decimal("2.70"), False),
    (date(2007, 7, 1), Decimal("3.19"), False),
    (date(2008, 1, 1), Decimal("3.32"), False),
    (date(2008, 7, 1), Decimal("3.19"), False),
    (date(2009, 1, 1), Decimal("1.62"), False),
    (date(2009, 7, 1), Decimal("0.12"), False),
    (date(2010, 1, 1), Decimal("0.12"), False),
    (date(2010, 7, 1), Decimal("0.12"), False),
    (date(2011, 1, 1), Decimal("0.12"), False),
    (date(2011, 7, 1), Decimal("0.37"), False),
    (date(2012, 1, 1), Decimal("0.12"), False),
    (date(2012, 7, 1), Decimal("0.12"), False),
    (date(2013, 1, 1), Decimal("-0.13"), False),
    (date(2013, 7, 1), Decimal("-0.38"), False),
    (date(2014, 1, 1), Decimal("-0.63"), False),
    (date(2014, 7, 1), Decimal("-0.73"), False),
    (date(2015, 1, 1), Decimal("-0.83"), False),
    (date(2015, 7, 1), Decimal("-0.83"), False),
    (date(2016, 1, 1), Decimal("-0.83"), False),
    (date(2016, 7, 1), Decimal("-0.83"), False),
    (date(2017, 1, 1), Decimal("-0.88"), False),
    (date(2017, 7, 1), Decimal("-0.88"), False),
    (date(2018, 1, 1), Decimal("-0.88"), False),
    (date(2018, 7, 1), Decimal("-0.88"), False),
    (date(2019, 1, 1), Decimal("-0.88"), False),
    (date(2019, 7, 1), Decimal("-0.88"), False),
    (date(2020, 1, 1), Decimal("-0.88"), False),
    (date(2020, 7, 1), Decimal("-0.88"), False),
    (date(2021, 1, 1), Decimal("-0.88"), False),
    (date(2021, 7, 1), Decimal("-0.88"), False),
    (date(2022, 1, 1), Decimal("-0.88"), False),
    (date(2022, 7, 1), Decimal("-0.37"), False),
    (date(2023, 1, 1), Decimal("1.62"), False),
    (date(2023, 7, 1), Decimal("3.12"), False),
    (date(2024, 1, 1), Decimal("3.62"), False),
    (date(2024, 7, 1), Decimal("3.37"), False),
    (date(2025, 1, 1), Decimal("2.27"), False),
    (date(2025, 7, 1), Decimal("1.27"), False),
    (date(2026, 1, 1), Decimal("1.27"), False),
    (date(2026, 7, 1), Decimal("1.27"), False),
]


@dataclass
class BasiszinssatzEintrag:
    ab_datum: date
    satz_prozent: Decimal
    vorlaeufig: bool = False


@dataclass
class ZinsBerechnungErgebnis:
    betrag: Decimal
    von_datum: date
    bis_datum: date
    zinstage: int
    zinsbetrag: Decimal
    gesamt: Decimal
    durchschnitt_tag: Decimal
    durchschnitt_jahr: Decimal
    durchschnitt_prozent: Decimal
    kuenftig_tag: Decimal
    kuenftig_jahr: Decimal
    aktueller_basiszins: Decimal
    verwendet_vorlaeufig: bool


def aktuellem_halbjahr_stichtag(stichtag: date | None = None) -> date:
    ref = stichtag or date.today()
    if ref.month >= 7:
        return date(ref.year, 7, 1)
    return date(ref.year, 1, 1)


def _expand_two_digit_year(yy: int) -> int:
    return 2000 + yy if yy <= 79 else 1900 + yy


def parse_de_datum(raw: str | date | datetime) -> date | None:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    txt = str(raw or "").strip()
    if not txt:
        return None

    # 6-stellig kompakt: ddmmyy (und optional 8-stellig ddmmyyyy)
    m_compact = re.fullmatch(r"(\d{2})(\d{2})(\d{2}|\d{4})", txt)
    if m_compact:
        d = int(m_compact.group(1))
        mo = int(m_compact.group(2))
        yr_raw = m_compact.group(3)
        y = int(yr_raw) if len(yr_raw) == 4 else _expand_two_digit_year(int(yr_raw))
        try:
            return date(y, mo, d)
        except ValueError:
            return None

    # Getrennt mit Punkt, Komma oder Schraegstrich: dd.mm.yy / dd,mm,yy / dd.mm.yyyy / dd,mm,yyyy
    m = re.fullmatch(r"(\d{1,2})[.,/](\d{1,2})[.,/](\d{2}|\d{4})", txt)
    if m:
        d = int(m.group(1))
        mo = int(m.group(2))
        yr_raw = m.group(3)
        y = int(yr_raw) if len(yr_raw) == 4 else _expand_two_digit_year(int(yr_raw))
        try:
            return date(y, mo, d)
        except ValueError:
            return None

    try:
        return date.fromisoformat(txt[:10])
    except ValueError:
        return None


def parse_de_decimal(raw: str | Decimal | int | float) -> Decimal | None:
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, float):
        return Decimal(str(raw))
    txt = str(raw or "").strip().replace("€", "").replace("%", "").strip()
    if not txt:
        return None
    if "," in txt and "." in txt:
        txt = txt.replace(".", "").replace(",", ".")
    elif "," in txt:
        txt = txt.replace(",", ".")
    try:
        return Decimal(txt)
    except InvalidOperation:
        return None


def format_de_betrag(val: Decimal) -> str:
    q = val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    neg = q < 0
    abs_q = abs(q)
    ganz, bruch = f"{abs_q:.2f}".split(".")
    teile: list[str] = []
    while len(ganz) > 3:
        teile.append(ganz[-3:])
        ganz = ganz[:-3]
    teile.append(ganz)
    sign = "-" if neg else ""
    return f"{sign}{'.'.join(reversed(teile))},{bruch}"


def format_de_prozent(val: Decimal) -> str:
    q = val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{q:.2f}".replace(".", ",")


def ermittle_basiszins_pfad(siu: SiuManager, netz_verzeichnis: Path | None = None) -> Path:
    basis = netz_verzeichnis if netz_verzeichnis is not None else siu.pfad_netz
    return Path(basis) / BASISZINS_DATEINAME


def _default_tabelle() -> list[BasiszinssatzEintrag]:
    return [
        BasiszinssatzEintrag(ab_datum=d, satz_prozent=s, vorlaeufig=v)
        for d, s, v in DEFAULT_BASISZINS_ENTRIES
    ]


def lade_basiszins_tabelle(
    siu: SiuManager,
    netz_verzeichnis: Path | None = None,
) -> tuple[list[BasiszinssatzEintrag], Path, bool]:
    pfad = ermittle_basiszins_pfad(siu, netz_verzeichnis)
    if not pfad.exists() or not pfad.is_file():
        return _default_tabelle(), pfad, False

    cp = read_ini_safe(pfad)
    eintraege_map: dict[date, BasiszinssatzEintrag] = {}
    for sec in cp.sections():
        if sec.lower() != BASISZINS_SEKTION.lower():
            continue
        for key, val in cp.items(sec):
            dt = parse_de_datum(key)
            if dt is None:
                continue
            raw_val = str(val or "").strip()
            vorl = False
            if "|" in raw_val:
                satz_part, flag_part = raw_val.split("|", 1)
                vorl = flag_part.strip().lower() in ("1", "true", "vorlaeufig", "ja")
            else:
                satz_part = raw_val
            satz = parse_de_decimal(satz_part)
            if satz is None:
                continue
            eintraege_map[dt] = BasiszinssatzEintrag(ab_datum=dt, satz_prozent=satz, vorlaeufig=vorl)

    if not eintraege_map:
        return _default_tabelle(), pfad, True

    sortiert = sorted(eintraege_map.values(), key=lambda e: e.ab_datum)
    return sortiert, pfad, True


def speichere_basiszins_netzweit(
    siu: SiuManager,
    eintraege: list[BasiszinssatzEintrag],
    netz_verzeichnis: Path | None = None,
) -> Path:
    pfad = ermittle_basiszins_pfad(siu, netz_verzeichnis)
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.add_section(META_SEKTION)
    cp.set(META_SEKTION, "Aktualisiert", datetime.now().strftime("%d.%m.%Y %H:%M:%S"))
    cp.set(META_SEKTION, "Quelle", "https://www.bundesbank.de/action/de/747716/bbksearch?query=basiszinssatz")

    cp.add_section(BASISZINS_SEKTION)
    dedup: dict[date, BasiszinssatzEintrag] = {}
    for e in eintraege:
        dedup[e.ab_datum] = e

    for dt in sorted(dedup.keys()):
        e = dedup[dt]
        key = dt.strftime("%d.%m.%Y")
        satz_txt = format_de_prozent(e.satz_prozent)
        val_txt = f"{satz_txt}|vorlaeufig" if e.vorlaeufig else satz_txt
        cp.set(BASISZINS_SEKTION, key, val_txt)

    write_ini_cp1252(pfad, cp)
    return pfad


def pruefe_aktuellen_basiszins_status(
    eintraege: list[BasiszinssatzEintrag],
    stichtag: date | None = None,
) -> tuple[bool, date, BasiszinssatzEintrag | None]:
    soll_stichtag = aktuellem_halbjahr_stichtag(stichtag)
    sortiert = sorted(eintraege, key=lambda e: e.ab_datum)
    vorhanden_aktuell = next((e for e in sortiert if e.ab_datum == soll_stichtag), None)
    letzter = sortiert[-1] if sortiert else None
    if vorhanden_aktuell is not None and not vorhanden_aktuell.vorlaeufig:
        return True, soll_stichtag, vorhanden_aktuell
    return False, soll_stichtag, vorhanden_aktuell or letzter


def _basiszins_fuer_datum(eintraege: list[BasiszinssatzEintrag], tag: date) -> Decimal:
    sortiert = sorted(eintraege, key=lambda e: e.ab_datum)
    aktiv = sortiert[0].satz_prozent if sortiert else Decimal("0.00")
    for e in sortiert:
        if e.ab_datum <= tag:
            aktiv = e.satz_prozent
        else:
            break
    return aktiv


def berechne_zinsen(
    *,
    betrag: Decimal,
    von_datum: date,
    bis_datum: date,
    zinssatz: Decimal,
    nach_basiszins: bool,
    tabelle: list[BasiszinssatzEintrag],
    stichtag_check: date | None = None,
) -> ZinsBerechnungErgebnis:
    if bis_datum < von_datum:
        bis_datum = von_datum

    zinstage = (bis_datum - von_datum).days
    zins_gesamt = Decimal("0.00")
    tage_gewichtet = Decimal("0")

    if zinstage > 0:
        cur = von_datum
        while cur < bis_datum:
            naechster_wechsel = date(cur.year, 7, 1) if cur.month < 7 else date(cur.year + 1, 1, 1)
            segment_ende = min(bis_datum, naechster_wechsel)
            seg_tage = (segment_ende - cur).days
            if seg_tage > 0:
                if nach_basiszins:
                    bz = _basiszins_fuer_datum(tabelle, cur)
                    eff_satz = bz + zinssatz
                else:
                    eff_satz = zinssatz
                seg_zins = (betrag * eff_satz * Decimal(seg_tage)) / Decimal("36500")
                zins_gesamt += seg_zins
                tage_gewichtet += eff_satz * Decimal(seg_tage)
            cur = segment_ende

    zins_gerundet = zins_gesamt.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    gesamt = (betrag + zins_gerundet).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if zinstage > 0:
        durchschnitt_tag = (zins_gesamt / Decimal(zinstage)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        durchschnitt_jahr = (durchschnitt_tag * Decimal("365")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        durchschnitt_prozent = (tage_gewichtet / Decimal(zinstage)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        durchschnitt_tag = Decimal("0.00")
        durchschnitt_jahr = Decimal("0.00")
        durchschnitt_prozent = zinssatz.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    aktueller_bz = _basiszins_fuer_datum(tabelle, bis_datum)
    eff_kuenftig = (aktueller_bz + zinssatz) if nach_basiszins else zinssatz
    kuenftig_jahr = (betrag * eff_kuenftig / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    kuenftig_tag = (kuenftig_jahr / Decimal("365")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    aktuell_ok, _, _ = pruefe_aktuellen_basiszins_status(tabelle, stichtag_check)

    return ZinsBerechnungErgebnis(
        betrag=betrag.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        von_datum=von_datum,
        bis_datum=bis_datum,
        zinstage=zinstage,
        zinsbetrag=zins_gerundet,
        gesamt=gesamt,
        durchschnitt_tag=durchschnitt_tag,
        durchschnitt_jahr=durchschnitt_jahr,
        durchschnitt_prozent=durchschnitt_prozent,
        kuenftig_tag=kuenftig_tag,
        kuenftig_jahr=kuenftig_jahr,
        aktueller_basiszins=aktueller_bz,
        verwendet_vorlaeufig=not aktuell_ok,
    )
