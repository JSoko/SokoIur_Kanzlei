# -*- coding: utf-8 -*-
"""
Bedarfsweiser Abgleich (ohne Hintergrund-Daemon) fuer Dateibeschreibungen,
Rollen/Fremdzeichen/Fremdes Rubrum/Form/Verjaehrung, Spesen (Kopien, Porto, Reisen) sowie
Ablage-Historie (Ablagenummern.siu) zwischen *.siu-Dateien und PostgreSQL,
inklusive direktem Lesen/Schreiben ueber PostgreSQL (Netzwerk-PG oder Offline-PG
mit OfflinePgJournal-Staging ohne SQLite).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .db_repo import DbConfig, offline_pg_schreiben_und_stagen, resolve_active_pg_config
from .siu_io import (
    SiuManager,
    detect_and_decode,
    get_ini_ci,
    ist_offline_pg_konfiguriert,
    read_ini_safe,
    write_ini_cp1252,
    write_text_cp1252,
)

try:
    import psycopg
except ImportError:
    psycopg = None


BEREICH_SEKTIONS_MAP: dict[str, str] = {
    "Dokumente": "DateiBemerkung",
    "Cloud": "CloudBemerkung",
    "Bea": "BeaBemerkung",
}

KATEGORIEN_ROLLEN: tuple[str, ...] = ("Mandant", "Gegner", "Gerichte", "Andere")
SPESEN_ARTEN: tuple[str, ...] = ("Kopien", "Porto", "Reisen")


@dataclass
class AbgleichEintrag:
    bereich: str            # "dateibeschreibung" | "rollen_form" | "spesen" | "ablage_historie"
    schluessel: str
    beschreibung: str
    siu_pfad: str
    siu_wert: str
    db_wert: str
    status: str             # "gleich" | "nur_siu" | "nur_db" | "konflikt"
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class AbgleichErgebnis:
    eintraege: list[AbgleichEintrag] = field(default_factory=list)
    uebernommen_in_db: int = 0
    uebernommen_in_siu: int = 0
    konflikte_geloest: int = 0
    uebersprungen: int = 0
    fehler: list[str] = field(default_factory=list)

    @property
    def konflikte(self) -> list[AbgleichEintrag]:
        return [e for e in self.eintraege if e.status == "konflikt"]


def _normalisiere_wert(val: Any) -> str:
    if val is None:
        return ""
    return str(val).replace("\r\n", "\n").replace("\r", "\n").strip()


def _parse_az_jahr_nr(az: str) -> tuple[str, str]:
    raw = (az or "").strip()
    if "/" in raw:
        j, n = raw.split("/", 1)
        return j.strip(), n.strip()
    if len(raw) >= 3 and raw[:2].isdigit():
        return raw[:2], raw[2:].strip()
    return "", raw


def _normalisiere_unterordner(uo: str) -> str:
    return _normalisiere_wert(uo).replace("\\", "/").strip("/")


def _normalisiere_historie_string(raw_val: Any) -> str:
    txt = _normalisiere_wert(raw_val).replace("\n", ",")
    if not txt:
        return ""
    teile: list[str] = []
    gesehen: set[str] = set()
    for part in txt.split(","):
        item = part.strip()
        if not item:
            continue
        low = item.lower()
        if low not in gesehen:
            gesehen.add(low)
            teile.append(item)
    return ", ".join(teile)


def _normalisiere_spesen_zeile(art: str, row: list[str] | tuple[str, ...]) -> list[str]:
    clean = [_normalisiere_wert(x) for x in (row or [])]
    if art == "Kopien":
        while len(clean) < 3:
            clean.append("")
        return clean[:3]
    while len(clean) < 4:
        clean.append("")
    return clean[:4]


def _serialisiere_spesen_liste(art: str, zeilen: list[list[str]]) -> str:
    norm_rows = [_normalisiere_spesen_zeile(art, r) for r in (zeilen or []) if any(_normalisiere_wert(x) for x in r)]
    return "\n".join("\t".join(r) for r in norm_rows)


def _deserialisiere_spesen_liste(art: str, raw_txt: str) -> list[list[str]]:
    txt = _normalisiere_wert(raw_txt)
    if not txt:
        return []
    out: list[list[str]] = []
    for ln in txt.splitlines():
        if not ln.strip():
            continue
        out.append(_normalisiere_spesen_zeile(art, ln.split("\t")))
    return out


class AktenMetadatenAbgleich:
    """
    Zentraler Baustein in si_core fuer:
    - direktes Lesen/Schreiben von Dateibeschreibungen, Rollen/Fremdzeichen/Fremdes Rubrum/Form/Verjaehrung,
      Spesen (Kopien, Porto, Reisen) sowie Ablage-Historie ueber PostgreSQL
      (Netzwerk-PG oder Offline-PG inkl. OfflinePgJournal-Staging, ohne SQLite)
    - bedarfsweisen manuellen Abgleich zwischen *.siu-Dateien und PostgreSQL (in si_konfig)
    """

    CREATE_DATEIBESCHREIBUNGEN_SQL = """
        CREATE TABLE IF NOT EXISTS public.akte_dateibeschreibungen (
            id BIGSERIAL PRIMARY KEY,
            az TEXT NOT NULL,
            bereich TEXT NOT NULL,
            unterordner TEXT NOT NULL DEFAULT '',
            dateiname TEXT NOT NULL,
            beschreibung TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (az, bereich, unterordner, dateiname)
        );
    """

    CREATE_ROLLEN_FORM_SQL = """
        CREATE TABLE IF NOT EXISTS public.akte_rollen_form (
            id BIGSERIAL PRIMARY KEY,
            az TEXT NOT NULL,
            feld_typ TEXT NOT NULL,
            kategorie TEXT NOT NULL DEFAULT '',
            slot INTEGER NOT NULL DEFAULT 0,
            feld_name TEXT NOT NULL,
            wert TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (az, feld_typ, kategorie, slot, feld_name)
        );
    """

    CREATE_SPESEN_SQL = """
        CREATE TABLE IF NOT EXISTS public.akte_spesen (
            id BIGSERIAL PRIMARY KEY,
            az TEXT NOT NULL,
            spesen_art TEXT NOT NULL,
            eintraege_text TEXT NOT NULL DEFAULT '',
            summe_wert TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (az, spesen_art)
        );
    """

    CREATE_ABLAGE_HISTORIE_SQL = """
        CREATE TABLE IF NOT EXISTS public.akte_ablage_historie (
            id BIGSERIAL PRIMARY KEY,
            az TEXT UNIQUE NOT NULL,
            historie_text TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
    """

    def __init__(self, siu: SiuManager, db_cfg: DbConfig, netz_pfad: Path | None = None) -> None:
        self.siu = siu
        self.db_cfg = db_cfg
        self.netz_pfad = Path(netz_pfad) if netz_pfad is not None else Path(siu.pfad_netz)

    def _effective_pg(self) -> tuple[str, DbConfig]:
        return resolve_active_pg_config(self.siu, self.db_cfg)

    def _connect_pg(self, timeout_sek: int = 3):
        if psycopg is None:
            raise RuntimeError("Das Paket 'psycopg' ist nicht installiert.")
        _, eff_cfg = self._effective_pg()
        if not (eff_cfg.pg_host or "").strip():
            raise RuntimeError("Kein PostgreSQL-Host in der Konfiguration hinterlegt.")
        return psycopg.connect(
            host=eff_cfg.pg_host,
            port=int(eff_cfg.pg_port or 5432),
            dbname=eff_cfg.pg_dbname,
            user=eff_cfg.pg_user,
            password=eff_cfg.pg_password,
            sslmode=eff_cfg.pg_sslmode,
            connect_timeout=max(1, int(timeout_sek)),
        )

    def _pg_verfuegbar(self) -> bool:
        if psycopg is None:
            return False
        _, eff_cfg = self._effective_pg()
        return bool((eff_cfg.pg_host or "").strip())

    def ensure_schema(self) -> None:
        with self._connect_pg(timeout_sek=3) as conn:
            with conn.cursor() as cur:
                cur.execute(self.CREATE_DATEIBESCHREIBUNGEN_SQL)
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_akte_dateibeschr_az "
                    "ON public.akte_dateibeschreibungen (az);"
                )
                cur.execute(self.CREATE_ROLLEN_FORM_SQL)
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_akte_rollen_form_az "
                    "ON public.akte_rollen_form (az);"
                )
                cur.execute(self.CREATE_SPESEN_SQL)
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_akte_spesen_az "
                    "ON public.akte_spesen (az);"
                )
                cur.execute(self.CREATE_ABLAGE_HISTORIE_SQL)
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_akte_ablage_historie_az "
                    "ON public.akte_ablage_historie (az);"
                )
            conn.commit()

    def _daten_root(self) -> Path:
        return self.netz_pfad / "Akten" / "Daten"

    def _ordner_siu_pfad(self, unterordner: str) -> Path:
        rel = Path(_normalisiere_unterordner(unterordner))
        return self._daten_root() / rel / "ordner.siu"

    def _akte_siu_pfad(self, az: str) -> Path:
        jahr, nr = _parse_az_jahr_nr(az)
        if jahr and nr:
            return self._daten_root() / jahr / nr / f"{jahr}_{nr}.siu"
        return self._daten_root() / f"{az.replace('/', '_')}.siu"

    def _spesen_siu_pfad(self, az: str, art: str) -> Path:
        jahr, nr = _parse_az_jahr_nr(az)
        dateiname = f"{art}.siu"
        if jahr and nr:
            return self._daten_root() / jahr / nr / dateiname
        return self._daten_root() / f"{az.replace('/', '_')}_{dateiname}"

    def _ablage_historie_siu_pfad(self, az: str) -> Path:
        jahr, nr = _parse_az_jahr_nr(az)
        if jahr and nr:
            return self._daten_root() / jahr / nr / "Ablagenummern.siu"
        return self._daten_root() / f"{az.replace('/', '_')}_Ablagenummern.siu"

    @staticmethod
    def _dok_cache_key(az: str, bereich: str, unterordner: str, dateiname: str) -> str:
        return (
            f"Dok|{_normalisiere_wert(az)}|{_normalisiere_wert(bereich) or 'Dokumente'}|"
            f"{_normalisiere_unterordner(unterordner)}|{_normalisiere_wert(dateiname).lower()}"
        )

    @staticmethod
    def _rf_cache_key(az: str, feld_typ: str, kategorie: str, slot: int, feld_name: str) -> str:
        az_c = _normalisiere_wert(az)
        ftyp_c = _normalisiere_wert(feld_typ).lower() or "beteiligter"
        kat_c = _normalisiere_wert(kategorie)
        slot_i = int(slot or 0)
        fname_c = _normalisiere_wert(feld_name).lower()
        if ftyp_c == "rubrum":
            return f"RF|{az_c}|rubrum|0|{fname_c}"
        return f"RF|{az_c}|{ftyp_c}|{kat_c}|{slot_i}|{fname_c}"

    @staticmethod
    def _spesen_cache_key(az: str, art: str) -> str:
        return f"SP|{_normalisiere_wert(az)}|{_normalisiere_wert(art).capitalize()}"

    @staticmethod
    def _hist_cache_key(az: str) -> str:
        return f"AH|{_normalisiere_wert(az)}"

    @staticmethod
    def _berechne_spesen_summe(art: str, zeilen: list[list[str]]) -> str:
        if art == "Kopien":
            total = 0
            for z in zeilen:
                if len(z) >= 2 and _normalisiere_wert(z[1]):
                    try:
                        total += int(float(_normalisiere_wert(z[1]).replace(",", ".")))
                    except ValueError:
                        pass
            return str(total)
        if art == "Porto":
            brutto = 0.0
            netto = 0.0
            for z in zeilen:
                if len(z) >= 2 and _normalisiere_wert(z[1]):
                    try:
                        brutto += float(_normalisiere_wert(z[1]).replace(",", "."))
                    except ValueError:
                        pass
                if len(z) >= 3 and _normalisiere_wert(z[2]):
                    try:
                        netto += float(_normalisiere_wert(z[2]).replace(",", "."))
                    except ValueError:
                        pass
            return f"{brutto:.2f}|{netto:.2f}"
        total_r = 0.0
        for z in zeilen:
            if len(z) >= 3 and _normalisiere_wert(z[2]):
                try:
                    total_r += float(_normalisiere_wert(z[2]).replace(",", "."))
                except ValueError:
                    pass
        return f"{total_r:.2f}"

    def sync_pending_offline_to_postgres(self) -> int:
        return 0

    def cache_in_sqlite(self, az_filter: str = "") -> None:
        return None

    def lade_dateibeschreibungen(self, az: str, bereich: str, unterordner: str) -> dict[str, str]:
        az_c = _normalisiere_wert(az)
        ber_c = _normalisiere_wert(bereich) or "Dokumente"
        uo_c = _normalisiere_unterordner(unterordner)
        ergebnis: dict[str, str] = {}

        if not self._pg_verfuegbar():
            return ergebnis

        try:
            with self._connect_pg(timeout_sek=2) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('public.akte_dateibeschreibungen') IS NOT NULL;")
                    if bool((cur.fetchone() or [False])[0]):
                        cur.execute(
                            """
                            SELECT dateiname, beschreibung
                            FROM public.akte_dateibeschreibungen
                            WHERE LOWER(TRIM(az)) = LOWER(TRIM(%s))
                              AND LOWER(TRIM(bereich)) = LOWER(TRIM(%s))
                              AND TRIM(BOTH '/' FROM REPLACE(TRIM(unterordner), '\\', '/')) = %s;
                            """,
                            (az_c, ber_c, uo_c),
                        )
                        for dn_v, beschr_v in cur.fetchall():
                            dn_s = _normalisiere_wert(dn_v)
                            if dn_s:
                                ergebnis[dn_s.lower()] = _normalisiere_wert(beschr_v)
        except Exception:
            pass
        return ergebnis

    def speichere_dateibeschreibung(
        self,
        az: str,
        bereich: str,
        unterordner: str,
        dateiname: str,
        beschreibung: str,
    ) -> None:
        az_c = _normalisiere_wert(az)
        ber_c = _normalisiere_wert(bereich) or "Dokumente"
        uo_c = _normalisiere_unterordner(unterordner)
        dn_c = _normalisiere_wert(dateiname)
        beschr_c = _normalisiere_wert(beschreibung)
        if not az_c or not dn_c:
            return

        modus, _ = self._effective_pg()
        self.ensure_schema()
        with self._connect_pg(timeout_sek=2) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.akte_dateibeschreibungen
                        (az, bereich, unterordner, dateiname, beschreibung, updated_at)
                    VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (az, bereich, unterordner, dateiname)
                    DO UPDATE SET
                        beschreibung = EXCLUDED.beschreibung,
                        updated_at = CURRENT_TIMESTAMP
                    RETURNING id;
                    """,
                    (az_c, ber_c, uo_c, dn_c, beschr_c),
                )
                row_id = cur.fetchone()
            conn.commit()

        if modus == "offline" and row_id and ist_offline_pg_konfiguriert(self.siu):
            offline_pg_schreiben_und_stagen(
                self.siu,
                tabelle="akte_dateibeschreibungen",
                pk_spalte="id",
                pk_wert=int(row_id[0]),
                operation="UPDATE",
                payload={
                    "id": int(row_id[0]),
                    "az": az_c,
                    "bereich": ber_c,
                    "unterordner": uo_c,
                    "dateiname": dn_c,
                    "beschreibung": beschr_c,
                },
            )

    def lade_rollen_und_form(self, az: str) -> dict[str, Any]:
        az_c = _normalisiere_wert(az)
        result: dict[str, Any] = {
            "form": "",
            "verjaehrt": "",
            "beteiligte": {},
        }
        if not self._pg_verfuegbar():
            return result

        rows: list[tuple[Any, ...]] = []
        try:
            with self._connect_pg(timeout_sek=2) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('public.akte_rollen_form') IS NOT NULL;")
                    if bool((cur.fetchone() or [False])[0]):
                        cur.execute(
                            """
                            SELECT feld_typ, kategorie, slot, feld_name, wert
                            FROM public.akte_rollen_form
                            WHERE LOWER(TRIM(az)) = LOWER(TRIM(%s));
                            """,
                            (az_c,),
                        )
                        rows = cur.fetchall()
        except Exception:
            rows = []

        for ftyp_v, kat_v, slot_v, fname_v, wert_v in rows:
            ftyp = _normalisiere_wert(ftyp_v).lower()
            kat = _normalisiere_wert(kat_v)
            slot = int(slot_v or 0)
            fname = _normalisiere_wert(fname_v).lower()
            wert = _normalisiere_wert(wert_v)
            if ftyp == "rubrum":
                if fname == "form":
                    result["form"] = wert
                elif fname == "verjaehrt":
                    result["verjaehrt"] = wert
            else:
                b_entry = result["beteiligte"].setdefault(
                    (kat.lower(), slot),
                    {"rolle": "", "zeichen": "", "fremdes_rubrum": ""},
                )
                if fname.endswith("fr"):
                    b_entry["fremdes_rubrum"] = wert
                elif fname.endswith("r"):
                    b_entry["rolle"] = wert
                elif fname.endswith("z"):
                    b_entry["zeichen"] = wert

        return result

    def speichere_rollen_und_form_eintrag(
        self,
        az: str,
        feld_typ: str,
        kategorie: str,
        slot: int,
        feld_name: str,
        wert: str,
    ) -> None:
        az_c = _normalisiere_wert(az)
        ftyp_c = _normalisiere_wert(feld_typ).lower() or "beteiligter"
        kat_c = _normalisiere_wert(kategorie)
        slot_i = int(slot or 0)
        fname_c = _normalisiere_wert(feld_name)
        wert_c = _normalisiere_wert(wert)
        if not az_c or not fname_c:
            return

        modus, _ = self._effective_pg()
        self.ensure_schema()
        with self._connect_pg(timeout_sek=2) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.akte_rollen_form
                        (az, feld_typ, kategorie, slot, feld_name, wert, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (az, feld_typ, kategorie, slot, feld_name)
                    DO UPDATE SET
                        wert = EXCLUDED.wert,
                        updated_at = CURRENT_TIMESTAMP
                    RETURNING id;
                    """,
                    (az_c, ftyp_c, kat_c, slot_i, fname_c, wert_c),
                )
                row_id = cur.fetchone()
            conn.commit()

        if modus == "offline" and row_id and ist_offline_pg_konfiguriert(self.siu):
            offline_pg_schreiben_und_stagen(
                self.siu,
                tabelle="akte_rollen_form",
                pk_spalte="id",
                pk_wert=int(row_id[0]),
                operation="UPDATE",
                payload={
                    "id": int(row_id[0]),
                    "az": az_c,
                    "feld_typ": ftyp_c,
                    "kategorie": kat_c,
                    "slot": slot_i,
                    "feld_name": fname_c,
                    "wert": wert_c,
                },
            )

    def lade_spesen(self, az: str) -> dict[str, Any]:
        az_c = _normalisiere_wert(az)
        result: dict[str, Any] = {
            "kopien_zeilen": [],
            "kopien_gesamt": "0",
            "porto_zeilen": [],
            "porto_brutto": "0,00",
            "porto_netto": "0,00",
            "reisen_zeilen": [],
            "reisen_gesamt": "0,00",
        }
        if not self._pg_verfuegbar():
            return result

        by_art: dict[str, str] = {}
        try:
            with self._connect_pg(timeout_sek=2) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('public.akte_spesen') IS NOT NULL;")
                    if bool((cur.fetchone() or [False])[0]):
                        cur.execute(
                            """
                            SELECT spesen_art, eintraege_text
                            FROM public.akte_spesen
                            WHERE LOWER(TRIM(az)) = LOWER(TRIM(%s));
                            """,
                            (az_c,),
                        )
                        for art_v, txt_v in cur.fetchall():
                            art_s = _normalisiere_wert(art_v).capitalize()
                            if art_s in SPESEN_ARTEN:
                                by_art[art_s] = _normalisiere_wert(txt_v)
        except Exception:
            by_art = {}

        kop_rows = _deserialisiere_spesen_liste("Kopien", by_art.get("Kopien", ""))
        porto_rows = _deserialisiere_spesen_liste("Porto", by_art.get("Porto", ""))
        reisen_rows = _deserialisiere_spesen_liste("Reisen", by_art.get("Reisen", ""))

        kop_sum = self._berechne_spesen_summe("Kopien", kop_rows)
        porto_sum = self._berechne_spesen_summe("Porto", porto_rows)
        p_brutto_f, p_netto_f = (porto_sum.split("|", 1) + ["0.00"])[:2]
        reisen_sum = self._berechne_spesen_summe("Reisen", reisen_rows)

        result["kopien_zeilen"] = kop_rows
        result["kopien_gesamt"] = kop_sum
        result["porto_zeilen"] = porto_rows
        result["porto_brutto"] = f"{float(p_brutto_f):.2f}".replace(".", ",")
        result["porto_netto"] = f"{float(p_netto_f):.2f}".replace(".", ",")
        result["reisen_zeilen"] = reisen_rows
        result["reisen_gesamt"] = f"{float(reisen_sum):.2f}".replace(".", ",")
        return result

    def speichere_spesen_zeilen(self, az: str, art: str, zeilen: list[list[str]]) -> None:
        az_c = _normalisiere_wert(az)
        art_c = _normalisiere_wert(art).capitalize()
        if not az_c or art_c not in SPESEN_ARTEN:
            return

        norm_rows = [_normalisiere_spesen_zeile(art_c, z) for z in (zeilen or []) if any(_normalisiere_wert(x) for x in z)]
        serialized = _serialisiere_spesen_liste(art_c, norm_rows)
        summe_str = self._berechne_spesen_summe(art_c, norm_rows)

        modus, _ = self._effective_pg()
        self.ensure_schema()
        with self._connect_pg(timeout_sek=2) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.akte_spesen
                        (az, spesen_art, eintraege_text, summe_wert, updated_at)
                    VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (az, spesen_art)
                    DO UPDATE SET
                        eintraege_text = EXCLUDED.eintraege_text,
                        summe_wert = EXCLUDED.summe_wert,
                        updated_at = CURRENT_TIMESTAMP
                    RETURNING id;
                    """,
                    (az_c, art_c, serialized, summe_str),
                )
                row_id = cur.fetchone()
            conn.commit()

        if modus == "offline" and row_id and ist_offline_pg_konfiguriert(self.siu):
            offline_pg_schreiben_und_stagen(
                self.siu,
                tabelle="akte_spesen",
                pk_spalte="id",
                pk_wert=int(row_id[0]),
                operation="UPDATE",
                payload={
                    "id": int(row_id[0]),
                    "az": az_c,
                    "spesen_art": art_c,
                    "eintraege_text": serialized,
                    "summe_wert": summe_str,
                },
            )

    def lade_ablage_historie(self, az: str) -> str:
        az_c = _normalisiere_wert(az)
        if not az_c or not self._pg_verfuegbar():
            return ""

        try:
            with self._connect_pg(timeout_sek=2) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('public.akte_ablage_historie') IS NOT NULL;")
                    if bool((cur.fetchone() or [False])[0]):
                        cur.execute(
                            """
                            SELECT historie_text
                            FROM public.akte_ablage_historie
                            WHERE LOWER(TRIM(az)) = LOWER(TRIM(%s))
                            LIMIT 1;
                            """,
                            (az_c,),
                        )
                        row = cur.fetchone()
                        if row is not None:
                            return _normalisiere_historie_string(row[0])
        except Exception:
            pass
        return ""

    def speichere_ablage_historie(self, az: str, historie_text: str) -> str:
        az_c = _normalisiere_wert(az)
        hist_c = _normalisiere_historie_string(historie_text)
        if not az_c:
            return ""

        modus, _ = self._effective_pg()
        self.ensure_schema()
        with self._connect_pg(timeout_sek=2) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.akte_ablage_historie
                        (az, historie_text, updated_at)
                    VALUES (%s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (az)
                    DO UPDATE SET
                        historie_text = EXCLUDED.historie_text,
                        updated_at = CURRENT_TIMESTAMP
                    RETURNING id;
                    """,
                    (az_c, hist_c),
                )
                row_id = cur.fetchone()
            conn.commit()

        if modus == "offline" and row_id and ist_offline_pg_konfiguriert(self.siu):
            offline_pg_schreiben_und_stagen(
                self.siu,
                tabelle="akte_ablage_historie",
                pk_spalte="id",
                pk_wert=int(row_id[0]),
                operation="UPDATE",
                payload={
                    "id": int(row_id[0]),
                    "az": az_c,
                    "historie_text": hist_c,
                },
            )
        return hist_c

    def haenge_ablagenummer_an_historie(self, az: str, neue_ablagenr: str) -> str:
        bisher = self.lade_ablage_historie(az)
        neu_nr = _normalisiere_wert(neue_ablagenr)
        if not neu_nr:
            return bisher
        kombiniert = f"{bisher}, {neu_nr}" if bisher else neu_nr
        return self.speichere_ablage_historie(az, kombiniert)

    # -----------------------------------------------------------------------
    # Manueller Abgleich zwischen *.siu-Dateien und PostgreSQL (fuer si_konfig)
    # -----------------------------------------------------------------------

    def _sammle_siu_dateibeschreibungen(self, az_filter: str = "") -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        root = self._daten_root()
        if not root.exists() or not root.is_dir():
            return res

        az_norm = (az_filter or "").strip().lower()
        for siu_file in root.rglob("ordner.siu"):
            try:
                rel_dir = siu_file.parent.relative_to(root)
            except ValueError:
                continue
            parts = [p for p in rel_dir.parts if p not in (".", "")]
            if len(parts) < 2:
                continue
            jahr, nr = parts[0], parts[1]
            az_guess = f"{jahr}/{nr}"
            if az_norm and az_guess.lower() != az_norm:
                continue

            unterordner_str = "/".join(parts)
            cp = read_ini_safe(siu_file)
            for bereich, sektion in BEREICH_SEKTIONS_MAP.items():
                if not cp.has_section(sektion):
                    continue
                for opt_key, opt_val in cp.items(sektion):
                    dname = str(opt_key or "").strip()
                    if not dname:
                        continue
                    val_clean = _normalisiere_wert(opt_val)
                    key = self._dok_cache_key(az_guess, bereich, unterordner_str, dname)
                    res[key] = {
                        "az": az_guess,
                        "bereich": bereich,
                        "sektion": sektion,
                        "unterordner": unterordner_str,
                        "dateiname": dname,
                        "siu_pfad": str(siu_file),
                        "siu_wert": val_clean,
                    }
        return res

    def _sammle_siu_rollen_und_form(self, az_filter: str = "") -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        root = self._daten_root()
        if not root.exists() or not root.is_dir():
            return res

        az_norm = (az_filter or "").strip().lower()
        skip_names = {
            "ordner.siu",
            "ablagenummern.siu",
            "aktenkto.siu",
            "kopien.siu",
            "porto.siu",
            "reisen.siu",
            "wv.siu",
        }
        for siu_file in root.rglob("*.siu"):
            if siu_file.name.lower() in skip_names:
                continue
            try:
                rel_dir = siu_file.parent.relative_to(root)
            except ValueError:
                continue
            parts = [p for p in rel_dir.parts if p not in (".", "")]
            if len(parts) < 2:
                continue
            az_guess = f"{parts[0]}/{parts[1]}"
            if az_norm and az_guess.lower() != az_norm:
                continue

            cp = read_ini_safe(siu_file)

            for feld_name in ("Form", "Verjaehrt"):
                val_clean = _normalisiere_wert(get_ini_ci(cp, "Rubrum", feld_name, ""))
                if val_clean:
                    key = self._rf_cache_key(az_guess, "rubrum", "Rubrum", 0, feld_name)
                    res[key] = {
                        "az": az_guess,
                        "feld_typ": "rubrum",
                        "kategorie": "Rubrum",
                        "slot": 0,
                        "feld_name": feld_name,
                        "sektion": "Rubrum",
                        "siu_pfad": str(siu_file),
                        "siu_wert": val_clean,
                    }

            for kat in KATEGORIEN_ROLLEN:
                for slot in range(1, 10):
                    for suffix in ("r", "z", "fr"):
                        opt_name = f"{slot}{suffix}"
                        val_clean = _normalisiere_wert(get_ini_ci(cp, kat, opt_name, ""))
                        if not val_clean and kat == "Gerichte":
                            val_clean = _normalisiere_wert(get_ini_ci(cp, "Gericht", opt_name, ""))
                        if val_clean:
                            key = self._rf_cache_key(az_guess, "beteiligter", kat, slot, opt_name)
                            res[key] = {
                                "az": az_guess,
                                "feld_typ": "beteiligter",
                                "kategorie": kat,
                                "slot": slot,
                                "feld_name": opt_name,
                                "sektion": kat,
                                "siu_pfad": str(siu_file),
                                "siu_wert": val_clean,
                            }
        return res

    def _sammle_siu_spesen(self, az_filter: str = "") -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        root = self._daten_root()
        if not root.exists() or not root.is_dir():
            return res

        az_norm = (az_filter or "").strip().lower()
        for art in SPESEN_ARTEN:
            for siu_file in root.rglob(f"{art}.siu"):
                try:
                    rel_dir = siu_file.parent.relative_to(root)
                except ValueError:
                    continue
                parts = [p for p in rel_dir.parts if p not in (".", "")]
                if len(parts) < 2:
                    continue
                jahr, nr = parts[0], parts[1]
                az_guess = f"{jahr}/{nr}"
                if az_norm and az_guess.lower() != az_norm:
                    continue

                raw_txt, _ = detect_and_decode(siu_file.read_bytes())
                rows = _deserialisiere_spesen_liste(art, raw_txt)
                ser_val = _serialisiere_spesen_liste(art, rows)
                if not ser_val:
                    continue
                key = self._spesen_cache_key(az_guess, art)
                res[key] = {
                    "az": az_guess,
                    "spesen_art": art,
                    "siu_pfad": str(siu_file),
                    "siu_wert": ser_val,
                    "summe_wert": self._berechne_spesen_summe(art, rows),
                }
        return res

    def _sammle_siu_ablage_historie(self, az_filter: str = "") -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        root = self._daten_root()
        if not root.exists() or not root.is_dir():
            return res

        az_norm = (az_filter or "").strip().lower()
        for siu_file in root.rglob("Ablagenummern.siu"):
            try:
                rel_dir = siu_file.parent.relative_to(root)
            except ValueError:
                continue
            parts = [p for p in rel_dir.parts if p not in (".", "")]
            if len(parts) < 2:
                continue
            jahr, nr = parts[0], parts[1]
            az_guess = f"{jahr}/{nr}"
            if az_norm and az_guess.lower() != az_norm:
                continue

            raw_txt, _ = detect_and_decode(siu_file.read_bytes())
            hist_val = _normalisiere_historie_string(raw_txt)
            if not hist_val:
                continue
            key = self._hist_cache_key(az_guess)
            res[key] = {
                "az": az_guess,
                "siu_pfad": str(siu_file),
                "siu_wert": hist_val,
            }
        return res

    def _lade_db_dateibeschreibungen(self, az_filter: str = "") -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        with self._connect_pg(timeout_sek=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('public.akte_dateibeschreibungen') IS NOT NULL;")
                if not bool((cur.fetchone() or [False])[0]):
                    return res
                if (az_filter or "").strip():
                    cur.execute(
                        "SELECT az, bereich, unterordner, dateiname, beschreibung "
                        "FROM public.akte_dateibeschreibungen WHERE LOWER(TRIM(az)) = LOWER(TRIM(%s));",
                        (az_filter.strip(),),
                    )
                else:
                    cur.execute(
                        "SELECT az, bereich, unterordner, dateiname, beschreibung "
                        "FROM public.akte_dateibeschreibungen;"
                    )
                for az_v, ber_v, uo_v, dn_v, beschr_v in cur.fetchall():
                    az_c = _normalisiere_wert(az_v)
                    ber_c = _normalisiere_wert(ber_v) or "Dokumente"
                    uo_c = _normalisiere_unterordner(str(uo_v or ""))
                    dn_c = _normalisiere_wert(dn_v)
                    if not az_c or not dn_c:
                        continue
                    key = self._dok_cache_key(az_c, ber_c, uo_c, dn_c)
                    res[key] = {
                        "az": az_c,
                        "bereich": ber_c,
                        "unterordner": uo_c,
                        "dateiname": dn_c,
                        "db_wert": _normalisiere_wert(beschr_v),
                    }
        return res

    def _lade_db_rollen_und_form(self, az_filter: str = "") -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        with self._connect_pg(timeout_sek=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('public.akte_rollen_form') IS NOT NULL;")
                if not bool((cur.fetchone() or [False])[0]):
                    return res
                if (az_filter or "").strip():
                    cur.execute(
                        "SELECT az, feld_typ, kategorie, slot, feld_name, wert "
                        "FROM public.akte_rollen_form WHERE LOWER(TRIM(az)) = LOWER(TRIM(%s));",
                        (az_filter.strip(),),
                    )
                else:
                    cur.execute(
                        "SELECT az, feld_typ, kategorie, slot, feld_name, wert "
                        "FROM public.akte_rollen_form;"
                    )
                for az_v, ftyp_v, kat_v, slot_v, fname_v, wert_v in cur.fetchall():
                    az_c = _normalisiere_wert(az_v)
                    ftyp_c = _normalisiere_wert(ftyp_v).lower()
                    kat_c = _normalisiere_wert(kat_v)
                    slot_i = int(slot_v or 0)
                    fname_c = _normalisiere_wert(fname_v)
                    if not az_c or not fname_c:
                        continue
                    key = self._rf_cache_key(az_c, ftyp_c, kat_c, slot_i, fname_c)
                    res[key] = {
                        "az": az_c,
                        "feld_typ": ftyp_c or "beteiligter",
                        "kategorie": kat_c,
                        "slot": slot_i,
                        "feld_name": fname_c,
                        "db_wert": _normalisiere_wert(wert_v),
                    }
        return res

    def _lade_db_spesen(self, az_filter: str = "") -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        with self._connect_pg(timeout_sek=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('public.akte_spesen') IS NOT NULL;")
                if not bool((cur.fetchone() or [False])[0]):
                    return res
                if (az_filter or "").strip():
                    cur.execute(
                        "SELECT az, spesen_art, eintraege_text, summe_wert "
                        "FROM public.akte_spesen WHERE LOWER(TRIM(az)) = LOWER(TRIM(%s));",
                        (az_filter.strip(),),
                    )
                else:
                    cur.execute(
                        "SELECT az, spesen_art, eintraege_text, summe_wert "
                        "FROM public.akte_spesen;"
                    )
                for az_v, art_v, txt_v, sum_v in cur.fetchall():
                    az_c = _normalisiere_wert(az_v)
                    art_c = _normalisiere_wert(art_v).capitalize()
                    if not az_c or art_c not in SPESEN_ARTEN:
                        continue
                    rows = _deserialisiere_spesen_liste(art_c, str(txt_v or ""))
                    ser_val = _serialisiere_spesen_liste(art_c, rows)
                    key = self._spesen_cache_key(az_c, art_c)
                    res[key] = {
                        "az": az_c,
                        "spesen_art": art_c,
                        "db_wert": ser_val,
                        "summe_wert": _normalisiere_wert(sum_v) or self._berechne_spesen_summe(art_c, rows),
                    }
        return res

    def _lade_db_ablage_historie(self, az_filter: str = "") -> dict[str, dict[str, Any]]:
        res: dict[str, dict[str, Any]] = {}
        with self._connect_pg(timeout_sek=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('public.akte_ablage_historie') IS NOT NULL;")
                if not bool((cur.fetchone() or [False])[0]):
                    return res
                if (az_filter or "").strip():
                    cur.execute(
                        "SELECT az, historie_text "
                        "FROM public.akte_ablage_historie WHERE LOWER(TRIM(az)) = LOWER(TRIM(%s));",
                        (az_filter.strip(),),
                    )
                else:
                    cur.execute(
                        "SELECT az, historie_text "
                        "FROM public.akte_ablage_historie;"
                    )
                for az_v, hist_v in cur.fetchall():
                    az_c = _normalisiere_wert(az_v)
                    if not az_c:
                        continue
                    hist_c = _normalisiere_historie_string(hist_v)
                    key = self._hist_cache_key(az_c)
                    res[key] = {
                        "az": az_c,
                        "db_wert": hist_c,
                    }
        return res

    def ermittle_abgleichsplan(
        self,
        az_filter: str = "",
        *,
        include_dateibeschreibungen: bool = True,
        include_rollen_form: bool = True,
        include_spesen: bool = True,
        include_ablage_historie: bool = True,
    ) -> list[AbgleichEintrag]:
        plan: list[AbgleichEintrag] = []

        if include_dateibeschreibungen:
            siu_dok = self._sammle_siu_dateibeschreibungen(az_filter=az_filter)
            db_dok = self._lade_db_dateibeschreibungen(az_filter=az_filter)
            for k in sorted(set(siu_dok.keys()) | set(db_dok.keys())):
                s_item = siu_dok.get(k)
                d_item = db_dok.get(k)
                s_val = s_item["siu_wert"] if s_item else ""
                d_val = d_item["db_wert"] if d_item else ""
                ref = s_item or d_item or {}
                az_v = ref.get("az", "")
                ber_v = ref.get("bereich", "Dokumente")
                uo_v = ref.get("unterordner", "")
                dn_v = ref.get("dateiname", "")
                pfad_v = (s_item or {}).get("siu_pfad") or str(self._ordner_siu_pfad(uo_v))

                if s_val == d_val:
                    status = "gleich"
                elif s_val and not d_val:
                    status = "nur_siu"
                elif d_val and not s_val:
                    status = "nur_db"
                else:
                    status = "konflikt"

                plan.append(
                    AbgleichEintrag(
                        bereich="dateibeschreibung",
                        schluessel=k,
                        beschreibung=f"[Dateibeschreibung] Akte {az_v} | {ber_v} | {dn_v}",
                        siu_pfad=pfad_v,
                        siu_wert=s_val,
                        db_wert=d_val,
                        status=status,
                        meta={
                            "az": az_v,
                            "bereich": ber_v,
                            "unterordner": uo_v,
                            "dateiname": dn_v,
                        },
                    )
                )

        if include_rollen_form:
            siu_rf = self._sammle_siu_rollen_und_form(az_filter=az_filter)
            db_rf = self._lade_db_rollen_und_form(az_filter=az_filter)
            for k in sorted(set(siu_rf.keys()) | set(db_rf.keys())):
                s_item = siu_rf.get(k)
                d_item = db_rf.get(k)
                s_val = s_item["siu_wert"] if s_item else ""
                d_val = d_item["db_wert"] if d_item else ""
                ref = s_item or d_item or {}
                az_v = ref.get("az", "")
                ftyp_v = ref.get("feld_typ", "beteiligter")
                kat_v = ref.get("kategorie", "")
                slot_v = int(ref.get("slot") or 0)
                fname_v = ref.get("feld_name", "")
                pfad_v = (s_item or {}).get("siu_pfad") or str(self._akte_siu_pfad(az_v))

                if s_val == d_val:
                    status = "gleich"
                elif s_val and not d_val:
                    status = "nur_siu"
                elif d_val and not s_val:
                    status = "nur_db"
                else:
                    status = "konflikt"

                label_detail = (
                    f"{kat_v}.{fname_v}" if ftyp_v == "rubrum" else f"{kat_v} #{slot_v} ({fname_v})"
                )
                plan.append(
                    AbgleichEintrag(
                        bereich="rollen_form",
                        schluessel=k,
                        beschreibung=f"[Rollen/Form] Akte {az_v} | {label_detail}",
                        siu_pfad=pfad_v,
                        siu_wert=s_val,
                        db_wert=d_val,
                        status=status,
                        meta={
                            "az": az_v,
                            "feld_typ": ftyp_v,
                            "kategorie": kat_v,
                            "slot": slot_v,
                            "feld_name": fname_v,
                        },
                    )
                )

        if include_spesen:
            siu_sp = self._sammle_siu_spesen(az_filter=az_filter)
            db_sp = self._lade_db_spesen(az_filter=az_filter)
            for k in sorted(set(siu_sp.keys()) | set(db_sp.keys())):
                s_item = siu_sp.get(k)
                d_item = db_sp.get(k)
                s_val = s_item["siu_wert"] if s_item else ""
                d_val = d_item["db_wert"] if d_item else ""
                ref = s_item or d_item or {}
                az_v = ref.get("az", "")
                art_v = ref.get("spesen_art", "Kopien")
                pfad_v = (s_item or {}).get("siu_pfad") or str(self._spesen_siu_pfad(az_v, art_v))

                if s_val == d_val:
                    status = "gleich"
                elif s_val and not d_val:
                    status = "nur_siu"
                elif d_val and not s_val:
                    status = "nur_db"
                else:
                    status = "konflikt"

                plan.append(
                    AbgleichEintrag(
                        bereich="spesen",
                        schluessel=k,
                        beschreibung=f"[Spesen] Akte {az_v} | {art_v}",
                        siu_pfad=pfad_v,
                        siu_wert=s_val,
                        db_wert=d_val,
                        status=status,
                        meta={
                            "az": az_v,
                            "spesen_art": art_v,
                        },
                    )
                )

        if include_ablage_historie:
            siu_ah = self._sammle_siu_ablage_historie(az_filter=az_filter)
            db_ah = self._lade_db_ablage_historie(az_filter=az_filter)
            for k in sorted(set(siu_ah.keys()) | set(db_ah.keys())):
                s_item = siu_ah.get(k)
                d_item = db_ah.get(k)
                s_val = _normalisiere_historie_string(s_item["siu_wert"]) if s_item else ""
                d_val = _normalisiere_historie_string(d_item["db_wert"]) if d_item else ""
                ref = s_item or d_item or {}
                az_v = ref.get("az", "")
                pfad_v = (s_item or {}).get("siu_pfad") or str(self._ablage_historie_siu_pfad(az_v))

                if s_val == d_val:
                    status = "gleich"
                elif s_val and not d_val:
                    status = "nur_siu"
                elif d_val and not s_val:
                    status = "nur_db"
                else:
                    status = "konflikt"

                plan.append(
                    AbgleichEintrag(
                        bereich="ablage_historie",
                        schluessel=k,
                        beschreibung=f"[Ablage-Historie] Akte {az_v}",
                        siu_pfad=pfad_v,
                        siu_wert=s_val,
                        db_wert=d_val,
                        status=status,
                        meta={
                            "az": az_v,
                        },
                    )
                )

        return plan

    def _upsert_db_eintrag(self, cur, eintrag: AbgleichEintrag, wert: str) -> None:
        val_clean = _normalisiere_wert(wert)
        m = eintrag.meta
        if eintrag.bereich == "dateibeschreibung":
            cur.execute(
                """
                INSERT INTO public.akte_dateibeschreibungen
                    (az, bereich, unterordner, dateiname, beschreibung, updated_at)
                VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (az, bereich, unterordner, dateiname)
                DO UPDATE SET
                    beschreibung = EXCLUDED.beschreibung,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    str(m.get("az") or "").strip(),
                    str(m.get("bereich") or "Dokumente").strip(),
                    _normalisiere_unterordner(str(m.get("unterordner") or "")),
                    str(m.get("dateiname") or "").strip(),
                    val_clean,
                ),
            )
        elif eintrag.bereich == "rollen_form":
            cur.execute(
                """
                INSERT INTO public.akte_rollen_form
                    (az, feld_typ, kategorie, slot, feld_name, wert, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (az, feld_typ, kategorie, slot, feld_name)
                DO UPDATE SET
                    wert = EXCLUDED.wert,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    str(m.get("az") or "").strip(),
                    str(m.get("feld_typ") or "beteiligter").strip(),
                    str(m.get("kategorie") or "").strip(),
                    int(m.get("slot") or 0),
                    str(m.get("feld_name") or "").strip(),
                    val_clean,
                ),
            )
        elif eintrag.bereich == "spesen":
            art_s = str(m.get("spesen_art") or "Kopien").strip().capitalize()
            rows_s = _deserialisiere_spesen_liste(art_s, val_clean)
            ser_s = _serialisiere_spesen_liste(art_s, rows_s)
            sum_s = self._berechne_spesen_summe(art_s, rows_s)
            cur.execute(
                """
                INSERT INTO public.akte_spesen
                    (az, spesen_art, eintraege_text, summe_wert, updated_at)
                VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (az, spesen_art)
                DO UPDATE SET
                    eintraege_text = EXCLUDED.eintraege_text,
                    summe_wert = EXCLUDED.summe_wert,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    str(m.get("az") or "").strip(),
                    art_s,
                    ser_s,
                    sum_s,
                ),
            )
        else:
            hist_s = _normalisiere_historie_string(val_clean)
            cur.execute(
                """
                INSERT INTO public.akte_ablage_historie
                    (az, historie_text, updated_at)
                VALUES (%s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (az)
                DO UPDATE SET
                    historie_text = EXCLUDED.historie_text,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    str(m.get("az") or "").strip(),
                    hist_s,
                ),
            )

    def _schreibe_siu_eintrag(self, eintrag: AbgleichEintrag, wert: str) -> None:
        val_clean = _normalisiere_wert(wert)
        m = eintrag.meta
        if eintrag.bereich == "dateibeschreibung":
            uo = str(m.get("unterordner") or "").strip()
            siu_path = Path(eintrag.siu_pfad) if eintrag.siu_pfad else self._ordner_siu_pfad(uo)
            sektion = BEREICH_SEKTIONS_MAP.get(str(m.get("bereich") or "Dokumente"), "DateiBemerkung")
            dname = str(m.get("dateiname") or "").strip()
            if not dname:
                return
            cp = read_ini_safe(siu_path)
            if not cp.has_section(sektion):
                cp.add_section(sektion)
            cp.set(sektion, dname, val_clean)
            write_ini_cp1252(siu_path, cp)
        elif eintrag.bereich == "rollen_form":
            az = str(m.get("az") or "").strip()
            siu_path = Path(eintrag.siu_pfad) if eintrag.siu_pfad else self._akte_siu_pfad(az)
            ftyp = str(m.get("feld_typ") or "beteiligter").lower()
            fname = str(m.get("feld_name") or "").strip()
            if not fname:
                return
            sektion = "Rubrum" if ftyp == "rubrum" else (str(m.get("kategorie") or "Mandant").strip() or "Mandant")
            cp = read_ini_safe(siu_path)
            if not cp.has_section(sektion):
                cp.add_section(sektion)
            cp.set(sektion, fname, val_clean)
            write_ini_cp1252(siu_path, cp)
        elif eintrag.bereich == "spesen":
            az = str(m.get("az") or "").strip()
            art_s = str(m.get("spesen_art") or "Kopien").strip().capitalize()
            siu_path = Path(eintrag.siu_pfad) if eintrag.siu_pfad else self._spesen_siu_pfad(az, art_s)
            rows_s = _deserialisiere_spesen_liste(art_s, val_clean)
            ser_s = _serialisiere_spesen_liste(art_s, rows_s)
            siu_path.parent.mkdir(parents=True, exist_ok=True)
            write_text_cp1252(siu_path, (ser_s + "\n") if ser_s else "")
        else:
            az = str(m.get("az") or "").strip()
            siu_path = Path(eintrag.siu_pfad) if eintrag.siu_pfad else self._ablage_historie_siu_pfad(az)
            hist_s = _normalisiere_historie_string(val_clean)
            siu_path.parent.mkdir(parents=True, exist_ok=True)
            write_text_cp1252(siu_path, hist_s)

    def fuehre_abgleich_aus(
        self,
        plan: list[AbgleichEintrag],
        konflikt_entscheidungen: dict[str, str] | None = None,
    ) -> AbgleichErgebnis:
        ergebnis = AbgleichErgebnis(eintraege=list(plan))
        entscheidungen = {k: (v or "skip").lower() for k, v in (konflikt_entscheidungen or {}).items()}

        self.ensure_schema()

        with self._connect_pg(timeout_sek=3) as conn:
            with conn.cursor() as cur:
                for item in plan:
                    if item.status == "gleich":
                        continue

                    if item.status == "nur_siu":
                        try:
                            cur.execute("SAVEPOINT sp_abgleich_item;")
                            self._upsert_db_eintrag(cur, item, item.siu_wert)
                            cur.execute("RELEASE SAVEPOINT sp_abgleich_item;")
                            ergebnis.uebernommen_in_db += 1
                        except Exception as exc:
                            cur.execute("ROLLBACK TO SAVEPOINT sp_abgleich_item;")
                            ergebnis.fehler.append(f"{item.beschreibung}: {exc}")

                    elif item.status == "nur_db":
                        try:
                            self._schreibe_siu_eintrag(item, item.db_wert)
                            ergebnis.uebernommen_in_siu += 1
                        except Exception as exc:
                            ergebnis.fehler.append(f"{item.beschreibung}: {exc}")

                    elif item.status == "konflikt":
                        wahl = entscheidungen.get(item.schluessel, "skip")
                        if wahl == "siu":
                            try:
                                cur.execute("SAVEPOINT sp_abgleich_item;")
                                self._upsert_db_eintrag(cur, item, item.siu_wert)
                                cur.execute("RELEASE SAVEPOINT sp_abgleich_item;")
                                ergebnis.uebernommen_in_db += 1
                                ergebnis.konflikte_geloest += 1
                            except Exception as exc:
                                cur.execute("ROLLBACK TO SAVEPOINT sp_abgleich_item;")
                                ergebnis.fehler.append(f"{item.beschreibung} (SIU->DB): {exc}")
                        elif wahl == "db":
                            try:
                                self._schreibe_siu_eintrag(item, item.db_wert)
                                ergebnis.uebernommen_in_siu += 1
                                ergebnis.konflikte_geloest += 1
                            except Exception as exc:
                                ergebnis.fehler.append(f"{item.beschreibung} (DB->SIU): {exc}")
                        else:
                            ergebnis.uebersprungen += 1
            conn.commit()

        return ergebnis
