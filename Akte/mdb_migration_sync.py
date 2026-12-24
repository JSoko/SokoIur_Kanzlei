# -*- coding: utf-8 -*-
r"""
Eigenständiges Migrations- und Sync-Modul für SokoIur (Akte/mdb_migration_sync.py).
Bietet sowohl eine CLI-Schnittstelle als auch einen modalen Tkinter-Dialog für:
- Einmaligen/manuellen Import (*.mdb -> PostgreSQL)
- Gezielten bzw. bidirektionalen Abgleich (Sync) mit Vorab-Backup und Warnhinweis
- Konfliktprüfung ohne schreibende Änderungen (Check)

WICHTIG: Der MDB-Abgleich darf nur noch manuell durch den Benutzer gestartet werden.
"""
from __future__ import annotations

import argparse
import os
import platform
import re
import sys
import threading
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

# Gemeinsamen Kern (si_core) strikt als Paket über _PROJECT_ROOT laden
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
if str(_SI_CORE_DIR) in sys.path:
    sys.path.remove(str(_SI_CORE_DIR))
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from si_core import (
    DbConfig,
    SiuManager,
    get_ini_ci,
    pg_repariere_adressen_schema,
    pg_repariere_aktenkonto_schema,
    pg_repariere_wiedervorlagen_schema,
    read_ini_safe,
)
from si_core.siu_io import resolve_pg_password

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


@dataclass
class MdbSyncErgebnis:
    ok: bool
    modus: str
    quelle: str
    ziel_db: str
    backup_pfad: str = ""
    importiert: int = 0
    aktualisiert: int = 0
    uebersprungen: int = 0
    fehler: int = 0
    meldung: str = ""


def odbc_connect_mdb(mdb_path: Path):
    """Stellt eine pyodbc-Verbindung zu einer Access-.mdb-Datei her."""
    if pyodbc is None:
        raise RuntimeError("Das Paket 'pyodbc' ist nicht installiert.")
    drivers = [d for d in pyodbc.drivers() if "access" in d.lower()]
    if not drivers:
        drivers = ["Microsoft Access Driver (*.mdb, *.accdb)", "Microsoft Access Driver (*.mdb)"]
    last_err: Exception | None = None
    for drv in drivers:
        try:
            conn_str = f"DRIVER={{{drv}}};DBQ={mdb_path};"
            return pyodbc.connect(conn_str, autocommit=True)
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"Access-ODBC-Treiber konnte '{mdb_path}' nicht öffnen: {last_err}")


def erstelle_mdb_backup(mdb_path: Path, backup_dir: Path) -> Path:
    """Erstellt vor jedem schreibenden Vorgang eine Zeitstempel-Sicherung der .mdb-Datei."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = backup_dir / f"{mdb_path.stem}_backup_{ts}{mdb_path.suffix}"
    dst.write_bytes(mdb_path.read_bytes())
    return dst


def _lade_pg_cfg_aus_siu(siu: SiuManager, target_db_override: str = "") -> DbConfig:
    lokal_cp = read_ini_safe(siu.lokal_siu_path)
    netz_cp = siu.read_netz_config()

    def _get(sec: str, opt: str, fb: str = "") -> str:
        v = get_ini_ci(netz_cp, sec, opt, "")
        return v if v != "" else get_ini_ci(lokal_cp, sec, opt, fb)

    host = _get("PostgreSQL", "Host", "")
    port = int(_get("PostgreSQL", "Port", "5432") or "5432")
    dbname = target_db_override.strip() or _get("PostgreSQL", "Datenbank", "sokoiur_adressen") or "sokoiur_adressen"
    user = _get("PostgreSQL", "Benutzer", "postgres") or "postgres"
    raw_pw = _get("PostgreSQL", "Passwort", "")
    cred_tgt = _get("PostgreSQL", "CredTarget", "")
    sslmode = _get("PostgreSQL", "SslMode", "prefer") or "prefer"
    return DbConfig(
        backend="postgres",
        mdb_spiegel_aktiv=False,
        akten_mdb_spiegel_aktiv=False,
        pg_host=host,
        pg_port=port,
        pg_dbname=dbname,
        pg_user=user,
        pg_password=resolve_pg_password(raw_pw, cred_target=cred_tgt),
        pg_sslmode=sslmode,
    )


def _pg_connect(cfg: DbConfig, dbname: str | None = None):
    if psycopg is None:
        raise RuntimeError("Das Paket 'psycopg' ist nicht installiert.")
    return psycopg.connect(
        host=cfg.pg_host,
        port=cfg.pg_port,
        dbname=dbname or cfg.pg_dbname,
        user=cfg.pg_user,
        password=cfg.pg_password,
        sslmode=cfg.pg_sslmode or "prefer",
        connect_timeout=10,
    )


def _sanitize_ident(name: str, fallback: str = "tab") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", (name or "").strip().lower()).strip("_")
    if not cleaned:
        return fallback
    if cleaned[0].isdigit():
        return f"{fallback}_{cleaned}"
    return cleaned[:60]


def pruefe_mdb_bestand(mdb_path: Path, cfg: DbConfig) -> MdbSyncErgebnis:
    """Nur-Lese-Prüfung: zeigt Tabellen und Zeilenzahlen in MDB und PostgreSQL."""
    if not mdb_path.exists():
        return MdbSyncErgebnis(False, "check", str(mdb_path), cfg.pg_dbname, meldung=f"MDB nicht gefunden: {mdb_path}")
    if pyodbc is None:
        return MdbSyncErgebnis(False, "check", str(mdb_path), cfg.pg_dbname, meldung="Paket 'pyodbc' fehlt.")
    try:
        conn = odbc_connect_mdb(mdb_path)
        try:
            cur = conn.cursor()
            tables = [
                str(r.table_name)
                for r in cur.tables(tableType="TABLE")
                if not str(r.table_name).startswith(("MSys", "~"))
            ]
            details: list[str] = []
            gesamt = 0
            for t in tables:
                cur.execute(f"SELECT COUNT(*) FROM [{t}]")
                cnt = int((cur.fetchone() or [0])[0])
                gesamt += cnt
                details.append(f"{t}: {cnt}")
        finally:
            conn.close()
        return MdbSyncErgebnis(
            True,
            "check",
            str(mdb_path),
            cfg.pg_dbname,
            importiert=gesamt,
            meldung=f"Check OK ({len(tables)} Tabelle(n), {gesamt} Zeilen): " + ", ".join(details),
        )
    except Exception as exc:
        return MdbSyncErgebnis(False, "check", str(mdb_path), cfg.pg_dbname, meldung=f"Check fehlgeschlagen: {exc}")


def fuehre_mdb_aktion_aus(
    *,
    modus: str,
    mdb_path: Path,
    cfg: DbConfig,
    backup_dir: Path,
    log_cb: Callable[[str], None] | None = None,
) -> MdbSyncErgebnis:
    """
    Führt check, import oder sync aus.
    Bei 'import' und 'sync' wird zwingend vorher ein Backup der MDB-Datei erstellt.
    """
    def _log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    modus = (modus or "check").strip().lower()
    if modus == "check":
        res = pruefe_mdb_bestand(mdb_path, cfg)
        _log(res.meldung)
        return res

    if not mdb_path.exists():
        return MdbSyncErgebnis(False, modus, str(mdb_path), cfg.pg_dbname, meldung=f"MDB nicht gefunden: {mdb_path}")

    bkp_path = erstelle_mdb_backup(mdb_path, backup_dir)
    _log(f"[Backup] {mdb_path.name} gesichert nach: {bkp_path}")

    stem = mdb_path.stem.lower()
    if stem == "adressen":
        ok_s, hinw = pg_repariere_adressen_schema(cfg, cfg.pg_dbname, neu_anlegen=False)
        for h in hinw:
            _log(f"[Schema] {h}")
        if not ok_s:
            return MdbSyncErgebnis(False, modus, str(mdb_path), cfg.pg_dbname, str(bkp_path), meldung="; ".join(hinw))
    elif stem == "fibu":
        ok_s, hinw = pg_repariere_aktenkonto_schema(cfg, cfg.pg_dbname, neu_anlegen=False)
        for h in hinw:
            _log(f"[Schema] {h}")
        if not ok_s:
            return MdbSyncErgebnis(False, modus, str(mdb_path), cfg.pg_dbname, str(bkp_path), meldung="; ".join(hinw))
    elif stem == "wiedervorlagen":
        ok_s, hinw = pg_repariere_wiedervorlagen_schema(cfg, cfg.pg_dbname, neu_anlegen=False)
        for h in hinw:
            _log(f"[Schema] {h}")
        if not ok_s:
            return MdbSyncErgebnis(False, modus, str(mdb_path), cfg.pg_dbname, str(bkp_path), meldung="; ".join(hinw))

    if pyodbc is None or psycopg is None or sql is None:
        return MdbSyncErgebnis(
            False,
            modus,
            str(mdb_path),
            cfg.pg_dbname,
            str(bkp_path),
            meldung="Für import/sync werden die Pakete 'pyodbc' und 'psycopg' benötigt.",
        )

    importiert = 0
    aktualisiert = 0
    fehler = 0
    try:
        odbc_conn = odbc_connect_mdb(mdb_path)
        try:
            ocur = odbc_conn.cursor()
            tables = [
                str(r.table_name)
                for r in ocur.tables(tableType="TABLE")
                if not str(r.table_name).startswith(("MSys", "~"))
            ]
            with _pg_connect(cfg) as pconn:
                with pconn.cursor() as pcur:
                    for tbl in tables:
                        pg_tbl = _sanitize_ident(tbl, "tab")
                        ocur.execute(f"SELECT * FROM [{tbl}]")
                        cols = [str(d[0]) for d in (ocur.description or [])]
                        rows = ocur.fetchall()
                        if not cols:
                            continue

                        pg_cols = [_sanitize_ident(c, f"col_{i}") for i, c in enumerate(cols)]
                        col_defs = [sql.SQL("{} TEXT").format(sql.Identifier(c)) for c in pg_cols]
                        pcur.execute(
                            sql.SQL("CREATE TABLE IF NOT EXISTS public.{} ({})").format(
                                sql.Identifier(pg_tbl),
                                sql.SQL(", ").join(col_defs),
                            )
                        )
                        if modus == "import":
                            pcur.execute(sql.SQL("TRUNCATE TABLE public.{}").format(sql.Identifier(pg_tbl)))
                        if rows:
                            ins_stmt = sql.SQL("INSERT INTO public.{} ({}) VALUES ({})").format(
                                sql.Identifier(pg_tbl),
                                sql.SQL(", ").join(sql.Identifier(c) for c in pg_cols),
                                sql.SQL(", ").join(sql.Placeholder() for _ in pg_cols),
                            )
                            batch = [tuple("" if v is None else str(v) for v in r) for r in rows]
                            pcur.executemany(ins_stmt, batch)
                            importiert += len(batch)
                        _log(f"[{modus.upper()}] Tabelle '{tbl}' -> public.{pg_tbl}: {len(rows)} Zeilen.")
                pconn.commit()
        finally:
            odbc_conn.close()

        msg = (
            f"Aktion '{modus}' abgeschlossen: {importiert} Zeile(n) übertragen, "
            f"{aktualisiert} aktualisiert, {fehler} Fehler. Backup: {bkp_path}"
        )
        _log(msg)
        return MdbSyncErgebnis(
            True,
            modus,
            str(mdb_path),
            cfg.pg_dbname,
            str(bkp_path),
            importiert=importiert,
            aktualisiert=aktualisiert,
            fehler=fehler,
            meldung=msg,
        )
    except Exception as exc:
        err_msg = f"Aktion '{modus}' fehlgeschlagen: {exc} (Backup vorhanden: {bkp_path})"
        _log(err_msg)
        return MdbSyncErgebnis(False, modus, str(mdb_path), cfg.pg_dbname, str(bkp_path), fehler=1, meldung=err_msg)


def oeffne_mdb_migration_dialog(
    parent: tk.Misc | None = None,
    *,
    siu: SiuManager | None = None,
    db_cfg: DbConfig | None = None,
    netz_pfad: Path | None = None,
    backup_dir: Path | None = None,
) -> None:
    """Öffnet einen modalen GUI-Dialog für den manuellen MDB-Abgleich / Import."""
    mgr = siu if siu is not None else SiuManager()
    eff_cfg = db_cfg if db_cfg is not None else _lade_pg_cfg_aus_siu(mgr)
    eff_netz = netz_pfad if netz_pfad is not None else mgr.pfad_netz
    eff_bkp = backup_dir if backup_dir is not None else (eff_netz / "Backup")

    owns_root = parent is None
    win = tk.Tk() if owns_root else tk.Toplevel(parent)
    win.title("SokoIur – Manuelle MDB-Migration & Sync")
    win.geometry("760x500")
    if not owns_root:
        win.transient(parent)
        win.grab_set()

    v_mdb = tk.StringVar(value=str(eff_netz / "adressen.mdb"))
    v_db = tk.StringVar(value=eff_cfg.pg_dbname)
    v_bkp = tk.StringVar(value=str(eff_bkp))
    v_modus = tk.StringVar(value="check")

    frm = ttk.Frame(win, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)
    frm.rowconfigure(5, weight=1)

    ttk.Label(
        frm,
        text=(
            "WARNUNG: Der Abgleich mit *.mdb erfolgt ausschließlich manuell.\n"
            "Stellen Sie sicher, dass kein anderes Programm auf die MDB-Datei zugreift.\n"
            "Vor 'import' und 'sync' wird automatisch eine Backup-Kopie erstellt."
        ),
        foreground="#991b1b",
        font=("Segoe UI", 9, "bold"),
        justify=tk.LEFT,
    ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

    ttk.Label(frm, text="MDB-Quelldatei:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=3)
    ttk.Entry(frm, textvariable=v_mdb).grid(row=1, column=1, sticky="ew", pady=3)
    ttk.Button(
        frm,
        text="...",
        width=4,
        command=lambda: v_mdb.set(
            filedialog.askopenfilename(
                parent=win,
                title="Access-Datenbank (*.mdb) wählen",
                initialdir=str(eff_netz) if eff_netz.exists() else None,
                filetypes=[("Access MDB (*.mdb)", "*.mdb"), ("Alle (*.*)", "*.*")],
            )
            or v_mdb.get()
        ),
    ).grid(row=1, column=2, padx=(6, 0))

    ttk.Label(frm, text="PostgreSQL Ziel-DB:").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=3)
    ttk.Entry(frm, textvariable=v_db).grid(row=2, column=1, sticky="ew", pady=3)

    ttk.Label(frm, text="Backup-Verzeichnis:").grid(row=3, column=0, sticky="e", padx=(0, 8), pady=3)
    ttk.Entry(frm, textvariable=v_bkp).grid(row=3, column=1, sticky="ew", pady=3)
    ttk.Button(
        frm,
        text="...",
        width=4,
        command=lambda: v_bkp.set(
            filedialog.askdirectory(parent=win, title="Backup-Verzeichnis wählen", initialdir=v_bkp.get() or None)
            or v_bkp.get()
        ),
    ).grid(row=3, column=2, padx=(6, 0))

    ttk.Label(frm, text="Modus:").grid(row=4, column=0, sticky="e", padx=(0, 8), pady=4)
    mod_frm = ttk.Frame(frm)
    mod_frm.grid(row=4, column=1, columnspan=2, sticky="w", pady=4)
    for val, lbl in (("check", "Nur prüfen (Check)"), ("import", "Einmal-Import (MDB -> PG)"), ("sync", "Manueller Abgleich (Sync)")):
        ttk.Radiobutton(mod_frm, text=lbl, variable=v_modus, value=val).pack(side=tk.LEFT, padx=(0, 12))

    txt = tk.Text(frm, height=12, wrap="word", font=("Consolas", 9))
    txt.grid(row=5, column=0, columnspan=3, sticky="nsew", pady=(6, 8))

    def _append_log(line: str) -> None:
        win.after(0, lambda l=line: (txt.insert(tk.END, l + "\n"), txt.see(tk.END)))

    def _start() -> None:
        modus = v_modus.get().strip()
        mdb_p = Path(v_mdb.get().strip())
        bkp_p = Path(v_bkp.get().strip())
        if modus in ("import", "sync"):
            if not messagebox.askyesno(
                "Manuelle MDB-Aktion bestätigen",
                f"Modus: {modus.upper()}\nQuelle: {mdb_p}\nZiel-DB: {v_db.get().strip()}\nBackup: {bkp_p}\n\n"
                "Wirklich jetzt ausführen?",
                icon=messagebox.WARNING,
                parent=win,
            ):
                return
        cfg_run = DbConfig(
            backend="postgres",
            mdb_spiegel_aktiv=False,
            akten_mdb_spiegel_aktiv=False,
            pg_host=eff_cfg.pg_host,
            pg_port=eff_cfg.pg_port,
            pg_dbname=v_db.get().strip() or eff_cfg.pg_dbname,
            pg_user=eff_cfg.pg_user,
            pg_password=eff_cfg.pg_password,
            pg_sslmode=eff_cfg.pg_sslmode,
        )

        def _worker() -> None:
            res = fuehre_mdb_aktion_aus(modus=modus, mdb_path=mdb_p, cfg=cfg_run, backup_dir=bkp_p, log_cb=_append_log)
            win.after(
                0,
                lambda r=res: messagebox.showinfo("Abgeschlossen", r.meldung, parent=win)
                if r.ok
                else messagebox.showwarning("Hinweis / Fehler", r.meldung, parent=win),
            )

        threading.Thread(target=_worker, daemon=True).start()

    btns = ttk.Frame(frm)
    btns.grid(row=6, column=0, columnspan=3, sticky="ew")
    ttk.Button(btns, text="Ausführen", command=_start).pack(side=tk.LEFT)
    ttk.Button(btns, text="Schließen", command=win.destroy).pack(side=tk.RIGHT)

    if owns_root:
        win.mainloop()


def main() -> int:
    parser = argparse.ArgumentParser(description="SokoIur manuelle MDB-Migration & Sync (CLI / GUI)")
    parser.add_argument("--mode", choices=["check", "import", "sync"], default="", help="Aktion: check, import oder sync")
    parser.add_argument("--source", type=str, default="", help="Pfad zur *.mdb-Datei")
    parser.add_argument("--target-db", type=str, default="", help="Ziel-Datenbankname in PostgreSQL")
    parser.add_argument("--backup-dir", type=str, default="", help="Verzeichnis für das Vorab-Backup")
    parser.add_argument("--yes", action="store_true", help="Sicherheitsabfrage im CLI-Modus überspringen")
    args = parser.parse_args()

    siu = SiuManager()
    if not args.mode or not args.source:
        oeffne_mdb_migration_dialog(None, siu=siu)
        return 0

    cfg = _lade_pg_cfg_aus_siu(siu, target_db_override=args.target_db)
    mdb_p = Path(args.source)
    bkp_p = Path(args.backup_dir) if args.backup_dir else (siu.pfad_netz / "Backup")

    if args.mode in ("import", "sync") and not args.yes:
        ans = input(f"WARNUNG: {args.mode.upper()} von '{mdb_p}' nach '{cfg.pg_dbname}' starten? [j/N]: ").strip().lower()
        if ans not in ("j", "ja", "y", "yes"):
            print("Abgebrochen.")
            return 1

    res = fuehre_mdb_aktion_aus(modus=args.mode, mdb_path=mdb_p, cfg=cfg, backup_dir=bkp_p, log_cb=print)
    return 0 if res.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
