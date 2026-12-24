# -*- coding: utf-8 -*-
r"""
Gemeinsamer Daten-, Schema- und Offline-Baustein fuer Wiedervorlagen und Fristen (si_core).
Verwaltet WiedervorlageEintrag, FristenConfig, die Schema-Pruefung/-Reparatur fuer
public.wiedervorlagen, das WiedervorlagenRepository (PostgreSQL) sowie den
SQLite-freien WiedervorlagenOfflineStore. Die alte Notizfunktion ist entfernt;
Notizen mit Wiedervorlage-Code ('wv:DDMMYY') werden über NotizenRepository bereitgestellt.
"""
from __future__ import annotations

import calendar
from collections.abc import Iterable
import json
import os
import socket
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .db_repo import DbConfig
from .notizen_repo import NotizFristEintrag, NotizenRepository
from .siu_io import (
    OLE_EPOCH,
    SiuManager,
    get_ini_ci,
    get_int_flexible,
    get_special_folder_26,
    parse_cx_serial_datum,
    read_ini_safe,
    write_ini_cp1252,
)

_PSYCOPG_MODULE: Any = None
_PSYCOPG_SQL_MODULE: Any = None
_PSYCOPG_LOADED = False
_STICHTAG_CACHE: dict[tuple[str, int, date], datetime] = {}


def _get_psycopg() -> tuple[Any, Any]:
    global _PSYCOPG_MODULE, _PSYCOPG_SQL_MODULE, _PSYCOPG_LOADED
    if not _PSYCOPG_LOADED:
        _PSYCOPG_LOADED = True
        try:
            import psycopg as _pg
            from psycopg import sql as _pg_sql

            _PSYCOPG_MODULE = _pg
            _PSYCOPG_SQL_MODULE = _pg_sql
        except ImportError:
            _PSYCOPG_MODULE = None
            _PSYCOPG_SQL_MODULE = None
    return _PSYCOPG_MODULE, _PSYCOPG_SQL_MODULE


WV_TYPEN: tuple[str, ...] = (
    "Abrechnen",
    "Posteingang",
    "Notfrist",
    "Sonstiges",
    "Vorfrist",
    "Wiedervorlage",
    "Zahlung",
)

WV_FRIST_TYPEN: set[str] = {"notfrist", "frist", "vorfrist"}

WV_TYP_SYMBOLE: dict[str, str] = {
    "notfrist": "🚨",
    "frist": "⏳",
    "vorfrist": "⏰",
    "wiedervorlage": "📌",
    "posteingang": "📥",
    "abrechnen": "🧾",
    "zahlung": "💶",
    "sonstiges": "📎",
}

STANDARD_ARCHIV_MONATE: int = 12
STANDARD_ARCHIV_TAGE: int = 365

WIEDERVORLAGEN_SPALTEN: list[tuple[str, str]] = [
    ("id", "INTEGER PRIMARY KEY"),
    ("aktenzeichen", "TEXT NOT NULL"),
    ("datum", "TIMESTAMP"),
    ("datum_serial", "TEXT"),
    ("erledigt", "TIMESTAMP"),
    ("erledigt_serial", "TEXT"),
    ("text", "TEXT"),
    ("erledigungsvermerk", "TEXT"),
    ("typ", "TEXT"),
    ("sterne", "INTEGER DEFAULT 0"),
    ("notiz_pfad", "TEXT"),
    ("caldav_uid", "TEXT"),
    ("caldav_etag", "TEXT"),
    ("sync_uuid", "TEXT"),
    ("updated_at", "TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP"),
]

WIEDERVORLAGEN_CREATE_SQL = """
    CREATE TABLE IF NOT EXISTS public.wiedervorlagen (
        id INTEGER PRIMARY KEY,
        aktenzeichen TEXT NOT NULL,
        datum TIMESTAMP,
        datum_serial TEXT,
        erledigt TIMESTAMP,
        erledigt_serial TEXT,
        text TEXT,
        erledigungsvermerk TEXT,
        typ TEXT,
        sterne INTEGER DEFAULT 0,
        notiz_pfad TEXT,
        caldav_uid TEXT,
        caldav_etag TEXT,
        sync_uuid TEXT,
        updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
    );
"""

WIEDERVORLAGEN_INDEX_SQL: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_wv_aktenzeichen ON public.wiedervorlagen (aktenzeichen);",
    "CREATE INDEX IF NOT EXISTS idx_wv_az_norm ON public.wiedervorlagen (LOWER(TRIM(aktenzeichen)));",
    "CREATE INDEX IF NOT EXISTS idx_wv_datum ON public.wiedervorlagen (datum);",
    "CREATE INDEX IF NOT EXISTS idx_wv_erledigt ON public.wiedervorlagen (erledigt);",
    "CREATE INDEX IF NOT EXISTS idx_wv_offen_datum ON public.wiedervorlagen (datum, id) WHERE erledigt IS NULL AND COALESCE(TRIM(erledigt_serial), '') = '';",
    "CREATE INDEX IF NOT EXISTS idx_wv_erledigt_datum ON public.wiedervorlagen (erledigt DESC, datum DESC) WHERE erledigt IS NOT NULL;",
)


def schreibe_offene_wv_markdown_datei(
    pfad_netz: Path,
    aktenzeichen: str,
    alle_eintraege: list[Any],
    zeitpunkt: datetime | None = None,
) -> Path | None:
    """Abwärtskompatible Schnittstelle für si_core.__init__ (alte WV-Markdown-Ausgabe deaktiviert)."""
    return None


def _erstelle_wiedervorlagen_indizes(cur: Any) -> None:
    for sql_stmt in WIEDERVORLAGEN_INDEX_SQL:
        cur.execute(sql_stmt)


def pg_repariere_wiedervorlagen_schema(
    cfg: DbConfig, db_name: str, neu_anlegen: bool = False
) -> tuple[bool, list[str]]:
    """Prüft und repariert (oder erstellt neu) das Schema von public.wiedervorlagen in PostgreSQL."""
    pg_mod, pg_sql = _get_psycopg()
    if pg_mod is None or pg_sql is None:
        return False, ["Das Paket 'psycopg' ist nicht installiert."]

    target_db = db_name or cfg.pg_dbname or "sokoiur_adressen"
    meldungen: list[str] = []
    try:
        with pg_mod.connect(
            host=cfg.pg_host,
            port=cfg.pg_port,
            dbname=target_db,
            user=cfg.pg_user,
            password=cfg.pg_password,
            sslmode=cfg.pg_sslmode or "prefer",
            connect_timeout=2,
        ) as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '5s';")
                if neu_anlegen:
                    cur.execute("DROP TABLE IF EXISTS public.wiedervorlagen CASCADE;")
                    cur.execute(WIEDERVORLAGEN_CREATE_SQL)
                    meldungen.append("Tabelle 'public.wiedervorlagen' (Fristen) wurde komplett neu erstellt.")
                else:
                    cur.execute("SELECT to_regclass('public.wiedervorlagen') IS NOT NULL;")
                    vorhanden = bool((cur.fetchone() or [False])[0])
                    if not vorhanden:
                        cur.execute(WIEDERVORLAGEN_CREATE_SQL)
                        meldungen.append("Tabelle 'wiedervorlagen' (Fristen) wurde in PostgreSQL angelegt.")
                    else:
                        cur.execute(
                            """
                            SELECT LOWER(column_name)
                            FROM information_schema.columns
                            WHERE table_schema = 'public' AND table_name = 'wiedervorlagen';
                            """
                        )
                        vorhandene_spalten = {str(r[0]) for r in cur.fetchall()}
                        ergaenzte: list[str] = []
                        for col_name, col_type in WIEDERVORLAGEN_SPALTEN:
                            if col_name.lower() not in vorhandene_spalten:
                                add_type = "INTEGER" if col_type.upper().startswith("INTEGER") else col_type
                                cur.execute(
                                    pg_sql.SQL("ALTER TABLE public.wiedervorlagen ADD COLUMN IF NOT EXISTS {} {}").format(
                                        pg_sql.Identifier(col_name),
                                        pg_sql.SQL(add_type),
                                    )
                                )
                                ergaenzte.append(col_name)
                        if ergaenzte:
                            meldungen.append(
                                "Fehlende Spalten in 'public.wiedervorlagen' ergänzt: " + ", ".join(ergaenzte)
                            )
                        else:
                            meldungen.append("Schema von 'public.wiedervorlagen' (Fristen) ist vollständig.")

                _erstelle_wiedervorlagen_indizes(cur)
                cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_wv_sync_uuid ON public.wiedervorlagen (sync_uuid);")
            conn.commit()
        return True, meldungen
    except Exception as exc_wv:
        return False, [f"Schema-Prüfung 'public.wiedervorlagen' fehlgeschlagen: {exc_wv}"]


def datum_zu_wv_serial(dt: datetime | date | None) -> str:
    if dt is None:
        return ""
    _, ser = parse_cx_serial_datum(dt)
    return ser


def wv_serial_zu_datum(val: Any) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        return (OLE_EPOCH + timedelta(days=fval)) if fval > 0 else None
    dt, _ = parse_cx_serial_datum(val)
    return dt


def parse_wv_datum_flexibel(val: Any) -> tuple[datetime | None, str]:
    if val is None:
        return None, ""
    if isinstance(val, str) and not val.strip():
        return None, ""
    return parse_cx_serial_datum(val)


@dataclass
class WiedervorlageEintrag:
    id: int
    aktenzeichen: str
    datum: datetime | None = None
    datum_serial: str = ""
    erledigt: datetime | None = None
    erledigt_serial: str = ""
    text: str = ""
    erledigungsvermerk: str = ""
    typ: str = "Wiedervorlage"
    sterne: int = 0
    notiz_pfad: str = ""
    sync_uuid: str = ""
    ist_notiz_vermerk: bool = False
    kategorie: str = ""

    @property
    def anzeige_bezug(self) -> str:
        kat = (self.kategorie or "").strip()
        if kat:
            return kat
        return (self.aktenzeichen or "").strip()

    @property
    def ist_erledigt(self) -> bool:
        return self.erledigt is not None or bool((self.erledigt_serial or "").strip())

    def to_dict(self) -> dict[str, Any]:
        d_ser = (self.datum_serial or "").strip() or datum_zu_wv_serial(self.datum)
        e_ser = (self.erledigt_serial or "").strip() or datum_zu_wv_serial(self.erledigt)
        return {
            "Id": int(self.id),
            "Aktenzeichen": (self.aktenzeichen or "").strip(),
            "Kategorie": (self.kategorie or "").strip(),
            "Datum": d_ser,
            "Erledigt": e_ser,
            "Text": self.text or "",
            "Erledigungsvermerk": self.erledigungsvermerk or "",
            "Typ": (self.typ or "Wiedervorlage").strip(),
            "sterne": int(self.sterne or 0),
            "notiz_pfad": self.notiz_pfad or "",
            "sync_uuid": self.sync_uuid or "",
            "_datum_dt": self.datum,
            "_erledigt_dt": self.erledigt,
        }

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> WiedervorlageEintrag:
        low = {str(k).lower(): v for k, v in row.items()}
        raw_id = low.get("id")
        try:
            rec_id = int(round(float(str(raw_id).replace(",", ".").strip())))
        except (TypeError, ValueError):
            rec_id = 0

        az = str(low.get("aktenzeichen") or low.get("az") or "").strip()
        kategorie = str(low.get("kategorie") or "").strip()

        raw_datum = low.get("datum_serial") if low.get("datum_serial") not in (None, "") else low.get("datum")
        if raw_datum in (None, "") and low.get("_datum_dt"):
            raw_datum = low.get("_datum_dt")
        dt_datum, ser_datum = parse_wv_datum_flexibel(raw_datum)
        if not ser_datum and isinstance(low.get("datum"), str) and low["datum"].strip():
            ser_datum = low["datum"].strip()

        raw_erl = low.get("erledigt_serial") if low.get("erledigt_serial") not in (None, "") else low.get("erledigt")
        if raw_erl in (None, "") and low.get("_erledigt_dt"):
            raw_erl = low.get("_erledigt_dt")
        dt_erl, ser_erl = parse_wv_datum_flexibel(raw_erl)
        if not ser_erl and isinstance(low.get("erledigt"), str) and low["erledigt"].strip():
            ser_erl = low["erledigt"].strip()

        txt = str(low.get("text") or "")
        verm = str(low.get("erledigungsvermerk") or "")
        typ = str(low.get("typ") or "Wiedervorlage").strip() or "Wiedervorlage"

        try:
            sterne = max(0, min(5, int(low.get("sterne") or 0)))
        except (TypeError, ValueError):
            sterne = 0

        notiz_pfad = str(low.get("notiz_pfad") or "")
        sync_uuid = str(low.get("sync_uuid") or "").strip()

        return cls(
            id=rec_id,
            aktenzeichen=az,
            datum=dt_datum,
            datum_serial=ser_datum,
            erledigt=dt_erl,
            erledigt_serial=ser_erl,
            text=txt,
            erledigungsvermerk=verm,
            typ=typ,
            sterne=sterne,
            notiz_pfad=notiz_pfad,
            sync_uuid=sync_uuid,
            ist_notiz_vermerk=bool(notiz_pfad),
            kategorie=kategorie,
        )


@dataclass
class FristenConfig:
    pg_dbname: str = "sokoiur_adressen"
    mdb_spiegel_aktiv: bool = False
    notizen_ordner_rel: str = "Akten/Notizen"
    standard_typen: list[str] = field(default_factory=lambda: list(WV_TYPEN))
    nur_postgres: bool = True
    archiv_erledigt_monate: int = STANDARD_ARCHIV_MONATE
    archiv_erledigt_tage: int = STANDARD_ARCHIV_TAGE


def lade_fristen_config(
    siu: SiuManager,
    db_cfg: DbConfig,
    nur_postgres: bool = True,
) -> FristenConfig:
    netz_cp = (
        siu.read_netz_config()
        if hasattr(siu, "read_netz_config")
        else read_ini_safe(siu.pfad_netz / "netz.siu")
    )
    lokal_cp = read_ini_safe(siu.lokal_siu_path)

    def _get(sec: str, opt: str, fb: str = "") -> str:
        v_lokal_fs = get_ini_ci(lokal_cp, "Fristens", opt, "")
        if v_lokal_fs != "":
            return v_lokal_fs
        v_netz = get_ini_ci(netz_cp, sec, opt, "")
        if v_netz != "":
            return v_netz
        return get_ini_ci(lokal_cp, sec, opt, fb)

    fristen_db = _get("PostgreSQL", "FristenDatenbank", "").strip() or (db_cfg.pg_dbname or "sokoiur_adressen")
    notizen_rel = _get("Fristen", "NotizenOrdner", "Akten/Notizen").strip() or "Akten/Notizen"
    typen_raw = _get("Fristen", "StandardTypen", "").strip()
    if typen_raw:
        typen = [t.strip() for t in typen_raw.split(",") if t.strip()]
    else:
        typen = list(WV_TYPEN)

    archiv_monate = STANDARD_ARCHIV_MONATE
    monate_raw = _get("Fristen", "ArchivErledigtMonate", "").strip()
    if monate_raw:
        try:
            archiv_monate = max(1, min(120, int(monate_raw)))
        except ValueError:
            archiv_monate = STANDARD_ARCHIV_MONATE

    archiv_tage = STANDARD_ARCHIV_TAGE
    archiv_raw = _get("Fristen", "ArchivErledigtTage", "").strip()
    if archiv_raw:
        try:
            archiv_tage = max(30, int(archiv_raw))
        except ValueError:
            archiv_tage = STANDARD_ARCHIV_TAGE

    return FristenConfig(
        pg_dbname=fristen_db,
        mdb_spiegel_aktiv=False,
        notizen_ordner_rel=notizen_rel,
        standard_typen=typen,
        nur_postgres=True,
        archiv_erledigt_monate=archiv_monate,
        archiv_erledigt_tage=archiv_tage,
    )


def standard_archiv_stichtag_monate(monate: int = STANDARD_ARCHIV_MONATE) -> datetime:
    """Berechnet den Stichtag (00:00:00) exakt `monate` Kalender-Monate vor heute."""
    m_cnt = max(1, int(monate or STANDARD_ARCHIV_MONATE))
    heute = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    cache_key = ("monate", m_cnt, heute.date())
    cached = _STICHTAG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    monat_gesamt = (heute.year * 12 + (heute.month - 1)) - m_cnt
    ziel_jahr = monat_gesamt // 12
    ziel_monat = (monat_gesamt % 12) + 1
    max_tag = calendar.monthrange(ziel_jahr, ziel_monat)[1]
    res = heute.replace(year=ziel_jahr, month=ziel_monat, day=min(heute.day, max_tag))
    _STICHTAG_CACHE[cache_key] = res
    return res


def standard_archiv_stichtag(archiv_tage: int = STANDARD_ARCHIV_TAGE) -> datetime:
    """Berechnet den Stichtag für nicht-archivierte erledigte Fristen (heute minus archiv_tage)."""
    tage = max(1, int(archiv_tage or STANDARD_ARCHIV_TAGE))
    heute = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    cache_key = ("tage", tage, heute.date())
    cached = _STICHTAG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    res = heute - timedelta(days=tage)
    _STICHTAG_CACHE[cache_key] = res
    return res


def _ermittle_erledigt_stichtag(
    erledigt_ab_datum: datetime | date | None = None,
    archiv_monate: int | None = None,
    archiv_tage: int | None = None,
    fristen_cfg: FristenConfig | None = None,
) -> datetime:
    if isinstance(erledigt_ab_datum, datetime):
        return erledigt_ab_datum
    if isinstance(erledigt_ab_datum, date):
        return datetime(erledigt_ab_datum.year, erledigt_ab_datum.month, erledigt_ab_datum.day)
    if archiv_monate is not None:
        return standard_archiv_stichtag_monate(archiv_monate)
    if archiv_tage is not None:
        return standard_archiv_stichtag(archiv_tage)
    if fristen_cfg is not None and getattr(fristen_cfg, "archiv_erledigt_monate", None):
        return standard_archiv_stichtag_monate(fristen_cfg.archiv_erledigt_monate)
    return standard_archiv_stichtag_monate(STANDARD_ARCHIV_MONATE)


def ist_eintrag_im_erledigt_zeitraum(
    item: WiedervorlageEintrag,
    stichtag: datetime,
) -> bool:
    """Prüft, ob ein Eintrag offen ist oder als erledigt innerhalb des Zeitraums ab `stichtag` liegt."""
    if not item.ist_erledigt:
        return True
    if item.erledigt is not None:
        return item.erledigt >= stichtag
    if item.erledigt_serial:
        dt_e, _ = parse_wv_datum_flexibel(item.erledigt_serial)
        if dt_e is not None:
            return dt_e >= stichtag
    if item.datum is not None:
        return item.datum >= stichtag
    return False


def hat_zukuenftige_wv_fuer_akte(
    eintraege: Iterable[WiedervorlageEintrag],
    aktenzeichen: str,
    *,
    ausschliessen_id: int | None = None,
    referenz_zeit: datetime | None = None,
) -> bool:
    """Prüft, ob für das Aktenzeichen mindestens eine offene WV/Frist in der Zukunft liegt."""
    az_norm = (aktenzeichen or "").strip().lower()
    if not az_norm:
        return False
    ref_dt = referenz_zeit or datetime.now()
    for it in eintraege:
        if it.ist_notiz_vermerk or it.ist_erledigt:
            continue
        if ausschliessen_id is not None and int(it.id) == int(ausschliessen_id):
            continue
        if (it.aktenzeichen or "").strip().lower() != az_norm:
            continue
        if it.datum is not None and it.datum > ref_dt:
            return True
    return False


def berechne_erledigungs_score(
    item: WiedervorlageEintrag,
    *,
    verschiebe_count: int = 0,
    referenz_zeit: datetime | None = None,
) -> tuple[str, int]:
    """
    Liefert (bucket, score) für den Modus 'Erledigung'.
    Höherer Score = dringender.
    """
    now = referenz_zeit or datetime.now()
    heute_ende = now.replace(hour=23, minute=59, second=59, microsecond=999999)
    woche_ende = heute_ende + timedelta(days=7)
    typ_low = (item.typ or "").strip().lower()
    sterne = max(0, min(5, int(item.sterne or 0)))

    score = sterne * 12 + min(5, max(0, int(verschiebe_count))) * 18
    if typ_low == "notfrist":
        score += 240
    elif typ_low in WV_FRIST_TYPEN:
        score += 130
    elif typ_low == "zahlung":
        score += 95
    elif typ_low == "posteingang":
        score += 75
    elif item.ist_notiz_vermerk:
        score += 40
    else:
        score += 65

    dt = item.datum
    if item.ist_notiz_vermerk:
        bucket = "notiz_wv"
        if dt is not None and dt < now:
            score += 60
    elif dt is None:
        bucket = "naechste_tage"
    elif dt < now:
        bucket = "ueberfaellig"
        tage_ueber = min(90, max(1, int((now - dt).total_seconds() // 86400) + 1))
        score += 220 + tage_ueber * 3
    elif dt <= heute_ende:
        bucket = "heute"
        score += 160
    elif dt <= woche_ende:
        bucket = "naechste_tage"
        tage_bis = max(1, int((dt - now).total_seconds() // 86400) + 1)
        score += max(10, 80 - tage_bis * 8)
    else:
        bucket = "spaeter"

    return bucket, score


def baue_erledigung_queue(
    eintraege: Iterable[WiedervorlageEintrag],
    *,
    verschiebe_counts: dict[str, int] | None = None,
    referenz_zeit: datetime | None = None,
) -> list[dict[str, Any]]:
    """Baut eine priorisierte Abarbeitungs-Queue für offene Einträge und Notiz-WV."""
    now = referenz_zeit or datetime.now()
    counts = verschiebe_counts or {}
    bucket_rank = {
        "ueberfaellig": 0,
        "heute": 1,
        "naechste_tage": 2,
        "notiz_wv": 3,
        "spaeter": 4,
    }
    rows: list[dict[str, Any]] = []
    for it in eintraege:
        if it.ist_erledigt and not it.ist_notiz_vermerk:
            continue
        key = str(it.sync_uuid or it.id)
        v_cnt = int(counts.get(key) or counts.get(str(it.id)) or 0)
        bucket, score = berechne_erledigungs_score(it, verschiebe_count=v_cnt, referenz_zeit=now)
        rows.append(
            {
                "item": it,
                "bucket": bucket,
                "score": score,
                "verschiebe_count": v_cnt,
            }
        )
    rows.sort(
        key=lambda r: (
            bucket_rank.get(str(r["bucket"]), 9),
            -int(r["score"]),
            r["item"].datum or datetime.max,
            int(r["item"].id),
        )
    )
    return rows


class ErledigungStatsStore:
    """Lokale JSON-Persistenz für Tages-/Wochenziele, Streak, Verschiebegründe und -historie."""

    STANDARD_VERSCHIEBE_GRUENDE: tuple[str, ...] = (
        "Rücksprache Mandant",
        "Aktenlage unklar",
        "Fristverlängerung beantragt",
        "Nachrangig",
    )

    def __init__(self, stats_path: Path | None = None) -> None:
        base = get_special_folder_26() / "SokoIur"
        self.stats_path = stats_path or (base / "erledigung_stats.json")

    def _default_data(self) -> dict[str, Any]:
        return {
            "tagesziel": 10,
            "wochenziel": 45,
            "streak_tage": 0,
            "letzter_erfolg_tag": "",
            "tage": {},
            "verschiebungen": {},
            "verschiebe_gruende": {},
            "verschiebe_verlauf": [],
            "letzte_durchlaufzeit_sek": 0.0,
        }

    def laden(self) -> dict[str, Any]:
        default = self._default_data()
        if not self.stats_path.exists():
            return default
        try:
            raw = json.loads(self.stats_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return default
            for k, v in default.items():
                if k not in raw:
                    raw[k] = v
            if not isinstance(raw.get("tage"), dict):
                raw["tage"] = {}
            if not isinstance(raw.get("verschiebungen"), dict):
                raw["verschiebungen"] = {}
            if not isinstance(raw.get("verschiebe_gruende"), dict):
                raw["verschiebe_gruende"] = {}
            if not isinstance(raw.get("verschiebe_verlauf"), list):
                raw["verschiebe_verlauf"] = []
            return raw
        except Exception:
            return default

    def speichern(self, data: dict[str, Any]) -> None:
        try:
            self.stats_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.stats_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.stats_path)
        except Exception:
            pass

    def merke_verschiebe_grund(self, grund: str, *, inkrement: bool = False) -> dict[str, Any]:
        """Merkt einen Verschiebe-Grund (und inkrementiert optional den Zähler)."""
        g_clean = " ".join((grund or "").split()).strip()
        data = self.laden()
        if not g_clean:
            return data
        g_map = data["verschiebe_gruende"]
        cur = int(g_map.get(g_clean) or 0)
        g_map[g_clean] = cur + (1 if inkrement else 0)
        verlauf = data["verschiebe_verlauf"]
        if g_clean in verlauf:
            verlauf.remove(g_clean)
        verlauf.insert(0, g_clean)
        data["verschiebe_verlauf"] = verlauf[:30]
        self.speichern(data)
        return data

    def vorgeschlagene_verschiebe_gruende(self, limit: int = 20) -> list[str]:
        """Liefert gemerkte Verschiebe-Gründe (zuletzt/häufigst genutzt) plus Standardvorlagen."""
        data = self.laden()
        g_map = data.get("verschiebe_gruende") if isinstance(data.get("verschiebe_gruende"), dict) else {}
        verlauf = data.get("verschiebe_verlauf") if isinstance(data.get("verschiebe_verlauf"), list) else []

        ordered: list[str] = []
        seen: set[str] = set()

        for g in verlauf:
            gs = str(g or "").strip()
            if gs and gs.lower() not in seen:
                seen.add(gs.lower())
                ordered.append(gs)

        for g, _cnt in sorted(g_map.items(), key=lambda kv: -int(kv[1] or 0)):
            gs = str(g or "").strip()
            if gs and gs.lower() not in seen:
                seen.add(gs.lower())
                ordered.append(gs)

        for g in self.STANDARD_VERSCHIEBE_GRUENDE:
            if g.lower() not in seen:
                seen.add(g.lower())
                ordered.append(g)

        return ordered[: max(1, int(limit))]

    def setze_ziele(self, tagesziel: int, wochenziel: int) -> dict[str, Any]:
        data = self.laden()
        data["tagesziel"] = max(1, min(500, int(tagesziel)))
        data["wochenziel"] = max(1, min(2500, int(wochenziel)))
        self.speichern(data)
        return data

    def registriere_erstellung(
        self,
        item: WiedervorlageEintrag,
        *,
        zeitpunkt: datetime | None = None,
    ) -> dict[str, Any]:
        now = zeitpunkt or datetime.now()
        tag_key = now.strftime("%Y-%m-%d")
        data = self.laden()
        tage = data["tage"]
        entry = tage.get(tag_key) if isinstance(tage.get(tag_key), dict) else {}
        entry["erstellt"] = int(entry.get("erstellt") or 0) + 1
        tage[tag_key] = entry
        self.speichern(data)
        return data

    def registriere_erstellung(
        self,
        item: WiedervorlageEintrag,
        *,
        zeitpunkt: datetime | None = None,
    ) -> dict[str, Any]:
        now = zeitpunkt or datetime.now()
        tag_key = now.strftime("%Y-%m-%d")
        data = self.laden()
        tage = data["tage"]
        entry = tage.get(tag_key) if isinstance(tage.get(tag_key), dict) else {}
        entry["erstellt"] = int(entry.get("erstellt") or 0) + 1
        tage[tag_key] = entry
        self.speichern(data)
        return data

    def registriere_erledigung(
        self,
        item: WiedervorlageEintrag,
        *,
        dauer_sek: float = 0.0,
        zeitpunkt: datetime | None = None,
    ) -> dict[str, Any]:
        now = zeitpunkt or datetime.now()
        tag_key = now.strftime("%Y-%m-%d")
        data = self.laden()
        tage = data["tage"]
        entry = tage.get(tag_key) if isinstance(tage.get(tag_key), dict) else {}
        erledigt_cnt = int(entry.get("erledigt") or 0) + 1
        notfrist_cnt = int(entry.get("notfristen") or 0) + (
            1 if (item.typ or "").strip().lower() == "notfrist" else 0
        )
        wv_cnt = int(entry.get("wv") or 0) + (
            0 if (item.typ or "").strip().lower() == "notfrist" else 1
        )
        dauer_sum = float(entry.get("dauer_sek_sum") or 0.0) + max(0.0, float(dauer_sek))
        entry.update(
            {
                "erledigt": erledigt_cnt,
                "notfristen": notfrist_cnt,
                "wv": wv_cnt,
                "dauer_sek_sum": round(dauer_sum, 2),
            }
        )
        tage[tag_key] = entry

        ziel = int(data.get("tagesziel") or 10)
        if erledigt_cnt >= ziel and data.get("letzter_erfolg_tag") != tag_key:
            gestern = (now - timedelta(days=1)).strftime("%Y-%m-%d")
            if data.get("letzter_erfolg_tag") == gestern:
                data["streak_tage"] = int(data.get("streak_tage") or 0) + 1
            else:
                data["streak_tage"] = 1
            data["letzter_erfolg_tag"] = tag_key

        if dauer_sek > 0:
            data["letzte_durchlaufzeit_sek"] = round(float(dauer_sek), 1)
        self.speichern(data)
        return data

    def registriere_verschiebung(
        self,
        item: WiedervorlageEintrag,
        grund: str = "",
        zeitpunkt: datetime | None = None,
    ) -> dict[str, Any]:
        now = zeitpunkt or datetime.now()
        tag_key = now.strftime("%Y-%m-%d")
        item_key = str(item.sync_uuid or item.id)
        data = self.laden()

        v_map = data["verschiebungen"]
        v_map[item_key] = int(v_map.get(item_key) or 0) + 1

        g_clean = " ".join((grund or "").split()).strip() or "ohne Angabe"
        g_map = data["verschiebe_gruende"]
        g_map[g_clean] = int(g_map.get(g_clean) or 0) + 1

        verlauf = data["verschiebe_verlauf"]
        if g_clean in verlauf:
            verlauf.remove(g_clean)
        verlauf.insert(0, g_clean)
        data["verschiebe_verlauf"] = verlauf[:30]

        tage = data["tage"]
        entry = tage.get(tag_key) if isinstance(tage.get(tag_key), dict) else {}
        entry["verschoben"] = int(entry.get("verschoben") or 0) + 1
        tage[tag_key] = entry

        self.speichern(data)
        return data

    def zusammenfassung(self, referenz_zeit: datetime | None = None) -> dict[str, Any]:
        now = referenz_zeit or datetime.now()
        data = self.laden()
        tage = data.get("tage") if isinstance(data.get("tage"), dict) else {}
        tag_key = now.strftime("%Y-%m-%d")
        heute = tage.get(tag_key) if isinstance(tage.get(tag_key), dict) else {}

        montag = (now - timedelta(days=now.weekday())).date()
        sonntag = montag + timedelta(days=6)
        woche_erstellt = 0
        woche_erledigt = 0
        woche_notfristen = 0
        woche_wv = 0
        woche_verschoben = 0
        woche_dauer = 0.0
        for k, v in tage.items():
            if not isinstance(v, dict):
                continue
            try:
                d_k = datetime.strptime(str(k), "%Y-%m-%d").date()
            except ValueError:
                continue
            if montag <= d_k <= sonntag:
                woche_erstellt += int(v.get("erstellt") or 0)
                woche_erledigt += int(v.get("erledigt") or 0)
                woche_notfristen += int(v.get("notfristen") or 0)
                woche_wv += int(v.get("wv") or 0)
                woche_verschoben += int(v.get("verschoben") or 0)
                woche_dauer += float(v.get("dauer_sek_sum") or 0.0)

        heute_erl = int(heute.get("erledigt") or 0)
        avg_sek = (woche_dauer / woche_erledigt) if woche_erledigt > 0 else 0.0
        return {
            "tag_datum": now.strftime("%d.%m.%Y"),
            "woche_von": montag.strftime("%d.%m.%Y"),
            "woche_bis": sonntag.strftime("%d.%m.%Y"),
            "heute_erstellt": int(heute.get("erstellt") or 0),
            "heute_erledigt": heute_erl,
            "heute_notfristen": int(heute.get("notfristen") or 0),
            "heute_wv": int(heute.get("wv") or 0),
            "heute_verschoben": int(heute.get("verschoben") or 0),
            "tagesziel": int(data.get("tagesziel") or 10),
            "woche_erstellt": woche_erstellt,
            "woche_erledigt": woche_erledigt,
            "woche_notfristen": woche_notfristen,
            "woche_wv": woche_wv,
            "woche_verschoben": woche_verschoben,
            "wochenziel": int(data.get("wochenziel") or 45),
            "streak_tage": int(data.get("streak_tage") or 0),
            "avg_durchlauf_sek": round(avg_sek, 1),
            "verschiebungen_map": data.get("verschiebungen") or {},
        }


def berechne_offene_wv_pro_akte(
    eintraege: Iterable[WiedervorlageEintrag],
    *,
    referenz_zeit: datetime | None = None,
) -> list[dict[str, Any]]:
    now = referenz_zeit or datetime.now()
    heute_date = now.date()

    agg: dict[str, dict[str, Any]] = {}
    for it in eintraege:
        if it.ist_erledigt:
            continue
        az_clean = (it.aktenzeichen or "").strip()
        if not az_clean:
            continue
        az_key = az_clean.lower()

        dt_val = it.datum
        if dt_val is None and (it.datum_serial or "").strip():
            dt_val, _ = parse_wv_datum_flexibel(it.datum_serial)

        ist_ueberfaellig = bool(dt_val is not None and dt_val.date() < heute_date)

        rec = agg.get(az_key)
        if rec is None:
            rec = {"aktenzeichen": az_clean, "offen": 0, "ueberfaellig": 0}
            agg[az_key] = rec
        rec["offen"] = int(rec["offen"]) + 1
        if ist_ueberfaellig:
            rec["ueberfaellig"] = int(rec["ueberfaellig"]) + 1

    rows = list(agg.values())
    rows.sort(
        key=lambda r: (
            -int(r["ueberfaellig"]),
            -int(r["offen"]),
            str(r["aktenzeichen"]).lower(),
        )
    )
    return rows


def berechne_offene_wv_pro_akte(
    eintraege: Iterable[WiedervorlageEintrag],
    *,
    referenz_zeit: datetime | None = None,
) -> list[dict[str, Any]]:
    now = referenz_zeit or datetime.now()
    heute_date = now.date()

    agg: dict[str, dict[str, Any]] = {}
    for it in eintraege:
        if it.ist_erledigt:
            continue
        az_clean = (it.aktenzeichen or "").strip()
        if not az_clean:
            continue
        az_key = az_clean.lower()

        dt_val = it.datum
        if dt_val is None and (it.datum_serial or "").strip():
            dt_val, _ = parse_wv_datum_flexibel(it.datum_serial)

        ist_ueberfaellig = bool(dt_val is not None and dt_val.date() < heute_date)

        rec = agg.get(az_key)
        if rec is None:
            rec = {"aktenzeichen": az_clean, "offen": 0, "ueberfaellig": 0}
            agg[az_key] = rec
        rec["offen"] = int(rec["offen"]) + 1
        if ist_ueberfaellig:
            rec["ueberfaellig"] = int(rec["ueberfaellig"]) + 1

    rows = list(agg.values())
    rows.sort(
        key=lambda r: (
            -int(r["ueberfaellig"]),
            -int(r["offen"]),
            str(r["aktenzeichen"]).lower(),
        )
    )
    return rows


class WiedervorlagenRepository:
    """PostgreSQL-Repository für Wiedervorlagen/Fristen (public.wiedervorlagen)."""

    CREATE_PG_SQL = WIEDERVORLAGEN_CREATE_SQL

    def __init__(
        self,
        siu: SiuManager,
        db_cfg: DbConfig,
        fristen_cfg: FristenConfig | None = None,
        nur_postgres: bool = True,
    ) -> None:
        self.siu = siu
        self.db_cfg = db_cfg
        self.fristen_cfg = fristen_cfg or lade_fristen_config(siu, db_cfg, nur_postgres=True)
        self.fristen_cfg.nur_postgres = True
        self.fristen_cfg.mdb_spiegel_aktiv = False
        self._ablage_cache: dict[str, tuple[bool, float]] = {}
        self._rubrum_cache: dict[str, tuple[str, float]] = {}
        self._schema_geprueft_key: tuple[str, int, str] | None = None

    @property
    def nur_postgres(self) -> bool:
        return True

    @property
    def spiegel_aktiv(self) -> bool:
        return False

    def ist_online_erreichbar(self, timeout_sek: float = 2.0) -> tuple[bool, str]:
        host = (self.db_cfg.pg_host or "").strip()
        port = int(self.db_cfg.pg_port or 5432)
        if not host:
            return False, "Kein PostgreSQL-Host konfiguriert."
        try:
            with socket.create_connection((host, port), timeout=max(0.2, float(timeout_sek))):
                pass
            return True, f"PostgreSQL ({host}:{port}) erreichbar."
        except OSError as exc:
            return False, f"PostgreSQL ({host}:{port}) nicht erreichbar: {exc}"

    def _connect_pg(self, timeout_sek: float = 2.0):
        pg_mod, _ = _get_psycopg()
        if pg_mod is None:
            raise RuntimeError("Das Paket 'psycopg' ist nicht installiert.")
        return pg_mod.connect(
            host=self.db_cfg.pg_host,
            port=self.db_cfg.pg_port,
            dbname=self.fristen_cfg.pg_dbname or self.db_cfg.pg_dbname or "sokoiur_adressen",
            user=self.db_cfg.pg_user,
            password=self.db_cfg.pg_password,
            sslmode=self.db_cfg.pg_sslmode,
            connect_timeout=max(1, int(round(float(timeout_sek)))),
        )

    def ensure_postgres_schema(self, force: bool = False) -> None:
        target_db = self.fristen_cfg.pg_dbname or self.db_cfg.pg_dbname or "sokoiur_adressen"
        cache_key = (str(self.db_cfg.pg_host or ""), int(self.db_cfg.pg_port or 5432), target_db)
        if not force and self._schema_geprueft_key == cache_key:
            return
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute(self.CREATE_PG_SQL)
                _erstelle_wiedervorlagen_indizes(cur)
            conn.commit()
        self._schema_geprueft_key = cache_key

    def naechste_wv_id_holen_und_erhoehen(self) -> int:
        self.siu.reload()
        max_db_id = self._ermittle_max_pg_id()
        siu_id = 0
        netz_file = self.siu.pfad_netz / "netz.siu"
        try:
            if str(self.siu.pfad_netz) not in ("", ".") and netz_file.parent.exists():
                cp = read_ini_safe(netz_file)
                siu_id = get_int_flexible(cp, "Wiedervorlagen", "ID", 0)
                neue_id = max(siu_id + 1, max_db_id + 1, 1)
                if not cp.has_section("Wiedervorlagen"):
                    cp.add_section("Wiedervorlagen")
                cp.set("Wiedervorlagen", "ID", str(neue_id))
                write_ini_cp1252(netz_file, cp)
                return neue_id
        except Exception:
            pass
        return max(siu_id + 1, max_db_id + 1, 1)

    def _ermittle_max_pg_id(self) -> int:
        pg_mod, _ = _get_psycopg()
        if pg_mod is None or not self.db_cfg.pg_host:
            return 0
        try:
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('public.wiedervorlagen') IS NOT NULL;")
                    if bool((cur.fetchone() or [False])[0]):
                        cur.execute("SELECT COALESCE(MAX(id), 0) FROM public.wiedervorlagen;")
                        r = cur.fetchone()
                        if r and r[0] is not None:
                            return int(r[0])
        except Exception:
            pass
        return 0

    @staticmethod
    def _baue_rows_zu_eintraegen(cur: Any) -> list[WiedervorlageEintrag]:
        cols = [d.name for d in (cur.description or [])]
        return [
            WiedervorlageEintrag.from_dict({cols[i]: r[i] for i in range(len(cols))})
            for r in cur.fetchall()
        ]

    def zaehle_gesamt_und_offen(self) -> tuple[int, int]:
        """Liefert (gesamt_anzahl, offene_anzahl) aus PostgreSQL ohne Datentransfer."""
        self.ensure_postgres_schema()
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        COUNT(*)::INT,
                        COUNT(*) FILTER (
                            WHERE erledigt IS NULL AND COALESCE(TRIM(erledigt_serial), '') = ''
                        )::INT
                    FROM public.wiedervorlagen;
                    """
                )
                row = cur.fetchone()
                if not row:
                    return 0, 0
                return int(row[0] or 0), int(row[1] or 0)

    def lade_alle(
        self,
        *,
        nur_offen: bool = False,
        erledigt_ab_datum: datetime | date | None = None,
        include_archiv: bool = True,
        archiv_monate: int | None = None,
        archiv_tage: int | None = None,
        az_filter: str = "",
        limit: int | None = None,
    ) -> list[WiedervorlageEintrag]:
        self.ensure_postgres_schema()
        where_clauses: list[str] = []
        params: list[Any] = []

        offen_expr = "(erledigt IS NULL AND COALESCE(TRIM(erledigt_serial), '') = '')"

        if nur_offen:
            where_clauses.append(offen_expr)
        elif not include_archiv or erledigt_ab_datum is not None or archiv_monate is not None:
            stichtag = _ermittle_erledigt_stichtag(
                erledigt_ab_datum=erledigt_ab_datum,
                archiv_monate=archiv_monate,
                archiv_tage=archiv_tage,
                fristen_cfg=self.fristen_cfg,
            )
            where_clauses.append(
                f"({offen_expr} OR erledigt >= %s OR (erledigt IS NULL AND datum >= %s))"
            )
            params.extend([stichtag, stichtag])

        az_clean = (az_filter or "").strip()
        if az_clean:
            where_clauses.append("LOWER(TRIM(aktenzeichen)) LIKE %s")
            params.append(f"%{az_clean.lower()}%")

        sql_parts = [
            """
            SELECT id, aktenzeichen, datum, datum_serial, erledigt, erledigt_serial,
                   text, erledigungsvermerk, typ, sterne, notiz_pfad, sync_uuid
            FROM public.wiedervorlagen
            """
        ]
        if where_clauses:
            sql_parts.append("WHERE " + " AND ".join(where_clauses))
        sql_parts.append("ORDER BY COALESCE(datum, TIMESTAMP '9999-12-31') ASC, id ASC")
        if limit is not None and int(limit) > 0:
            sql_parts.append("LIMIT %s")
            params.append(int(limit))
        sql_query = "\n".join(sql_parts) + ";"

        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute(sql_query, tuple(params))
                return self._baue_rows_zu_eintraegen(cur)

    def lade_fuer_akte(
        self,
        aktenzeichen: str,
        *,
        nur_offen: bool = False,
        erledigt_ab_datum: datetime | date | None = None,
        include_archiv: bool = True,
        archiv_monate: int | None = None,
        archiv_tage: int | None = None,
    ) -> list[WiedervorlageEintrag]:
        az_clean = (aktenzeichen or "").strip()
        if not az_clean:
            return []
        self.ensure_postgres_schema()

        where_clauses: list[str] = ["LOWER(TRIM(aktenzeichen)) = LOWER(TRIM(%s))"]
        params: list[Any] = [az_clean]
        offen_expr = "(erledigt IS NULL AND COALESCE(TRIM(erledigt_serial), '') = '')"

        if nur_offen:
            where_clauses.append(offen_expr)
        elif not include_archiv or erledigt_ab_datum is not None or archiv_monate is not None:
            stichtag = _ermittle_erledigt_stichtag(
                erledigt_ab_datum=erledigt_ab_datum,
                archiv_monate=archiv_monate,
                archiv_tage=archiv_tage,
                fristen_cfg=self.fristen_cfg,
            )
            where_clauses.append(
                f"({offen_expr} OR erledigt >= %s OR (erledigt IS NULL AND datum >= %s))"
            )
            params.extend([stichtag, stichtag])

        sql_query = (
            "SELECT id, aktenzeichen, datum, datum_serial, erledigt, erledigt_serial, "
            "text, erledigungsvermerk, typ, sterne, notiz_pfad, sync_uuid "
            "FROM public.wiedervorlagen "
            "WHERE " + " AND ".join(where_clauses) +
            " ORDER BY COALESCE(datum, TIMESTAMP '9999-12-31') ASC, id ASC;"
        )
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute(sql_query, tuple(params))
                return self._baue_rows_zu_eintraegen(cur)

    def speichere(self, item: WiedervorlageEintrag, is_new: bool = False) -> WiedervorlageEintrag:
        rec = WiedervorlageEintrag.from_dict(item.to_dict())
        if is_new or rec.id <= 0:
            rec.id = self.naechste_wv_id_holen_und_erhoehen()
        if not rec.sync_uuid:
            rec.sync_uuid = f"wv-{rec.id}-{uuid.uuid4().hex[:8]}"

        if not rec.datum_serial and rec.datum is not None:
            rec.datum_serial = datum_zu_wv_serial(rec.datum)
        if not rec.erledigt_serial and rec.erledigt is not None:
            rec.erledigt_serial = datum_zu_wv_serial(rec.erledigt)

        self.ensure_postgres_schema()
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.wiedervorlagen (
                        id, aktenzeichen, datum, datum_serial, erledigt, erledigt_serial,
                        text, erledigungsvermerk, typ, sterne, notiz_pfad, sync_uuid
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        aktenzeichen = EXCLUDED.aktenzeichen,
                        datum = EXCLUDED.datum,
                        datum_serial = EXCLUDED.datum_serial,
                        erledigt = EXCLUDED.erledigt,
                        erledigt_serial = EXCLUDED.erledigt_serial,
                        text = EXCLUDED.text,
                        erledigungsvermerk = EXCLUDED.erledigungsvermerk,
                        typ = EXCLUDED.typ,
                        sterne = EXCLUDED.sterne,
                        notiz_pfad = EXCLUDED.notiz_pfad,
                        updated_at = CURRENT_TIMESTAMP;
                    """,
                    (
                        rec.id,
                        rec.aktenzeichen,
                        rec.datum,
                        rec.datum_serial,
                        rec.erledigt,
                        rec.erledigt_serial,
                        rec.text,
                        rec.erledigungsvermerk,
                        rec.typ,
                        rec.sterne,
                        rec.notiz_pfad,
                        rec.sync_uuid,
                    ),
                )
            conn.commit()
        return rec

    def loesche(self, wv_id: int) -> None:
        wid = int(wv_id)
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM public.wiedervorlagen WHERE id = %s;", (wid,))
            conn.commit()

    def ist_akte_abgelegt(self, aktenzeichen: str) -> bool:
        az = (aktenzeichen or "").strip()
        if not az:
            return False

        now_ts = time.monotonic()
        cached = self._ablage_cache.get(az.lower())
        if cached and (now_ts - cached[1]) < 30.0:
            return cached[0]

        abgelegt = False
        pg_mod, _ = _get_psycopg()
        if pg_mod is not None and self.db_cfg.pg_host:
            try:
                with self._connect_pg() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT to_regclass('public.akten') IS NOT NULL;")
                        if bool((cur.fetchone() or [False])[0]):
                            cur.execute(
                                'SELECT "ablagedat" FROM public.akten WHERE TRIM("az") = %s LIMIT 1;',
                                (az,),
                            )
                            row = cur.fetchone()
                            if row and row[0] is not None and str(row[0]).strip() != "":
                                abgelegt = True
            except Exception:
                pass

        self._ablage_cache[az.lower()] = (abgelegt, now_ts)
        return abgelegt

    def rubrum_fuer_akte(self, aktenzeichen: str) -> str:
        az = (aktenzeichen or "").strip()
        if not az:
            return ""
        res = self.rubrum_fuer_akten_batch([az])
        return res.get(az.lower(), "")

    def rubrum_fuer_akten_batch(self, aktenzeichen_liste: Iterable[str]) -> dict[str, str]:
        now_ts = time.monotonic()
        ergebnis: dict[str, str] = {}
        zu_laden: list[str] = []
        gesehen: set[str] = set()

        for raw_az in aktenzeichen_liste:
            az = (raw_az or "").strip()
            if not az:
                continue
            key = az.lower()
            if key in gesehen:
                continue
            gesehen.add(key)
            cached = self._rubrum_cache.get(key)
            if cached and (now_ts - cached[1]) < 300.0:
                ergebnis[key] = cached[0]
            else:
                zu_laden.append(az)

        if not zu_laden:
            return ergebnis

        pg_mod, _ = _get_psycopg()
        if pg_mod is not None and self.db_cfg.pg_host:
            try:
                with self._connect_pg() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT to_regclass('public.akten') IS NOT NULL;")
                        if bool((cur.fetchone() or [False])[0]):
                            cur.execute(
                                'SELECT TRIM("az"), COALESCE("rubrum", \'\') FROM public.akten WHERE TRIM("az") = ANY(%s);',
                                (zu_laden,),
                            )
                            for r_az, r_rub in cur.fetchall():
                                k = str(r_az or "").strip().lower()
                                v = str(r_rub or "").strip()
                                if k:
                                    ergebnis[k] = v
                                    self._rubrum_cache[k] = (v, now_ts)
            except Exception:
                pass

        for az in zu_laden:
            k = az.lower()
            if k not in ergebnis:
                ergebnis[k] = ""
                self._rubrum_cache[k] = ("", now_ts)

        return ergebnis


class WiedervorlagenOfflineStore:
    """SQLite-freier Offline-Store für Wiedervorlagen (Offline-PostgreSQL & OfflinePgJournal)."""

    TABLE_NAME = "wiedervorlagen"

    def __init__(self, siu: SiuManager, cache: Any | None = None) -> None:
        self.siu = siu
        self.cache = cache

    @property
    def sqlite_path(self) -> Path:
        from .siu_io import get_offline_pg_journal_path
        return get_offline_pg_journal_path(self.siu)

    def _fristen_start_cache_path(self) -> Path:
        from .siu_io import get_special_folder_26
        return get_special_folder_26() / "SokoIur" / "fristen_cache.json"

    def _lade_aus_fristen_start_cache(self) -> list[WiedervorlageEintrag]:
        try:
            cache_path = self._fristen_start_cache_path()
            if not cache_path.exists():
                return []
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            return [WiedervorlageEintrag.from_dict(row) for row in raw if isinstance(row, dict)]
        except Exception:
            return []

    def _aktualisiere_fristen_start_cache_mit_items(self, items: list[WiedervorlageEintrag]) -> None:
        if not items:
            return
        try:
            cache_path = self._fristen_start_cache_path()
            existing = self._lade_aus_fristen_start_cache()
            by_id: dict[int, WiedervorlageEintrag] = {it.id: it for it in existing if it.id != 0}
            for it in items:
                if it.id != 0:
                    by_id[it.id] = it
            merged = list(by_id.values())
            merged.sort(key=lambda x: (x.datum or datetime.max, x.id))
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = [it.to_dict() for it in merged]
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
            tmp.replace(cache_path)
        except Exception:
            pass

    def checkout_from_items(self, items: list[WiedervorlageEintrag]) -> int:
        self._aktualisiere_fristen_start_cache_mit_items(items)
        return len(items)

    def lade_alle(
        self,
        *,
        nur_offen: bool = False,
        erledigt_ab_datum: datetime | date | None = None,
        include_archiv: bool = True,
        archiv_monate: int | None = None,
        archiv_tage: int | None = None,
    ) -> list[WiedervorlageEintrag]:
        return self.lade_alle_offline(
            nur_offen=nur_offen,
            erledigt_ab_datum=erledigt_ab_datum,
            include_archiv=include_archiv,
            archiv_monate=archiv_monate,
            archiv_tage=archiv_tage,
        )

    def lade_alle_offline(
        self,
        fristen_cfg: FristenConfig | None = None,
        *,
        nur_offen: bool = False,
        erledigt_ab_datum: datetime | date | None = None,
        include_archiv: bool = True,
        archiv_monate: int | None = None,
        archiv_tage: int | None = None,
    ) -> list[WiedervorlageEintrag]:
        from .db_repo import baue_offline_pg_db_config, pruefe_offline_pg_verfuegbar
        from .siu_io import ist_offline_pg_konfiguriert

        items: list[WiedervorlageEintrag] = []
        pg_geladen = False

        try:
            if ist_offline_pg_konfiguriert(self.siu):
                off_ok, _, _ = pruefe_offline_pg_verfuegbar(self.siu, timeout_sek=1.2)
                if off_ok:
                    off_db_cfg = baue_offline_pg_db_config(self.siu, mdb_spiegel_aktiv=False)
                    off_f_cfg = fristen_cfg or lade_fristen_config(self.siu, off_db_cfg, nur_postgres=True)
                    if off_f_cfg.pg_dbname:
                        off_db_cfg.pg_dbname = off_f_cfg.pg_dbname
                    off_repo = WiedervorlagenRepository(self.siu, off_db_cfg, off_f_cfg, nur_postgres=True)
                    items = off_repo.lade_alle(
                        nur_offen=nur_offen,
                        erledigt_ab_datum=erledigt_ab_datum,
                        include_archiv=include_archiv,
                        archiv_monate=archiv_monate,
                        archiv_tage=archiv_tage,
                    )
                    pg_geladen = True
        except Exception:
            pg_geladen = False

        if not pg_geladen or not items:
            cache_items = self._lade_aus_fristen_start_cache()
            if cache_items:
                if not pg_geladen:
                    items = cache_items
                else:
                    by_id = {it.id for it in items}
                    for c_it in cache_items:
                        if c_it.id not in by_id:
                            items.append(c_it)

        if nur_offen:
            items = [x for x in items if not x.ist_erledigt]
        elif not include_archiv or erledigt_ab_datum is not None or archiv_monate is not None:
            stichtag = _ermittle_erledigt_stichtag(
                erledigt_ab_datum=erledigt_ab_datum,
                archiv_monate=archiv_monate,
                archiv_tage=archiv_tage,
                fristen_cfg=fristen_cfg,
            )
            items = [x for x in items if ist_eintrag_im_erledigt_zeitraum(x, stichtag)]

        items.sort(key=lambda x: (x.datum or datetime.max, x.id))
        return items

    def lade_fuer_akte_offline(
        self,
        aktenzeichen: str,
        fristen_cfg: FristenConfig | None = None,
        *,
        nur_offen: bool = False,
        erledigt_ab_datum: datetime | date | None = None,
        include_archiv: bool = True,
        archiv_monate: int | None = None,
        archiv_tage: int | None = None,
    ) -> list[WiedervorlageEintrag]:
        az_low = (aktenzeichen or "").strip().lower()
        if not az_low:
            return []
        alle = self.lade_alle_offline(
            fristen_cfg=fristen_cfg,
            nur_offen=nur_offen,
            erledigt_ab_datum=erledigt_ab_datum,
            include_archiv=include_archiv,
            archiv_monate=archiv_monate,
            archiv_tage=archiv_tage,
        )
        return [x for x in alle if (x.aktenzeichen or "").strip().lower() == az_low]

    def speichere_offline(
        self,
        item: WiedervorlageEintrag,
        is_new: bool = False,
        aktualisiere_siu_flag: bool = True,
    ) -> WiedervorlageEintrag:
        from .db_repo import offline_pg_schreiben_und_stagen

        rec = WiedervorlageEintrag.from_dict(item.to_dict())
        wid = int(rec.id or 0)
        if is_new or wid <= 0:
            wid = -int(time.time() % 1_000_000) or -1
            rec.id = wid
        if not rec.sync_uuid:
            rec.sync_uuid = f"wv-off-{abs(wid)}-{uuid.uuid4().hex[:6]}"
        payload = {
            "id": wid,
            "aktenzeichen": rec.aktenzeichen,
            "datum": rec.datum,
            "datum_serial": rec.datum_serial,
            "erledigt": rec.erledigt,
            "erledigt_serial": rec.erledigt_serial,
            "text": rec.text,
            "erledigungsvermerk": rec.erledigungsvermerk,
            "typ": rec.typ,
            "sterne": rec.sterne,
            "notiz_pfad": rec.notiz_pfad,
            "sync_uuid": rec.sync_uuid,
        }
        offline_pg_schreiben_und_stagen(
            self.siu,
            tabelle="wiedervorlagen",
            pk_spalte="id",
            pk_wert=wid,
            operation="INSERT" if (is_new or wid < 0) else "UPDATE",
            payload=payload,
        )
        self._aktualisiere_fristen_start_cache_mit_items([rec])
        if aktualisiere_siu_flag:
            self.siu.set_offline_sync_ausstehend(True)
        return rec

    def loesche_offline(self, wv_id: int) -> None:
        from .db_repo import offline_pg_schreiben_und_stagen

        wid = int(wv_id)
        offline_pg_schreiben_und_stagen(
            self.siu,
            tabelle="wiedervorlagen",
            pk_spalte="id",
            pk_wert=wid,
            operation="DELETE",
            payload={"id": wid},
        )
        try:
            cache_path = self._fristen_start_cache_path()
            remaining = [it for it in self._lade_aus_fristen_start_cache() if it.id != wid]
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = [it.to_dict() for it in remaining]
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
            tmp.replace(cache_path)
        except Exception:
            pass
        self.siu.set_offline_sync_ausstehend(True)

    def pending_count(self) -> int:
        from .db_repo import OfflinePgJournal

        return sum(
            1
            for e in OfflinePgJournal(self.siu).offene_eintraege()
            if str(e.get("tabelle") or "").lower() == "wiedervorlagen"
        )

    def sync_pending_to_repo(self, repo: WiedervorlagenRepository) -> int:
        from .db_repo import OfflinePgJournal, synchronisiere_journal_nach_netz_pg

        jnl = OfflinePgJournal(self.siu)
        res = synchronisiere_journal_nach_netz_pg(repo.db_cfg, journal=jnl)
        return int(res.angewendet)


def standard_frist_datum_ein_monat(basis: datetime | date | None = None) -> datetime:
    """Berechnet kalendarisch +1 Monat mit Monatsende-Kappung (z. B. 31.01. -> 28.02./29.02.)."""
    if basis is None:
        dt_basis = datetime.now()
    elif isinstance(basis, datetime):
        dt_basis = basis
    elif isinstance(basis, date):
        dt_basis = datetime(basis.year, basis.month, basis.day)
    else:
        dt_basis = datetime.now()

    if dt_basis.month == 12:
        ziel_jahr = dt_basis.year + 1
        ziel_monat = 1
    else:
        ziel_jahr = dt_basis.year
        ziel_monat = dt_basis.month + 1

    max_tag = calendar.monthrange(ziel_jahr, ziel_monat)[1]
    ziel_tag = min(dt_basis.day, max_tag)
    return dt_basis.replace(year=ziel_jahr, month=ziel_monat, day=ziel_tag)


def finde_wv_typ_fuer_taste(
    taste: str,
    verfuegbare_typen: Iterable[str] | None = None,
) -> str | None:
    """Gibt den ersten Typ zurück, dessen Anfangsbuchstabe zu `taste` passt (case-insensitive)."""
    buchstabe = (taste or "").strip().lower()
    if len(buchstabe) != 1 or not buchstabe.isalpha():
        return None
    kandidaten = list(verfuegbare_typen) if verfuegbare_typen is not None else list(WV_TYPEN)
    for typ_wert in kandidaten:
        typ_clean = str(typ_wert or "").strip()
        if typ_clean and typ_clean[0].lower() == buchstabe:
            return typ_clean
    return None


__all__ = [
    "STANDARD_ARCHIV_MONATE",
    "STANDARD_ARCHIV_TAGE",
    "WIEDERVORLAGEN_INDEX_SQL",
    "ErledigungStatsStore",
    "berechne_offene_wv_pro_akte",
    "berechne_offene_wv_pro_akte",
    "baue_erledigung_queue",
    "berechne_erledigungs_score",
    "finde_wv_typ_fuer_taste",
    "hat_zukuenftige_wv_fuer_akte",
    "ist_eintrag_im_erledigt_zeitraum",
    "standard_archiv_stichtag",
    "standard_archiv_stichtag_monate",
    "standard_frist_datum_ein_monat",
    "FristenConfig",
    "NotizFristEintrag",
    "NotizenRepository",
    "WIEDERVORLAGEN_CREATE_SQL",
    "WIEDERVORLAGEN_SPALTEN",
    "WV_FRIST_TYPEN",
    "WV_TYPEN",
    "WV_TYP_SYMBOLE",
    "WiedervorlageEintrag",
    "WiedervorlagenOfflineStore",
    "WiedervorlagenRepository",
    "datum_zu_wv_serial",
    "lade_fristen_config",
    "parse_wv_datum_flexibel",
    "pg_repariere_wiedervorlagen_schema",
    "schreibe_offene_wv_markdown_datei",
    "wv_serial_zu_datum",
]
