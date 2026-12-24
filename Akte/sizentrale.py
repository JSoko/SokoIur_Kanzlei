# -*- coding: utf-8 -*-
"""
SokoIur SiZentrale (sizentrale.py) - Zentrale Telefonwahl-, Adress- und Aktensuche.
Arbeitet ausschliesslich mit PostgreSQL (keine .mdb), uebernimmt die Version von aktes,
verwendet sizentrale.ico und steuert Online/Offline ausschliesslich ueber den Systemstatus.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import platform
import re
import shutil
import subprocess
import sys
import tkinter as tk
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
if _SI_CORE_DIR.exists() and str(_SI_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(_SI_CORE_DIR))
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from si_core import (
    AdressRepository,
    AktenRepository,
    DbConfig,
    SiuManager,
    detect_and_decode,
    get_ini_ci,
    get_int_flexible,
    get_special_folder_26,
    lese_akte_version,
    lese_systemstatus,
    pruefe_netz_und_postgres_status,
    read_ini_safe,
    write_ini_cp1252,
    write_text_cp1252,
)
from si_core.siu_io import schreibe_systemstatus

try:
    import psycopg
except ImportError:
    psycopg = None

try:
    from version import __version__ as _LOCAL_VERSION
    from version import __date__ as _LOCAL_DATE
except ImportError:
    _LOCAL_VERSION = ""
    _LOCAL_DATE = ""


def _ermittle_aktes_version() -> tuple[str, str]:
    """Uebernimmt die Versionsnummer von aktes."""
    ver_info = lese_akte_version(akte_pfad_hint=Path(__file__).resolve().parent)
    ver = str(ver_info.get("version") or _LOCAL_VERSION or "1.000001").strip().lstrip("Vv")
    stand = str(ver_info.get("date") or _LOCAL_DATE or datetime.now().strftime("%d.%m.%Y")).strip()
    return ver, stand


APP_VERSION, APP_DATE = _ermittle_aktes_version()
SW_RESTORE = 9


def _debug_log(msg: str, debug: bool = False) -> None:
    if debug:
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        print(f"[SiZentrale {ts}] {msg}", flush=True)


def get_clipboard_text(root: tk.Tk) -> str:
    try:
        return root.clipboard_get().strip()
    except tk.TclError:
        return ""


def get_bundled_resource(relative_path: str) -> Path | None:
    rel = Path(relative_path)
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / rel)
        candidates.append(Path(meipass) / rel.name)
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / rel)
        candidates.append(exe_dir / "_internal" / rel)
        candidates.append(exe_dir / rel.name)
        candidates.append(exe_dir / "_internal" / rel.name)
    script_dir = Path(__file__).resolve().parent
    candidates.append(script_dir / rel)
    candidates.append(script_dir / rel.name)
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand
    return None


def bring_existing_zentrale_to_front(own_hwnd: int | None = None, debug: bool = False) -> bool:
    """
    Sucht ein bereits offenes SiZentrale-Hauptfenster im Titel,
    holt es in den Vordergrund und gibt True zurueck, falls gefunden.
    """
    if platform.system() != "Windows":
        return False

    user32 = ctypes.windll.user32
    found_hwnd = None
    own_pid = os.getpid()
    browser_suffixes = (
        "- Vivaldi",
        "- Google Chrome",
        "- Mozilla Firefox",
        "- Microsoft Edge",
        "- Opera",
        "- Brave",
        "- Datei-Explorer",
        "- File Explorer",
    )

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    def enum_proc(hwnd, _lparam):
        nonlocal found_hwnd
        if own_hwnd and hwnd == own_hwnd:
            return True
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) == own_pid:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title.endswith(browser_suffixes):
            return True
        if title.startswith(("SiZentrale ", "SokoIurZentrale ")):
            found_hwnd = hwnd
            _debug_log(f"Vorhandenes Fenster gefunden: hwnd={hwnd}, title='{title}'", debug=debug)
            return False
        return True

    user32.EnumWindows(enum_proc, 0)

    if found_hwnd:
        user32.ShowWindow(found_hwnd, SW_RESTORE)
        user32.SetForegroundWindow(found_hwnd)
        return True

    return False


class SokoIurZentraleApp:
    SEKTION_LOKAL = "sizentrale"
    HELP_REL_PATH = "html/SokoIur_Zentrale_Hilfe.html"
    HELP_FILENAME = "SokoIur_Zentrale_Hilfe.html"
    CHANGELOG_REL_PATH = "html/changelog.html"
    CHANGELOG_FILENAME = "changelog.html"

    def __init__(
        self,
        root: tk.Tk | tk.Toplevel,
        build: str = "0",
        version: str = APP_VERSION,
        debug: bool = False,
        embedded: bool = False,
        akte_oeffnen_cb=None,
    ):
        self.root = root
        self.build = build
        self.debug = debug
        self.embedded = bool(embedded)
        self.akte_oeffnen_cb = akte_oeffnen_cb
        ver_akt, stand_akt = _ermittle_aktes_version()
        self.version = (version or ver_akt).lstrip("Vv")
        self.stand_datum = stand_akt

        _debug_log("Pruefe auf bestehende Instanz...", debug=self.debug)
        if bring_existing_zentrale_to_front(debug=self.debug):
            _debug_log("Bestehende Instanz in den Vordergrund geholt -> beende.", debug=self.debug)
            self.root.destroy()
            if self.embedded:
                return
            sys.exit(0)

        self.zentrale_fertig = False
        self.wartetext = ""
        self.warte_x = 0
        self.namen_id = 0
        self.letzte_nummern: list[str] = []
        self._hilfe_win: tk.Toplevel | None = None
        self.lbl_ampel_symbol: tk.Label | None = None

        appdata_root = get_special_folder_26()
        self.pfad_ressourcen: Path = appdata_root / "si_zentrale"

        _debug_log("Initialisiere SiuManager und Repositories...", debug=self.debug)
        self.siu = SiuManager()
        self.db_cfg = DbConfig(backend="postgres", mdb_spiegel_aktiv=False, akten_mdb_spiegel_aktiv=False)
        self.repo = AdressRepository(self.siu, self.db_cfg)
        self.akten_repo = AktenRepository(self.siu, self.db_cfg, akten_mdb_spiegel_aktiv=False)

        self.pfad_lokal: Path = self.siu.pfad_lokal
        self.pfad_netz: Path = self.siu.pfad_netz
        self.pfad_prog: Path = self.siu.pfad_prog
        self.akte_fenster_x = 10
        self.akte_fenster_y = 10
        self.akte_fenster_b = 760
        self.akte_fenster_h = 520
        self.akte_aktenzeichen = "09/99999"
        self.computer_name = platform.node()
        self.systemstatus: dict[str, object] = lese_systemstatus(self.siu)

        self.lcr_ein = True
        self.lcr_regeln = [
            {"trigger": "015", "len": 3, "nr": "*009#"},
            {"trigger": "016", "len": 3, "nr": "*009#"},
            {"trigger": "017", "len": 3, "nr": "*009#"},
        ]

        _debug_log("Stelle Ressourcen bereit...", debug=self.debug)
        self.ressourcen_bereitstellen()
        _debug_log("Lade Konfiguration...", debug=self.debug)
        self.konfiguration_laden()
        self.lcr_initialisieren()
        self.msg_siu_verarbeiten()
        self.letzte_tel_nrn_datei_lesen()

        _debug_log("Baue Hauptfenster auf...", debug=self.debug)
        self.fenster_telefonwahl_aufbauen()
        self._aktualisiere_systemstatus(pruefen_live=True)
        self.letzte_nummern_einlesen()
        self.adresse_nach_telefon_suchen()

        self.root.update_idletasks()
        own_hwnd = self.root.winfo_id()
        if platform.system() == "Windows":
            try:
                own_hwnd = ctypes.windll.user32.GetAncestor(own_hwnd, 2) or own_hwnd
            except Exception:
                pass
        if bring_existing_zentrale_to_front(own_hwnd=own_hwnd, debug=self.debug):
            _debug_log("Doppeltes Fenster nach Aufbau erkannt -> beende.", debug=self.debug)
            self.root.destroy()
            if self.embedded:
                return
            sys.exit(0)

        self.zentrale_fertig = True
        self._aktualisiere_fenstertitel()
        self._aktualisiere_statusleiste("OK")
        _debug_log("Initialisierung abgeschlossen.", debug=self.debug)

    def _finde_zentrale_icon(self) -> Path | None:
        kandidaten = [
            self.pfad_ressourcen / "sizentrale.ico",
            get_bundled_resource("sizentrale.ico"),
            Path(__file__).resolve().parent / "sizentrale.ico",
            self.pfad_prog / "sizentrale.ico",
            self.pfad_netz / "sizentrale.ico",
            get_bundled_resource("SokoIur.ico"),
            self.pfad_ressourcen / "SokoIur.ico",
        ]
        for ic in kandidaten:
            if ic is not None and ic.exists() and ic.is_file():
                return ic
        return None

    def ressourcen_bereitstellen(self) -> None:
        try:
            self.pfad_ressourcen.mkdir(parents=True, exist_ok=True)
            html_dir = self.pfad_ressourcen / "html"
            html_dir.mkdir(parents=True, exist_ok=True)

            for rel_path, fname in (
                (self.HELP_REL_PATH, self.HELP_FILENAME),
                (self.CHANGELOG_REL_PATH, self.CHANGELOG_FILENAME),
            ):
                src = get_bundled_resource(rel_path)
                if src is not None:
                    dst = html_dir / fname
                    if not dst.exists() or src.stat().st_size != dst.stat().st_size:
                        shutil.copy2(src, dst)

            src_ico = self._finde_zentrale_icon()
            if src_ico is not None:
                dst_ico = self.pfad_ressourcen / "sizentrale.ico"
                if not dst_ico.exists() or src_ico.stat().st_size != dst_ico.stat().st_size:
                    shutil.copy2(src_ico, dst_ico)
        except OSError:
            pass

    def _oeffne_html_ressource(self, rel_path: str, fname: str, titel: str) -> None:
        kandidaten = [
            self.pfad_ressourcen / "html" / fname,
            get_bundled_resource(rel_path),
            self.pfad_prog / "html" / fname,
            self.pfad_netz / "html" / fname,
            self.pfad_lokal / "html" / fname,
        ]
        for kand in kandidaten:
            if kand is not None and kand.exists() and kand.is_file():
                webbrowser.open(kand.resolve().as_uri())
                return
        messagebox.showinfo(titel, f"Datei '{fname}' nicht gefunden. Zeige Kurzinfo.")
        self.hilfe_fenster_oeffnen()

    def changelog_oeffnen(self, _event=None) -> None:
        self._oeffne_html_ressource(self.CHANGELOG_REL_PATH, self.CHANGELOG_FILENAME, "Changelog")

    def _find_lokal_siu(self) -> Path | None:
        for name in ("lokal.siu", "Lokal.siu"):
            p = self.pfad_lokal / name
            if p.exists():
                return p
        return None

    def _stelle_sizentrale_schluessel_sicher(self, cp, siu_path: Path) -> None:
        geaendert = False
        if not cp.has_section(self.SEKTION_LOKAL):
            cp.add_section(self.SEKTION_LOKAL)
            geaendert = True

        defaults: dict[str, str] = {
            "Version": self.version,
            "FensterX": str(self.akte_fenster_x),
            "FensterY": str(self.akte_fenster_y),
            "FensterBreite": str(self.akte_fenster_b),
            "FensterHoehe": str(self.akte_fenster_h),
            "LcrAktiv": "1" if self.lcr_ein else "0",
            "LetzteNummerMax": "30",
            "NextcloudSyncAktiv": "0",
            "NextcloudIntervallSek": "300",
        }
        vorhanden = {k.lower() for k in cp.options(self.SEKTION_LOKAL)}
        for k, v in defaults.items():
            if k.lower() not in vorhanden:
                cp.set(self.SEKTION_LOKAL, k, v)
                geaendert = True

        if geaendert:
            try:
                write_ini_cp1252(siu_path, cp)
            except Exception:
                pass

    def _speichere_sizentrale_konfig(self) -> None:
        try:
            siu_path = self._find_lokal_siu() or self.siu.lokal_siu_path
            cp = read_ini_safe(siu_path)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "Version", self.version)
            cp.set(
                self.SEKTION_LOKAL,
                "LcrAktiv",
                "1" if (getattr(self, "lcr_var", None) and self.lcr_var.get()) else ("1" if self.lcr_ein else "0"),
            )
            if self.root.winfo_exists() and self.root.state() not in ("iconic", "zoomed"):
                cp.set(self.SEKTION_LOKAL, "FensterX", str(int(self.root.winfo_x())))
                cp.set(self.SEKTION_LOKAL, "FensterY", str(int(self.root.winfo_y())))
                cp.set(self.SEKTION_LOKAL, "FensterBreite", str(int(self.root.winfo_width())))
                cp.set(self.SEKTION_LOKAL, "FensterHoehe", str(int(self.root.winfo_height())))
            write_ini_cp1252(siu_path, cp)
        except Exception:
            pass

    def konfiguration_laden(self):
        self.siu.reload()
        self.pfad_lokal = self.siu.pfad_lokal
        self.pfad_netz = self.siu.pfad_netz
        self.pfad_prog = self.siu.pfad_prog

        lokal_siu = self._find_lokal_siu()
        if lokal_siu is None:
            self.pfad_lokal.mkdir(parents=True, exist_ok=True)
            messagebox.showwarning(
                "Hinweis",
                f"{self.pfad_lokal / 'lokal.siu'} wurde nicht gefunden. Es wird ein Grundgerüst angelegt.",
            )
            default_lokal = self.pfad_lokal / "lokal.siu"
            write_text_cp1252(
                default_lokal,
                f"[Pfade]\nlokal={self.pfad_lokal}\nNetz=\nProg={self.pfad_prog}\n",
            )
            lokal_siu = default_lokal

        cp = read_ini_safe(lokal_siu)
        netz_val = get_ini_ci(cp, "Pfade", "Netz", "").strip()
        if netz_val and netz_val.lower() != "leer":
            self.pfad_netz = Path(netz_val)
            if not str(self.pfad_netz).endswith(("\\", "/")):
                self.pfad_netz = Path(str(self.pfad_netz) + "\\")
            self.siu.pfad_netz = self.pfad_netz

        prog_val = get_ini_ci(cp, "Pfade", "Prog", "").strip()
        if prog_val:
            self.pfad_prog = Path(prog_val)

        raw_x = get_int_flexible(cp, self.SEKTION_LOKAL, "FensterX", get_int_flexible(cp, "AkteFenster", "X", 10))
        raw_y = get_int_flexible(cp, self.SEKTION_LOKAL, "FensterY", get_int_flexible(cp, "AkteFenster", "Y", 10))
        raw_b = max(
            600,
            get_int_flexible(cp, self.SEKTION_LOKAL, "FensterBreite", get_int_flexible(cp, "AkteFenster", "breite", 760)),
        )
        raw_h = max(
            420,
            get_int_flexible(cp, self.SEKTION_LOKAL, "FensterHoehe", get_int_flexible(cp, "AkteFenster", "Höhe", 520)),
        )

        # Schutz gegen Offscreen-Koordinaten (z. B. -32000 minimiert oder außerhalb des Bildschirms)
        try:
            self.root.update_idletasks()
            sw = int(self.root.winfo_screenwidth())
            sh = int(self.root.winfo_screenheight())
            if raw_x < -200 or raw_x > sw - 120:
                raw_x = 40
            if raw_y < -200 or raw_y > sh - 120:
                raw_y = 40
        except Exception:
            raw_x, raw_y = 40, 40

        self.akte_fenster_x = raw_x
        self.akte_fenster_y = raw_y
        self.akte_fenster_b = raw_b
        self.akte_fenster_h = raw_h

        self.lcr_ein = get_ini_ci(cp, self.SEKTION_LOKAL, "LcrAktiv", "1").strip() != "0"
        self.akte_aktenzeichen = get_ini_ci(cp, "Akten", "LetzteBearbeitetAktenzeichen", "09/99999")
        self.computer_name = get_ini_ci(cp, "Rechner", "Rechner", platform.node())

        self._stelle_sizentrale_schluessel_sicher(cp, lokal_siu)

        netz_cp = (
            self.siu.read_netz_config()
            if hasattr(self.siu, "read_netz_config")
            else read_ini_safe(self.pfad_netz / "netz.siu")
        )

        def _n_or_l(sec: str, opt: str, fb: str = "") -> str:
            v = get_ini_ci(netz_cp, sec, opt, "")
            return v if v != "" else get_ini_ci(cp, sec, opt, fb)

        pg_host = _n_or_l("PostgreSQL", "Host", "")
        pg_port = (
            get_int_flexible(netz_cp, "PostgreSQL", "Port", 5432)
            if get_ini_ci(netz_cp, "PostgreSQL", "Port", "")
            else get_int_flexible(cp, "PostgreSQL", "Port", 5432)
        )
        pg_db = _n_or_l("PostgreSQL", "Datenbank", "sokoiur_adressen")
        pg_user = _n_or_l("PostgreSQL", "Benutzer", "")
        pg_pw = _n_or_l("PostgreSQL", "Passwort", "")
        pg_ssl = _n_or_l("PostgreSQL", "SslMode", "prefer")

        self.db_cfg = DbConfig(
            backend="postgres",
            mdb_spiegel_aktiv=False,
            akten_mdb_spiegel_aktiv=False,
            pg_host=pg_host,
            pg_port=pg_port,
            pg_dbname=pg_db or "sokoiur_adressen",
            pg_user=pg_user,
            pg_password=pg_pw,
            pg_sslmode=pg_ssl or "prefer",
        )
        self.repo = AdressRepository(self.siu, self.db_cfg)
        self.akten_repo = AktenRepository(self.siu, self.db_cfg, akten_mdb_spiegel_aktiv=False)

    def _ist_pg_online(self) -> bool:
        return bool(self.systemstatus.get("pg_online"))

    def _ist_netz_online(self) -> bool:
        return bool(self.systemstatus.get("netz_online"))

    def _aktualisiere_systemstatus(self, pruefen_live: bool = True) -> dict[str, object]:
        if pruefen_live:
            status = pruefe_netz_und_postgres_status(
                self.siu,
                pg_host=self.db_cfg.pg_host,
                pg_port=int(self.db_cfg.pg_port or 5432),
            )
        else:
            status = lese_systemstatus(self.siu)

        self.systemstatus = status
        if self.lbl_ampel_symbol is not None and self.lbl_ampel_symbol.winfo_exists():
            self.lbl_ampel_symbol.configure(fg=str(status.get("ampel_farbe") or "#dc2626"))
        self._aktualisiere_fenstertitel()
        return status

    def _systemstatus_umschalten(self) -> None:
        """Schaltet den Betriebsmodus ausschliesslich im Systemstatus um (ohne lokal.siu / netz.siu)."""
        akt_online = bool(self.systemstatus.get("pg_online")) or bool(self.systemstatus.get("netz_online"))
        if akt_online:
            schreibe_systemstatus(
                self.siu,
                pg_online=False,
                netz_online=False,
                pg_host=self.db_cfg.pg_host,
                pg_port=int(self.db_cfg.pg_port or 5432),
            )
            self._aktualisiere_systemstatus(pruefen_live=False)
            self._aktualisiere_statusleiste("Offline (Systemstatus)")
        else:
            self._aktualisiere_systemstatus(pruefen_live=True)
            self._aktualisiere_statusleiste("Online-Status geprüft")

    def _ist_pg_datenbank_vorhanden(self) -> bool:
        if psycopg is None or not self.db_cfg.pg_host:
            return False
        conn = None
        try:
            conn = psycopg.connect(
                host=self.db_cfg.pg_host,
                port=self.db_cfg.pg_port,
                dbname=self.db_cfg.pg_dbname,
                user=self.db_cfg.pg_user,
                password=self.db_cfg.pg_password,
                sslmode=self.db_cfg.pg_sslmode,
                connect_timeout=1.5,
            )
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT (to_regclass('public.akten') IS NOT NULL)
                            OR (to_regclass('public.adressen') IS NOT NULL);
                        """
                    )
                    row = cur.fetchone()
                    return bool(row and row[0])
        except Exception:
            return False
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _aktualisiere_fenstertitel(self):
        modus_tag = "PG" if self._ist_pg_online() else "OFFLINE"
        title = f"SiZentrale V{self.version} [{modus_tag}]"
        if not getattr(sys, "frozen", False):
            title = f"{title} PYTHON"
        self.root.title(title)

    def _aktualisiere_statusleiste(self, status_txt: str | None = None) -> None:
        if status_txt is not None and hasattr(self, "status_text_var"):
            self.status_text_var.set(status_txt)
        if hasattr(self, "status_modus_var"):
            ampel_txt = str(self.systemstatus.get("ampel_text") or "PG offline | Netz offline")
            self.status_modus_var.set(f"{ampel_txt} | Netz: {self.pfad_netz}")

    def _prepend_letzte_nummer(self, nr_file: Path, neuer_eintrag: str, max_entries: int = 30) -> list[str]:
        bestehend: list[str] = []
        if nr_file.exists():
            text, _ = detect_and_decode(nr_file.read_bytes())
            bestehend = [line.rstrip("\r") for line in text.splitlines() if line.strip()]
        gekuerzt = ([neuer_eintrag] + bestehend)[:max_entries]
        write_text_cp1252(nr_file, "\n".join(gekuerzt) + ("\n" if gekuerzt else ""))
        return gekuerzt

    def _register_mnemonic_button(self, parent, raw_label: str, command, width=None):
        amp_idx = raw_label.find("&")
        if amp_idx != -1 and amp_idx + 1 < len(raw_label):
            mnemonic_char = raw_label[amp_idx + 1].lower()
            clean_text = raw_label[:amp_idx] + raw_label[amp_idx + 1 :]
            underline_idx = amp_idx
        else:
            mnemonic_char = None
            clean_text = raw_label
            underline_idx = -1

        kwargs = {"text": clean_text, "command": command}
        if width is not None:
            kwargs["width"] = width
        if underline_idx >= 0:
            kwargs["underline"] = underline_idx

        btn = ttk.Button(parent, **kwargs)
        if mnemonic_char and mnemonic_char.isalnum():
            def trigger(_event=None, b=btn, cmd=command):
                if str(b.cget("state")) != "disabled":
                    b.invoke()
                else:
                    cmd()
                return "break"

            for seq in (
                f"<Alt-{mnemonic_char}>",
                f"<Alt-{mnemonic_char.upper()}>",
                f"<Alt-Key-{mnemonic_char}>",
                f"<Alt-Key-{mnemonic_char.upper()}>",
            ):
                self.root.bind(seq, trigger, add="+")
        return btn

    def lcr_initialisieren(self):
        self.lcr_regeln = [
            {"trigger": "015", "len": 3, "nr": "*009#"},
            {"trigger": "016", "len": 3, "nr": "*009#"},
            {"trigger": "017", "len": 3, "nr": "*009#"},
        ]

    def msg_siu_verarbeiten(self):
        msg_file = self.pfad_lokal / "msg.siu"
        if msg_file.exists():
            write_text_cp1252(msg_file, "")

    def letzte_tel_nrn_datei_lesen(self):
        nr_file = self.pfad_lokal / "LetzteTelNrn.siu"
        if nr_file.exists():
            text, _ = detect_and_decode(nr_file.read_bytes())
            self.letzte_nummern = [line.rstrip("\r") for line in text.splitlines() if line.strip()][:30]

    def _move_namen_selection(self, delta: int):
        size = self.namen_listbox.size()
        if size <= 0:
            return
        cur = self.namen_listbox.curselection()
        new_idx = (0 if delta > 0 else size - 1) if not cur else max(0, min(size - 1, cur[0] + delta))
        self.namen_listbox.selection_clear(0, tk.END)
        self.namen_listbox.selection_set(new_idx)
        self.namen_listbox.activate(new_idx)
        self.namen_listbox.see(new_idx)
        self.namen_klick()

    def _move_akten_selection(self, delta: int):
        size = self.akten_listbox.size()
        if size <= 0:
            return
        cur = self.akten_listbox.curselection()
        new_idx = (0 if delta > 0 else size - 1) if not cur else max(0, min(size - 1, cur[0] + delta))
        self.akten_listbox.selection_clear(0, tk.END)
        self.akten_listbox.selection_set(new_idx)
        self.akten_listbox.activate(new_idx)
        self.akten_listbox.see(new_idx)

    def _focus_akten_listbox(self):
        self.akten_listbox.focus_set()
        if self.akten_listbox.size() > 0 and not self.akten_listbox.curselection():
            self.akten_listbox.selection_set(0)
            self.akten_listbox.activate(0)
            self.akten_listbox.see(0)

    def fenster_telefonwahl_aufbauen(self):
        self._aktualisiere_fenstertitel()
        self.root.geometry(f"{self.akte_fenster_b}x{self.akte_fenster_h}+{self.akte_fenster_x}+{self.akte_fenster_y}")
        self.root.deiconify()
        self.root.lift()

        icon_cand = self._finde_zentrale_icon()
        if platform.system() == "Windows" and icon_cand and icon_cand.exists():
            try:
                if isinstance(self.root, tk.Toplevel):
                    self.root.iconbitmap(str(icon_cand))
                else:
                    self.root.iconbitmap(default=str(icon_cand))
            except tk.TclError:
                pass

        dial_bar = ttk.Frame(self.root, padding=(6, 6, 6, 2))
        dial_bar.pack(fill=tk.X)

        self.lcr_var = tk.BooleanVar(value=self.lcr_ein)
        ttk.Checkbutton(dial_bar, text="LCR", variable=self.lcr_var).pack(side=tk.LEFT, padx=(0, 6))

        self.letzte_nr_combo = ttk.Combobox(dial_bar, width=28, state="readonly")
        self.letzte_nr_combo.pack(side=tk.LEFT, padx=(0, 6))
        self.letzte_nr_combo.bind("<<ComboboxSelected>>", self.letzte_nummern_klick)

        def on_escape(_event=None):
            self.eingabe_loeschen_klick()
            return "break"

        def on_return_name(_event=None):
            self.name_klick()
            return "break"

        def on_arrow_up(_event=None):
            self._move_namen_selection(-1)
            return "break"

        def on_arrow_down(_event=None):
            self._move_namen_selection(1)
            return "break"

        def on_namen_tab(_event=None):
            self._focus_akten_listbox()
            return "break"

        def on_akten_arrow_up(_event=None):
            self._move_akten_selection(-1)
            return "break"

        def on_akten_arrow_down(_event=None):
            self._move_akten_selection(1)
            return "break"

        def on_akten_return(_event=None):
            self.neu_klick()
            return "break"

        clip_val = get_clipboard_text(self.root)[:50]
        self.eingabe_var = tk.StringVar(value=clip_val)
        self.eingabe_entry = ttk.Entry(dial_bar, textvariable=self.eingabe_var, width=32, font=("Segoe UI", 12))
        self.eingabe_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        self.eingabe_entry.select_range(0, tk.END)
        self.eingabe_entry.bind("<Escape>", on_escape)
        self.eingabe_entry.bind("<KeyPress-Escape>", on_escape)
        self.eingabe_entry.bind("<Return>", on_return_name)
        self.eingabe_entry.bind("<KP_Enter>", on_return_name)
        self.eingabe_entry.bind("<Up>", on_arrow_up)
        self.eingabe_entry.bind("<Down>", on_arrow_down)

        self.root.bind("<Escape>", on_escape, add="+")
        self.root.bind("<KeyPress-Escape>", on_escape, add="+")

        self._register_mnemonic_button(dial_bar, "&esc", self.eingabe_loeschen_klick, width=4).pack(side=tk.LEFT, padx=2)
        ttk.Button(dial_bar, text="Wählen", command=self.waehlen_klick).pack(side=tk.LEFT, padx=2)

        action_bar = ttk.Frame(self.root, padding=(6, 4))
        action_bar.pack(fill=tk.X)

        self._register_mnemonic_button(action_bar, "N&ame", self.name_klick).pack(side=tk.LEFT, padx=2)
        self._register_mnemonic_button(action_bar, "&TelNr", self.telnr_klick).pack(side=tk.LEFT, padx=2)
        self._register_mnemonic_button(action_bar, "&Rubrum", self.rubrum_klick).pack(side=tk.LEFT, padx=2)
        self._register_mnemonic_button(action_bar, "&Oeffnen", self.oeffnen_klick).pack(side=tk.LEFT, padx=(12, 2))
        self._register_mnemonic_button(action_bar, "&Neu", self.neu_klick).pack(side=tk.LEFT, padx=2)
        ttk.Button(action_bar, text="≡", width=3, command=self.changelog_oeffnen).pack(side=tk.LEFT, padx=(6, 2))
        ttk.Button(action_bar, text="?", width=3, command=self.hilfe_fenster_oeffnen).pack(side=tk.LEFT, padx=2)

        lists_frame = ttk.Frame(self.root, padding=6)
        lists_frame.pack(fill=tk.BOTH, expand=True)

        left_col = ttk.Frame(lists_frame)
        left_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 4))
        ttk.Label(left_col, text="Namen:").pack(anchor="w")
        self.namen_listbox = tk.Listbox(left_col, exportselection=False)
        self.namen_listbox.pack(fill=tk.BOTH, expand=True)
        self.namen_listbox.insert(tk.END, "unbekannt")
        self.namen_listbox.bind("<<ListboxSelect>>", self.namen_klick)
        self.namen_listbox.bind("<Up>", on_arrow_up)
        self.namen_listbox.bind("<Down>", on_arrow_down)
        self.namen_listbox.bind("<Tab>", on_namen_tab)

        namen_btn_row = ttk.Frame(left_col)
        namen_btn_row.pack(fill=tk.X, pady=(4, 0))
        self.btn_name_aendern = ttk.Button(namen_btn_row, text="Name ändern", command=self.name_aendern_klick)
        self.btn_name_loeschen = ttk.Button(namen_btn_row, text="Name löschen", command=self.name_loeschen_klick)

        right_col = ttk.Frame(lists_frame)
        right_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(4, 0))
        ttk.Label(right_col, text="Akten:").pack(anchor="w")
        self.akten_listbox = tk.Listbox(right_col, exportselection=False)
        self.akten_listbox.pack(fill=tk.BOTH, expand=True)
        self.akten_listbox.insert(tk.END, "ohne")
        self.akten_listbox.bind("<Up>", on_akten_arrow_up)
        self.akten_listbox.bind("<Down>", on_akten_arrow_down)
        self.akten_listbox.bind("<Return>", on_akten_return)
        self.akten_listbox.bind("<KP_Enter>", on_akten_return)
        self.akten_listbox.bind("<Double-Button-1>", on_akten_return)

        kontakt_frame = ttk.LabelFrame(self.root, text="Kontaktdaten", padding=6)
        kontakt_frame.pack(fill=tk.X, padx=6, pady=4)

        spalten = ["Festnetz", "Handy", "Telefax", "E-Mail", "WWW"]
        for col_idx, title in enumerate(spalten, start=1):
            ttk.Label(kontakt_frame, text=title, anchor="center").grid(row=0, column=col_idx, padx=4, sticky="ew")

        self.kontakt_buttons: dict[str, ttk.Button] = {}
        zeilen = [
            ("Privat:", [
                ("TelPrivat", self.tel_privat_klick),
                ("HandyPrivat", self.handy_privat_klick),
                ("FaxPrivat", self.fax_privat_klick),
                ("EMailPrivat", self.email_privat_klick),
                ("WWWPrivat", self.www_privat_klick),
            ]),
            ("Geschäft:", [
                ("TelGeschäftl", self.tel_geschaeftl_klick),
                ("HandyGeschäftl", self.handy_geschaeftl_klick),
                ("FaxGeschäftl", self.fax_geschaeftl_klick),
                ("EMailGeschäftl", self.email_geschaeftl_klick),
                ("WWWGeschäftl", self.www_geschaeftl_klick),
            ]),
        ]

        for row_idx, (row_label, defs) in enumerate(zeilen, start=1):
            ttk.Label(kontakt_frame, text=row_label).grid(row=row_idx, column=0, padx=4, pady=2, sticky="w")
            for col_idx, (key, handler) in enumerate(defs, start=1):
                btn = ttk.Button(kontakt_frame, text="", width=16, command=handler)
                btn.grid(row=row_idx, column=col_idx, padx=2, pady=2, sticky="ew")
                self.kontakt_buttons[key] = btn

        self.arbeits_canvas = tk.Canvas(self.root, height=24, highlightthickness=1, highlightbackground="#888")
        self.warte_label_var = tk.StringVar(value="")
        ttk.Label(self.arbeits_canvas, textvariable=self.warte_label_var).pack(fill=tk.BOTH, expand=True)

        status_bar = ttk.Frame(self.root, relief=tk.SUNKEN, padding=(6, 3))
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)
        self.lbl_ampel_symbol = tk.Label(
            status_bar,
            text="●",
            fg=str(self.systemstatus.get("ampel_farbe") or "#dc2626"),
            font=("Segoe UI", 12, "bold"),
            cursor="hand2",
        )
        self.lbl_ampel_symbol.pack(side=tk.LEFT, padx=(0, 6))
        self.lbl_ampel_symbol.bind("<Button-1>", lambda _e: self._systemstatus_umschalten())

        self.status_text_var = tk.StringVar(value="Start...")
        self.status_modus_var = tk.StringVar(value="")
        self.status_suche_var = tk.StringVar(value="")
        self.status_namen_var = tk.StringVar(value="")
        self.status_akten_var = tk.StringVar(value="")

        ttk.Label(status_bar, textvariable=self.status_text_var, width=20).pack(side=tk.LEFT)
        ttk.Label(status_bar, textvariable=self.status_modus_var).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Button(status_bar, text="Online/Offline", command=self._systemstatus_umschalten).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Label(status_bar, textvariable=self.status_akten_var, width=16).pack(side=tk.RIGHT)
        ttk.Label(status_bar, textvariable=self.status_namen_var, width=14).pack(side=tk.RIGHT)
        ttk.Label(status_bar, textvariable=self.status_suche_var, width=22).pack(side=tk.RIGHT)

        self.root.protocol("WM_DELETE_WINDOW", self._beenden)

    def _beenden(self) -> None:
        self._speichere_sizentrale_konfig()
        self.root.destroy()

    def _positioniere_im_hauptfenster(self, win: tk.Toplevel, width: int, height: int):
        self.root.update_idletasks()
        pos_x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - width) // 2)
        pos_y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - height) // 2)
        win.geometry(f"{width}x{height}+{pos_x}+{pos_y}")

    def hilfe_fenster_oeffnen(self):
        win_w, win_h = 520, 360
        if self._hilfe_win is not None and self._hilfe_win.winfo_exists():
            self._positioniere_im_hauptfenster(self._hilfe_win, win_w, win_h)
            self._hilfe_win.lift()
            self._hilfe_win.focus_set()
            return

        win = tk.Toplevel(self.root)
        self._hilfe_win = win
        win.title(f"Hilfe - SiZentrale V{self.version}")
        win.resizable(True, True)
        win.transient(self.root)
        self._positioniere_im_hauptfenster(win, win_w, win_h)

        container = ttk.Frame(win, padding=14)
        container.pack(fill=tk.BOTH, expand=True)

        footer = ttk.Frame(container)
        footer.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        ttk.Button(
            footer,
            text="Handbuch (HTML)",
            command=lambda: self._oeffne_html_ressource(self.HELP_REL_PATH, self.HELP_FILENAME, "Hilfe"),
        ).pack(side=tk.LEFT)
        ttk.Button(footer, text="Schließen", command=win.destroy).pack(side=tk.RIGHT)

        header = ttk.Frame(container)
        header.pack(side=tk.TOP, fill=tk.X)
        ttk.Label(header, text=f"SiZentrale V{self.version} (Stand: {self.stand_datum})", font=("Segoe UI", 13, "bold")).pack(anchor="w")
        ttk.Label(header, text=f"(C) Ursula Sokolowski {datetime.now().year}", font=("Segoe UI", 10)).pack(anchor="w", pady=(2, 10))
        ttk.Separator(header, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 10))

        beschreibung = (
            "SiZentrale unterstützt die tägliche Arbeit mit Akten und Adressen über PostgreSQL und si_core:\n\n"
            "• Suche nach Personen und Akten: Namen, Telefonnummern oder Rubrum durchsuchen.\n"
            "• Akten öffnen und anlegen: Akte auswählen und über 'Oeffnen' oder 'Neu' starten.\n"
            "• Telefonnummern wählen: Direkt aus den Kontaktdaten oder über das Eingabefeld wählen (inkl. LCR)."
        )
        ttk.Label(container, text=beschreibung, font=("Segoe UI", 10), justify=tk.LEFT, wraplength=480).pack(
            side=tk.TOP, anchor="nw", fill=tk.BOTH, expand=True
        )

    def _pg_connection(self):
        if psycopg is None or not self.db_cfg.pg_host:
            return None
        if hasattr(self.repo, "_connect_pg"):
            return self.repo._connect_pg()
        return psycopg.connect(
            host=self.db_cfg.pg_host,
            port=self.db_cfg.pg_port,
            dbname=self.db_cfg.pg_dbname or "sokoiur_adressen",
            user=self.db_cfg.pg_user,
            password=self.db_cfg.pg_password,
            sslmode=self.db_cfg.pg_sslmode or "prefer",
            connect_timeout=2,
        )

    def _warten(self, aktiv: bool):
        if aktiv:
            self.zentrale_fertig = False
            self.warte_label_var.set(self.wartetext or "Bitte warten...")
            self.arbeits_canvas.pack(fill=tk.X, padx=6, pady=(0, 2))
            self._arbeitsanzeige_tick()
        else:
            self.zentrale_fertig = True
            self.arbeits_canvas.pack_forget()
        self.root.update_idletasks()

    def _arbeitsanzeige_tick(self):
        if self.zentrale_fertig:
            return
        self.warte_x = (self.warte_x + 20) % 360
        self.root.after(200, self._arbeitsanzeige_tick)

    def _like_pattern(self, raw: str) -> str:
        s = raw.replace("*", "%")
        s = re.sub(r"%+", "%", s)
        return f"%{s.strip('%')}%" if s.strip("%") else "%"

    def _clear_kontakte(self):
        for btn in self.kontakt_buttons.values():
            btn.config(text="")

    def _fill_kontakte_from_rec(self, rec: dict[str, object]):
        lower = {k.lower(): v for k, v in rec.items()}
        mapping = {
            "TelPrivat": ("telprivat", "tel_privat"),
            "TelGeschäftl": ("telgeschäftl", "telgeschaeftl", "tel_geschaeftl"),
            "FaxPrivat": ("faxprivat", "fax_privat"),
            "FaxGeschäftl": ("faxgeschäftl", "faxgeschaeftl", "fax_geschaeftl"),
            "HandyPrivat": ("handyprivat", "handy_privat"),
            "HandyGeschäftl": ("handygeschäftl", "handygeschaeftl", "handy_geschaeftl"),
            "WWWGeschäftl": ("homepage",),
            "WWWPrivat": ("homepageprivat", "homepage_privat"),
            "EMailPrivat": ("emailprivat", "email_privat"),
            "EMailGeschäftl": ("emailgeschäftl", "email_geschaeftl"),
        }
        for btn_key, candidates in mapping.items():
            val = ""
            for cand in candidates:
                if cand in lower and lower[cand] is not None:
                    val = str(lower[cand])
                    break
            self.kontakt_buttons[btn_key].config(text=val)

    def eingabe_loeschen_klick(self):
        self.eingabe_var.set("")
        self.status_suche_var.set("")
        self._aktualisiere_statusleiste("OK")
        if hasattr(self, "eingabe_entry"):
            self.eingabe_entry.focus_set()
            self.eingabe_entry.icursor(0)

    def letzte_nummern_einlesen(self):
        self.letzte_nr_combo["values"] = self.letzte_nummern
        if self.letzte_nummern:
            self.letzte_nr_combo.current(0)

    def letzte_nummern_klick(self, _event=None):
        if not self.zentrale_fertig:
            return
        auswahl = self.letzte_nr_combo.get()
        if not auswahl:
            return
        self._warten(True)
        nr = auswahl.split(":", 1)[0].strip()
        self.eingabe_var.set(nr)
        self.status_suche_var.set(nr)
        self.adresse_nach_telefon_suchen()
        self._warten(False)
        self.telnr_klick()

    def adresse_nach_telefon_suchen(self):
        pass

    def waehlen_klick(self):
        if not self.zentrale_fertig:
            return
        nr = self.eingabe_var.get().strip()
        if not nr:
            return

        self._warten(True)
        wahl_nr = nr
        if self.lcr_var.get():
            for rule in self.lcr_regeln:
                if nr[: rule["len"]] == rule["trigger"]:
                    wahl_nr = f"{rule['nr']}{nr}"
                    break

        zeit_hhmm = datetime.now().strftime("%H:%M")
        zeit_voll = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        self._prepend_letzte_nummer(self.pfad_lokal / "LetzteTelNrn.siu", f"{nr}: {zeit_hhmm}", max_entries=30)

        cti_exe = Path(r"C:\Program Files (x86)\PhoneSuite_CTI_Client\cti_client.exe")
        if cti_exe.exists() and platform.system() == "Windows":
            subprocess.Popen([str(cti_exe), "/dial", nr])
        else:
            messagebox.showinfo(
                "CTI-Wahl (Simulation)",
                f"Würde wählen: 00,{wahl_nr}\n(CTI-Client nicht gefunden oder nicht auf Windows)",
            )

        self.letzte_nummern = ([f"{nr}: {zeit_voll}"] + self.letzte_nummern)[:30]
        self.letzte_nummern_einlesen()
        self._warten(False)

    def _wahl_nach_button_klick(self, nummer: str):
        if nummer and nummer.strip():
            self.eingabe_var.set(nummer.strip())
            self.waehlen_klick()

    def _adressen_laden(self) -> list[dict[str, object]]:
        self._aktualisiere_systemstatus(pruefen_live=True)
        try:
            return [dict(r) for r in self.repo.lade_alle(order_by="Name")]
        except Exception as exc:
            messagebox.showerror("Datenbankfehler", f"Adressen konnten nicht geladen werden:\n{exc}")
            return []

    def _regex_from_like(self, like_pat: str) -> re.Pattern:
        parts = ["^"] + [re.escape(ch) if ch != "%" else ".*" for ch in like_pat] + ["$"]
        return re.compile("".join(parts), flags=re.IGNORECASE | re.DOTALL)

    def name_klick(self):
        if not self.zentrale_fertig:
            return
        suchbegriff = self.eingabe_var.get().strip()
        if not suchbegriff:
            return
        self.wartetext = "Namen werden eingelesen..."
        self._warten(True)
        self.status_suche_var.set(suchbegriff)
        rx = self._regex_from_like(self._like_pattern(suchbegriff))
        rows = []
        for r in self._adressen_laden():
            low = {k.lower(): v for k, v in r.items()}
            n = str(low.get("name") or "")
            vn = str(low.get("vorname") or "")
            if rx.match(n) or rx.match(vn):
                rows.append(r)
        self._namen_aus_records_anzeigen(rows)
        self._aktualisiere_statusleiste("OK")
        self._warten(False)

    def telnr_klick(self):
        if not self.zentrale_fertig:
            return
        suchbegriff = self.eingabe_var.get().strip()
        if not suchbegriff:
            return
        self.wartetext = "Telefonnummern werden eingelesen..."
        self._warten(True)
        self.status_suche_var.set(suchbegriff)
        rx = self._regex_from_like(self._like_pattern(suchbegriff))
        tel_keys = (
            "handygeschäftl", "handygeschaeftl", "handy_geschaeftl",
            "handyprivat", "handy_privat",
            "telprivat", "tel_privat",
            "telgeschäftl", "telgeschaeftl", "tel_geschaeftl",
            "faxgeschäftl", "faxgeschaeftl", "fax_geschaeftl",
            "faxprivat", "fax_privat",
        )
        rows = []
        for r in self._adressen_laden():
            low = {k.lower(): v for k, v in r.items()}
            if any(rx.match(str(low.get(k) or "")) for k in tel_keys if low.get(k)):
                rows.append(r)
        self._namen_aus_records_anzeigen(rows)
        self._aktualisiere_statusleiste("OK")
        self._warten(False)

    def rubrum_klick(self):
        if not self.zentrale_fertig:
            return
        suchbegriff = self.eingabe_var.get().strip()
        if not suchbegriff:
            return
        self.wartetext = "Rubri werden eingelesen..."
        self._warten(True)
        self.namen_id = 0
        self.namen_listbox.delete(0, tk.END)
        self.namen_listbox.insert(tk.END, "unbekannt")
        self.status_namen_var.set("0 Namen")
        self.status_suche_var.set(f"R: {suchbegriff}")

        pattern = self._like_pattern(suchbegriff)
        self._akten_abfragen(mode="rubrum", pattern=pattern, person_id=0)
        self._aktualisiere_statusleiste("OK")
        self._warten(False)

    def _namen_aus_records_anzeigen(self, rows: list[dict[str, object]]):
        self._aktualisiere_statusleiste("Namen werden eingelesen")
        self.btn_name_aendern.pack_forget()
        self.btn_name_loeschen.pack_forget()
        self.namen_listbox.delete(0, tk.END)
        self._clear_kontakte()

        if not rows:
            self.namen_id = 0
            self.namen_listbox.insert(tk.END, "unbekannt")
            self.akten_listbox.delete(0, tk.END)
            self.akten_listbox.insert(tk.END, "ohne")
            self.status_namen_var.set("0 Namen")
            return

        eintraege = []
        for r in rows:
            low = {k.lower(): v for k, v in r.items()}
            try:
                rid = int(low.get("id") or 0)
            except (TypeError, ValueError):
                rid = 0
            name = str(low.get("name") or "")
            vorname = str(low.get("vorname") or "")
            eintraege.append((f"{name} {vorname} #{rid}".strip(), rid, r))

        eintraege.sort(key=lambda item: item[0].lower())
        for label, _, _ in eintraege:
            self.namen_listbox.insert(tk.END, label)

        self.namen_listbox.selection_set(0)
        self.status_namen_var.set(f"{len(eintraege)} Name" if len(eintraege) == 1 else f"{len(eintraege)} Namen")
        self.btn_name_aendern.pack(side=tk.LEFT, padx=2)

        _, first_id, first_row = eintraege[0]
        self.namen_id = first_id
        self._fill_kontakte_from_rec(first_row)
        self._akten_fuer_person_laden(self.namen_id)

    def namen_klick(self, _event=None):
        if not self.zentrale_fertig:
            return
        sel = self.namen_listbox.curselection()
        if not sel:
            return
        text = self.namen_listbox.get(sel[0])
        if "#" not in text:
            return
        try:
            self.namen_id = int(text.rsplit("#", 1)[1].strip())
        except ValueError:
            return

        self.wartetext = "Adressdaten werden eingelesen..."
        self._warten(True)
        self.btn_name_aendern.pack(side=tk.LEFT, padx=2)
        self.status_suche_var.set(self.eingabe_var.get())

        for r in self._adressen_laden():
            low = {k.lower(): v for k, v in r.items()}
            if str(low.get("id") or "").strip() == str(self.namen_id):
                self._fill_kontakte_from_rec(r)
                break

        self._akten_fuer_person_laden(self.namen_id)
        self._aktualisiere_statusleiste("OK")
        self._warten(False)

    def _akten_fuer_person_laden(self, person_id: int):
        if person_id <= 0:
            self.akten_listbox.delete(0, tk.END)
            self.akten_listbox.insert(tk.END, "ohne")
            return
        self._akten_abfragen(mode="person", pattern="", person_id=person_id)

    def _akten_abfragen(self, mode: str, pattern: str, person_id: int):
        self.akten_listbox.delete(0, tk.END)
        self._aktualisiere_systemstatus(pruefen_live=True)
        offline_aktiv = not self._ist_pg_online()
        self.akten_repo.offline_modus = offline_aktiv

        try:
            quelle, rows = self.akten_repo.suche_akten(mode=mode, pattern=pattern, person_id=person_id)
        except Exception as exc:
            self.akten_listbox.insert(tk.END, "ohne")
            self.status_akten_var.set("PG-Fehler")
            self._aktualisiere_statusleiste("Fehler beim Lesen aus PostgreSQL")
            messagebox.showwarning(
                "Aktendatenbank (PostgreSQL) nicht lesbar",
                f"Die Akten konnten nicht aus PostgreSQL abgefragt werden:\n{exc}",
            )
            return

        self._akten_treffer_darstellen(rows, quelle_hinweis=quelle)

    def _akten_treffer_darstellen(self, rows: list[tuple[str, str, object]], quelle_hinweis: str = ""):
        if not rows:
            self.akten_listbox.insert(tk.END, "ohne")
            self.status_akten_var.set("0 Akten")
            if self.namen_id > 0:
                self.btn_name_loeschen.pack(side=tk.LEFT, padx=2)
            return

        self.btn_name_loeschen.pack_forget()
        items = []
        for az, rubrum, ablage in rows:
            prefix = "A-" if ablage else ""
            items.append(f"{prefix}{az} {rubrum}".strip())

        items.sort(key=lambda s: s.lower())
        for it in items:
            self.akten_listbox.insert(tk.END, it)
        self.akten_listbox.selection_set(0)
        suffix = f" ({quelle_hinweis})" if quelle_hinweis else ""
        self.status_akten_var.set(f"{len(items)} Akte{suffix}" if len(items) == 1 else f"{len(items)} Akten{suffix}")

    def _ausgewaehltes_az(self) -> str:
        sel = self.akten_listbox.curselection()
        if not sel:
            return "ohne"
        erste_spalte = self.akten_listbox.get(sel[0]).split(" ", 1)[0].strip()
        return erste_spalte[2:] if erste_spalte.startswith("A-") else erste_spalte

    def _starte_akte_exe(self, args: list[str], minimize_self: bool = False) -> None:
        if callable(self.akte_oeffnen_cb) and args:
            first = str(args[0]).strip()
            if first.lower().startswith("-az") and len(first) > 3:
                az_val = first[3:].strip()
                if az_val:
                    if minimize_self:
                        self.root.iconify()
                    self.akte_oeffnen_cb(az_val)
                    return

        kandidaten: list[Path] = []
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            kandidaten.extend([exe_dir / "aktes.exe", exe_dir / "Akte.exe"])
        here = Path(__file__).resolve().parent
        kandidaten.extend([
            here / "aktes.exe",
            self.pfad_prog / "aktes.exe",
            self.pfad_prog / "Akte.exe",
        ])
        for exe_path in kandidaten:
            if exe_path.exists() and platform.system() == "Windows":
                if minimize_self:
                    self.root.iconify()
                subprocess.Popen([str(exe_path), *args], cwd=str(exe_path.parent))
                return

        py_script = here / "aktes.py"
        if py_script.exists():
            if minimize_self:
                self.root.iconify()
            subprocess.Popen([sys.executable, str(py_script), *args], cwd=str(py_script.parent))

    def oeffnen_klick(self):
        if not self.zentrale_fertig:
            return
        az = self._ausgewaehltes_az()
        if az == "ohne":
            return
        self._starte_akte_exe([f"-az{az}"], minimize_self=True)

    def neu_klick(self):
        az = self._ausgewaehltes_az()
        self._starte_akte_exe(["-neu" if az == "ohne" else f"-az{az}"], minimize_self=False)

    def name_aendern_klick(self):
        if not self.zentrale_fertig or self.namen_id <= 0:
            return
        kandidaten: list[Path] = []
        if getattr(sys, "frozen", False):
            kandidaten.append(Path(sys.executable).resolve().parent / "Adresse.exe")
        here = Path(__file__).resolve().parent
        kandidaten.extend([here / "Adresse.exe", self.pfad_prog / "Adresse.exe"])
        for exe in kandidaten:
            if exe.exists() and platform.system() == "Windows":
                subprocess.run([str(exe), str(self.namen_id)], cwd=str(exe.parent), check=False)
                return
        py_adr = here / "Adresse.py"
        if py_adr.exists():
            subprocess.run([sys.executable, str(py_adr), str(self.namen_id)], cwd=str(py_adr.parent), check=False)

    def name_loeschen_klick(self):
        if not self.zentrale_fertig or self.namen_id <= 0:
            return

        self._aktualisiere_systemstatus(pruefen_live=True)
        if not self._ist_pg_online():
            messagebox.showwarning(
                "PostgreSQL offline",
                "Im Offline-Status können keine Adressen in PostgreSQL gelöscht werden.",
            )
            return

        vorname = ""
        nachname = ""
        for r in self._adressen_laden():
            low = {k.lower(): v for k, v in r.items()}
            if str(low.get("id") or "").strip() == str(self.namen_id):
                vorname = str(low.get("vorname") or "")
                nachname = str(low.get("name") or "")
                break

        frage = (
            f"Möchten Sie die Adresse {vorname} {nachname} "
            "unwiederruflich aus der PostgreSQL-Adressdatenbank löschen?"
        )
        if not messagebox.askyesno("Löschen bestätigen", frage):
            return

        try:
            with self.repo._connect_pg() as pconn:
                with pconn.cursor() as pcur:
                    pcur.execute("DELETE FROM public.adressen WHERE id = %s;", (self.namen_id,))
                pconn.commit()
            self.name_klick()
        except Exception as exc:
            messagebox.showerror("Fehler", f"Datensatz konnte nicht gelöscht werden:\n{exc}")

    def tel_privat_klick(self):
        self._wahl_nach_button_klick(self.kontakt_buttons["TelPrivat"].cget("text"))

    def tel_geschaeftl_klick(self):
        self._wahl_nach_button_klick(self.kontakt_buttons["TelGeschäftl"].cget("text"))

    def handy_privat_klick(self):
        self._wahl_nach_button_klick(self.kontakt_buttons["HandyPrivat"].cget("text"))

    def handy_geschaeftl_klick(self):
        self._wahl_nach_button_klick(self.kontakt_buttons["HandyGeschäftl"].cget("text"))

    def fax_privat_klick(self):
        nr = self.kontakt_buttons["FaxPrivat"].cget("text")
        if nr and messagebox.askyesno("Meldung", "Möchten Sie wirklich eine Telefaxnummer anrufen?"):
            self._wahl_nach_button_klick(nr)

    def fax_geschaeftl_klick(self):
        nr = self.kontakt_buttons["FaxGeschäftl"].cget("text")
        if nr and messagebox.askyesno("Meldung", "Möchten Sie wirklich eine Telefaxnummer anrufen?"):
            self._wahl_nach_button_klick(nr)

    def email_privat_klick(self):
        addr = self.kontakt_buttons["EMailPrivat"].cget("text")
        if addr and platform.system() == "Windows":
            os.startfile(f"mailto:{addr}")

    def email_geschaeftl_klick(self):
        addr = self.kontakt_buttons["EMailGeschäftl"].cget("text")
        if addr and platform.system() == "Windows":
            os.startfile(f"mailto:{addr}")

    def www_privat_klick(self):
        url = self.kontakt_buttons["WWWPrivat"].cget("text")
        if url and platform.system() == "Windows":
            os.startfile(url)

    def www_geschaeftl_klick(self):
        url = self.kontakt_buttons["WWWGeschäftl"].cget("text")
        if url and platform.system() == "Windows":
            os.startfile(url)




def oeffne_sizentrale_fenster(
    master: tk.Misc | None = None,
    version: str = APP_VERSION,
    debug: bool = False,
    akte_oeffnen_cb=None,
) -> SokoIurZentraleApp | None:
    """
    Öffnet SiZentrale als eingebettetes Toplevel-Fenster (wenn master übergeben)
    oder als eigenständiges Hauptfenster (wenn master is None, z. B. via aktes.exe -sizentrale).
    Behält in beiden Fällen sizentrale.ico bei.
    """
    if bring_existing_zentrale_to_front(debug=debug):
        return None

    if master is not None:
        win = tk.Toplevel(master)
        app = SokoIurZentraleApp(
            win,
            build="4",
            version=version,
            debug=debug,
            embedded=True,
            akte_oeffnen_cb=akte_oeffnen_cb,
        )
        if not win.winfo_exists():
            return None
        return app

    app_root = tk.Tk()
    app = SokoIurZentraleApp(
        app_root,
        build="4",
        version=version,
        debug=debug,
        embedded=False,
        akte_oeffnen_cb=akte_oeffnen_cb,
    )
    app_root.mainloop()
    return app


if __name__ == "__main__":
    debug_flag = any(a.lower() in ("--debug", "-debug", "/debug") for a in sys.argv[1:])
    _debug_log(f"Starte SiZentrale (argv={sys.argv[1:]})", debug=debug_flag)
    if bring_existing_zentrale_to_front(debug=debug_flag):
        _debug_log("Bereits laufende Instanz aktiv -> Exit 0", debug=debug_flag)
        sys.exit(0)
    app_root = tk.Tk()
    try:
        SokoIurZentraleApp(app_root, build="4", version=APP_VERSION, debug=debug_flag)
        _debug_log("Starte mainloop()...", debug=debug_flag)
        app_root.mainloop()
    except SystemExit:
        raise
    except Exception as exc:
        err_trace = traceback.format_exc()
        _debug_log(f"FEHLER:\n{err_trace}", debug=True)
        try:
            messagebox.showerror("SiZentrale – Startfehler", f"Fehler beim Starten von SiZentrale:\n\n{exc}")
        except Exception:
            pass
        sys.exit(1)
