# -*- coding: utf-8 -*-
"""si_core:"""

# Datei: si_core/akten_repo.py
from __future__ import annotations

import re
import socket
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .db_repo import DbConfig, offline_pg_schreiben_und_stagen, resolve_active_pg_config
from .siu_io import SiuManager, cx_datum_zeit, get_int_flexible, read_ini_safe, write_ini_cp1252

try:
    import pyodbc
except ImportError:
    pyodbc = None

try:
    import psycopg
    from psycopg import sql
except ImportError:
    psycopg = None
    sql = None


AKTEN_MAX_TEXT_LEN = 250
AKTEN_FEHLER_LOG_NAME = "akte_spiegel_fehler.log"
AKTEN_LOG_AUFBEWAHRUNG_TAGE = 10


@dataclass
class AktenSpiegelErgebnis:
    synchronisiert: int = 0
    konflikte: int = 0
    uebersprungen: int = 0
    fehler: list[str] = field(default_factory=list)


@dataclass
class GesamtSpiegelBericht:
    akten_sync: int = 0
    adressen_sync: int = 0
    wiedervorlagen_sync: int = 0
    fibu_sync: int = 0
    konflikte: int = 0
    uebersprungen: int = 0
    fehler: list[str] = field(default_factory=list)

    @property
    def gesamt_sync(self) -> int:
        return (
            int(self.akten_sync)
            + int(self.adressen_sync)
            + int(self.wiedervorlagen_sync)
            + int(self.fibu_sync)
        )


def ermittle_akten_spiegel_log_pfad(siu: SiuManager) -> Path:
    basis = siu.pfad_netz if (siu.pfad_netz and str(siu.pfad_netz) != ".") else siu.pfad_lokal
    return Path(basis) / AKTEN_FEHLER_LOG_NAME


def bereinige_und_lese_fehlerlog(log_pfad: Path, tage: int = AKTEN_LOG_AUFBEWAHRUNG_TAGE) -> list[str]:
    if not log_pfad.exists() or not log_pfad.is_file():
        return []
    grenze = datetime.now() - timedelta(days=max(1, int(tage)))
    behalten: list[str] = []
    aktuelle_dt: datetime | None = None

    try:
        inhalt = log_pfad.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    for zeile in inhalt.splitlines():
        if not zeile.strip():
            continue
        ts_teil = zeile.split("|", 1)[0].strip()
        parsed_dt: datetime | None = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
            try:
                parsed_dt = datetime.strptime(ts_teil, fmt)
                break
            except ValueError:
                continue
        if parsed_dt is not None:
            aktuelle_dt = parsed_dt
        if aktuelle_dt is None or aktuelle_dt >= grenze:
            behalten.append(zeile)

    try:
        log_pfad.parent.mkdir(parents=True, exist_ok=True)
        log_pfad.write_text(("\n".join(behalten) + "\n") if behalten else "", encoding="utf-8")
    except OSError:
        pass

    return behalten


def schreibe_fehler_in_log(log_pfad: Path, meldungen: list[str], tage: int = AKTEN_LOG_AUFBEWAHRUNG_TAGE) -> list[str]:
    bereinige_und_lese_fehlerlog(log_pfad, tage=tage)
    sauber = [m.strip() for m in (meldungen or []) if str(m).strip()]
    if not sauber:
        return bereinige_und_lese_fehlerlog(log_pfad, tage=tage)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    neue_zeilen = [f"{now_str} | {msg}" for msg in sauber]

    vorhanden: list[str] = []
    if log_pfad.exists() and log_pfad.is_file():
        vorhanden = [z for z in log_pfad.read_text(encoding="utf-8", errors="replace").splitlines() if z.strip()]

    alle = vorhanden + neue_zeilen
    log_pfad.parent.mkdir(parents=True, exist_ok=True)
    log_pfad.write_text("\n".join(alle) + "\n", encoding="utf-8")
    return bereinige_und_lese_fehlerlog(log_pfad, tage=tage)


def _sanitize_col(raw: str, fallback: str = "spalte") -> str:
    umlaut_map = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "ae", "Ö": "oe", "Ü": "ue"}
    txt = "".join(umlaut_map.get(ch, ch) for ch in (raw or "").strip())
    txt = re.sub(r"[^A-Za-z0-9_]+", "_", txt).strip("_").lower()
    if not txt:
        txt = fallback
    if txt[0].isdigit():
        txt = f"c_{txt}"
    return txt[:60]


def _normalize_val(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (memoryview, bytearray)):
        return bytes(val)
    if isinstance(val, str) and len(val) > AKTEN_MAX_TEXT_LEN:
        return val[:AKTEN_MAX_TEXT_LEN]
    return val


def _clean_text(val: Any, max_len: int = AKTEN_MAX_TEXT_LEN) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    return s[:max_len] if len(s) > max_len else s


class AktenRepository:
    r"""
    Gemeinsames Repository für SokoIur-Akten (ohne SQLite):
    - Arbeitet je nach aktivem Modus gegen Netzwerk-PostgreSQL oder Offline-PostgreSQL
      (inkl. automatischer Journal-Erfassung im Offline-PG-Modus).
    - Optionaler Spiegel in [Pfad_Netz]\akten.mdb im Online-Modus.
    """

    CREATE_PG_SQL = """
        CREATE TABLE IF NOT EXISTS public.akten (
            id INTEGER PRIMARY KEY,
            az TEXT UNIQUE NOT NULL,
            rubrum TEXT DEFAULT '',
            bemerkung1 TEXT DEFAULT '',
            bemerkung2 TEXT DEFAULT '',
            referat TEXT DEFAULT '',
            sachbearbeiter TEXT DEFAULT '',
            sachbearbeiterkuerzel TEXT DEFAULT '',
            anlagedat TIMESTAMP,
            aenderungdat TIMESTAMP,
            ablagedat TIMESTAMP,
            ablagenummer TEXT DEFAULT '',
            verjaehrt TEXT DEFAULT '',
            stand TEXT DEFAULT '',
            mandant1 INTEGER DEFAULT 0, mandant2 INTEGER DEFAULT 0, mandant3 INTEGER DEFAULT 0,
            mandant4 INTEGER DEFAULT 0, mandant5 INTEGER DEFAULT 0, mandant6 INTEGER DEFAULT 0,
            mandant7 INTEGER DEFAULT 0, mandant8 INTEGER DEFAULT 0, mandant9 INTEGER DEFAULT 0,
            gegner1 INTEGER DEFAULT 0, gegner2 INTEGER DEFAULT 0, gegner3 INTEGER DEFAULT 0,
            gegner4 INTEGER DEFAULT 0, gegner5 INTEGER DEFAULT 0, gegner6 INTEGER DEFAULT 0,
            gegner7 INTEGER DEFAULT 0, gegner8 INTEGER DEFAULT 0, gegner9 INTEGER DEFAULT 0,
            andere1 INTEGER DEFAULT 0, andere2 INTEGER DEFAULT 0, andere3 INTEGER DEFAULT 0,
            andere4 INTEGER DEFAULT 0, andere5 INTEGER DEFAULT 0, andere6 INTEGER DEFAULT 0,
            andere7 INTEGER DEFAULT 0, andere8 INTEGER DEFAULT 0, andere9 INTEGER DEFAULT 0,
            gerichte1 INTEGER DEFAULT 0, gerichte2 INTEGER DEFAULT 0, gerichte3 INTEGER DEFAULT 0,
            gerichte4 INTEGER DEFAULT 0, gerichte5 INTEGER DEFAULT 0, gerichte6 INTEGER DEFAULT 0,
            gerichte7 INTEGER DEFAULT 0, gerichte8 INTEGER DEFAULT 0, gerichte9 INTEGER DEFAULT 0,
            sync_uuid TEXT,
            updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
        );
    """

    def __init__(
        self,
        siu: SiuManager,
        cfg: DbConfig,
        akten_mdb_spiegel_aktiv: bool | None = None,
        offline_modus: bool = False,
        offline_netz_pfad: Path | None = None,
        sqlite_cache: Any | None = None,
    ) -> None:
        self.siu = siu
        self.cfg = cfg
        self.offline_modus = bool(offline_modus)
        self.offline_netz_pfad = offline_netz_pfad
        self._pg_probe_ts: float = 0.0
        self._pg_probe_ok: bool | None = None
        self.letzter_pg_fehler: str = ""
        if akten_mdb_spiegel_aktiv is not None:
            self._spiegel_override: bool | None = bool(akten_mdb_spiegel_aktiv)
        else:
            self._spiegel_override = cfg.akten_mdb_spiegel_aktiv

    def _effective_pg(self) -> tuple[str, DbConfig]:
        if self.offline_modus:
            from .db_repo import baue_offline_pg_db_config
            off_cfg = baue_offline_pg_db_config(self.siu, mdb_spiegel_aktiv=False)
            if (off_cfg.pg_host or "").strip():
                return "offline", off_cfg
        return resolve_active_pg_config(self.siu, self.cfg)

    @property
    def effektiver_netz_pfad(self) -> Path:
        if self.offline_modus and self.offline_netz_pfad is not None:
            return self.offline_netz_pfad
        return self.siu.pfad_netz

    @property
    def mdb_path(self) -> Path:
        return self.effektiver_netz_pfad / "akten.mdb"

    @property
    def spiegel_aktiv(self) -> bool:
        if self.offline_modus:
            return False
        if self._spiegel_override is not None:
            return bool(self._spiegel_override)
        return bool(self.cfg.mdb_spiegel_aktiv)

    def ist_pg_erreichbar(self, max_alter_sek: float = 2.0, timeout_sek: float = 2.0) -> bool:
        if self.cfg.backend != "postgres" or psycopg is None:
            return False
        _, eff_cfg = self._effective_pg()
        if not (eff_cfg.pg_host or "").strip():
            return False
        now = time.monotonic()
        if self._pg_probe_ok is not None and (now - self._pg_probe_ts) < max_alter_sek:
            return self._pg_probe_ok
        try:
            with socket.create_connection(
                (eff_cfg.pg_host.strip(), int(eff_cfg.pg_port or 5432)),
                timeout=timeout_sek,
            ):
                self._pg_probe_ok = True
        except OSError:
            self._pg_probe_ok = False
        self._pg_probe_ts = now
        return bool(self._pg_probe_ok)

    def invalidiere_pg_status(self) -> None:
        self._pg_probe_ts = 0.0
        self._pg_probe_ok = None

    def _connect_pg(self, timeout_sek: float = 2.0):
        if psycopg is None:
            raise RuntimeError("Das Paket 'psycopg' ist nicht installiert.")
        _, eff_cfg = self._effective_pg()
        if not (eff_cfg.pg_host or "").strip():
            raise RuntimeError("Kein PostgreSQL-Host konfiguriert.")
        return psycopg.connect(
            host=eff_cfg.pg_host,
            port=eff_cfg.pg_port,
            dbname=eff_cfg.pg_dbname,
            user=eff_cfg.pg_user,
            password=eff_cfg.pg_password,
            sslmode=eff_cfg.pg_sslmode,
            connect_timeout=max(1, int(round(float(timeout_sek)))),
        )

    def _connect_mdb(self, autocommit: bool = False):
        if self.offline_modus:
            raise RuntimeError("Zugriff auf lokale/netzwerkweite MDB ist im Offlinemodus strikt untersagt.")
        if pyodbc is None:
            raise RuntimeError("Das Paket 'pyodbc' ist nicht installiert.")
        if not self.mdb_path.exists():
            raise FileNotFoundError(f"Aktendatenbank nicht gefunden: {self.mdb_path}")
        conn_str = r"DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};" f"DBQ={self.mdb_path};"
        return pyodbc.connect(conn_str, autocommit=autocommit)

    def ensure_postgres_schema(self) -> None:
        if self.cfg.backend != "postgres" or psycopg is None:
            return
        _, eff_cfg = self._effective_pg()
        if not eff_cfg.pg_host:
            return
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute(self.CREATE_PG_SQL)
                cur.execute("CREATE INDEX IF NOT EXISTS idx_akten_az ON public.akten (az);")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_akten_rubrum ON public.akten (rubrum);")
            conn.commit()

    def naechster_aktenindex_holen_und_erhoehen(self) -> int:
        if self.offline_modus:
            raise RuntimeError("Neuanlage von Aktenindices ist im Offlinemodus nicht zulässig.")
        netz_file = self.effektiver_netz_pfad / "netz.siu"
        cp = read_ini_safe(netz_file)
        siu_idx = get_int_flexible(cp, "Aktenindex", "letzte", 0)
        max_db_id = self._ermittle_max_akten_id()
        neuer_index = max(siu_idx + 1, max_db_id + 1, 1)
        if not cp.has_section("Aktenindex"):
            cp.add_section("Aktenindex")
        cp.set("Aktenindex", "letzte", str(neuer_index))
        write_ini_cp1252(netz_file, cp)
        return neuer_index

    def _ermittle_max_akten_id(self) -> int:
        max_id = 0
        if self.cfg.backend == "postgres" and psycopg is not None and self.ist_pg_erreichbar():
            try:
                with self._connect_pg() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT to_regclass('public.akten') IS NOT NULL;")
                        if bool((cur.fetchone() or [False])[0]):
                            cur.execute("SELECT COALESCE(MAX(id), 0) FROM public.akten;")
                            row = cur.fetchone()
                            if row and row[0] is not None:
                                max_id = max(max_id, int(row[0]))
            except Exception:
                pass
        if not self.offline_modus and self.spiegel_aktiv and self.mdb_path.exists() and pyodbc is not None:
            conn = None
            try:
                conn = self._connect_mdb(autocommit=True)
                cur = conn.cursor()
                cur.execute("SELECT MAX([ID]) FROM Akten")
                row = cur.fetchone()
                if row and row[0] is not None:
                    max_id = max(max_id, int(row[0]))
            except Exception:
                pass
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        return max_id

    def spiegle_mdb_nach_postgres_bericht(self) -> AktenSpiegelErgebnis:
        bericht = AktenSpiegelErgebnis()
        if self.offline_modus or self.cfg.backend != "postgres" or not self.spiegel_aktiv:
            return bericht
        if psycopg is None or sql is None or pyodbc is None:
            bericht.fehler.append("Treiber 'psycopg' oder 'pyodbc' nicht verfügbar.")
            return bericht
        if not self.mdb_path.exists():
            return bericht
        if not self.ist_pg_erreichbar(max_alter_sek=2.0):
            bericht.fehler.append("PostgreSQL-Server nicht erreichbar.")
            return bericht

        try:
            with self._connect_pg() as pconn:
                with pconn.cursor() as pcur:
                    pcur.execute("SELECT to_regclass('public.akten') IS NOT NULL;")
                    if not bool((pcur.fetchone() or [False])[0]):
                        bericht.fehler.append("Tabelle public.akten existiert nicht.")
                        return bericht

                    pcur.execute(
                        """
                        SELECT column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = 'akten';
                        """
                    )
                    pg_cols = {str(r[0]).lower(): str(r[0]) for r in pcur.fetchall()}
                    if "az" not in pg_cols:
                        bericht.fehler.append("Spalte 'az' in public.akten fehlt.")
                        return bericht

                    has_stand = "stand" in pg_cols
                    has_uuid = "sync_uuid" in pg_cols
                    has_id = "id" in pg_cols

                    if has_stand:
                        pcur.execute('SELECT "az", "stand" FROM public.akten WHERE "az" IS NOT NULL;')
                        pg_state = {str(r[0]).strip(): str(r[1] or "").strip() for r in pcur.fetchall()}
                    else:
                        pcur.execute('SELECT "az" FROM public.akten WHERE "az" IS NOT NULL;')
                        pg_state = {str(r[0]).strip(): "" for r in pcur.fetchall()}

                    pg_ids: set[int] = set()
                    if has_id:
                        pcur.execute('SELECT "id" FROM public.akten WHERE "id" IS NOT NULL;')
                        for r in pcur.fetchall():
                            try:
                                pg_ids.add(int(r[0]))
                            except (TypeError, ValueError):
                                pass

                    conn_mdb = self._connect_mdb(autocommit=True)
                    try:
                        mcur = conn_mdb.cursor()
                        mcur.execute("SELECT * FROM Akten")
                        mdesc = [c[0] for c in mcur.description]
                        mdb_rows = mcur.fetchall()
                    finally:
                        try:
                            conn_mdb.close()
                        except Exception:
                            pass

                    col_map: list[tuple[int, str]] = []
                    for idx, raw_name in enumerate(mdesc):
                        norm = _sanitize_col(raw_name, f"col_{idx}")
                        if norm in pg_cols:
                            col_map.append((idx, pg_cols[norm]))
                        elif raw_name.lower() in pg_cols:
                            col_map.append((idx, pg_cols[raw_name.lower()]))

                    az_idx = next((idx for idx, pg_c in col_map if pg_c.lower() == "az"), None)
                    id_idx = next((idx for idx, pg_c in col_map if pg_c.lower() == "id"), None)
                    stand_idx = next((idx for idx, pg_c in col_map if pg_c.lower() == "stand"), None)
                    if az_idx is None:
                        return bericht

                    for mrow in mdb_rows:
                        az_val = str(mrow[az_idx] or "").strip()
                        if not az_val:
                            bericht.uebersprungen += 1
                            continue

                        mdb_id: int | None = None
                        if id_idx is not None:
                            try:
                                mdb_id = int(mrow[id_idx] or 0)
                            except (TypeError, ValueError):
                                mdb_id = None
                            if mdb_id is None or mdb_id <= 0:
                                bericht.uebersprungen += 1
                                continue

                        m_stand = str(mrow[stand_idx] or "").strip() if stand_idx is not None else ""

                        if az_val not in pg_state:
                            if has_id and mdb_id is not None and mdb_id in pg_ids:
                                bericht.konflikte += 1
                                bericht.fehler.append(
                                    f"ID-Kollision für AZ '{az_val}': ID {mdb_id} existiert bereits in public.akten."
                                )
                                continue

                            ins_cols = [pg_c for _, pg_c in col_map]
                            ins_vals = [_normalize_val(mrow[idx]) for idx, _ in col_map]
                            if has_uuid and "sync_uuid" not in {c.lower() for c in ins_cols}:
                                ins_cols.append(pg_cols["sync_uuid"])
                                ins_vals.append(f"akte-{uuid.uuid4().hex}")
                            stmt = sql.SQL("INSERT INTO public.akten ({}) VALUES ({})").format(
                                sql.SQL(", ").join(sql.Identifier(c) for c in ins_cols),
                                sql.SQL(", ").join(sql.Placeholder() for _ in ins_cols),
                            )
                            try:
                                pcur.execute("SAVEPOINT sp_akte_spiegel;")
                                pcur.execute(stmt, ins_vals)
                                pcur.execute("RELEASE SAVEPOINT sp_akte_spiegel;")
                                pg_state[az_val] = m_stand
                                if mdb_id is not None:
                                    pg_ids.add(mdb_id)
                                bericht.synchronisiert += 1
                            except Exception as row_exc:
                                pcur.execute("ROLLBACK TO SAVEPOINT sp_akte_spiegel;")
                                bericht.konflikte += 1
                                bericht.fehler.append(f"Konflikt/Fehler bei AZ '{az_val}': {row_exc}")
                        elif has_stand and m_stand and m_stand != pg_state[az_val]:
                            upd_pairs = [
                                (pg_c, _normalize_val(mrow[idx]))
                                for idx, pg_c in col_map
                                if pg_c.lower() not in ("az", "id")
                            ]
                            if upd_pairs:
                                set_clause = sql.SQL(", ").join(
                                    sql.SQL("{} = {}").format(sql.Identifier(c), sql.Placeholder())
                                    for c, _ in upd_pairs
                                )
                                stmt = sql.SQL("UPDATE public.akten SET {} WHERE {} = {}").format(
                                    set_clause,
                                    sql.Identifier(pg_cols["az"]),
                                    sql.Placeholder(),
                                )
                                try:
                                    pcur.execute("SAVEPOINT sp_akte_spiegel;")
                                    pcur.execute(stmt, [v for _, v in upd_pairs] + [az_val])
                                    pcur.execute("RELEASE SAVEPOINT sp_akte_spiegel;")
                                    pg_state[az_val] = m_stand
                                    bericht.synchronisiert += 1
                                except Exception as upd_exc:
                                    pcur.execute("ROLLBACK TO SAVEPOINT sp_akte_spiegel;")
                                    bericht.konflikte += 1
                                    bericht.fehler.append(f"Update-Konflikt bei AZ '{az_val}': {upd_exc}")

                    if bericht.synchronisiert > 0:
                        pconn.commit()
        except Exception as exc:
            self._pg_probe_ok = False
            self._pg_probe_ts = time.monotonic()
            bericht.fehler.append(f"Spiegellauf fehlgeschlagen: {exc}")

        return bericht

    def sync_mdb_changes_to_postgres(self) -> int:
        return self.spiegle_mdb_nach_postgres_bericht().synchronisiert

    def lade_alle_aus_pg_oder_cache(self, nur_cache: bool = False) -> tuple[str, list[dict[str, Any]]]:
        if not nur_cache and self.ist_pg_erreichbar():
            try:
                with self._connect_pg() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT * FROM public.akten ORDER BY az ASC;")
                        cols = [d.name for d in (cur.description or [])]
                        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
                modus, _ = self._effective_pg()
                return ("OFFLINE_PG" if modus == "offline" else "PG"), rows
            except Exception:
                self._pg_probe_ok = False
                self._pg_probe_ts = time.monotonic()
        return "LEER", []

    def aktualisiere_offlinespiegel(self) -> dict[str, Any]:
        """Aktualisiert bei Online-Betrieb die lokale Offline-PostgreSQL-Datenbank (ohne SQLite)."""
        from .db_repo import baue_offline_pg_db_config, pruefe_offline_pg_verfuegbar, spiegle_postgres_nach_offline_pg

        self.invalidiere_pg_status()
        pg_ok = self.ist_pg_erreichbar(max_alter_sek=0.0, timeout_sek=1.2)
        ergebnis: dict[str, Any] = {
            "pg_online": pg_ok,
            "akten_aktualisiert": 0,
            "adressen_aktualisiert": 0,
            "wv_aktualisiert": 0,
            "fehler": [],
            "meta": {},
        }
        if not pg_ok:
            return ergebnis

        off_ok, off_grund, off_cfg = pruefe_offline_pg_verfuegbar(self.siu, timeout_sek=1.5)
        if not off_ok:
            ergebnis["fehler"].append(off_grund)
            return ergebnis

        try:
            bericht = spiegle_postgres_nach_offline_pg(self.cfg, off_cfg, datenbank_anlegen_falls_fehlend=True)
            for item in bericht.get("tabellen") or []:
                t = str(item.get("tabelle") or "").lower()
                z = int(item.get("zeilen") or 0)
                if t == "akten":
                    ergebnis["akten_aktualisiert"] = z
                elif t == "adressen":
                    ergebnis["adressen_aktualisiert"] = z
                elif t == "wiedervorlagen":
                    ergebnis["wv_aktualisiert"] = z
        except Exception as exc:
            ergebnis["fehler"].append(str(exc))

        return ergebnis

    def lade_akte_nach_az(self, az: str) -> dict[str, Any] | None:
        az_clean = (az or "").strip()
        if not az_clean:
            return None

        if self.cfg.backend == "postgres" and psycopg is not None:
            if self.ist_pg_erreichbar(max_alter_sek=5.0, timeout_sek=0.4):
                try:
                    with self._connect_pg(timeout_sek=2) as conn:
                        with conn.cursor() as cur:
                            cur.execute('SELECT * FROM public.akten WHERE TRIM("az") = %s LIMIT 1;', (az_clean,))
                            row = cur.fetchone()
                            if row is not None:
                                cols = [d.name for d in (cur.description or [])]
                                rec = dict(zip(cols, row))
                                self.letzter_pg_fehler = ""
                                return rec
                except Exception as exc:
                    self.letzter_pg_fehler = f"{type(exc).__name__}: {exc}"

        if not self.offline_modus and pyodbc is not None:
            try:
                if self.mdb_path.exists():
                    conn = self._connect_mdb(autocommit=True)
                    try:
                        cur = conn.cursor()
                        cur.execute("SELECT * FROM Akten WHERE [AZ] = ?", (az_clean,))
                        row = cur.fetchone()
                        if row is not None:
                            cols = [str(c[0]).lower() for c in (cur.description or [])]
                            return dict(zip(cols, row))
                    finally:
                        try:
                            conn.close()
                        except Exception:
                            pass
            except Exception:
                pass

        return None

    def _lade_aus_pg(self, mode: str, pattern: str, person_id: int) -> tuple[bool, list[tuple[str, str, Any]]]:
        if not self.ist_pg_erreichbar(max_alter_sek=5.0, timeout_sek=0.4):
            return False, []
        try:
            with self._connect_pg(timeout_sek=1) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('public.akten') IS NOT NULL;")
                    if not bool((cur.fetchone() or [False])[0]):
                        return False, []

                    cur.execute(
                        """
                        SELECT column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = 'akten';
                        """
                    )
                    cols_low = {str(r[0]).lower(): str(r[0]) for r in cur.fetchall()}
                    az_col = cols_low.get("az")
                    rubrum_col = cols_low.get("rubrum")
                    ablage_col = cols_low.get("ablagedat")
                    anlage_col = cols_low.get("anlagedat")

                    select_cols = [f'"{cols_low[k]}"' for k in ("az", "rubrum", "ablagedat") if k in cols_low]
                    if not select_cols:
                        return False, []

                    if mode == "rubrum":
                        if not rubrum_col:
                            return False, []
                        order_sql = f' ORDER BY "{az_col}"' if az_col else ""
                        cur.execute(
                            f'SELECT {", ".join(select_cols)} FROM public.akten WHERE "{rubrum_col}" ILIKE %s{order_sql}',
                            (pattern,),
                        )
                    else:
                        rollen = [
                            f'"{cols_low[f"{prefix}{i}"]}" = %s'
                            for prefix in ("mandant", "gegner", "gerichte", "andere")
                            for i in range(1, 10)
                            if f"{prefix}{i}" in cols_low
                        ]
                        if not rollen:
                            return False, []
                        order_sql = f' ORDER BY "{anlage_col}" DESC' if anlage_col else ""
                        cur.execute(
                            f'SELECT {", ".join(select_cols)} FROM public.akten WHERE ({" OR ".join(rollen)}){order_sql}',
                            (person_id,) * len(rollen),
                        )

                    rows: list[tuple[str, str, Any]] = []
                    for r in cur.fetchall():
                        az_v = str(r[0] or "") if az_col and len(r) > 0 else ""
                        rub_v = str(r[1] or "") if rubrum_col and len(r) > 1 else ""
                        abl_v = r[2] if ablage_col and len(r) > 2 else None
                        rows.append((az_v, rub_v, abl_v))
                    return True, rows
        except Exception:
            self._pg_probe_ok = False
            self._pg_probe_ts = time.monotonic()
            return False, []

    def suche_akten(self, mode: str, pattern: str = "", person_id: int = 0) -> tuple[str, list[tuple[str, str, Any]]]:
        if self.cfg.backend == "postgres":
            pg_ok, pg_rows = self._lade_aus_pg(mode=mode, pattern=pattern, person_id=person_id)
            if pg_ok:
                return "SQL", pg_rows

        if self.offline_modus:
            return "OFFLINE", []

        try:
            if self.mdb_path.exists() and pyodbc is not None:
                conn = self._connect_mdb(autocommit=True)
                try:
                    cur = conn.cursor()
                    if mode == "rubrum":
                        rows = cur.execute("SELECT * FROM Akten WHERE (Rubrum LIKE ?) ORDER BY AZ", (pattern,)).fetchall()
                    else:
                        rollen = [f"{p}{i} = ?" for p in ("Mandant", "Gegner", "Gerichte", "Andere") for i in range(1, 10)]
                        sql_mdb = f"SELECT * FROM Akten WHERE ({' OR '.join(rollen)}) ORDER BY AnlageDat DESC"
                        rows = cur.execute(sql_mdb, (person_id,) * len(rollen)).fetchall()

                    return "MDB", [
                        (
                            getattr(r, "AZ", "") or "",
                            getattr(r, "Rubrum", "") or "",
                            getattr(r, "AblageDat", None),
                        )
                        for r in rows
                    ]
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass
        except Exception:
            pass
        return "OFFLINE", []

    def speichere_akte(self, daten: dict[str, Any], is_new: bool = False) -> dict[str, Any]:
        rec = {str(k).lower(): v for k, v in daten.items()}
        az_clean = _clean_text(rec.get("az"), 40)
        if not az_clean:
            raise ValueError("Aktenzeichen (AZ) darf nicht leer sein.")
        rec["az"] = az_clean

        if is_new:
            rec_id = int(rec.get("id") or 0)
            if rec_id <= 0:
                rec_id = self.naechster_aktenindex_holen_und_erhoehen()
            rec["id"] = rec_id
            if not rec.get("sync_uuid"):
                rec["sync_uuid"] = f"akte-{rec_id}-{uuid.uuid4().hex[:8]}"

        for text_feld in ("rubrum", "bemerkung1", "bemerkung2", "referat", "sachbearbeiter", "sachbearbeiterkuerzel", "ablagenummer", "verjaehrt"):
            if text_feld in rec and rec[text_feld] is not None:
                rec[text_feld] = _clean_text(rec[text_feld], AKTEN_MAX_TEXT_LEN)

        rec["stand"] = cx_datum_zeit()

        modus, _ = self._effective_pg()
        if modus == "offline":
            offline_pg_schreiben_und_stagen(
                self.siu,
                tabelle="akten",
                pk_spalte="az",
                pk_wert=az_clean,
                operation="INSERT" if is_new else "UPDATE",
                payload=rec,
            )
            return rec

        if self.cfg.backend == "postgres" and psycopg is not None and self.cfg.pg_host:
            self.ensure_postgres_schema()
            with self._connect_pg() as pconn:
                with pconn.cursor() as pcur:
                    pcur.execute(
                        """
                        SELECT column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = 'akten';
                        """
                    )
                    pg_cols = {str(r[0]).lower(): str(r[0]) for r in pcur.fetchall()}
                    valid_items = [(pg_cols[k], _normalize_val(v)) for k, v in rec.items() if k in pg_cols]

                    if is_new:
                        if "id" not in {k for k in rec if k in pg_cols}:
                            raise ValueError("Spalte 'id' fehlt für Neuanlage in public.akten.")
                        cols_sql = sql.SQL(", ").join(sql.Identifier(c) for c, _ in valid_items)
                        vals_sql = sql.SQL(", ").join(sql.Placeholder() for _ in valid_items)
                        stmt = sql.SQL("INSERT INTO public.akten ({}) VALUES ({})").format(cols_sql, vals_sql)
                        pcur.execute(stmt, [v for _, v in valid_items])
                    else:
                        upd_items = [(c, v) for c, v in valid_items if c.lower() not in ("id", "az")]
                        if upd_items:
                            set_sql = sql.SQL(", ").join(
                                sql.SQL("{} = {}").format(sql.Identifier(c), sql.Placeholder())
                                for c, _ in upd_items
                            )
                            stmt = sql.SQL("UPDATE public.akten SET {} WHERE TRIM({}) = {}").format(
                                set_sql,
                                sql.Identifier(pg_cols["az"]),
                                sql.Placeholder(),
                            )
                            pcur.execute(stmt, [v for _, v in upd_items] + [az_clean])
                pconn.commit()

        if (self.cfg.backend == "mdb" or self.spiegel_aktiv) and self.mdb_path.exists():
            conn = self._connect_mdb(autocommit=False)
            try:
                cur = conn.cursor()
                cur.execute("SELECT TOP 1 * FROM Akten")
                mdb_cols = {str(c[0]).lower(): str(c[0]) for c in (cur.description or [])}
                mapped = {mdb_cols[k]: _normalize_val(v) for k, v in rec.items() if k in mdb_cols}
                if is_new:
                    c_sql = ", ".join(f"[{c}]" for c in mapped.keys())
                    q_sql = ", ".join("?" for _ in mapped)
                    cur.execute(f"INSERT INTO Akten ({c_sql}) VALUES ({q_sql})", list(mapped.values()))
                else:
                    set_items = [f"[{c}] = ?" for c in mapped.keys() if c.lower() not in ("id", "az")]
                    params = [mapped[c] for c in mapped.keys() if c.lower() not in ("id", "az")] + [az_clean]
                    if set_items:
                        cur.execute(f"UPDATE Akten SET {', '.join(set_items)} WHERE [AZ] = ?", params)
                conn.commit()
                self.siu.aktualisiere_datenstand("akten.mdb", mit_ticks=True)
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

        return rec

    def loesche_akte_nach_az(self, az: str) -> None:
        if self.offline_modus:
            raise RuntimeError("Löschen von Akten ist im Offlinemodus nicht erlaubt.")
        az_clean = (az or "").strip()
        if not az_clean:
            return

        if self.cfg.backend == "postgres" and psycopg is not None and self.cfg.pg_host:
            with self._connect_pg() as pconn:
                with pconn.cursor() as pcur:
                    pcur.execute("SELECT to_regclass('public.akten') IS NOT NULL;")
                    if bool((pcur.fetchone() or [False])[0]):
                        pcur.execute('DELETE FROM public.akten WHERE "az" = %s;', (az_clean,))
                pconn.commit()

        if (self.cfg.backend == "mdb" or self.spiegel_aktiv) and self.mdb_path.exists():
            conn = self._connect_mdb(autocommit=False)
            try:
                cur = conn.cursor()
                cur.execute("DELETE FROM Akten WHERE [AZ] = ?", (az_clean,))
                conn.commit()
                self.siu.aktualisiere_datenstand("akten.mdb", mit_ticks=True)
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                try:
                    conn.close()
                except Exception:
                    pass


def spiegle_alle_bereiche_nach_postgres(
    siu: SiuManager,
    cfg: DbConfig,
    offline_modus: bool = False,
    offline_netz_pfad: Path | None = None,
) -> GesamtSpiegelBericht:
    bericht = GesamtSpiegelBericht()
    if offline_modus or getattr(siu, "offline_aktiv", False):
        return bericht
    if cfg.backend != "postgres":
        return bericht

    akten_repo = AktenRepository(
        siu=siu,
        cfg=cfg,
        offline_modus=False,
        offline_netz_pfad=offline_netz_pfad,
    )
    akten_erg = akten_repo.spiegle_mdb_nach_postgres_bericht()
    bericht.akten_sync = akten_erg.synchronisiert
    bericht.konflikte += akten_erg.konflikte
    bericht.uebersprungen += akten_erg.uebersprungen
    bericht.fehler.extend(f"[Akten] {f}" for f in akten_erg.fehler)

    try:
        from .db_repo import AdressRepository

        adr_repo = AdressRepository(siu, cfg)
        if getattr(adr_repo, "spiegel_aktiv", bool(cfg.mdb_spiegel_aktiv)) and hasattr(
            adr_repo, "sync_mdb_changes_to_postgres"
        ):
            bericht.adressen_sync = int(adr_repo.sync_mdb_changes_to_postgres() or 0)
    except Exception as exc:
        bericht.konflikte += 1
        bericht.fehler.append(f"[Adressen] Spiegel-Fehler: {exc}")

    try:
        from .wiedervorlagen_repo import WiedervorlagenRepository

        wv_repo = WiedervorlagenRepository(siu, cfg)
        wv_spiegel = getattr(wv_repo, "spiegel_aktiv", bool(cfg.mdb_spiegel_aktiv))
        if wv_spiegel and hasattr(wv_repo, "sync_mdb_wins_to_postgres"):
            res_wv = wv_repo.sync_mdb_wins_to_postgres()
            if isinstance(res_wv, dict):
                bericht.wiedervorlagen_sync = int(
                    res_wv.get("synchronisiert") or res_wv.get("synced") or res_wv.get("count") or 0
                )
            elif isinstance(res_wv, int):
                bericht.wiedervorlagen_sync = res_wv
            else:
                bericht.wiedervorlagen_sync = 1 if res_wv else 0
    except Exception as exc:
        bericht.konflikte += 1
        bericht.fehler.append(f"[Wiedervorlagen] Spiegel-Fehler: {exc}")

    try:
        from .fibu_repo import FibuRepository

        fibu_repo = FibuRepository(siu, cfg)
        if getattr(fibu_repo, "mdb_spiegel_aktiv", bool(cfg.mdb_spiegel_aktiv)) and hasattr(
            fibu_repo, "synchronisiere_aktenkonto_mdb_sql"
        ):
            res_fibu = fibu_repo.synchronisiere_aktenkonto_mdb_sql()
            if isinstance(res_fibu, dict):
                bericht.fibu_sync = int(
                    res_fibu.get("synchronisiert") or res_fibu.get("synced") or res_fibu.get("count") or 0
                )
            elif isinstance(res_fibu, int):
                bericht.fibu_sync = res_fibu
            else:
                bericht.fibu_sync = 1 if res_fibu else 0
    except Exception as exc:
        bericht.konflikte += 1
        bericht.fehler.append(f"[Fibu] Spiegel-Fehler: {exc}")

    return bericht


def az_sort_schluessel(az: str) -> tuple[int, int, str]:
    """Erzeugt einen Sortierschlüssel (Jahr, Nummer, Kleinschrift) aus einem Aktenzeichen."""
    s = (az or "").strip()
    m = re.match(r"^(\d{1,4})\s*/\s*(\d+)", s)
    if m:
        j_raw = int(m.group(1))
        jahr = (2000 + j_raw) if j_raw < 100 else j_raw
        nr = int(m.group(2))
        return (jahr, nr, s.lower())
    digits = re.findall(r"\d+", s)
    if len(digits) >= 2:
        j_raw = int(digits[0])
        jahr = (2000 + j_raw) if j_raw < 100 else j_raw
        return (jahr, int(digits[1]), s.lower())
    if len(digits) == 1:
        return (0, int(digits[0]), s.lower())
    return (0, 0, s.lower())


def ermittle_akten_fuer_adresse(
    adresse_id: int,
    *,
    akten_repo: AktenRepository | None = None,
    connect_pg_fn: Any = None,
    pg_erlaubt: bool = True,
    exclude_az: str = "",
) -> list[dict[str, Any]]:
    """
    Ermittelt alle Akten zu einer Adress-ID aus PostgreSQL,
    sortiert: zuerst aktive Akten (absteigend nach AZ), danach abgelegte Akten (absteigend nach AZ).
    """
    aid = int(adresse_id or 0)
    if aid <= 0:
        return []
    exclude_norm = (exclude_az or "").strip().lower()

    raw_rows: list[dict[str, Any]] = []
    if pg_erlaubt:
        conn_ctx = None
        if akten_repo is not None and akten_repo.ist_pg_erreichbar(max_alter_sek=5.0, timeout_sek=0.5):
            try:
                conn_ctx = akten_repo._connect_pg(timeout_sek=2)
            except Exception:
                conn_ctx = None
        elif connect_pg_fn is not None:
            try:
                conn_ctx = connect_pg_fn()
            except Exception:
                conn_ctx = None

        if conn_ctx is not None:
            try:
                with conn_ctx as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT * FROM public.akten;")
                        cols = [str(d[0]).lower() for d in (cur.description or [])]
                        raw_rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            except Exception:
                raw_rows = []

    treffer: list[dict[str, Any]] = []
    gesehen_az: set[str] = set()
    for row in raw_rows:
        az_val = str(row.get("az") or row.get("aktenzeichen") or "").strip()
        if not az_val:
            continue
        az_low = az_val.lower()
        if (exclude_norm and az_low == exclude_norm) or az_low in gesehen_az:
            continue

        gefunden = False
        for prefix in ("mandant", "gegner", "gerichte", "gericht", "andere", "sonstige"):
            for slot in range(1, 10):
                raw_slot = row.get(f"{prefix}{slot}")
                if raw_slot is None or isinstance(raw_slot, bool):
                    continue
                try:
                    slot_id = int(round(float(str(raw_slot).strip().replace(",", "."))))
                except ValueError:
                    continue
                if slot_id == aid:
                    gefunden = True
                    break
            if gefunden:
                break

        if not gefunden:
            continue

        gesehen_az.add(az_low)
        abl_raw = (
            row.get("ablagedat")
            or row.get("ablage_dat")
            or row.get("ablagedatum")
            or row.get("ablage_datum")
            or row.get("ablage")
        )
        ist_abl = bool(abl_raw is not None and str(abl_raw).strip() not in ("", "0", "None", "null", "NaT", "nan"))
        treffer.append({"az": az_val, "ist_abgelegt": ist_abl})

    treffer.sort(
        key=lambda item: (
            1 if bool(item.get("ist_abgelegt")) else 0,
            [-x for x in az_sort_schluessel(str(item["az"]))[:2]],
            str(item["az"]).lower(),
        )
    )
    return treffer