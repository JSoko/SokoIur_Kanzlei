# -*- coding: utf-8 -*-
"""Zentrale Service- und Fachlogikschicht für die Aktenverwaltung in Akte
(zusammen mit den Datenklassen BeteiligterEintrag, AktenDetail und DateiEintrag sowie Hilfsfunktionen).
Arbeitet direkt gegen Netzwerk-PostgreSQL oder Offline-PostgreSQL (inkl. OfflinePgJournal, ohne SQLite).
"""
# Datei: si/Akte/akte_service.py
from __future__ import annotations

import fnmatch
import os
import re
import shutil
import urllib.parse
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from si_core import (
    AdressRepository,
    AktenCloudZugang,
    AktenRepository,
    DbConfig,
    NotizenRepository,
    OfflinePgJournal,
    SiuManager,
    WiedervorlageEintrag,
    WiedervorlagenRepository,
    baue_offline_pg_db_config,
    cx_datum_zeit,
    datum_zu_wv_serial,
    detect_and_decode,
    get_ini_ci,
    get_int_flexible,
    ist_offline_pg_konfiguriert,
    lade_akten_cloud_zugang,
    offline_pg_schreiben_und_stagen,
    parse_verjaehrung_datum,
    pruefe_offline_pg_verfuegbar,
    read_ini_safe,
    resolve_active_pg_config,
    speichere_akten_cloud_zugang,
    spiegle_postgres_nach_offline_pg,
    synchronisiere_journal_nach_netz_pg,
    write_ini_cp1252,
    write_text_cp1252,
)
from si_core.akten_meta_abgleich import AktenMetadatenAbgleich
from si_core.cloud_io import aktualisiere_cloud_readme
from si_core.eml_import import (
    EmlImportIndex,
    GeparsteEml,
    bereinige_eml_dateiname,
    parse_eml_datei,
)

from si_core.docx_vorlagen import (
    DocxVorlageMeta,
    baue_variablen_kontext,
    bereinige_vorlagen_dateiname,
    ermittle_briefkopf_vorlagen,
    ermittle_briefkopf_verzeichnis,
    liste_briefkopf_vorlagen,
    ermittle_docx_vorlagen_verzeichnis,
    ermittle_kategorien_und_schlagwoerter,
    ermittle_standard_briefkopf,
    erzeuge_docx_aus_vorlage,
    erzeuge_docx_mit_briefkopf,
    lese_docx_vorlage_text,
    liste_docx_vorlagen,
    loese_vorlagen_vorgaben,
    pruefe_python_docx_verfuegbar,
    schreibe_docx_vorlage_inhalt,
    setze_standard_briefkopf,
    speichere_docx_vorlage_metadaten,
    formatierung_katalog_fuer_editor,
    variablen_katalog_fuer_editor,
)
from akte_config import AkteConfig, split_aktenzeichen


@dataclass
class BeteiligterEintrag:
    kategorie: str      # "Mandant" | "Gegner" | "Gerichte" | "Andere"
    slot: int           # 1..9
    adresse_id: int
    rolle: str = ""
    zeichen: str = ""
    fremdes_rubrum: str = ""
    anzeige: str = ""
    adresse_daten: dict[str, Any] = field(default_factory=dict)


@dataclass
class AktenDetail:
    id: int
    az: str
    rubrum: str = ""
    bemerkung1: str = ""
    bemerkung2: str = ""
    referat: str = ""
    sachbearbeiter: str = ""
    sachbearbeiter_kuerzel: str = ""
    anlage_dat: str = ""
    aenderung_dat: str = ""
    ablage_dat: str = ""
    ablage_nummer: str = ""
    abgelegt_historie: str = ""
    verjaehrt: str = ""
    form: str = ""      # "e" für E-Akte oder "" für Papierakte
    ist_abgelegt: bool = False
    beteiligte: dict[str, list[BeteiligterEintrag]] = field(default_factory=dict)


@dataclass
class DateiEintrag:
    name: str
    kurzname: str
    beschreibung: str
    endung: str
    pfad: Path
    ist_ordner: bool
    ist_ablage: bool
    ist_ablage_alt: bool
    mtime_ts: float
    datum_yymmdd: str
    groesse_kb: int


def bereinige_bea_dateiname(raw_name: str) -> str:
    umlaute = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"}
    txt = "".join(umlaute.get(c, c) for c in (raw_name or "").strip())
    txt = re.sub(r'[\\/\%$§"!*.\[\]\(\)\s\-]+', "_", txt)
    txt = re.sub(r"_+", "_", txt).strip("_")
    return txt or "Dokument"


def bilde_datei_bezeichnung(dateiname: str) -> str:
    stem = Path(dateiname).stem
    if "_" in stem:
        return stem.rsplit("_", 1)[0]
    return stem


def _wert_ci(mapping: dict[str, Any], *keys: str) -> str:
    if not mapping:
        return ""
    lower_map = {str(k).lower(): v for k, v in mapping.items()}
    for k in keys:
        val = lower_map.get(k.lower())
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    return ""


def _parse_int_id(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(round(val))
    s = str(val).strip().replace(",", ".")
    if not s:
        return 0
    try:
        return int(round(float(s)))
    except ValueError:
        digits = "".join(ch for ch in s if ch.isdigit())
        return int(digits) if digits else 0


def bilde_briefanrede(adr: dict[str, Any] | None) -> str:
    data = adr or {}
    briefanrede = _wert_ci(data, "Briefanrede", "brief_anrede", "anrede_brief")
    if briefanrede:
        return briefanrede

    anrede = _wert_ci(data, "Anrede", "anrede")
    name = _wert_ci(data, "Name", "name", "Nachname")
    anrede_low = anrede.lower()

    if anrede_low.startswith("herr"):
        return f"Sehr geehrter Herr {name}".strip()
    if anrede_low.startswith("frau"):
        return f"Sehr geehrte Frau {name}".strip()
    if anrede_low.startswith("eheleute"):
        return f"Sehr geehrte Eheleute {name}".strip()
    return "Sehr geehrte Damen und Herren"


_BEHOERDEN_KUERZEL: tuple[tuple[str, str], ...] = (
    ("Oberlandesgericht", "OLG"),
    ("Landgericht", "LG"),
    ("Amtsgericht", "AG"),
    ("Amtsanwaltschaft", "AA"),
    ("Staatsanwaltschaft", "StA"),
    ("Regierungspräsidium", "RP"),
    ("Verwaltungsgericht", "VG"),
    ("Landessozialgericht", "LSG"),
    ("Bundessozialgericht", "BSG"),
    ("Sozialgericht", "SG"),
    ("Landesarbeitsgericht", "LAG"),
    ("Bundesarbeitsgericht", "BAG"),
    ("Arbeitsgericht", "ArbG"),
)


def kuerze_behoerden_name(name: str) -> str:
    """Kürzt bekannte Gerichts- und Behördenbezeichnungen im Namen für die Baumanzeige."""
    txt = (name or "").strip()
    if not txt:
        return ""
    for lang, kurz in _BEHOERDEN_KUERZEL:
        txt = re.sub(rf"\b{re.escape(lang)}\b", kurz, txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s{2,}", " ", txt).strip()
    return txt


def formatiere_beteiligter_baum_text(beteiligter: BeteiligterEintrag | None) -> str:
    """Formatiert einen Beteiligten für den linken Aktenbaum:
    Zuerst Rolle (falls nicht leer), dann gekürzter Name, dann Aktenzeichen.
    Die Adressnummer wird im Baum nicht angezeigt.
    """
    if beteiligter is None:
        return ""
    rolle = (beteiligter.rolle or "").strip()
    adr = beteiligter.adresse_daten or {}
    name_raw = _wert_ci(adr, "Name", "name", "Nachname")
    vorname_raw = _wert_ci(adr, "Vorname", "vorname")
    name_gekuerzt = kuerze_behoerden_name(name_raw)
    if name_gekuerzt and vorname_raw:
        name_txt = f"{name_gekuerzt}, {vorname_raw}"
    else:
        name_txt = name_gekuerzt or vorname_raw

    az_txt = (beteiligter.zeichen or "").strip()

    if rolle and name_txt:
        basis = f"{rolle}: {name_txt}"
    else:
        basis = rolle or name_txt

    if az_txt:
        return f"{basis} ({az_txt})".strip() if basis else az_txt
    return basis or f"Slot {beteiligter.slot}"


def formatiere_beteiligter_hover_text(
    beteiligter: BeteiligterEintrag | None,
) -> str:
    """Erzeugt den Hover-Tooltip für einen Beteiligten im Aktenbaum:
    Rolle, Aktenzeichen und Name getrennt mit ' | ' (leere Einträge weggelassen).
    """
    if beteiligter is None:
        return ""
    adr = beteiligter.adresse_daten or {}
    rolle = (beteiligter.rolle or "").strip()
    zeichen = (beteiligter.zeichen or "").strip()
    name = _wert_ci(adr, "Name", "name", "Nachname")
    vorname = _wert_ci(adr, "Vorname", "vorname")
    if name and vorname:
        name_txt = f"{name}, {vorname}"
    else:
        name_txt = name or vorname
    if not name_txt and int(beteiligter.adresse_id or 0) > 0:
        name_txt = f"#{int(beteiligter.adresse_id)}"

    teile = [t for t in (rolle, zeichen, name_txt) if t]
    return " | ".join(teile)


class AkteService:
    KATEGORIEN = ("Mandant", "Gegner", "Gerichte", "Andere")

    def __init__(self, siu: SiuManager, cfg: AkteConfig, db_cfg: DbConfig) -> None:
        self.siu = siu
        self.cfg = cfg
        self.db_cfg = db_cfg

        _, eff_cfg = resolve_active_pg_config(siu, db_cfg)
        self.akten_repo = AktenRepository(
            siu=siu,
            cfg=eff_cfg,
            offline_modus=cfg.offline_modus,
            offline_netz_pfad=cfg.offline_netz_pfad,
        )
        self.adress_repo = AdressRepository(siu, eff_cfg)
        self.wv_repo = WiedervorlagenRepository(siu, eff_cfg, nur_postgres=True)
        self.notizen_repo = NotizenRepository(cfg.effektives_netz_verzeichnis)
        self.metadaten_abgleich = AktenMetadatenAbgleich(
            siu=siu,
            db_cfg=eff_cfg,
            netz_pfad=cfg.effektives_netz_verzeichnis,
        )

    def konfiguration_neu_anwenden(self, cfg: AkteConfig, db_cfg: DbConfig) -> None:
        self.cfg = cfg
        self.db_cfg = db_cfg
        _, eff_cfg = resolve_active_pg_config(self.siu, db_cfg)
        self.akten_repo = AktenRepository(
            siu=self.siu,
            cfg=eff_cfg,
            offline_modus=cfg.offline_modus,
            offline_netz_pfad=cfg.offline_netz_pfad,
        )
        self.adress_repo = AdressRepository(self.siu, eff_cfg)
        self.wv_repo = WiedervorlagenRepository(self.siu, eff_cfg, nur_postgres=True)
        self.notizen_repo = NotizenRepository(cfg.effektives_netz_verzeichnis)
        self.metadaten_abgleich = AktenMetadatenAbgleich(
            siu=self.siu,
            db_cfg=eff_cfg,
            netz_pfad=cfg.effektives_netz_verzeichnis,
        )

    def _aktiver_pg_modus_und_cfg(self) -> tuple[str, DbConfig]:
        modus, eff_cfg = resolve_active_pg_config(self.siu, self.db_cfg)
        self.cfg.offline_modus = (modus == "offline")
        self.akten_repo.offline_modus = self.cfg.offline_modus
        return modus, eff_cfg

    def offlinespiegel_aktualisieren(self) -> dict[str, Any]:
        """Spiegelt alle Tabellen aus Netzwerk-Postgres in die lokale Offline-Postgres-DB."""
        self.akten_repo.invalidiere_pg_status()
        pg_online = bool(self.akten_repo.ist_pg_erreichbar(max_alter_sek=0.0, timeout_sek=1.5))
        res: dict[str, Any] = {
            "pg_online": pg_online,
            "akten_aktualisiert": 0,
            "adressen_aktualisiert": 0,
            "wv_aktualisiert": 0,
            "fehler": [],
            "pg_counts": {},
            "mirror_counts": {},
            "tabellen": [],
            "meta": {},
        }
        if not pg_online:
            res["fehler"].append("Netzwerk-PostgreSQL ist nicht erreichbar.")
            return res

        off_ok, off_grund, off_cfg = pruefe_offline_pg_verfuegbar(self.siu, timeout_sek=1.5)
        if not off_ok:
            res["fehler"].append(off_grund)
            return res

        netz_cfg = DbConfig(
            backend="postgres",
            mdb_spiegel_aktiv=False,
            akten_mdb_spiegel_aktiv=False,
            pg_host=self.db_cfg.pg_host,
            pg_port=int(self.db_cfg.pg_port or 5432),
            pg_dbname=self.db_cfg.pg_dbname,
            pg_user=self.db_cfg.pg_user,
            pg_password=self.db_cfg.pg_password,
            pg_sslmode=self.db_cfg.pg_sslmode or "prefer",
        )

        try:
            bericht = spiegle_postgres_nach_offline_pg(
                netz_cfg,
                off_cfg,
                datenbank_anlegen_falls_fehlend=True,
            )
            for item in bericht.get("tabellen") or []:
                tbl = str(item.get("tabelle") or "").lower()
                cnt = int(item.get("zeilen") or 0)
                res["tabellen"].append(tbl)
                res["pg_counts"][tbl] = cnt
                res["mirror_counts"][tbl] = cnt
                if tbl == "akten":
                    res["akten_aktualisiert"] = cnt
                elif tbl == "adressen":
                    res["adressen_aktualisiert"] = cnt
                elif tbl == "wiedervorlagen":
                    res["wv_aktualisiert"] = cnt
        except Exception as exc:
            res["fehler"].append(str(exc))
        return res

    def offlinespiegel_neu_erstellen(self, starte_ffs: bool = False) -> dict[str, Any]:
        try:
            self.siu.set_offline_sync_ausstehend(False)
        except Exception:
            pass
        bericht = self.offlinespiegel_aktualisieren()
        bericht["neu_erstellt"] = True
        return bericht

    def _netz_cp(self):
        return read_ini_safe(self.cfg.effektives_netz_verzeichnis / "netz.siu")

    def _netz_schreiben(self, cp) -> None:
        if self.cfg.offline_modus:
            raise RuntimeError("Änderungen an netz.siu sind im Offlinemodus gesperrt.")
        write_ini_cp1252(self.cfg.effektives_netz_verzeichnis / "netz.siu", cp)

    @staticmethod
    def _sektion_fuer_bereich(bereich: str) -> str:
        if bereich == "Cloud":
            return "CloudBemerkung"
        if bereich == "Bea":
            return "BeaBemerkung"
        return "DateiBemerkung"

    @staticmethod
    def _aenderungdat_wert(dt: datetime | date | None = None) -> int:
        ref = dt or datetime.now()
        d = ref.date() if isinstance(ref, datetime) else ref
        return int((d - date(1899, 12, 30)).days)

    @classmethod
    def _normalisiere_datum_serial(cls, val: Any) -> Any:
        if isinstance(val, datetime):
            return cls._aenderungdat_wert(val)
        if isinstance(val, date):
            return cls._aenderungdat_wert(val)
        if isinstance(val, int) and not isinstance(val, bool):
            if val > 100_000_000:
                try:
                    return cls._aenderungdat_wert(datetime.fromtimestamp(val))
                except (ValueError, OSError):
                    return cls._aenderungdat_wert()
            return val
        return val

    @classmethod
    def _datum_oder_serial_zu_tageszahl(cls, val: Any) -> int | None:
        if val is None or isinstance(val, bool) or val == "":
            return None
        if isinstance(val, int):
            return cls._normalisiere_datum_serial(val)
        if isinstance(val, (datetime, date)):
            return cls._aenderungdat_wert(val)
        s = str(val).strip()
        if not s:
            return None
        if s.lstrip("-").isdigit():
            try:
                return cls._normalisiere_datum_serial(int(s))
            except ValueError:
                return None
        for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                dt_parsed = datetime.strptime(s, fmt)
                return cls._aenderungdat_wert(dt_parsed)
            except ValueError:
                continue
        return None

    def _speichere_akte_pg_kompatibel(self, payload: dict[str, Any], is_new: bool = False) -> None:
        daten = dict(payload)
        for feld in ("aenderungdat", "ablagedat", "anlagedat"):
            if feld in daten and daten[feld] is not None:
                daten[feld] = self._normalisiere_datum_serial(daten[feld])

        if "verjaehrt" in daten and daten["verjaehrt"] is not None:
            verj_raw = daten["verjaehrt"]
            if isinstance(verj_raw, str) and verj_raw.strip():
                try:
                    self.akten_repo.speichere_akte(daten, is_new=is_new)
                    return
                except Exception as exc:
                    msg = str(exc).lower()
                    if "bigint" in msg and (verj_raw.strip().lower() in msg or "verjaehrt" in msg):
                        verj_num = self._datum_oder_serial_zu_tageszahl(verj_raw)
                        if verj_num is not None:
                            daten["verjaehrt"] = verj_num
                            try:
                                self.akten_repo.speichere_akte(daten, is_new=is_new)
                                return
                            except Exception:
                                pass
                        daten.pop("verjaehrt", None)
                        self.akten_repo.speichere_akte(daten, is_new=is_new)
                        return
                    raise

        try:
            self.akten_repo.speichere_akte(daten, is_new=is_new)
        except Exception as exc:
            msg = str(exc).lower()
            if "bigint" in msg and ("aenderungdat" in msg or "ablagedat" in msg or "anlagedat" in msg):
                for feld in ("aenderungdat", "ablagedat", "anlagedat"):
                    if feld in daten and daten[feld] is not None:
                        daten[feld] = self._aenderungdat_wert()
                try:
                    self.akten_repo.speichere_akte(daten, is_new=is_new)
                except Exception:
                    for feld in ("aenderungdat", "ablagedat", "anlagedat"):
                        if feld in msg:
                            daten.pop(feld, None)
                    self.akten_repo.speichere_akte(daten, is_new=is_new)
            else:
                raise

    @staticmethod
    def _hole_datum_feld(row_low: dict[str, Any], *kandidaten: str) -> Any:
        for col in kandidaten:
            if col in row_low:
                val = row_low.get(col)
                if val is not None and str(val).strip() != "":
                    return val
        return None

    @staticmethod
    def _extrahiere_jahr(val: Any) -> str:
        if val is None or val == "" or val == 0 or isinstance(val, bool):
            return ""
        if isinstance(val, datetime):
            return str(val.year) if 1900 <= val.year <= 2100 else ""
        if isinstance(val, date):
            return str(val.year) if 1900 <= val.year <= 2100 else ""

        if isinstance(val, (int, float, Decimal)):
            try:
                num = int(round(float(val)))
            except (ValueError, OverflowError):
                return ""
            if num == 0:
                return ""
            if 1900 <= num <= 2100:
                return str(num)
            if abs(num) > 100_000_000:
                try:
                    yr = datetime.fromtimestamp(num).year
                    return str(yr) if 1900 <= yr <= 2100 else ""
                except (ValueError, OSError):
                    return ""
            if 1 <= num <= 400000:
                try:
                    yr = (date(1899, 12, 30) + timedelta(days=num)).year
                    return str(yr) if 1900 <= yr <= 2100 else ""
                except OverflowError:
                    return ""
            return ""

        s = str(val).strip()
        if not s or s in ("0", "None", "null", "NaT", "nan"):
            return ""

        if s.lstrip("-").isdigit():
            try:
                num = int(s)
                if num == 0:
                    return ""
                if 1900 <= num <= 2100:
                    return str(num)
                if abs(num) > 100_000_000:
                    yr = datetime.fromtimestamp(num).year
                    return str(yr) if 1900 <= yr <= 2100 else ""
                if 1 <= num <= 400000:
                    yr = (date(1899, 12, 30) + timedelta(days=num)).year
                    return str(yr) if 1900 <= yr <= 2100 else ""
            except (ValueError, OSError, OverflowError):
                pass
            return ""

        datum_teil = s.split(" ", 1)[0].split("T", 1)[0].strip()
        for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%Y.%m.%d"):
            try:
                dt = datetime.strptime(datum_teil, fmt)
                jahr = dt.year
                if jahr < 100:
                    jahr = 2000 + jahr if jahr < 70 else 1900 + jahr
                if 1900 <= jahr <= 2100:
                    return str(jahr)
            except ValueError:
                continue

        m_dmy = re.search(r"\b\d{1,2}[./-]\d{1,2}[./-](\d{2}|\d{4})\b", datum_teil)
        if m_dmy:
            raw_y = m_dmy.group(1)
            jahr = int(raw_y)
            if len(raw_y) == 2:
                jahr = 2000 + jahr if jahr < 70 else 1900 + jahr
            if 1900 <= jahr <= 2100:
                return str(jahr)

        m_ymd = re.search(r"\b(19\d{2}|20\d{2})[./-]\d{1,2}[./-]\d{1,2}\b", datum_teil)
        if m_ymd:
            return m_ymd.group(1)
        return ""

    @staticmethod
    def _parse_betrag_eur(raw_val: Any) -> float:
        if raw_val is None or isinstance(raw_val, bool):
            return 0.0
        if isinstance(raw_val, Decimal):
            return float(raw_val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        if isinstance(raw_val, (int, float)):
            return float(Decimal(str(raw_val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        txt = str(raw_val).strip().replace("€", "").replace("EUR", "").strip()
        if not txt:
            return 0.0
        if "," in txt and "." in txt:
            txt = txt.replace(".", "").replace(",", ".")
        elif "," in txt:
            txt = txt.replace(",", ".")
        try:
            return float(Decimal(txt).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        except Exception:
            return 0.0

    @staticmethod
    def _parse_nettoerloes_decimal(raw_val: Any) -> Decimal:
        if raw_val is None or isinstance(raw_val, bool):
            return Decimal("0.00")
        if isinstance(raw_val, Decimal):
            return raw_val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if isinstance(raw_val, (int, float)):
            return Decimal(str(raw_val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        txt = str(raw_val).strip().replace("€", "").replace("EUR", "").strip()
        if not txt:
            return Decimal("0.00")
        if "," in txt and "." in txt:
            txt = txt.replace(".", "").replace(",", ".")
        elif "," in txt:
            txt = txt.replace(",", ".")
        try:
            return Decimal(txt).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        except Exception:
            return Decimal("0.00")

    @classmethod
    def _hole_nettoerloes_aus_row(cls, row_low: dict[str, Any]) -> Decimal:
        for k in ("nettoerloes", "nettoerlös", "netto_erloes", "netto"):
            if k in row_low and row_low.get(k) is not None and str(row_low.get(k)).strip() != "":
                return cls._parse_nettoerloes_decimal(row_low.get(k))
        for k, v in row_low.items():
            if "netto" in k and v is not None and str(v).strip() != "":
                return cls._parse_nettoerloes_decimal(v)
        return Decimal("0.00")

    @staticmethod
    def _nr_gleich(raw_a: Any, raw_b: str) -> bool:
        sa = str(raw_a or "").strip()
        sb = str(raw_b or "").strip()
        if not sa or not sb:
            return False
        if sa.isdigit() and sb.isdigit():
            return int(sa) == int(sb)
        return sa.lower() == sb.lower()

    def _alle_akten_mit_datum_aus_db(self) -> list[dict[str, Any]]:
        rows_by_az: dict[str, dict[str, Any]] = {}

        def _verarbeite_zeilen(raw_rows: list[dict[str, Any]]) -> None:
            for r in raw_rows:
                low = {str(k).lower(): v for k, v in (r or {}).items()}
                az = str(low.get("az") or low.get("aktenzeichen") or "").strip()
                if not az:
                    continue
                anl = self._hole_datum_feld(low, "anlagedat", "anlage_dat", "anlagedatum", "anlage_datum", "anlage")
                abl = self._hole_datum_feld(low, "ablagedat", "ablage_dat", "ablagedatum", "ablage_datum", "ablage")
                netto_dec = self._hole_nettoerloes_aus_row(low)
                key = az.lower()

                if key not in rows_by_az:
                    rows_by_az[key] = {
                        "az": az,
                        "anlagedat": anl,
                        "ablagedat": abl,
                        "referat": str(low.get("referat") or "").strip(),
                        "sachbearbeiter": str(low.get("sachbearbeiter") or "").strip(),
                        "rubrum": str(low.get("rubrum") or "").strip(),
                        "ablagenummer": str(low.get("ablagenummer") or "").strip(),
                        "nettoerloes": netto_dec,
                    }
                else:
                    if not self._extrahiere_jahr(rows_by_az[key].get("anlagedat")) and self._extrahiere_jahr(anl):
                        rows_by_az[key]["anlagedat"] = anl
                    if not self._extrahiere_jahr(rows_by_az[key].get("ablagedat")) and self._extrahiere_jahr(abl):
                        rows_by_az[key]["ablagedat"] = abl
                    if rows_by_az[key].get("nettoerloes", Decimal("0.00")) == Decimal("0.00") and netto_dec != Decimal("0.00"):
                        rows_by_az[key]["nettoerloes"] = netto_dec

        _, repo_rows = self.akten_repo.lade_alle_aus_pg_oder_cache(nur_cache=False)
        if repo_rows:
            _verarbeite_zeilen(repo_rows)
            return list(rows_by_az.values())

        if self.db_cfg.backend == "postgres" and self.akten_repo.ist_pg_erreichbar(max_alter_sek=5.0, timeout_sek=0.4):
            for sql in (
                "SELECT * FROM public.akten;",
                'SELECT * FROM public."Akten";',
            ):
                try:
                    with self.akten_repo._connect_pg(timeout_sek=1) as conn:
                        with conn.cursor() as cur:
                            cur.execute(sql)
                            cols = [str(c[0]).lower() for c in (cur.description or [])]
                            _verarbeite_zeilen([dict(zip(cols, row)) for row in cur.fetchall()])
                    if rows_by_az:
                        break
                except Exception:
                    continue

        if not rows_by_az:
            for d in self.akten_suchen(kriterium="alle", wert="", status_filter="alle"):
                _verarbeite_zeilen([d])

        return list(rows_by_az.values())

    def auswertung_nettoerloes_nach_ablagejahr(self) -> dict[str, Any]:
        alle = self._alle_akten_mit_datum_aus_db()
        ges_netto = Decimal("0.00")
        ges_akten = 0
        pro_jahr: dict[int, dict[str, Any]] = {}

        for row in alle:
            abl_jahr_s = self._extrahiere_jahr(row.get("ablagedat"))
            if not abl_jahr_s or not abl_jahr_s.isdigit():
                continue
            jahr = int(abl_jahr_s)
            netto = self._parse_nettoerloes_decimal(row.get("nettoerloes"))
            ges_netto += netto
            ges_akten += 1
            if jahr not in pro_jahr:
                pro_jahr[jahr] = {"jahr": jahr, "akten": 0, "netto": Decimal("0.00")}
            pro_jahr[jahr]["akten"] += 1
            pro_jahr[jahr]["netto"] += netto

        jahre_zeilen: list[dict[str, Any]] = []
        for jahr in sorted(pro_jahr.keys(), reverse=True):
            item = pro_jahr[jahr]
            anz = int(item["akten"])
            netto_j = Decimal(item["netto"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            pro_akte = (netto_j / Decimal(anz)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if anz > 0 else Decimal("0.00")
            jahre_zeilen.append(
                {
                    "jahr": jahr,
                    "akten": anz,
                    "netto": netto_j,
                    "pro_akte": pro_akte,
                }
            )

        ges_netto_r = ges_netto.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        ges_pro_akte = (ges_netto_r / Decimal(ges_akten)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if ges_akten > 0 else Decimal("0.00")
        return {
            "gesamt_akten": ges_akten,
            "gesamt_netto": ges_netto_r,
            "gesamt_pro_akte": ges_pro_akte,
            "jahre": jahre_zeilen,
        }

    def auswertung_nettoerloes_nach_anlagejahr(self) -> dict[str, Any]:
        alle = self._alle_akten_mit_datum_aus_db()
        ges_netto = Decimal("0.00")
        ges_akten = 0
        pro_jahr: dict[int, dict[str, Any]] = {}

        for row in alle:
            anl_jahr_s = self._extrahiere_jahr(row.get("anlagedat"))
            if not anl_jahr_s or not anl_jahr_s.isdigit():
                continue
            jahr = int(anl_jahr_s)
            netto = self._parse_nettoerloes_decimal(row.get("nettoerloes"))
            ges_netto += netto
            ges_akten += 1
            if jahr not in pro_jahr:
                pro_jahr[jahr] = {"jahr": jahr, "akten": 0, "netto": Decimal("0.00")}
            pro_jahr[jahr]["akten"] += 1
            pro_jahr[jahr]["netto"] += netto

        jahre_zeilen: list[dict[str, Any]] = []
        for jahr in sorted(pro_jahr.keys(), reverse=True):
            item = pro_jahr[jahr]
            anz = int(item["akten"])
            netto_j = Decimal(item["netto"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            pro_akte = (netto_j / Decimal(anz)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if anz > 0 else Decimal("0.00")
            jahre_zeilen.append(
                {
                    "jahr": jahr,
                    "akten": anz,
                    "netto": netto_j,
                    "pro_akte": pro_akte,
                }
            )

        ges_netto_r = ges_netto.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        ges_pro_akte = (ges_netto_r / Decimal(ges_akten)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if ges_akten > 0 else Decimal("0.00")
        return {
            "gesamt_akten": ges_akten,
            "gesamt_netto": ges_netto_r,
            "gesamt_pro_akte": ges_pro_akte,
            "jahre": jahre_zeilen,
        }

    def auswertung_akten_uebersicht(
        self,
        sachgebiet: str = "",
        sachbearbeiter: str = "",
    ) -> dict[str, Any]:
        alle = self._alle_akten_mit_datum_aus_db()
        sg_filter = (sachgebiet or "").strip()
        sb_filter = (sachbearbeiter or "").strip()

        sachgebiete_set: set[str] = set()
        sachbearbeiter_set: set[str] = set()
        for r in alle:
            sg_val = str(r.get("referat") or "").strip()
            sb_val = str(r.get("sachbearbeiter") or "").strip()
            if sg_val:
                sachgebiete_set.add(sg_val)
            if sb_val:
                sachbearbeiter_set.add(sb_val)

        gefiltert: list[dict[str, Any]] = []
        for r in alle:
            sg_val = str(r.get("referat") or "").strip()
            sb_val = str(r.get("sachbearbeiter") or "").strip()
            if sg_filter and sg_filter != "Alle" and sg_val != sg_filter:
                continue
            if sb_filter and sb_filter != "Alle" and sb_val != sb_filter:
                continue
            gefiltert.append(r)

        ges_alle = 0
        ges_aktiv = 0
        ges_abgelegt = 0
        ges_angelegt = 0
        pro_jahr: dict[int, dict[str, int]] = {}

        def _ensure_jahr(yr: int) -> dict[str, int]:
            if yr not in pro_jahr:
                pro_jahr[yr] = {"jahr": yr, "alle": 0, "aktiv": 0, "abgelegt": 0, "angelegt": 0}
            return pro_jahr[yr]

        for r in gefiltert:
            abl_s = self._extrahiere_jahr(r.get("ablagedat"))
            ist_abl = bool(abl_s)
            ges_alle += 1
            if ist_abl:
                ges_abgelegt += 1
            else:
                ges_aktiv += 1

            anl_s = self._extrahiere_jahr(r.get("anlagedat"))
            if anl_s and anl_s.isdigit():
                yr_anl = int(anl_s)
                eintrag_anl = _ensure_jahr(yr_anl)
                eintrag_anl["alle"] += 1
                eintrag_anl["angelegt"] += 1
                ges_angelegt += 1
                if ist_abl:
                    eintrag_anl["abgelegt"] += 1
                else:
                    eintrag_anl["aktiv"] += 1

            if abl_s and abl_s.isdigit():
                _ensure_jahr(int(abl_s))

        aktuelles_jahr = datetime.now().year
        jahre_sortiert = sorted(pro_jahr.keys(), reverse=True)
        if aktuelles_jahr in jahre_sortiert:
            jahre_sortiert.remove(aktuelles_jahr)
            jahre_sortiert.insert(0, aktuelles_jahr)

        return {
            "gesamt_alle": ges_alle,
            "gesamt_aktiv": ges_aktiv,
            "gesamt_abgelegt": ges_abgelegt,
            "gesamt_angelegt": ges_angelegt,
            "jahre": [pro_jahr[y] for y in jahre_sortiert],
            "sachgebiete": sorted(sachgebiete_set, key=str.lower),
            "sachbearbeiter": sorted(sachbearbeiter_set, key=str.lower),
        }

    def _lade_akten_row_robust(self, az_clean: str) -> dict[str, Any] | None:
        row = self.akten_repo.lade_akte_nach_az(az_clean)
        if row is not None:
            return {str(k).lower(): v for k, v in row.items()}

        jahr, nr = split_aktenzeichen(az_clean)
        if jahr and nr and nr.isdigit():
            for pad_len in (4, 5, 3):
                alt_az = f"{jahr}/{nr.zfill(pad_len)}"
                if alt_az != az_clean:
                    alt_row = self.akten_repo.lade_akte_nach_az(alt_az)
                    if alt_row is not None:
                        return {str(k).lower(): v for k, v in alt_row.items()}
        return None

    def _lade_adressen_lookup(self) -> dict[int, dict[str, Any]]:
        adressen_map: dict[int, dict[str, Any]] = {}
        if self.adress_repo is not None and self.akten_repo.ist_pg_erreichbar(max_alter_sek=5.0, timeout_sek=0.4):
            try:
                alle_adr = self.adress_repo.lade_alle(order_by="ID")
                for adr in alle_adr:
                    aid = _parse_int_id(_wert_ci(adr, "ID", "id"))
                    if aid > 0:
                        adressen_map[aid] = adr
                return adressen_map
            except Exception:
                self.akten_repo.invalidiere_pg_status()
        return adressen_map

    @staticmethod
    def _slot_adresse_id(row_low: dict[str, Any], kategorie: str, slot: int) -> int:
        k_low = kategorie.lower()
        kandidaten = [f"{k_low}{slot}"]
        if k_low == "gerichte":
            kandidaten.append(f"gericht{slot}")
        elif k_low == "andere":
            kandidaten.append(f"sonstige{slot}")
        for col in kandidaten:
            if col in row_low:
                aid = _parse_int_id(row_low.get(col))
                if aid > 0:
                    return aid
        return 0

    def akte_laden(self, az: str) -> AktenDetail | None:
        az_clean = (az or "").strip()
        if not az_clean:
            return None

        row = self._lade_akten_row_robust(az_clean)
        if row is None:
            return None

        eff_az = str(row.get("az") or az_clean).strip()
        rf_data = self.metadaten_abgleich.lade_rollen_und_form(eff_az)
        form_val = str(rf_data.get("form") or "").strip()
        rf_verjaehrt = str(rf_data.get("verjaehrt") or "").strip()
        rf_bet_map: dict[tuple[str, int], dict[str, str]] = rf_data.get("beteiligte") or {}

        ablage_str = self._formatiere_db_datum(row.get("ablagedat"))
        ist_abgelegt = bool(ablage_str)
        historie = self.metadaten_abgleich.lade_ablage_historie(eff_az)
        adressen_map = self._lade_adressen_lookup()

        beteiligte: dict[str, list[BeteiligterEintrag]] = {k: [] for k in self.KATEGORIEN}
        for kat in self.KATEGORIEN:
            for slot in range(1, 10):
                adr_id = self._slot_adresse_id(row, kat, slot)
                b_meta = rf_bet_map.get((kat.lower(), slot), {})
                rolle = str(b_meta.get("rolle") or "").strip()
                zeichen = str(b_meta.get("zeichen") or "").strip()
                fremdes_rubrum = str(b_meta.get("fremdes_rubrum") or "").strip()

                if adr_id <= 0:
                    continue

                adr_dict = adressen_map.get(adr_id, {})
                if adr_dict:
                    name = _wert_ci(adr_dict, "Name")
                    vorname = _wert_ci(adr_dict, "Vorname")
                    anzeige = f"{slot}: {rolle} {name}, {vorname} {zeichen} #{adr_id}".replace("  ", " ").strip()
                else:
                    teile = [f"{slot}:", rolle, f"#{adr_id}", zeichen]
                    anzeige = " ".join(t for t in teile if t).strip()

                beteiligte[kat].append(
                    BeteiligterEintrag(
                        kategorie=kat,
                        slot=slot,
                        adresse_id=adr_id,
                        rolle=rolle,
                        zeichen=zeichen,
                        fremdes_rubrum=fremdes_rubrum,
                        anzeige=anzeige,
                        adresse_daten=adr_dict,
                    )
                )

        db_verjaehrt = self._formatiere_db_datum(row.get("verjaehrt"))
        return AktenDetail(
            id=_parse_int_id(row.get("id")),
            az=eff_az,
            rubrum=str(row.get("rubrum") or "").strip(),
            bemerkung1=str(row.get("bemerkung1") or "").strip(),
            bemerkung2=str(row.get("bemerkung2") or "").strip(),
            referat=str(row.get("referat") or "").strip(),
            sachbearbeiter=str(row.get("sachbearbeiter") or "").strip(),
            sachbearbeiter_kuerzel=str(row.get("sachbearbeiterkuerzel") or "").strip(),
            anlage_dat=self._formatiere_db_datum(row.get("anlagedat")),
            aenderung_dat=self._formatiere_db_datum(row.get("aenderungdat")),
            ablage_dat=ablage_str,
            ablage_nummer=str(row.get("ablagenummer") or "").strip(),
            abgelegt_historie=historie,
            verjaehrt=rf_verjaehrt or db_verjaehrt,
            form=form_val,
            ist_abgelegt=ist_abgelegt,
            beteiligte=beteiligte,
        )

    @classmethod
    def _formatiere_db_datum(cls, val: Any) -> str:
        if val is None or isinstance(val, bool) or val == "" or val == 0:
            return ""
        if isinstance(val, datetime):
            return val.strftime("%d.%m.%Y")
        if isinstance(val, date):
            return val.strftime("%d.%m.%Y")
        if isinstance(val, int):
            if abs(val) > 100_000_000:
                try:
                    return datetime.fromtimestamp(val).strftime("%d.%m.%Y")
                except (ValueError, OSError):
                    return ""
            if -400000 <= val <= 400000:
                try:
                    return (date(1899, 12, 30) + timedelta(days=val)).strftime("%d.%m.%Y")
                except OverflowError:
                    return ""
            return str(val)
        s = str(val).strip()
        if not s or s in ("0", "None", "null"):
            return ""
        if s.lstrip("-").isdigit():
            try:
                num = int(s)
                if abs(num) > 100_000_000:
                    return datetime.fromtimestamp(num).strftime("%d.%m.%Y")
                if -400000 <= num <= 400000:
                    return (date(1899, 12, 30) + timedelta(days=num)).strftime("%d.%m.%Y")
            except (ValueError, OSError, OverflowError):
                pass
        return s

    def akten_suchen(
        self,
        kriterium: str = "alle",
        wert: str = "",
        adresse_id: int = 0,
        status_filter: str = "alle",
    ) -> list[dict[str, Any]]:
        krit = (kriterium or "alle").strip().lower()
        st = (status_filter or "alle").strip().lower()
        such_wert = (wert or "").strip().lower()
        rows: list[dict[str, Any]] = []

        if self.db_cfg.backend == "postgres" and self.akten_repo.ist_pg_erreichbar(max_alter_sek=5.0, timeout_sek=0.4):
            try:
                with self.akten_repo._connect_pg(timeout_sek=1) as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT * FROM public.akten ORDER BY az ASC;")
                        cols = [str(c[0]).lower() for c in (cur.description or [])]
                        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            except Exception:
                self.akten_repo.invalidiere_pg_status()
                rows = []

        treffer: list[dict[str, Any]] = []
        for d in rows:
            anl_raw = self._hole_datum_feld(d, "anlagedat", "anlage_dat", "anlagedatum", "anlage_datum", "anlage")
            abl_raw = self._hole_datum_feld(d, "ablagedat", "ablage_dat", "ablagedatum", "ablage_datum", "ablage")
            is_abl = bool(self._extrahiere_jahr(abl_raw))
            if st == "aktive" and is_abl:
                continue
            if st == "abgelegte" and not is_abl:
                continue

            if krit == "rubrum":
                if such_wert and such_wert not in str(d.get("rubrum") or "").lower():
                    continue
            elif krit == "bemerkung":
                b_all = f"{d.get('bemerkung1') or ''} {d.get('bemerkung2') or ''}".lower()
                if such_wert and such_wert not in b_all:
                    continue
            elif krit == "az":
                if such_wert and such_wert not in str(d.get("az") or "").lower():
                    continue
            elif krit == "referat":
                if wert and wert.strip() != str(d.get("referat") or "").strip():
                    continue
            elif krit == "sachbearbeiter":
                if wert and wert.strip() != str(d.get("sachbearbeiter") or "").strip():
                    continue
            elif krit == "ablagenummer":
                if such_wert and such_wert not in str(d.get("ablagenummer") or "").lower():
                    continue
            elif krit == "anlagejahr" and (wert or "").strip().isdigit():
                if self._extrahiere_jahr(anl_raw) != (wert or "").strip():
                    continue
            elif krit == "ablagejahr" and (wert or "").strip().isdigit():
                if self._extrahiere_jahr(abl_raw) != (wert or "").strip():
                    continue
            elif krit in ("adresse", "mandant", "gegner", "andere", "gerichte") and adresse_id > 0:
                prefixe = ("mandant", "gegner", "andere", "gerichte") if krit == "adresse" else (krit,)
                gefunden = any(
                    _parse_int_id(d.get(f"{p}{i}")) == int(adresse_id)
                    for p in prefixe
                    for i in range(1, 10)
                )
                if not gefunden:
                    continue

            treffer.append(
                {
                    "az": str(d.get("az") or "").strip(),
                    "rubrum": str(d.get("rubrum") or "").strip(),
                    "referat": str(d.get("referat") or "").strip(),
                    "sachbearbeiter": str(d.get("sachbearbeiter") or "").strip(),
                    "anlagedat": anl_raw,
                    "ablagedat": abl_raw,
                    "ablagenummer": str(d.get("ablagenummer") or "").strip(),
                    "nettoerloes": self._hole_nettoerloes_aus_row(d),
                }
            )
        return treffer

    def suche_nach_rechnungsnummer(self, rechnungs_nr: str) -> str:
        nr = (rechnungs_nr or "").strip()
        if not nr:
            return ""
        rech_siu = self.cfg.effektives_netz_verzeichnis / "Fibu" / "rechnungsnummern.siu"
        if not rech_siu.exists():
            return ""
        cp = read_ini_safe(rech_siu)
        return get_ini_ci(cp, nr, "Az", "").strip()

    def liste_sachbearbeiter(self) -> list[str]:
        raw = get_ini_ci(self._netz_cp(), "Sachbearbeiter", "Namen", "Mustermann")
        return [s.strip() for s in raw.split(";") if s.strip()]

    def liste_referate(self) -> list[str]:
        raw = get_ini_ci(self._netz_cp(), "Referate", "Namen", "Strafrecht")
        return [r.strip() for r in raw.split(";") if r.strip()]

    def vorschlag_neue_akte(self) -> dict[str, Any]:
        cp = self._netz_cp()
        vorzeichen = get_ini_ci(cp, "Aktenzeichen", "Vorzeichen", datetime.now().strftime("%y"))
        nummer = get_int_flexible(cp, "Aktenzeichen", "Nummer", 0)
        sprung = get_int_flexible(cp, "Aktenzeichen", "Sprung", 1)
        letzte_anlage = get_ini_ci(cp, "Aktenzeichen", "Aktenzeichen", "---")
        verj_jahr = (datetime.now().year + 3) % 100
        return {
            "vorzeichen": vorzeichen,
            "nummer": nummer + sprung,
            "letzte_anlage": letzte_anlage,
            "sachbearbeiter": self.liste_sachbearbeiter(),
            "referate": self.liste_referate(),
            "verjaehrt": f"31.12.{verj_jahr:02d}",
        }

    def _stage_akte_offline(self, payload: dict[str, Any], is_new: bool = False) -> dict[str, Any]:
        rec = {str(k).lower(): v for k, v in (payload or {}).items()}
        az_clean = (rec.get("az") or "").strip()
        if not az_clean:
            raise ValueError("Aktenzeichen (AZ) darf nicht leer sein.")
        rec["az"] = az_clean
        rec["stand"] = cx_datum_zeit()
        offline_pg_schreiben_und_stagen(
            self.siu,
            tabelle="akten",
            pk_spalte="az",
            pk_wert=az_clean,
            operation="INSERT" if is_new else "UPDATE",
            payload=rec,
        )
        try:
            self.siu.set_offline_sync_ausstehend(True)
        except Exception:
            pass
        return rec

    def sync_pending_offline_changes(self) -> dict[str, int]:
        """Synchronisiert gepufferte Offline-Änderungen aus dem OfflinePgJournal nach Netzwerk-PostgreSQL."""
        summary = {"akten": 0, "wiedervorlagen": 0, "metadaten": 0, "gesamt": 0}
        jnl = OfflinePgJournal(self.siu)
        off_cfg = baue_offline_pg_db_config(self.siu, mdb_spiegel_aktiv=False) if ist_offline_pg_konfiguriert(self.siu) else None
        res = synchronisiere_journal_nach_netz_pg(
            self.db_cfg,
            journal=jnl,
            offline_cfg=off_cfg,
        )
        summary["gesamt"] = int(res.angewendet)
        if res.verbleibend_offen == 0:
            try:
                self.siu.set_offline_sync_ausstehend(False)
            except Exception:
                pass
        return summary

    def neue_akte_anlegen(
        self,
        vorzeichen: str,
        nummer: int,
        rubrum: str,
        sachbearbeiter: str,
        referat: str,
        verjaehrt: str,
        ist_e_akte: bool = False,
        ausser_der_reihe: bool = False,
    ) -> str:
        if self.cfg.offline_modus:
            raise RuntimeError("Neue Akten können im Offlinemodus nicht angelegt werden.")

        vz = vorzeichen.strip()
        if not vz or int(nummer) <= 0:
            raise ValueError("Bitte gültiges Vorzeichen und positive Aktennummer angeben.")

        neu_az = f"{vz}/{int(nummer)}"
        if self.akten_repo.lade_akte_nach_az(neu_az) is not None:
            raise FileExistsError(f"Die Akte {neu_az} existiert bereits in der Datenbank.")

        basis = self.cfg.effektives_netz_verzeichnis
        for bereich in ("Akte", "Daten", "Cloud", "Bea"):
            (basis / "Akten" / bereich / vz / str(int(nummer))).mkdir(parents=True, exist_ok=True)

        cp = self._netz_cp()
        sb_kuerzel = get_ini_ci(cp, "Sachbearbeiter", sachbearbeiter.strip(), "")
        if not ausser_der_reihe:
            if not cp.has_section("Aktenzeichen"):
                cp.add_section("Aktenzeichen")
            cp.set("Aktenzeichen", "Nummer", str(int(nummer)))
            cp.set("Aktenzeichen", "Aktenzeichen", neu_az)
            self._netz_schreiben(cp)

        heute = datetime.now()
        rubrum_clean = rubrum.strip() or "Rubrum"
        self._speichere_akte_pg_kompatibel(
            {
                "az": neu_az,
                "rubrum": rubrum_clean,
                "referat": referat.strip(),
                "sachbearbeiter": sachbearbeiter.strip(),
                "sachbearbeiterkuerzel": sb_kuerzel,
                "anlagedat": heute,
                "aenderungdat": self._aenderungdat_wert(heute),
                "verjaehrt": verjaehrt.strip(),
            },
            is_new=True,
        )

        self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
            neu_az, "rubrum", "Rubrum", 0, "Form", "e" if ist_e_akte else ""
        )
        if verjaehrt.strip():
            self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
                neu_az, "rubrum", "Rubrum", 0, "Verjaehrt", verjaehrt.strip()
            )

        if self.wv_repo is not None:
            self.wv_repo.speichere(
                WiedervorlageEintrag(
                    id=0,
                    aktenzeichen=neu_az,
                    datum=heute,
                    datum_serial=datum_zu_wv_serial(heute),
                    text="Akte angelegt",
                    typ="Sonstiges",
                ),
                is_new=True,
            )
            if verjaehrt.strip():
                self.wv_repo.speichere(
                    WiedervorlageEintrag(
                        id=0,
                        aktenzeichen=neu_az,
                        datum_serial=verjaehrt.strip(),
                        text="Verjährung",
                        typ="Notfrist",
                    ),
                    is_new=True,
                )

        return neu_az

    def aktendaten_aktualisieren(self, az: str, aenderungen: dict[str, Any], form: str | None = None) -> None:
        payload = dict(aenderungen)
        payload["az"] = az.strip()
        payload["aenderungdat"] = self._aenderungdat_wert()
        if "sachbearbeiter" in payload:
            sb = str(payload["sachbearbeiter"]).strip()
            payload["sachbearbeiterkuerzel"] = get_ini_ci(self._netz_cp(), "Sachbearbeiter", sb, "")

        modus, _ = self._aktiver_pg_modus_und_cfg()
        if modus == "offline":
            self._stage_akte_offline(payload, is_new=False)
        else:
            self._speichere_akte_pg_kompatibel(payload, is_new=False)

        if form is not None:
            self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
                az.strip(), "rubrum", "Rubrum", 0, "Form", form
            )

    def beteiligten_speichern(
        self,
        az: str,
        kategorie: str,
        slot: int,
        adresse_id: int,
        rolle: str = "",
        zeichen: str = "",
        fremdes_rubrum: str = "",
    ) -> None:
        if kategorie not in self.KATEGORIEN or not (1 <= slot <= 9):
            raise ValueError("Ungültige Beteiligtenkategorie oder Slot (erlaubt: 1..9).")

        col_name = f"{kategorie.lower()}{slot}"
        bet_payload = {
            "az": az.strip(),
            col_name: int(adresse_id),
            "aenderungdat": self._aenderungdat_wert(),
        }
        modus, _ = self._aktiver_pg_modus_und_cfg()
        if modus == "offline":
            self._stage_akte_offline(bet_payload, is_new=False)
        else:
            self._speichere_akte_pg_kompatibel(bet_payload, is_new=False)

        if int(adresse_id) <= 0:
            self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
                az.strip(), "beteiligter", kategorie, slot, f"{slot}r", ""
            )
            self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
                az.strip(), "beteiligter", kategorie, slot, f"{slot}z", ""
            )
            self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
                az.strip(), "beteiligter", kategorie, slot, f"{slot}fr", ""
            )
        else:
            self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
                az.strip(), "beteiligter", kategorie, slot, f"{slot}r", rolle.strip()
            )
            self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
                az.strip(), "beteiligter", kategorie, slot, f"{slot}z", zeichen.strip()
            )
            self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
                az.strip(), "beteiligter", kategorie, slot, f"{slot}fr", fremdes_rubrum.strip()
            )

    def verjaehrung_aendern(
        self,
        az: str,
        neues_datum_str: str,
        als_jahresende_3112: bool = True,
        wv_anlegen: bool = True,
    ) -> str:
        if self.cfg.offline_modus:
            raise RuntimeError("Die Verjährung kann im Offlinemodus nicht geändert werden.")

        raw = (neues_datum_str or "").strip()
        if not raw:
            raise ValueError("Bitte ein gültiges Verjährungsdatum oder Jahr angeben.")

        dt_obj = parse_verjaehrung_datum(raw)
        if dt_obj is None:
            raise ValueError(
                f"Datum '{raw}' konnte nicht erkannt werden "
                "(z. B. 311228, 31.12.28, 31,12,28, 31.12.2028 oder 2028)."
            )

        if als_jahresende_3112:
            ziel_dt = datetime(dt_obj.year, 12, 31)
            ziel_anzeige = f"31.12.{str(dt_obj.year)[-2:]}"
        else:
            ziel_dt = dt_obj
            ziel_anzeige = dt_obj.strftime("%d.%m.%Y")

        self._speichere_akte_pg_kompatibel(
            {
                "az": az.strip(),
                "verjaehrt": ziel_anzeige,
                "aenderungdat": self._aenderungdat_wert(),
            },
            is_new=False,
        )

        self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
            az.strip(), "rubrum", "Rubrum", 0, "Verjaehrt", ziel_anzeige
        )

        if wv_anlegen and self.wv_repo is not None:
            self.wv_repo.speichere(
                WiedervorlageEintrag(
                    id=0,
                    aktenzeichen=az.strip(),
                    datum=ziel_dt,
                    datum_serial=datum_zu_wv_serial(ziel_dt),
                    text="Verjährung",
                    typ="Notfrist",
                ),
                is_new=True,
            )

        return ziel_anzeige

    def akte_ablegen(self, az: str, rubrum: str = "") -> str:
        if self.cfg.offline_modus:
            raise RuntimeError("Akten können im Offlinemodus nicht abgelegt werden.")

        az_clean = (az or "").strip()
        jahr, nr = split_aktenzeichen(az_clean)
        heute = datetime.now()
        heute_str = heute.strftime("%d.%m.%Y")

        cp = self._netz_cp()
        vz = get_ini_ci(cp, "Ablagenummer", "Vorzeichen", heute.strftime("%y"))
        lauf_nr = get_int_flexible(cp, "Ablagenummer", "Nummer", 0) + 1
        if not cp.has_section("Ablagenummer"):
            cp.add_section("Ablagenummer")
        cp.set("Ablagenummer", "Nummer", str(lauf_nr))
        self._netz_schreiben(cp)

        ablage_nr = f"{vz}-{lauf_nr}"

        self._speichere_akte_pg_kompatibel(
            {
                "az": az_clean,
                "ablagedat": self._aenderungdat_wert(heute),
                "ablagenummer": ablage_nr,
                "aenderungdat": self._aenderungdat_wert(heute),
            },
            is_new=False,
        )

        self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
            az_clean, "rubrum", "Rubrum", 0, "Form", ""
        )

        ablagen_siu_path = self.cfg.effektives_netz_verzeichnis / "Ablagen.siu"
        abl_cp = read_ini_safe(ablagen_siu_path)
        if not abl_cp.has_section("AblageDatum"):
            abl_cp.add_section("AblageDatum")
        if not abl_cp.has_section("AblageNummer"):
            abl_cp.add_section("AblageNummer")
        abl_cp.set("AblageDatum", f"{heute_str} ", f"{ablage_nr} Akte {az_clean}")
        abl_cp.set("AblageNummer", ablage_nr, f"{az_clean} {heute_str} ")
        write_ini_cp1252(ablagen_siu_path, abl_cp)

        self.metadaten_abgleich.haenge_ablagenummer_an_historie(az_clean, ablage_nr)

        basis = self.cfg.effektives_netz_verzeichnis / "Akten"
        for src_sub, dst_sub in (("Akte", "Ablage"), ("Cloud", "CloudAblage"), ("Bea", "BeaAblage")):
            src_dir = basis / src_sub / jahr / nr
            dst_dir = basis / dst_sub / jahr / nr
            if src_dir.exists() and src_dir.is_dir():
                dst_dir.mkdir(parents=True, exist_ok=True)
                for p in list(src_dir.iterdir()):
                    ziel_p = dst_dir / p.name
                    if not ziel_p.exists():
                        shutil.move(str(p), str(ziel_p))

        self.notizen_repo.notizen_ablegen(az_clean)

        if self.wv_repo is not None:
            for wv in self.wv_repo.lade_alle():
                if not wv.ist_erledigt and (wv.aktenzeichen or "").strip() == az_clean:
                    wv.erledigt = heute
                    wv.erledigt_serial = datum_zu_wv_serial(heute)
                    wv.erledigungsvermerk = "abgelegt"
                    self.wv_repo.speichere(wv, is_new=False)

        return ablage_nr

    def akte_reaktivieren(self, az: str, bisherige_ablagenr: str = "", als_e_akte: bool = False) -> None:
        if self.cfg.offline_modus:
            raise RuntimeError("Akten können im Offlinemodus nicht reaktiviert werden.")

        az_clean = (az or "").strip()
        jahr, nr = split_aktenzeichen(az_clean)
        heute = datetime.now()

        self._speichere_akte_pg_kompatibel(
            {
                "az": az_clean,
                "ablagedat": None,
                "ablagenummer": "",
                "aenderungdat": self._aenderungdat_wert(heute),
            },
            is_new=False,
        )

        self.metadaten_abgleich.speichere_rollen_und_form_eintrag(
            az_clean, "rubrum", "Rubrum", 0, "Form", "e" if als_e_akte else ""
        )

        basis = self.cfg.effektives_netz_verzeichnis / "Akten"
        for src_sub, dst_sub in (("Ablage", "Akte"), ("AblageAlt", "Akte"), ("CloudAblage", "Cloud"), ("BeaAblage", "Bea")):
            src_dir = basis / src_sub / jahr / nr
            dst_dir = basis / dst_sub / jahr / nr
            if src_dir.exists() and src_dir.is_dir():
                dst_dir.mkdir(parents=True, exist_ok=True)
                for p in list(src_dir.iterdir()):
                    ziel_p = dst_dir / p.name
                    if not ziel_p.exists():
                        shutil.move(str(p), str(ziel_p))

        self.notizen_repo.notizen_wiederherstellen(az_clean)

        if self.wv_repo is not None:
            self.wv_repo.speichere(
                WiedervorlageEintrag(
                    id=0,
                    aktenzeichen=az_clean,
                    datum=heute,
                    datum_serial=datum_zu_wv_serial(heute),
                    text="Akte reaktiviert",
                    typ="Sonstiges",
                ),
                is_new=True,
            )

    def cloud_zugang_laden(self, akte: AktenDetail) -> AktenCloudZugang:
        jahr, nr = split_aktenzeichen(akte.az)
        return lade_akten_cloud_zugang(self.cfg.effektives_netz_verzeichnis, jahr, nr)

    def cloud_zugang_speichern(self, akte: AktenDetail, mandant_url: str, mandant_passwort: str) -> Path:
        if self.cfg.offline_modus:
            raise RuntimeError("Cloud-Zugangsdaten können im Offlinemodus nicht geändert werden.")
        jahr, nr = split_aktenzeichen(akte.az)
        cloud_dir = self.cfg.effektives_netz_verzeichnis / "Akten" / "Cloud" / jahr / nr
        cloud_dir.mkdir(parents=True, exist_ok=True)

        siu_pfad = speichere_akten_cloud_zugang(
            netz_pfad=self.cfg.effektives_netz_verzeichnis,
            jahr=jahr,
            nr=nr,
            mandant_url=mandant_url,
            mandant_passwort=mandant_passwort,
        )
        self._cloud_readme_aktualisieren(akte, cloud_dir)
        return siu_pfad

    def _cloud_readme_aktualisieren(
        self,
        akte: AktenDetail,
        cloud_dir: Path,
        *,
        erzwingen: bool = True,
    ) -> bool:
        jahr, nr = split_aktenzeichen(akte.az)
        return aktualisiere_cloud_readme(
            cloud_dir=cloud_dir,
            jahr=jahr,
            nr=nr,
            rubrum=akte.rubrum,
            ist_abgelegt=bool(akte.ist_abgelegt),
            erzwingen=erzwingen,
        )

    def cloud_readme_bei_aenderung_aktualisieren(
        self,
        akte: AktenDetail | None,
        unterordner: str = "",
        *,
        erzwingen: bool = False,
    ) -> bool:
        if akte is None or self.cfg.offline_modus:
            return False
        jahr, nr = split_aktenzeichen(akte.az)
        uo_clean = (unterordner or f"{jahr}/{nr}").strip().replace("\\", "/")
        if not uo_clean:
            return False
        cloud_dir = (self.cfg.effektives_netz_verzeichnis / "Akten" / "Cloud" / uo_clean).resolve()
        try:
            return self._cloud_readme_aktualisieren(akte, cloud_dir, erzwingen=erzwingen)
        except OSError:
            return False

    def spesen_listen_laden(self, az: str) -> dict[str, Any]:
        jahr, nr = split_aktenzeichen(az)
        daten_dir = self.cfg.effektives_netz_verzeichnis / "Akten" / "Daten" / jahr / nr
        konto_file = daten_dir / "Aktenkto.siu"
        if konto_file.exists():
            konto_txt, _ = detect_and_decode(konto_file.read_bytes())
            konto_anzeige = konto_txt.strip() or "Aktenkto.siu ist leer."
        else:
            konto_anzeige = "Zu dieser Akte sind noch keine Buchungen vorhanden."

        sp = self.metadaten_abgleich.lade_spesen(az)
        return {
            "aktenkonto": konto_anzeige,
            "kopien_zeilen": sp["kopien_zeilen"],
            "kopien_gesamt": sp["kopien_gesamt"],
            "porto_zeilen": sp["porto_zeilen"],
            "porto_brutto": sp["porto_brutto"],
            "porto_netto": sp["porto_netto"],
            "reisen_zeilen": sp["reisen_zeilen"],
            "reisen_gesamt": sp["reisen_gesamt"],
        }

    def _schreibe_spesen_zeilen(self, az: str, art: str, zeilen: list[list[str]]) -> str:
        self.metadaten_abgleich.speichere_spesen_zeilen(az, art, zeilen)
        return f"PostgreSQL ({az} | {art})"

    def kopie_hinzufuegen(self, az: str, datum_str: str, anzahl: int, text: str) -> str:
        anz_int = int(anzahl)
        if anz_int <= 0:
            raise ValueError("Bitte eine gültige Anzahl (> 0) für Kopien angeben.")
        daten = self.spesen_listen_laden(az)
        zeilen: list[list[str]] = list(daten["kopien_zeilen"])
        sauber = (text or "Kopien").strip().replace("\t", " ")
        zeilen.append([datum_str.strip(), str(anz_int), sauber])
        return self._schreibe_spesen_zeilen(az, "Kopien", zeilen)

    def porto_hinzufuegen(self, az: str, datum_str: str, betrag_brutto: float, ust_prozent: float, text: str) -> str:
        brutto = round(float(betrag_brutto), 2)
        if brutto <= 0.0:
            raise ValueError("Bitte einen gültigen Portobetrag (> 0,00) angeben.")
        ust = max(0.0, float(ust_prozent))
        netto = round(brutto / (1.0 + (ust / 100.0)), 2) if ust > 0.0 else brutto
        daten = self.spesen_listen_laden(az)
        zeilen: list[list[str]] = list(daten["porto_zeilen"])
        sauber = (text or "Porto").strip().replace("\t", " ")
        zeilen.append([datum_str.strip(), f"{brutto:.2f}", f"{netto:.2f}", sauber])
        return self._schreibe_spesen_zeilen(az, "Porto", zeilen)

    def reise_hinzufuegen(self, az: str, datum_str: str, ziel_ort: str, betrag: float, text: str) -> str:
        bet = round(float(betrag), 2)
        if bet <= 0.0:
            raise ValueError("Bitte einen gültigen Reisekostenbetrag (> 0,00) angeben.")
        daten = self.spesen_listen_laden(az)
        zeilen: list[list[str]] = list(daten["reisen_zeilen"])
        sauber_ort = (ziel_ort or "").strip().replace("\t", " ")
        sauber_txt = (text or "Reisekosten").strip().replace("\t", " ")
        zeilen.append([datum_str.strip(), sauber_ort, f"{bet:.2f}", sauber_txt])
        return self._schreibe_spesen_zeilen(az, "Reisen", zeilen)

    def spesen_eintrag_loeschen(self, az: str, art: str, index: int) -> None:
        daten = self.spesen_listen_laden(az)
        key = "kopien_zeilen" if art == "Kopien" else ("porto_zeilen" if art == "Porto" else "reisen_zeilen")
        zeilen: list[list[str]] = list(daten[key])
        if 0 <= index < len(zeilen):
            zeilen.pop(index)
            self._schreibe_spesen_zeilen(az, art, zeilen)

    def liste_verzeichnis(self, bereich: str, unterordner: str) -> list[DateiEintrag]:
        basis = self.cfg.effektives_netz_verzeichnis / "Akten"
        parts_uo = [p for p in unterordner.replace("\\", "/").split("/") if p]
        az_uo = f"{parts_uo[0]}/{parts_uo[1]}" if len(parts_uo) >= 2 else unterordner
        bem_lookup = self.metadaten_abgleich.lade_dateibeschreibungen(az_uo, bereich, unterordner)

        if bereich == "Dokumente":
            quellen = [
                (basis / "Akte" / unterordner, False, False),
                (basis / "Ablage" / unterordner, True, False),
                (basis / "AblageAlt" / unterordner, True, True),
            ]
            filter_muster = self.cfg.dateifilter or []
        elif bereich == "Cloud":
            quellen = [
                (basis / "Cloud" / unterordner, False, False),
                (basis / "CloudAblage" / unterordner, True, False),
            ]
            filter_muster = self.cfg.cloud_dateifilter or []
        else:
            quellen = [
                (basis / "Bea" / unterordner, False, False),
                (basis / "BeaAblage" / unterordner, True, False),
            ]
            filter_muster = self.cfg.bea_dateifilter or []

        eintraege: list[DateiEintrag] = []
        for pfad, ist_ablage, ist_ablage_alt in quellen:
            if not pfad.exists() or not pfad.is_dir():
                continue
            for item in sorted(pfad.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                if any(fnmatch.fnmatch(item.name.lower(), m.lower()) for m in filter_muster):
                    continue
                stat = item.stat()
                dt_obj = datetime.fromtimestamp(stat.st_mtime)
                kurz = bilde_datei_bezeichnung(item.name) if not item.is_dir() else item.name
                bem = bem_lookup.get(item.name.lower(), "")
                eintraege.append(
                    DateiEintrag(
                        name=item.name,
                        kurzname=kurz,
                        beschreibung=bem,
                        endung="ORDNER" if item.is_dir() else item.suffix.lstrip(".").lower(),
                        pfad=item,
                        ist_ordner=item.is_dir(),
                        ist_ablage=ist_ablage,
                        ist_ablage_alt=ist_ablage_alt,
                        mtime_ts=float(stat.st_mtime),
                        datum_yymmdd=dt_obj.strftime("%y%m%d"),
                        groesse_kb=0 if item.is_dir() else max(1, int(round(stat.st_size / 1024.0))),
                    )
                )

        if bereich == "Dokumente":
            jahr_uo, nr_uo = split_aktenzeichen(az_uo)
            ist_root_akte = bool(
                jahr_uo
                and nr_uo
                and unterordner.replace("\\", "/").strip("/") == f"{jahr_uo}/{nr_uo}"
            )
            if ist_root_akte:
                vorhandene_namen = {e.name.lower() for e in eintraege}
                for notiz in self.notizen_repo.liste_notizen_fuer_akte(az_uo, abgelegt=False):
                    if notiz.dateiname.lower() in vorhandene_namen:
                        continue
                    dt_obj = datetime.fromtimestamp(notiz.mtime_ts)
                    eintraege.append(
                        DateiEintrag(
                            name=notiz.dateiname,
                            kurzname=notiz.titel,
                            beschreibung="Notiz (Markdown)",
                            endung="md",
                            pfad=notiz.pfad,
                            ist_ordner=False,
                            ist_ablage=False,
                            ist_ablage_alt=False,
                            mtime_ts=notiz.mtime_ts,
                            datum_yymmdd=dt_obj.strftime("%y%m%d"),
                            groesse_kb=notiz.groesse_kb,
                        )
                    )

        eintraege.sort(key=lambda d: (d.mtime_ts, d.name.lower()), reverse=True)
        return eintraege

    def dateibeschreibung_speichern(self, bereich: str, unterordner: str, dateiname: str, beschreibung: str) -> str:
        parts_uo = [p for p in unterordner.replace("\\", "/").split("/") if p]
        az_uo = f"{parts_uo[0]}/{parts_uo[1]}" if len(parts_uo) >= 2 else unterordner
        self.metadaten_abgleich.speichere_dateibeschreibung(
            az=az_uo,
            bereich=bereich,
            unterordner=unterordner,
            dateiname=dateiname,
            beschreibung=beschreibung,
        )
        return f"PostgreSQL ({az_uo} | {bereich} | {dateiname})"

    def datei_umbenennen(
        self,
        bereich: str,
        unterordner: str,
        alter_dateiname: str,
        neuer_dateiname: str,
    ) -> Path:
        alt_clean = (alter_dateiname or "").strip()
        neu_clean = (neuer_dateiname or "").strip()
        if not alt_clean or alt_clean == "..":
            raise ValueError("Ungültiger Ausgangs-Dateiname.")
        if not neu_clean or neu_clean in (".", ".."):
            raise ValueError("Bitte einen gültigen neuen Dateinamen angeben.")
        if any(sep in neu_clean for sep in ("/", "\\", ":", "*", "?", '"', "<", ">", "|")):
            raise ValueError("Der neue Dateiname enthält unzulässige Zeichen.")

        sub = "Akte" if bereich == "Dokumente" else bereich
        ordner_pfad = (self.cfg.effektives_netz_verzeichnis / "Akten" / sub / unterordner).resolve()
        quell_pfad = (ordner_pfad / alt_clean).resolve()

        if not quell_pfad.exists() or not quell_pfad.is_file():
            raise FileNotFoundError(f"Die Datei '{alt_clean}' wurde nicht gefunden.")

        ziel_pfad = (ordner_pfad / neu_clean).resolve()
        if ziel_pfad == quell_pfad:
            return ziel_pfad
        if ziel_pfad.exists():
            raise FileExistsError(f"Eine Datei namens '{neu_clean}' existiert bereits.")

        quell_pfad.rename(ziel_pfad)

        ordner_siu_path = self.cfg.akte_ordner_siu_pfad(unterordner)
        if ordner_siu_path.exists():
            cp = read_ini_safe(ordner_siu_path)
            sektion = self._sektion_fuer_bereich(bereich)
            alte_bem = get_ini_ci(cp, sektion, alt_clean, "")
            if not alte_bem and sektion != "DateiBemerkung":
                alte_bem = get_ini_ci(cp, "DateiBemerkung", alt_clean, "")

            geaendert = False
            for sec_name in {sektion, "DateiBemerkung"}:
                if cp.has_section(sec_name):
                    for opt_key in list(cp.options(sec_name)):
                        if opt_key.lower() == alt_clean.lower():
                            cp.remove_option(sec_name, opt_key)
                            geaendert = True
            if alte_bem:
                if not cp.has_section(sektion):
                    cp.add_section(sektion)
                cp.set(sektion, neu_clean, alte_bem)
                geaendert = True

            if geaendert:
                write_ini_cp1252(ordner_siu_path, cp)

        if (bereich or "").strip() == "Cloud":
            try:
                parts = [p for p in unterordner.replace("\\", "/").split("/") if p]
                az_cand = f"{parts[0]}/{parts[1]}" if len(parts) >= 2 else ""
                if az_cand:
                    akte_obj = self.akte_laden(az_cand)
                    if akte_obj is not None:
                        self._cloud_readme_aktualisieren(akte_obj, ordner_pfad, erzwingen=True)
            except Exception:
                pass
        return ziel_pfad

    @staticmethod
    def bereinige_scan_dateiname(raw_name: str) -> str:
        sauber = re.sub(r"[\[\]\(\) ]+", "_", (raw_name or "").strip().strip('"'))
        return sauber or "Scan.pdf"

    @staticmethod
    def bereinige_drop_dateiname(raw_name: str, bereich: str = "Dokumente") -> str:
        p = Path((raw_name or "").strip().strip('"'))
        stem = p.stem
        suffix = p.suffix
        if bereich == "Bea":
            clean_stem = bereinige_bea_dateiname(stem)
        elif bereich == "Cloud":
            clean_stem = re.sub(r"[\[\]\(\) ]+", "_", stem).strip("_") or "Datei"
        else:
            clean_stem = AkteService.bereinige_scan_dateiname(stem).strip("_") or "Datei"
        return f"{clean_stem}{suffix}"

    def datei_per_drop_kopieren(self, quell_pfad: Path, bereich: str, unterordner: str) -> Path:
        if not quell_pfad.exists() or not quell_pfad.is_file():
            raise FileNotFoundError(f"Datei nicht gefunden: {quell_pfad}")

        b_norm = (bereich or "Dokumente").strip()
        if b_norm not in ("Dokumente", "Cloud", "Bea"):
            raise ValueError(f"Unzulässiger Zielbereich für Drag & Drop: {bereich}")

        sub = "Akte" if b_norm == "Dokumente" else b_norm
        ziel_dir = (self.cfg.effektives_netz_verzeichnis / "Akten" / sub / unterordner).resolve()
        ziel_dir.mkdir(parents=True, exist_ok=True)

        ziel_name = self.bereinige_drop_dateiname(quell_pfad.name, bereich=b_norm)
        kandidat = ziel_dir / ziel_name
        zaehler = 1
        basis_stem = Path(ziel_name).stem
        basis_ext = Path(ziel_name).suffix
        while kandidat.exists():
            zaehler += 1
            kandidat = ziel_dir / f"{basis_stem}_{zaehler}{basis_ext}"

        shutil.copy2(str(quell_pfad), str(kandidat))
        if b_norm == "Cloud":
            try:
                parts = [p for p in unterordner.replace("\\", "/").split("/") if p]
                az_cand = f"{parts[0]}/{parts[1]}" if len(parts) >= 2 else ""
                if az_cand:
                    akte_obj = self.akte_laden(az_cand)
                    if akte_obj is not None:
                        self._cloud_readme_aktualisieren(akte_obj, ziel_dir, erzwingen=True)
            except Exception:
                pass
        return kandidat

    def scan_datei_uebernehmen(
        self,
        scan_pfad: Path,
        ziel_az: str,
        verschieben: bool = False,
        markiere_geloescht_bei_kopie: bool = False,
    ) -> Path:
        if not scan_pfad.exists() or not scan_pfad.is_file():
            raise FileNotFoundError(f"Scan-Datei nicht gefunden: {scan_pfad}")
        jahr, nr = split_aktenzeichen(ziel_az)
        if not jahr or not nr:
            raise ValueError(f"Ungültiges Ziel-Aktenzeichen: {ziel_az}")

        ziel_dir = self.cfg.effektives_netz_verzeichnis / "Akten" / "Akte" / jahr / nr
        ziel_dir.mkdir(parents=True, exist_ok=True)
        ziel_name = self.bereinige_scan_dateiname(scan_pfad.name)
        while (ziel_dir / ziel_name).exists():
            ziel_name = f"_{ziel_name}"
        ziel_file = ziel_dir / ziel_name

        if verschieben:
            shutil.move(str(scan_pfad), str(ziel_file))
        else:
            shutil.copy2(scan_pfad, ziel_file)
            if markiere_geloescht_bei_kopie and ziel_file.exists():
                geloescht_pfad = scan_pfad.with_name(f"{scan_pfad.name}.geloescht")
                if not geloescht_pfad.exists():
                    scan_pfad.rename(geloescht_pfad)
        return ziel_file

    def kopie_erstellen(self, akte: AktenDetail, eintrag: DateiEintrag) -> Path:
        if self.cfg.offline_modus or akte.ist_abgelegt or eintrag.ist_ordner or eintrag.ist_ablage:
            raise RuntimeError("Kopieren ist im Offlinemodus oder bei abgelegten Akten nicht möglich.")
        jahr, nr = split_aktenzeichen(akte.az)
        ziel_dir = self.cfg.effektives_netz_verzeichnis / "Akten" / "Akte" / jahr / nr
        ziel_dir.mkdir(parents=True, exist_ok=True)
        basis_name = re.split(r"[-_]", eintrag.pfad.stem, maxsplit=1)[0]
        kandidat = ziel_dir / f"{basis_name}_Kopie{eintrag.pfad.suffix}"
        zaehler = 1
        while kandidat.exists():
            zaehler += 1
            kandidat = ziel_dir / f"{basis_name}_Kopie{zaehler}{eintrag.pfad.suffix}"
        shutil.copy2(eintrag.pfad, kandidat)
        return kandidat

    def dateidatum_aendern(self, eintrag: DateiEintrag, neues_datum: datetime) -> None:
        if self.cfg.offline_modus or eintrag.ist_ablage or not eintrag.pfad.exists():
            raise RuntimeError("Datum kann im Offlinemodus oder bei abgelegten Dateien nicht geändert werden.")

        if not eintrag.ist_ordner and eintrag.pfad.suffix.lower() == ".rtf":
            inhalt, _ = detect_and_decode(eintrag.pfad.read_bytes())
            neues_datum_4 = neues_datum.strftime("%d.%m.%Y")
            neues_datum_2 = neues_datum.strftime("%d.%m.%y")

            def _ersetze_hochpunkt_datum(match: re.Match[str]) -> str:
                praefix = match.group(1)
                alt_datum = match.group(2)
                if len(alt_datum.rsplit(".", 1)[-1]) == 2:
                    return f"{praefix}{neues_datum_2}"
                return f"{praefix}{neues_datum_4}"

            aktualisiert = re.sub(
                r"(·|\\'b7)(\d{2}\.\d{2}\.(?:\d{4}|\d{2}))",
                _ersetze_hochpunkt_datum,
                inhalt,
            )
            if aktualisiert != inhalt:
                write_text_cp1252(eintrag.pfad, aktualisiert)

        ts = neues_datum.timestamp()
        os.utime(eintrag.pfad, (ts, ts))

    def in_cloud_kopieren(self, akte: AktenDetail, eintrag: DateiEintrag, verschieben: bool = False) -> Path:
        if self.cfg.offline_modus or akte.ist_abgelegt or eintrag.ist_ordner or eintrag.ist_ablage:
            raise RuntimeError("Cloud-Aktion ist im Offlinemodus oder bei abgelegten Akten nicht möglich.")
        jahr, nr = split_aktenzeichen(akte.az)
        cloud_dir = self.cfg.effektives_netz_verzeichnis / "Akten" / "Cloud" / jahr / nr
        cloud_dir.mkdir(parents=True, exist_ok=True)
        ziel = cloud_dir / eintrag.name
        if ziel.exists():
            raise FileExistsError(f"Die Datei '{eintrag.name}' existiert bereits im Cloudverzeichnis.")
        if verschieben:
            shutil.move(str(eintrag.pfad), str(ziel))
        else:
            shutil.copy2(eintrag.pfad, ziel)
        try:
            self._cloud_readme_aktualisieren(akte, cloud_dir, erzwingen=True)
        except Exception:
            pass
        return ziel

    def in_akte_kopieren(self, akte: AktenDetail, eintrag: DateiEintrag, verschieben: bool = False) -> Path:
        if self.cfg.offline_modus or akte.ist_abgelegt or eintrag.ist_ordner or eintrag.ist_ablage:
            raise RuntimeError("Akte-Aktion ist im Offlinemodus oder bei abgelegten Akten nicht möglich.")
        jahr, nr = split_aktenzeichen(akte.az)
        akte_dir = self.cfg.effektives_netz_verzeichnis / "Akten" / "Akte" / jahr / nr
        akte_dir.mkdir(parents=True, exist_ok=True)
        ziel = akte_dir / eintrag.name
        if ziel.exists():
            raise FileExistsError(f"Die Datei '{eintrag.name}' existiert bereits im Aktenverzeichnis.")
        if verschieben:
            shutil.move(str(eintrag.pfad), str(ziel))
        else:
            shutil.copy2(eintrag.pfad, ziel)
        return ziel

    def in_papierkorb_verschieben(self, akte: AktenDetail, eintrag: DateiEintrag) -> Path:
        if self.cfg.offline_modus or akte.ist_abgelegt or eintrag.ist_ablage:
            raise RuntimeError("Löschen/Verschieben ist im Offlinemodus oder bei abgelegten Akten nicht möglich.")
        jahr, nr = split_aktenzeichen(akte.az)
        pk_dir = self.cfg.effektives_netz_verzeichnis / "Papierkorb"
        pk_dir.mkdir(parents=True, exist_ok=True)
        ziel = pk_dir / f"{jahr}__{nr}__{eintrag.name}"
        shutil.move(str(eintrag.pfad), str(ziel))
        try:
            cloud_root = (self.cfg.effektives_netz_verzeichnis / "Akten" / "Cloud" / jahr / nr).resolve()
            if eintrag.pfad.parent.resolve() == cloud_root:
                self._cloud_readme_aktualisieren(akte, cloud_root, erzwingen=True)
        except Exception:
            pass
        return ziel

    def endgueltig_loeschen(self, akte: AktenDetail, eintrag: DateiEintrag) -> None:
        if self.cfg.offline_modus or akte.ist_abgelegt or eintrag.ist_ablage:
            raise RuntimeError("Löschen ist im Offlinemodus oder bei abgelegten Akten nicht möglich.")
        if eintrag.pfad.is_dir():
            shutil.rmtree(eintrag.pfad)
        elif eintrag.pfad.exists():
            eintrag.pfad.unlink()
        try:
            jahr, nr = split_aktenzeichen(akte.az)
            cloud_root = (self.cfg.effektives_netz_verzeichnis / "Akten" / "Cloud" / jahr / nr).resolve()
            if eintrag.pfad.parent.resolve() == cloud_root:
                self._cloud_readme_aktualisieren(akte, cloud_root, erzwingen=True)
        except Exception:
            pass

    def fenster_session_speichern(self, aktenzeichen_liste: list[str], notiz: str = "") -> None:
        bereinigt = [a.strip() for a in aktenzeichen_liste if a.strip()]
        if not bereinigt:
            return
        fenster_file = self.cfg.effektives_netz_verzeichnis / "Fenster.siu"
        cp = read_ini_safe(fenster_file)
        if not cp.has_section("Akten"):
            cp.add_section("Akten")
        for y in range(29, 0, -1):
            alt_az = get_ini_ci(cp, "Akten", f"LetzteGesichert{y}", "")
            alt_zt = get_ini_ci(cp, "Akten", f"LetzteGesichert{y}Zeit", "")
            cp.set("Akten", f"LetzteGesichert{y + 1}", alt_az)
            cp.set("Akten", f"LetzteGesichert{y + 1}Zeit", alt_zt)

        pc_name = os.environ.get("COMPUTERNAME", "PC")
        zeit_str = datetime.now().strftime("%d.%m. %H:%M")
        cp.set("Akten", "LetzteGesichert1", ";".join(bereinigt) + ";")
        cp.set("Akten", "LetzteGesichert1Zeit", f"{pc_name} {len(bereinigt)}F | {zeit_str} | {notiz.strip()}")
        write_ini_cp1252(fenster_file, cp)

    def fenster_session_liste(self) -> list[tuple[int, str, list[str]]]:
        fenster_file = self.cfg.effektives_netz_verzeichnis / "Fenster.siu"
        if not fenster_file.exists():
            return []
        cp = read_ini_safe(fenster_file)
        eintraege: list[tuple[int, str, list[str]]] = []
        for idx in range(1, 31):
            zt = get_ini_ci(cp, "Akten", f"LetzteGesichert{idx}Zeit", "").strip()
            az_raw = get_ini_ci(cp, "Akten", f"LetzteGesichert{idx}", "").strip()
            if zt or az_raw:
                az_list = [p.strip() for p in az_raw.split(";") if p.strip()]
                eintraege.append((idx, zt, az_list))
        return eintraege

    def rtf_schreiben_erstellen(
        self,
        akte: AktenDetail,
        vorlage_pfad: Path,
        wunsch_name: str,
        beteiligter: BeteiligterEintrag | None = None,
        bemerkung: str = "",
        freitext: str = "",
    ) -> Path:
        if self.cfg.offline_modus:
            raise RuntimeError("Neue Schreiben werden im Offlinemodus nicht im Netzverzeichnis erzeugt.")
        if not vorlage_pfad.exists():
            raise FileNotFoundError(f"Vorlage nicht gefunden: {vorlage_pfad}")

        clean_name = bereinige_bea_dateiname(wunsch_name)
        cp = self._netz_cp()
        letzte_nr = get_int_flexible(cp, "Schreiben", "LetzteNr", 1) + 1
        if not cp.has_section("Schreiben"):
            cp.add_section("Schreiben")
        cp.set("Schreiben", "LetzteNr", str(letzte_nr))
        self._netz_schreiben(cp)

        hex_nr = f"{letzte_nr:X}"
        dateiname = f"{clean_name}_o{hex_nr}.rtf"
        jahr, nr = split_aktenzeichen(akte.az)
        ziel_pfad = self.cfg.effektives_netz_verzeichnis / "Akten" / "Akte" / jahr / nr / dateiname
        ziel_pfad.parent.mkdir(parents=True, exist_ok=True)

        inhalt, _ = detect_and_decode(vorlage_pfad.read_bytes())
        adr = beteiligter.adresse_daten if beteiligter else {}

        anrede = _wert_ci(adr, "Anrede")
        titel = _wert_ci(adr, "Titel")
        vorname = _wert_ci(adr, "Vorname")
        name = _wert_ci(adr, "Name")
        strasse = _wert_ci(adr, "Strasse", "Straße")
        plz = _wert_ci(adr, "PLZ")
        ort = _wert_ci(adr, "Ort")
        briefanrede = bilde_briefanrede(adr)

        adr_zeilen = [
            z
            for z in (
                anrede,
                " ".join(x for x in (titel, vorname, name) if x).strip(),
                strasse,
                " ".join(x for x in (plz, ort) if x).strip(),
            )
            if z
        ]
        while len(adr_zeilen) < 5:
            adr_zeilen.append(" ")

        mdt1_list = akte.beteiligte.get("Mandant") or []
        mdt1_adr = mdt1_list[0].adresse_daten if mdt1_list else {}
        mdt1_name = " ".join(
            x
            for x in (
                _wert_ci(mdt1_adr, "Titel"),
                _wert_ci(mdt1_adr, "Vorname"),
                _wert_ci(mdt1_adr, "Name"),
            )
            if x
        )
        mdt1_anschrift = ", ".join(
            x
            for x in (
                _wert_ci(mdt1_adr, "Strasse", "Straße"),
                " ".join(y for y in (_wert_ci(mdt1_adr, "PLZ"), _wert_ci(mdt1_adr, "Ort")) if y).strip(),
            )
            if x
        )

        ersetzungen = [
            ("###Mdt1GanzerName#", mdt1_name or " "),
            ("###Mdt1Anschrift#", mdt1_anschrift or " "),
            ("###Textbereich1#", ""),
            ("###Textbereich2#", ""),
            ("###Anrede#", briefanrede),
            ("###Adr01#", adr_zeilen[0]),
            ("###Adr02#", adr_zeilen[1]),
            ("###Adr03#", adr_zeilen[2]),
            ("###Adr04#", adr_zeilen[3]),
            ("###Adr05#", adr_zeilen[4]),
            ("###Datum#", f"·{datetime.now().strftime('%d.%m.%Y')}"),
            ("###snr#", f"D:{hex_nr}"),
            ("###Vorname#", vorname),
            ("###Strasse#", strasse),
            ("###Name#", name),
            ("###PLZ#", plz),
            ("###Ort#", ort),
            ("###adrz#", (beteiligter.zeichen if beteiligter else "") or " "),
            ("###~#", freitext),
            ("###z#", akte.az),
            ("###r#", akte.rubrum),
        ]
        for token, ersatz in ersetzungen:
            inhalt = re.sub(re.escape(token), lambda _m, rep=ersatz: rep, inhalt, flags=re.IGNORECASE)

        write_text_cp1252(ziel_pfad, inhalt)

        if bemerkung.strip():
            ordner_siu_path = self.cfg.akte_ordner_siu_pfad(f"{jahr}/{nr}")
            ordner_cp = read_ini_safe(ordner_siu_path)
            if not ordner_cp.has_section("DateiBemerkung"):
                ordner_cp.add_section("DateiBemerkung")
            ordner_cp.set("DateiBemerkung", dateiname, bemerkung.strip())
            write_ini_cp1252(ordner_siu_path, ordner_cp)

        return ziel_pfad

    def docx_vorlagen_verzeichnis(self, erstellen: bool = True) -> Path:
        return ermittle_docx_vorlagen_verzeichnis(
            self.cfg.effektives_netz_verzeichnis,
            erstellen=erstellen,
        )

    def docx_vorlagen_liste(self) -> list[DocxVorlageMeta]:
        return liste_docx_vorlagen(self.cfg.effektives_netz_verzeichnis)

    def docx_kategorien_und_schlagwoerter(
        self,
        vorlagen: list[DocxVorlageMeta] | None = None,
    ) -> tuple[list[str], list[str]]:
        liste = vorlagen if vorlagen is not None else self.docx_vorlagen_liste()
        return ermittle_kategorien_und_schlagwoerter(liste)

    def docx_variablen_katalog(self) -> list[tuple[str, str, str]]:
        return variablen_katalog_fuer_editor()

    def docx_formatierung_katalog(self) -> list[tuple[str, str, str]]:
        return formatierung_katalog_fuer_editor()

    def docx_variablen_werte(
        self,
        akte: AktenDetail | None,
        beteiligter: BeteiligterEintrag | None = None,
    ) -> dict[str, str]:
        return baue_variablen_kontext(
            akte,
            beteiligter,
            netz_pfad=self.cfg.effektives_netz_verzeichnis,
        )

    def docx_vorlage_lesen(self, vorlage_pfad: Path) -> dict[str, str]:
        return lese_docx_vorlage_text(vorlage_pfad)

    def docx_standard_briefkopf_lesen(self) -> str:
        return ermittle_standard_briefkopf(self.cfg.effektives_netz_verzeichnis)

    def docx_standard_briefkopf_setzen(self, dateiname: str) -> str:
        if self.cfg.offline_modus:
            raise RuntimeError("Der Standard-Briefkopf kann im Offlinemodus nicht geändert werden.")
        return setze_standard_briefkopf(self.cfg.effektives_netz_verzeichnis, dateiname)

    def docx_briefkopf_verzeichnis(self, erstellen: bool = True) -> Path:
        return ermittle_briefkopf_verzeichnis(self.cfg.effektives_netz_verzeichnis, erstellen=erstellen)

    def docx_briefkopf_liste(self) -> list[DocxVorlageMeta]:
        return liste_briefkopf_vorlagen(self.cfg.effektives_netz_verzeichnis)

    def docx_briefkopf_vorlagen_liste(
        self,
        vorlagen: list[DocxVorlageMeta] | None = None,
    ) -> list[DocxVorlageMeta]:
        liste = vorlagen if vorlagen is not None else self.docx_vorlagen_liste()
        return ermittle_briefkopf_vorlagen(liste)

    def docx_vorlage_speichern(
        self,
        *,
        dateiname: str,
        titel: str,
        kategorie: str = "",
        schlagwoerter: list[str] | str | None = None,
        beschreibung: str = "",
        standard_dateiname: str = "",
        standard_bemerkung: str = "",
        briefkopf_dateiname: str = "",
        als_standard_briefkopf: bool | None = None,
        basis_briefkopf_dateiname: str = "",
        text: str | None = None,
        kopfzeile: str | None = None,
        fusszeile: str | None = None,
        nur_metadaten: bool = False,
        alter_dateiname: str = "",
    ) -> DocxVorlageMeta:
        if self.cfg.offline_modus:
            raise RuntimeError("DOCX-Vorlagen können im Offlinemodus nicht im Netzverzeichnis gespeichert werden.")
        vorlagen_dir = self.docx_vorlagen_verzeichnis(erstellen=True)
        clean_filename = bereinige_vorlagen_dateiname(dateiname)
        ziel_pfad = vorlagen_dir / clean_filename
        alt_clean = bereinige_vorlagen_dateiname(alter_dateiname) if (alter_dateiname or "").strip() else ""
        quell_pfad = (vorlagen_dir / alt_clean) if alt_clean else None

        hat_umbenennung = bool(
            quell_pfad is not None
            and quell_pfad.exists()
            and quell_pfad.is_file()
            and alt_clean.lower() != clean_filename.lower()
        )
        if hat_umbenennung:
            if ziel_pfad.exists() and ziel_pfad.resolve() != quell_pfad.resolve():
                raise FileExistsError(f"Eine Vorlagendatei '{clean_filename}' existiert bereits.")
            quell_pfad.rename(ziel_pfad)

        if nur_metadaten:
            if not ziel_pfad.exists() or not ziel_pfad.is_file():
                raise FileNotFoundError(
                    f"Die Vorlagendatei '{clean_filename}' existiert noch nicht.\n"
                    "Bitte speichern Sie die Vorlage zuerst regulär über 'Speichern', "
                    "bevor Sie 'Nur Metadaten' verwenden."
                )
        else:
            basis_bk_pfad: Path | None = None
            if basis_briefkopf_dateiname.strip():
                cand_bk = vorlagen_dir / basis_briefkopf_dateiname.strip()
                if cand_bk.exists() and cand_bk.is_file():
                    basis_bk_pfad = cand_bk

            if text is not None or not ziel_pfad.exists() or basis_bk_pfad is not None:
                schreibe_docx_vorlage_inhalt(
                    ziel_pfad,
                    text=text or "",
                    kopfzeile=kopfzeile,
                    fusszeile=fusszeile,
                    basis_briefkopf_pfad=basis_bk_pfad,
                )

        return speichere_docx_vorlage_metadaten(
            self.cfg.effektives_netz_verzeichnis,
            clean_filename,
            titel=titel,
            kategorie=kategorie,
            schlagwoerter=schlagwoerter,
            beschreibung=beschreibung,
            standard_dateiname=standard_dateiname,
            standard_bemerkung=standard_bemerkung,
            briefkopf_dateiname=briefkopf_dateiname,
            als_standard_briefkopf=als_standard_briefkopf,
            alter_dateiname=alt_clean if (quell_pfad and quell_pfad.exists() and alt_clean.lower() != clean_filename.lower()) else "",
        )

    def docx_schreiben_erstellen(
        self,
        akte: AktenDetail,
        vorlage_pfad: Path,
        wunsch_name: str = "",
        beteiligter: BeteiligterEintrag | None = None,
        bemerkung: str = "",
        briefkopf_pfad: Path | None = None,
        briefkopf_explizit: bool = False,
    ) -> Path:
        if self.cfg.offline_modus:
            raise RuntimeError("Neue DOCX-Schreiben werden im Offlinemodus nicht im Netzverzeichnis erzeugt.")
        ok, msg = pruefe_python_docx_verfuegbar()
        if not ok:
            raise RuntimeError(msg)
        if not vorlage_pfad.exists():
            raise FileNotFoundError(f"DOCX-Vorlage nicht gefunden: {vorlage_pfad}")

        from si_core.docx_vorlagen import ersetze_variablen_im_text

        cp = self._netz_cp()
        letzte_nr = get_int_flexible(cp, "Schreiben", "LetzteNr", 1) + 1
        if not cp.has_section("Schreiben"):
            cp.add_section("Schreiben")
        cp.set("Schreiben", "LetzteNr", str(letzte_nr))
        self._netz_schreiben(cp)

        variablen = baue_variablen_kontext(
            akte,
            beteiligter,
            netz_pfad=self.cfg.effektives_netz_verzeichnis,
            schreiben_nr=letzte_nr,
        )

        roh_titel = (wunsch_name or "").strip() or vorlage_pfad.stem
        aufgeloest_titel = ersetze_variablen_im_text(roh_titel, variablen).strip() or vorlage_pfad.stem
        if aufgeloest_titel.lower().endswith(".docx"):
            aufgeloest_titel = aufgeloest_titel[:-5].strip()
        clean_name = bereinige_bea_dateiname(aufgeloest_titel)

        hex_nr = f"{letzte_nr:X}"
        dateiname = f"{clean_name}_o{hex_nr}.docx"
        jahr, nr = split_aktenzeichen(akte.az)
        ziel_pfad = self.cfg.effektives_netz_verzeichnis / "Akten" / "Akte" / jahr / nr / dateiname
        ziel_pfad.parent.mkdir(parents=True, exist_ok=True)

        if briefkopf_pfad is None and not briefkopf_explizit:
            meta_match = next((m for m in self.docx_vorlagen_liste() if m.dateiname.lower() == vorlage_pfad.name.lower()), None)
            bk_name = (meta_match.briefkopf_dateiname if meta_match else "").strip()
            if bk_name:
                cand_bk = self.docx_briefkopf_verzeichnis(erstellen=True) / bk_name
                if cand_bk.exists() and cand_bk.is_file():
                    briefkopf_pfad = cand_bk

        erzeuge_docx_mit_briefkopf(
            vorlage_pfad,
            ziel_pfad,
            variablen,
            briefkopf_pfad=briefkopf_pfad,
        )

        bem_aufgeloest = ersetze_variablen_im_text((bemerkung or "").strip(), variablen).strip()
        if bem_aufgeloest:
            try:
                self.dateibeschreibung_speichern("Dokumente", f"{jahr}/{nr}", dateiname, bem_aufgeloest)
            except Exception:
                pass
            ordner_siu_path = self.cfg.akte_ordner_siu_pfad(f"{jahr}/{nr}")
            ordner_cp = read_ini_safe(ordner_siu_path)
            if not ordner_cp.has_section("DateiBemerkung"):
                ordner_cp.add_section("DateiBemerkung")
            ordner_cp.set("DateiBemerkung", dateiname, bem_aufgeloest)
            write_ini_cp1252(ordner_siu_path, ordner_cp)

        return ziel_pfad

    def _email_vorlagen_pfad(self) -> Path:
        from si_core.email_vorlagen import ermittle_email_vorlagen_pfad
        lokal_pfad = getattr(self.siu, "pfad_lokal", None)
        if lokal_pfad:
            return ermittle_email_vorlagen_pfad(Path(lokal_pfad))
        return ermittle_email_vorlagen_pfad(self.cfg.pfad_lokal)

    @staticmethod
    def _default_email_vorlagen() -> dict[str, dict[str, str]]:
        from si_core.email_vorlagen import default_email_vorlagen
        return default_email_vorlagen()

    @staticmethod
    def _unescape_vorlagen_text(roh_text: str) -> str:
        from si_core.email_vorlagen import unescape_vorlagen_text
        return unescape_vorlagen_text(roh_text)

    @staticmethod
    def _escape_vorlagen_text(text: str) -> str:
        from si_core.email_vorlagen import escape_vorlagen_text
        return escape_vorlagen_text(text)

    def email_vorlagen_laden(self) -> dict[str, dict[str, str]]:
        from si_core.email_vorlagen import lade_email_vorlagen
        return lade_email_vorlagen(self._email_vorlagen_pfad())

    def email_vorlagen_speichern(self, vorlagen: dict[str, dict[str, str]]) -> Path:
        from si_core.email_vorlagen import speichere_email_vorlagen
        return speichere_email_vorlagen(self._email_vorlagen_pfad(), vorlagen)

    @staticmethod
    def ermittle_beteiligten_emails(beteiligter: BeteiligterEintrag | None) -> list[tuple[str, str]]:
        from si_core.email_vorlagen import ermittle_adress_emails
        if beteiligter is None:
            return []
        return ermittle_adress_emails(beteiligter.adresse_daten or {})


    def ermittle_akten_emails(self, akte: AktenDetail | None) -> list[tuple[str, str, str]]:
        """Sammelt alle E-Mailadressen der Beteiligten einer Akte (Label, Adresse, Quelle)."""
        from si_core.email_vorlagen import ermittle_adress_emails

        if akte is None:
            return []
        ergebnis: list[tuple[str, str, str]] = []
        gesehen: set[str] = set()
        for kat in self.KATEGORIEN:
            for bet in akte.beteiligte.get(kat, []):
                quelle = f"{kat} #{bet.slot}"
                for label, addr in ermittle_adress_emails(bet.adresse_daten or {}):
                    low = addr.lower()
                    if low in gesehen:
                        continue
                    gesehen.add(low)
                    ergebnis.append((label, addr, quelle))
        return ergebnis

    @classmethod
    def ermittle_beteiligten_email(cls, beteiligter: BeteiligterEintrag | None) -> str:
        alle = cls.ermittle_beteiligten_emails(beteiligter)
        return alle[0][1] if alle else ""

    def email_text_aufbereiten(
        self,
        vorlage_inhalt: str,
        akte: AktenDetail,
        beteiligter: BeteiligterEintrag | None,
    ) -> str:
        from si_core.email_vorlagen import bereite_email_text_auf
        adr = beteiligter.adresse_daten if beteiligter else {}
        jahr, nr = split_aktenzeichen(akte.az)
        cloud_zugang = lade_akten_cloud_zugang(self.cfg.effektives_netz_verzeichnis, jahr, nr)
        cloud_link = (
            cloud_zugang.mandant_url
            or cloud_zugang.nutzer_akte_url
            or cloud_zugang.basis_url
            or ""
        ).strip()
        cloud_passwort = (cloud_zugang.mandant_passwort or "").strip()
        return bereite_email_text_auf(
            vorlage_inhalt,
            adr,
            az=akte.az,
            rubrum=akte.rubrum,
            referat=akte.referat,
            sachbearbeiter=akte.sachbearbeiter,
            sachbearbeiter_kuerzel=akte.sachbearbeiter_kuerzel,
            rolle=(beteiligter.rolle if beteiligter else "") or "",
            zeichen=(beteiligter.zeichen if beteiligter else "") or "",
            fremdes_rubrum=(beteiligter.fremdes_rubrum if beteiligter else "") or "",
            kategorie=(beteiligter.kategorie if beteiligter else "") or "",
            cloud_link=cloud_link,
            cloud_passwort=cloud_passwort,
        )

    def recherche_ziele_laden(self) -> list[dict[str, str]]:
        ziele: list[dict[str, str]] = []
        rech_file = self.cfg.effektives_netz_verzeichnis / "recherche.siu"

        if rech_file.exists():
            cp = read_ini_safe(rech_file)
            for sec in cp.sections():
                if sec.lower() == "allgemein":
                    continue
                name = get_ini_ci(cp, sec, "Name", get_ini_ci(cp, sec, "Titel", sec)).strip()
                ziel = get_ini_ci(cp, sec, "Ziel", get_ini_ci(cp, sec, "Url", "")).strip()
                if name and ziel:
                    ziele.append({"name": name, "ziel": ziel})

        if not ziele:
            netz_cp = self._netz_cp()
            if netz_cp.has_section("Recherche"):
                for key, val in netz_cp.items("Recherche"):
                    if key.strip() and val.strip():
                        ziele.append({"name": key.strip(), "ziel": val.strip()})

        return ziele

    def _recherche_ziele_speichern(self, ziele: list[dict[str, str]]) -> Path:
        if self.cfg.offline_modus:
            raise RuntimeError("Recherche-Ziele können im Offlinemodus nicht geändert werden.")
        rech_file = self.cfg.effektives_netz_verzeichnis / "recherche.siu"
        cp = read_ini_safe(rech_file)
        for sec in list(cp.sections()):
            if sec.lower() != "allgemein":
                cp.remove_section(sec)
        if not cp.has_section("Allgemein"):
            cp.add_section("Allgemein")
        cp.set("Allgemein", "Anzahl", str(len(ziele)))
        for idx, item in enumerate(ziele, start=1):
            sec = f"Ziel{idx}"
            cp.add_section(sec)
            cp.set(sec, "Name", item["name"])
            cp.set(sec, "Ziel", item["ziel"])
        write_ini_cp1252(rech_file, cp)
        return rech_file

    def recherche_ziel_hinzufuegen(self, name: str, ziel: str) -> Path:
        if self.cfg.offline_modus:
            raise RuntimeError("Recherche-Ziele können im Offlinemodus nicht geändert werden.")
        name_clean = (name or "").strip()
        ziel_clean = (ziel or "").strip()
        if not name_clean or not ziel_clean:
            raise ValueError("Bitte sowohl einen Namen als auch ein Ziel (URL oder Programm) angeben.")

        ziele = self.recherche_ziele_laden()
        ziele.append({"name": name_clean, "ziel": ziel_clean})
        return self._recherche_ziele_speichern(ziele)

    def recherche_ziel_aktualisieren(self, index: int, name: str, ziel: str) -> Path:
        if self.cfg.offline_modus:
            raise RuntimeError("Recherche-Ziele können im Offlinemodus nicht geändert werden.")
        name_clean = (name or "").strip()
        ziel_clean = (ziel or "").strip()
        if not name_clean or not ziel_clean:
            raise ValueError("Bitte sowohl einen Namen als auch ein Ziel (URL oder Programm) angeben.")

        ziele = self.recherche_ziele_laden()
        if not (0 <= index < len(ziele)):
            raise IndexError("Ungültiger Recherche-Eintrag.")

        ziele[index] = {"name": name_clean, "ziel": ziel_clean}
        return self._recherche_ziele_speichern(ziele)

    def recherche_ziel_verschieben(self, index: int, richtung: int) -> int:
        if self.cfg.offline_modus:
            raise RuntimeError("Recherche-Ziele können im Offlinemodus nicht geändert werden.")
        ziele = self.recherche_ziele_laden()
        neu_index = index + richtung
        if not (0 <= index < len(ziele)) or not (0 <= neu_index < len(ziele)):
            return index
        ziele[index], ziele[neu_index] = ziele[neu_index], ziele[index]
        self._recherche_ziele_speichern(ziele)
        return neu_index

    def recherche_ziel_aufbereiten(self, ziel_roh: str, suchbegriff: str = "", az: str = "", rubrum: str = "") -> str:
        text = (ziel_roh or "").strip()
        ersetzungen = {
            "{suchbegriff}": suchbegriff.strip(),
            "{az}": az.strip(),
            "{rubrum}": rubrum.strip(),
        }
        for platzhalter, wert in ersetzungen.items():
            if platzhalter in text:
                if text.lower().startswith(("http://", "https://")):
                    text = text.replace(platzhalter, urllib.parse.quote_plus(wert))
                else:
                    text = text.replace(platzhalter, wert)
        return text

    def _eml_index(self) -> EmlImportIndex:
        idx_pfad = self.cfg.effektives_netz_verzeichnis / "Akten" / "_eml_import_index.json"
        return EmlImportIndex(idx_pfad)

    def eml_konflikt_pruefen(self, eml_pfad: Path) -> tuple[GeparsteEml, list[dict[str, Any]]]:
        parsed = parse_eml_datei(Path(eml_pfad))
        konflikte = self._eml_index().finde_konflikte(parsed.sha256, parsed.message_id)
        return parsed, konflikte

    def eml_in_akte_uebernehmen(
        self,
        eml_pfad: Path,
        ziel_az: str,
        konflikt_aktion: str = "umbenennen",
        posteingang_anlegen: bool = True,
        verschieben_quelle: bool = False,
    ) -> dict[str, Any]:
        quell_pfad = Path(eml_pfad)
        if not quell_pfad.exists() or not quell_pfad.is_file():
            raise FileNotFoundError(f"EML-Datei nicht gefunden: {quell_pfad}")

        jahr, nr = split_aktenzeichen(ziel_az)
        if not jahr or not nr:
            raise ValueError(f"Ungültiges Ziel-Aktenzeichen: {ziel_az}")

        parsed, konflikte = self.eml_konflikt_pruefen(quell_pfad)
        aktion = (konflikt_aktion or "umbenennen").strip().lower()
        if konflikte and aktion == "ueberspringen":
            return {
                "status": "uebersprungen",
                "az": f"{jahr}/{nr}",
                "message_id": parsed.message_id,
                "sha256": parsed.sha256,
                "konflikte": konflikte,
                "dateien": [],
            }

        ziel_dir = self.cfg.effektives_netz_verzeichnis / "Akten" / "Akte" / jahr / nr
        ziel_dir.mkdir(parents=True, exist_ok=True)

        basis_stem = bereinige_eml_dateiname(parsed.betreff or quell_pfad.stem)
        zeit_prefix = datetime.now().strftime("%y%m%d_%H%M%S")
        eml_ziel_name = f"Mail_{zeit_prefix}_{basis_stem}.eml"
        eml_ziel = ziel_dir / eml_ziel_name

        if eml_ziel.exists():
            if aktion == "ersetzen":
                eml_ziel.unlink()
            else:
                zaehler = 1
                while (ziel_dir / f"Mail_{zeit_prefix}_{basis_stem}_{zaehler}.eml").exists():
                    zaehler += 1
                eml_ziel = ziel_dir / f"Mail_{zeit_prefix}_{basis_stem}_{zaehler}.eml"

        shutil.copy2(str(quell_pfad), str(eml_ziel))
        gespeicherte: list[str] = [str(eml_ziel)]

        for anhang in parsed.anhaenge:
            anh_name = anhang.dateiname or "Anhang"
            anh_ziel = ziel_dir / anh_name
            if anh_ziel.exists():
                if aktion == "ersetzen":
                    anh_ziel.unlink()
                else:
                    stem = anh_ziel.stem
                    ext = anh_ziel.suffix
                    idx = 1
                    while (ziel_dir / f"{stem}_{idx}{ext}").exists():
                        idx += 1
                    anh_ziel = ziel_dir / f"{stem}_{idx}{ext}"
            anh_ziel.write_bytes(anhang.daten)
            gespeicherte.append(str(anh_ziel))

        self._eml_index().registriere(f"{jahr}/{nr}", parsed, gespeicherte)

        posteingang_id: int | None = None
        if posteingang_anlegen and self.wv_repo is not None:
            now = datetime.now()
            txt = f"E-Mail: {parsed.betreff or quell_pfad.stem} (von {parsed.absender or 'unbekannt'})".strip()
            eintrag = WiedervorlageEintrag(
                id=0,
                aktenzeichen=f"{jahr}/{nr}",
                datum=now,
                datum_serial=datum_zu_wv_serial(now),
                text=txt[:240],
                typ="Posteingang",
                sterne=3,
            )
            gespeichert = self.wv_repo.speichere(eintrag, is_new=True)
            posteingang_id = getattr(gespeichert, "id", None)

        if verschieben_quelle and quell_pfad.exists():
            try:
                quell_pfad.unlink()
            except OSError:
                pass

        return {
            "status": "importiert",
            "az": f"{jahr}/{nr}",
            "message_id": parsed.message_id,
            "sha256": parsed.sha256,
            "betreff": parsed.betreff,
            "absender": parsed.absender,
            "erkanntes_az": parsed.erkanntes_az,
            "konflikte": konflikte,
            "dateien": gespeicherte,
            "posteingang_id": posteingang_id,
        }

    def mail_eingang_verzeichnis(self) -> Path:
        return self.cfg.effektives_netz_verzeichnis / "MailEingang"

    def mail_eingang_importiert_verzeichnis(self) -> Path:
        return self.mail_eingang_verzeichnis() / "_Importiert"

    def liste_mail_eingang(self) -> list[Path]:
        eingang = self.mail_eingang_verzeichnis()
        if not eingang.exists() or not eingang.is_dir():
            return []
        dateien = [
            p for p in eingang.iterdir()
            if p.is_file() and p.suffix.lower() == ".eml"
        ]
        dateien.sort(key=lambda p: (p.stat().st_mtime, p.name.lower()), reverse=True)
        return dateien

    def eml_aus_eingang_uebernehmen(
        self,
        eml_pfad: Path,
        ziel_az: str,
        konflikt_aktion: str = "umbenennen",
        posteingang_anlegen: bool = True,
        nach_import_verschieben: bool = True,
    ) -> dict[str, Any]:
        ergebnis = self.eml_in_akte_uebernehmen(
            eml_pfad=eml_pfad,
            ziel_az=ziel_az,
            konflikt_aktion=konflikt_aktion,
            posteingang_anlegen=posteingang_anlegen,
            verschieben_quelle=False,
        )
        if nach_import_verschieben and ergebnis.get("status") in ("importiert", "uebersprungen"):
            ziel_ordner = self.mail_eingang_importiert_verzeichnis()
            ziel_ordner.mkdir(parents=True, exist_ok=True)
            dst = ziel_ordner / Path(eml_pfad).name
            if dst.exists():
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                dst = ziel_ordner / f"{Path(eml_pfad).stem}_{ts}{Path(eml_pfad).suffix}"
            try:
                shutil.move(str(eml_pfad), str(dst))
                ergebnis["archiv_pfad"] = str(dst)
            except OSError:
                pass
        return ergebnis
