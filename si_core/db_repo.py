# -*- coding: utf-8 -*-
r"""
Gemeinsamer Adress- und Schema-Baustein fuer SokoIur (si_core).
Stellt DbConfig, die Schema-Definition und -Reparatur fuer public.adressen,
AdressRepository, das SQLite-freie OfflinePgJournal (JSON), die Aufloesung
zwischen Netzwerk-PostgreSQL und Offline-PostgreSQL sowie die einheitliche
Ampel-Statusberechnung fuer alle SokoIur-Module bereit.
"""
from __future__ import annotations

import json
import os
import socket
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from .siu_io import (
    SiuManager,
    cx_datum_zeit,
    get_offline_pg_journal_path,
    lade_offline_pg_konfig,
    lese_aktiven_db_modus,
)

try:
    import pyodbc
except ImportError:
    pyodbc = None

try:
    import psycopg
    from psycopg import sql as pg_sql
except ImportError:
    psycopg = None
    pg_sql = None


STANDARD_FIELDS: tuple[str, ...] = (
    "ID",
    "Stand",
    "Anrede",
    "Titel",
    "Briefanrede",
    "Name",
    "Vorname",
    "Strasse",
    "PLZ",
    "Ort",
    "TelGeschäftl",
    "HandyGeschäftl",
    "FaxGeschäftl",
    "EMailGeschäftl",
    "Homepage",
    "TelPrivat",
    "HandyPrivat",
    "FaxPrivat",
    "EMailPrivat",
    "HomepagePrivat",
    "Kto",
    "BLZ",
    "Bank",
    "Nationalität",
    "Familienstand",
    "Beruf",
    "Funktion",
    "Geburtsdatum",
    "Geburtsname",
    "Geburtsort",
    "Bemerkung1",
    "Bemerkung2",
    "Cloudlink",
    "Cloudpw",
    "SyncUuid",
    "CardDavEtag",
    "CardDavSyncStand",
)

ADRESSEN_SPALTEN: list[tuple[str, str]] = [
    ("id", "INTEGER PRIMARY KEY"),
    ("stand", "TEXT"),
    ("sync_uuid", "TEXT"),
    ("updated_at", "TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP"),
    ("created_at", "TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP"),
    ("deleted_at", "TIMESTAMPTZ"),
    ("is_deleted", "BOOLEAN DEFAULT FALSE"),
    ("anrede", "TEXT"),
    ("titel", "TEXT"),
    ("briefanrede", "TEXT"),
    ("name", "TEXT"),
    ("vorname", "TEXT"),
    ("strasse", "TEXT"),
    ("plz", "TEXT"),
    ("ort", "TEXT"),
    ("tel_geschaeftl", "TEXT"),
    ("handy_geschaeftl", "TEXT"),
    ("fax_geschaeftl", "TEXT"),
    ("email_geschaeftl", "TEXT"),
    ("homepage", "TEXT"),
    ("tel_privat", "TEXT"),
    ("handy_privat", "TEXT"),
    ("fax_privat", "TEXT"),
    ("email_privat", "TEXT"),
    ("homepage_privat", "TEXT"),
    ("kto", "TEXT"),
    ("blz", "TEXT"),
    ("bank", "TEXT"),
    ("nationalitaet", "TEXT"),
    ("familienstand", "TEXT"),
    ("religion", "TEXT"),
    ("beruf", "TEXT"),
    ("funktion", "TEXT"),
    ("geburtsdatum", "TEXT"),
    ("geburtsname", "TEXT"),
    ("geburtsort", "TEXT"),
    ("bemerkungen1", "TEXT"),
    ("bemerkungen2", "TEXT"),
    ("bemerkung1", "TEXT"),
    ("bemerkung2", "TEXT"),
    ("rsv", "TEXT"),
    ("rsv_vers_nr", "TEXT"),
    ("rsv_vn_name", "TEXT"),
    ("rsv_sb", "TEXT"),
    ("versicherung", "TEXT"),
    ("versicherungsart", "TEXT"),
    ("vers_nr", "TEXT"),
    ("vers_name_vn", "TEXT"),
    ("honorar", "TEXT"),
    ("fremdgeld", "TEXT"),
    ("auslagen", "TEXT"),
    ("auslagen_b", "TEXT"),
    ("cloudlink", "TEXT"),
    ("cloudpw", "TEXT"),
    ("carddav_uid", "TEXT"),
    ("carddav_etag", "TEXT"),
    ("carddav_sync_stand", "TEXT"),
]

ADRESSEN_CREATE_SQL = """
    CREATE TABLE IF NOT EXISTS public.adressen (
        id INTEGER PRIMARY KEY,
        stand TEXT,
        sync_uuid TEXT,
        updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
        created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
        deleted_at TIMESTAMPTZ,
        is_deleted BOOLEAN DEFAULT FALSE,
        anrede TEXT,
        titel TEXT,
        briefanrede TEXT,
        name TEXT,
        vorname TEXT,
        strasse TEXT,
        plz TEXT,
        ort TEXT,
        tel_geschaeftl TEXT,
        handy_geschaeftl TEXT,
        fax_geschaeftl TEXT,
        email_geschaeftl TEXT,
        homepage TEXT,
        tel_privat TEXT,
        handy_privat TEXT,
        fax_privat TEXT,
        email_privat TEXT,
        homepage_privat TEXT,
        kto TEXT,
        blz TEXT,
        bank TEXT,
        nationalitaet TEXT,
        familienstand TEXT,
        religion TEXT,
        beruf TEXT,
        funktion TEXT,
        geburtsdatum TEXT,
        geburtsname TEXT,
        geburtsort TEXT,
        bemerkungen1 TEXT,
        bemerkungen2 TEXT,
        bemerkung1 TEXT,
        bemerkung2 TEXT,
        rsv TEXT,
        rsv_vers_nr TEXT,
        rsv_vn_name TEXT,
        rsv_sb TEXT,
        versicherung TEXT,
        versicherungsart TEXT,
        vers_nr TEXT,
        vers_name_vn TEXT,
        honorar TEXT,
        fremdgeld TEXT,
        auslagen TEXT,
        auslagen_b TEXT,
        cloudlink TEXT,
        cloudpw TEXT,
        carddav_uid TEXT,
        carddav_etag TEXT,
        carddav_sync_stand TEXT
    );
"""


@dataclass
class DbConfig:
    backend: str = "mdb"                        # "mdb" | "postgres"
    mdb_spiegel_aktiv: bool = True              # True = parallel in adressen.mdb spiegeln; False = abschalten
    akten_mdb_spiegel_aktiv: bool | None = None # None = übernimmt mdb_spiegel_aktiv; True/False = explizit für akten.mdb
    pg_host: str = ""
    pg_port: int = 5432
    pg_dbname: str = "sokoiur_adressen"
    pg_user: str = ""
    pg_password: str = ""
    pg_sslmode: str = "prefer"


def pg_repariere_adressen_schema(cfg: DbConfig, db_name: str, neu_anlegen: bool = False) -> tuple[bool, list[str]]:
    """Prüft und repariert (oder erstellt neu) das Schema von public.adressen in PostgreSQL."""
    if psycopg is None or pg_sql is None:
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
                    cur.execute("DROP TABLE IF EXISTS public.adressen CASCADE;")
                    cur.execute(ADRESSEN_CREATE_SQL)
                    meldungen.append("Tabelle 'public.adressen' wurde komplett neu erstellt.")
                else:
                    cur.execute("SELECT to_regclass('public.adressen') IS NOT NULL;")
                    tabelle_vorhanden = bool((cur.fetchone() or [False])[0])

                    if not tabelle_vorhanden:
                        cur.execute(ADRESSEN_CREATE_SQL)
                        meldungen.append("Tabelle 'adressen' wurde in PostgreSQL angelegt.")
                    else:
                        cur.execute(
                            """
                            SELECT LOWER(column_name)
                            FROM information_schema.columns
                            WHERE table_schema = 'public' AND table_name = 'adressen';
                            """
                        )
                        vorhandene_spalten = {str(r[0]) for r in cur.fetchall()}
                        ergaenzte: list[str] = []

                        for col_name, col_type in ADRESSEN_SPALTEN:
                            if col_name.lower() not in vorhandene_spalten:
                                add_type = "INTEGER" if col_type.upper().startswith("INTEGER") else col_type
                                cur.execute(
                                    pg_sql.SQL("ALTER TABLE public.adressen ADD COLUMN IF NOT EXISTS {} {}").format(
                                        pg_sql.Identifier(col_name),
                                        pg_sql.SQL(add_type),
                                    )
                                )
                                ergaenzte.append(col_name)

                        if ergaenzte:
                            meldungen.append(
                                "Fehlende Spalten in 'public.adressen' automatisch ergänzt: "
                                + ", ".join(ergaenzte)
                            )
                        else:
                            meldungen.append("Schema von 'public.adressen' ist vollständig.")

                cur.execute(
                    """
                    DO $$
                    BEGIN
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_constraint
                            WHERE conrelid = 'public.adressen'::regclass AND contype = 'p'
                        ) THEN
                            ALTER TABLE public.adressen ADD PRIMARY KEY (id);
                        END IF;
                    END
                    $$;
                    """
                )
                cur.execute("UPDATE public.adressen SET sync_uuid = NULL WHERE sync_uuid = '';")
                cur.execute("DROP INDEX IF EXISTS public.uq_adressen_sync_uuid;")
                cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_adressen_sync_uuid ON public.adressen (sync_uuid);")
            conn.commit()
        return True, meldungen
    except Exception as exc_schema:
        return False, [f"Schema-Prüfung/Reparatur fehlgeschlagen: {exc_schema}"]


class AdressRepository:
    """
    Gemeinsames Repository für SokoIur-Module:
    - PostgreSQL (Netzwerk-PG oder Offline-PG über übergebene DbConfig)
    - Parallele Führung mit adressen.mdb (inkl. Schalter zum späteren Abschalten)
    """

    def __init__(self, siu: SiuManager, cfg: DbConfig) -> None:
        self.siu = siu
        self.cfg = cfg

    def ist_online_erreichbar(self, timeout_sek: float = 2.0) -> tuple[bool, str]:
        if self.cfg.backend == "postgres":
            host = (self.cfg.pg_host or "").strip()
            port = int(self.cfg.pg_port or 5432)
            if not host:
                return False, "Kein PostgreSQL-Host konfiguriert."
            try:
                with socket.create_connection((host, port), timeout=max(0.2, float(timeout_sek))):
                    pass
            except OSError as exc:
                return False, f"PostgreSQL ({host}:{port}) nicht erreichbar: {exc}"

            if self.cfg.mdb_spiegel_aktiv:
                mdb_path = self.siu.pfad_netz / "adressen.mdb"
                try:
                    if not mdb_path.exists():
                        return False, f"Netz-MDB nicht erreichbar: {mdb_path}"
                except OSError as exc:
                    return False, f"Netzpfad nicht erreichbar: {exc}"

            return True, f"PostgreSQL ({host}:{port}) erreichbar."

        mdb_path = self.siu.pfad_netz / "adressen.mdb"
        try:
            if not mdb_path.exists():
                return False, f"adressen.mdb nicht erreichbar: {mdb_path}"
        except OSError as exc:
            return False, f"Netzpfad nicht erreichbar: {exc}"

        return True, f"Netz-MDB erreichbar: {mdb_path}"

    def _connect_pg(self, timeout_sek: float = 2.0):
        if psycopg is None:
            raise RuntimeError("Das Paket 'psycopg' ist nicht installiert.")
        return psycopg.connect(
            host=self.cfg.pg_host,
            port=self.cfg.pg_port,
            dbname=self.cfg.pg_dbname,
            user=self.cfg.pg_user,
            password=self.cfg.pg_password,
            sslmode=self.cfg.pg_sslmode,
            connect_timeout=max(1, int(round(float(timeout_sek)))),
        )

    def _connect_mdb(self, autocommit: bool = False):
        if pyodbc is None:
            raise RuntimeError("Das Paket 'pyodbc' ist nicht installiert.")
        mdb_path = self.siu.pfad_netz / "adressen.mdb"
        if not mdb_path.exists():
            raise FileNotFoundError(f"Datenbank nicht gefunden: {mdb_path}")
        conn_str = r"DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};" f"DBQ={mdb_path};"
        return pyodbc.connect(conn_str, autocommit=autocommit)

    def ensure_postgres_schema(self) -> None:
        if self.cfg.backend != "postgres":
            return
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                cur.execute(ADRESSEN_CREATE_SQL)
                cur.execute("UPDATE public.adressen SET sync_uuid = NULL WHERE sync_uuid = '';")
                cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_adressen_sync_uuid ON public.adressen (sync_uuid);")
            conn.commit()

    def _pg_row_to_dict(self, cols: list[str], row: tuple[Any, ...]) -> dict[str, Any]:
        raw_map = {cols[i].lower(): ("" if row[i] is None else row[i]) for i in range(len(cols))}
        key_map = {
            "id": "ID",
            "stand": "Stand",
            "anrede": "Anrede",
            "titel": "Titel",
            "briefanrede": "Briefanrede",
            "name": "Name",
            "vorname": "Vorname",
            "strasse": "Strasse",
            "plz": "PLZ",
            "ort": "Ort",
            "tel_geschaeftl": "TelGeschäftl",
            "handy_geschaeftl": "HandyGeschäftl",
            "fax_geschaeftl": "FaxGeschäftl",
            "email_geschaeftl": "EMailGeschäftl",
            "homepage": "Homepage",
            "tel_privat": "TelPrivat",
            "handy_privat": "HandyPrivat",
            "fax_privat": "FaxPrivat",
            "email_privat": "EMailPrivat",
            "homepage_privat": "HomepagePrivat",
            "kto": "Kto",
            "blz": "BLZ",
            "bank": "Bank",
            "nationalitaet": "Nationalität",
            "familienstand": "Familienstand",
            "beruf": "Beruf",
            "funktion": "Funktion",
            "geburtsdatum": "Geburtsdatum",
            "geburtsname": "Geburtsname",
            "geburtsort": "Geburtsort",
            "bemerkung1": "Bemerkung1",
            "bemerkung2": "Bemerkung2",
            "cloudlink": "Cloudlink",
            "cloudpw": "Cloudpw",
            "sync_uuid": "SyncUuid",
            "carddav_etag": "CardDavEtag",
            "carddav_sync_stand": "CardDavSyncStand",
        }
        out: dict[str, Any] = {}
        for pg_col, std_col in key_map.items():
            if pg_col in raw_map:
                out[std_col] = raw_map[pg_col]
        return out

    def _upsert_postgres_record(self, cur, rec: dict[str, Any]) -> None:
        cur.execute(
            """
            INSERT INTO public.adressen (
                id, stand, anrede, titel, briefanrede, name, vorname, strasse, plz, ort,
                tel_geschaeftl, handy_geschaeftl, fax_geschaeftl, email_geschaeftl, homepage,
                tel_privat, handy_privat, fax_privat, email_privat, homepage_privat,
                kto, blz, bank, nationalitaet, familienstand, beruf, funktion,
                geburtsdatum, geburtsname, geburtsort, bemerkung1, bemerkung2,
                cloudlink, cloudpw, sync_uuid, carddav_etag, carddav_sync_stand
            )
            VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s
            )
            ON CONFLICT (sync_uuid) DO UPDATE SET
                stand = EXCLUDED.stand,
                anrede = EXCLUDED.anrede,
                titel = EXCLUDED.titel,
                briefanrede = EXCLUDED.briefanrede,
                name = EXCLUDED.name,
                vorname = EXCLUDED.vorname,
                strasse = EXCLUDED.strasse,
                plz = EXCLUDED.plz,
                ort = EXCLUDED.ort,
                tel_geschaeftl = EXCLUDED.tel_geschaeftl,
                handy_geschaeftl = EXCLUDED.handy_geschaeftl,
                fax_geschaeftl = EXCLUDED.fax_geschaeftl,
                email_geschaeftl = EXCLUDED.email_geschaeftl,
                homepage = EXCLUDED.homepage,
                tel_privat = EXCLUDED.tel_privat,
                handy_privat = EXCLUDED.handy_privat,
                fax_privat = EXCLUDED.fax_privat,
                email_privat = EXCLUDED.email_privat,
                homepage_privat = EXCLUDED.homepage_privat,
                kto = EXCLUDED.kto,
                blz = EXCLUDED.blz,
                bank = EXCLUDED.bank,
                nationalitaet = EXCLUDED.nationalitaet,
                familienstand = EXCLUDED.familienstand,
                beruf = EXCLUDED.beruf,
                funktion = EXCLUDED.funktion,
                geburtsdatum = EXCLUDED.geburtsdatum,
                geburtsname = EXCLUDED.geburtsname,
                geburtsort = EXCLUDED.geburtsort,
                bemerkung1 = EXCLUDED.bemerkung1,
                bemerkung2 = EXCLUDED.bemerkung2,
                cloudlink = EXCLUDED.cloudlink,
                cloudpw = EXCLUDED.cloudpw,
                carddav_etag = EXCLUDED.carddav_etag,
                carddav_sync_stand = EXCLUDED.carddav_sync_stand,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                rec.get("ID"),
                str(rec.get("Stand", "") or ""),
                str(rec.get("Anrede", "") or ""),
                str(rec.get("Titel", "") or ""),
                str(rec.get("Briefanrede", "") or ""),
                str(rec.get("Name", "") or ""),
                str(rec.get("Vorname", "") or ""),
                str(rec.get("Strasse", "") or rec.get("Straße", "") or ""),
                str(rec.get("PLZ", "") or ""),
                str(rec.get("Ort", "") or ""),
                str(rec.get("TelGeschäftl", "") or ""),
                str(rec.get("HandyGeschäftl", "") or ""),
                str(rec.get("FaxGeschäftl", "") or ""),
                str(rec.get("EMailGeschäftl", "") or ""),
                str(rec.get("Homepage", "") or ""),
                str(rec.get("TelPrivat", "") or ""),
                str(rec.get("HandyPrivat", "") or ""),
                str(rec.get("FaxPrivat", "") or ""),
                str(rec.get("EMailPrivat", "") or ""),
                str(rec.get("HomepagePrivat", "") or ""),
                str(rec.get("Kto", "") or ""),
                str(rec.get("BLZ", "") or ""),
                str(rec.get("Bank", "") or ""),
                str(rec.get("Nationalität", "") or ""),
                str(rec.get("Familienstand", "") or ""),
                str(rec.get("Beruf", "") or ""),
                str(rec.get("Funktion", "") or ""),
                str(rec.get("Geburtsdatum", "") or ""),
                str(rec.get("Geburtsname", "") or ""),
                str(rec.get("Geburtsort", "") or ""),
                str(rec.get("Bemerkung1", "") or rec.get("Bemerkungen1", "") or ""),
                str(rec.get("Bemerkung2", "") or rec.get("Bemerkungen2", "") or ""),
                str(rec.get("Cloudlink", "") or ""),
                str(rec.get("Cloudpw", "") or ""),
                str(rec.get("SyncUuid", "") or ""),
                str(rec.get("CardDavEtag", "") or ""),
                str(rec.get("CardDavSyncStand", "") or ""),
            ),
        )

    def _spiegle_in_mdb(self, record: dict[str, Any], is_new: bool) -> None:
        if not self.cfg.mdb_spiegel_aktiv:
            return
        conn = self._connect_mdb(autocommit=False)
        try:
            cur = conn.cursor()
            cur.execute("SELECT TOP 1 * FROM Adressen")
            db_cols = {c[0].lower(): c[0] for c in cur.description}
            rec_id = record["ID"]

            mapped: dict[str, Any] = {}
            for k, v in record.items():
                actual = db_cols.get(k.lower())
                if actual:
                    mapped[actual] = v

            if is_new:
                cols_sql = ", ".join(f"[{c}]" for c in mapped.keys())
                qs_sql = ", ".join("?" for _ in mapped)
                cur.execute(f"INSERT INTO Adressen ({cols_sql}) VALUES ({qs_sql})", list(mapped.values()))
            else:
                set_items = [f"[{c}] = ?" for c in mapped.keys() if c.upper() != "ID"]
                params = [mapped[c] for c in mapped.keys() if c.upper() != "ID"] + [rec_id]
                if set_items:
                    cur.execute(f"UPDATE Adressen SET {', '.join(set_items)} WHERE [ID] = ?", params)
            conn.commit()
            self.siu.aktualisiere_datenstand("adressen.mdb", mit_ticks=False)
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

    def sync_mdb_changes_to_postgres(self) -> int:
        if self.cfg.backend != "postgres" or not self.cfg.mdb_spiegel_aktiv:
            return 0
        mdb_path = self.siu.pfad_netz / "adressen.mdb"
        if not mdb_path.exists():
            return 0

        conn_mdb = self._connect_mdb(autocommit=True)
        try:
            mcur = conn_mdb.cursor()
            mcur.execute("SELECT * FROM Adressen ORDER BY ID")
            mdesc = [c[0] for c in mcur.description]
            mdb_rows = [{mdesc[i]: ("" if r[i] is None else r[i]) for i in range(len(mdesc))} for r in mcur.fetchall()]
        finally:
            try:
                conn_mdb.close()
            except Exception:
                pass

        synced = 0
        with self._connect_pg() as pconn:
            with pconn.cursor() as pcur:
                pcur.execute("SELECT id, stand, sync_uuid FROM public.adressen")
                pg_by_id = {int(r[0]): (str(r[1] or ""), str(r[2] or "")) for r in pcur.fetchall() if r[0] is not None}

                for mrow in mdb_rows:
                    raw_id = mrow.get("ID")
                    if raw_id is None or str(raw_id).strip() == "":
                        continue
                    try:
                        rec_id = int(raw_id)
                    except (TypeError, ValueError):
                        continue

                    m_stand = str(mrow.get("Stand", "") or "").strip()
                    existing = pg_by_id.get(rec_id)
                    if existing is None:
                        rec_copy = dict(mrow)
                        rec_copy["ID"] = rec_id
                        rec_copy["SyncUuid"] = str(mrow.get("SyncUuid") or mrow.get("CardDavUid") or f"sokoiur-{rec_id}").strip()
                        self._upsert_postgres_record(pcur, rec_copy)
                        synced += 1
                    else:
                        pg_stand, pg_uuid = existing
                        if m_stand and m_stand != pg_stand:
                            rec_copy = dict(mrow)
                            rec_copy["ID"] = rec_id
                            rec_copy["SyncUuid"] = pg_uuid or str(mrow.get("SyncUuid") or f"sokoiur-{rec_id}").strip()
                            self._upsert_postgres_record(pcur, rec_copy)
                            synced += 1
            pconn.commit()
        return synced

    def lade_alle(self, order_by: str = "Name") -> list[dict[str, Any]]:
        safe_order = "name" if order_by.lower() != "id" else "id"
        if self.cfg.backend == "postgres":
            self.ensure_postgres_schema()
            if self.cfg.mdb_spiegel_aktiv:
                self.sync_mdb_changes_to_postgres()
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute(f"SELECT * FROM public.adressen ORDER BY {safe_order} ASC, id ASC")
                    cols = [d.name for d in cur.description]
                    return [self._pg_row_to_dict(cols, r) for r in cur.fetchall()]

        mdb_order = "Name" if safe_order == "name" else "ID"
        conn = self._connect_mdb(autocommit=True)
        try:
            cur = conn.cursor()
            cur.execute(f"SELECT * FROM Adressen ORDER BY {mdb_order}")
            cols = [c[0] for c in cur.description]
            return [{cols[i]: ("" if r[i] is None else r[i]) for i in range(len(cols))} for r in cur.fetchall()]
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def lade_nach_id(self, adresse_id: int) -> dict[str, Any] | None:
        aid = int(adresse_id or 0)
        if aid <= 0:
            return None
        if self.cfg.backend == "postgres":
            self.ensure_postgres_schema()
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT * FROM public.adressen WHERE id = %s LIMIT 1;", (aid,))
                    row = cur.fetchone()
                    if not row:
                        return None
                    cols = [d.name for d in cur.description]
                    return self._pg_row_to_dict(cols, row)

        alle = self.lade_alle(order_by="ID")
        for rec in alle:
            if str(rec.get("ID", "")).strip() == str(aid):
                return rec
        return None

    def speichere_adresse(self, record: dict[str, Any], is_new: bool = False) -> dict[str, Any]:
        rec = dict(record)
        rec["Stand"] = cx_datum_zeit()
        if not str(rec.get("SyncUuid", "") or "").strip():
            rec["SyncUuid"] = f"sokoiur-{uuid.uuid4().hex}"

        if is_new and (rec.get("ID") is None or str(rec.get("ID")).strip() == ""):
            rec["ID"] = self.siu.naechste_id_holen_und_erhoehen()

        if self.cfg.backend == "postgres":
            self.ensure_postgres_schema()
            if self.cfg.mdb_spiegel_aktiv:
                self.sync_mdb_changes_to_postgres()
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    self._upsert_postgres_record(cur, rec)
                conn.commit()
            self._spiegle_in_mdb(rec, is_new=is_new)
            return rec

        self._spiegle_in_mdb(rec, is_new=is_new)
        return rec


def baue_offline_pg_db_config(
    siu: SiuManager | None = None,
    *,
    mdb_spiegel_aktiv: bool = False,
) -> DbConfig:
    data = lade_offline_pg_konfig(siu)
    return DbConfig(
        backend="postgres",
        mdb_spiegel_aktiv=mdb_spiegel_aktiv,
        akten_mdb_spiegel_aktiv=False,
        pg_host=str(data["host"]),
        pg_port=int(data["port"]),
        pg_dbname=str(data["dbname"]),
        pg_user=str(data["user"]),
        pg_password=str(data["password"]),
        pg_sslmode=str(data["sslmode"]),
    )


def pruefe_offline_pg_verfuegbar(
    siu: SiuManager | None = None,
    timeout_sek: float = 1.5,
) -> tuple[bool, str, DbConfig]:
    from .siu_io import ist_offline_pg_konfiguriert

    mgr = siu if siu is not None else SiuManager()
    off_cfg = baue_offline_pg_db_config(mgr, mdb_spiegel_aktiv=False)
    if not ist_offline_pg_konfiguriert(mgr):
        return False, "Keine Offline-Postgres eingerichtet.", off_cfg

    host = (off_cfg.pg_host or "").strip()
    port = int(off_cfg.pg_port or 5432)
    if not host:
        return False, "Keine Offline-Postgres eingerichtet (Host fehlt).", off_cfg

    try:
        with socket.create_connection((host, port), timeout=max(0.2, float(timeout_sek))):
            pass
    except OSError as exc:
        return (
            False,
            f"Offline-Postgres ({host}:{port}/{off_cfg.pg_dbname}) ist nicht erreichbar: {exc}",
            off_cfg,
        )

    if psycopg is not None:
        try:
            with _connect_pg_cfg(off_cfg, timeout_sek=max(1.0, float(timeout_sek))) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1;")
                    cur.fetchone()
        except Exception as exc:
            return (
                False,
                f"Offline-Postgres ({host}:{port}/{off_cfg.pg_dbname}) ist nicht erreichbar: {exc}",
                off_cfg,
            )

    return True, f"Offline-Postgres ({host}:{port}/{off_cfg.pg_dbname}) erreichbar.", off_cfg


def resolve_active_pg_config(
    siu: SiuManager,
    netz_cfg: DbConfig,
    *,
    datenbank_override: str | None = None,
) -> tuple[str, DbConfig]:
    modus = lese_aktiven_db_modus(siu)
    if modus == "offline":
        off_cfg = baue_offline_pg_db_config(siu, mdb_spiegel_aktiv=False)
        if datenbank_override:
            off_cfg.pg_dbname = datenbank_override
        return "offline", off_cfg

    eff_cfg = DbConfig(
        backend="postgres",
        mdb_spiegel_aktiv=bool(netz_cfg.mdb_spiegel_aktiv),
        akten_mdb_spiegel_aktiv=netz_cfg.akten_mdb_spiegel_aktiv,
        pg_host=netz_cfg.pg_host,
        pg_port=int(netz_cfg.pg_port or 5432),
        pg_dbname=(datenbank_override or netz_cfg.pg_dbname or "sokoiur_adressen"),
        pg_user=netz_cfg.pg_user,
        pg_password=netz_cfg.pg_password,
        pg_sslmode=netz_cfg.pg_sslmode or "prefer",
    )
    return "network", eff_cfg


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return bytes(obj).hex()
    return obj


def _pg_type_from_info_schema(data_type: str, udt_name: str, char_max_len: int | None) -> str:
    dt = (data_type or "").lower()
    udt = (udt_name or "").lower()
    if dt == "integer" or udt in ("int4", "serial"):
        return "INTEGER"
    if dt == "bigint" or udt in ("int8", "bigserial"):
        return "BIGINT"
    if dt == "smallint" or udt in ("int2", "smallserial"):
        return "SMALLINT"
    if dt == "boolean" or udt == "bool":
        return "BOOLEAN"
    if dt == "numeric" or udt == "numeric":
        return "NUMERIC"
    if dt in ("real", "double precision") or udt in ("float4", "float8"):
        return "DOUBLE PRECISION"
    if dt == "timestamp without time zone" or udt == "timestamp":
        return "TIMESTAMP"
    if dt == "timestamp with time zone" or udt == "timestamptz":
        return "TIMESTAMPTZ"
    if dt == "date" or udt == "date":
        return "DATE"
    if dt == "bytea" or udt == "bytea":
        return "BYTEA"
    if dt == "character varying" and char_max_len:
        return f"VARCHAR({int(char_max_len)})"
    return "TEXT"


def _connect_pg_cfg(cfg: DbConfig, dbname: str | None = None, timeout_sek: float = 3.0):
    if psycopg is None or pg_sql is None:
        raise RuntimeError("Das Paket 'psycopg' ist nicht installiert.")
    target_db = (dbname or cfg.pg_dbname or "postgres").strip()
    return psycopg.connect(
        host=cfg.pg_host,
        port=int(cfg.pg_port or 5432),
        dbname=target_db,
        user=cfg.pg_user,
        password=cfg.pg_password,
        sslmode=cfg.pg_sslmode or "prefer",
        connect_timeout=max(1, int(round(float(timeout_sek)))),
    )


def spiegle_postgres_nach_offline_pg(
    netz_cfg: DbConfig,
    offline_cfg: DbConfig,
    *,
    datenbank_anlegen_falls_fehlend: bool = True,
    progress_cb: Callable[[str, str, int | None, int | None], None] | None = None,
) -> dict[str, Any]:
    if psycopg is None or pg_sql is None:
        raise RuntimeError("Das Paket 'psycopg' ist nicht installiert.")

    bericht: dict[str, Any] = {
        "ok": False,
        "tabellen": [],
        "zeilen_gesamt": 0,
        "neue_tabellen": [],
        "fehler": [],
    }

    if datenbank_anlegen_falls_fehlend and offline_cfg.pg_dbname:
        try:
            with _connect_pg_cfg(offline_cfg, "postgres", timeout_sek=3.0) as admin_conn:
                admin_conn.autocommit = True
                with admin_conn.cursor() as acur:
                    acur.execute("SELECT 1 FROM pg_database WHERE datname = %s;", (offline_cfg.pg_dbname,))
                    if acur.fetchone() is None:
                        acur.execute(
                            pg_sql.SQL("CREATE DATABASE {}").format(pg_sql.Identifier(offline_cfg.pg_dbname))
                        )
                        bericht["neue_tabellen"].append(f"DB:{offline_cfg.pg_dbname}")
        except Exception as exc_db:
            bericht["fehler"].append(f"Lokale DB '{offline_cfg.pg_dbname}' konnte nicht geprüft/angelegt werden: {exc_db}")

    with _connect_pg_cfg(netz_cfg, netz_cfg.pg_dbname, timeout_sek=4.0) as src_conn, _connect_pg_cfg(
        offline_cfg, offline_cfg.pg_dbname, timeout_sek=4.0
    ) as dst_conn:
        with src_conn.cursor() as scur:
            scur.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                ORDER BY table_name ASC;
                """
            )
            tabellen = [str(r[0]) for r in (scur.fetchall() or []) if r and r[0]]

        gesamt_tbl = len(tabellen)
        for idx, tbl in enumerate(tabellen, start=1):
            if progress_cb:
                progress_cb(
                    f"Spiegle Tabelle {idx}/{gesamt_tbl}: public.{tbl}",
                    "Lese Schema & Primärschlüssel...",
                    idx - 1,
                    max(1, gesamt_tbl),
                )

            with src_conn.cursor() as scur:
                scur.execute(
                    """
                    SELECT column_name, data_type, udt_name, character_maximum_length
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = %s
                    ORDER BY ordinal_position ASC;
                    """,
                    (tbl,),
                )
                cols_info = scur.fetchall() or []
                if not cols_info:
                    continue

                scur.execute(
                    """
                    SELECT kcu.column_name
                    FROM information_schema.table_constraints tc
                    JOIN information_schema.key_column_usage kcu
                      ON tc.constraint_name = kcu.constraint_name
                     AND tc.table_schema = kcu.table_schema
                    WHERE tc.table_schema = 'public'
                      AND tc.table_name = %s
                      AND tc.constraint_type = 'PRIMARY KEY'
                    ORDER BY kcu.ordinal_position ASC;
                    """,
                    (tbl,),
                )
                pk_cols = [str(r[0]) for r in (scur.fetchall() or []) if r and r[0]]

                col_names = [str(c[0]) for c in cols_info]
                scur.execute(
                    pg_sql.SQL("SELECT {} FROM public.{}").format(
                        pg_sql.SQL(", ").join(pg_sql.Identifier(c) for c in col_names),
                        pg_sql.Identifier(tbl),
                    )
                )
                rows = scur.fetchall() or []

            with dst_conn.cursor() as dcur:
                dcur.execute("SELECT to_regclass(%s) IS NOT NULL;", (f"public.{tbl}",))
                existierte_vorher = bool((dcur.fetchone() or [False])[0])
                if not existierte_vorher:
                    bericht["neue_tabellen"].append(tbl)

                col_defs_sql = []
                for c_name, d_type, udt_name, char_len in cols_info:
                    pg_t = _pg_type_from_info_schema(str(d_type or ""), str(udt_name or ""), char_len)
                    col_defs_sql.append(pg_sql.SQL("{} {}").format(pg_sql.Identifier(str(c_name)), pg_sql.SQL(pg_t)))

                if pk_cols:
                    col_defs_sql.append(
                        pg_sql.SQL("PRIMARY KEY ({})").format(
                            pg_sql.SQL(", ").join(pg_sql.Identifier(p) for p in pk_cols)
                        )
                    )

                dcur.execute(
                    pg_sql.SQL("CREATE TABLE IF NOT EXISTS public.{} ({});").format(
                        pg_sql.Identifier(tbl),
                        pg_sql.SQL(", ").join(col_defs_sql),
                    )
                )

                dcur.execute(
                    """
                    SELECT LOWER(column_name)
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = %s;
                    """,
                    (tbl,),
                )
                dst_cols = {str(r[0]) for r in (dcur.fetchall() or [])}
                for c_name, d_type, udt_name, char_len in cols_info:
                    if str(c_name).lower() not in dst_cols:
                        pg_t = _pg_type_from_info_schema(str(d_type or ""), str(udt_name or ""), char_len)
                        dcur.execute(
                            pg_sql.SQL("ALTER TABLE public.{} ADD COLUMN IF NOT EXISTS {} {};").format(
                                pg_sql.Identifier(tbl),
                                pg_sql.Identifier(str(c_name)),
                                pg_sql.SQL(pg_t),
                            )
                        )

                dcur.execute(pg_sql.SQL("TRUNCATE TABLE public.{};").format(pg_sql.Identifier(tbl)))

                if rows:
                    ins_sql = pg_sql.SQL("INSERT INTO public.{} ({}) VALUES ({});").format(
                        pg_sql.Identifier(tbl),
                        pg_sql.SQL(", ").join(pg_sql.Identifier(c) for c in col_names),
                        pg_sql.SQL(", ").join(pg_sql.Placeholder() for _ in col_names),
                    )
                    dcur.executemany(ins_sql, [tuple(r) for r in rows])

            dst_conn.commit()
            bericht["tabellen"].append({"tabelle": tbl, "zeilen": len(rows)})
            bericht["zeilen_gesamt"] += len(rows)

    bericht["ok"] = True
    return bericht


@dataclass
class PostgresKonfliktEintrag:
    journal_id: int
    tabelle: str
    pk_spalte: str
    pk_wert: str
    operation: str
    offline_daten: dict[str, Any]
    netz_daten: dict[str, Any]
    basis_daten: dict[str, Any]


@dataclass
class PostgresSyncErgebnis:
    netz_erreichbar: bool = False
    angewendet: int = 0
    konflikte_erkannt: int = 0
    behalten_offline: int = 0
    behalten_netz: int = 0
    verbleibend_offen: int = 0
    fehler: list[str] = field(default_factory=list)


class OfflinePgJournal:
    """
    Zentrales JSON-Änderungs-/Staging-Journal für Offline-PostgreSQL-Änderungen
    aller SokoIur-Module über si_core (ohne SQLite).
    """

    def __init__(self, siu: SiuManager | None = None, db_path: Path | None = None) -> None:
        self.siu = siu if siu is not None else SiuManager()
        base_path = Path(db_path) if db_path is not None else get_offline_pg_journal_path(self.siu)
        self.db_path = base_path.with_suffix(".json") if base_path.suffix.lower() == ".sqlite" else base_path

    @staticmethod
    def _norm_table(tabelle: str) -> str:
        t = (tabelle or "").strip().lower()
        return t[7:] if t.startswith("public.") else t

    def _lade_eintraege_roh(self) -> list[dict[str, Any]]:
        if not self.db_path.exists():
            return []
        try:
            raw = json.loads(self.db_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [dict(item) for item in raw if isinstance(item, dict)]
        except Exception:
            pass
        return []

    def _speichere_eintraege_roh(self, eintraege: list[dict[str, Any]]) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.db_path.with_name(f"{self.db_path.name}.tmp")
        tmp.write_text(
            json.dumps(eintraege, default=_json_safe, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, self.db_path)

    def erfasse_aenderung(
        self,
        tabelle: str,
        pk_spalte: str,
        pk_wert: Any,
        operation: str,
        payload: dict[str, Any] | None = None,
        base_row: dict[str, Any] | None = None,
        version: int = 1,
    ) -> int:
        op_norm = (operation or "").strip().upper()
        if op_norm not in ("INSERT", "UPDATE", "DELETE"):
            raise ValueError(f"Ungültige Staging-Operation: {operation!r}")

        tbl = self._norm_table(tabelle)
        pk_col = (pk_spalte or "id").strip()
        pk_str = str(pk_wert if pk_wert is not None else "").strip()
        if not tbl or not pk_str:
            raise ValueError("Tabelle und Primärschlüsselwert sind für das Staging-Journal erforderlich.")

        eintraege = self._lade_eintraege_roh()
        next_id = max([int(e.get("id") or 0) for e in eintraege] + [0]) + 1
        now_iso = datetime.now().isoformat(timespec="seconds")

        eintraege.append(
            {
                "id": next_id,
                "tabelle": tbl,
                "pk_spalte": pk_col,
                "pk_wert": pk_str,
                "operation": op_norm,
                "payload": payload or {},
                "base_row": base_row or {},
                "version": int(version or 1),
                "created_at": now_iso,
                "status": "PENDING",
            }
        )
        self._speichere_eintraege_roh(eintraege)
        return next_id

    def offene_eintraege(self) -> list[dict[str, Any]]:
        offen = [
            {
                "id": int(r.get("id") or 0),
                "tabelle": str(r.get("tabelle") or ""),
                "pk_spalte": str(r.get("pk_spalte") or "id"),
                "pk_wert": str(r.get("pk_wert") or ""),
                "operation": str(r.get("operation") or ""),
                "payload": dict(r.get("payload") or {}),
                "base_row": dict(r.get("base_row") or {}),
                "version": int(r.get("version") or 1),
                "created_at": str(r.get("created_at") or ""),
                "status": str(r.get("status") or "PENDING"),
            }
            for r in self._lade_eintraege_roh()
            if str(r.get("status") or "PENDING").upper() == "PENDING"
        ]
        offen.sort(key=lambda x: x["id"])
        return offen

    def anzahl_offen(self) -> int:
        return sum(
            1
            for r in self._lade_eintraege_roh()
            if str(r.get("status") or "PENDING").upper() == "PENDING"
        )

    def markiere_erledigt(self, journal_id: int, status: str = "SYNCED") -> None:
        eintraege = self._lade_eintraege_roh()
        geaendert = False
        for r in eintraege:
            if int(r.get("id") or 0) == int(journal_id):
                r["status"] = status
                geaendert = True
                break
        if geaendert:
            self._speichere_eintraege_roh(eintraege)


def _netz_pg_erreichbar(netz_cfg: DbConfig, timeout_sek: float = 2.0) -> tuple[bool, str]:
    host = (netz_cfg.pg_host or "").strip()
    port = int(netz_cfg.pg_port or 5432)
    if not host:
        return False, "Kein Netzwerk-PostgreSQL-Host konfiguriert."
    try:
        with socket.create_connection((host, port), timeout=max(0.2, float(timeout_sek))):
            pass
    except OSError as exc:
        return False, f"Netzwerk-PostgreSQL ({host}:{port}) nicht erreichbar: {exc}"
    if psycopg is None:
        return False, "Das Paket 'psycopg' ist nicht installiert."
    try:
        with _connect_pg_cfg(netz_cfg, netz_cfg.pg_dbname, timeout_sek=timeout_sek) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
        return True, f"Netzwerk-PostgreSQL ({host}:{port}/{netz_cfg.pg_dbname}) erreichbar."
    except Exception as exc:
        return False, f"Verbindung zu Netzwerk-PostgreSQL fehlgeschlagen: {exc}"


def pruefe_netz_pg_verfuegbar(netz_cfg: DbConfig, timeout_sek: float = 2.0) -> tuple[bool, str]:
    return _netz_pg_erreichbar(netz_cfg, timeout_sek=timeout_sek)


def _lade_aktuelle_netz_zeile(
    conn,
    tabelle: str,
    pk_spalte: str,
    pk_wert: str,
) -> dict[str, Any] | None:
    if pg_sql is None:
        return None
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL;", (f"public.{tabelle}",))
        if not bool((cur.fetchone() or [False])[0]):
            return None
        cur.execute(
            pg_sql.SQL("SELECT * FROM public.{} WHERE {}::text = %s LIMIT 1;").format(
                pg_sql.Identifier(tabelle),
                pg_sql.Identifier(pk_spalte),
            ),
            (pk_wert,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        cols = [str(d.name) for d in (cur.description or [])]
        return {cols[i]: _json_safe(row[i]) for i in range(len(cols))}


def _normalisiere_vergleichs_dict(row_dict: dict[str, Any] | None) -> dict[str, Any]:
    if not row_dict:
        return {}
    ignored = {"updated_at", "created_at", "stand", "carddav_sync_stand"}
    return {
        str(k).lower(): _json_safe(v)
        for k, v in row_dict.items()
        if str(k).lower() not in ignored
    }


def _schreibe_in_netz_pg(
    conn,
    tabelle: str,
    pk_spalte: str,
    pk_wert: str,
    operation: str,
    payload: dict[str, Any],
) -> None:
    if pg_sql is None:
        raise RuntimeError("psycopg.sql nicht verfügbar.")
    op = operation.upper()
    with conn.cursor() as cur:
        if op == "DELETE":
            cur.execute(
                pg_sql.SQL("DELETE FROM public.{} WHERE {}::text = %s;").format(
                    pg_sql.Identifier(tabelle),
                    pg_sql.Identifier(pk_spalte),
                ),
                (pk_wert,),
            )
            return

        cur.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s;
            """,
            (tabelle,),
        )
        valid_cols = {str(r[0]).lower(): str(r[0]) for r in (cur.fetchall() or [])}
        filtered: dict[str, Any] = {}
        for k, v in (payload or {}).items():
            actual_col = valid_cols.get(str(k).lower())
            if actual_col:
                filtered[actual_col] = v

        if pk_spalte.lower() in valid_cols and valid_cols[pk_spalte.lower()] not in filtered:
            pk_actual = valid_cols[pk_spalte.lower()]
            try:
                filtered[pk_actual] = int(pk_wert)
            except ValueError:
                filtered[pk_actual] = pk_wert

        if not filtered:
            return

        cols_list = list(filtered.keys())
        vals_list = [filtered[c] for c in cols_list]
        pk_actual = valid_cols.get(pk_spalte.lower(), pk_spalte)
        update_cols = [c for c in cols_list if c.lower() != pk_actual.lower()]

        if update_cols:
            stmt = pg_sql.SQL(
                "INSERT INTO public.{} ({}) VALUES ({}) ON CONFLICT ({}) DO UPDATE SET {};"
            ).format(
                pg_sql.Identifier(tabelle),
                pg_sql.SQL(", ").join(pg_sql.Identifier(c) for c in cols_list),
                pg_sql.SQL(", ").join(pg_sql.Placeholder() for _ in cols_list),
                pg_sql.Identifier(pk_actual),
                pg_sql.SQL(", ").join(
                    pg_sql.SQL("{} = EXCLUDED.{}").format(pg_sql.Identifier(c), pg_sql.Identifier(c))
                    for c in update_cols
                ),
            )
        else:
            stmt = pg_sql.SQL(
                "INSERT INTO public.{} ({}) VALUES ({}) ON CONFLICT ({}) DO NOTHING;"
            ).format(
                pg_sql.Identifier(tabelle),
                pg_sql.SQL(", ").join(pg_sql.Identifier(c) for c in cols_list),
                pg_sql.SQL(", ").join(pg_sql.Placeholder() for _ in cols_list),
                pg_sql.Identifier(pk_actual),
            )
        cur.execute(stmt, vals_list)


def offline_pg_schreiben_und_stagen(
    siu: SiuManager,
    tabelle: str,
    pk_spalte: str,
    pk_wert: Any,
    operation: str,
    payload: dict[str, Any],
    *,
    base_row: dict[str, Any] | None = None,
    datenbank_override: str | None = None,
    journal: OfflinePgJournal | None = None,
) -> int:
    off_cfg = baue_offline_pg_db_config(siu, mdb_spiegel_aktiv=False)
    if datenbank_override:
        off_cfg.pg_dbname = datenbank_override

    tbl = OfflinePgJournal._norm_table(tabelle)
    pk_str = str(pk_wert if pk_wert is not None else "").strip()
    op_norm = (operation or "").strip().upper()

    vorher_row = dict(base_row) if base_row else None
    with _connect_pg_cfg(off_cfg, off_cfg.pg_dbname, timeout_sek=3.0) as off_conn:
        if vorher_row is None and op_norm in ("UPDATE", "DELETE"):
            vorher_row = _lade_aktuelle_netz_zeile(off_conn, tbl, pk_spalte, pk_str) or {}
        _schreibe_in_netz_pg(off_conn, tbl, pk_spalte, pk_str, op_norm, payload or {})
        off_conn.commit()

    jnl = journal if journal is not None else OfflinePgJournal(siu)
    return jnl.erfasse_aenderung(
        tabelle=tbl,
        pk_spalte=pk_spalte,
        pk_wert=pk_str,
        operation=op_norm,
        payload=payload or {},
        base_row=vorher_row or {},
    )


def synchronisiere_journal_nach_netz_pg(
    netz_cfg: DbConfig,
    journal: OfflinePgJournal | None = None,
    conflict_resolver: Callable[[PostgresKonfliktEintrag], str] | None = None,
    *,
    offline_cfg: DbConfig | None = None,
) -> PostgresSyncErgebnis:
    ergebnis = PostgresSyncErgebnis()
    jnl = journal if journal is not None else OfflinePgJournal()

    erreichbar, _ = _netz_pg_erreichbar(netz_cfg, timeout_sek=2.5)
    ergebnis.netz_erreichbar = erreichbar
    if not erreichbar:
        ergebnis.verbleibend_offen = jnl.anzahl_offen()
        return ergebnis

    offene = jnl.offene_eintraege()
    if not offene:
        ergebnis.verbleibend_offen = 0
        return ergebnis

    with _connect_pg_cfg(netz_cfg, netz_cfg.pg_dbname, timeout_sek=4.0) as netz_conn:
        for entry in offene:
            jid = int(entry["id"])
            tbl = str(entry["tabelle"])
            pk_col = str(entry["pk_spalte"])
            pk_val = str(entry["pk_wert"])
            op = str(entry["operation"]).upper()
            payload = dict(entry.get("payload") or {})
            base_row = dict(entry.get("base_row") or {})

            try:
                akt_netz_row = _lade_aktuelle_netz_zeile(netz_conn, tbl, pk_col, pk_val)
                hat_basis = bool(base_row)
                netz_geaendert_seit_basis = (
                    hat_basis
                    and (
                        akt_netz_row is None
                        or _normalisiere_vergleichs_dict(akt_netz_row) != _normalisiere_vergleichs_dict(base_row)
                    )
                )

                if op in ("INSERT", "UPDATE", "DELETE") and (
                    netz_geaendert_seit_basis
                    or (op == "INSERT" and akt_netz_row is not None and _normalisiere_vergleichs_dict(akt_netz_row) != _normalisiere_vergleichs_dict(payload))
                ):
                    ergebnis.konflikte_erkannt += 1
                    konflikt = PostgresKonfliktEintrag(
                        journal_id=jid,
                        tabelle=tbl,
                        pk_spalte=pk_col,
                        pk_wert=pk_val,
                        operation=op,
                        offline_daten=payload,
                        netz_daten=akt_netz_row or {},
                        basis_daten=base_row,
                    )
                    wahl = (conflict_resolver(konflikt) if conflict_resolver else "remote").strip().lower()
                    if wahl in ("local", "offline", "keep_local"):
                        _schreibe_in_netz_pg(netz_conn, tbl, pk_col, pk_val, op, payload)
                        netz_conn.commit()
                        jnl.markiere_erledigt(jid, "SYNCED_LOCAL_WINS")
                        ergebnis.angewendet += 1
                        ergebnis.behalten_offline += 1
                    else:
                        if offline_cfg is not None and akt_netz_row:
                            try:
                                with _connect_pg_cfg(offline_cfg, offline_cfg.pg_dbname, timeout_sek=3.0) as off_conn:
                                    _schreibe_in_netz_pg(off_conn, tbl, pk_col, pk_val, "UPSERT", akt_netz_row)
                                    off_conn.commit()
                            except Exception:
                                pass
                        jnl.markiere_erledigt(jid, "DISCARDED_REMOTE_WINS")
                        ergebnis.behalten_netz += 1
                else:
                    eff_payload = dict(payload)
                    eff_pk_val = pk_val
                    if op == "INSERT" and pk_col.lower() == "id":
                        try:
                            if int(str(pk_val).strip()) < 0:
                                eff_payload.pop("id", None)
                                eff_payload.pop("ID", None)
                                with netz_conn.cursor() as id_cur:
                                    id_cur.execute(
                                        pg_sql.SQL("SELECT COALESCE(MAX({}), 0) + 1 FROM public.{};").format(
                                            pg_sql.Identifier(pk_col),
                                            pg_sql.Identifier(tbl),
                                        )
                                    )
                                    row_next = id_cur.fetchone()
                                    next_id = int(row_next[0] or 1) if row_next else 1
                                eff_payload[pk_col] = next_id
                                eff_pk_val = str(next_id)
                        except ValueError:
                            pass
                    _schreibe_in_netz_pg(netz_conn, tbl, pk_col, eff_pk_val, op, eff_payload)
                    netz_conn.commit()
                    jnl.markiere_erledigt(jid, "SYNCED")
                    ergebnis.angewendet += 1
            except Exception as exc_entry:
                try:
                    netz_conn.rollback()
                except Exception:
                    pass
                ergebnis.fehler.append(f"{tbl}[{pk_col}={pk_val}]: {exc_entry}")

    ergebnis.verbleibend_offen = jnl.anzahl_offen()
    return ergebnis


def ermittle_ampel_und_db_status(
    siu: SiuManager,
    netz_db_cfg: DbConfig,
    *,
    timeout_sek: float = 1.5,
) -> dict[str, Any]:
    """
    Zentrale 4-Stufen-Ampel und Datenbank-Statusprüfung für alle SokoIur-Module.
    Berücksichtigt beide PostgreSQL-Datenbanken (Netzwerk-PG & Offline-PG) sowie
    den aktiven Basis-Dateipfad und offene Journal-Einträge.

    Ampel-Logik:
    - Grün  (#16a34a): Aktive DB (Netz-PG oder Offline-PG) + zugehöriger Basis-Pfad OK, keine offenen Sync-Einträge
    - Blau  (#2563eb): Offline-PG + Offline-Pfad OK, aber im Offline-Modus / ungesyncte Journal-Einträge
    - Gelb  (#d97706): Eingeschränkt (z. B. DB online aber Dateipfad offline, oder umgekehrt, oder offene Syncs im Netzmodus)
    - Rot   (#dc2626): Weder aktive PostgreSQL-DB noch Dateipfad erreichbar
    """
    from .siu_io import ist_offline_pg_konfiguriert, lese_aktiven_basis_pfad

    siu.reload()
    modus = (lese_aktiven_db_modus(siu) or "network").strip().lower()
    if modus not in ("network", "offline"):
        modus = "network"

    netz_pfad = Path(siu.pfad_netz) if siu.pfad_netz else Path(".")
    netz_pfad_ok = bool(str(netz_pfad).strip() not in ("", ".") and netz_pfad.exists())
    netz_pg_ok, netz_pg_grund = pruefe_netz_pg_verfuegbar(netz_db_cfg, timeout_sek=timeout_sek)

    off_eingerichtet = ist_offline_pg_konfiguriert(siu)
    off_pg_ok, off_pg_grund, off_cfg = pruefe_offline_pg_verfuegbar(siu, timeout_sek=timeout_sek)
    aktiv_pfad = lese_aktiven_basis_pfad(siu)
    aktiv_pfad_ok = bool(str(aktiv_pfad).strip() not in ("", ".") and Path(aktiv_pfad).exists())

    offene_journal = OfflinePgJournal(siu).anzahl_offen()

    if modus == "offline":
        db_ok = off_pg_ok
        db_label = f"Offline-PG ({off_cfg.pg_dbname})"
        pfad_label = f"Offline-Pfad ({aktiv_pfad})"
        if off_pg_ok and aktiv_pfad_ok:
            code = "OFFLINE_BEREIT"
            farbe = "#2563eb"
            text = f"Offline-PG ein | Offline-Pfad ein (Sync offen: {offene_journal})"
        elif off_pg_ok or aktiv_pfad_ok:
            code = "OFFLINE_EINGESCHRAENKT"
            farbe = "#d97706"
            text = f"Offline-PG {'ein' if off_pg_ok else 'aus'} | Offline-Pfad {'ein' if aktiv_pfad_ok else 'aus'}"
        else:
            code = "OFFLINE_AUS"
            farbe = "#dc2626"
            text = "Offline-PG aus | Offline-Pfad aus"
    else:
        db_ok = netz_pg_ok
        db_label = f"Netz-PG ({netz_db_cfg.pg_dbname})"
        pfad_label = f"Netz-Pfad ({netz_pfad})"
        if netz_pg_ok and netz_pfad_ok and offene_journal == 0:
            code = "ONLINE_VOLL"
            farbe = "#16a34a"
            text = "PG ein | Netz ein"
        elif netz_pg_ok and netz_pfad_ok and offene_journal > 0:
            code = "ONLINE_SYNC_OFFEN"
            farbe = "#d97706"
            text = f"PG ein | Netz ein ({offene_journal} Offline-Änderungen unsynchronisiert)"
        elif netz_pg_ok or netz_pfad_ok:
            code = "ONLINE_TEILWEISE"
            farbe = "#d97706"
            text = f"PG {'ein' if netz_pg_ok else 'aus'} | Netz {'ein' if netz_pfad_ok else 'aus'}"
        else:
            code = "OFFLINE_TOTAL"
            farbe = "#dc2626"
            text = "PG aus | Netz aus"

    tooltip_zeilen = [
        f"Betriebsmodus: {'Offline-PostgreSQL' if modus == 'offline' else 'Netzwerk-PostgreSQL'}",
        f"Netzwerk-PG: {'erreichbar' if netz_pg_ok else 'nicht erreichbar'} ({netz_pg_grund})",
        f"Offline-PG: {'erreichbar' if off_pg_ok else ('nicht eingerichtet' if not off_eingerichtet else 'nicht erreichbar')} ({off_pg_grund})",
        f"Aktiver Dateipfad: {pfad_label} ({'OK' if aktiv_pfad_ok else 'nicht erreichbar'})",
        f"Offene Journal-Einträge: {offene_journal}",
    ]

    return {
        "modus": modus,
        "ampel_code": code,
        "ampel_farbe": farbe,
        "ampel_text": text,
        "ampel_tooltip": "\n".join(tooltip_zeilen),
        "pg_online": db_ok,
        "netz_online": aktiv_pfad_ok,
        "netz_pg_online": netz_pg_ok,
        "netz_pfad_online": netz_pfad_ok,
        "offline_pg_eingerichtet": off_eingerichtet,
        "offline_pg_online": off_pg_ok,
        "offene_journal": offene_journal,
        "db_label": db_label,
        "aktiv_pfad": str(aktiv_pfad),
    }


def ermittle_wirksame_pg_und_pfad_konfiguration(
    siu: SiuManager,
    netz_db_cfg: DbConfig,
    *,
    gewuenschter_modus: str | None = None,
    offline_pfad: Path | None = None,
    timeout_sek: float = 1.5,
) -> dict[str, Any]:
    from .siu_io import ist_offline_pg_konfiguriert, lese_aktiven_basis_pfad

    siu.reload()
    modus_wunsch = (
        (gewuenschter_modus or lese_aktiven_db_modus(siu) or "network").strip().lower()
    )
    if modus_wunsch not in ("network", "offline"):
        modus_wunsch = "network"

    netz_pfad = Path(siu.pfad_netz) if siu.pfad_netz else Path(".")
    netz_pfad_ok = bool(str(netz_pfad).strip() not in ("", ".") and netz_pfad.exists())
    netz_pg_ok, netz_pg_grund = pruefe_netz_pg_verfuegbar(netz_db_cfg, timeout_sek=timeout_sek)

    eff_off_pfad = offline_pfad if offline_pfad is not None else lese_aktiven_basis_pfad(siu)
    off_eingerichtet = ist_offline_pg_konfiguriert(siu)
    off_pfad_ok = bool(
        eff_off_pfad is not None
        and str(eff_off_pfad).strip() not in ("", ".")
        and Path(eff_off_pfad) != netz_pfad
        and Path(eff_off_pfad).exists()
        and Path(eff_off_pfad).is_dir()
    )
    off_pg_ok, off_pg_grund, off_db_cfg = pruefe_offline_pg_verfuegbar(siu, timeout_sek=timeout_sek)

    eff_netz_cfg = DbConfig(
        backend="postgres",
        mdb_spiegel_aktiv=False,
        akten_mdb_spiegel_aktiv=False,
        pg_host=netz_db_cfg.pg_host,
        pg_port=int(netz_db_cfg.pg_port or 5432),
        pg_dbname=netz_db_cfg.pg_dbname or "sokoiur_adressen",
        pg_user=netz_db_cfg.pg_user,
        pg_password=netz_db_cfg.pg_password,
        pg_sslmode=netz_db_cfg.pg_sslmode or "prefer",
    )

    if modus_wunsch == "offline":
        if not off_eingerichtet:
            return {
                "ok": False,
                "wirksamer_modus": "network",
                "db_cfg": eff_netz_cfg,
                "basis_pfad": netz_pfad,
                "offline_eingerichtet": False,
                "pg_ok": netz_pg_ok,
                "pfad_ok": netz_pfad_ok,
                "grund": "Auf diesem Arbeitsplatz ist kein Offline-Postgres eingerichtet.",
                "hinweis": (
                    "Auf diesem Arbeitsplatz ist kein Offline-Postgres eingerichtet. "
                    "Die funktionierende Netzwerk-Postgres-Version bleibt aktiv."
                ),
            }
        if not off_pg_ok:
            return {
                "ok": False,
                "wirksamer_modus": "network",
                "db_cfg": eff_netz_cfg,
                "basis_pfad": netz_pfad,
                "offline_eingerichtet": True,
                "pg_ok": False,
                "pfad_ok": off_pfad_ok,
                "grund": off_pg_grund,
                "hinweis": (
                    f"Offline-Postgres ist nicht erreichbar oder nicht vorhanden ({off_pg_grund}). "
                    "Netzwerk-Postgres bleibt aktiv."
                ),
            }
        if not off_pfad_ok:
            return {
                "ok": False,
                "wirksamer_modus": "network",
                "db_cfg": eff_netz_cfg,
                "basis_pfad": netz_pfad,
                "offline_eingerichtet": True,
                "pg_ok": True,
                "pfad_ok": False,
                "grund": f"Offline-Dateipfad nicht vorhanden: {eff_off_pfad}",
                "hinweis": (
                    f"Der Offline-Dateipfad ({eff_off_pfad}) ist nicht vorhanden oder nicht erreichbar. "
                    "Netzwerk-Postgres bleibt aktiv."
                ),
            }

        off_db_cfg.backend = "postgres"
        off_db_cfg.mdb_spiegel_aktiv = False
        off_db_cfg.akten_mdb_spiegel_aktiv = False
        return {
            "ok": True,
            "wirksamer_modus": "offline",
            "db_cfg": off_db_cfg,
            "basis_pfad": Path(eff_off_pfad),
            "offline_eingerichtet": True,
            "pg_ok": True,
            "pfad_ok": True,
            "grund": "OK",
            "hinweis": f"Offline-Postgres aktiv | Pfad: {eff_off_pfad}",
        }

    if not netz_pg_ok or not netz_pfad_ok:
        teile: list[str] = []
        if not netz_pg_ok:
            teile.append(f"Netzwerk-Postgres nicht erreichbar ({netz_pg_grund})")
        if not netz_pfad_ok:
            teile.append(f"Netzwerk-Basisverzeichnis nicht erreichbar ({netz_pfad})")
        grund_str = " | ".join(teile)
        return {
            "ok": False,
            "wirksamer_modus": "network",
            "db_cfg": eff_netz_cfg,
            "basis_pfad": netz_pfad,
            "offline_eingerichtet": off_eingerichtet,
            "pg_ok": netz_pg_ok,
            "pfad_ok": netz_pfad_ok,
            "grund": grund_str,
            "hinweis": f"{grund_str} – Netzwerk-Postgres bleibt als Standard konfiguriert.",
        }

    return {
        "ok": True,
        "wirksamer_modus": "network",
        "db_cfg": eff_netz_cfg,
        "basis_pfad": netz_pfad,
        "offline_eingerichtet": off_eingerichtet,
        "pg_ok": True,
        "pfad_ok": True,
        "grund": "OK",
        "hinweis": f"Netzwerk-Postgres aktiv | Pfad: {netz_pfad}",
    }
