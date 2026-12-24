# -*- coding: utf-8 -*-
r"""
Gemeinsamer Datenbank-, Schema- und Auswertungskern fuer SokoIur FibuEA (si_core).
Unterstuetzt PostgreSQL (Netzwerk-PG und Offline-PG) als primaeres SQL-Backend
(inkl. Schema-Pruefung/-Reparatur fuer public.aktenkonto) ohne SQLite-Cache.
"""
from __future__ import annotations

import shutil
import socket
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from .db_repo import DbConfig, OfflinePgJournal, offline_pg_schreiben_und_stagen, resolve_active_pg_config, synchronisiere_journal_nach_netz_pg
from .siu_io import OLE_EPOCH, SiuManager, get_ini_ci, parse_cx_serial_datum, read_ini_safe, write_ini_cp1252

try:
    import psycopg
    from psycopg import sql
except ImportError:
    psycopg = None
    sql = None

try:
    import pyodbc
except ImportError:
    pyodbc = None


AUSGESCHLOSSENE_GEGENKONTEN = (1203, 1361, 1780, 1790, 1800, 1890, 4000, 6000)

AKTENKONTO_SPALTEN: list[tuple[str, str]] = [
    ("id", "INTEGER PRIMARY KEY"),
    ("rechnungsnr", "TEXT"),
    ("gegenkonto", "INTEGER"),
    ("wert", "DATE"),
    ("betrag", "NUMERIC(14, 2)"),
    ("finanzkonto", "INTEGER"),
    ("ust", "NUMERIC(6, 2)"),
    ("azjahr", "INTEGER"),
    ("aznr", "INTEGER"),
    ("text", "TEXT"),
    ("sachbearbeit", "TEXT"),
    ("euumsatz", "INTEGER DEFAULT 0"),
    ("sync_uuid", "TEXT"),
    ("updated_at", "TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP"),
]

AKTENKONTO_PG_SPALTEN = AKTENKONTO_SPALTEN

AKTENKONTO_CREATE_SQL = """
    CREATE TABLE IF NOT EXISTS public.aktenkonto (
        id INTEGER PRIMARY KEY,
        rechnungsnr TEXT,
        gegenkonto INTEGER,
        wert DATE,
        betrag NUMERIC(14, 2),
        finanzkonto INTEGER,
        ust NUMERIC(6, 2),
        azjahr INTEGER,
        aznr INTEGER,
        text TEXT,
        sachbearbeit TEXT,
        euumsatz INTEGER DEFAULT 0,
        sync_uuid TEXT,
        updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
    );
"""


def pg_repariere_aktenkonto_schema(cfg: DbConfig, db_name: str, neu_anlegen: bool = False) -> tuple[bool, list[str]]:
    if psycopg is None or sql is None:
        return False, ["Das Paket 'psycopg' ist nicht installiert."]

    target_db = db_name or cfg.pg_dbname or "sokoiur_adressen"
    meldungen: list[str] = []
    try:
        with psycopg.connect(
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
                    cur.execute("DROP TABLE IF EXISTS public.aktenkonto CASCADE;")
                    cur.execute(AKTENKONTO_CREATE_SQL)
                    meldungen.append("Tabelle 'public.aktenkonto' (FibuEA) wurde komplett neu erstellt.")
                else:
                    cur.execute("SELECT to_regclass('public.aktenkonto') IS NOT NULL;")
                    vorhanden_tbl = bool((cur.fetchone() or [False])[0])
                    if not vorhanden_tbl:
                        cur.execute(AKTENKONTO_CREATE_SQL)
                        meldungen.append("Tabelle 'public.aktenkonto' (FibuEA) wurde in PostgreSQL angelegt.")
                    else:
                        cur.execute(
                            """
                            SELECT LOWER(column_name)
                            FROM information_schema.columns
                            WHERE table_schema = 'public' AND table_name = 'aktenkonto';
                            """
                        )
                        vorhandene_spalten = {str(r[0]) for r in cur.fetchall()}
                        ergaenzte: list[str] = []
                        for col_name, col_type in AKTENKONTO_SPALTEN:
                            if col_name.lower() not in vorhandene_spalten:
                                add_type = "INTEGER" if col_type.upper().startswith("INTEGER") else col_type
                                cur.execute(
                                    sql.SQL("ALTER TABLE public.aktenkonto ADD COLUMN IF NOT EXISTS {} {}").format(
                                        sql.Identifier(col_name),
                                        sql.SQL(add_type),
                                    )
                                )
                                ergaenzte.append(col_name)
                        if ergaenzte:
                            meldungen.append(
                                "Fehlende Spalten in 'public.aktenkonto' ergänzt: " + ", ".join(ergaenzte)
                            )
                        else:
                            meldungen.append("Schema von 'public.aktenkonto' (FibuEA) ist vollständig.")

                cur.execute("CREATE INDEX IF NOT EXISTS idx_aktenkonto_wert ON public.aktenkonto (wert);")
            conn.commit()
        return True, meldungen
    except Exception as exc_ak:
        return False, [f"Schema-Prüfung 'public.aktenkonto' fehlgeschlagen: {exc_ak}"]


@dataclass
class FibuBuchung:
    id: int
    rechnungs_nr: str
    konto: int
    fkonto: int
    buch_dat: date
    datum_str: str
    datum_wert: int
    az_jahr: int | None
    az_nr: int | None
    az_str: str
    text: str
    sachbearbeit: str
    betrag: float
    ust_satz: float
    eu_umsatz: int
    einnahme_netto: float | None
    ausgabe_netto: float | None
    ust_einnahme: float | None
    ust_ausgabe: float | None
    kategorie: str


@dataclass
class FibuSummen:
    anzahl: int = 0
    netto_einnahmen: float = 0.0
    netto_ausgaben: float = 0.0
    ust_einnahmen: float = 0.0
    ust_ausgaben: float = 0.0
    netto_saldo: float = 0.0
    ust_saldo: float = 0.0
    netto_jahr_hochrechnung: float = 0.0


def datum_zu_cx_serial(d: date) -> int:
    return (d - OLE_EPOCH.date()).days


def cx_serial_zu_datum(serial_val: int) -> date:
    return OLE_EPOCH.date() + timedelta(days=int(serial_val))


def parse_datum_flexibel(raw: Any, fallback: date | None = None) -> date:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    txt = str(raw or "").strip()
    if not txt:
        return fallback or date.today()
    try:
        num = int(round(float(txt.replace(",", "."))))
        if 20000 <= num <= 100000:
            return cx_serial_zu_datum(num)
    except ValueError:
        pass
    dt, _ = parse_cx_serial_datum(txt)
    return dt.date() if dt is not None else (fallback or date.today())


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (int, float)):
        return float(val)
    txt = str(val).strip().replace("€", "").strip()
    if not txt:
        return default
    if "," in txt and "." in txt:
        txt = txt.replace(".", "").replace(",", ".")
    elif "," in txt:
        txt = txt.replace(",", ".")
    try:
        return float(txt)
    except ValueError:
        return default


def _to_int(val: Any, default: int | None = None) -> int | None:
    if val is None:
        return default
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, int):
        return val
    txt = str(val).strip()
    if not txt:
        return default
    try:
        return int(round(float(txt.replace(",", "."))))
    except ValueError:
        return default


def _round2(val: float) -> float:
    return float(Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def format_de_betrag(val: float | None, mit_euro: bool = False) -> str:
    if val is None:
        return ""
    r = _round2(val)
    s = f"{r:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} €" if mit_euro else s


def parse_konten_zeilen(zeilen: list[str]) -> list[tuple[int, str, str]]:
    ergebnis: list[tuple[int, str, str]] = []
    for raw in zeilen:
        s = str(raw or "").strip()
        if not s or s.startswith("[") or s.startswith(";"):
            continue
        if "=" in s:
            left, right = s.split("=", 1)
            kto_txt = left.strip()
            bez_txt = right.strip()
        else:
            parts = s.split(None, 1)
            kto_txt = parts[0].strip()
            bez_txt = parts[1].strip() if len(parts) > 1 else ""
        if kto_txt.isdigit():
            kto_int = int(kto_txt)
            anzeige = f"{kto_txt} {bez_txt}".strip() if bez_txt else kto_txt
            ergebnis.append((kto_int, anzeige, bez_txt or anzeige))
    return ergebnis


def lade_db_config_aus_siu(siu: SiuManager, default_pg_db: str = "sokoiur_adressen") -> DbConfig:
    lokal_cp = read_ini_safe(siu.lokal_siu_path)
    netz_cp = siu.read_netz_config()

    def _get(sec: str, opt: str, fb: str = "") -> str:
        val = get_ini_ci(netz_cp, sec, opt, "")
        return val if val != "" else get_ini_ci(lokal_cp, sec, opt, fb)

    def _get_int(sec: str, opt: str, fb: int) -> int:
        raw = _get(sec, opt, "")
        if not raw:
            return fb
        try:
            return int(round(float(raw.replace(",", ".").strip())))
        except ValueError:
            return fb

    backend_raw = _get("Datenbank", "Backend", "postgres").lower()
    spiegel_raw = _get("Datenbank", "MdbSpiegelAktiv", "1").strip()
    fibu_pg_db = _get("PostgreSQL", "FibuDatenbank", "")
    pg_db = fibu_pg_db or _get("PostgreSQL", "Datenbank", default_pg_db) or default_pg_db

    return DbConfig(
        backend="postgres" if backend_raw in ("postgres", "postgresql", "pg") else "mdb",
        mdb_spiegel_aktiv=(spiegel_raw == "1"),
        pg_host=_get("PostgreSQL", "Host", ""),
        pg_port=_get_int("PostgreSQL", "Port", 5432),
        pg_dbname=pg_db,
        pg_user=_get("PostgreSQL", "Benutzer", ""),
        pg_password=_get("PostgreSQL", "Passwort", ""),
        pg_sslmode=_get("PostgreSQL", "SslMode", "prefer") or "prefer",
    )


class FibuRepository:
    """Repository fuer die Tabelle 'Aktenkonto' (Netzwerk-PG und Offline-PG ohne SQLite)."""

    def __init__(self, siu: SiuManager, db_cfg: DbConfig | None = None):
        self.siu = siu
        self.db_cfg = db_cfg or lade_db_config_aus_siu(siu)

    def _effective_pg(self) -> tuple[str, DbConfig]:
        return resolve_active_pg_config(self.siu, self.db_cfg)

    @property
    def netz_fibu_mdb_path(self) -> Path:
        return self.siu.pfad_netz / "fibu" / "Fibu.mdb"

    @property
    def lokal_fibu_mdb_path(self) -> Path:
        return self.siu.pfad_lokal / "Fibu.mdb"

    def ist_online_erreichbar(self, timeout_sek: float = 1.5) -> tuple[bool, str]:
        if self.db_cfg.backend == "postgres":
            _, eff_cfg = self._effective_pg()
            if not eff_cfg.pg_host:
                return False, "Kein PostgreSQL-Host konfiguriert"
            try:
                with socket.create_connection((eff_cfg.pg_host, eff_cfg.pg_port), timeout=timeout_sek):
                    return True, f"PostgreSQL ({eff_cfg.pg_host}:{eff_cfg.pg_port})"
            except OSError as exc:
                return False, f"PostgreSQL nicht erreichbar: {exc}"

        if self.netz_fibu_mdb_path.exists():
            return True, str(self.netz_fibu_mdb_path)
        if self.lokal_fibu_mdb_path.exists():
            return True, f"Lokaler Cache: {self.lokal_fibu_mdb_path}"
        return False, f"Fibu.mdb nicht gefunden unter {self.netz_fibu_mdb_path}"

    def _connect_pg(self):
        if psycopg is None:
            raise RuntimeError("Das Paket 'psycopg' ist nicht installiert.")
        _, eff_cfg = self._effective_pg()
        return psycopg.connect(
            host=eff_cfg.pg_host,
            port=eff_cfg.pg_port,
            dbname=eff_cfg.pg_dbname,
            user=eff_cfg.pg_user,
            password=eff_cfg.pg_password,
            sslmode=eff_cfg.pg_sslmode or "prefer",
            connect_timeout=3,
        )

    def _connect_mdb(self, mdb_path: Path, autocommit: bool = True):
        if pyodbc is None:
            raise RuntimeError("Das Paket 'pyodbc' ist nicht installiert.")
        drivers = [d for d in pyodbc.drivers() if "access" in d.lower()]
        if not drivers:
            drivers = ["Microsoft Access Driver (*.mdb, *.accdb)", "Microsoft Access Driver (*.mdb)"]
        last_err: Exception | None = None
        for drv in drivers:
            try:
                return pyodbc.connect(f"DRIVER={{{drv}}};DBQ={mdb_path};", autocommit=autocommit)
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"Access-ODBC-Treiber konnte '{mdb_path}' nicht oeffnen: {last_err}")

    def ensure_postgres_schema(self) -> None:
        if self.db_cfg.backend != "postgres" or psycopg is None or sql is None:
            return
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute(AKTENKONTO_CREATE_SQL)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_aktenkonto_wert ON public.aktenkonto (wert);")
            conn.commit()

    def _normalisiere_aktenkonto_zeile(self, row: dict[str, Any]) -> dict[str, Any] | None:
        ds_id = _to_int(row.get("id"), None)
        if ds_id is None:
            return None
        wert_raw = row.get("wert")
        wert_dt = parse_datum_flexibel(wert_raw, fallback=None) if wert_raw not in (None, "") else None
        sync_uuid = str(row.get("sync_uuid") or "").strip() or f"aktenkonto-{ds_id}"
        return {
            "id": ds_id,
            "rechnungsnr": str(row.get("rechnungsnr") or "").strip(),
            "gegenkonto": _to_int(row.get("gegenkonto"), 0) or 0,
            "wert": wert_dt,
            "betrag": _round2(_to_float(row.get("betrag"), 0.0)),
            "finanzkonto": _to_int(row.get("finanzkonto"), 0) or 0,
            "ust": _round2(_to_float(row.get("ust"), 0.0)),
            "azjahr": _to_int(row.get("azjahr"), None),
            "aznr": _to_int(row.get("aznr"), None),
            "text": str(row.get("text") or "").strip(),
            "sachbearbeit": str(row.get("sachbearbeit") or "").strip(),
            "euumsatz": _to_int(row.get("euumsatz"), 0) or 0,
            "sync_uuid": sync_uuid,
        }

    def _mdb_aktenkonto_spalten_map(self, mcur) -> dict[str, str]:
        mcur.execute("SELECT TOP 1 * FROM Aktenkonto")
        return {desc[0].lower(): desc[0] for desc in mcur.description}

    def synchronisiere_aktenkonto_mdb_sql(self, rueckwaerts_in_mdb: bool = True) -> dict[str, int]:
        stats = {"mdb_nach_pg": 0, "pg_nach_mdb": 0}
        if not self.db_cfg.mdb_spiegel_aktiv:
            return stats
        netz_mdb = self.netz_fibu_mdb_path
        if not netz_mdb.exists():
            return stats
        conn_mdb = self._connect_mdb(netz_mdb, autocommit=False)
        try:
            mcur = conn_mdb.cursor()
            mdb_cols = self._mdb_aktenkonto_spalten_map(mcur)
            feld_kandidaten: dict[str, tuple[str, ...]] = {
                "id": ("id",),
                "rechnungsnr": ("rechnungsnr", "rechnungs_nr", "rnr"),
                "gegenkonto": ("gegenkonto", "konto"),
                "wert": ("wert", "datum", "buchdat"),
                "betrag": ("betrag", "umsatz"),
                "finanzkonto": ("finanzkonto", "fkonto"),
                "ust": ("ust", "ustsatz", "ust_satz"),
                "azjahr": ("azjahr", "az_jahr"),
                "aznr": ("aznr", "az_nr"),
                "text": ("text", "buchungstext"),
                "sachbearbeit": ("sachbearbeit", "sachbearbeiter", "sb"),
                "euumsatz": ("euumsatz", "eu_umsatz", "eu"),
            }
            ausgewaehlt: dict[str, str] = {}
            for log_feld, kandidaten in feld_kandidaten.items():
                for kand in kandidaten:
                    if kand in mdb_cols:
                        ausgewaehlt[log_feld] = mdb_cols[kand]
                        break
            if "id" not in ausgewaehlt:
                raise RuntimeError("In der MDB-Tabelle 'Aktenkonto' wurde keine Spalte 'ID' gefunden.")
            select_cols_sql = ", ".join(f"[{real_col}]" for real_col in ausgewaehlt.values())
            log_keys = list(ausgewaehlt.keys())
            id_col_sql = f"[{ausgewaehlt['id']}]"
            mcur.execute(f"SELECT {select_cols_sql} FROM Aktenkonto ORDER BY {id_col_sql}")
            mdb_items: dict[int, dict[str, Any]] = {}
            for r in mcur.fetchall():
                raw_dict = {log_keys[i]: r[i] for i in range(len(log_keys))}
                norm = self._normalisiere_aktenkonto_zeile(raw_dict)
                if norm is not None:
                    mdb_items[norm["id"]] = norm
            self.ensure_postgres_schema()
            pg_only_items: list[dict[str, Any]] = []
            with self._connect_pg() as pconn:
                with pconn.cursor() as pcur:
                    for item in mdb_items.values():
                        pcur.execute(
                            """
                            INSERT INTO public.aktenkonto (
                                id, rechnungsnr, gegenkonto, wert, betrag,
                                finanzkonto, ust, azjahr, aznr, text,
                                sachbearbeit, euumsatz, sync_uuid
                            )
                            VALUES (
                                %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s,
                                %s, %s, %s
                            )
                            ON CONFLICT (id) DO UPDATE SET
                                rechnungsnr = EXCLUDED.rechnungsnr,
                                gegenkonto = EXCLUDED.gegenkonto,
                                wert = EXCLUDED.wert,
                                betrag = EXCLUDED.betrag,
                                finanzkonto = EXCLUDED.finanzkonto,
                                ust = EXCLUDED.ust,
                                azjahr = EXCLUDED.azjahr,
                                aznr = EXCLUDED.aznr,
                                text = EXCLUDED.text,
                                sachbearbeit = EXCLUDED.sachbearbeit,
                                euumsatz = EXCLUDED.euumsatz,
                                updated_at = CURRENT_TIMESTAMP;
                            """,
                            (
                                item["id"],
                                item["rechnungsnr"],
                                item["gegenkonto"],
                                item["wert"],
                                item["betrag"],
                                item["finanzkonto"],
                                item["ust"],
                                item["azjahr"],
                                item["aznr"],
                                item["text"],
                                item["sachbearbeit"],
                                item["euumsatz"],
                                item["sync_uuid"],
                            ),
                        )
                        stats["mdb_nach_pg"] += 1
                    if rueckwaerts_in_mdb:
                        pcur.execute("SELECT id, rechnungsnr, gegenkonto, wert, betrag, finanzkonto, ust, azjahr, aznr, text, sachbearbeit, euumsatz, sync_uuid FROM public.aktenkonto ORDER BY id;")
                        pcols = [d[0].lower() for d in pcur.description]
                        for r in pcur.fetchall():
                            norm = self._normalisiere_aktenkonto_zeile(dict(zip(pcols, r)))
                            if norm is not None and norm["id"] not in mdb_items:
                                pg_only_items.append(norm)
                pconn.commit()
            if rueckwaerts_in_mdb and pg_only_items:
                insert_log_keys = [k for k in log_keys if k != "id"] + (["id"] if "id" in log_keys else [])
                seen_k: set[str] = set()
                ordered_keys: list[str] = []
                for k in insert_log_keys:
                    if k not in seen_k:
                        seen_k.add(k)
                        ordered_keys.append(k)
                ins_cols_sql = ", ".join(f"[{ausgewaehlt[k]}]" for k in ordered_keys)
                ins_qs_sql = ", ".join("?" for _ in ordered_keys)
                for pg_row in pg_only_items:
                    params = [pg_row.get(k) for k in ordered_keys]
                    mcur.execute(f"INSERT INTO Aktenkonto ({ins_cols_sql}) VALUES ({ins_qs_sql})", params)
                    stats["pg_nach_mdb"] += 1
            conn_mdb.commit()
        finally:
            try:
                conn_mdb.close()
            except Exception:
                pass
        return stats

    def _lokalen_mdb_cache_aktualisieren(self) -> Path:
        netz_mdb = self.netz_fibu_mdb_path
        lokal_mdb = self.lokal_fibu_mdb_path
        if not netz_mdb.exists():
            if lokal_mdb.exists():
                return lokal_mdb
            raise FileNotFoundError(f"Weder '{netz_mdb}' noch '{lokal_mdb}' wurde gefunden.")
        netz_ds = read_ini_safe(self.siu.pfad_netz / "datenstand.siu")
        lokal_ds = read_ini_safe(self.siu.pfad_lokal / "datenstand.siu")
        stand_netz = get_ini_ci(netz_ds, "geschrieben", "Fibu.mdb", "0")
        stand_lokal = get_ini_ci(lokal_ds, "geschrieben", "Fibu.mdb", "1")
        if (not lokal_mdb.exists()) or (stand_netz != stand_lokal):
            lokal_mdb.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(netz_mdb, lokal_mdb)
            if not lokal_ds.has_section("geschrieben"):
                lokal_ds.add_section("geschrieben")
            lokal_ds.set("geschrieben", "Fibu.mdb", stand_netz)
            write_ini_cp1252(self.siu.pfad_lokal / "datenstand.siu", lokal_ds)
        return lokal_mdb if lokal_mdb.exists() else netz_mdb

    def lade_buchungen(
        self,
        von: date,
        bis: date,
        eu_modus: int = 1,
        aufsteigend: bool = True,
    ) -> list[dict[str, Any]]:
        if self.db_cfg.backend == "postgres":
            return self._lade_aus_pg(von=von, bis=bis, eu_modus=eu_modus, aufsteigend=aufsteigend)
        mdb_file = self._lokalen_mdb_cache_aktualisieren()
        return self._lade_aus_mdb(mdb_file, von=von, bis=bis, eu_modus=eu_modus, aufsteigend=aufsteigend)

    def lade_buchungen_postgres_mit_cache(
        self,
        von: date,
        bis: date,
        eu_modus: int = 1,
        aufsteigend: bool = True,
        pg_online: bool = True,
    ) -> tuple[list[dict[str, Any]], str]:
        """
        Direkter PostgreSQL-Abruf für FibuEA (Netzwerk-PG oder Offline-PG, ohne SQLite).
        """
        modus, _ = self._effective_pg()
        rows = self._lade_aus_pg(von=von, bis=bis, eu_modus=eu_modus, aufsteigend=aufsteigend)
        return rows, ("offline_pg" if modus == "offline" else "postgres")

    def _lade_aus_pg(
        self,
        von: date,
        bis: date,
        eu_modus: int,
        aufsteigend: bool,
    ) -> list[dict[str, Any]]:
        order_dir = "ASC" if aufsteigend else "DESC"
        eu_clause = ""
        if eu_modus == 1:
            eu_clause = " AND (euumsatz IS NULL OR euumsatz = 0)"
        elif eu_modus == 2:
            eu_clause = " AND (euumsatz IS NOT NULL AND euumsatz <> 0)"

        excluded_list = ", ".join(str(k) for k in AUSGESCHLOSSENE_GEGENKONTEN)
        query = f"""
            SELECT
                id,
                rechnungsnr,
                gegenkonto,
                wert,
                betrag,
                finanzkonto,
                ust,
                azjahr,
                aznr,
                text,
                sachbearbeit,
                euumsatz
            FROM public.aktenkonto
            WHERE wert >= %s
              AND wert <= %s
              AND COALESCE(finanzkonto, 0) <> 8400
              AND COALESCE(gegenkonto, 0) > 1000
              AND COALESCE(gegenkonto, 0) NOT IN ({excluded_list})
              {eu_clause}
            ORDER BY wert {order_dir}, id {order_dir};
        """
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute(query, (von, bis))
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, row)) for row in cur.fetchall()]

    def _lade_aus_mdb(
        self,
        mdb_path: Path,
        von: date,
        bis: date,
        eu_modus: int,
        aufsteigend: bool,
    ) -> list[dict[str, Any]]:
        order_dir = "ASC" if aufsteigend else "DESC"
        eu_clause = ""
        if eu_modus == 1:
            eu_clause = " AND ((EUUmsatz IS NULL) OR (EUUmsatz = 0))"
        elif eu_modus == 2:
            eu_clause = " AND ((EUUmsatz IS NOT NULL) AND (EUUmsatz <> 0))"

        excluded_sql = " AND ".join(f"(Gegenkonto <> {k})" for k in AUSGESCHLOSSENE_GEGENKONTEN)
        query = f"""
            SELECT
                ID,
                RechnungsNr,
                Gegenkonto,
                Wert,
                Betrag,
                Finanzkonto,
                USt,
                AZJahr,
                AZNr,
                Text,
                Sachbearbeit,
                EUUmsatz
            FROM Aktenkonto
            WHERE (Wert >= ?)
              AND (Wert <= ?)
              AND (Finanzkonto <> 8400)
              AND (Gegenkonto > 1000)
              AND {excluded_sql}
              {eu_clause}
            ORDER BY Wert {order_dir}, ID {order_dir}
        """
        conn = self._connect_mdb(mdb_path, autocommit=True)
        try:
            cur = conn.cursor()
            cur.execute(query, (datetime.combine(von, datetime.min.time()), datetime.combine(bis, datetime.max.time())))
            cols = [d[0].lower() for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            try:
                conn.close()
            except Exception:
                pass


def werte_buchungen_aus(
    rohdaten: list[dict[str, Any]],
    von: date,
    bis: date,
    erzeuge_zeilen: bool = True,
) -> tuple[list[FibuBuchung], FibuSummen]:
    buchungen: list[FibuBuchung] = []
    summen = FibuSummen(anzahl=len(rohdaten))

    sum_ein = 0.0
    sum_aus = 0.0
    sum_ust_ein = 0.0
    sum_ust_aus = 0.0

    for row in rohdaten:
        ds_id = _to_int(row.get("id"), 0) or 0
        rechnungs_nr = str(row.get("rechnungsnr") or "").strip()
        konto = _to_int(row.get("gegenkonto"), 0) or 0
        fkonto = _to_int(row.get("finanzkonto"), 0) or 0
        buch_dat = parse_datum_flexibel(row.get("wert"), fallback=von)
        betrag = _to_float(row.get("betrag"), 0.0)
        ust_p = _to_float(row.get("ust"), 0.0)
        az_jahr = _to_int(row.get("azjahr"), None)
        az_nr = _to_int(row.get("aznr"), None)
        text = str(row.get("text") or "").strip()
        sachbearbeit = str(row.get("sachbearbeit") or "").strip()
        eu_umsatz = _to_int(row.get("euumsatz"), 0) or 0

        if betrag != 0.0:
            ein_netto = betrag / ((ust_p / 100.0) + 1.0)
            ein_ust = (betrag / (100.0 + ust_p)) * ust_p
        else:
            ein_netto = 0.0
            ein_ust = 0.0

        ein_netto_r = _round2(ein_netto)
        ein_ust_r = _round2(ein_ust)

        einnahme_netto: float | None = None
        ausgabe_netto: float | None = None
        ust_einnahme: float | None = None
        ust_ausgabe: float | None = None
        kategorie = "neutral"

        if konto in (2000, 2680):
            kategorie = "einnahme"
            einnahme_netto = ein_netto_r
            ust_einnahme = ein_ust_r
            sum_ein += ein_netto
            sum_ust_ein += ein_ust
        elif (konto == 1227) or (fkonto == 1227):
            kategorie = "neutral"
        elif (konto == 1200 and fkonto == 1226) or (konto == 1226 and fkonto == 1200):
            kategorie = "neutral"
        elif konto == 1574 and fkonto == 1774:
            kategorie = "eu_erwerb"
            aus_netto_r = _round2(-ein_netto)
            ust_einnahme = aus_netto_r
            ust_ausgabe = ein_netto_r
            sum_ust_ein += -ein_netto
            sum_ust_aus += ein_netto
        else:
            kategorie = "ausgabe"
            neg_netto = -abs(ein_netto) if ein_netto > 0 else ein_netto
            neg_ust = -abs(ein_ust) if ein_ust > 0 else ein_ust
            ausgabe_netto = _round2(neg_netto)
            ust_ausgabe = _round2(neg_ust)
            sum_aus += neg_netto
            sum_ust_aus += neg_ust

        if erzeuge_zeilen:
            az_str = ""
            if az_nr is not None and az_nr != 0:
                j_val = (az_jahr or 0) % 100
                az_str = f"{j_val:02d}/{az_nr:04d}"

            buchungen.append(
                FibuBuchung(
                    id=ds_id,
                    rechnungs_nr=rechnungs_nr,
                    konto=konto,
                    fkonto=fkonto,
                    buch_dat=buch_dat,
                    datum_str=buch_dat.strftime("%d.%m.%y"),
                    datum_wert=datum_zu_cx_serial(buch_dat),
                    az_jahr=az_jahr,
                    az_nr=az_nr,
                    az_str=az_str,
                    text=text,
                    sachbearbeit=sachbearbeit,
                    betrag=_round2(betrag),
                    ust_satz=_round2(ust_p),
                    eu_umsatz=eu_umsatz,
                    einnahme_netto=einnahme_netto,
                    ausgabe_netto=ausgabe_netto,
                    ust_einnahme=ust_einnahme,
                    ust_ausgabe=ust_ausgabe,
                    kategorie=kategorie,
                )
            )

    tage = max(1, (bis - von).days + 1)
    netto_saldo = sum_ein + sum_aus
    ust_saldo = sum_ust_ein + sum_ust_aus
    netto_jahr = (netto_saldo / tage) * 365.0

    summen.netto_einnahmen = _round2(sum_ein)
    summen.netto_ausgaben = _round2(sum_aus)
    summen.ust_einnahmen = _round2(sum_ust_ein)
    summen.ust_ausgaben = _round2(sum_ust_aus)
    summen.netto_saldo = _round2(netto_saldo)
    summen.ust_saldo = _round2(ust_saldo)
    summen.netto_jahr_hochrechnung = _round2(netto_jahr)

    return buchungen, summen


def formatiere_summen_zeile(summen: FibuSummen, ist_vorjahr: bool = False) -> str:
    prefix = "VORJAHR" if ist_vorjahr else "AKTUELL"
    return (
        f"{prefix}: {summen.anzahl} Buchungen "
        f"NEin: {format_de_betrag(summen.netto_einnahmen, True)} | "
        f"NAus: {format_de_betrag(summen.netto_ausgaben, True)} | "
        f"UStEin: {format_de_betrag(summen.ust_einnahmen, True)} | "
        f"UStAus: {format_de_betrag(summen.ust_ausgaben, True)} | "
        f"N: {format_de_betrag(summen.netto_saldo, True)} | "
        f"USt: {format_de_betrag(summen.ust_saldo, True)} | "
        f"NJ: {format_de_betrag(summen.netto_jahr_hochrechnung, True)}"
    )


def sync_pending_aktenkonto_to_postgres(siu: SiuManager, db_cfg: DbConfig) -> int:
    """Synchronisiert ausstehende Aktenkonto-Einträge aus dem OfflinePgJournal nach Netzwerk-PostgreSQL."""
    jnl = OfflinePgJournal(siu)
    res = synchronisiere_journal_nach_netz_pg(db_cfg, journal=jnl)
    return int(res.angewendet)


def lade_konto_buchungen_postgres_mit_cache(
    siu: SiuManager,
    db_cfg: DbConfig,
    konto_nr: int,
    von: date,
    bis: date,
    sachbearbeiter: str = "",
    aufsteigend: bool = False,
    pg_online: bool = True,
) -> tuple[list[dict[str, Any]], str]:
    kto_int = _to_int(konto_nr, 0) or 0
    sb_clean = (sachbearbeiter or "").strip()
    if sb_clean.lower() in ("", "sachbearbeiter", "alle"):
        sb_clean = ""
    order_dir = "ASC" if aufsteigend else "DESC"

    if kto_int <= 0:
        return [], "postgres"

    if kto_int == 29999:
        where_parts = [
            "COALESCE(gegenkonto, 0) = 2000",
            "COALESCE(finanzkonto, 0) <> 8400",
            "wert >= %s",
            "wert <= %s",
        ]
        params: list[Any] = [von, bis]
    else:
        where_parts = [
            "(COALESCE(finanzkonto, 0) = %s OR COALESCE(gegenkonto, 0) = %s)",
            "wert >= %s",
            "wert <= %s",
        ]
        params = [kto_int, kto_int, von, bis]

    if sb_clean:
        where_parts.append("LOWER(TRIM(COALESCE(sachbearbeit, ''))) = LOWER(%s)")
        params.append(sb_clean)

    sql_query = f"""
        SELECT
            id,
            rechnungsnr,
            gegenkonto,
            wert,
            betrag,
            finanzkonto,
            ust,
            azjahr,
            aznr,
            text,
            sachbearbeit,
            euumsatz
        FROM public.aktenkonto
        WHERE {" AND ".join(where_parts)}
        ORDER BY wert {order_dir}, id {order_dir};
    """
    repo = FibuRepository(siu, db_cfg)
    modus, _ = repo._effective_pg()
    with repo._connect_pg() as conn:
        with conn.cursor() as cur:
            cur.execute(sql_query, tuple(params))
            cols = [str(d[0]).lower() for d in (cur.description or [])]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    return rows, ("offline_pg" if modus == "offline" else "postgres")


def buche_aktenkonto_postgres(
    siu: SiuManager,
    db_cfg: DbConfig,
    *,
    wert_datum: date,
    betrag_signed: float,
    ust_satz: float,
    finanzkonto: int,
    gegenkonto: int,
    text: str,
    eu_umsatz: int = 0,
    sachbearbeiter: str = "",
    rechnungsnr: str = "",
    azjahr: int | None = None,
    aznr: int | None = None,
) -> int:
    repo = FibuRepository(siu, db_cfg)
    modus, _ = repo._effective_pg()
    repo.ensure_postgres_schema()
    betrag_r = _round2(betrag_signed)
    ust_r = _round2(ust_satz)
    txt_clean = (text or "").strip()[:250]
    sb_clean = (sachbearbeiter or "").strip()[:60]
    rnr_clean = (rechnungsnr or "").strip()

    with repo._connect_pg() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COALESCE(MAX(id), 0) FROM public.aktenkonto;")
            max_row = cur.fetchone()
            next_id = (int(max_row[0] or 0) if max_row else 0) + 1
            if modus == "offline" and next_id > 0:
                cur.execute("SELECT COALESCE(MIN(id), 0) FROM public.aktenkonto WHERE id < 0;")
                min_row = cur.fetchone()
                next_id = (int(min_row[0] or 0) if min_row else 0) - 1
            cur.execute(
                """
                INSERT INTO public.aktenkonto (
                    id, rechnungsnr, gegenkonto, wert, betrag,
                    finanzkonto, ust, azjahr, aznr, text,
                    sachbearbeit, euumsatz
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                """,
                (
                    next_id,
                    rnr_clean,
                    int(gegenkonto),
                    wert_datum,
                    betrag_r,
                    int(finanzkonto),
                    ust_r,
                    azjahr,
                    aznr,
                    txt_clean,
                    sb_clean,
                    1 if eu_umsatz else 0,
                ),
            )
        conn.commit()

    if modus == "offline":
        OfflinePgJournal(siu).erfasse_aenderung(
            tabelle="aktenkonto",
            pk_spalte="id",
            pk_wert=next_id,
            operation="INSERT",
            payload={
                "id": next_id,
                "rechnungsnr": rnr_clean,
                "gegenkonto": int(gegenkonto),
                "wert": wert_datum.isoformat(),
                "betrag": betrag_r,
                "finanzkonto": int(finanzkonto),
                "ust": ust_r,
                "azjahr": azjahr,
                "aznr": aznr,
                "text": txt_clean,
                "sachbearbeit": sb_clean,
                "euumsatz": 1 if eu_umsatz else 0,
            },
        )
    return next_id


def loesche_aktenkonto_buchung_postgres(siu: SiuManager, db_cfg: DbConfig, buchung_id: int) -> bool:
    bid = int(buchung_id)
    if bid == 0:
        return False
    repo = FibuRepository(siu, db_cfg)
    modus, _ = repo._effective_pg()
    if modus == "offline":
        offline_pg_schreiben_und_stagen(
            siu,
            tabelle="aktenkonto",
            pk_spalte="id",
            pk_wert=bid,
            operation="DELETE",
            payload={"id": bid},
        )
        return True
    repo.ensure_postgres_schema()
    with repo._connect_pg() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM public.aktenkonto WHERE id = %s;", (bid,))
            deleted = cur.rowcount > 0
        conn.commit()
    return deleted
