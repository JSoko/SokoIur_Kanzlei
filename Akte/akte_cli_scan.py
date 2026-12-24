# -*- coding: utf-8 -*-
r"""
CLI-Argumente, Scan-Protokollierung, Scan-/EML-Übergabe zwischen Instanzen
und Start von SokoIur-Begleitprogrammen.
"""
from __future__ import annotations

import ctypes
import os
import platform
import re
import subprocess
import sys
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
import tkinter as tk
from typing import Any

_AKTE_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _AKTE_DIR.parent
for _p in (_PROJECT_ROOT, _AKTE_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from si_core import (
    SiuManager,
    WiedervorlageEintrag,
    datum_zu_wv_serial,
    get_ini_ci,
    read_ini_safe,
    write_ini_cp1252,
)
from si_core.eml_import import GeparsteEml
from si_core.siu_io import bring_calculator_to_foreground
from akte_config import lade_akte_konfiguration, split_aktenzeichen
from akte_service import AkteService, BeteiligterEintrag


def _ermittle_scan_log_pfad() -> Path:
    r"""Liefert %TEMP%\si_scan.txt (mit Fallback auf das Verzeichnis von aktes.py)."""
    temp_dir = (os.environ.get("TEMP") or os.environ.get("TMP") or "").strip()
    if temp_dir:
        return Path(temp_dir) / "si_scan.txt"
    return Path(__file__).resolve().parent / "si_scan.txt"


def _logge_scan_aufruf(
    argv: list[str],
    cli: dict[str, object] | None = None,
    hinweis: str = "",
) -> Path:
    r"""Schreibt den exakten Programm- und Scan-Aufruf in %TEMP%\si_scan.txt."""
    log_pfad = _ermittle_scan_log_pfad()
    log_pfad.parent.mkdir(parents=True, exist_ok=True)

    zeitstempel = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    roh_cmd = subprocess.list2cmdline([sys.executable, *argv]) if argv else sys.executable

    zeilen = [
        "=" * 72,
        f"Zeitpunkt : {zeitstempel}",
        f"PID       : {os.getpid()}",
        f"Frozen    : {bool(getattr(sys, 'frozen', False))}",
        f"Executable: {sys.executable}",
        f"CWD       : {os.getcwd()}",
        f"argv_len  : {len(argv)}",
        f"argv_list : {argv!r}",
        f"cmd_line  : {roh_cmd}",
    ]
    if cli is not None:
        zeilen.append(f"cli_parsed: {cli!r}")
    if hinweis:
        zeilen.append(f"Hinweis   : {hinweis}")

    inhalt = "\n".join(zeilen) + "\n"
    with log_pfad.open("a", encoding="utf-8") as fh:
        fh.write(inhalt)

    return log_pfad


def _ist_scansnap_pfad(pfad_str: str) -> bool:
    raw = (pfad_str or "").strip().strip('"')
    if not raw:
        return False
    norm = raw.replace("/", "\\").lower()
    if norm.startswith("g:\\edok\\_scan"):
        return True
    p = Path(raw)
    return p.parent.as_posix().lower().endswith("edok") and p.name.lower().startswith("_scan")


def _ermittle_cache_log_pfad() -> Path:
    r"""Liefert %TEMP%\si_cache_update.log (mit Fallback auf das Verzeichnis von aktes.py)."""
    temp_dir = (os.environ.get("TEMP") or os.environ.get("TMP") or "").strip()
    if temp_dir:
        return Path(temp_dir) / "si_cache_update.log"
    return Path(__file__).resolve().parent / "si_cache_update.log"


def _logge_cache_fehler(meldung: str, details: str = "") -> Path:
    r"""Schreibt Cache-Fehler in %TEMP%\si_cache_update.log."""
    log_pfad = _ermittle_cache_log_pfad()
    log_pfad.parent.mkdir(parents=True, exist_ok=True)
    zeitstempel = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    zeilen = [
        "=" * 72,
        f"Zeitpunkt : {zeitstempel}",
        f"PID       : {os.getpid()}",
        f"Fehler    : {meldung}",
    ]
    if details:
        zeilen.append(f"Details   : {details}")
    inhalt = "\n".join(zeilen) + "\n"
    with log_pfad.open("a", encoding="utf-8") as fh:
        fh.write(inhalt)
    return log_pfad


def _fuehre_cli_cache_aktualisierung(force_off: bool | None) -> int:
    r"""
    Aktualisiert den Offlinespiegel ohne GUI-Fenster und beendet direkt.
    Liefert Exit-Code 0 bei Erfolg und 1 bei Fehlern (mit Logeintrag in %TEMP%).
    """
    try:
        siu = SiuManager()
        cfg, db_cfg = lade_akte_konfiguration(
            siu,
            force_offline=bool(force_off) if force_off is not None else None,
        )
        db_cfg.backend = "postgres"
        db_cfg.mdb_spiegel_aktiv = False
        db_cfg.akten_mdb_spiegel_aktiv = False
        service = AkteService(siu, cfg, db_cfg)
        bericht = service.offlinespiegel_aktualisieren() or {}

        fehler_liste = [str(x).strip() for x in (bericht.get("fehler") or []) if str(x).strip()]
        if not bool(bericht.get("pg_online")):
            msg = "PostgreSQL ist nicht erreichbar; Offlinespiegel konnte nicht aus der Datenbank aktualisiert werden."
            _logge_cache_fehler(msg, f"Netzpfad={cfg.effektives_netz_verzeichnis}, Host={getattr(db_cfg, 'pg_host', '')}")
            return 1

        if fehler_liste:
            msg = "Offlinespiegel mit Fehlern aktualisiert."
            _logge_cache_fehler(msg, " | ".join(fehler_liste))
            return 1

        return 0
    except Exception as exc:
        _logge_cache_fehler(f"Ausnahme bei --cache-aktualisieren: {type(exc).__name__}: {exc}")
        return 1


def parse_cli_args(argv: list[str]) -> dict[str, object]:
    res: dict[str, object] = {
        "neu": False,
        "az": "",
        "scan_datei": "",
        "eml_datei": "",
        "eml_posteingang": True,
        "eml_konflikt": "fragen",
        "offline": None,
        "test_scan": False,
        "cache_aktualisieren": False,
        "sizentrale": False,
        "sifenster": False,
        "notizen": False,
        "unbekannt": "",
    }
    i = 0
    while i < len(argv):
        arg = argv[i].strip()
        low = arg.lower()
        if low in ("--cache-aktualisieren", "--cache_aktualisieren", "-cache-aktualisieren", "/cache-aktualisieren"):
            res["cache_aktualisieren"] = True
        elif low in ("-sizentrale", "--sizentrale", "/sizentrale", "-zentrale", "--zentrale", "/zentrale"):
            res["sizentrale"] = True
        elif low in ("-sifenster", "--sifenster", "/sifenster", "-fensteruebersicht", "--fensteruebersicht", "/fensteruebersicht"):
            res["sifenster"] = True
        elif low in ("--notizen", "-notizen", "/notizen"):
            res["notizen"] = True
        elif low in ("-neu", "--neu", "/neu"):
            res["neu"] = True
        elif low in ("-offline", "--offline"):
            res["offline"] = True
        elif low in ("-online", "--online"):
            res["offline"] = False
        elif low in ("-testscan", "--testscan", "/testscan"):
            res["test_scan"] = True
        elif low in ("--eml", "-eml", "/eml") and i + 1 < len(argv):
            res["eml_datei"] = argv[i + 1].strip().strip('"')
            i += 1
        elif low.startswith("--eml="):
            res["eml_datei"] = arg.split("=", 1)[1].strip().strip('"')
        elif low in ("--kein-posteingang", "--no-posteingang"):
            res["eml_posteingang"] = False
        elif low in ("--konflikt", "-konflikt") and i + 1 < len(argv):
            res["eml_konflikt"] = argv[i + 1].strip().lower()
            i += 1
        elif low.startswith("--konflikt="):
            res["eml_konflikt"] = arg.split("=", 1)[1].strip().lower()
        elif low.startswith("-az") and len(arg) > 3:
            res["az"] = arg[3:].strip()
        elif low in ("-az", "--akte", "-akte", "--az") and i + 1 < len(argv):
            res["az"] = argv[i + 1].strip()
            i += 1
        elif low.startswith(("--akte=", "-az=")):
            res["az"] = arg.split("=", 1)[1].strip()
        elif Path(arg).exists() and Path(arg).is_file():
            if Path(arg).suffix.lower() == ".eml":
                res["eml_datei"] = arg
            else:
                res["scan_datei"] = arg
        elif arg:
            res["unbekannt"] = arg
        i += 1
    return res


class AkteCliScanMixin:
    """Mixin für Scan-/EML-Übergabe, CLI-Aktionen und Start externer SokoIur-Module."""

    def _starte_fristen_posteingang_cli(self, az: str, bezeichnung: str) -> None:
        now = datetime.now()
        eintrag = WiedervorlageEintrag(
            id=0,
            aktenzeichen=az,
            datum=now,
            datum_serial=datum_zu_wv_serial(now),
            text=(bezeichnung or "").strip(),
            typ="Posteingang",
            sterne=3,
        )
        saved = self._frist_speichern_und_aktualisieren(eintrag, is_new=True)
        if saved is not None:
            self.var_status.set(f"Posteingang #{saved.id} für Akte {az} gespeichert.")

    def _starte_fibu(self) -> None:
        kandidaten: list[Path] = []
        if getattr(sys, "frozen", False):
            kandidaten.append(Path(sys.executable).resolve().parent / "fibu.exe")
        here = Path(__file__).resolve().parent
        kandidaten.extend([
            here / "fibu.exe",
            self.cfg.pfad_prog / "fibu.exe",
            self.cfg.effektives_netz_verzeichnis / "fibu.exe",
        ])
        for exe_path in kandidaten:
            if exe_path.exists() and platform.system() == "Windows":
                subprocess.Popen([str(exe_path)], cwd=str(exe_path.parent))
                self.var_status.set("fibu.exe (SI FiBu) gestartet.")
                return

        py_script = here / "fibu.py"
        if py_script.exists():
            subprocess.Popen([sys.executable, str(py_script)], cwd=str(py_script.parent))
            self.var_status.set("fibu.py (SI FiBu) gestartet.")
            return

        messagebox.showinfo("SI FiBu", "fibu.exe / fibu.py nicht gefunden.", parent=self.root)

    def _starte_fibuea(self) -> None:
        kandidaten: list[Path] = []
        if getattr(sys, "frozen", False):
            kandidaten.append(Path(sys.executable).resolve().parent / "FibuEA.exe")
        kandidaten.extend([
            Path(__file__).resolve().parent / "FibuEA.exe",
            self.cfg.pfad_prog / "FibuEA.exe",
            self.cfg.effektives_netz_verzeichnis / "FibuEA.exe",
        ])
        for exe_path in kandidaten:
            if exe_path.exists() and platform.system() == "Windows":
                subprocess.Popen([str(exe_path)], cwd=str(exe_path.parent))
                self.var_status.set("FibuEA.exe gestartet.")
                return

        py_script = Path(__file__).resolve().parent / "FibuEA.py"
        if py_script.exists():
            subprocess.Popen([sys.executable, str(py_script)], cwd=str(py_script.parent))
            self.var_status.set("FibuEA.py gestartet.")
            return

        self._starte_modul("FibuEA.exe", [])

    def _starte_fristen_programm(self, args: list[str] | None = None) -> None:
        cli_args = list(args or [])
        kandidaten: list[Path] = []
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            kandidaten.extend([exe_dir / "Fristen.exe", exe_dir / "fristen.exe"])
        here = Path(__file__).resolve().parent
        kandidaten.extend([
            here / "Fristen.exe",
            here / "fristen.exe",
            self.cfg.pfad_prog / "Fristen.exe",
            self.cfg.pfad_prog / "fristen.exe",
            self.cfg.effektives_netz_verzeichnis / "Fristen.exe",
            self.cfg.effektives_netz_verzeichnis / "fristen.exe",
        ])
        for exe_path in kandidaten:
            if exe_path.exists() and platform.system() == "Windows":
                subprocess.Popen([str(exe_path), *cli_args], cwd=str(exe_path.parent))
                self.var_status.set("Fristen.exe gestartet.")
                return

        py_script = here / "fristen.py"
        if py_script.exists():
            subprocess.Popen([sys.executable, str(py_script), *cli_args], cwd=str(py_script.parent))
            self.var_status.set("fristen.py gestartet.")
            return

        self._starte_modul("Fristen.exe", cli_args)

    def _starte_ncsisync(self, args: list[str] | None = None) -> None:
        cli_args = list(args or [])
        kandidaten: list[Path] = []
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            kandidaten.extend([exe_dir / "NcSiSync.exe", exe_dir / "ncsisync.exe"])
        here = Path(__file__).resolve().parent
        kandidaten.extend([
            here / "NcSiSync.exe",
            here / "ncsisync.exe",
            self.cfg.pfad_prog / "NcSiSync.exe",
            self.cfg.pfad_prog / "ncsisync.exe",
            self.cfg.effektives_netz_verzeichnis / "NcSiSync.exe",
            self.cfg.effektives_netz_verzeichnis / "ncsisync.exe",
        ])
        for exe_path in kandidaten:
            if exe_path.exists() and platform.system() == "Windows":
                subprocess.Popen([str(exe_path), *cli_args], cwd=str(exe_path.parent))
                self.var_status.set("NcSiSync.exe gestartet.")
                return

        py_script = here / "ncsisync.py"
        if py_script.exists():
            subprocess.Popen([sys.executable, str(py_script), *cli_args], cwd=str(py_script.parent))
            self.var_status.set("ncsisync.py gestartet.")
            return

        self._starte_modul("NcSiSync.exe", cli_args)

    def _waehle_nummer_ueber_zentrale(self, telefonnummer: str) -> None:
        nr = (telefonnummer or "").strip()
        if not nr:
            return
        nr_clean = re.sub(r"[^\d+]", "", nr) or nr
        tel_uri = f"tel:{nr_clean}"
        try:
            if platform.system() == "Windows":
                os.startfile(tel_uri)  # type: ignore[attr-defined]
            else:
                webbrowser.open(tel_uri)
            self.var_status.set(f"Telefonwahl ({tel_uri}) ausgelöst.")
        except OSError as exc:
            self.var_status.set(f"Telefonwahl ({tel_uri}) fehlgeschlagen: {exc}")

    def _starte_akte_in_neuem_fenster(self, az: str) -> None:
        az_clean = (az or "").strip()
        if not az_clean:
            return
        args = ["-az", az_clean]
        if getattr(sys, "frozen", False):
            exe_path = Path(sys.executable).resolve()
            if exe_path.exists() and platform.system() == "Windows":
                subprocess.Popen([str(exe_path), *args], cwd=str(exe_path.parent))
                return
        prog_exe = self.cfg.pfad_prog / "aktes.exe"
        if prog_exe.exists() and platform.system() == "Windows":
            subprocess.Popen([str(prog_exe), *args], cwd=str(prog_exe.parent))
            return
        script_path = Path(__file__).resolve()
        subprocess.Popen([sys.executable, str(script_path), *args], cwd=str(script_path.parent))

    def _ist_dieses_fenster_fokussiert(self) -> bool:
        if platform.system() != "Windows":
            return True
        try:
            hwnd_aktiv = ctypes.windll.user32.GetForegroundWindow()
            hwnd_self = int(self.root.winfo_id())
            hwnd_top = ctypes.windll.user32.GetAncestor(hwnd_self, 2)
            return bool(hwnd_aktiv and hwnd_aktiv in (hwnd_self, hwnd_top))
        except Exception:
            return True

    def _andere_aktes_instanz_aktiv(self) -> bool:
        if platform.system() != "Windows":
            return False
        try:
            out = subprocess.check_output(
                ["tasklist", "/FI", "IMAGENAME eq aktes.exe", "/FO", "CSV", "/NH"],
                text=True,
                errors="ignore",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
            pids = []
            for line in out.splitlines():
                parts = [p.strip('"') for p in line.split('","')]
                if len(parts) >= 2 and parts[0].lower() == "aktes.exe" and parts[1].isdigit():
                    pids.append(int(parts[1]))
            return any(pid != os.getpid() for pid in pids)
        except Exception:
            return False

    def _scan_an_fokussiertes_fenster_weiterleiten(self, scan_pfad: Path) -> bool:
        if not self._andere_aktes_instanz_aktiv():
            return False
        try:
            cp = read_ini_safe(self.siu.lokal_siu_path)
            if not cp.has_section("ScanÜbergabe"):
                cp.add_section("ScanÜbergabe")
            cp.set("ScanÜbergabe", "Datei", str(scan_pfad))
            cp.set("ScanÜbergabe", "Zeit", str(time.time()))
            cp.set("ScanÜbergabe", "SenderPid", str(os.getpid()))
            write_ini_cp1252(self.siu.lokal_siu_path, cp)
            return True
        except Exception:
            return False

    def _eml_an_andere_instanz_weiterleiten(
        self,
        eml_pfad: Path,
        az: str = "",
        posteingang: bool = True,
    ) -> bool:
        if not self._andere_aktes_instanz_aktiv():
            return False
        try:
            cp = read_ini_safe(self.siu.lokal_siu_path)
            if not cp.has_section("EmlÜbergabe"):
                cp.add_section("EmlÜbergabe")
            cp.set("EmlÜbergabe", "Datei", str(eml_pfad))
            cp.set("EmlÜbergabe", "Az", (az or "").strip())
            cp.set("EmlÜbergabe", "Posteingang", "1" if posteingang else "0")
            cp.set("EmlÜbergabe", "Zeit", str(time.time()))
            cp.set("EmlÜbergabe", "SenderPid", str(os.getpid()))
            write_ini_cp1252(self.siu.lokal_siu_path, cp)
            return True
        except Exception:
            return False

    def _fenster_in_vordergrund_holen(self) -> None:
        try:
            if self.root.state() == "iconic":
                self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
            if platform.system() == "Windows":
                hwnd_self = int(self.root.winfo_id())
                hwnd_top = ctypes.windll.user32.GetAncestor(hwnd_self, 2) or hwnd_self
                ctypes.windll.user32.ShowWindow(hwnd_top, 9)
                ctypes.windll.user32.SetForegroundWindow(hwnd_top)
        except Exception:
            pass

    def _pruefe_externe_scan_uebergabe(self) -> None:
        try:
            cp = read_ini_safe(self.siu.lokal_siu_path)
            raw_datei = get_ini_ci(cp, "ScanÜbergabe", "Datei", "").strip().strip('"')
            if raw_datei:
                sender_pid = get_ini_ci(cp, "ScanÜbergabe", "SenderPid", "").strip()
                if sender_pid != str(os.getpid()):
                    cp.set("ScanÜbergabe", "Datei", "")
                    cp.set("ScanÜbergabe", "SenderPid", "")
                    write_ini_cp1252(self.siu.lokal_siu_path, cp)
                    sf = Path(raw_datei)
                    if sf.exists() and sf.is_file():
                        self._fenster_in_vordergrund_holen()
                        self._scan_datei_verarbeiten(sf, von_extern=True)

            raw_eml = get_ini_ci(cp, "EmlÜbergabe", "Datei", "").strip().strip('"')
            if raw_eml:
                sender_pid = get_ini_ci(cp, "EmlÜbergabe", "SenderPid", "").strip()
                if sender_pid != str(os.getpid()):
                    az_ext = get_ini_ci(cp, "EmlÜbergabe", "Az", "").strip()
                    post_ext = get_ini_ci(cp, "EmlÜbergabe", "Posteingang", "1").strip() != "0"
                    cp.set("EmlÜbergabe", "Datei", "")
                    cp.set("EmlÜbergabe", "Az", "")
                    cp.set("EmlÜbergabe", "SenderPid", "")
                    write_ini_cp1252(self.siu.lokal_siu_path, cp)
                    ef = Path(raw_eml)
                    if ef.exists() and ef.is_file():
                        self._fenster_in_vordergrund_holen()
                        self._eml_datei_verarbeiten(ef, az_vorgabe=az_ext, posteingang=post_ext, von_extern=True)
        except Exception:
            pass
        finally:
            if self.root.winfo_exists():
                self.root.after(300, self._pruefe_externe_scan_uebergabe)

    def _frage_scan_aktion(self, titel: str, datei_vorschlag: str, akte_info: str) -> bool | None:
        dlg = tk.Toplevel(self.root)
        dlg.title(titel)
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        dlg.withdraw()

        ergebnis: dict[str, bool | None] = {"kopieren": None}

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)

        ttk.Label(
            frm,
            text=datei_vorschlag,
            font=(self.cfg.schriftart, self.cfg.schriftgroesse, "bold"),
            wraplength=460,
            justify=tk.LEFT,
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        ttk.Label(
            frm,
            text=f"nach Akte {akte_info}\nkopieren oder verschieben?",
            wraplength=460,
            justify=tk.LEFT,
        ).grid(row=1, column=0, sticky="w", pady=(0, 14))

        def waehle(val: bool | None) -> None:
            ergebnis["kopieren"] = val
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, sticky="ew")
        ttk.Button(btns, text="Ja (Kopieren)", command=lambda: waehle(True)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Nein (Verschieben)", command=lambda: waehle(False)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Abbrechen", command=lambda: waehle(None)).pack(side=tk.RIGHT)

        dlg.bind("<Escape>", lambda _e: waehle(None))
        dlg.protocol("WM_DELETE_WINDOW", lambda: waehle(None))

        self.root.update_idletasks()
        dlg.update_idletasks()
        req_w = max(490, int(dlg.winfo_reqwidth()) + 16)
        req_h = max(165, int(dlg.winfo_reqheight()) + 12)
        self._positioniere_im_hauptfenster(dlg, req_w, req_h)
        dlg.deiconify()
        dlg.lift()
        self.root.wait_window(dlg)
        return ergebnis["kopieren"]

    def _frage_eml_konflikt(self, parsed: GeparsteEml, konflikte: list[dict[str, Any]]) -> str:
        """Zeigt Konfliktdetails an und liefert 'umbenennen', 'ersetzen', 'ueberspringen' oder 'abbrechen'."""
        dlg = tk.Toplevel(self.root)
        dlg.title("E-Mail-Konflikt / Duplikat erkannt")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(True, True)
        self._positioniere_im_hauptfenster(dlg, 620, 340)

        wahl: dict[str, str] = {"aktion": "abbrechen"}
        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        ttk.Label(
            frm,
            text=f"E-Mail „{parsed.betreff or parsed.quell_pfad.name}“ wurde bereits erfasst.",
            font=(self.cfg.schriftart, self.cfg.schriftgroesse, "bold"),
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        lines = [
            f"Message-ID : {parsed.message_id or '(keine)'}",
            f"SHA-256    : {parsed.sha256}",
            f"Absender   : {parsed.absender or '(unbekannt)'}",
            "",
            "Vorhandene Treffer:",
        ]
        for k in konflikte[:10]:
            lines.append(
                f"  - Akte {k.get('az', '?')} | {k.get('konflikt_grund', '?')} | "
                f"am {k.get('importiert_am', '?')} | {k.get('betreff', '')}"
            )

        txt = tk.Text(frm, height=10, wrap="word", font=("Consolas", 9))
        txt.insert("1.0", "\n".join(lines))
        txt.configure(state="disabled")
        txt.grid(row=1, column=0, sticky="nsew", pady=(0, 12))

        def set_act(act: str) -> None:
            wahl["aktion"] = act
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, sticky="ew")
        ttk.Button(btns, text="Zusätzlich übernehmen (umbenennen)", command=lambda: set_act("umbenennen")).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Ersetzen", command=lambda: set_act("ersetzen")).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Überspringen", command=lambda: set_act("ueberspringen")).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Abbrechen", command=lambda: set_act("abbrechen")).pack(side=tk.RIGHT)

        dlg.bind("<Escape>", lambda _e: set_act("abbrechen"))
        dlg.protocol("WM_DELETE_WINDOW", lambda: set_act("abbrechen"))
        self.root.wait_window(dlg)
        return wahl["aktion"]

    def _eml_datei_verarbeiten(
        self,
        eml_pfad: Path,
        az_vorgabe: str = "",
        posteingang: bool = True,
        von_extern: bool = False,
    ) -> None:
        if not von_extern and self._eml_an_andere_instanz_weiterleiten(eml_pfad, az=az_vorgabe, posteingang=posteingang):
            try:
                self.root.withdraw()
            except Exception:
                pass
            self.root.after(80, self.root.destroy)
            return

        if von_extern:
            self._fenster_in_vordergrund_holen()

        try:
            parsed, konflikte = self.service.eml_konflikt_pruefen(eml_pfad)
        except Exception as exc:
            messagebox.showerror("E-Mail-Import fehlgeschlagen", str(exc), parent=self.root)
            return

        ziel_az = (az_vorgabe or parsed.erkanntes_az).strip()
        if not ziel_az and von_extern and self.aktuelle_akte is not None:
            ziel_az = self.aktuelle_akte.az.strip()

        if not ziel_az:
            vorschlag = self.aktuelle_akte.az.strip() if self.aktuelle_akte else ""
            eingabe = self._frage_text(
                "E-Mail Akte zuordnen",
                f"Ziel-Aktenzeichen für E-Mail '{parsed.betreff or eml_pfad.name}':",
                initial=vorschlag,
            )
            if not eingabe:
                return
            ziel_az = eingabe.strip()

        if self.aktuelle_akte is None or self.aktuelle_akte.az != ziel_az:
            self.akte_laden_und_anzeigen(ziel_az)
        if self.aktuelle_akte is None:
            return

        if self.aktuelle_akte.ist_abgelegt:
            messagebox.showwarning(
                "Akte ist abgelegt",
                f"Die Akte {self.aktuelle_akte.az} ist abgelegt (Ablage-Nr.: {self.aktuelle_akte.ablage_nummer}).",
                parent=self.root,
            )
            return

        konflikt_aktion = str(self.cli.get("eml_konflikt") or "fragen").strip().lower()
        if konflikte:
            if konflikt_aktion == "fragen":
                konflikt_aktion = self._frage_eml_konflikt(parsed, konflikte)
                if konflikt_aktion == "abbrechen":
                    return

        try:
            ergebnis = self.service.eml_in_akte_uebernehmen(
                eml_pfad=eml_pfad,
                ziel_az=self.aktuelle_akte.az,
                konflikt_aktion=konflikt_aktion,
                posteingang_anlegen=posteingang,
            )
            if ergebnis.get("status") == "uebersprungen":
                self.var_status.set(f"E-Mail-Duplikat übersprungen ({self.aktuelle_akte.az}).")
                return

            self.aktueller_knoten = "Dokumente"
            if self.tree_akte.exists("Dokumente"):
                self.tree_akte.selection_set("Dokumente")
            self._ansicht_aktualisieren()
            anz_dateien = len(ergebnis.get("dateien") or [])
            pe_txt = f", Posteingang #{ergebnis['posteingang_id']}" if ergebnis.get("posteingang_id") else ""
            self.var_status.set(
                f"E-Mail ({anz_dateien} Datei(en)) nach {self.aktuelle_akte.az} übernommen{pe_txt}."
            )
        except Exception as exc:
            messagebox.showerror("Fehler bei E-Mail-Übernahme", str(exc), parent=self.root)

    def _scan_datei_verarbeiten(self, scan_pfad: Path, von_extern: bool = False) -> None:
        try:
            _logge_scan_aufruf(
                sys.argv[1:],
                cli=self.cli,
                hinweis=(
                    f"_scan_datei_verarbeiten: pfad={str(scan_pfad)!r}, "
                    f"exists={scan_pfad.exists()}, von_extern={von_extern}, "
                    f"aktuelle_akte={(self.aktuelle_akte.az if self.aktuelle_akte else None)!r}"
                ),
            )
        except Exception:
            pass

        if not von_extern and self._scan_an_fokussiertes_fenster_weiterleiten(scan_pfad):
            try:
                self.root.withdraw()
            except Exception:
                pass
            self.root.after(80, self.root.destroy)
            return

        if von_extern:
            self._fenster_in_vordergrund_holen()

        if self.aktuelle_akte is None:
            az = self._frage_text("Scan zuordnen", f"Ziel-Aktenzeichen für '{scan_pfad.name}':")
            if not az:
                if not von_extern and not str(self.cli.get("az") or "").strip():
                    self.root.after(50, self.root.destroy)
                return
            self.akte_laden_und_anzeigen(az)
        if self.aktuelle_akte is None:
            if not von_extern and not str(self.cli.get("az") or "").strip():
                self.root.after(50, self.root.destroy)
            return

        try:
            if self.root.state() == "withdrawn":
                self.root.deiconify()
        except Exception:
            pass

        if self.aktuelle_akte.ist_abgelegt:
            messagebox.showwarning("Akte ist abgelegt", f"Die Akte {self.aktuelle_akte.az} ist abgelegt (Ablage-Nr.: {self.aktuelle_akte.ablage_nummer}).", parent=self.root)
            return

        ziel_vorschlag = self.service.bereinige_scan_dateiname(scan_pfad.name)
        auswahl = self._frage_scan_aktion(
            f"Scan nach {self.aktuelle_akte.az}",
            ziel_vorschlag,
            f"{self.aktuelle_akte.az} ({self.aktuelle_akte.rubrum})",
        )
        if auswahl is None:
            return

        verschieben = not bool(auswahl)
        try:
            ziel = self.service.scan_datei_uebernehmen(scan_pfad, self.aktuelle_akte.az, verschieben=verschieben, markiere_geloescht_bei_kopie=False)
            if not verschieben and scan_pfad.exists():
                if messagebox.askyesno(
                    "Datei löschen?",
                    f"{self.aktuelle_akte.az} {self.aktuelle_akte.rubrum}\n"
                    f"Datei wurde nach {ziel} kopiert.\n\n"
                    f"Soll die Ursprungsdatei nun als .geloescht markiert werden?",
                    parent=self.root,
                ):
                    geloescht_ziel = scan_pfad.with_name(f"{scan_pfad.name}.geloescht")
                    if not geloescht_ziel.exists():
                        scan_pfad.rename(geloescht_ziel)

            self.aktueller_knoten = "Dokumente"
            if self.tree_akte.exists("Dokumente"):
                self.tree_akte.selection_set("Dokumente")
            self._ansicht_aktualisieren()
            self.var_status.set(f"Scan übernommen nach: {ziel}")
        except Exception as exc:
            messagebox.showerror("Fehler beim Kopieren/Verschieben!", str(exc), parent=self.root)

    def _ist_sirvg_aktiv(self) -> bool:
        proc = getattr(self, "_aktive_rvg_proc", None)
        if proc is not None:
            if proc.poll() is None:
                return True
            self._aktive_rvg_proc = None
            self._aktive_rvg_pid = None
        return False

    def _ueberwache_sirvg_fokus_rueckgabe(self) -> None:
        if self._ist_sirvg_aktiv():
            self._sirvg_blockiert_aktiv = True
            az_txt = self.aktuelle_akte.az if self.aktuelle_akte else ""
            hinweis = f"SI RVG geöffnet{f' ({az_txt})' if az_txt else ''} – bitte erst SI RVG schließen."
            if self.var_status.get() != hinweis:
                self.var_status.set(hinweis)
            if self.root.winfo_exists():
                self.root.after(400, self._ueberwache_sirvg_fokus_rueckgabe)
            return

        if getattr(self, "_sirvg_blockiert_aktiv", False):
            self._sirvg_blockiert_aktiv = False
            self._aktive_rvg_pid = None
            self._aktive_rvg_proc = None
            try:
                self._fenster_in_vordergrund_holen()
            except Exception:
                pass
            self._aktualisiere_status(force_check=True)
            self.var_status.set("SI RVG geschlossen – Fokus zurück an Akte.")

    def _rechnung_erstellen(self, beteiligter: BeteiligterEintrag | None = None) -> None:
        if self.aktuelle_akte is None:
            messagebox.showinfo("Keine Akte geöffnet", "Bitte öffnen Sie zuerst eine Akte.", parent=self.root)
            return
        if self.aktuelle_akte.ist_abgelegt:
            messagebox.showwarning(
                "Akte ist abgelegt",
                f"Die Akte {self.aktuelle_akte.az} ist abgelegt (Abl.-Nr.: {self.aktuelle_akte.ablage_nummer}).",
                parent=self.root,
            )
            return

        if self._ist_sirvg_aktiv():
            messagebox.showinfo(
                "SI RVG bereits geöffnet",
                f"SI RVG ist für die Bearbeitung bereits geöffnet und blockiert diese Akte ({self.aktuelle_akte.az}).\n\n"
                "Bitte schließen Sie zuerst das geöffnete SI-RVG-Fenster, bevor Sie fortfahren.",
                parent=self.root,
            )
            return

        akt_bet = beteiligter or self._aktiver_beteiligter_aus_baum()
        if akt_bet is None or int(akt_bet.adresse_id or 0) <= 0:
            messagebox.showinfo(
                "Keine Adresse ausgewählt",
                "Bitte wählen Sie im Baum eine Adresse / einen Beteiligten aus, um eine Rechnung zu erstellen.",
                parent=self.root,
            )
            return

        def _sauber(val: Any) -> str:
            return str(val or "").replace(";", ",").replace('"', "").replace("*", "").strip()

        jahr, nr = split_aktenzeichen(self.aktuelle_akte.az)
        jahr_s = _sauber(jahr)
        nr_s = _sauber(nr)
        sb_s = _sauber(self.aktuelle_akte.sachbearbeiter)
        adr_id_s = str(int(akt_bet.adresse_id))
        rub_s = _sauber(self.aktuelle_akte.rubrum)

        param_str = f"R;{jahr_s};{nr_s};{sb_s};{adr_id_s};{rub_s}"

        py_dir = Path(__file__).resolve().parent
        rvg_py = py_dir / "rvg.py"
        rvg_exe = py_dir / "rvg.exe"
        proc: subprocess.Popen[Any] | None = None

        try:
            if not getattr(sys, "frozen", False):
                if rvg_py.exists():
                    proc = subprocess.Popen([sys.executable, str(rvg_py), param_str], cwd=str(py_dir))
                elif rvg_exe.exists() and platform.system() == "Windows":
                    proc = subprocess.Popen([str(rvg_exe), param_str], cwd=str(rvg_exe.parent))
            else:
                exe_dir = Path(sys.executable).resolve().parent
                frozen_rvg_exe = exe_dir / "rvg.exe"
                if frozen_rvg_exe.exists() and platform.system() == "Windows":
                    proc = subprocess.Popen([str(frozen_rvg_exe), param_str], cwd=str(frozen_rvg_exe.parent))
                elif rvg_py.exists():
                    proc = subprocess.Popen([sys.executable, str(rvg_py), param_str], cwd=str(py_dir))
        except Exception as exc:
            messagebox.showerror(
                "Fehler beim Starten von SI RVG",
                f"SI RVG konnte nicht gestartet werden:\n{exc}",
                parent=self.root,
            )
            return

        if proc is not None:
            self._aktive_rvg_proc = proc
            self._aktive_rvg_pid = int(proc.pid)
            self._sirvg_blockiert_aktiv = True
            self.var_status.set(f"SI RVG geöffnet ({self.aktuelle_akte.az}) – bitte erst SI RVG schließen.")
            self.root.after(400, self._ueberwache_sirvg_fokus_rueckgabe)
            return

        messagebox.showerror(
            "SI RVG nicht gefunden",
            f"Weder rvg.py noch rvg.exe wurde gefunden unter:\n{py_dir}",
            parent=self.root,
        )

    def _starte_aktenbh(self, beteiligter: BeteiligterEintrag | None = None) -> None:
        kandidaten_exe: list[Path] = []
        if getattr(sys, "frozen", False):
            kandidaten_exe.append(Path(sys.executable).resolve().parent / "aktenbh.exe")
        kandidaten_exe.extend([
            Path(__file__).resolve().parent / "aktenbh.exe",
            Path(r"C:\Program Files\si_akte\aktenbh.exe"),
            self.cfg.pfad_prog / "aktenbh.exe",
        ])

        if self.aktuelle_akte is None:
            for exe_p in kandidaten_exe:
                if exe_p.exists() and platform.system() == "Windows":
                    subprocess.Popen([str(exe_p)], cwd=str(exe_p.parent))
                    self.var_status.set(f"{exe_p.name} gestartet.")
                    return
            py_p = Path(__file__).resolve().parent / "aktenbh.py"
            if py_p.exists():
                subprocess.Popen([sys.executable, str(py_p)], cwd=str(py_p.parent))
                self.var_status.set("aktenbh.py gestartet.")
                return
            messagebox.showinfo("Aktenbuchhaltung", "aktenbh.exe / aktenbh.py nicht gefunden.", parent=self.root)
            return

        jahr, nr = split_aktenzeichen(self.aktuelle_akte.az)
        sb_sauber = (self.aktuelle_akte.sachbearbeiter or "").replace(";", ",").replace('"', "").replace("*", "").strip()
        rub_sauber = (self.aktuelle_akte.rubrum or "").replace(";", ",").replace('"', "").replace("*", "").strip()
        adr_id = str(beteiligter.adresse_id) if beteiligter else "0"
        param = f"R;{jahr};{nr};{sb_sauber};{adr_id};{rub_sauber}"

        for exe_p in kandidaten_exe:
            if exe_p.exists() and platform.system() == "Windows":
                subprocess.Popen([str(exe_p), param], cwd=str(exe_p.parent))
                self.var_status.set(f"aktenbh.exe gestartet: {param}")
                return

        py_p = Path(__file__).resolve().parent / "aktenbh.py"
        if py_p.exists():
            subprocess.Popen([sys.executable, str(py_p), param], cwd=str(py_p.parent))
            self.var_status.set(f"aktenbh.py gestartet: {param}")
            return

        msg_txt = f"Programm nicht gefunden:\n{kandidaten_exe[0]}\n\nParameter: {param}"
        messagebox.showinfo("Aktenbuchhaltung", msg_txt, parent=self.root)

    def _starte_express_dictate(self) -> None:
        if platform.system() != "Windows":
            messagebox.showinfo("Express Dictate", "Express Dictate wird nur unter Windows unterstützt.", parent=self.root)
            return

        base_dir = Path(r"C:\Program Files (x86)\NCH Software\Express")
        express_exe = base_dir / "express.exe"
        nchapi_exe = base_dir / "nchapi.exe"

        if not express_exe.exists() or not nchapi_exe.exists():
            messagebox.showerror("Fehler: STRG + D gedrückt", "Express Dictate konnte auf diesem Rechner nicht gefunden werden.\n\nSTRG+D funktioniert nur, wenn Express Dictate ordnungsgemäß installiert ist.", parent=self.root)
            return

        laeuft = False
        try:
            out = subprocess.check_output(["tasklist", "/FI", "IMAGENAME eq express.exe"], text=True, errors="ignore")
            laeuft = "express.exe" in out.lower()
        except Exception:
            laeuft = False

        if not laeuft:
            subprocess.Popen([str(express_exe)], cwd=str(base_dir))
            time.sleep(1.0)

        jetzt = datetime.now()
        if self.aktuelle_akte is not None:
            jahr, nr = split_aktenzeichen(self.aktuelle_akte.az)
            rubrum_clean = (self.aktuelle_akte.rubrum or "").replace('"', "").strip()
            dataset_a = f"{jahr}/{nr} {rubrum_clean} {jetzt.strftime('%d.%m.%y')} {jetzt.strftime('%H.%M.%S')}".strip()
            dict_name = f"{jahr} {nr} {jetzt.strftime('%m.%d')} {jetzt.strftime('%H.%M')}".strip()
        else:
            dataset_a = f"{jetzt.strftime('%d.%m.%y')} {jetzt.strftime('%H.%M.%S')}"
            dict_name = f"{jetzt.strftime('%m.%d')} {jetzt.strftime('%H.%M')}"

        for args in (
            [str(nchapi_exe), "express", "-winrestore"],
            [str(nchapi_exe), "express", "-dictcreate"],
            [str(nchapi_exe), "express", "-dictdataset", "A", dataset_a],
            [str(nchapi_exe), "express", "-dictnameset", dict_name],
        ):
            subprocess.run(args, cwd=str(base_dir), check=False)

        self.var_status.set(f"Express Dictate Diktat angelegt: {dict_name}")

    def _starte_rechner(self) -> None:
        if platform.system() == "Windows":
            if bring_calculator_to_foreground():
                self.var_status.set("Rechner in den Vordergrund geholt.")
                return
            subprocess.Popen(["calc.exe"])
            self.var_status.set("Rechner gestartet.")

    def _starte_zentrale(self) -> None:
        try:
            from sizentrale import oeffne_sizentrale_fenster

            app = oeffne_sizentrale_fenster(
                master=self.root,
                version=self.version,
                akte_oeffnen_cb=self.akte_laden_und_anzeigen,
            )
            if app is not None:
                self._sizentrale_app = app
            self.var_status.set("SiZentrale geöffnet.")
        except Exception as exc:
            messagebox.showerror(
                "SiZentrale – Fehler",
                f"SiZentrale konnte nicht geöffnet werden:\n{exc}",
                parent=self.root,
            )

    def _starte_fensteruebersicht(self) -> None:
        try:
            from si_fenster import oeffne_fensteruebersicht

            app = oeffne_fensteruebersicht(
                master=self.root,
                siu=self.siu,
            )
            if app is not None:
                self._sifenster_app = app
            self.var_status.set("Fensterübersicht geöffnet.")
        except Exception as exc:
            messagebox.showerror(
                "Fensterübersicht – Fehler",
                f"Fensterübersicht konnte nicht geöffnet werden:\n{exc}",
                parent=self.root,
            )

    def _starte_si_konfig(self) -> None:
        here = Path(__file__).resolve().parent

        # Wenn aktes als Python-Skript läuft, zuerst direkt si_konfig.py starten,
        # damit kein veraltetes/falsches EXE-Bundle (z. B. Program Files (x86)) geladen wird.
        if not getattr(sys, "frozen", False):
            for py_name in ("si_konfig.py", "si_Konfig.py"):
                py_script = here / py_name
                if py_script.exists():
                    subprocess.Popen([sys.executable, str(py_script)], cwd=str(py_script.parent))
                    self.var_status.set(f"{py_name} gestartet.")
                    return

        kandidaten: list[Path] = []
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            kandidaten.extend([exe_dir / "si_Konfig.exe", exe_dir / "si_konfig.exe"])
        kandidaten.extend([
            here / "si_Konfig.exe",
            here / "si_konfig.exe",
        ])
        prog_dir = getattr(self.cfg, "pfad_prog", None)
        if prog_dir and "program files (x86)\\sokoiur" not in str(prog_dir).lower():
            kandidaten.extend([Path(prog_dir) / "si_Konfig.exe", Path(prog_dir) / "si_konfig.exe"])
        netz_dir = getattr(self.cfg, "effektives_netz_verzeichnis", None)
        if netz_dir:
            kandidaten.extend([Path(netz_dir) / "si_Konfig.exe", Path(netz_dir) / "si_konfig.exe"])

        for exe_path in kandidaten:
            if exe_path.exists() and platform.system() == "Windows":
                if getattr(sys, "frozen", False) and not (exe_path.parent / "_internal" / "python314.dll").exists():
                    continue
                subprocess.Popen([str(exe_path)], cwd=str(exe_path.parent))
                self.var_status.set(f"{exe_path.name} gestartet.")
                return

        for py_name in ("si_konfig.py", "si_Konfig.py"):
            py_script = here / py_name
            if py_script.exists():
                subprocess.Popen([sys.executable, str(py_script)], cwd=str(py_script.parent))
                self.var_status.set(f"{py_name} gestartet.")
                return

        self._starte_modul("si_Konfig.exe", [])

    def _starte_neues_aktenfenster(self) -> None:
        args: list[str] = []
        if self.aktuelle_akte and (self.aktuelle_akte.az or "").strip():
            args = ["-az", self.aktuelle_akte.az.strip()]
        else:
            args = ["-neu"]

        if getattr(sys, "frozen", False):
            exe_path = Path(sys.executable).resolve()
            if exe_path.exists() and platform.system() == "Windows":
                subprocess.Popen([str(exe_path), *args], cwd=str(exe_path.parent))
                return

        prog_exe = self.cfg.pfad_prog / "aktes.exe"
        if prog_exe.exists() and platform.system() == "Windows":
            subprocess.Popen([str(prog_exe), *args], cwd=str(prog_exe.parent))
            return

        script_path = Path(__file__).resolve()
        subprocess.Popen([sys.executable, str(script_path), *args], cwd=str(script_path.parent))

    def _starte_modul(self, exe_name: str, args: list[str]) -> None:
        exe_path = self.cfg.pfad_prog / exe_name
        if exe_path.exists() and platform.system() == "Windows":
            subprocess.Popen([str(exe_path), *args])
        else:
            messagebox.showinfo("Programmstart", f"Programm nicht gefunden:\n{exe_path}", parent=self.root)