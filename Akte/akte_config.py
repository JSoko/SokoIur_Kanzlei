# -*- coding: utf-8 -*-
# Datei: si/Akte/akte_config.py
"""
Zentrale Konfigurations- und Initialisierungsschicht für das SokoIur-Modul ``Akte``.

Aufgabe & Notwendigkeit:
    Dieses Modul wird zwingend benötigt und u. a. von ``aktes.py``, ``akte_service.py``,
    ``akte_cli_scan.py``, ``akte_dialoge_einst.py``, ``akte_auswertungen_ui.py``,
    ``akte_pg_umschalter.py``, ``pg_umschalter.py`` und ``forderungsrechner_ui.py``
    importiert. Es bündelt die Akte-spezifische Konfiguration, Pfad- und
    Schriftverwaltung sowie den Wechsel zwischen Netzwerk- und Offline-Postgres-Modus.

Wesentliche Bestandteile:
    - ``AkteConfig``: Datenmodell für Pfade, Schriftarten, Dateifilter, Fenstergeometrie
      und den aktiven Online-/Offline-Status.
    - ``AKTE_SCHRIFT_SEKTION`` / ``AKTE_SCHRIFT_BEREICHE``: Standarddefinitionen für
      bereichsbezogene Schriftarten in ``Akte``.
    - ``lade_akte_konfiguration()``: Lädt ``AkteConfig`` und ``DbConfig`` aus den
      lokalen und netzseitigen ``.siu``-Dateien (inkl. Offline-Verfügbarkeitsprüfung).
    - ``speichere_db_modus_und_pfad()``: Persistiert DB-Modus (``network``/``offline``)
      und optionalen ``OfflineNetz``-Pfad in der lokalen ``.siu``.
    - ``lade_akte_schriften_aus_ini()`` / ``speichere_akte_schriften_in_ini()``:
      Lesen und Schreiben der bereichsbezogenen Schrifteinstellungen.
    - ``speichere_letzte_akte_in_lokal_siu()``: Pflegt die Historie der zuletzt
      bearbeiteten Aktenzeichen (bis zu 25 Einträge).
    - ``split_aktenzeichen()`` / ``ermittle_offline_daten_verzeichnis()``:
      Hilfsfunktionen zur Aktenzeichen-Aufteilung und Offline-Pfadermittlung.

Abhängigkeiten:
    Nutzt modulübergreifende Basis- und DB-Funktionen aus ``si_core``.
"""
from __future__ import annotations

import configparser
from dataclasses import dataclass, field
from pathlib import Path

from si_core import (
    DbConfig,
    SiuManager,
    baue_offline_pg_db_config,
    get_ini_ci,
    get_int_flexible,
    ist_offline_pg_konfiguriert,
    lese_aktiven_db_modus,
    pruefe_offline_pg_verfuegbar,
    read_ini_safe,
    resolve_pg_password,
    setze_aktiven_db_modus,
    write_ini_cp1252,
)

AKTE_SCHRIFT_SEKTION = "AkteSchriften"
AKTE_SCHRIFT_BEREICHE: tuple[tuple[str, str, str, int, str], ...] = (
    ("kopf", "Kopfzeile (AZ / Rubrum)", "Segoe UI", 10, "bold"),
    ("baum", "Aktenbaum", "Segoe UI", 10, "normal"),
    ("detail", "Detail- / Beteiligtenansicht", "Consolas", 10, "normal"),
    ("dateien", "Dateiliste", "Segoe UI", 10, "normal"),
    ("fristen", "Fristen & Wiedervorlagen", "Segoe UI", 10, "normal"),
    ("aktenkonto", "Aktenkonto & Summen", "Consolas", 10, "normal"),
    ("ui", "Status- & Dialogtexte", "Segoe UI", 10, "normal"),
)


@dataclass
class AkteConfig:
    offline_modus: bool = False
    pfad_lokal: Path = Path(".")
    pfad_netz: Path = Path(".")
    pfad_prog: Path = Path(".")
    offline_netz_pfad: Path | None = None
    scan_verzeichnis: Path = Path(r"G:\eDok\_scan")
    schriftart: str = "Segoe UI"
    schriftgroesse: int = 10
    schriften: dict[str, tuple[str, int, str]] = field(default_factory=dict)
    feld_hoehe: int = 2
    sound_an: bool = True
    dateifilter: list[str] | None = None
    cloud_dateifilter: list[str] | None = None
    bea_dateifilter: list[str] | None = None
    cloud_basis_url: str = "https://cloud.sokoiur.de"
    pdf_tool_pfad: str = ""
    seven_zip_pfad: str = ""
    letzte_akten: list[str] | None = None
    fenster_x: int | None = None
    fenster_y: int | None = None
    fenster_b: int = 1120
    fenster_h: int = 720
    fenster_maximiert: bool = False
    start_hinweis: str = ""

    @property
    def effektives_netz_verzeichnis(self) -> Path:
        if (
            self.offline_modus
            and self.offline_netz_pfad is not None
            and str(self.offline_netz_pfad).strip() not in ("", ".")
        ):
            return self.offline_netz_pfad
        return self.pfad_netz

    def akte_siu_pfad(self, aktenzeichen: str) -> Path:
        jahr, nr = split_aktenzeichen(aktenzeichen)
        return self.effektives_netz_verzeichnis / "Akten" / "Daten" / jahr / nr / f"{jahr}_{nr}.siu"

    def akte_ordner_siu_pfad(self, unterordner: str) -> Path:
        return self.effektives_netz_verzeichnis / "Akten" / "Daten" / unterordner / "Ordner.siu"

    def schrift_tuple(self, bereich: str, *, delta_groesse: int = 0, extra_weight: str = "") -> tuple:
        default_map = {b: (fam, sz, wt) for b, _, fam, sz, wt in AKTE_SCHRIFT_BEREICHE}
        base_fam, base_sz, base_wt = default_map.get(bereich, (self.schriftart or "Segoe UI", int(self.schriftgroesse or 10), "normal"))
        fam, sz, wt = self.schriften.get(bereich, (base_fam, base_sz, base_wt))
        fam_clean = (fam or self.schriftart or "Segoe UI").strip()
        sz_clean = max(7, min(28, int(sz or self.schriftgroesse or 10) + int(delta_groesse)))
        weights = [w for w in (wt or "").lower().split() if w in ("bold", "italic")]
        for ew in (extra_weight or "").lower().split():
            if ew in ("bold", "italic") and ew not in weights:
                weights.append(ew)
        if weights:
            return (fam_clean, sz_clean, " ".join(weights))
        return (fam_clean, sz_clean)


def split_aktenzeichen(az: str) -> tuple[str, str]:
    clean = (az or "").strip()
    if "/" in clean:
        left, right = clean.split("/", 1)
        return left.strip(), right.strip()
    if len(clean) >= 3 and clean[:2].isdigit():
        return clean[:2], clean[2:].strip()
    return clean, ""


def _split_filter_muster(raw: str) -> list[str]:
    if not raw:
        return []
    parts = [p.strip() for p in raw.replace(";", ",").split(",")]
    return [p for p in parts if p and p not in (".", "..")]


def ermittle_offline_daten_verzeichnis(
    lokal_cp: configparser.ConfigParser,
    siu: SiuManager,
) -> Path | None:
    off_netz_raw = get_ini_ci(lokal_cp, "Pfade", "OfflineNetz", "").strip()
    if off_netz_raw:
        return Path(off_netz_raw)

    off_pfad_alt = get_ini_ci(lokal_cp, "Pfade", "Offline", "").strip()
    if off_pfad_alt:
        p_alt = Path(off_pfad_alt)
        if p_alt.suffix.lower() != ".sqlite":
            return p_alt
        return p_alt.parent

    if siu.pfad_offline and str(siu.pfad_offline) != ".":
        p_siu_off = Path(siu.pfad_offline)
        if p_siu_off.suffix.lower() != ".sqlite":
            return p_siu_off
        if p_siu_off.parent != siu.pfad_lokal:
            return p_siu_off.parent

    return None


def speichere_db_modus_und_pfad(
    siu: SiuManager,
    modus: str,
    offline_verzeichnis: Path | None = None,
) -> str:
    ziel = setze_aktiven_db_modus(modus, siu)
    ist_off = ziel == "offline"

    cp = read_ini_safe(siu.lokal_siu_path)
    if not cp.has_section("Offline"):
        cp.add_section("Offline")
    cp.set("Offline", "Offline", "1" if ist_off else "0")

    if offline_verzeichnis is not None and str(offline_verzeichnis).strip():
        if not cp.has_section("Pfade"):
            cp.add_section("Pfade")
        cp.set("Pfade", "OfflineNetz", str(Path(offline_verzeichnis)))

    write_ini_cp1252(siu.lokal_siu_path, cp)
    siu.offline_aktiv = ist_off
    siu.reload()
    return ziel


def _lese_fenster_int(cp: configparser.ConfigParser, key: str, min_v: int) -> int | None:
    for sec in ("Aktess", "AktesFenster", "AkteFenster"):
        raw = get_ini_ci(cp, sec, key, "").strip()
        if raw != "":
            try:
                val = int(round(float(raw.replace(",", "."))))
                if val >= min_v:
                    return val
            except ValueError:
                continue
    return None


def lade_akte_schriften_aus_ini(
    lokal_cp: configparser.ConfigParser,
    default_familie: str = "Segoe UI",
    default_groesse: int = 10,
) -> dict[str, tuple[str, int, str]]:
    fam_def = (default_familie or "Segoe UI").strip() or "Segoe UI"
    sz_def = max(7, min(28, int(default_groesse or 10)))
    ergebnis: dict[str, tuple[str, int, str]] = {}

    for bereich, _, def_fam, def_sz, def_wt in AKTE_SCHRIFT_BEREICHE:
        fam_fb = def_fam if def_fam == "Consolas" else fam_def
        sz_fb = sz_def if bereich != "kopf" else max(7, min(28, sz_def + 1))
        fam = (get_ini_ci(lokal_cp, AKTE_SCHRIFT_SEKTION, f"{bereich}_art", "") or fam_fb).strip()
        raw_sz = get_ini_ci(lokal_cp, AKTE_SCHRIFT_SEKTION, f"{bereich}_groesse", "").strip()
        try:
            sz = int(round(float(raw_sz.replace(",", ".")))) if raw_sz else sz_fb
        except ValueError:
            sz = sz_fb
        sz = max(7, min(28, sz))
        wt = (get_ini_ci(lokal_cp, AKTE_SCHRIFT_SEKTION, f"{bereich}_stil", "") or def_wt).strip().lower()
        if wt not in ("normal", "bold", "italic", "bold italic"):
            wt = def_wt
        ergebnis[bereich] = (fam, sz, wt)

    return ergebnis


def speichere_akte_schriften_in_ini(
    siu: SiuManager,
    schriften: dict[str, tuple[str, int, str]],
) -> dict[str, tuple[str, int, str]]:
    cp = read_ini_safe(siu.lokal_siu_path)
    if not cp.has_section(AKTE_SCHRIFT_SEKTION):
        cp.add_section(AKTE_SCHRIFT_SEKTION)

    normalisiert: dict[str, tuple[str, int, str]] = {}
    for bereich, _, def_fam, def_sz, def_wt in AKTE_SCHRIFT_BEREICHE:
        fam, sz, wt = schriften.get(bereich, (def_fam, def_sz, def_wt))
        fam_c = (fam or def_fam).strip() or def_fam
        sz_c = max(7, min(28, int(sz or def_sz)))
        wt_c = (wt or def_wt).strip().lower()
        if wt_c not in ("normal", "bold", "italic", "bold italic"):
            wt_c = def_wt
        cp.set(AKTE_SCHRIFT_SEKTION, f"{bereich}_art", fam_c)
        cp.set(AKTE_SCHRIFT_SEKTION, f"{bereich}_groesse", str(sz_c))
        cp.set(AKTE_SCHRIFT_SEKTION, f"{bereich}_stil", wt_c)
        normalisiert[bereich] = (fam_c, sz_c, wt_c)

    basis_fam, basis_sz, _ = normalisiert.get("ui", ("Segoe UI", 10, "normal"))
    if not cp.has_section("AkteDarstellung"):
        cp.add_section("AkteDarstellung")
    cp.set("AkteDarstellung", "Schriftart", basis_fam)
    cp.set("AkteDarstellung", "Schriftgroesse", str(basis_sz))

    if not cp.has_section("Aktess"):
        cp.add_section("Aktess")
    cp.set("Aktess", "Schriftgroesse", str(basis_sz))

    write_ini_cp1252(siu.lokal_siu_path, cp)
    return normalisiert


def lade_akte_konfiguration(
    siu: SiuManager,
    force_offline: bool | None = None,
    *,
    pruefe_verfuegbarkeit: bool = True,
) -> tuple[AkteConfig, DbConfig]:
    siu.reload()
    lokal_cp = read_ini_safe(siu.lokal_siu_path)

    gespeicherter_modus = lese_aktiven_db_modus(siu)
    if force_offline is not None:
        gewuenscht_offline = bool(force_offline)
    else:
        gewuenscht_offline = gespeicherter_modus == "offline"

    offline_netz_pfad = ermittle_offline_daten_verzeichnis(lokal_cp, siu)
    start_hinweis = ""
    offline_flag = False

    if gewuenscht_offline:
        if not pruefe_verfuegbarkeit:
            offline_flag = True
        else:
            eingerichtet = ist_offline_pg_konfiguriert(siu)
            off_ok, off_grund, _ = pruefe_offline_pg_verfuegbar(siu, timeout_sek=1.2)
            pfad_ok = bool(
                offline_netz_pfad is not None
                and str(offline_netz_pfad).strip() not in ("", ".")
                and Path(offline_netz_pfad).exists()
                and Path(offline_netz_pfad).is_dir()
            )
            if eingerichtet and off_ok and pfad_ok:
                offline_flag = True
            else:
                offline_flag = False
                if force_offline is not True and gespeicherter_modus == "offline":
                    speichere_db_modus_und_pfad(siu, "network")
                if not eingerichtet:
                    start_hinweis = "Offline-Postgres ist nicht eingerichtet – Netzwerk-Postgres aktiv."
                elif not off_ok:
                    start_hinweis = f"Offline-Postgres nicht erreichbar ({off_grund}) – Netzwerk-Postgres aktiv."
                else:
                    start_hinweis = f"Offline-Dateipfad nicht vorhanden ({offline_netz_pfad}) – Netzwerk-Postgres aktiv."

    eff_netz = (
        offline_netz_pfad
        if (offline_flag and offline_netz_pfad is not None and str(offline_netz_pfad).strip() not in ("", "."))
        else siu.pfad_netz
    )

    netz_file = eff_netz / "netz.siu"
    if not netz_file.exists() and (siu.pfad_netz / "netz.siu").exists():
        netz_file = siu.pfad_netz / "netz.siu"

    netz_cp = (
        read_ini_safe(netz_file)
        if netz_file.exists()
        else configparser.ConfigParser(strict=False, interpolation=None)
    )

    def _get_nl(sec: str, opt: str, fb: str = "") -> str:
        v = get_ini_ci(netz_cp, sec, opt, "")
        return v if v != "" else get_ini_ci(lokal_cp, sec, opt, fb)

    if offline_flag:
        off_pg = baue_offline_pg_db_config(siu, mdb_spiegel_aktiv=False)
        db_cfg = DbConfig(
            backend="postgres",
            mdb_spiegel_aktiv=False,
            akten_mdb_spiegel_aktiv=False,
            pg_host=off_pg.pg_host,
            pg_port=off_pg.pg_port,
            pg_dbname=off_pg.pg_dbname,
            pg_user=off_pg.pg_user,
            pg_password=off_pg.pg_password,
            pg_sslmode=off_pg.pg_sslmode,
        )
    else:
        raw_pw = _get_nl("PostgreSQL", "Passwort", "")
        pg_user_val = _get_nl("PostgreSQL", "Benutzer", "")
        pg_host_val = _get_nl("PostgreSQL", "Host", "")
        clean_h = "".join(c if c.isalnum() or c in "_.-" else "_" for c in (pg_host_val or "localhost"))
        clean_u = "".join(c if c.isalnum() or c in "_.-" else "_" for c in ((pg_user_val or "postgres").lower()))
        cred_target = f"SokoIur_PG:{clean_h}:{clean_u}"

        db_cfg = DbConfig(
            backend="postgres",
            mdb_spiegel_aktiv=False,
            akten_mdb_spiegel_aktiv=False,
            pg_host=pg_host_val,
            pg_port=get_int_flexible(
                netz_cp, "PostgreSQL", "Port", get_int_flexible(lokal_cp, "PostgreSQL", "Port", 5432)
            ),
            pg_dbname=_get_nl("PostgreSQL", "Datenbank", "sokoiur_adressen") or "sokoiur_adressen",
            pg_user=pg_user_val,
            pg_password=resolve_pg_password(raw_pw, cred_target=cred_target),
            pg_sslmode=_get_nl("PostgreSQL", "SslMode", "prefer") or "prefer",
        )

    letzte: list[str] = []
    for i in range(25):
        val = get_ini_ci(lokal_cp, "Akten", f"LetzteBearbeitetAktenzeichen{i}", "").strip()
        if val and val not in letzte:
            letzte.append(val)

    x_val = _lese_fenster_int(lokal_cp, "X", -16000)
    y_val = _lese_fenster_int(lokal_cp, "Y", -16000)
    b_val = _lese_fenster_int(lokal_cp, "Breite", 640) or 1120
    h_val = _lese_fenster_int(lokal_cp, "Höhe", 400) or 720
    max_raw = (
        get_ini_ci(lokal_cp, "Aktess", "Maximiert", "")
        or get_ini_ci(lokal_cp, "AktesFenster", "Maximiert", "")
        or get_ini_ci(lokal_cp, "AkteFenster", "Maximiert", "0")
    ).strip()

    schrift_size = get_int_flexible(
        lokal_cp,
        "AkteDarstellung",
        "Schriftgroesse",
        get_int_flexible(lokal_cp, "Schriftgroesse", "Baum", 10),
    )
    if schrift_size < 7 or schrift_size > 28:
        schrift_size = 10

    schrift_art = get_ini_ci(lokal_cp, "AkteDarstellung", "Schriftart", "Segoe UI") or "Segoe UI"
    schriften_map = lade_akte_schriften_aus_ini(lokal_cp, default_familie=schrift_art, default_groesse=schrift_size)

    scan_raw = _get_nl("Pfade", "Scan", r"G:\eDok\_scan").strip() or r"G:\eDok\_scan"

    cfg = AkteConfig(
        offline_modus=offline_flag,
        pfad_lokal=siu.pfad_lokal,
        pfad_netz=siu.pfad_netz,
        pfad_prog=siu.pfad_prog,
        offline_netz_pfad=offline_netz_pfad,
        scan_verzeichnis=Path(scan_raw),
        schriftart=schrift_art,
        schriftgroesse=schrift_size,
        schriften=schriften_map,
        feld_hoehe=get_int_flexible(lokal_cp, "AkteDarstellung", "FeldHoehe", 2),
        sound_an=get_ini_ci(lokal_cp, "Sound", "An", "1").strip() != "0",
        dateifilter=_split_filter_muster(get_ini_ci(netz_cp, "Dateifilter", "Endung", "*.wbk,*.tmp,~*")),
        cloud_dateifilter=_split_filter_muster(get_ini_ci(netz_cp, "Dateifilter", "Cloud", "*.wbk,*.tmp,~*")),
        bea_dateifilter=_split_filter_muster(get_ini_ci(netz_cp, "Dateifilter", "Bea", "*.wbk,*.tmp,~*")),
        cloud_basis_url=get_ini_ci(netz_cp, "URL", "Cloud", "https://cloud.sokoiur.de") or "https://cloud.sokoiur.de",
        pdf_tool_pfad=get_ini_ci(lokal_cp, "PDF7", "Pfad", "").strip(),
        seven_zip_pfad=get_ini_ci(lokal_cp, "7zip", "7ZipG", "").strip(),
        letzte_akten=letzte,
        fenster_x=x_val,
        fenster_y=y_val,
        fenster_b=max(640, b_val),
        fenster_h=max(400, h_val),
        fenster_maximiert=(max_raw == "1"),
        start_hinweis=start_hinweis,
    )
    return cfg, db_cfg


def speichere_letzte_akte_in_lokal_siu(siu: SiuManager, az: str) -> list[str]:
    az_clean = (az or "").strip()
    if not az_clean:
        return []
    cp = read_ini_safe(siu.lokal_siu_path)
    bisher = [
        get_ini_ci(cp, "Akten", f"LetzteBearbeitetAktenzeichen{i}", "").strip()
        for i in range(25)
    ]
    neu = [az_clean] + [x for x in bisher if x and x != az_clean]
    neu = neu[:25]
    if not cp.has_section("Akten"):
        cp.add_section("Akten")
    for idx in range(25):
        cp.set("Akten", f"LetzteBearbeitetAktenzeichen{idx}", neu[idx] if idx < len(neu) else "")
    cp.set("Akten", "LetzteFokusAktenzeichen", az_clean)
    write_ini_cp1252(siu.lokal_siu_path, cp)
    return neu
