# -*- coding: utf-8 -*-
"""Umschalt- und Synchronisationslogik für Offline/Online (Postgres + Netz-Basisverzeichnis)."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from si_core import (
    DbConfig,
    OfflinePgJournal,
    PostgresKonfliktEintrag,
    PostgresSyncErgebnis,
    SiuManager,
    baue_offline_pg_db_config,
    get_ini_ci,
    get_int_flexible,
    ist_offline_pg_konfiguriert,
    pruefe_netz_pg_verfuegbar,
    pruefe_offline_pg_verfuegbar,
    read_ini_safe,
    resolve_pg_password,
    setze_systemstatus_online,
    spiegle_postgres_nach_offline_pg,
    synchronisiere_journal_nach_netz_pg,
)

from akte_config import (
    AkteConfig,
    ermittle_offline_daten_verzeichnis,
    lade_akte_konfiguration,
    speichere_db_modus_und_pfad,
)


def baue_netz_pg_db_config_aus_siu(siu: SiuManager, fallback_cfg: DbConfig | None = None) -> DbConfig:
    siu.reload()
    lokal_cp = read_ini_safe(siu.lokal_siu_path)
    netz_file = siu.pfad_netz / "netz.siu"
    netz_cp = read_ini_safe(netz_file) if netz_file.exists() else None

    def _get_n(sec: str, opt: str, fb: str = "") -> str:
        if netz_cp is not None:
            v = get_ini_ci(netz_cp, sec, opt, "")
            if v != "":
                return v
        return get_ini_ci(lokal_cp, sec, opt, fb)

    host = _get_n("PostgreSQL", "Host", getattr(fallback_cfg, "pg_host", ""))
    port = (
        get_int_flexible(netz_cp, "PostgreSQL", "Port", int(getattr(fallback_cfg, "pg_port", 5432) or 5432))
        if netz_cp is not None
        else int(getattr(fallback_cfg, "pg_port", 5432) or 5432)
    )
    dbname = _get_n("PostgreSQL", "Datenbank", getattr(fallback_cfg, "pg_dbname", "sokoiur_adressen")) or "sokoiur_adressen"
    user = _get_n("PostgreSQL", "Benutzer", getattr(fallback_cfg, "pg_user", ""))
    raw_password = _get_n("PostgreSQL", "Passwort", getattr(fallback_cfg, "pg_password", ""))
    clean_h = "".join(c if c.isalnum() or c in "_.-" else "_" for c in (host or "localhost"))
    clean_u = "".join(c if c.isalnum() or c in "_.-" else "_" for c in ((user or "postgres").lower()))
    cred_target = f"SokoIur_PG:{clean_h}:{clean_u}"
    password = resolve_pg_password(raw_password, cred_target=cred_target)
    sslmode = _get_n("PostgreSQL", "SslMode", getattr(fallback_cfg, "pg_sslmode", "prefer")) or "prefer"

    return DbConfig(
        backend="postgres",
        mdb_spiegel_aktiv=False,
        akten_mdb_spiegel_aktiv=False,
        pg_host=host,
        pg_port=port,
        pg_dbname=dbname,
        pg_user=user,
        pg_password=password,
        pg_sslmode=sslmode,
    )


def wechsle_offline_online_mit_retry(
    siu: SiuManager,
    ziel_modus: str,
    fallback_db_cfg: DbConfig | None = None,
    *,
    retry_cb: Callable[[str], bool] | None = None,
) -> tuple[bool, str, AkteConfig | None, DbConfig | None]:
    """
    Schaltet ausschließlich gesteuert durch Akte zwischen 'offline' (Offline-Postgres +
    lokaler Offline-Pfad des Netz-Basisverzeichnisses) und 'network' (Netzwerk-Postgres +
    Netzwerk-Basisverzeichnis) um, prüft Verbindung und Pfad, speichert den Modus und
    bleibt bei fehlendem Offline-Postgres oder nicht erreichbarer DB/Pfad auf der
    funktionierenden Version.
    """
    siu.reload()
    lokal_cp = read_ini_safe(siu.lokal_siu_path)
    off_dir = ermittle_offline_daten_verzeichnis(lokal_cp, siu)
    netz_dir = Path(siu.pfad_netz) if siu.pfad_netz else Path(".")

    if ziel_modus == "offline":
        if not ist_offline_pg_konfiguriert(siu):
            return (
                False,
                "Auf diesem Arbeitsplatz ist kein Offline-Postgres eingerichtet.\n"
                "Die funktionierende Netzwerk-Postgres-Version bleibt aktiv.",
                None,
                None,
            )

        off_ok, off_grund, _ = pruefe_offline_pg_verfuegbar(siu, timeout_sek=2.0)
        if not off_ok:
            return (
                False,
                f"Offline-Postgres ist nicht erreichbar oder nicht vorhanden:\n{off_grund}\n\n"
                "Die bisherige funktionierende Version bleibt aktiv.",
                None,
                None,
            )

        pfad_ok = bool(
            off_dir is not None
            and str(off_dir).strip() not in ("", ".")
            and Path(off_dir).exists()
            and Path(off_dir).is_dir()
        )
        if not pfad_ok:
            return (
                False,
                f"Das lokale Offline-Basisverzeichnis ist nicht vorhanden oder nicht erreichbar:\n"
                f"{off_dir or '(nicht konfiguriert)'}\n\n"
                "Die bisherige funktionierende Version bleibt aktiv.",
                None,
                None,
            )

        speichere_db_modus_und_pfad(siu, "offline", offline_verzeichnis=off_dir)
        neu_cfg, _ = lade_akte_konfiguration(siu, force_offline=True, pruefe_verfuegbarkeit=False)
        neu_cfg.offline_modus = True
        neu_cfg.offline_netz_pfad = off_dir
        off_pg = baue_offline_pg_db_config(siu, mdb_spiegel_aktiv=False)
        neu_db_cfg = DbConfig(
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
        setze_systemstatus_online(
            siu,
            True,
            pg_host=neu_db_cfg.pg_host,
            pg_port=neu_db_cfg.pg_port,
            netz_online=True,
        )
        return (
            True,
            f"Umgeschaltet auf OFFLINE-POSTGRES.\n"
            f"Datenbank: {neu_db_cfg.pg_host}:{neu_db_cfg.pg_port}/{neu_db_cfg.pg_dbname}\n"
            f"Basisverzeichnis: {neu_cfg.effektives_netz_verzeichnis}",
            neu_cfg,
            neu_db_cfg,
        )

    while True:
        netz_pg_cfg = baue_netz_pg_db_config_aus_siu(siu, fallback_cfg=fallback_db_cfg)
        pg_ok, pg_grund = pruefe_netz_pg_verfuegbar(netz_pg_cfg, timeout_sek=2.0)
        netz_pfad_ok = bool(
            netz_dir is not None
            and str(netz_dir).strip() not in ("", ".")
            and Path(netz_dir).exists()
        )

        if pg_ok and netz_pfad_ok:
            speichere_db_modus_und_pfad(siu, "network")
            neu_cfg, _ = lade_akte_konfiguration(siu, force_offline=False, pruefe_verfuegbarkeit=False)
            neu_cfg.offline_modus = False
            neu_db_cfg = netz_pg_cfg
            setze_systemstatus_online(
                siu,
                True,
                pg_host=neu_db_cfg.pg_host,
                pg_port=neu_db_cfg.pg_port,
                netz_online=True,
            )
            return (
                True,
                f"Umgeschaltet auf NETZWERK-POSTGRES (Online).\n"
                f"Datenbank: {neu_db_cfg.pg_host}:{neu_db_cfg.pg_port}/{neu_db_cfg.pg_dbname}\n"
                f"Basisverzeichnis: {neu_cfg.effektives_netz_verzeichnis}",
                neu_cfg,
                neu_db_cfg,
            )

        fehler_teile: list[str] = []
        if not pg_ok:
            fehler_teile.append(f"Netzwerk-Postgres: {pg_grund}")
        if not netz_pfad_ok:
            fehler_teile.append(f"Netzwerk-Basisverzeichnis nicht erreichbar: {netz_dir}")
        details = "\n".join(fehler_teile)

        if retry_cb is not None and retry_cb(details):
            continue

        return (
            False,
            f"{details}\n\nDie bisherige funktionierende Version bleibt aktiv.",
            None,
            None,
        )


def synchronisiere_beide_postgres_datenbanken(
    siu: SiuManager,
    netz_cfg: DbConfig,
    conflict_resolver: Callable[[PostgresKonfliktEintrag], str] | None = None,
) -> dict[str, object]:
    """
    Synchronisiert die beiden PostgreSQL-Datenbanken:
    1. Spielt offene Offline-Änderungen aus dem Journal in die Netzwerk-PG ein (falls Netz-PG erreichbar).
    2. Spiegelt bei erreichbarer Netzwerk-PG den aktuellen Stand nach Offline-PG (sofern Offline-PG verfügbar).
    """
    eff_netz_cfg = baue_netz_pg_db_config_aus_siu(siu, fallback_cfg=netz_cfg)
    off_cfg = baue_offline_pg_db_config(siu, mdb_spiegel_aktiv=False)
    jnl = OfflinePgJournal(siu)
    offene_vorher = jnl.anzahl_offen()

    sync_res: PostgresSyncErgebnis = synchronisiere_journal_nach_netz_pg(
        eff_netz_cfg,
        journal=jnl,
        conflict_resolver=conflict_resolver,
        offline_cfg=off_cfg,
    )

    spiegel_bericht: dict[str, object] = {"ok": False, "zeilen_gesamt": 0, "tabellen": []}
    if sync_res.netz_erreichbar and not sync_res.fehler:
        off_ok, off_grund, _ = pruefe_offline_pg_verfuegbar(siu, timeout_sek=2.0)
        if off_ok:
            try:
                spiegel_bericht = spiegle_postgres_nach_offline_pg(
                    eff_netz_cfg,
                    off_cfg,
                    datenbank_anlegen_falls_fehlend=True,
                )
            except Exception as exc_sp:
                spiegel_bericht = {"ok": False, "fehler": [f"Spiegelung nach Offline-PG fehlgeschlagen: {exc_sp}"]}
        else:
            spiegel_bericht = {"ok": False, "fehler": [f"Offline-Postgres nicht erreichbar: {off_grund}"]}

    return {
        "netz_erreichbar": sync_res.netz_erreichbar,
        "offene_vorher": offene_vorher,
        "sync_ergebnis": sync_res,
        "spiegel_bericht": spiegel_bericht,
    }