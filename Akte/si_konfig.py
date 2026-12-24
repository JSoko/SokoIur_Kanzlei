# -*- coding: utf-8 -*-
r"""
Zentrales Konfigurations- und Einrichtungsprogramm fuer SokoIur (si_konfig).
Buendelt die Pflege von Pfade- und Darstellungseinstellungen (lokal.siu),
Datenbank-Backend, PostgreSQL-Schema/Backup/Restore sowie
manuelle MDB-Migration/Sync-Hinweise (netz.siu), Thunderbird-Brücke und Nextcloud-/Sicherheits-/Moduloptionen
(NcAdressSync.siu) in einer einheitlichen Oberflaeche.
"""
import ctypes
import ctypes.wintypes
import os
import platform
import re
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import uuid
import webbrowser
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time
from decimal import Decimal
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable

# Gemeinsamen Kern (si_core) strikt als Paket ueber _PROJECT_ROOT laden
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
if str(_SI_CORE_DIR) in sys.path:
    sys.path.remove(str(_SI_CORE_DIR))
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from si_core import (
    AdressRepository,
    DbConfig,
    ProgramPasswordCrypto,
    SiuManager,
    WinCredentialStore,
    find_pg_tool,
    format_bytes,
    get_bundled_resource as _si_get_bundled_resource,
    get_ini_ci,
    get_int_flexible,
    get_special_folder_26,
    parse_cx_serial_datum,
    pg_repariere_adressen_schema,
    pg_repariere_aktenkonto_schema,
    pg_repariere_wiedervorlagen_schema,
    read_ini_safe,
    write_ini_cp1252,
)
from si_core.akten_repo import (
    AKTEN_LOG_AUFBEWAHRUNG_TAGE,
    bereinige_und_lese_fehlerlog,
    ermittle_akten_spiegel_log_pfad,
)
try:
    from mdb_migration_sync import oeffne_mdb_migration_dialog
except ImportError:
    from Akte.mdb_migration_sync import oeffne_mdb_migration_dialog

from si_core.siu_io import (
    DpapiSecretStore,
    bring_window_to_foreground,
    ist_ersteinrichtung_erforderlich,
    lese_arbeitsplatz_netz_spiegel_aus_lokal_ini,
    lese_spiegel_konfig_aus_ini,
    normalisiere_arbeitsplatz_liste,
    parse_ffs_batch,
    resolve_pg_password,
    schreibe_arbeitsplatz_netz_spiegel_in_lokal_ini,
    schreibe_spiegel_konfig_in_ini,
    speichere_oder_erstelle_ffs_batch,
    starte_freefilesync_spiegelung,
)

try:
    from tb_konfig_helper import (
        entferne_thunderbird_bridge,
        installiere_thunderbird_bridge,
        pruefe_thunderbird_bridge_status,
    )
except ImportError:
    def pruefe_thunderbird_bridge_status(_prog_dir=None):
        return {
            "bridge_dir": str(Path(r"C:\Program Files\si_akte\thunderbird_bridge")),
            "host_exe": "",
            "host_exe_ok": False,
            "host_json": "",
            "host_json_ok": False,
            "xpi_file": "",
            "xpi_ok": False,
            "reg_scope": "",
            "reg_pfad": "",
            "reg_ok": False,
        }
    def installiere_thunderbird_bridge(*_a, **_kw):
        raise RuntimeError("tb_konfig_helper ist nicht verfügbar.")
    def entferne_thunderbird_bridge(*_a, **_kw):
        return None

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

try:
    from version import __version__ as APP_VERSION
except ImportError:
    APP_VERSION = "1.000001"

@dataclass
class SpiegelKonflikt:
    paar: str
    seite: str
    tabelle: str
    pk_col: str
    pk_val: Any
    schluessel: str
    spalte: str
    mdb_typ: str
    wert: Any
    grund: str
    reparierbar: bool = True

class _FlowButtonBar(tk.Frame):
    """Button-Leiste, die bei zu schmalem Fenster automatisch in die nächste Zeile umbricht."""

    def __init__(self, parent: tk.Misc, gap_x: int = 6, gap_y: int = 4, **kwargs):
        super().__init__(parent, **kwargs)
        self._gap_x = gap_x
        self._gap_y = gap_y
        self._widgets: list[tk.Widget] = []
        self._last_width: int = -1
        self.bind("<Configure>", self._on_configure)

    def add_widget(self, widget: tk.Widget) -> tk.Widget:
        self._widgets.append(widget)
        self._layout(force=True)
        return widget

    def _on_configure(self, event: tk.Event) -> None:
        if event.widget is self and int(event.width) != self._last_width:
            self._layout(force=False)

    def _layout(self, force: bool = False) -> None:
        if not self._widgets:
            return
        self.update_idletasks()
        avail_w = int(self.winfo_width())
        if avail_w <= 1:
            avail_w = int(self.winfo_reqwidth())
        if not force and avail_w == self._last_width:
            return
        self._last_width = avail_w

        x = 0
        y = 0
        row_h = 0

        for w in self._widgets:
            ww = int(w.winfo_reqwidth())
            wh = int(w.winfo_reqheight())
            if x > 0 and (x + ww) > avail_w:
                x = 0
                y += row_h + self._gap_y
                row_h = 0
            w.place(x=x, y=y, width=ww, height=wh)
            x += ww + self._gap_x
            if wh > row_h:
                row_h = wh

        total_h = max(row_h, y + row_h)
        if int(self.cget("height") or 0) != total_h:
            self.configure(height=total_h)

class _SingleInstanceKonfigGuard:
    """Stellt sicher, dass si_konfig nur einmal läuft, und holt ein bestehendes Fenster nach vorn."""

    MUTEX_NAME = "Local\\SokoIur_SiKonfig_SingleInstance_Mutex"
    WINDOW_TITLE_PREFIX = "SokoIur Konfiguration (si_konfig)"

    def __init__(self) -> None:
        self._mutex_handle: Any = None
        self.already_running: bool = False

    def acquire_or_focus_existing(self) -> bool:
        if platform.system() != "Windows":
            return True
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.wintypes.BOOL, ctypes.wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = ctypes.wintypes.HANDLE
            kernel32.GetLastError.argtypes = []
            kernel32.GetLastError.restype = ctypes.wintypes.DWORD

            handle = kernel32.CreateMutexW(None, True, self.MUTEX_NAME)
            err_code = int(kernel32.GetLastError())
            self._mutex_handle = handle

            if handle and err_code == 183:
                self.already_running = True
                self.bring_existing_to_front()
                self.release()
                return False
            return True
        except Exception:
            return True

    def bring_existing_to_front(self) -> bool:
        if platform.system() != "Windows":
            return False
        try:
            user32 = ctypes.windll.user32
            found_hwnd = 0

            @ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
            def _enum_cb(hwnd, _lparam):
                nonlocal found_hwnd
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value or ""
                if title.startswith(self.WINDOW_TITLE_PREFIX):
                    found_hwnd = int(hwnd)
                    return False
                return True

            user32.EnumWindows(_enum_cb, 0)
            if found_hwnd:
                return bring_window_to_foreground(found_hwnd)
            return False
        except Exception:
            return False

    def release(self) -> None:
        if platform.system() != "Windows" or not self._mutex_handle:
            return
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.ReleaseMutex(self._mutex_handle)
            kernel32.CloseHandle(self._mutex_handle)
        except Exception:
            pass
        finally:
            self._mutex_handle = None

class _ScrollableTab(ttk.Frame):
    """Eigenständiger vertikaler (und bei Bedarf horizontaler) Scrollbereich für einen Notebook-Tab."""

    def __init__(self, parent: tk.Misc, padding: int = 12):
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        self.v_scroll = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self.canvas.yview)
        self.h_scroll = ttk.Scrollbar(self, orient=tk.HORIZONTAL, command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.v_scroll.set, xscrollcommand=self.h_scroll.set)

        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.v_scroll.grid(row=0, column=1, sticky="ns")
        self.h_scroll.grid(row=1, column=0, sticky="ew")

        self.inner = ttk.Frame(self.canvas, padding=padding)
        self.inner.columnconfigure(1, weight=1)
        self._win_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")

        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)

        for w in (self, self.canvas, self.inner):
            w.bind("<Enter>", self._bind_wheel, add="+")
            w.bind("<Leave>", self._unbind_wheel, add="+")

    def _on_inner_configure(self, _event: tk.Event) -> None:
        bbox = self.canvas.bbox("all")
        if bbox:
            self.canvas.configure(scrollregion=bbox)
        self._update_scrollbars()

    def _on_canvas_configure(self, event: tk.Event) -> None:
        req_w = int(self.inner.winfo_reqwidth())
        target_w = max(int(event.width), req_w)
        self.canvas.itemconfigure(self._win_id, width=target_w)
        self._update_scrollbars()

    def _update_scrollbars(self) -> None:
        self.update_idletasks()
        c_w = int(self.canvas.winfo_width())
        c_h = int(self.canvas.winfo_height())
        i_w = int(self.inner.winfo_reqwidth())
        i_h = int(self.inner.winfo_reqheight())

        if c_h > 1 and i_h > c_h:
            self.v_scroll.grid()
        else:
            self.v_scroll.grid_remove()
            self.canvas.yview_moveto(0.0)

        if c_w > 1 and i_w > c_w:
            self.h_scroll.grid()
        else:
            self.h_scroll.grid_remove()
            self.canvas.xview_moveto(0.0)

    def _on_wheel(self, event: tk.Event) -> str | None:
        if not self.v_scroll.winfo_ismapped():
            return None
        if getattr(event, "num", None) == 4:
            self.canvas.yview_scroll(-3, "units")
            return "break"
        if getattr(event, "num", None) == 5:
            self.canvas.yview_scroll(3, "units")
            return "break"
        delta = int(getattr(event, "delta", 0) or 0)
        if delta != 0:
            steps = int(-delta / 120) or (-1 if delta > 0 else 1)
            self.canvas.yview_scroll(steps * 2, "units")
            return "break"
        return None

    def _bind_wheel(self, _event: tk.Event) -> None:
        self.canvas.bind_all("<MouseWheel>", self._on_wheel, add="+")
        self.canvas.bind_all("<Button-4>", self._on_wheel, add="+")
        self.canvas.bind_all("<Button-5>", self._on_wheel, add="+")

    def _unbind_wheel(self, _event: tk.Event) -> None:
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

def get_bundled_resource(relative_path: str) -> Path | None:
    return _si_get_bundled_resource(relative_path, extra_dirs=[Path(__file__).resolve().parent])

def _odbc_connect_mdb(mdb_path: Path):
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

from si_core import (
    OfflinePgJournal,
    baue_offline_pg_db_config,
    lade_offline_pg_konfig,
    spiegle_postgres_nach_offline_pg,
    speichere_offline_pg_konfig,
)

class SokoIurSiKonfigApp:
    HELP_REL_PATH = "html/SokoIur_Akte_Hilfe.html"
    HELP_FILENAME = "SokoIur_Akte_Hilfe.html"
    CHANGELOG_REL_PATH = "html/changelog.html"
    CHANGELOG_FILENAME = "changelog.html"
    ICON_FILENAME = "si_konfig.ico"
    CRED_TARGET_PREFIX = "SokoIur_NcAdressSync"

    def __init__(self, root: tk.Tk, version: str = APP_VERSION):
        self.root = root
        self.version = version.lstrip("Vv")
        self._db_refresh_inflight = False

        appdata_root = get_special_folder_26()
        self.pfad_ressourcen: Path = appdata_root / "si_konfig"

        self.siu = SiuManager()
        self.lokal_siu_path: Path = self.siu.lokal_siu_path
        self.sync_siu_path: Path = self.siu.pfad_lokal / "NcAdressSync.siu"

        self.konfig_pw_aktiv: bool = False
        self.konfig_pw_salt: str = ""
        self.konfig_pw_hash: str = ""
        self._konfig_pw_geprueft: bool = False

        self._init_vars()
        self._daten_laden_schnell()
        self._fenster_aufbauen()
        self._fenster_sichtbar_machen()

        self.root.after(20, self._ressourcen_und_startup_checks)

    def _zentriere_toplevel_ueber_hauptfenster(self, dlg: tk.Toplevel, width: int, height: int) -> None:
        try:
            self.root.update_idletasks()
            rx = int(self.root.winfo_rootx())
            ry = int(self.root.winfo_rooty())
            rw = max(200, int(self.root.winfo_width()))
            rh = max(150, int(self.root.winfo_height()))

            px = rx + (rw - width) // 2
            py = ry + (rh - height) // 2

            sw = int(self.root.winfo_screenwidth())
            sh = int(self.root.winfo_screenheight())
            px = max(0, min(px, max(0, sw - width)))
            py = max(0, min(py, max(0, sh - height)))

            dlg.geometry(f"{width}x{height}+{px}+{py}")
        except Exception:
            dlg.geometry(f"{width}x{height}")

    def _fenster_sichtbar_machen(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass

    def _ressourcen_und_startup_checks(self) -> None:
        threading.Thread(target=self.ressourcen_bereitstellen, daemon=True).start()
        if ist_ersteinrichtung_erforderlich(self.lokal_siu_path):
            self._fenster_sichtbar_machen()
            if not self._erststart_assistent_ausfuehren():
                self.root.destroy()
                return
        elif self.konfig_pw_aktiv and not self._konfig_pw_geprueft:
            if not self._konfig_passwort_abfragen():
                self.root.destroy()
                return
        self.root.after(40, self._aktualisiere_nc_app_pw_status_async)
        self.root.after(80, self._aktualisiere_datenbank_uebersicht)
        self.root.after(140, lambda: self._rueckspiegelung_wenn_beides_online(interaktiv=True))

    def _erststart_assistent_ausfuehren(self) -> bool:
        wahl = self._dialog_erststart_modus_und_pfade()
        if wahl is None:
            return False

        modus = wahl["modus"]
        netz_eingabe = Path(wahl["netz_pfad"].strip())
        netz_dir = netz_eingabe.parent if netz_eingabe.name.lower() == "netz.siu" else netz_eingabe
        netz_siu_file = netz_dir / "netz.siu"

        if modus == "arbeitsplatz":
            cache_dir = Path(wahl["cache_pfad"].strip() or str(self.siu.pfad_lokal / "Offline"))
            prog_dir_str = self.var_pfad_prog.get().strip() or str(Path(__file__).resolve().parent)

            try:
                self.siu.pfad_lokal.mkdir(parents=True, exist_ok=True)
                cache_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                messagebox.showwarning("Verzeichnis-Hinweis", f"Lokaler Cache-Ordner konnte nicht erstellt werden:\n{exc}")

            lokal_cp = read_ini_safe(self.lokal_siu_path)
            if not lokal_cp.has_section("Pfade"):
                lokal_cp.add_section("Pfade")
            lokal_cp.set("Pfade", "Netz", str(netz_dir))
            lokal_cp.set("Pfade", "Prog", prog_dir_str)
            lokal_cp.set("Pfade", "Offline", str(cache_dir))
            write_ini_cp1252(self.lokal_siu_path, lokal_cp)

            self.var_pfad_netz.set(str(netz_dir))
            self.var_pfad_prog.set(prog_dir_str)
            self.var_pfad_offline.set(str(cache_dir))
            self._daten_laden_schnell()
            self._konfig_pw_geprueft = True

            hinweis_netz = (
                f"Netzwerk-Konfiguration gefunden: {netz_siu_file}"
                if netz_siu_file.exists()
                else f"Hinweis: '{netz_siu_file}' wurde noch nicht gefunden (bitte Netzpfad/Verbindung prüfen)."
            )
            self._log(
                f"[Ersteinrichtung – Arbeitsplatz] Netz='{netz_dir}', Cache='{cache_dir}'. "
                "Hinweis: Datenspiegelung für Notebooks kann später im Konfigurationsprogramm eingerichtet werden."
            )
            messagebox.showinfo(
                "Arbeitsplatz eingerichtet",
                f"Der Arbeitsplatz wurde eingerichtet:\n\n"
                f"• Netzwerkverzeichnis: {netz_dir}\n"
                f"• Lokaler Daten-/Cache-Pfad: {cache_dir}\n"
                f"• {hinweis_netz}\n\n"
                f"Hinweis: Falls Sie ein Notebook nutzen, können Sie die Datenspiegelung "
                f"jederzeit später im Konfigurationsprogramm ('Pfade & Darstellung' -> Arbeitsplatz-Dateispiegelung) einrichten.",
            )
            return True

        return self._erstinstallation_dialog_und_ausfuehren(netz_dir)

    def _dialog_erststart_modus_und_pfade(self) -> dict[str, str] | None:
        dlg = tk.Toplevel(self.root)
        dlg.title("SokoIur Ersteinrichtung")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._zentriere_toplevel_ueber_hauptfenster(dlg, 640, 355)

        modus_var = tk.StringVar(value="arbeitsplatz")
        netz_var = tk.StringVar(
            value=self.var_pfad_netz.get().strip()
            if self.var_pfad_netz.get().strip() and self.var_pfad_netz.get().strip() != "."
            else ""
        )
        default_cache = str(self.siu.pfad_lokal / "Offline")
        cache_var = tk.StringVar(
            value=self.var_pfad_offline.get().strip() or default_cache
        )

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(
            frm,
            text="Erster Start erkannt – bitte wählen Sie die Art der Einrichtung:",
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))

        ttk.Radiobutton(
            frm,
            text="Arbeitsplatzinstallation (an eine bereits existierende Netzwerkinstallation anbinden)",
            variable=modus_var,
            value="arbeitsplatz",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=2)

        ttk.Radiobutton(
            frm,
            text="Erstinstallation (Netzwerkverzeichnis, Konfigurationspasswort & Datenbanken neu anlegen)",
            variable=modus_var,
            value="erstinstallation",
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(2, 10))

        ttk.Label(frm, text="Netzwerkverzeichnis / netz.siu:").grid(row=3, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_netz = ttk.Entry(frm, textvariable=netz_var)
        ent_netz.grid(row=3, column=1, sticky="ew", pady=4)

        def netz_auswaehlen() -> None:
            if modus_var.get() == "arbeitsplatz":
                chosen_file = filedialog.askopenfilename(
                    parent=dlg,
                    title="netz.siu auswählen (oder Abbrechen und Ordner wählen)",
                    filetypes=[("SokoIur Netz-Konfiguration (*.siu)", "*.siu"), ("Alle Dateien (*.*)", "*.*")],
                )
                if chosen_file:
                    p = Path(chosen_file)
                    netz_var.set(str(p.parent if p.name.lower() == "netz.siu" else p))
                    return
            chosen_dir = filedialog.askdirectory(
                parent=dlg,
                initialdir=netz_var.get().strip() or None,
                title="Netzwerkverzeichnis auswählen",
            )
            if chosen_dir:
                netz_var.set(chosen_dir)

        ttk.Button(frm, text="...", width=4, command=netz_auswaehlen).grid(row=3, column=2, padx=(6, 0))

        lbl_cache = ttk.Label(frm, text="Lokaler Daten-/Cache-Pfad:")
        lbl_cache.grid(row=4, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_cache = ttk.Entry(frm, textvariable=cache_var)
        ent_cache.grid(row=4, column=1, sticky="ew", pady=4)
        btn_cache = ttk.Button(
            frm,
            text="...",
            width=4,
            command=lambda: self._ordner_waehlen(cache_var),
        )
        btn_cache.grid(row=4, column=2, padx=(6, 0))

        hinweis_var = tk.StringVar()
        ttk.Label(frm, textvariable=hinweis_var, wraplength=590, foreground="#334155").grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(8, 10)
        )

        def _aktualisiere_ansicht(*_args) -> None:
            ist_ap = modus_var.get() == "arbeitsplatz"
            state_cache = "normal" if ist_ap else "disabled"
            ent_cache.configure(state=state_cache)
            btn_cache.configure(state=state_cache)
            if ist_ap:
                hinweis_var.set(
                    "Geben Sie den Pfad zur Netzwerk-netz.siu bzw. zum Netzwerkverzeichnis an. "
                    "Der lokale Daten-/Cache-Pfad wird vorgeschlagen und kann angepasst werden. "
                    "Hinweis: Die Datenspiegelung für Notebooks kann später im Konfigurationsprogramm eingerichtet werden."
                )
            else:
                hinweis_var.set(
                    "Geben Sie das Netzwerkverzeichnis für die Neuinstallation an. Im nächsten Schritt werden "
                    "PostgreSQL-Zugangsdaten, das initiale Konfigurationspasswort sowie das Anlegen der Datenbanken "
                    "und Schemata durchgeführt."
                )

        modus_var.trace_add("write", _aktualisiere_ansicht)
        _aktualisiere_ansicht()

        ergebnis: dict[str, str] | None = None

        def on_weiter() -> None:
            nonlocal ergebnis
            n_val = netz_var.get().strip()
            if not n_val:
                messagebox.showwarning("Pflichtfeld fehlt", "Bitte geben Sie ein Netzwerkverzeichnis bzw. eine netz.siu an.", parent=dlg)
                ent_netz.focus_set()
                return
            c_val = cache_var.get().strip() or default_cache
            ergebnis = {
                "modus": modus_var.get(),
                "netz_pfad": n_val,
                "cache_pfad": c_val,
            }
            dlg.destroy()

        def on_abbrechen() -> None:
            nonlocal ergebnis
            ergebnis = None
            dlg.destroy()

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        ttk.Button(btn_bar, text="Weiter", command=on_weiter).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_bar, text="Abbrechen", command=on_abbrechen).pack(side=tk.RIGHT)

        dlg.protocol("WM_DELETE_WINDOW", on_abbrechen)
        dlg.bind("<Return>", lambda _e: on_weiter())
        dlg.bind("<Escape>", lambda _e: on_abbrechen())
        ent_netz.focus_set()
        self.root.wait_window(dlg)
        return ergebnis

    def _erstinstallation_dialog_und_ausfuehren(self, netz_dir: Path) -> bool:
        dlg = tk.Toplevel(self.root)
        dlg.title("SokoIur Erstinstallation – Netzwerk, PostgreSQL & Konfigurationspasswort")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._zentriere_toplevel_ueber_hauptfenster(dlg, 680, 445)

        v_netz = tk.StringVar(value=str(netz_dir))
        v_host = tk.StringVar(value=self.var_pg_host.get().strip() or "localhost")
        v_port = tk.StringVar(value=self.var_pg_port.get().strip() or "5432")
        v_user = tk.StringVar(value=self.var_pg_user.get().strip() or "postgres")
        v_pw = tk.StringVar(value=self.var_pg_pw.get())
        v_db_main = tk.StringVar(value=self.var_pg_db.get().strip() or "sokoiur_adressen")
        v_db_fibu = tk.StringVar(value=self.var_pg_fibu_db.get().strip())
        v_db_fristen = tk.StringVar(value=self.var_pg_fristen_db.get().strip())
        v_kpw1 = tk.StringVar()
        v_kpw2 = tk.StringVar()

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        rows = [
            ("Netzwerkverzeichnis *:", v_netz, False, True),
            ("PostgreSQL-Server (Host/IP) *:", v_host, False, False),
            ("PostgreSQL-Port *:", v_port, False, False),
            ("Admin-/Benutzername *:", v_user, False, False),
            ("PostgreSQL-Passwort *:", v_pw, True, False),
            ("Haupt-Datenbank (Adressen/Akte):", v_db_main, False, False),
            ("FibuEA-Datenbank (leer = Haupt-DB):", v_db_fibu, False, False),
            ("Fristen-Datenbank (leer = Haupt-DB):", v_db_fristen, False, False),
            ("Initiales Konfigurationspasswort *:", v_kpw1, True, False),
            ("Konfigurationspasswort bestätigen *:", v_kpw2, True, False),
        ]

        for r_i, (lbl, var, is_pw, has_browse) in enumerate(rows):
            ttk.Label(frm, text=lbl).grid(row=r_i, column=0, sticky="e", padx=(0, 8), pady=3)
            ttk.Entry(frm, textvariable=var, show="*" if is_pw else "").grid(row=r_i, column=1, sticky="ew", pady=3)
            if has_browse:
                ttk.Button(frm, text="...", width=4, command=lambda v=var: self._ordner_waehlen(v)).grid(
                    row=r_i, column=2, padx=(6, 0)
                )

        bestaetigt: dict[str, bool] = {"ok": False}

        def on_installieren() -> None:
            n_str = v_netz.get().strip()
            h_str = v_host.get().strip()
            p_str = v_port.get().strip() or "5432"
            u_str = v_user.get().strip()
            pw_str = v_pw.get()
            kpw1 = v_kpw1.get()
            kpw2 = v_kpw2.get()

            if not n_str:
                messagebox.showwarning("Pflichtfeld fehlt", "Bitte geben Sie das Netzwerkverzeichnis an.", parent=dlg)
                return
            if not h_str or not u_str or not pw_str:
                messagebox.showwarning(
                    "PostgreSQL-Angaben unvollständig",
                    "Bitte geben Sie PostgreSQL-Server, Port, Benutzername und Passwort an.",
                    parent=dlg,
                )
                return
            try:
                port_int = int(p_str)
                if port_int <= 0 or port_int > 65535:
                    raise ValueError()
            except ValueError:
                messagebox.showwarning("Ungültiger Port", "Bitte geben Sie einen gültigen PostgreSQL-Port (1–65535) ein.", parent=dlg)
                return

            if not kpw1 or len(kpw1) < 4:
                messagebox.showwarning(
                    "Konfigurationspasswort erforderlich",
                    "Bei einer Erstinstallation muss ein initiales Konfigurationspasswort (mind. 4 Zeichen) gesetzt werden.",
                    parent=dlg,
                )
                return
            if kpw1 != kpw2:
                messagebox.showwarning(
                    "Passwörter stimmen nicht überein",
                    "Das initiale Konfigurationspasswort und die Bestätigung stimmen nicht überein.",
                    parent=dlg,
                )
                return

            bestaetigt["ok"] = True
            dlg.destroy()

        def on_abbrechen() -> None:
            bestaetigt["ok"] = False
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=len(rows), column=0, columnspan=3, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="Erstinstallation ausführen", command=on_installieren).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btns, text="Abbrechen", command=on_abbrechen).pack(side=tk.RIGHT)

        dlg.protocol("WM_DELETE_WINDOW", on_abbrechen)
        dlg.bind("<Escape>", lambda _e: on_abbrechen())
        self.root.wait_window(dlg)

        if not bestaetigt["ok"]:
            return False

        ziel_netz = Path(v_netz.get().strip())
        port_val = int(v_port.get().strip() or "5432")
        user_val = v_user.get().strip().lower() if self.var_pg_user_lowercase.get() else v_user.get().strip()
        db_haupt = v_db_main.get().strip() or "sokoiur_adressen"
        db_fibu = v_db_fibu.get().strip()
        db_fristen = v_db_fristen.get().strip()

        try:
            ziel_netz.mkdir(parents=True, exist_ok=True)
            (ziel_netz / "fibu").mkdir(parents=True, exist_ok=True)
            (ziel_netz / "termine").mkdir(parents=True, exist_ok=True)
            (ziel_netz / "Akten" / "Notizen").mkdir(parents=True, exist_ok=True)
            self.siu.pfad_lokal.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Fehler beim Anlegen des Netzwerkverzeichnisses", str(exc))
            return False

        salt_b64, hash_b64 = ProgramPasswordCrypto.hash_program_password(v_kpw1.get())
        self.konfig_pw_aktiv = True
        self.konfig_pw_salt = salt_b64
        self.konfig_pw_hash = hash_b64
        self._konfig_pw_geprueft = True

        self.var_pfad_netz.set(str(ziel_netz))
        if not self.var_pfad_prog.get().strip() or self.var_pfad_prog.get().strip() == ".":
            self.var_pfad_prog.set(str(Path(__file__).resolve().parent))
        if not self.var_pfad_offline.get().strip():
            self.var_pfad_offline.set(str(self.siu.pfad_lokal / "Offline"))

        self.var_db_backend.set("postgres")
        self.var_pg_host.set(v_host.get().strip())
        self.var_pg_port.set(str(port_val))
        self.var_pg_db.set(db_haupt)
        self.var_pg_fibu_db.set(db_fibu)
        self.var_pg_fristen_db.set(db_fristen)
        self.var_pg_user.set(user_val)
        self.var_pg_pw.set(v_pw.get())
        self.var_konfig_pw_aktiv.set(True)

        cfg = self._aktuelle_db_cfg_aus_ui()
        if cfg is None:
            return False

        if psycopg is None or sql is None:
            messagebox.showerror("Fehlendes Paket", "Das Paket 'psycopg' ist nicht installiert – PostgreSQL-Datenbanken können nicht angelegt werden.")
            return False

        try:
            with psycopg.connect(**self._pg_connect_kwargs(cfg, "postgres"), autocommit=True) as mconn:
                with mconn.cursor() as mcur:
                    for d_cand in dict.fromkeys([db_haupt, db_fibu or db_haupt, db_fristen or db_haupt]):
                        mcur.execute("SELECT 1 FROM pg_database WHERE datname = %s;", (d_cand,))
                        if mcur.fetchone() is None:
                            self._create_pg_database(cfg, d_cand)
                            self._log(f"[Erstinstallation] PostgreSQL-Datenbank '{d_cand}' angelegt.")
        except Exception as exc_pg_init:
            messagebox.showerror(
                "PostgreSQL-Fehler bei Erstinstallation",
                f"Datenbanken konnten nicht angelegt werden ({v_host.get().strip()}:{port_val}):\n{exc_pg_init}",
            )
            return False

        eff_fibu = self._effektive_fibu_pg_db(cfg)
        eff_fristen = self._effektive_fristen_pg_db(cfg)
        schema_steps = (
            ("Adressen/Akte", db_haupt, pg_repariere_adressen_schema),
            ("FibuEA", eff_fibu, pg_repariere_aktenkonto_schema),
            ("Fristen/Wiedervorlagen", eff_fristen, pg_repariere_wiedervorlagen_schema),
        )
        for label_s, target_db_s, repair_fn in schema_steps:
            ok_s, hinw_s = repair_fn(cfg, target_db_s, neu_anlegen=False)
            for h_txt in hinw_s:
                self._log(f"[Erstinstallation – {label_s}] {h_txt}")
            if not ok_s:
                messagebox.showwarning(
                    f"Schema-Hinweis ({label_s})",
                    f"Schema in '{target_db_s}' konnte nicht vollständig erstellt werden:\n\n" + "\n".join(hinw_s),
                )
                return False

        lokal_cp = read_ini_safe(self.lokal_siu_path)
        if not lokal_cp.has_section("Pfade"):
            lokal_cp.add_section("Pfade")
        lokal_cp.set("Pfade", "Netz", self.var_pfad_netz.get().strip())
        lokal_cp.set("Pfade", "Prog", self.var_pfad_prog.get().strip())
        lokal_cp.set("Pfade", "Offline", self.var_pfad_offline.get().strip())
        if self.var_pfad_backup.get().strip():
            lokal_cp.set("Pfade", "Backup", self.var_pfad_backup.get().strip())
        write_ini_cp1252(self.lokal_siu_path, lokal_cp)

        netz_file = self._netz_siu_path()
        netz_cp = read_ini_safe(netz_file)
        if not netz_cp.has_section("Datenbank"):
            netz_cp.add_section("Datenbank")
        netz_cp.set("Datenbank", "Backend", "postgres")
        netz_cp.set("Datenbank", "MdbSpiegelAktiv", "1" if self.var_mdb_spiegel.get() else "0")
        netz_cp.set("Datenbank", "WiedervorlagenMdbSpiegelAktiv", "1" if self.var_wv_mdb_spiegel.get() else "0")

        pg_cred_tgt = self._pg_cred_target(cfg.pg_host, cfg.pg_user)
        pg_pw_stored = (
            DpapiSecretStore.protect(cfg.pg_password)
            if (self.var_pg_pw_verschluesseln.get() and cfg.pg_password)
            else cfg.pg_password
        )
        if not netz_cp.has_section("PostgreSQL"):
            netz_cp.add_section("PostgreSQL")
        netz_cp.set("PostgreSQL", "Host", cfg.pg_host)
        netz_cp.set("PostgreSQL", "Port", str(cfg.pg_port))
        netz_cp.set("PostgreSQL", "Datenbank", db_haupt)
        netz_cp.set("PostgreSQL", "FibuDatenbank", db_fibu)
        netz_cp.set("PostgreSQL", "FristenDatenbank", db_fristen)
        netz_cp.set("PostgreSQL", "Benutzer", cfg.pg_user)
        netz_cp.set("PostgreSQL", "BenutzerKleinschreibung", "1" if self.var_pg_user_lowercase.get() else "0")
        netz_cp.set("PostgreSQL", "Passwort", pg_pw_stored)
        netz_cp.set("PostgreSQL", "PasswortVerschluesselt", "1" if self.var_pg_pw_verschluesseln.get() else "0")
        netz_cp.set("PostgreSQL", "CredTarget", pg_cred_tgt)
        netz_cp.set("PostgreSQL", "SslMode", cfg.pg_sslmode or "prefer")

        if not netz_cp.has_section("KonfigSicherheit"):
            netz_cp.add_section("KonfigSicherheit")
        netz_cp.set("KonfigSicherheit", "PasswortAktiv", "1")
        netz_cp.set("KonfigSicherheit", "Salt", self.konfig_pw_salt)
        netz_cp.set("KonfigSicherheit", "Hash", self.konfig_pw_hash)
        write_ini_cp1252(netz_file, netz_cp)

        self._log(
            f"[Erstinstallation] Abgeschlossen: Netz='{ziel_netz}', DB='{db_haupt}', "
            "Konfigurationspasswort initial gesetzt."
        )
        messagebox.showinfo(
            "Erstinstallation abgeschlossen",
            f"Die Erstinstallation wurde erfolgreich abgeschlossen:\n\n"
            f"• Netzwerkverzeichnis: {ziel_netz}\n"
            f"• PostgreSQL-Server: {cfg.pg_host}:{cfg.pg_port}\n"
            f"• Datenbanken & Schemata: angelegt/geprüft\n"
            f"• Konfigurationspasswort: initial gesetzt und in netz.siu gespeichert",
        )
        return True

    def _ermittle_ffs_signatur_snapshot(self, ffs_exe_str: str) -> dict[str, str]:
        exe_p = Path((ffs_exe_str or r"C:\Program Files\FreeFileSync\FreeFileSync.exe").strip())
        if not exe_p.exists() or not exe_p.is_file():
            return {"exists": "0", "path": str(exe_p), "size": "0", "mtime": "", "version": ""}
        st = exe_p.stat()
        ver_txt = ""
        try:
            from si_core.siu_io import _lese_windows_exe_file_version

            ver_txt = _lese_windows_exe_file_version(exe_p) or ""
        except Exception:
            ver_txt = ""
        if not ver_txt and platform.system() == "Windows":
            try:
                ps_cmd = (
                    "$vi = (Get-Item -LiteralPath $args[0]).VersionInfo; "
                    "Write-Output ($vi.ProductVersion + '|' + $vi.FileVersion)"
                )
                cf = subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0
                r = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_cmd, str(exe_p)],
                    capture_output=True,
                    text=True,
                    creationflags=cf,
                    timeout=4,
                )
                if r.returncode == 0 and r.stdout.strip():
                    ver_txt = r.stdout.strip()
            except Exception:
                pass
        return {
            "exists": "1",
            "path": str(exe_p),
            "size": str(st.st_size),
            "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "version": ver_txt,
        }

    def _pruefe_freefilesync_veraenderung(self, interaktiv: bool = True) -> dict[str, object]:
        ffs_exe = self.var_netz_spiegel_ffs_exe.get().strip() or r"C:\Program Files\FreeFileSync\FreeFileSync.exe"
        aktuell = self._ermittle_ffs_signatur_snapshot(ffs_exe)

        lokal_cp = read_ini_safe(self.lokal_siu_path)
        sec = "FreeFileSyncPruefung"
        gespeichert = {
            "path": get_ini_ci(lokal_cp, sec, "LetzterPfad", ""),
            "size": get_ini_ci(lokal_cp, sec, "LetzteGroesse", ""),
            "mtime": get_ini_ci(lokal_cp, sec, "LetzteAenderung", ""),
            "version": get_ini_ci(lokal_cp, sec, "LetzteVersion", ""),
        }

        veraendert = False
        gruende: list[str] = []
        if aktuell["exists"] == "1":
            if gespeichert["path"] and gespeichert["path"].lower() != aktuell["path"].lower():
                veraendert = True
                gruende.append(f"Pfad geändert: '{gespeichert['path']}' -> '{aktuell['path']}'")
            if gespeichert["version"] and aktuell["version"] and gespeichert["version"] != aktuell["version"]:
                veraendert = True
                gruende.append(f"Version geändert: '{gespeichert['version']}' -> '{aktuell['version']}'")
            if gespeichert["size"] and gespeichert["size"] != aktuell["size"]:
                veraendert = True
                gruende.append(f"Dateigröße geändert: {gespeichert['size']} -> {aktuell['size']} Bytes")
            if gespeichert["mtime"] and gespeichert["mtime"] != aktuell["mtime"]:
                veraendert = True
                gruende.append(f"Zeitstempel geändert: {gespeichert['mtime']} -> {aktuell['mtime']}")

            if not lokal_cp.has_section(sec):
                lokal_cp.add_section(sec)
            lokal_cp.set(sec, "LetzterPfad", aktuell["path"])
            lokal_cp.set(sec, "LetzteGroesse", aktuell["size"])
            lokal_cp.set(sec, "LetzteAenderung", aktuell["mtime"])
            lokal_cp.set(sec, "LetzteVersion", aktuell["version"])
            lokal_cp.set(sec, "GeprueftAm", datetime.now().isoformat(timespec="seconds"))
            try:
                write_ini_cp1252(self.lokal_siu_path, lokal_cp)
            except OSError:
                pass

        ergebnis: dict[str, object] = {
            "veraendert": veraendert,
            "gruende": gruende,
            "aktuell": aktuell,
            "gespeichert": gespeichert,
            "code_aenderung_gewuenscht": False,
        }

        if not interaktiv:
            return ergebnis

        if aktuell["exists"] != "1":
            self._log(f"[FreeFileSync-Prüfung] '{aktuell['path']}' nicht gefunden.")
            messagebox.showwarning(
                "FreeFileSync nicht gefunden",
                f"Die Datei '{aktuell['path']}' wurde nicht gefunden.\n\n"
                "Bitte prüfen Sie den Pfad zu FreeFileSync.exe im Einrichtungsassistenten.",
            )
            return ergebnis

        if veraendert:
            detail_txt = "\n".join(f"• {g}" for g in gruende)
            msg = (
                "An FreeFileSync wurde eine Veränderung gegenüber dem letzten Stand festgestellt:\n\n"
                f"{detail_txt}\n\n"
                "Soll vermerkt werden, dass der Code in SokoIur / si_konfig an das geänderte "
                "FreeFileSync angepasst bzw. geprüft werden soll?"
            )
            self._log(f"[FreeFileSync-Prüfung] Veränderung erkannt: {' | '.join(gruende)}")
            code_wuenscht = messagebox.askyesno("FreeFileSync verändert – Code prüfen?", msg, icon=messagebox.WARNING)
            ergebnis["code_aenderung_gewuenscht"] = bool(code_wuenscht)
            if code_wuenscht:
                self._log("[FreeFileSync-Prüfung] Code-Anpassung für FreeFileSync wurde vorgemerkt.")
                messagebox.showinfo(
                    "Code-Anpassung vorgemerkt",
                    "Es wurde vermerkt, dass im Programmcode geprüft werden soll, ob durch die "
                    "FreeFileSync-Änderung Anpassungen (z. B. CLI-Aufruf, XML-Struktur oder Batch-Parameter) nötig sind.",
                )
        else:
            info_txt = (
                "Keine Veränderung an FreeFileSync gegenüber dem letzten Stand festgestellt.\n\n"
                f"• Datei: {aktuell['path']}\n"
                f"• Version: {aktuell['version'] or 'unbekannt'}\n"
                f"• Größe: {format_bytes(int(aktuell['size'] or 0))}\n"
                f"• Geändert: {aktuell['mtime']}"
            )
            self._log(f"[FreeFileSync-Prüfung] Unverändert ({aktuell['path']}, Ver={aktuell['version'] or '-'}).")
            messagebox.showinfo("FreeFileSync unverändert", info_txt)

        return ergebnis

    def _synchronisierung_entfernen(self) -> None:
        if not messagebox.askyesno(
            "Synchronisierung entfernen",
            "Soll die eingerichtete Notebook-/Arbeitsplatz-Dateisynchronisation "
            "(Netzwerk-Spiegelordner, Batch-Zuordnung und automatische Rückspiegelung) entfernt werden?\n\n"
            "Hinweis: Vorhandene lokale Dateien im Spiegelordner werden nicht automatisch gelöscht.",
            icon=messagebox.WARNING,
        ):
            return

        self.var_netz_spiegel_aktiv.set(False)
        self.var_netz_spiegel_batch.set("")
        self.var_netz_spiegel_auto_rueck.set(False)
        self.var_netz_spiegel_abfrage_vor_rueck.set(False)

        lokal_cp = read_ini_safe(self.lokal_siu_path)
        schreibe_arbeitsplatz_netz_spiegel_in_lokal_ini(
            lokal_cp,
            aktiv=False,
            spiegel_ordner=self.var_netz_spiegel_ordner.get().strip() or str(self.siu.pfad_lokal / "NetzSpiegel"),
            ffs_exe=self.var_netz_spiegel_ffs_exe.get().strip(),
            batch_datei="",
            auto_rueckspiegelung=False,
            abfrage_vor_rueckspiegelung=False,
            rueckspiegel_ausstehend=False,
            rueckspiegel_abgelehnt_in_phase=False,
        )
        for sec in list(lokal_cp.sections()):
            if sec.lower().startswith("netzspiegel"):
                lokal_cp.set(sec, "Aktiv", "0")
                lokal_cp.set(sec, "BatchDatei", "")
                lokal_cp.set(sec, "AutoRueckspiegelung", "0")
                lokal_cp.set(sec, "AbfrageVorRueckspiegelung", "0")
                lokal_cp.set(sec, "RueckspiegelungAusstehend", "0")
                lokal_cp.set(sec, "RueckspiegelAbgelehntInOnlinePhase", "0")
        write_ini_cp1252(self.lokal_siu_path, lokal_cp)
        self._log("[Notebook-Sync] Synchronisierung entfernt und in lokal.siu deaktiviert.")
        messagebox.showinfo("Synchronisierung entfernt", "Die Synchronisierung wurde entfernt.")

    def _notebook_sync_assistent_oeffnen(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Notebook-Synchronisation mit FreeFileSync einrichten")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._zentriere_toplevel_ueber_hauptfenster(dlg, 760, 580)

        lokal_cp = read_ini_safe(self.lokal_siu_path)
        profil = lese_arbeitsplatz_netz_spiegel_aus_lokal_ini(
            lokal_cp, default_spiegel_ordner=self.siu.pfad_lokal / "NetzSpiegel"
        )

        v_version_typ = tk.StringVar(
            value="bezahlt" if str(profil.get("edition", "free")).lower() in ("bezahlt", "business", "donation") else "kostenlos"
        )
        netz_default = self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz)
        v_quelle_netz = tk.StringVar(value=netz_default)
        v_ziel_lokal = tk.StringVar(
            value=self.var_netz_spiegel_ordner.get().strip() or str(self.siu.pfad_lokal / "NetzSpiegel")
        )
        v_ffs_exe = tk.StringVar(
            value=self.var_netz_spiegel_ffs_exe.get().strip() or r"C:\Program Files\FreeFileSync\FreeFileSync.exe"
        )
        default_batch = str(self.siu.pfad_lokal / "Notebook_Dateispiegel.ffs_batch")
        v_batch_path = tk.StringVar(value=self.var_netz_spiegel_batch.get().strip() or default_batch)
        v_variante = tk.StringVar(value="twoWay")
        v_auto_rueck = tk.BooleanVar(value=bool(self.var_netz_spiegel_auto_rueck.get()))
        v_abfrage_vor_rueck = tk.BooleanVar(value=bool(self.var_netz_spiegel_abfrage_vor_rueck.get()))

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        hinweis_banner = ttk.Label(
            frm,
            text=(
                "WICHTIGER HINWEIS: Hierbei geht es ausschließlich um die Spiegelung der DATEIEN "
                "(z. B. Aktenordner, Dokumente, Vorlagen) für den Notebook-Einsatz – NICHT um die Datenbanken. "
                "Die Datenbank-Synchronisation / Offline-Pufferung wird vom Programm selbständig übernommen."
            ),
            wraplength=725,
            foreground="#0f172a",
            font=("Segoe UI", 9, "bold"),
        )
        hinweis_banner.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))

        ver_frame = ttk.LabelFrame(frm, text="1. FreeFileSync-Version auswählen", padding=8)
        ver_frame.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        ttk.Radiobutton(
            ver_frame,
            text="Kostenlose Version (FreeFileSync Free)",
            variable=v_version_typ,
            value="kostenlos",
        ).pack(side=tk.LEFT, padx=(0, 20))
        ttk.Radiobutton(
            ver_frame,
            text="Bezahlversion (FreeFileSync Donation / Business)",
            variable=v_version_typ,
            value="bezahlt",
        ).pack(side=tk.LEFT)

        pf_frame = ttk.LabelFrame(frm, text="2. Verzeichnisse, Abgleichvariante & Batchdatei festlegen", padding=8)
        pf_frame.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        pf_frame.columnconfigure(1, weight=1)

        pf_rows = [
            ("Netzwerk-Dateiquelle:", v_quelle_netz, True),
            ("Lokaler Notebook-Spiegelordner:", v_ziel_lokal, True),
            ("FreeFileSync.exe:", v_ffs_exe, False),
            ("Batchdatei (*.ffs_batch):", v_batch_path, False),
        ]
        for idx, (lbl, var, is_dir) in enumerate(pf_rows):
            ttk.Label(pf_frame, text=lbl).grid(row=idx, column=0, sticky="e", padx=(0, 8), pady=3)
            ttk.Entry(pf_frame, textvariable=var).grid(row=idx, column=1, sticky="ew", pady=3)
            if is_dir:
                ttk.Button(pf_frame, text="...", width=4, command=lambda v=var: self._ordner_waehlen(v)).grid(
                    row=idx, column=2, padx=(6, 0)
                )
            elif idx == 2:
                ttk.Button(
                    pf_frame,
                    text="...",
                    width=4,
                    command=lambda v=var: self._datei_waehlen(
                        v, "FreeFileSync.exe auswählen", [("EXE (*.exe)", "*.exe"), ("Alle (*.*)", "*.*")]
                    ),
                ).grid(row=idx, column=2, padx=(6, 0))
            else:
                def waehle_batch(v=var):
                    chosen = filedialog.asksaveasfilename(
                        parent=dlg,
                        title="Batchdatei speichern unter",
                        initialdir=str(Path(v.get()).parent) if v.get() else None,
                        initialfile=Path(v.get()).name if v.get() else "Notebook_Dateispiegel.ffs_batch",
                        defaultextension=".ffs_batch",
                        filetypes=[("FreeFileSync Batch (*.ffs_batch)", "*.ffs_batch"), ("Alle (*.*)", "*.*")],
                    )
                    if chosen:
                        v.set(chosen)

                ttk.Button(pf_frame, text="...", width=4, command=waehle_batch).grid(row=idx, column=2, padx=(6, 0))

        ttk.Label(pf_frame, text="Abgleichvariante:").grid(row=4, column=0, sticky="e", padx=(0, 8), pady=3)
        ttk.Combobox(
            pf_frame,
            textvariable=v_variante,
            values=["twoWay", "update", "mirror"],
            state="readonly",
            width=18,
        ).grid(row=4, column=1, sticky="w", pady=3)

        ttk.Checkbutton(
            pf_frame,
            text="Bei Online-Rückkehr automatisch zurückspiegeln",
            variable=v_auto_rueck,
        ).grid(row=5, column=1, columnspan=2, sticky="w", pady=(2, 0))

        ttk.Checkbutton(
            pf_frame,
            text="Vor Rückspiegelung nach Online-Rückkehr abfragen (z. B. bei Tethering unterwegs)",
            variable=v_abfrage_vor_rueck,
        ).grid(row=6, column=1, columnspan=2, sticky="w", pady=(2, 0))

        anl_frame = ttk.LabelFrame(frm, text="3. Vorgehen & empfohlene Einstellungen in FreeFileSync", padding=8)
        anl_frame.grid(row=3, column=0, columnspan=3, sticky="nsew", pady=(0, 8))
        anl_frame.columnconfigure(0, weight=1)
        anl_frame.rowconfigure(0, weight=1)

        txt_anleitung = tk.Text(anl_frame, height=8, wrap="word", font=("Consolas", 9))
        txt_anleitung.grid(row=0, column=0, sticky="nsew")

        def aktualisiere_anleitung(*_args) -> None:
            ist_bezahlt = v_version_typ.get() == "bezahlt"
            if ist_bezahlt:
                text = (
                    "[Bezahlversion: FreeFileSync Donation / Business]\n"
                    "• Batchdatei (*.ffs_batch) kann direkt per Assistent erstellt oder in FreeFileSync geöffnet werden.\n"
                    "• Empfohlene Einstellungen in FreeFileSync:\n"
                    "  1. Ordnerpaare: Links = Netzwerk-Dateiverzeichnis, Rechts = Lokaler Notebook-Spiegelordner.\n"
                    "  2. Synchronisation (Zahnrad): Standard 'Zwei Wege' (twoWay) bzw. 'Aktualisieren' (update);\n"
                    "     Datenbanken (*.mdb / PostgreSQL) über den Filter ausschließen, da DBs separat verwaltet werden.\n"
                    "  3. Fehlerbehandlung / Batch: Erweiterte Batch-/Automatisierungs- und RealTimeSync-Optionen;\n"
                    "     Fehlerbehandlung auf 'Ignorieren' oder Protokoll setzen."
                )
            else:
                text = (
                    "[Kostenlose Version: FreeFileSync Free]\n"
                    "• Die Batchdatei (*.ffs_batch) kann hier direkt erstellt werden und lässt sich in der kostenlosen\n"
                    "  Version über FreeFileSync.exe starten (ohne Echtzeit-Hintergrunddienst wie RealTimeSync).\n"
                    "• Manuelle Einrichtung / Prüfung in FreeFileSync:\n"
                    "  1. Ordnerpaare: Links = Netzwerk-Dateiverzeichnis, Rechts = Lokaler Notebook-Spiegelordner.\n"
                    "  2. Synchronisation (Zahnrad): Standard 'Zwei Wege' (twoWay) bzw. 'Aktualisieren' (update);\n"
                    "     Datenbankdateien (*.mdb, *.sqlite) im Filter ausschließen, damit nur Dateien gespiegelt werden.\n"
                    "  3. Batch-Einstellungen (F8): Fehlerbehandlung auf 'Ignorieren' setzen, damit ein einzelner\n"
                    "     gesperrter Dateizugriff den Gesamtlauf nicht abbricht."
                )
            txt_anleitung.configure(state="normal")
            txt_anleitung.delete("1.0", tk.END)
            txt_anleitung.insert("1.0", text)
            txt_anleitung.configure(state="disabled")

        v_version_typ.trace_add("write", aktualisiere_anleitung)
        aktualisiere_anleitung()

        def batch_erstellen_und_speichern() -> None:
            left_d = v_quelle_netz.get().strip()
            right_d = v_ziel_lokal.get().strip()
            batch_f = v_batch_path.get().strip()
            if not left_d or not right_d or not batch_f:
                messagebox.showwarning("Angaben unvollständig", "Bitte Quelle, Ziel und Batchdatei angeben.", parent=dlg)
                return

            try:
                Path(right_d).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

            ok_b, msg_b = speichere_oder_erstelle_ffs_batch(
                batch_f,
                left_dir=left_d,
                right_dir=right_d,
                variant=v_variante.get().strip() or "twoWay",
                handle_error="Ignore",
            )
            if not ok_b:
                messagebox.showerror("Batchdatei fehlgeschlagen", msg_b, parent=dlg)
                return

            self.var_netz_spiegel_aktiv.set(True)
            self.var_pfad_netz.set(left_d)
            self.var_netz_spiegel_ordner.set(right_d)
            self.var_netz_spiegel_ffs_exe.set(v_ffs_exe.get().strip())
            self.var_netz_spiegel_batch.set(
                str(Path(batch_f).with_suffix(".ffs_batch") if not Path(batch_f).suffix else Path(batch_f))
            )
            self.var_netz_spiegel_auto_rueck.set(bool(v_auto_rueck.get()))
            self.var_netz_spiegel_abfrage_vor_rueck.set(bool(v_abfrage_vor_rueck.get()))

            cp_l = read_ini_safe(self.lokal_siu_path)
            if not cp_l.has_section("Pfade"):
                cp_l.add_section("Pfade")
            cp_l.set("Pfade", "Netz", left_d)
            schreibe_arbeitsplatz_netz_spiegel_in_lokal_ini(
                cp_l,
                aktiv=True,
                spiegel_ordner=right_d,
                ffs_exe=v_ffs_exe.get().strip(),
                batch_datei=self.var_netz_spiegel_batch.get(),
                edition="bezahlt" if v_version_typ.get() == "bezahlt" else "kostenlos",
                auto_rueckspiegelung=bool(v_auto_rueck.get()),
                abfrage_vor_rueckspiegelung=bool(v_abfrage_vor_rueck.get()),
                rueckspiegel_abgelehnt_in_phase=False,
            )
            write_ini_cp1252(self.lokal_siu_path, cp_l)
            self._log(f"[Notebook-Sync] {msg_b} (Version: {v_version_typ.get()}, Variante: {v_variante.get()}).")
            messagebox.showinfo(
                "Notebook-Synchronisation eingerichtet",
                f"{msg_b}\n\nEinstellungen wurden übernommen.",
                parent=dlg,
            )
            dlg.destroy()

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=4, column=0, columnspan=3, sticky="ew")
        ttk.Button(
            btn_row,
            text="FreeFileSync auf Änderung prüfen",
            command=lambda: self._pruefe_freefilesync_veraenderung(interaktiv=True),
        ).pack(side=tk.LEFT)
        ttk.Button(btn_row, text="Batchdatei erstellen & Sync aktivieren", command=batch_erstellen_und_speichern).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(btn_row, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self.root.wait_window(dlg)

    def _ersteinrichtung_erneut_durchfuehren(self) -> None:
        if not messagebox.askyesno(
            "Ersteinrichtung erneut durchführen",
            "Möchten Sie den Ersteinrichtungs-Assistenten (Arbeitsplatzinstallation oder Erstinstallation) jetzt erneut starten?",
        ):
            return
        self._log("[Ersteinrichtung] Erneuter Start durch Benutzer angefordert.")
        if self._erststart_assistent_ausfuehren():
            self._aktualisiere_datenbank_uebersicht()
            self._aktualisiere_komponenten_pfade_tabelle()

    def _netz_siu_path(self) -> Path:
        netz_dir = Path(self.var_pfad_netz.get().strip() if hasattr(self, "var_pfad_netz") else str(self.siu.pfad_netz))
        return netz_dir / "netz.siu"

    def _effektives_backup_verzeichnis(self, fallback_mdb_dir: Path | None = None) -> Path:
        custom_bkp = self.var_pfad_backup.get().strip() if hasattr(self, "var_pfad_backup") else ""
        if custom_bkp:
            return Path(custom_bkp)
        if fallback_mdb_dir is not None:
            return fallback_mdb_dir / "backup_sync"
        netz_dir = Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz))
        return netz_dir / "Backup"

    def _speichere_backup_verzeichnis_in_lokal_siu(self, ordner: Path) -> None:
        ordner_str = str(ordner)
        if hasattr(self, "var_pfad_backup"):
            self.var_pfad_backup.set(ordner_str)
        try:
            lokal_cp = read_ini_safe(self.lokal_siu_path)
            if not lokal_cp.has_section("Pfade"):
                lokal_cp.add_section("Pfade")
            lokal_cp.set("Pfade", "Backup", ordner_str)
            write_ini_cp1252(self.lokal_siu_path, lokal_cp)
        except Exception:
            pass

    def _sichere_mdb_kopie(self, mdb_path: Path) -> Path:
        backup_dir = self._effektives_backup_verzeichnis(mdb_path.parent)
        backup_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        dst = backup_dir / f"{mdb_path.stem}_backup_{ts}{mdb_path.suffix}"
        dst.write_bytes(mdb_path.read_bytes())
        return dst

    def _setze_status_hinweis(self, text: str) -> None:
        if hasattr(self, "db_uebersicht_status_var"):
            self.db_uebersicht_status_var.set(text)
        self._log(text)
        try:
            self.root.update_idletasks()
        except Exception:
            pass

    def _bestaetige_keine_mdb_zugriffe(self, aktion_titel: str, zusatz_text: str = "") -> bool:
        hinweis = (
            f"Aktion: {aktion_titel}\n\n"
            "WICHTIG: Bitte stellen Sie vor dem Start sicher, dass KEIN anderes Programm "
            "(z. B. FibuEA, Akte, Zentrale, Fristen, Microsoft Access oder ein Sync-Prozess) "
            "auf die Access-Datenbanken (.mdb) zugreift.\n"
            "Der Vorgang läuft im Hintergrund mit Fortschrittsanzeige und kann bei Bedarf abgebrochen werden."
        )
        if zusatz_text:
            hinweis = f"{hinweis}\n\n{zusatz_text}"
        return messagebox.askyesno(
            f"Hinweis vor Start: {aktion_titel}",
            hinweis,
            icon=messagebox.WARNING,
        )

    def _lese_konfig_sicherheit(self, lokal_cp, netz_cp) -> tuple[bool, str, str]:
        netz_aktiv = get_ini_ci(netz_cp, "KonfigSicherheit", "PasswortAktiv", "").strip()
        netz_salt = get_ini_ci(netz_cp, "KonfigSicherheit", "Salt", "").strip()
        netz_hash = get_ini_ci(netz_cp, "KonfigSicherheit", "Hash", "").strip()

        if netz_aktiv != "" or netz_salt or netz_hash:
            aktiv = netz_aktiv == "1"
            return aktiv and bool(netz_salt) and bool(netz_hash), netz_salt, netz_hash

        lokal_aktiv = get_ini_ci(lokal_cp, "KonfigSicherheit", "PasswortAktiv", "0").strip() == "1"
        lokal_salt = get_ini_ci(lokal_cp, "KonfigSicherheit", "Salt", "").strip()
        lokal_hash = get_ini_ci(lokal_cp, "KonfigSicherheit", "Hash", "").strip()
        return lokal_aktiv and bool(lokal_salt) and bool(lokal_hash), lokal_salt, lokal_hash

    def _konfig_passwort_abfragen(self) -> bool:
        for versuch in range(1, 4):
            eingabe = self._frage_konfig_passwort(
                title="SokoIur si_konfig – Passwortabfrage",
                prompt=f"Bitte geben Sie das Konfigurationspasswort ein (Versuch {versuch} von 3):",
            )
            if eingabe is None:
                return False
            if ProgramPasswordCrypto.verify_program_password(eingabe, self.konfig_pw_salt, self.konfig_pw_hash):
                self._konfig_pw_geprueft = True
                self._fenster_sichtbar_machen()
                return True
            messagebox.showwarning("Falsches Passwort", "Das eingegebene Konfigurationspasswort ist nicht korrekt.")

        messagebox.showerror("Zugriff verweigert", "Zu viele fehlerhafte Passwortversuche. si_konfig wird beendet.")
        return False

    def _frage_konfig_passwort(self, title: str, prompt: str) -> str | None:
        dlg = tk.Toplevel(self.root)
        dlg.title(title)
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._zentriere_toplevel_ueber_hauptfenster(dlg, 400, 140)

        result: dict[str, str | None] = {"pw": None}
        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frm, text=prompt).pack(anchor="w", pady=(0, 8))

        pw_var = tk.StringVar()
        ent = ttk.Entry(frm, textvariable=pw_var, show="*", width=36)
        ent.pack(fill=tk.X, pady=(0, 12))
        ent.focus_set()

        def on_ok(_e=None):
            result["pw"] = pw_var.get()
            dlg.destroy()

        def on_cancel(_e=None):
            result["pw"] = None
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.pack(fill=tk.X)
        ttk.Button(btns, text="OK", command=on_ok).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btns, text="Abbrechen", command=on_cancel).pack(side=tk.RIGHT)
        dlg.protocol("WM_DELETE_WINDOW", on_cancel)
        dlg.bind("<Return>", on_ok)
        dlg.bind("<Escape>", on_cancel)
        self.root.wait_window(dlg)
        return result["pw"]

    def _init_vars(self) -> None:
        self.var_pfad_netz = tk.StringVar()
        self.var_pfad_prog = tk.StringVar()
        self.var_pfad_offline = tk.StringVar()
        self.var_pfad_backup = tk.StringVar()
        self.var_offline_aktiv = tk.BooleanVar(value=False)
        self.var_offline_sync = tk.BooleanVar(value=False)

        self.var_font_family = tk.StringVar(value="Segoe UI")
        self.var_font_size = tk.IntVar(value=10)
        self.var_field_ipady = tk.IntVar(value=2)

        self.var_db_backend = tk.StringVar(value="postgres")
        self.var_mdb_spiegel = tk.BooleanVar(value=False)
        self.var_wv_mdb_spiegel = tk.BooleanVar(value=False)
        self.var_spiegel_intervall = tk.StringVar(value="10")
        self.var_spiegel_debounce = tk.StringVar(value="1")
        self.var_spiegel_log_tage = tk.StringVar(value=str(AKTEN_LOG_AUFBEWAHRUNG_TAGE))
        self.var_spiegel_arbeitsplaetze = tk.StringVar(value="")
        self.var_spiegel_ping_intervall = tk.StringVar(value="300")
        self.var_spiegel_daemon_pfad = tk.StringVar(value="")
        self.var_pg_host = tk.StringVar()
        self.var_pg_port = tk.StringVar(value="5432")
        self.var_pg_db = tk.StringVar(value="sokoiur_adressen")
        self.var_pg_fibu_db = tk.StringVar(value="")
        self.var_pg_fristen_db = tk.StringVar(value="")
        self.var_pg_user = tk.StringVar()
        self.var_pg_pw = tk.StringVar()
        self.var_pg_pw_verschluesseln = tk.BooleanVar(value=True)
        self.var_pg_user_lowercase = tk.BooleanVar(value=True)
        self.var_pg_ssl = tk.StringVar(value="prefer")

        self.var_netz_spiegel_aktiv = tk.BooleanVar(value=False)
        self.var_netz_spiegel_ordner = tk.StringVar(value="")
        self.var_netz_spiegel_ffs_exe = tk.StringVar(value=r"C:\Program Files\FreeFileSync\FreeFileSync.exe")
        self.var_netz_spiegel_batch = tk.StringVar(value="")
        self.var_netz_spiegel_auto_rueck = tk.BooleanVar(value=False)
        self.var_netz_spiegel_abfrage_vor_rueck = tk.BooleanVar(value=False)
        self.var_online_zustand = tk.StringVar(value="Netz & PostgreSQL werden geprüft...")

        self.var_nc_url = tk.StringVar()
        self.var_nc_user = tk.StringVar()
        self.var_carddav_url = tk.StringVar()
        self.var_nc_app_pw = tk.StringVar()
        self.var_nc_app_pw_status = tk.StringVar(value="Wird geprüft...")
        self.var_sync_dir = tk.StringVar(value="BIDIREKTIONAL")
        self.var_auto_sync = tk.BooleanVar(value=False)
        self.var_prog_pw_aktiv = tk.BooleanVar(value=False)
        self.var_prog_pw_neu = tk.StringVar()

        self.var_konfig_pw_aktiv = tk.BooleanVar(value=self.konfig_pw_aktiv)
        self.var_konfig_pw_neu = tk.StringVar()
        self.var_konfig_pw_bestaetigen = tk.StringVar()

        self.var_mod_akte = tk.StringVar(value="aktiv")
        self.var_mod_zentrale = tk.StringVar(value="aktiv")
        self.var_mod_fibuea = tk.StringVar(value="aktiv")
        self.var_mod_fristen = tk.StringVar(value="aktiv")
        self.var_mod_extra = tk.StringVar()
        self.var_fristen_notizen_dir = tk.StringVar(value=r"Akten\Notizen")

        # Thunderbird-Brücke
        self.var_tb_bridge_dir = tk.StringVar(value="")
        self.var_tb_host_exe_status = tk.StringVar(value="Wird geprüft...")
        self.var_tb_reg_status = tk.StringVar(value="Wird geprüft...")
        self.var_tb_xpi_status = tk.StringVar(value="Wird geprüft...")
        self.var_tb_systemweit_hklm = tk.BooleanVar(value=False)

        self._init_vars_off_pg()

    def _tb_bridge_status_aktualisieren(self) -> None:
        prog_raw = self.var_pfad_prog.get().strip() if hasattr(self, "var_pfad_prog") else ""
        prog_p = Path(prog_raw) if (prog_raw and prog_raw != ".") else None
        st = pruefe_thunderbird_bridge_status(prog_p)
        self.var_tb_bridge_dir.set(str(st.get("bridge_dir") or ""))
        self.var_tb_host_exe_status.set(
            f"OK ({st['host_exe']})" if st.get("host_exe_ok") else f"FEHLT ({st['host_exe']})"
        )
        self.var_tb_reg_status.set(
            f"Registriert [{st['reg_scope']}] -> {st['reg_pfad']}"
            if st.get("reg_ok")
            else "Nicht in Windows-Registry eingetragen"
        )
        self.var_tb_xpi_status.set(
            f"Vorhanden ({st['xpi_file']})" if st.get("xpi_ok") else f"FEHLT ({st['xpi_file']})"
        )

    def _tb_bridge_einrichten_klick(self, mit_thunderbird_start: bool = True) -> None:
        prog_raw = self.var_pfad_prog.get().strip() if hasattr(self, "var_pfad_prog") else ""
        prog_p = Path(prog_raw) if (prog_raw and prog_raw != ".") else None
        try:
            res = installiere_thunderbird_bridge(
                prog_dir=prog_p,
                systemweit_hklm=bool(self.var_tb_systemweit_hklm.get()),
                starte_thunderbird_mit_xpi=mit_thunderbird_start,
            )
            self._tb_bridge_status_aktualisieren()
            tb_hinweis = (
                "\n• Thunderbird wurde mit der Add-on-Datei (.xpi) gestartet – bitte dort auf 'Hinzufügen' klicken."
                if res.get("thunderbird_gestartet")
                else f"\n• Bitte in Thunderbird unter Add-ons -> Zahnrad -> 'Add-on aus Datei installieren…' die Datei auswählen:\n  {res['xpi_file']}"
            )
            self._log(
                f"[Thunderbird-Brücke] Native Messaging Host registriert ({res['scope']}): {res['host_json']}"
            )
            messagebox.showinfo(
                "Thunderbird-Brücke eingerichtet",
                f"Der Native-Messaging-Host wurde erfolgreich eingerichtet:\n\n"
                f"• Host-EXE: {res['host_exe']}\n"
                f"• Manifest: {res['host_json']}\n"
                f"• Registry: {res['scope']}"
                f"{tb_hinweis}",
            )
        except Exception as exc:
            self._log(f"[Thunderbird-Brücke Fehler] {exc}")
            messagebox.showerror("Thunderbird-Brücke – Fehler", str(exc))

    def _tb_bridge_entfernen_klick(self) -> None:
        if not messagebox.askyesno(
            "Thunderbird-Brücke entfernen",
            "Soll die Registry-Registrierung des Thunderbird Native-Messaging-Hosts entfernt werden?",
        ):
            return
        entferne_thunderbird_bridge(systemweit_hklm=False)
        if self.var_tb_systemweit_hklm.get():
            entferne_thunderbird_bridge(systemweit_hklm=True)
        self._tb_bridge_status_aktualisieren()
        self._log("[Thunderbird-Brücke] Registry-Eintrag entfernt.")
        messagebox.showinfo("Entfernt", "Die Registrierung der Thunderbird-Brücke wurde entfernt.")

    def _cred_target_for_user(self, nc_user: str) -> str:
        return f"{self.CRED_TARGET_PREFIX}:{re.sub(r'[^A-Za-z0-9_.-]', '_', (nc_user or '').strip() or 'default')}"

    def _aktualisiere_nc_app_pw_status_async(self) -> None:
        nc_user = self.var_nc_user.get().strip()
        sync_path = self.sync_siu_path

        def _check():
            nc_cp = read_ini_safe(sync_path)
            enc_tok = get_ini_ci(nc_cp, "Sicherheit", "AppPasswortEnc", "")
            saved_tgt = get_ini_ci(nc_cp, "Nextcloud", "CredTarget", "")
            calc_tgt = self._cred_target_for_user(nc_user)
            in_cred = bool(WinCredentialStore.read_secret(saved_tgt)) or bool(WinCredentialStore.read_secret(calc_tgt))

            if enc_tok and in_cred:
                txt = "Gespeichert (Credential Manager + verschlüsselt)"
            elif in_cred:
                txt = "Gespeichert (Windows Credential Manager)"
            elif enc_tok:
                txt = "Gespeichert (verschlüsselt mit Sync-Passwort)"
            else:
                txt = "Nicht hinterlegt – bitte eintragen und Speichern klicken"

            if self.root.winfo_exists():
                self.root.after(0, lambda t=txt: self.var_nc_app_pw_status.set(t))

        threading.Thread(target=_check, daemon=True).start()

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
                        open(dst, "wb").write(open(src, "rb").read())

            src_ico = get_bundled_resource(self.ICON_FILENAME)
            if src_ico is not None:
                dst_ico = self.pfad_ressourcen / self.ICON_FILENAME
                if not dst_ico.exists() or src_ico.stat().st_size != dst_ico.stat().st_size:
                    open(dst_ico, "wb").write(open(src_ico, "rb").read())
        except OSError:
            pass

    _NETZ_PUFFER_SEKTIONEN = ("Datenbank", "PostgreSQL", "AktenSpiegel", "Module", "KonfigSicherheit", "Fristen")

    def _pg_effective_username(self, raw_user: str | None = None) -> str:
        u = (self.var_pg_user.get() if raw_user is None else raw_user).strip()
        if getattr(self, "var_pg_user_lowercase", None) is not None and self.var_pg_user_lowercase.get():
            return u.lower()
        return u

    def _pg_cred_target(self, host: str, user: str) -> str:
        clean_h = re.sub(r"[^A-Za-z0-9_.-]", "_", (host or "").strip() or "localhost")
        clean_u = re.sub(r"[^A-Za-z0-9_.-]", "_", (user or "").strip().lower() or "postgres")
        return f"SokoIur_PostgreSQL:{clean_h}:{clean_u}"

    def _lese_netz_cp_mit_fallback(self, lokal_cp) -> tuple[Any, bool]:
        netz_datei = self._netz_siu_path()
        kandidaten = [netz_datei]
        if self.siu.netz_siu_path not in kandidaten:
            kandidaten.append(self.siu.netz_siu_path)

        for cand in kandidaten:
            try:
                if str(cand.parent) not in ("", ".") and cand.exists() and cand.is_file():
                    cp_netz = read_ini_safe(cand)
                    for sec in self._NETZ_PUFFER_SEKTIONEN:
                        puf_sec = f"NetzAusstehend_{sec}"
                        if lokal_cp.has_section(puf_sec):
                            if not cp_netz.has_section(sec):
                                cp_netz.add_section(sec)
                            for k, v in lokal_cp.items(puf_sec):
                                cp_netz.set(sec, k, v)
                    return cp_netz, True
            except OSError:
                continue

        cp_fallback = read_ini_safe(Path("__nicht_vorhanden_offline__.siu"))
        for sec in self._NETZ_PUFFER_SEKTIONEN:
            puf_sec = f"NetzAusstehend_{sec}"
            if lokal_cp.has_section(puf_sec):
                cp_fallback.add_section(sec)
                for k, v in lokal_cp.items(puf_sec):
                    cp_fallback.set(sec, k, v)
        return cp_fallback, False

    def _puffer_netz_in_lokal_siu(self, lokal_cp, daten: dict[str, dict[str, str]]) -> None:
        for sec, kv in daten.items():
            puf_sec = f"NetzAusstehend_{sec}"
            if not lokal_cp.has_section(puf_sec):
                lokal_cp.add_section(puf_sec)
            for k, v in kv.items():
                lokal_cp.set(puf_sec, k, v)

    def _bereinige_netz_puffer_in_lokal_siu(self, lokal_cp) -> None:
        for sec in self._NETZ_PUFFER_SEKTIONEN:
            puf_sec = f"NetzAusstehend_{sec}"
            if lokal_cp.has_section(puf_sec):
                lokal_cp.remove_section(puf_sec)

    def _pruefe_netz_und_pg_getrennt(self) -> tuple[bool, str, bool, str]:
        netz_dir = Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz))
        netz_ok = False
        netz_msg = f"Netzpfad offline ({netz_dir})"
        try:
            if str(netz_dir) not in ("", ".") and netz_dir.exists() and netz_dir.is_dir():
                netz_ok = True
                netz_msg = f"Netzpfad online ({netz_dir})"
        except OSError as exc:
            netz_msg = f"Netzpfad offline ({exc})"

        pg_ok = False
        pg_msg = "PostgreSQL offline"
        cfg = self._aktuelle_db_cfg_aus_ui()
        if cfg is None:
            pg_msg = "PostgreSQL-Port ungültig"
        elif not cfg.pg_host:
            pg_msg = "PostgreSQL-Host nicht gesetzt"
        elif psycopg is not None:
            try:
                with psycopg.connect(**self._pg_connect_kwargs(cfg, cfg.pg_dbname or "postgres")):
                    pg_ok = True
                    pg_msg = f"PostgreSQL online ({cfg.pg_host}:{cfg.pg_port}, user={cfg.pg_user})"
            except Exception as exc_pg:
                pg_msg = f"PostgreSQL offline ({exc_pg})"
        return netz_ok, netz_msg, pg_ok, pg_msg

    def _datei_waehlen(self, target_var: tk.StringVar, title: str, filetypes: list[tuple[str, str]]) -> None:
        current = target_var.get().strip()
        init_dir = str(Path(current).parent) if current and Path(current).parent.exists() else None
        chosen = filedialog.askopenfilename(initialdir=init_dir, title=title, filetypes=filetypes)
        if chosen:
            target_var.set(chosen)

    def _freefilesync_jetzt_starten(self) -> None:
        ok, msg = starte_freefilesync_spiegelung(
            self.var_netz_spiegel_ffs_exe.get(),
            self.var_netz_spiegel_batch.get(),
            warten=False,
        )
        self._log(f"[FreeFileSync] {msg}")
        if not ok:
            messagebox.showwarning("FreeFileSync", msg)

    def _rueckspiegelung_wenn_beides_online(self, interaktiv: bool = True) -> None:
        netz_ok, netz_msg, pg_ok, pg_msg = self._pruefe_netz_und_pg_getrennt()
        if hasattr(self, "var_online_zustand"):
            self.var_online_zustand.set(f"{netz_msg} | {pg_msg}")

        lokal_cp = read_ini_safe(self.lokal_siu_path)
        ns_cfg = lese_arbeitsplatz_netz_spiegel_aus_lokal_ini(lokal_cp)
        abfrage_aktiv = bool(ns_cfg.get("abfrage_vor_rueckspiegelung", False)) or bool(
            getattr(self, "var_netz_spiegel_abfrage_vor_rueck", tk.BooleanVar(value=False)).get()
        )
        abgelehnt_in_phase = bool(ns_cfg.get("rueckspiegel_abgelehnt_in_phase", False))

        beides_online = bool(netz_ok and pg_ok)

        if not beides_online:
            if abgelehnt_in_phase:
                schreibe_arbeitsplatz_netz_spiegel_in_lokal_ini(
                    lokal_cp,
                    aktiv=bool(ns_cfg["aktiv"]),
                    spiegel_ordner=str(ns_cfg["spiegel_ordner"]),
                    ffs_exe=str(ns_cfg["ffs_exe"]),
                    batch_datei=str(ns_cfg["batch_datei"]),
                    auto_rueckspiegelung=bool(ns_cfg["auto_rueckspiegelung"]),
                    abfrage_vor_rueckspiegelung=abfrage_aktiv,
                    rueckspiegel_abgelehnt_in_phase=False,
                )
                write_ini_cp1252(self.lokal_siu_path, lokal_cp)
            return

        hat_netz_puffer = any(lokal_cp.has_section(f"NetzAusstehend_{s}") for s in self._NETZ_PUFFER_SEKTIONEN)
        rueck_offen = (
            bool(ns_cfg["rueckspiegel_ausstehend"])
            or hat_netz_puffer
            or (get_ini_ci(lokal_cp, "Offline", "SyncAusstehend", "0") == "1")
        )

        datei_sync_moeglich = bool(ns_cfg["aktiv"]) and bool(str(ns_cfg["batch_datei"]).strip())
        if abfrage_aktiv and datei_sync_moeglich and not abgelehnt_in_phase:
            antwort_dateien = messagebox.askyesno(
                "Netzwerkdateien synchronisieren?",
                "Die Verbindung zum Netzwerk und zu PostgreSQL ist wieder hergestellt.\n\n"
                "Jetzt die Netzwerkdateien synchronisieren?\n"
                "(Bei 'Nein' erfolgt die nächste Abfrage erst wieder nach einem erneuten Offline-Wechsel und Wieder-Onlinegehen.)",
            )
            if not antwort_dateien:
                schreibe_arbeitsplatz_netz_spiegel_in_lokal_ini(
                    lokal_cp,
                    aktiv=bool(ns_cfg["aktiv"]),
                    spiegel_ordner=str(ns_cfg["spiegel_ordner"]),
                    ffs_exe=str(ns_cfg["ffs_exe"]),
                    batch_datei=str(ns_cfg["batch_datei"]),
                    auto_rueckspiegelung=bool(ns_cfg["auto_rueckspiegelung"]),
                    abfrage_vor_rueckspiegelung=True,
                    rueckspiegel_abgelehnt_in_phase=True,
                )
                write_ini_cp1252(self.lokal_siu_path, lokal_cp)
                self._log("[Rückspiegelung] Synchronisation der Netzwerkdateien abgelehnt – erneute Abfrage erst nach Offline->Online.")
                return

            ok_ffs, msg_ffs = starte_freefilesync_spiegelung(
                str(ns_cfg["ffs_exe"]), str(ns_cfg["batch_datei"]), warten=True
            )
            self._log(f"[Rückspiegelung FreeFileSync] {msg_ffs}")
            if not ok_ffs:
                messagebox.showwarning("FreeFileSync-Rückspiegelung", msg_ffs)
                return
            schreibe_arbeitsplatz_netz_spiegel_in_lokal_ini(
                lokal_cp,
                aktiv=bool(ns_cfg["aktiv"]),
                spiegel_ordner=str(ns_cfg["spiegel_ordner"]),
                ffs_exe=str(ns_cfg["ffs_exe"]),
                batch_datei=str(ns_cfg["batch_datei"]),
                auto_rueckspiegelung=bool(ns_cfg["auto_rueckspiegelung"]),
                abfrage_vor_rueckspiegelung=True,
                rueckspiegel_abgelehnt_in_phase=False,
            )
            write_ini_cp1252(self.lokal_siu_path, lokal_cp)

        if not rueck_offen:
            return

        if interaktiv and not bool(ns_cfg["auto_rueckspiegelung"]) and not (abfrage_aktiv and datei_sync_moeglich):
            if not messagebox.askyesno(
                "Rückspiegelung ausstehend (Netz & PostgreSQL wieder online)",
                "Sowohl das Netzwerklaufwerk als auch PostgreSQL sind wieder erreichbar.\n"
                "Es liegen noch lokale Offline-/Spiegeländerungen vor.\n\n"
                "Möchten Sie die Konfigurationen, FreeFileSync-Dateien und Datenbankbestände jetzt ins Livesystem zurückspiegeln?",
            ):
                return

        netz_file = self._netz_siu_path()
        if hat_netz_puffer:
            netz_cp = read_ini_safe(netz_file)
            for sec in self._NETZ_PUFFER_SEKTIONEN:
                puf_sec = f"NetzAusstehend_{sec}"
                if lokal_cp.has_section(puf_sec):
                    if not netz_cp.has_section(sec):
                        netz_cp.add_section(sec)
                    for k, v in lokal_cp.items(puf_sec):
                        netz_cp.set(sec, k, v)
            write_ini_cp1252(netz_file, netz_cp)
            self._bereinige_netz_puffer_in_lokal_siu(lokal_cp)
            self._log(f"[Rückspiegelung] Gepufferte Einstellungen nach {netz_file} zurückgeschrieben.")

        if datei_sync_moeglich and not abfrage_aktiv:
            ok_ffs, msg_ffs = starte_freefilesync_spiegelung(
                str(ns_cfg["ffs_exe"]), str(ns_cfg["batch_datei"]), warten=True
            )
            self._log(f"[Rückspiegelung FreeFileSync] {msg_ffs}")
            if not ok_ffs:
                messagebox.showwarning("FreeFileSync-Rückspiegelung", msg_ffs)
                return

        schreibe_arbeitsplatz_netz_spiegel_in_lokal_ini(
            lokal_cp,
            aktiv=bool(ns_cfg["aktiv"]),
            spiegel_ordner=str(ns_cfg["spiegel_ordner"]),
            ffs_exe=str(ns_cfg["ffs_exe"]),
            batch_datei=str(ns_cfg["batch_datei"]),
            auto_rueckspiegelung=bool(ns_cfg["auto_rueckspiegelung"]),
            abfrage_vor_rueckspiegelung=abfrage_aktiv,
            rueckspiegel_ausstehend=False,
            rueckspiegel_abgelehnt_in_phase=False,
        )
        write_ini_cp1252(self.lokal_siu_path, lokal_cp)
        self._log("[Rückspiegelung] Alle ausstehenden Offline-Änderungen erfolgreich ins Livesystem zurückgespiegelt.")
        self._daten_laden_schnell()

    def _daten_laden_schnell(self) -> None:
        try:
            self.siu.reload()
        except Exception:
            pass
        lokal_cp = read_ini_safe(self.lokal_siu_path)

        netz_val = get_ini_ci(lokal_cp, "Pfade", "Netz", str(self.siu.pfad_netz))
        prog_val = get_ini_ci(lokal_cp, "Pfade", "Prog", str(self.siu.pfad_prog))
        off_pfad_val = get_ini_ci(lokal_cp, "Pfade", "Offline", str(self.siu.pfad_offline))

        self.var_pfad_netz.set(netz_val)
        self.var_pfad_prog.set(prog_val)
        self.var_pfad_offline.set(off_pfad_val)

        netz_cp, netz_online = self._lese_netz_cp_mit_fallback(lokal_cp)
        bkp_pfad_val = get_ini_ci(lokal_cp, "Pfade", "Backup", "") or get_ini_ci(netz_cp, "Pfade", "Backup", "")
        self.var_pfad_backup.set(bkp_pfad_val)
        self.var_offline_aktiv.set(get_ini_ci(lokal_cp, "Offline", "Offline", "0") == "1")
        self.var_offline_sync.set(get_ini_ci(lokal_cp, "Offline", "SyncAusstehend", "0") == "1")

        ns_cfg = lese_arbeitsplatz_netz_spiegel_aus_lokal_ini(
            lokal_cp, default_spiegel_ordner=self.siu.pfad_lokal / "NetzSpiegel"
        )
        self.var_netz_spiegel_aktiv.set(bool(ns_cfg["aktiv"]))
        self.var_netz_spiegel_ordner.set(str(ns_cfg["spiegel_ordner"]))
        self.var_netz_spiegel_ffs_exe.set(str(ns_cfg["ffs_exe"]))
        self.var_netz_spiegel_batch.set(str(ns_cfg["batch_datei"]))
        self.var_netz_spiegel_auto_rueck.set(bool(ns_cfg["auto_rueckspiegelung"]))
        self.var_netz_spiegel_abfrage_vor_rueck.set(bool(ns_cfg.get("abfrage_vor_rueckspiegelung", False)))

        self.var_font_family.set(get_ini_ci(lokal_cp, "AdressDarstellung", "Schriftart", "Segoe UI") or "Segoe UI")
        self.var_font_size.set(get_int_flexible(lokal_cp, "AdressDarstellung", "Schriftgroesse", 10))
        self.var_field_ipady.set(get_int_flexible(lokal_cp, "AdressDarstellung", "FeldHoehe", 2))

        aktiv_geladen, salt_geladen, hash_geladen = self._lese_konfig_sicherheit(lokal_cp, netz_cp)
        self.konfig_pw_aktiv = aktiv_geladen
        self.konfig_pw_salt = salt_geladen
        self.konfig_pw_hash = hash_geladen
        self.var_konfig_pw_aktiv.set(self.konfig_pw_aktiv)

        def _get_n_or_l(sec: str, opt: str, fb: str = "") -> str:
            v = get_ini_ci(netz_cp, sec, opt, "")
            return v if v != "" else get_ini_ci(lokal_cp, sec, opt, fb)

        backend_raw = _get_n_or_l("Datenbank", "Backend", "postgres").lower()
        self.var_db_backend.set("postgres" if backend_raw in ("postgres", "postgresql", "pg") else "mdb")
        spiegel_aktiv = _get_n_or_l("Datenbank", "MdbSpiegelAktiv", "1").strip() == "1"
        self.var_mdb_spiegel.set(spiegel_aktiv)

        wv_spiegel_raw = _get_n_or_l("Datenbank", "WiedervorlagenMdbSpiegelAktiv", "").strip()
        if wv_spiegel_raw == "":
            self.var_wv_mdb_spiegel.set(spiegel_aktiv)
        else:
            self.var_wv_mdb_spiegel.set(wv_spiegel_raw == "1")

        pg_host_val = _get_n_or_l("PostgreSQL", "Host", "")
        pg_user_val = _get_n_or_l("PostgreSQL", "Benutzer", "")
        raw_pg_pw = _get_n_or_l("PostgreSQL", "Passwort", "")
        pg_cred_tgt = _get_n_or_l("PostgreSQL", "CredTarget", "") or self._pg_cred_target(pg_host_val, pg_user_val)

        user_lc = get_ini_ci(netz_cp, "PostgreSQL", "BenutzerKleinschreibung", "1").strip() == "1"
        self.var_pg_user_lowercase.set(user_lc)

        self.var_pg_host.set(pg_host_val)
        self.var_pg_port.set(_get_n_or_l("PostgreSQL", "Port", "5432") or "5432")
        self.var_pg_db.set(_get_n_or_l("PostgreSQL", "Datenbank", "sokoiur_adressen") or "sokoiur_adressen")
        self.var_pg_fibu_db.set(_get_n_or_l("PostgreSQL", "FibuDatenbank", ""))
        self.var_pg_fristen_db.set(_get_n_or_l("PostgreSQL", "FristenDatenbank", ""))
        self.var_pg_user.set(pg_user_val.lower() if (user_lc and pg_user_val) else pg_user_val)
        self.var_pg_pw.set(resolve_pg_password(raw_pg_pw, cred_target=pg_cred_tgt))
        self.var_pg_pw_verschluesseln.set(
            raw_pg_pw.startswith(DpapiSecretStore.PREFIX)
            or get_ini_ci(netz_cp, "PostgreSQL", "PasswortVerschluesselt", "1").strip() == "1"
        )
        self.var_pg_ssl.set(_get_n_or_l("PostgreSQL", "SslMode", "prefer") or "prefer")

        spiegel_cfg = lese_spiegel_konfig_aus_ini(netz_cp)
        self.var_spiegel_intervall.set(str(spiegel_cfg["intervall_sek"]))
        self.var_spiegel_debounce.set(str(spiegel_cfg["debounce_sek"]))
        self.var_spiegel_log_tage.set(str(spiegel_cfg["log_tage"]))
        self.var_spiegel_arbeitsplaetze.set(str(spiegel_cfg["arbeitsplaetze"]))
        self.var_spiegel_ping_intervall.set(str(spiegel_cfg["ping_intervall_sek"]))
        self.var_spiegel_daemon_pfad.set(str(self._ermittle_spiegel_daemon_pfad()))

        self.var_mod_akte.set(_get_n_or_l("Module", "Akte", "aktiv") or "aktiv")
        self.var_mod_zentrale.set(_get_n_or_l("Module", "Zentrale", "aktiv") or "aktiv")
        self.var_mod_fibuea.set(_get_n_or_l("Module", "FibuEA", "aktiv") or "aktiv")
        self.var_mod_fristen.set(_get_n_or_l("Module", "Fristen", "aktiv") or "aktiv")
        self.var_mod_extra.set(_get_n_or_l("Module", "ZusatzModule", ""))
        self.var_fristen_notizen_dir.set(_get_n_or_l("Fristen", "NotizenOrdner", r"Akten\Notizen") or r"Akten\Notizen")

        nc_cp = read_ini_safe(self.sync_siu_path)
        self.var_nc_url.set(get_ini_ci(nc_cp, "Nextcloud", "NextcloudUrl", ""))
        self.var_nc_user.set(get_ini_ci(nc_cp, "Nextcloud", "Benutzer", ""))
        self.var_carddav_url.set(get_ini_ci(nc_cp, "Nextcloud", "CardDavUrl", ""))
        self.var_sync_dir.set(get_ini_ci(nc_cp, "Sync", "Richtung", "BIDIREKTIONAL") or "BIDIREKTIONAL")
        self.var_auto_sync.set(get_ini_ci(nc_cp, "Sync", "AutoSyncStart", "0") == "1")
        self.var_prog_pw_aktiv.set(get_ini_ci(nc_cp, "Sicherheit", "ProgrammpasswortAktiv", "0") == "1")

        if not netz_online:
            self._log(f"[Hinweis] Netzwerkpfad '{self._netz_siu_path()}' nicht erreichbar – lokaler Puffer aktiv.")
        self._aktualisiere_komponenten_pfade_tabelle()
        self._tb_bridge_status_aktualisieren()

    def _daten_laden(self) -> None:
        self._daten_laden_schnell()
        self._aktualisiere_nc_app_pw_status_async()
        self._aktualisiere_datenbank_uebersicht()
        self._rueckspiegelung_wenn_beides_online(interaktiv=True)

    def _alle_speichern(self) -> None:
        netz_dir = self.var_pfad_netz.get().strip()
        prog_dir = self.var_pfad_prog.get().strip()
        off_dir = self.var_pfad_offline.get().strip()
        bkp_dir = self.var_pfad_backup.get().strip()

        if self.var_nc_url.get().strip() and not self.var_nc_url.get().strip().lower().startswith("https://"):
            messagebox.showwarning("Sicherheitshinweis", "Die Nextcloud-URL muss mit https:// beginnen.")
            return

        gewuenscht_aktiv = bool(self.var_konfig_pw_aktiv.get())
        pw_neu = self.var_konfig_pw_neu.get()
        pw_best = self.var_konfig_pw_bestaetigen.get()

        if pw_neu or pw_best:
            if pw_neu != pw_best:
                messagebox.showwarning("Passwort stimmt nicht überein", "Das neue Passwort und die Bestätigung stimmen nicht überein.")
                return
            if len(pw_neu) < 4:
                messagebox.showwarning("Passwort zu kurz", "Das Konfigurationspasswort muss mindestens 4 Zeichen lang sein.")
                return
            salt_b64, hash_b64 = ProgramPasswordCrypto.hash_program_password(pw_neu)
            self.konfig_pw_salt = salt_b64
            self.konfig_pw_hash = hash_b64
            self.konfig_pw_aktiv = True
            self.var_konfig_pw_aktiv.set(True)
        elif gewuenscht_aktiv and not (self.konfig_pw_salt and self.konfig_pw_hash):
            messagebox.showwarning(
                "Passwort fehlt",
                "Bitte geben Sie ein neues Konfigurationspasswort ein, um den Schutz zu aktivieren.",
            )
            return
        elif not gewuenscht_aktiv and self.konfig_pw_aktiv:
            aktuelles_pw = self._frage_konfig_passwort(
                title="Passwortschutz deaktivieren",
                prompt="Bitte geben Sie das aktuelle Konfigurationspasswort ein, um den Schutz zu deaktivieren:",
            )
            if aktuelles_pw is None or not ProgramPasswordCrypto.verify_program_password(
                aktuelles_pw, self.konfig_pw_salt, self.konfig_pw_hash
            ):
                messagebox.showerror("Passwort falsch", "Der Passwortschutz wurde nicht deaktiviert.")
                self.var_konfig_pw_aktiv.set(True)
                return
            self.konfig_pw_aktiv = False
            self.konfig_pw_salt = ""
            self.konfig_pw_hash = ""
        else:
            self.konfig_pw_aktiv = gewuenscht_aktiv

        try:
            netz_file = self._netz_siu_path()
            netz_verfuegbar = False
            try:
                if str(netz_file.parent) not in ("", "."):
                    netz_file.parent.mkdir(parents=True, exist_ok=True)
                    netz_verfuegbar = netz_file.parent.exists() and netz_file.parent.is_dir()
            except OSError:
                netz_verfuegbar = False

            lokal_cp = read_ini_safe(self.lokal_siu_path)
            if not lokal_cp.has_section("Pfade"):
                lokal_cp.add_section("Pfade")
            if netz_dir:
                lokal_cp.set("Pfade", "Netz", netz_dir)
            if prog_dir:
                lokal_cp.set("Pfade", "Prog", prog_dir)
            if off_dir:
                lokal_cp.set("Pfade", "Offline", off_dir)
            lokal_cp.set("Pfade", "Backup", bkp_dir)

            if not lokal_cp.has_section("Offline"):
                lokal_cp.add_section("Offline")
            lokal_cp.set("Offline", "Offline", "1" if self.var_offline_aktiv.get() else "0")
            lokal_cp.set("Offline", "SyncAusstehend", "1" if self.var_offline_sync.get() else "0")

            if not lokal_cp.has_section("AdressDarstellung"):
                lokal_cp.add_section("AdressDarstellung")
            lokal_cp.set("AdressDarstellung", "Schriftart", self.var_font_family.get().strip() or "Segoe UI")
            lokal_cp.set("AdressDarstellung", "Schriftgroesse", str(int(self.var_font_size.get())))
            lokal_cp.set("AdressDarstellung", "FeldHoehe", str(int(self.var_field_ipady.get())))

            try:
                sp_int = max(1, int(self.var_spiegel_intervall.get().strip() or "10"))
            except ValueError:
                sp_int = 10
            try:
                sp_deb = max(0, int(self.var_spiegel_debounce.get().strip() or "1"))
            except ValueError:
                sp_deb = 1
            try:
                sp_tage = max(1, int(self.var_spiegel_log_tage.get().strip() or str(AKTEN_LOG_AUFBEWAHRUNG_TAGE)))
            except ValueError:
                sp_tage = AKTEN_LOG_AUFBEWAHRUNG_TAGE
            try:
                sp_ping = max(10, int(self.var_spiegel_ping_intervall.get().strip() or "300"))
            except ValueError:
                sp_ping = 300
            sp_ap = normalisiere_arbeitsplatz_liste(self.var_spiegel_arbeitsplaetze.get())
            self.var_spiegel_arbeitsplaetze.set(sp_ap)

            pg_host_clean = self.var_pg_host.get().strip()
            pg_user_clean = self._pg_effective_username()
            self.var_pg_user.set(pg_user_clean)
            pg_pw_plain = self.var_pg_pw.get()
            pg_cred_tgt = self._pg_cred_target(pg_host_clean, pg_user_clean)

            pg_pw_stored = (
                DpapiSecretStore.protect(pg_pw_plain)
                if (self.var_pg_pw_verschluesseln.get() and pg_pw_plain)
                else pg_pw_plain
            )

            netz_payload: dict[str, dict[str, str]] = {
                "Datenbank": {
                    "Backend": self.var_db_backend.get().strip() or "postgres",
                    "MdbSpiegelAktiv": "1" if self.var_mdb_spiegel.get() else "0",
                    "WiedervorlagenMdbSpiegelAktiv": "1" if self.var_wv_mdb_spiegel.get() else "0",
                },
                "PostgreSQL": {
                    "Host": pg_host_clean,
                    "Port": self.var_pg_port.get().strip() or "5432",
                    "Datenbank": self.var_pg_db.get().strip() or "sokoiur_adressen",
                    "FibuDatenbank": self.var_pg_fibu_db.get().strip(),
                    "FristenDatenbank": self.var_pg_fristen_db.get().strip(),
                    "Benutzer": pg_user_clean,
                    "BenutzerKleinschreibung": "1" if self.var_pg_user_lowercase.get() else "0",
                    "Passwort": pg_pw_stored,
                    "PasswortVerschluesselt": "1" if self.var_pg_pw_verschluesseln.get() else "0",
                    "CredTarget": pg_cred_tgt,
                    "SslMode": self.var_pg_ssl.get().strip() or "prefer",
                },
                "AktenSpiegel": {
                    "IntervallSek": str(sp_int),
                    "DebounceSek": str(sp_deb),
                    "LogTage": str(sp_tage),
                    "Arbeitsplaetze": sp_ap,
                    "PingIntervallSek": str(sp_ping),
                },
                "Module": {
                    "Akte": self.var_mod_akte.get().strip() or "aktiv",
                    "Zentrale": self.var_mod_zentrale.get().strip() or "aktiv",
                    "FibuEA": self.var_mod_fibuea.get().strip() or "aktiv",
                    "Fristen": self.var_mod_fristen.get().strip() or "aktiv",
                    "ZusatzModule": self.var_mod_extra.get().strip(),
                },
                "Fristen": {
                    "NotizenOrdner": self.var_fristen_notizen_dir.get().strip() or r"Akten\Notizen",
                },
            }

            if netz_verfuegbar:
                try:
                    netz_cp = read_ini_safe(netz_file)
                    for sec, kv_map in netz_payload.items():
                        if not netz_cp.has_section(sec):
                            netz_cp.add_section(sec)
                        for k, v in kv_map.items():
                            netz_cp.set(sec, k, v)
                    if not get_ini_ci(netz_cp, "Fristen", "StandardTypen", ""):
                        netz_cp.set(
                            "Fristen",
                            "StandardTypen",
                            "Abrechnen,Posteingang,Notfrist,Sonstiges,Vorfrist,Wiedervorlage,Zahlung",
                        )
                    if not netz_cp.has_section("KonfigSicherheit"):
                        netz_cp.add_section("KonfigSicherheit")
                    netz_cp.set("KonfigSicherheit", "PasswortAktiv", "1" if self.konfig_pw_aktiv else "0")
                    netz_cp.set("KonfigSicherheit", "Salt", self.konfig_pw_salt)
                    netz_cp.set("KonfigSicherheit", "Hash", self.konfig_pw_hash)
                    write_ini_cp1252(netz_file, netz_cp)
                    self._bereinige_netz_puffer_in_lokal_siu(lokal_cp)
                    if lokal_cp.has_section("KonfigSicherheit"):
                        lokal_cp.remove_section("KonfigSicherheit")
                except OSError as exc_netz_write:
                    netz_verfuegbar = False
                    self._puffer_netz_in_lokal_siu(lokal_cp, netz_payload)
                    self._log(f"[Warnung] netz.siu konnte nicht geschrieben werden ({exc_netz_write}) – lokal gepuffert.")

            if not netz_verfuegbar:
                self._puffer_netz_in_lokal_siu(lokal_cp, netz_payload)
                if not lokal_cp.has_section("KonfigSicherheit"):
                    lokal_cp.add_section("KonfigSicherheit")
                lokal_cp.set("KonfigSicherheit", "PasswortAktiv", "1" if self.konfig_pw_aktiv else "0")
                lokal_cp.set("KonfigSicherheit", "Salt", self.konfig_pw_salt)
                lokal_cp.set("KonfigSicherheit", "Hash", self.konfig_pw_hash)

            netz_ok, _, pg_ok, _ = self._pruefe_netz_und_pg_getrennt()
            rueckspiegel_noetig = (not netz_verfuegbar) or (not netz_ok) or (not pg_ok)
            schreibe_arbeitsplatz_netz_spiegel_in_lokal_ini(
                lokal_cp,
                aktiv=bool(self.var_netz_spiegel_aktiv.get()),
                spiegel_ordner=self.var_netz_spiegel_ordner.get(),
                ffs_exe=self.var_netz_spiegel_ffs_exe.get(),
                batch_datei=self.var_netz_spiegel_batch.get(),
                auto_rueckspiegelung=bool(self.var_netz_spiegel_auto_rueck.get()),
                abfrage_vor_rueckspiegelung=bool(self.var_netz_spiegel_abfrage_vor_rueck.get()),
                rueckspiegel_ausstehend=True if rueckspiegel_noetig else None,
            )

            write_ini_cp1252(self.lokal_siu_path, lokal_cp)

            nc_cp = read_ini_safe(self.sync_siu_path)
            for sec in ("Nextcloud", "Sync", "Sicherheit"):
                if not nc_cp.has_section(sec):
                    nc_cp.add_section(sec)
            nc_user = self.var_nc_user.get().strip()
            old_target = get_ini_ci(nc_cp, "Nextcloud", "CredTarget", "")
            target_cred = self._cred_target_for_user(nc_user)

            nc_cp.set("Nextcloud", "NextcloudUrl", self.var_nc_url.get().strip())
            nc_cp.set("Nextcloud", "Benutzer", nc_user)
            nc_cp.set("Nextcloud", "CardDavUrl", self.var_carddav_url.get().strip())
            nc_cp.set("Nextcloud", "CredTarget", target_cred)
            nc_cp.set("Sync", "Richtung", self.var_sync_dir.get().strip() or "BIDIREKTIONAL")
            nc_cp.set("Sync", "AutoSyncStart", "1" if self.var_auto_sync.get() else "0")

            salt_b64 = get_ini_ci(nc_cp, "Sicherheit", "Salt", "")
            hash_b64 = get_ini_ci(nc_cp, "Sicherheit", "Hash", "")
            enc_tok = get_ini_ci(nc_cp, "Sicherheit", "AppPasswortEnc", "")

            prog_pw_neu = self.var_prog_pw_neu.get().strip()
            if prog_pw_neu:
                salt_b64, hash_b64 = ProgramPasswordCrypto.hash_program_password(prog_pw_neu)
                self.var_prog_pw_aktiv.set(True)

            app_pw_neu = self.var_nc_app_pw.get().strip()
            existing_secret = WinCredentialStore.read_secret(old_target) or WinCredentialStore.read_secret(target_cred)
            effective_secret = app_pw_neu or existing_secret

            if self.var_prog_pw_aktiv.get() and prog_pw_neu:
                enc_tok = ProgramPasswordCrypto.encrypt_with_program_password(effective_secret, prog_pw_neu)
            elif self.var_prog_pw_aktiv.get() and not enc_tok:
                messagebox.showwarning(
                    "Sync-Programmpasswort erforderlich",
                    "Für die verschlüsselte Ablage des neuen App-Passworts bitte auch das Sync-Programmpasswort eintragen.",
                )

            nc_cp.set("Sicherheit", "ProgrammpasswortAktiv", "1" if self.var_prog_pw_aktiv.get() else "0")
            nc_cp.set("Sicherheit", "Salt", salt_b64)
            nc_cp.set("Sicherheit", "Hash", hash_b64)
            nc_cp.set("Sicherheit", "AppPasswortEnc", enc_tok)
            write_ini_cp1252(self.sync_siu_path, nc_cp)

            self.var_nc_app_pw.set("")
            self.var_prog_pw_neu.set("")
            self.var_konfig_pw_neu.set("")
            self.var_konfig_pw_bestaetigen.set("")
            self._aktualisiere_nc_app_pw_status_async()
            self._aktualisiere_datenbank_uebersicht()
            self._aktualisiere_komponenten_pfade_tabelle()
            self._tb_bridge_status_aktualisieren()

            if netz_verfuegbar and pg_ok:
                self._log(f"Alle Konfigurationen in {netz_file} und {self.lokal_siu_path} gespeichert (PG-Benutzer: {pg_user_clean}).")
                messagebox.showinfo("Gespeichert", "Die Konfiguration wurde vollständig gespeichert.")
            elif not netz_verfuegbar and pg_ok:
                self._log(f"[Offline-Fall 1] Netzpfad nicht erreichbar – netz.siu-Werte lokal in {self.lokal_siu_path} gepuffert (PostgreSQL online).")
                messagebox.showwarning(
                    "Gespeichert (Netzwerklaufwerk offline)",
                    f"Das Netzwerklaufwerk ({netz_file.parent}) ist derzeit nicht erreichbar.\n"
                    f"Alle Datenbank- und Arbeitsplatz-Einstellungen wurden lokal in '{self.lokal_siu_path}' gesichert "
                    f"und werden automatisch nach 'netz.siu' zurückgespiegelt, sobald das Netzwerklaufwerk wieder verfügbar ist.",
                )
            elif netz_verfuegbar and not pg_ok:
                self._log(f"[Offline-Fall 2] netz.siu gespeichert (PG-Benutzer: {pg_user_clean}), aber PostgreSQL ist offline – Rückspiegelung vorgemerkt.")
                messagebox.showwarning(
                    "Gespeichert (PostgreSQL offline)",
                    f"Die Einstellungen wurden in '{netz_file}' gespeichert (PostgreSQL-Benutzer: {pg_user_clean}).\n"
                    f"PostgreSQL ist derzeit nicht erreichbar – ausstehende Daten werden zurückgespiegelt, sobald PostgreSQL wieder online ist.",
                )
            else:
                self._log(f"[Offline-Fall 3] Netzwerklaufwerk UND PostgreSQL offline – lokal in {self.lokal_siu_path} gesichert.")
                messagebox.showwarning(
                    "Gespeichert (Netz & PostgreSQL offline)",
                    f"Weder das Netzwerklaufwerk noch PostgreSQL sind derzeit erreichbar.\n"
                    f"Alle Einstellungen wurden lokal in '{self.lokal_siu_path}' gespeichert und werden zurückgespiegelt, "
                    f"sobald beide wieder online sind.",
                )
        except Exception as exc:
            self._log(f"[Fehler] Speichern fehlgeschlagen: {exc}")
            messagebox.showerror("Fehler beim Speichern", str(exc))

    def _pg_connect_kwargs(self, cfg: DbConfig, dbname: str) -> dict[str, object]:
        return {
            "host": cfg.pg_host,
            "port": cfg.pg_port,
            "dbname": dbname,
            "user": self._pg_effective_username(cfg.pg_user),
            "password": cfg.pg_password,
            "sslmode": cfg.pg_sslmode or "prefer",
            "connect_timeout": 10,
        }

    def _aktuelle_db_cfg_aus_ui(self) -> DbConfig | None:
        try:
            port_val = int(self.var_pg_port.get().strip() or "5432")
        except ValueError:
            return None
        return DbConfig(
            backend=self.var_db_backend.get().strip() or "postgres",
            mdb_spiegel_aktiv=bool(self.var_mdb_spiegel.get()),
            pg_host=self.var_pg_host.get().strip(),
            pg_port=port_val,
            pg_dbname=self.var_pg_db.get().strip() or "sokoiur_adressen",
            pg_user=self._pg_effective_username(),
            pg_password=self.var_pg_pw.get(),
            pg_sslmode=self.var_pg_ssl.get().strip() or "prefer",
        )

    def _effektive_fibu_pg_db(self, cfg: DbConfig) -> str:
        override = self.var_pg_fibu_db.get().strip() if hasattr(self, "var_pg_fibu_db") else ""
        return override or cfg.pg_dbname or "sokoiur_adressen"

    def _effektive_fristen_pg_db(self, cfg: DbConfig) -> str:
        override = self.var_pg_fristen_db.get().strip() if hasattr(self, "var_pg_fristen_db") else ""
        return override or cfg.pg_dbname or "sokoiur_adressen"

    def _gewaehlte_pg_datenbank_aus_tabelle(self, fallback_db: str) -> str:
        if hasattr(self, "db_tree"):
            sel = self.db_tree.selection()
            if sel:
                vals = self.db_tree.item(sel[0], "values")
                if vals and vals[0] and not str(vals[0]).lower().endswith(".mdb"):
                    raw_name = str(vals[0]).strip()
                    if not raw_name.startswith("└─"):
                        return raw_name
        return fallback_db or "sokoiur_adressen"

    def _gewaehlte_mdb_aus_tabelle(self, netz_dir: Path) -> Path | None:
        if hasattr(self, "db_tree"):
            sel = self.db_tree.selection()
            if sel:
                vals = self.db_tree.item(sel[0], "values")
                if vals:
                    raw_name = str(vals[0]).strip()
                    if raw_name.lower().endswith(".mdb"):
                        cand = netz_dir / raw_name
                        if cand.exists():
                            return cand
                    if len(vals) >= 5 and ".mdb" in str(vals[4]).lower():
                        m = re.search(r"([A-Za-z]:\\[^|]+\.mdb|/[^|]+\.mdb)", str(vals[4]), re.IGNORECASE)
                        if m:
                            p = Path(m.group(1).strip())
                            if p.exists():
                                return p
        return None

    def _zaehle_mdb_tabelle(self, mdb_path: Path, sql_query: str, einheit: str, repo_cfg: DbConfig | None = None) -> tuple[bool, int | None, str]:
        if not mdb_path.exists():
            return False, None, f"Nicht vorhanden ({mdb_path})"
        size_txt = format_bytes(mdb_path.stat().st_size)
        if repo_cfg is not None:
            try:
                rows = AdressRepository(SiuManager(), repo_cfg).lade_alle(order_by="ID")
                return True, len(rows), f"{size_txt} | {mdb_path}"
            except Exception as exc:
                return True, None, f"{size_txt} | Zählung fehlgeschlagen: {exc}"
        if pyodbc is None:
            return True, None, f"{size_txt} | {mdb_path}"
        conn = None
        try:
            conn = _odbc_connect_mdb(mdb_path)
            cur = conn.cursor()
            cur.execute(sql_query)
            cnt = int((cur.fetchone() or [0])[0])
            return True, cnt, f"{size_txt} | {mdb_path}"
        except Exception as exc:
            return True, None, f"{size_txt} | Zählung fehlgeschlagen: {exc}"
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _finde_wv_mdb(self, netz_dir: Path) -> Path:
        for cand in (
            netz_dir / "termine" / "wiedervorlagen.mdb",
            netz_dir / "termine" / "Wiedervorlagen.mdb",
            netz_dir / "wiedervorlagen.mdb",
            netz_dir / "Wiedervorlagen.mdb",
        ):
            if cand.exists():
                return cand
        return netz_dir / "termine" / "wiedervorlagen.mdb"

    def _ermittle_pg_datenbanken_und_counts(self, cfg: DbConfig) -> tuple[bool, str, list[dict[str, str]]]:
        if psycopg is None:
            return False, "Paket 'psycopg' nicht installiert", []
        if not cfg.pg_host:
            return False, "Kein PostgreSQL-Host konfiguriert", []

        fibu_db = self._effektive_fibu_pg_db(cfg)
        fristen_db = self._effektive_fristen_pg_db(cfg)
        probe_dbs = [d for d in (cfg.pg_dbname, fibu_db, fristen_db, "postgres") if d]
        dedup_probes = list(dict.fromkeys(probe_dbs))

        admin_conn = None
        last_err = ""
        for db_try in dedup_probes:
            try:
                admin_conn = psycopg.connect(**self._pg_connect_kwargs(cfg, db_try))
                break
            except Exception as exc:
                last_err = str(exc)

        if admin_conn is None:
            return False, f"Server nicht erreichbar / Auth fehlgeschlagen: {last_err}", []

        result_rows: list[dict[str, str]] = []
        target_db = cfg.pg_dbname or "sokoiur_adressen"

        try:
            with admin_conn:
                with admin_conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT d.datname,
                               pg_catalog.pg_get_userbyid(d.datdba) AS owner_name,
                               pg_catalog.pg_database_size(d.datname) AS size_bytes
                        FROM pg_catalog.pg_database d
                        WHERE d.datistemplate = false
                        ORDER BY d.datname;
                        """
                    )
                    db_entries = cur.fetchall()

            for datname, owner_name, size_bytes in db_entries:
                db_str = str(datname)
                owner_str = str(owner_name or "")
                size_str = format_bytes(size_bytes or 0)

                rollen_tags = [
                    tag
                    for tag, match in (("Adressen", db_str == target_db), ("FibuEA", db_str == fibu_db), ("Fristen", db_str == fristen_db))
                    if match
                ]
                rolle = f"Ziel-DB ({', '.join(rollen_tags)})" if rollen_tags else ("Wartungs-DB" if db_str == "postgres" else "Vorhandene DB")

                tbl_status = "DB vorhanden"
                anzahl_str = "–"
                extra_tables = ""
                sub_tables: list[dict[str, str]] = []
                try:
                    with psycopg.connect(**self._pg_connect_kwargs(cfg, db_str)) as db_conn:
                        with db_conn.cursor() as db_cur:
                            db_cur.execute(
                                """
                                SELECT table_name
                                FROM information_schema.tables
                                WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                                ORDER BY table_name;
                                """
                            )
                            pub_tables = [str(r[0]) for r in db_cur.fetchall()]
                            total_records = 0
                            table_counts: list[tuple[str, int]] = []

                            for t_name in pub_tables:
                                db_cur.execute(sql.SQL("SELECT COUNT(*) FROM public.{}").format(sql.Identifier(t_name)))
                                c_val = int((db_cur.fetchone() or [0])[0])
                                table_counts.append((t_name, c_val))
                                total_records += c_val

                            if table_counts:
                                anzahl_str = f"{total_records} gesamt"
                                tbl_status = f"OK ({len(table_counts)} Tabelle(n))"
                                preview = ", ".join(f"{t}: {c}" for t, c in table_counts[:4])
                                if len(table_counts) > 4:
                                    preview += ", …"
                                extra_tables = f" | {preview}"

                                for t_name, c_val in table_counts:
                                    t_rolle = (
                                        "SQL-Tabelle (FibuEA)"
                                        if t_name == "aktenkonto"
                                        else ("SQL-Tabelle (Fristen)" if t_name == "wiedervorlagen" else "SQL-Tabelle (importiert)")
                                    )
                                    sub_tables.append(
                                        {
                                            "name": f"  └─ public.{t_name}",
                                            "rolle": t_rolle,
                                            "status": "Aktiv in PostgreSQL",
                                            "anzahl": f"{c_val} Datensätze",
                                            "info": f"Datenbank: {db_str}",
                                        }
                                    )
                            else:
                                tbl_status = "Leer (keine Tabellen)"
                except Exception as db_exc:
                    tbl_status = f"Kein Zugriff ({db_exc})"

                result_rows.append(
                    {
                        "name": db_str,
                        "rolle": rolle,
                        "status": tbl_status,
                        "anzahl": anzahl_str,
                        "info": f"Größe: {size_str} | Owner: {owner_str}{extra_tables}",
                    }
                )
                result_rows.extend(sub_tables)
            return True, f"Verbunden mit {cfg.pg_host}:{cfg.pg_port} ({len(result_rows)} Einträge)", result_rows
        finally:
            try:
                admin_conn.close()
            except Exception:
                pass

    def _aktualisiere_datenbank_uebersicht(self) -> None:
        if not hasattr(self, "db_tree") or self._db_refresh_inflight:
            return

        cfg = self._aktuelle_db_cfg_aus_ui()
        if cfg is None:
            if hasattr(self, "db_uebersicht_status_var"):
                self.db_uebersicht_status_var.set("Ungültiger Port – Übersicht konnte nicht geladen werden.")
            return

        self._db_refresh_inflight = True
        if hasattr(self, "db_uebersicht_status_var"):
            self.db_uebersicht_status_var.set("Bestand wird im Hintergrund geprüft...")

        netz_dir = Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz))
        wv_spiegel_on = bool(self.var_wv_mdb_spiegel.get())

        def _worker():
            try:
                mdb_path = netz_dir / "adressen.mdb"
                mdb_exists, mdb_cnt, mdb_detail = self._zaehle_mdb_tabelle(
                    mdb_path, "", "Adressen", repo_cfg=DbConfig(backend="mdb", mdb_spiegel_aktiv=False)
                )
                fibu_path = netz_dir / "fibu" / "Fibu.mdb"
                fibu_exists, fibu_cnt, fibu_detail = self._zaehle_mdb_tabelle(
                    fibu_path, "SELECT COUNT(*) FROM Aktenkonto", "Buchungen"
                )
                wv_path = self._finde_wv_mdb(netz_dir)
                wv_exists, wv_cnt, wv_detail = self._zaehle_mdb_tabelle(
                    wv_path, "SELECT COUNT(*) FROM Wiedervorlagen", "Einträge"
                )

                mdb_rolle = "Erforderlich (Backend/Spiegel)" if (cfg.backend == "mdb" or cfg.mdb_spiegel_aktiv) else "Optional (Spiegel AUS)"
                fibu_rolle = "FibuEA-Spiegel (MDB)" if (cfg.backend == "mdb" or cfg.mdb_spiegel_aktiv) else "Optional (Spiegel AUS)"
                wv_rolle = "Fristen-Spiegel (MDB)" if (cfg.backend == "mdb" or wv_spiegel_on) else "Optional (Spiegel AUS)"

                pg_ok, pg_summary, pg_rows = self._ermittle_pg_datenbanken_und_counts(cfg)
                target_db = cfg.pg_dbname or "sokoiur_adressen"
                found_target = any(r["name"] == target_db for r in pg_rows)

                entries: list[tuple[str, str, str, str, str]] = []
                if cfg.backend == "postgres" and not found_target:
                    entries.append(
                        (
                            target_db,
                            "Erforderliche Ziel-DB",
                            "Fehlt auf Server" if pg_ok else "Nicht prüfbar",
                            "0 Datensätze",
                            f"Host: {cfg.pg_host}:{cfg.pg_port}" if cfg.pg_host else "Host nicht gesetzt",
                        )
                    )

                for r in pg_rows:
                    entries.append((r["name"], r["rolle"], r["status"], r["anzahl"], r["info"]))

                entries.extend(
                    [
                        (
                            "adressen.mdb",
                            mdb_rolle,
                            "Vorhanden" if mdb_exists else "Fehlt",
                            f"{mdb_cnt} Adressen" if mdb_cnt is not None else "–",
                            mdb_detail,
                        ),
                        (
                            "Wiedervorlagen.mdb",
                            wv_rolle,
                            "Vorhanden (Wiedervorlagen)" if wv_exists else "Fehlt",
                            f"{wv_cnt} Einträge" if wv_cnt is not None else "–",
                            wv_detail,
                        ),
                        (
                            r"fibu\Fibu.mdb",
                            fibu_rolle,
                            "Vorhanden (Aktenkonto)" if fibu_exists else "Fehlt",
                            f"{fibu_cnt} Buchungen" if fibu_cnt is not None else "–",
                            fibu_detail,
                        ),
                    ]
                )

                if netz_dir.exists():
                    try:
                        for extra_mdb in sorted(netz_dir.glob("*.mdb")):
                            if extra_mdb.name.lower() in ("adressen.mdb", "wiedervorlagen.mdb"):
                                continue
                            rolle_extra = (
                                "Aktendatenbank (Zentrale)" if extra_mdb.name.lower() == "akten.mdb" else "Modul-MDB (vorhanden)"
                            )
                            status_extra = "Vorhanden (MDB)" if extra_mdb.name.lower() == "akten.mdb" else "Bereit für Import"
                            entries.append(
                                (
                                    extra_mdb.name,
                                    rolle_extra,
                                    status_extra,
                                    "–",
                                    f"{format_bytes(extra_mdb.stat().st_size)} | {extra_mdb}",
                                )
                            )
                    except OSError:
                        pass

                mdb_cnt_txt = f"{mdb_cnt} Adressen" if mdb_cnt is not None else "n/a"
                wv_cnt_txt = f"{wv_cnt} Fristen" if wv_cnt is not None else "n/a"
                fibu_cnt_txt = f"{fibu_cnt} Fibu-Buchungen" if fibu_cnt is not None else "n/a"
                status_txt = f"{pg_summary} | Adressen-MDB: {mdb_cnt_txt} | Fristen-MDB: {wv_cnt_txt} | Fibu-MDB: {fibu_cnt_txt}"

                def _apply():
                    try:
                        if self.root.winfo_exists() and hasattr(self, "db_tree"):
                            for item in self.db_tree.get_children():
                                self.db_tree.delete(item)
                            for vals in entries:
                                self.db_tree.insert("", tk.END, values=vals)
                            if hasattr(self, "db_uebersicht_status_var"):
                                self.db_uebersicht_status_var.set(status_txt)
                    finally:
                        self._db_refresh_inflight = False

                if self.root.winfo_exists():
                    self.root.after(0, _apply)
                else:
                    self._db_refresh_inflight = False
            except Exception:
                self._db_refresh_inflight = False

        threading.Thread(target=_worker, daemon=True).start()

    def _komprimiere_mdb_datei(
        self,
        mdb_path: Path,
        progress_cb: Callable[[str, str, int | None, int | None], None] | None = None,
    ) -> tuple[bool, str]:
        if platform.system() != "Windows":
            return False, "MDB-Komprimierung über DAO ist nur unter Windows verfügbar."
        ldb_path = mdb_path.with_suffix(".ldb")
        if ldb_path.exists():
            return False, f"Sperrdatei '{ldb_path.name}' gefunden – bitte alle Programme schließen, die '{mdb_path.name}' nutzen."

        if progress_cb:
            progress_cb(f"Sichere '{mdb_path.name}'...", "Lege Backup im Backup-Verzeichnis an...", 20, 100)
        bkp_path = self._sichere_mdb_kopie(mdb_path)
        size_vorher = mdb_path.stat().st_size

        if progress_cb:
            progress_cb(f"Komprimiere '{mdb_path.name}'...", "Führe Access/DAO CompactDatabase aus (bitte warten)...", 55, 100)

        with tempfile.TemporaryDirectory(prefix="si_compact_") as tmp_dir:
            tmp_mdb = Path(tmp_dir) / f"compacted_{mdb_path.name}"
            ps_script = (
                "$ErrorActionPreference = 'Stop'; "
                "$src = $args[0]; $dst = $args[1]; "
                "$eng = $null; "
                "foreach ($progId in @('DAO.DBEngine.120', 'DAO.DBEngine.36', 'DAO.DBEngine')) { "
                "  try { $eng = New-Object -ComObject $progId; break } catch {} "
                "}; "
                "if ($null -eq $eng) { throw 'Kein DAO.DBEngine-COM-Objekt verfügbar.' }; "
                "$eng.CompactDatabase($src, $dst); "
                "[System.Runtime.InteropServices.Marshal]::ReleaseComObject($eng) | Out-Null;"
            )
            creationflags = subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script, str(mdb_path), str(tmp_mdb)],
                capture_output=True,
                text=True,
                creationflags=creationflags,
            )
            if proc.returncode != 0 or not tmp_mdb.exists():
                err_msg = (proc.stderr or proc.stdout or "Unbekannter DAO-Fehler").strip()
                return False, f"Komprimierung von '{mdb_path.name}' fehlgeschlagen: {err_msg} (Backup: {bkp_path})"

            if progress_cb:
                progress_cb(f"Übernehme komprimierte '{mdb_path.name}'...", "Schreibe bereinigte Datenbankdatei...", 85, 100)
            tmp_mdb_bytes = tmp_mdb.read_bytes()
            mdb_path.write_bytes(tmp_mdb_bytes)

        if progress_cb:
            progress_cb(f"'{mdb_path.name}' komprimiert.", "Fertiggestellt.", 100, 100)
        size_nachher = mdb_path.stat().st_size
        return (
            True,
            f"'{mdb_path.name}' komprimiert ({format_bytes(size_vorher)} -> {format_bytes(size_nachher)}). Backup: {bkp_path}",
        )

    def _reorganisiere_postgres_db(
        self,
        cfg: DbConfig,
        db_name: str,
        progress_cb: Callable[[str, str, int | None, int | None], None] | None = None,
    ) -> tuple[bool, str]:
        if psycopg is None or sql is None:
            return False, "Das Paket 'psycopg' ist nicht installiert."
        if not cfg.pg_host:
            return False, "Kein PostgreSQL-Host konfiguriert."

        with psycopg.connect(**self._pg_connect_kwargs(cfg, db_name), autocommit=True) as conn:
            with conn.cursor() as cur:
                if progress_cb:
                    progress_cb(f"Reorganisiere PostgreSQL '{db_name}'...", "Ermittle Tabellen...", None, None)
                cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                    ORDER BY table_name;
                    """
                )
                tables = [str(r[0]) for r in cur.fetchall()]
                gesamt = len(tables)
                for idx, tbl in enumerate(tables, start=1):
                    if progress_cb:
                        progress_cb(
                            f"Reorganisiere PostgreSQL '{db_name}' ({idx}/{gesamt})...",
                            f"VACUUM (ANALYZE) auf public.{tbl}...",
                            idx - 1,
                            max(1, gesamt),
                        )
                    cur.execute(sql.SQL("VACUUM (ANALYZE) public.{}").format(sql.Identifier(tbl)))
                if progress_cb:
                    progress_cb(
                        f"Reorganisiere PostgreSQL '{db_name}'...",
                        f"REINDEX DATABASE {db_name} wird ausgeführt...",
                        gesamt,
                        max(1, gesamt),
                    )
                cur.execute(sql.SQL("REINDEX DATABASE {}").format(sql.Identifier(db_name)))

        return True, f"PostgreSQL-Datenbank '{db_name}' reorganisiert (VACUUM ANALYZE + REINDEX auf {len(tables)} Tabelle(n))."

    def _datenbank_komprimieren_reorganisieren(self) -> None:
        cfg = self._aktuelle_db_cfg_aus_ui()
        if cfg is None:
            messagebox.showwarning("Ungültiger Port", "Der PostgreSQL-Port muss eine Zahl sein.")
            return

        if not self._bestaetige_keine_mdb_zugriffe("Komprimieren / Reorganisieren"):
            self._log("[Wartung] Komprimieren / Reorganisieren durch Benutzer abgebrochen.")
            return

        netz_dir = Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz))
        selected_mdb = self._gewaehlte_mdb_aus_tabelle(netz_dir)

        if selected_mdb is not None:
            self._setze_status_hinweis(f"Komprimiere Access-Datenbank '{selected_mdb.name}' (bitte warten)...")

            def worker_mdb(_cancel, progress, finish) -> None:
                try:
                    ok_m, msg_m = self._komprimiere_mdb_datei(selected_mdb, progress_cb=progress)
                    finish(ok_m, msg_m)
                except Exception as exc_m:
                    finish(False, f"Komprimierung fehlgeschlagen: {exc_m}")

            ok_res, msg_res = self._run_with_progress_dialog(
                f"MDB komprimieren: {selected_mdb.name}",
                f"Bereite Komprimierung für '{selected_mdb.name}' vor...",
                worker_mdb,
                geometry="500x160",
            )
            self._setze_status_hinweis(f"[Komprimieren MDB] {msg_res.replace(chr(10), ' ')}")
            self._aktualisiere_datenbank_uebersicht()
            if ok_res:
                messagebox.showinfo("MDB komprimiert", msg_res)
            else:
                messagebox.showwarning("MDB-Komprimierung", msg_res)
            return

        if cfg.backend == "postgres":
            db_name = self._gewaehlte_pg_datenbank_aus_tabelle(cfg.pg_dbname)
            self._setze_status_hinweis(f"Reorganisiere PostgreSQL-Datenbank '{db_name}' (VACUUM ANALYZE + REINDEX)...")

            def worker_pg(_cancel, progress, finish) -> None:
                try:
                    ok_p, msg_p = self._reorganisiere_postgres_db(cfg, db_name, progress_cb=progress)
                    finish(ok_p, msg_p)
                except Exception as exc_p:
                    finish(False, f"Reorganisation fehlgeschlagen: {exc_p}")

            ok_res, msg_res = self._run_with_progress_dialog(
                f"PostgreSQL reorganisieren: {db_name}",
                f"Starte VACUUM ANALYZE und REINDEX für '{db_name}'...",
                worker_pg,
                geometry="500x160",
            )
            self._setze_status_hinweis(f"[Reorganisieren PG] {msg_res.replace(chr(10), ' ')}")
            self._aktualisiere_datenbank_uebersicht()
            if ok_res:
                messagebox.showinfo("PostgreSQL reorganisiert", msg_res)
            else:
                messagebox.showwarning("PostgreSQL-Reorganisation", msg_res)
            return

        ziel_mdb = netz_dir / "fibu" / "Fibu.mdb"
        if not ziel_mdb.exists():
            ziel_mdb = netz_dir / "adressen.mdb"
        if not ziel_mdb.exists():
            messagebox.showwarning("Keine MDB gefunden", "Es wurde keine markierte oder vorhandene MDB-Datei gefunden.")
            return

        self._setze_status_hinweis(f"Komprimiere Access-Datenbank '{ziel_mdb.name}' (bitte warten)...")

        def worker_default_mdb(_cancel, progress, finish) -> None:
            try:
                ok_d, msg_d = self._komprimiere_mdb_datei(ziel_mdb, progress_cb=progress)
                finish(ok_d, msg_d)
            except Exception as exc_d:
                finish(False, f"Komprimierung fehlgeschlagen: {exc_d}")

        ok_res, msg_res = self._run_with_progress_dialog(
            f"MDB komprimieren: {ziel_mdb.name}",
            f"Bereite Komprimierung für '{ziel_mdb.name}' vor...",
            worker_default_mdb,
            geometry="500x160",
        )
        self._setze_status_hinweis(f"[Komprimieren MDB] {msg_res.replace(chr(10), ' ')}")
        self._aktualisiere_datenbank_uebersicht()
        if ok_res:
            messagebox.showinfo("MDB komprimiert", msg_res)
        else:
            messagebox.showwarning("MDB-Komprimierung", msg_res)

    def _pruefe_paar_konflikte(
        self,
        paar_name: str,
        mdb_path: Path,
        mdb_table: str,
        pg_dbname: str,
        pg_table: str,
        cancel_ev: threading.Event | None = None,
        progress_cb: Callable[[str, str, int | None, int | None], None] | None = None,
    ) -> list[SpiegelKonflikt]:
        funde: list[SpiegelKonflikt] = []
        num_tokens = ("INT", "SMALLINT", "TINYINT", "BIGINT", "FLOAT", "REAL", "DOUBLE", "DECIMAL", "NUMERIC", "CURRENCY")
        date_tokens = ("DATE", "TIME", "DATETIME", "TIMESTAMP")

        if not mdb_path.exists():
            return funde

        odbc_conn = _odbc_connect_mdb(mdb_path)
        try:
            cur = odbc_conn.cursor()
            cols_info = list(cur.columns(table=mdb_table))
            col_names = [c.column_name for c in cols_info]
            if not col_names:
                return funde

            pk_col = "ID" if "ID" in col_names else ("Id" if "Id" in col_names else col_names[0])
            col_type_map = {c.column_name.lower(): (c.type_name or "").upper() for c in cols_info}

            if progress_cb:
                progress_cb(f"Prüfe {paar_name} ({mdb_path.name})...", f"Lese Tabelle [{mdb_table}]...", None, None)

            cur.execute(f"SELECT {', '.join(f'[{c}]' for c in col_names)} FROM [{mdb_table}]")
            mdb_rows = cur.fetchall()
            gesamt_mdb = len(mdb_rows)
            start_ts = time.monotonic()
            restzeit_txt = "Restzeit: wird nach 500 Zeilen berechnet"

            for idx, row in enumerate(mdb_rows, start=1):
                if cancel_ev is not None and cancel_ev.is_set():
                    return funde

                if idx % 500 == 0 and idx < gesamt_mdb:
                    verstrichen = max(0.0, time.monotonic() - start_ts)
                    zeit_pro_zeile = verstrichen / idx
                    rest_zeilen = gesamt_mdb - idx
                    rest_min = max(0, int(round((zeit_pro_zeile * rest_zeilen) / 60.0)))
                    restzeit_txt = f"Restzeit: ca. {rest_min} Min."
                elif idx == gesamt_mdb:
                    restzeit_txt = "Restzeit: 0 Min."

                if progress_cb and (idx == 1 or idx % 25 == 0 or idx == gesamt_mdb):
                    progress_cb(
                        f"Prüfe {paar_name}: {idx}/{gesamt_mdb} MDB-Zeilen...",
                        f"Tabelle [{mdb_table}] – Zeile {idx} von {gesamt_mdb} | {restzeit_txt}",
                        idx,
                        max(1, gesamt_mdb),
                    )

                pk_val = getattr(row, pk_col, row[0])
                key_str = f"{pk_col}={pk_val!r} (Zeile {idx})"

                try:
                    cur.execute(f"SELECT COUNT(*) FROM [{mdb_table}] WHERE [{pk_col}] = ?", (pk_val,))
                    cur.fetchone()
                except pyodbc.Error as exc:
                    funde.append(
                        SpiegelKonflikt(
                            paar=paar_name,
                            seite="MDB",
                            tabelle=mdb_table,
                            pk_col=pk_col,
                            pk_val=pk_val,
                            schluessel=key_str,
                            spalte=pk_col,
                            mdb_typ=col_type_map.get(pk_col.lower(), ""),
                            wert=pk_val,
                            grund=f"Kriterienfehler auf Schlüssel (-3030/22018): {exc}",
                            reparierbar=False,
                        )
                    )

                for cname in col_names:
                    ctype = col_type_map.get(cname.lower(), "")
                    val = getattr(row, cname, None)
                    if val is None:
                        continue

                    is_num_col = any(tok in ctype for tok in num_tokens)
                    is_date_col = any(tok in ctype for tok in date_tokens)
                    auffaellig = False

                    if is_num_col and isinstance(val, str):
                        try:
                            float(val.strip().replace(",", "."))
                        except ValueError:
                            auffaellig = True
                            funde.append(
                                SpiegelKonflikt(
                                    paar=paar_name,
                                    seite="MDB",
                                    tabelle=mdb_table,
                                    pk_col=pk_col,
                                    pk_val=pk_val,
                                    schluessel=key_str,
                                    spalte=cname,
                                    mdb_typ=ctype,
                                    wert=val,
                                    grund="Textwert in numerischer MDB-Spalte",
                                    reparierbar=True,
                                )
                            )
                    elif is_date_col and isinstance(val, str) and not val.strip():
                        auffaellig = True
                        funde.append(
                            SpiegelKonflikt(
                                paar=paar_name,
                                seite="MDB",
                                tabelle=mdb_table,
                                pk_col=pk_col,
                                pk_val=pk_val,
                                schluessel=key_str,
                                spalte=cname,
                                mdb_typ=ctype,
                                wert=val,
                                grund="Leerer String in MDB-Datumsspalte",
                                reparierbar=True,
                            )
                        )

                    if auffaellig or is_num_col or is_date_col:
                        try:
                            cur.execute(
                                f"SELECT COUNT(*) FROM [{mdb_table}] WHERE [{pk_col}] = ? AND [{cname}] = ?",
                                (pk_val, val),
                            )
                            cur.fetchone()
                        except pyodbc.Error as exc:
                            funde.append(
                                SpiegelKonflikt(
                                    paar=paar_name,
                                    seite="MDB",
                                    tabelle=mdb_table,
                                    pk_col=pk_col,
                                    pk_val=pk_val,
                                    schluessel=key_str,
                                    spalte=cname,
                                    mdb_typ=ctype,
                                    wert=val,
                                    grund=f"Kriterienausdruck schlägt fehl (-3030/22018): {exc}",
                                    reparierbar=is_num_col or is_date_col,
                                )
                            )

            cfg = self._aktuelle_db_cfg_aus_ui()
            if cfg is not None and psycopg is not None and sql is not None and cfg.pg_host:
                if cancel_ev is not None and cancel_ev.is_set():
                    return funde
                if progress_cb:
                    progress_cb(f"Prüfe {paar_name} (PostgreSQL -> MDB)...", f"Datenbank {pg_dbname}.{pg_table}", None, None)
                try:
                    with psycopg.connect(**self._pg_connect_kwargs(cfg, pg_dbname)) as pconn:
                        with pconn.cursor() as pcur:
                            pcur.execute("SELECT to_regclass(%s) IS NOT NULL;", (f"public.{pg_table}",))
                            if bool((pcur.fetchone() or [False])[0]):
                                pcur.execute(sql.SQL("SELECT * FROM public.{}").format(sql.Identifier(pg_table)))
                                pg_cols = [d.name for d in (pcur.description or [])]
                                pg_rows = pcur.fetchall()
                                gesamt_pg = len(pg_rows)
                                for p_idx, prow in enumerate(pg_rows, start=1):
                                    if cancel_ev is not None and cancel_ev.is_set():
                                        return funde
                                    if progress_cb and (p_idx == 1 or p_idx % 50 == 0 or p_idx == gesamt_pg):
                                        progress_cb(
                                            f"Prüfe {paar_name} (PG->MDB): {p_idx}/{gesamt_pg}...",
                                            f"Tabelle public.{pg_table}",
                                            p_idx,
                                            max(1, gesamt_pg),
                                        )
                                    pdict = {pg_cols[i].lower(): prow[i] for i in range(len(pg_cols))}
                                    pid = pdict.get("id")
                                    for mcol in col_names:
                                        mlow = mcol.lower()
                                        if mlow not in pdict:
                                            continue
                                        pval = pdict[mlow]
                                        mtype = col_type_map.get(mlow, "")
                                        if pval is None:
                                            continue
                                        if any(tok in mtype for tok in num_tokens) and isinstance(pval, str):
                                            try:
                                                float(pval.strip().replace(",", "."))
                                            except ValueError:
                                                funde.append(
                                                    SpiegelKonflikt(
                                                        paar=paar_name,
                                                        seite="PG->MDB",
                                                        tabelle=pg_table,
                                                        pk_col="id",
                                                        pk_val=pid,
                                                        schluessel=f"id={pid!r}",
                                                        spalte=mcol,
                                                        mdb_typ=mtype,
                                                        wert=pval,
                                                        grund=f"PG-Text passt nicht in MDB-Zahlenspalte [{mcol}] ({mtype})",
                                                        reparierbar=False,
                                                    )
                                                )
                                        elif any(tok in mtype for tok in date_tokens) and isinstance(pval, str):
                                            funde.append(
                                                SpiegelKonflikt(
                                                    paar=paar_name,
                                                    seite="PG->MDB",
                                                    tabelle=pg_table,
                                                    pk_col="id",
                                                    pk_val=pid,
                                                    schluessel=f"id={pid!r}",
                                                    spalte=mcol,
                                                    mdb_typ=mtype,
                                                    wert=pval,
                                                    grund=f"PG-String statt Datum für MDB-Spalte [{mcol}] ({mtype})",
                                                    reparierbar=False,
                                                )
                                            )
                except Exception:
                    pass
        finally:
            try:
                odbc_conn.close()
            except Exception:
                pass

        return funde

    def _spiegel_paare_pruefen_und_reparieren(self) -> None:
        cfg = self._aktuelle_db_cfg_aus_ui()
        if cfg is None:
            messagebox.showwarning("Ungültiger Port", "Der PostgreSQL-Port muss eine Zahl sein.")
            return

        if not self._bestaetige_keine_mdb_zugriffe("Spiegel prüfen / reparieren"):
            self._log("[Spiegel-Check] Prüfung durch Benutzer abgebrochen.")
            return

        netz_dir = Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz))
        paare = [
            ("FibuEA", netz_dir / "fibu" / "Fibu.mdb", "Aktenkonto", self._effektive_fibu_pg_db(cfg), "aktenkonto"),
            ("Fristen", self._finde_wv_mdb(netz_dir), "Wiedervorlagen", self._effektive_fristen_pg_db(cfg), "wiedervorlagen"),
            ("Adressen", netz_dir / "adressen.mdb", "Adressen", cfg.pg_dbname or "sokoiur_adressen", "adressen"),
            ("Akten", netz_dir / "akten.mdb", "Akten", cfg.pg_dbname or "sokoiur_adressen", "akten"),
        ]

        funde_container: list[SpiegelKonflikt] = []
        self._setze_status_hinweis("Spiegel-Prüfung läuft im Hintergrund (bitte warten)...")

        def worker_check(cancel_ev, progress, finish) -> None:
            try:
                lokale_funde: list[SpiegelKonflikt] = []
                for idx_p, (paar_name, mdb_p, mdb_t, pg_db, pg_t) in enumerate(paare, start=1):
                    if cancel_ev.is_set():
                        finish(False, "Spiegel-Prüfung durch Benutzer abgebrochen.")
                        return
                    if not mdb_p.exists():
                        continue
                    progress(
                        f"Prüfe Paar {idx_p}/{len(paare)}: {paar_name}",
                        f"{mdb_p.name} <-> {pg_db}.{pg_t}",
                        None,
                        None,
                    )
                    paar_treffer = self._pruefe_paar_konflikte(
                        paar_name,
                        mdb_p,
                        mdb_t,
                        pg_db,
                        pg_t,
                        cancel_ev=cancel_ev,
                        progress_cb=progress,
                    )
                    if cancel_ev.is_set():
                        finish(False, "Spiegel-Prüfung durch Benutzer abgebrochen.")
                        return
                    lokale_funde.extend(paar_treffer)

                funde_container.extend(lokale_funde)
                finish(True, f"Prüfung abgeschlossen ({len(lokale_funde)} Treffer).")
            except Exception as exc_chk:
                finish(False, f"Spiegel-Prüfung fehlgeschlagen: {exc_chk}")

        ok_chk, msg_chk = self._run_with_progress_dialog(
            "Spiegel-Paare prüfen",
            "Starte Prüfung aller MDB <-> PostgreSQL-Paare...",
            worker_check,
            geometry="520x165",
        )
        self._setze_status_hinweis(f"[Spiegel-Check] {msg_chk}")

        if not ok_chk:
            messagebox.showinfo("Spiegel-Prüfung", msg_chk)
            return

        alle_funde = funde_container
        if not alle_funde:
            messagebox.showinfo(
                "Spiegel-Prüfung",
                "In den vorhandenen MDB <-> PostgreSQL-Paaren wurden keine Datentypkonflikte gefunden.",
            )
            return

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Spiegel-Konflikte ({len(alle_funde)} Treffer)")
        dlg.transient(self.root)
        dlg.grab_set()
        self._zentriere_toplevel_ueber_hauptfenster(dlg, 1020, 440)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        bkp_ziel = self._effektives_backup_verzeichnis(netz_dir / "fibu")
        ttk.Label(
            frm,
            text=f"Gefundene Konflikte: {len(alle_funde)}  |  Backup-Verzeichnis: {bkp_ziel}",
            font=("Segoe UI", 9, "bold"),
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        cols = ("paar", "seite", "schluessel", "spalte", "mdb_typ", "wert", "grund")
        tree = ttk.Treeview(frm, columns=cols, show="headings")
        for cid, title, w in (
            ("paar", "Paar", 85),
            ("seite", "Richtung", 75),
            ("schluessel", "Datensatz", 155),
            ("spalte", "Spalte", 115),
            ("mdb_typ", "MDB-Typ", 105),
            ("wert", "Wert", 170),
            ("grund", "Ursache", 310),
        ):
            tree.heading(cid, text=title)
            tree.column(cid, width=w, anchor="w")

        for f in alle_funde:
            self._log(
                f"[Spiegel-Konflikt | {f.paar} | {f.seite}] {f.schluessel} | "
                f"{f.spalte} ({f.mdb_typ}): {f.wert!r} -> {f.grund}"
            )
            tree.insert("", tk.END, values=(f.paar, f.seite, f.schluessel, f.spalte, f.mdb_typ, repr(f.wert), f.grund))

        vsb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.grid(row=1, column=0, sticky="nsew")
        vsb.grid(row=1, column=1, sticky="ns")

        paar_mdb_map = {p[0]: p[1] for p in paare}

        def reparieren() -> None:
            if not self._bestaetige_keine_mdb_zugriffe("Spiegel-Konflikte reparieren"):
                return
            self._setze_status_hinweis("Erstelle Backup und repariere MDB-Konflikte (bitte warten)...")
            gesicherte: dict[Path, Path] = {}
            geaendert_gesamt = 0
            try:
                for f in alle_funde:
                    if f.seite != "MDB" or not f.reparierbar:
                        continue
                    mdb_p = paar_mdb_map.get(f.paar)
                    if not mdb_p or not mdb_p.exists():
                        continue
                    if mdb_p not in gesicherte:
                        bkp = self._sichere_mdb_kopie(mdb_p)
                        gesicherte[mdb_p] = bkp
                        self._log(f"[Backup] {mdb_p.name} gesichert nach {bkp}")

                    neuer_wert: Any = None
                    if isinstance(f.wert, str):
                        norm = f.wert.strip().replace(",", ".")
                        if "INT" in f.mdb_typ or "SMALLINT" in f.mdb_typ:
                            try:
                                neuer_wert = int(float(norm))
                            except ValueError:
                                neuer_wert = None
                        elif any(k in f.mdb_typ for k in ("DOUBLE", "FLOAT", "REAL", "DECIMAL", "NUMERIC", "CURRENCY")):
                            try:
                                neuer_wert = float(norm)
                            except ValueError:
                                neuer_wert = None
                        else:
                            neuer_wert = None

                    conn = _odbc_connect_mdb(mdb_p)
                    try:
                        cur = conn.cursor()
                        cur.execute(
                            f"UPDATE [{f.tabelle}] SET [{f.spalte}] = ? WHERE [{f.pk_col}] = ?",
                            (neuer_wert, f.pk_val),
                        )
                        geaendert_gesamt += cur.rowcount
                    finally:
                        try:
                            conn.close()
                        except Exception:
                            pass

                self._aktualisiere_datenbank_uebersicht()
                dlg.destroy()
                bkp_liste = "\n".join(f"- {p}" for p in gesicherte.values()) or "Kein Backup erforderlich"
                self._setze_status_hinweis(f"[Spiegel-Reparatur] {geaendert_gesamt} Feld(er) bereinigt.")
                messagebox.showinfo(
                    "Spiegel-Reparatur abgeschlossen",
                    f"Bereinigte MDB-Felder: {geaendert_gesamt}\n\nErstellte Backups:\n{bkp_liste}",
                )
            except Exception as exc_rep:
                self._setze_status_hinweis(f"[Spiegel-Reparatur Fehler] {exc_rep}")
                messagebox.showerror("Fehler bei Reparatur", str(exc_rep))

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btn_row, text="Backup anlegen & MDB-Konflikte reparieren", command=reparieren).pack(side=tk.LEFT)
        ttk.Button(btn_row, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)

    def _run_with_progress_dialog(
        self,
        title: str,
        initial_status: str,
        task_fn: Callable[[threading.Event, Callable[[str, str, int | None, int | None], None], Callable[[bool, str], None]], None],
        geometry: str = "510x170",
    ) -> tuple[bool, str]:
        dlg = tk.Toplevel(self.root)
        dlg.title(title)
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        try:
            w_str, h_str = geometry.lower().split("x", 1)
            self._zentriere_toplevel_ueber_hauptfenster(dlg, int(w_str), int(h_str))
        except Exception:
            dlg.geometry(geometry)

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)

        status_var = tk.StringVar(value=initial_status)
        detail_var = tk.StringVar(value="Bitte warten...")
        ttk.Label(frm, textvariable=status_var, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 6))

        pbar = ttk.Progressbar(frm, mode="indeterminate", maximum=100, value=0)
        pbar.pack(fill=tk.X, pady=(0, 6))
        pbar.start(12)

        ttk.Label(frm, textvariable=detail_var, foreground="#444444").pack(anchor="w")

        abbruch_event = threading.Event()
        result: dict[str, object] = {"ok": False, "msg": ""}

        def on_cancel() -> None:
            abbruch_event.set()
            status_var.set("Vorgang wird abgebrochen...")

        btn_frm = ttk.Frame(frm)
        btn_frm.pack(fill=tk.X, pady=(10, 0))
        ttk.Button(btn_frm, text="Abbrechen", command=on_cancel).pack(side=tk.RIGHT)
        dlg.protocol("WM_DELETE_WINDOW", on_cancel)

        def report_progress(st_txt: str, det_txt: str, val: int | None = None, maximum: int | None = None) -> None:
            if not dlg.winfo_exists():
                return
            status_var.set(st_txt)
            detail_var.set(det_txt)
            if maximum is not None:
                if str(pbar.cget("mode")) != "determinate":
                    pbar.stop()
                    pbar.configure(mode="determinate", maximum=max(1, maximum), value=0)
            if val is not None and str(pbar.cget("mode")) == "determinate":
                pbar.configure(value=val)

        def finish_ui(ok_flag: bool, msg_text: str) -> None:
            result["ok"] = ok_flag
            result["msg"] = msg_text
            if dlg.winfo_exists():
                try:
                    pbar.stop()
                except Exception:
                    pass
                dlg.destroy()

        def _guarded_worker() -> None:
            task_fn(
                abbruch_event,
                lambda s, d, v=None, m=None: self.root.after(0, lambda st=s, dt=d, vl=v, mx=m: report_progress(st, dt, vl, mx)),
                lambda ok, msg: self.root.after(0, lambda o=ok, t=msg: finish_ui(o, t)),
            )

        threading.Thread(target=_guarded_worker, daemon=True).start()
        self.root.wait_window(dlg)
        return bool(result["ok"]), str(result["msg"])

    def _create_pg_database(self, cfg: DbConfig, db_name: str) -> None:
        if psycopg is None or sql is None:
            raise RuntimeError("Das Paket 'psycopg' ist nicht installiert.")
        with psycopg.connect(**self._pg_connect_kwargs(cfg, "postgres"), autocommit=True) as mconn:
            with mconn.cursor() as mcur:
                if cfg.pg_user:
                    mcur.execute(
                        sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(db_name), sql.Identifier(cfg.pg_user))
                    )
                else:
                    mcur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))

    def _pg_datenbank_komplett_neu_anlegen(self, cfg: DbConfig, db_name: str) -> tuple[bool, list[str]]:
        if psycopg is None or sql is None:
            return False, ["Das Paket 'psycopg' ist nicht installiert."]
        if db_name.lower() in ("postgres", "template0", "template1"):
            return False, [f"Systemdatenbank '{db_name}' darf nicht gelöscht werden."]

        meldungen: list[str] = []
        try:
            with psycopg.connect(**self._pg_connect_kwargs(cfg, "postgres"), autocommit=True) as mconn:
                with mconn.cursor() as mcur:
                    mcur.execute(
                        """
                        SELECT pid, usename, application_name, state
                        FROM pg_stat_activity
                        WHERE datname = %s AND pid <> pg_backend_pid();
                        """,
                        (db_name,),
                    )
                    aktive = mcur.fetchall()
                    if aktive:
                        details = "\n\n".join(
                            f"- PID {r[0]} ({r[1]}, {r[2] or 'Client'}, {r[3]})" for r in aktive[:8]
                        )
                        trennen = messagebox.askyesno(
                            "Warnung: Offene Verbindungen zur Zieldatenbank",
                            f"Auf der Datenbank '{db_name}' sind noch {len(aktive)} Verbindung(en) aktiv:\n"
                            f"{details}\n\n"
                            f"Damit '{db_name}' gelöscht werden kann, müssen diese Sitzungen getrennt werden.\n"
                            f"Sollen die offenen Verbindungen jetzt getrennt werden?",
                            icon=messagebox.WARNING,
                        )
                        if not trennen:
                            return False, ["Komplettes Neuaufsetzen abgebrochen, da noch Verbindungen aktiv sind."]

                        mcur.execute(
                            """
                            SELECT pg_terminate_backend(pid)
                            FROM pg_stat_activity
                            WHERE datname = %s AND pid <> pg_backend_pid();
                            """,
                            (db_name,),
                        )
                        meldungen.append(f"{len(aktive)} aktive Verbindung(en) zu '{db_name}' getrennt.")

                    mcur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db_name)))
                    meldungen.append(f"Datenbank '{db_name}' wurde vollständig gelöscht.")

            self._create_pg_database(cfg, db_name)
            meldungen.append(f"Datenbank '{db_name}' wurde frisch neu angelegt.")
            return True, meldungen
        except Exception as exc_recreate:
            return False, [f"Komplettes Neuaufsetzen von '{db_name}' fehlgeschlagen: {exc_recreate}"]

    def _pg_stelle_datenbank_und_tabelle_sicher(self, cfg: DbConfig) -> tuple[bool, list[str]]:
        if psycopg is None or sql is None:
            return False, ["Das Paket 'psycopg' ist nicht installiert."]

        hinweise: list[str] = []
        db_name = cfg.pg_dbname or "sokoiur_adressen"
        fibu_db_name = self._effektive_fibu_pg_db(cfg)
        fristen_db_name = self._effektive_fristen_pg_db(cfg)

        db_vorhanden = False
        auth_ok = False
        try:
            with psycopg.connect(**self._pg_connect_kwargs(cfg, db_name)) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1;")
            auth_ok = True
            db_vorhanden = True
            hinweise.append(f"Passwort & Anmeldung an Datenbank '{db_name}' als '{cfg.pg_user}' erfolgreich.")
        except Exception as exc_db:
            if cfg.pg_user and cfg.pg_user != cfg.pg_user.lower():
                try:
                    lc_user = cfg.pg_user.lower()
                    kw_lc = self._pg_connect_kwargs(cfg, db_name)
                    kw_lc["user"] = lc_user
                    with psycopg.connect(**kw_lc) as conn_lc:
                        with conn_lc.cursor() as cur_lc:
                            cur_lc.execute("SELECT 1;")
                    cfg.pg_user = lc_user
                    self.var_pg_user.set(lc_user)
                    self.var_pg_user_lowercase.set(True)
                    auth_ok = True
                    db_vorhanden = True
                    hinweise.append(f"Anmeldung erfolgreich (Benutzername auf PostgreSQL-Kleinschreibung '{lc_user}' angepasst).")
                except Exception:
                    pass
            if not auth_ok:
                try:
                    with psycopg.connect(**self._pg_connect_kwargs(cfg, "postgres")) as mconn:
                        auth_ok = True
                        with mconn.cursor() as mcur:
                            mcur.execute("SELECT 1 FROM pg_database WHERE datname = %s;", (db_name,))
                            db_vorhanden = mcur.fetchone() is not None
                except Exception as exc_srv:
                    messagebox.showwarning(
                        "Warnung: Anmeldung fehlgeschlagen",
                        f"Die Verbindung oder Passwortprüfung zum PostgreSQL-Server ({cfg.pg_host}:{cfg.pg_port}) "
                        f"für Benutzer '{cfg.pg_user}' (Datenbank '{db_name}') ist fehlgeschlagen.\n\n"
                        f"Bitte prüfen Sie Benutzername (PostgreSQL unterscheidet Groß-/Kleinschreibung!), Passwort, Host, Port und SSL-Modus.\n\n"
                        f"Details: {exc_srv or exc_db}",
                    )
                    return False, [f"Anmeldung fehlgeschlagen (user='{cfg.pg_user}'): {exc_srv or exc_db}"]

        if not auth_ok:
            return False, ["Passwortprüfung fehlgeschlagen."]

        if not db_vorhanden:
            anlegen_db = messagebox.askyesno(
                "Warnung: Datenbank fehlt",
                f"Die Datenbank '{db_name}' existiert auf dem Server noch nicht.\n\n"
                f"Soll die Datenbank '{db_name}' jetzt angelegt werden?",
                icon=messagebox.WARNING,
            )
            if not anlegen_db:
                hinweise.append(f"Datenbank '{db_name}' wurde auf Wunsch nicht angelegt.")
                return False, hinweise

            try:
                self._create_pg_database(cfg, db_name)
                hinweise.append(f"Datenbank '{db_name}' wurde neu angelegt.")
            except Exception as exc_create_db:
                messagebox.showwarning(
                    "Warnung: Datenbank konnte nicht angelegt werden",
                    f"Die Datenbank '{db_name}' konnte nicht erstellt werden.\n"
                    f"Prüfen Sie, ob der Benutzer '{cfg.pg_user}' das Recht CREATEDB besitzt.\n\n"
                    f"Details: {exc_create_db}",
                )
                return False, [f"Datenbank '{db_name}' konnte nicht erstellt werden: {exc_create_db}"]

        for extra_db_label, extra_db in (("FibuEA-Datenbank", fibu_db_name), ("Fristen-Datenbank", fristen_db_name)):
            if extra_db != db_name:
                try:
                    with psycopg.connect(**self._pg_connect_kwargs(cfg, "postgres"), autocommit=True) as mconn:
                        with mconn.cursor() as mcur:
                            mcur.execute("SELECT 1 FROM pg_database WHERE datname = %s;", (extra_db,))
                            if mcur.fetchone() is None:
                                self._create_pg_database(cfg, extra_db)
                                hinweise.append(f"{extra_db_label} '{extra_db}' wurde neu angelegt.")
                except Exception as exc_edb:
                    hinweise.append(f"Hinweis zu {extra_db_label} '{extra_db}': {exc_edb}")

        schema_checks = (
            ("adressen", db_name, "Tabellen-Schema unvollständig", pg_repariere_adressen_schema),
            ("aktenkonto", fibu_db_name, "FibuEA-Tabellen-Schema unvollständig", pg_repariere_aktenkonto_schema),
            ("wiedervorlagen", fristen_db_name, "Fristen-Tabellen-Schema unvollständig", pg_repariere_wiedervorlagen_schema),
        )
        for tbl_name, target_db, warn_title, repair_fn in schema_checks:
            ok_tbl, tbl_hinweise = repair_fn(cfg, target_db, neu_anlegen=False)
            hinweise.extend(tbl_hinweise)
            if not ok_tbl:
                messagebox.showwarning(
                    f"Warnung: {warn_title}",
                    f"Das Schema der Tabelle '{tbl_name}' in '{target_db}' konnte nicht geprüft/repariert werden.\n\n"
                    + "\n\n".join(tbl_hinweise),
                )
                return False, hinweise

        return True, hinweise

    def _run_pg_cli(self, cfg: DbConfig, args: list[str]) -> tuple[bool, str]:
        env = os.environ.copy()
        env["PGPASSWORD"] = cfg.pg_password
        env["PGSSLMODE"] = cfg.pg_sslmode or "prefer"
        creationflags = subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0
        proc = subprocess.run(args, env=env, capture_output=True, text=True, creationflags=creationflags)
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout or "").strip()
        return True, ""

    def _pg_backup_erstellen(self) -> None:
        cfg = self._aktuelle_db_cfg_aus_ui()
        if cfg is None:
            messagebox.showwarning("Ungültiger Port", "Der PostgreSQL-Port muss eine Zahl sein.")
            return
        if not cfg.pg_host:
            messagebox.showwarning("Host fehlt", "Bitte tragen Sie zuerst den PostgreSQL-Host / die IP ein.")
            return

        db_name = self._gewaehlte_pg_datenbank_aus_tabelle(cfg.pg_dbname)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        pg_dump_exe = find_pg_tool("pg_dump")

        default_ext = ".backup" if pg_dump_exe else ".sql"
        filetypes = (
            [
                ("PostgreSQL Custom Backup (*.backup)", "*.backup"),
                ("SQL-Skript (*.sql)", "*.sql"),
                ("Alle Dateien (*.*)", "*.*"),
            ]
            if pg_dump_exe
            else [("SQL-Sicherung (*.sql)", "*.sql"), ("Alle Dateien (*.*)", "*.*")]
        )

        bkp_dir = self._effektives_backup_verzeichnis()
        try:
            bkp_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            bkp_dir = Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz))

        save_path_str = filedialog.asksaveasfilename(
            title=f"Backup für PostgreSQL-Datenbank '{db_name}' speichern",
            initialdir=str(bkp_dir) if bkp_dir.exists() else None,
            initialfile=f"{db_name}_{stamp}{default_ext}",
            defaultextension=default_ext,
            filetypes=filetypes,
        )
        if not save_path_str:
            return

        out_path = Path(save_path_str)
        self._speichere_backup_verzeichnis_in_lokal_siu(out_path.parent)
        self._setze_status_hinweis(f"Erstelle PostgreSQL-Backup für '{db_name}' nach '{out_path.name}'...")

        def worker(_cancel, progress, finish) -> None:
            try:
                if pg_dump_exe:
                    fmt = "p" if out_path.suffix.lower() == ".sql" else "c"
                    ok, err_txt = self._run_pg_cli(
                        cfg,
                        [
                            pg_dump_exe,
                            "-h", cfg.pg_host,
                            "-p", str(cfg.pg_port),
                            "-U", cfg.pg_user,
                            "-F", fmt,
                            "-b",
                            "-v",
                            "-f", str(out_path),
                            db_name,
                        ],
                    )
                    if not ok:
                        finish(False, f"pg_dump fehlgeschlagen:\n{err_txt}")
                        return
                    size_txt = format_bytes(out_path.stat().st_size) if out_path.exists() else "?"
                    finish(True, f"Backup von '{db_name}' erfolgreich erstellt ({size_txt}):\n{out_path}")
                    return

                if psycopg is None or sql is None:
                    finish(False, "Weder pg_dump.exe noch psycopg verfügbar.")
                    return

                quote = chr(39)
                with psycopg.connect(**self._pg_connect_kwargs(cfg, db_name)) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            SELECT table_name
                            FROM information_schema.tables
                            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                            ORDER BY table_name;
                            """
                        )
                        tables = [str(r[0]) for r in cur.fetchall()]
                        lines: list[str] = [
                            f"-- SokoIur PostgreSQL SQL-Backup ({db_name})",
                            f"-- Erstellt am: {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}",
                            "BEGIN;",
                            "",
                        ]
                        total_rows = 0
                        for tbl in tables:
                            progress(f"Sichere Datenbank '{db_name}'...", f"Exportiere Tabelle '{tbl}'...")
                            cur.execute(
                                """
                                SELECT column_name, data_type, is_nullable, column_default
                                FROM information_schema.columns
                                WHERE table_schema = 'public' AND table_name = %s
                                ORDER BY ordinal_position;
                                """,
                                (tbl,),
                            )
                            col_defs = cur.fetchall()
                            col_names = [str(c[0]) for c in col_defs]

                            cur.execute(
                                """
                                SELECT kcu.column_name
                                FROM information_schema.table_constraints tc
                                JOIN information_schema.key_column_usage kcu
                                  ON tc.constraint_name = kcu.constraint_name
                                 AND tc.table_schema = kcu.table_schema
                                WHERE tc.table_schema = 'public'
                                  AND tc.table_name = %s
                                  AND tc.constraint_type = 'PRIMARY KEY'
                                ORDER BY kcu.ordinal_position;
                                """,
                                (tbl,),
                            )
                            pk_cols = [str(r[0]) for r in cur.fetchall()]

                            col_sql_parts = []
                            for c_name, d_type, is_null, c_def in col_defs:
                                part = f'"{c_name}" {d_type}'
                                if c_def:
                                    part += f" DEFAULT {c_def}"
                                if is_null == "NO":
                                    part += " NOT NULL"
                                col_sql_parts.append(part)
                            if pk_cols:
                                joined_pks = ", ".join(f'"{c}"' for c in pk_cols)
                                col_sql_parts.append(f"PRIMARY KEY ({joined_pks})")

                            lines.append(f'DROP TABLE IF EXISTS public."{tbl}" CASCADE;')
                            lines.append(f'CREATE TABLE public."{tbl}" (\n    ' + ",\n    ".join(col_sql_parts) + "\n);")

                            cur.execute(sql.SQL("SELECT * FROM public.{}").format(sql.Identifier(tbl)))
                            rows = cur.fetchall()
                            total_rows += len(rows)
                            quoted_cols = ", ".join(f'"{c}"' for c in col_names)
                            for row in rows:
                                vals_sql = [
                                    "NULL"
                                    if val is None
                                    else (
                                        "TRUE"
                                        if val is True
                                        else (
                                            "FALSE"
                                            if val is False
                                            else (
                                                str(val)
                                                if isinstance(val, (int, float, Decimal))
                                                else quote + str(val).replace(quote, quote + quote) + quote
                                            )
                                        )
                                    )
                                    for val in row
                                ]
                                lines.append(f'INSERT INTO public."{tbl}" ({quoted_cols}) VALUES ({", ".join(vals_sql)});')
                            lines.append("")

                        lines.append("COMMIT;")
                        out_path.write_text("\n".join(lines), encoding="utf-8")

                size_txt = format_bytes(out_path.stat().st_size)
                finish(True, f"SQL-Backup von '{db_name}' erfolgreich erstellt ({total_rows} Datensätze, {size_txt}):\n{out_path}")
            except Exception as exc_bkp:
                finish(False, f"Backup fehlgeschlagen: {exc_bkp}")

        ok_res, msg_res = self._run_with_progress_dialog(
            f"PostgreSQL-Backup: {db_name}",
            f"Sichere Datenbank '{db_name}' nach '{out_path.name}'...",
            worker,
            geometry="470x145",
        )
        if ok_res:
            self._setze_status_hinweis(f"[Backup] {msg_res.replace(chr(10), ' ')}")
            messagebox.showinfo("Backup erfolgreich", msg_res)
        else:
            self._setze_status_hinweis(f"[Backup-Fehler] {msg_res.replace(chr(10), ' ')}")
            messagebox.showerror("Backup fehlgeschlagen", msg_res)

    def _pg_restore_einspielen(self) -> None:
        cfg = self._aktuelle_db_cfg_aus_ui()
        if cfg is None:
            messagebox.showwarning("Ungültiger Port", "Der PostgreSQL-Port muss eine Zahl sein.")
            return
        if not cfg.pg_host:
            messagebox.showwarning("Host fehlt", "Bitte tragen Sie zuerst den PostgreSQL-Host / die IP ein.")
            return

        db_name = self._gewaehlte_pg_datenbank_aus_tabelle(cfg.pg_dbname)
        if db_name == "postgres":
            messagebox.showwarning(
                "Warnung: Systemdatenbank 'postgres'",
                "Die Wartungsdatenbank 'postgres' darf nicht durch ein Restore überschrieben werden.\n"
                "Bitte wählen Sie die Zieldatenbank (z. B. 'sokoiur_adressen').",
            )
            return

        bkp_dir = self._effektives_backup_verzeichnis()
        chosen = filedialog.askopenfilename(
            title=f"Backup-Datei für Restore in '{db_name}' auswählen",
            initialdir=str(bkp_dir) if bkp_dir.exists() else None,
            filetypes=[
                ("PostgreSQL Backups (*.backup;*.dump;*.sql)", "*.backup;*.dump;*.sql"),
                ("PostgreSQL Custom Backup (*.backup;*.dump)", "*.backup;*.dump"),
                ("SQL-Sicherung (*.sql)", "*.sql"),
                ("Alle Dateien (*.*)", "*.*"),
            ],
        )
        if not chosen:
            return

        backup_path = Path(chosen)
        if not backup_path.exists():
            messagebox.showwarning("Datei nicht gefunden", f"Die Datei '{backup_path}' existiert nicht.")
            return

        confirm = messagebox.askyesno(
            "Warnung: Datenbank durch Restore überschreiben?",
            "Ausgewählte Backup-Datei:\n"
            + str(backup_path)
            + "\n\nZiel-Datenbank: "
            + db_name
            + " ("
            + cfg.pg_host
            + ":"
            + str(cfg.pg_port)
            + ")\n\nACHTUNG: Bestehende Tabellen und Datensätze in '"
            + db_name
            + "' werden beim Restore überschrieben bzw. ersetzt!\n\nMöchten Sie das Restore in '"
            + db_name
            + "' jetzt ausführen?",
            icon=messagebox.WARNING,
        )
        if not confirm:
            self._log("[Restore] Wiederherstellung durch Benutzer abgebrochen.")
            return

        if psycopg is not None and sql is not None:
            try:
                with psycopg.connect(**self._pg_connect_kwargs(cfg, "postgres"), autocommit=True) as mconn:
                    with mconn.cursor() as mcur:
                        mcur.execute("SELECT 1 FROM pg_database WHERE datname = %s;", (db_name,))
                        if mcur.fetchone() is None:
                            anlegen = messagebox.askyesno(
                                "Warnung: Zieldatenbank existiert nicht",
                                f"Die Zieldatenbank '{db_name}' existiert noch nicht.\n"
                                f"Soll '{db_name}' jetzt vor dem Restore angelegt werden?",
                                icon=messagebox.WARNING,
                            )
                            if not anlegen:
                                return
                            self._create_pg_database(cfg, db_name)
            except Exception as exc_db_prep:
                messagebox.showerror("Fehler vor Restore", f"Zieldatenbank konnte nicht geprüft/angelegt werden:\n{exc_db_prep}")
                return

        self._setze_status_hinweis(f"Spiele Restore für '{db_name}' aus '{backup_path.name}' ein...")

        def worker(_cancel, _progress, finish) -> None:
            is_sql_file = backup_path.suffix.lower() == ".sql"
            try:
                if not is_sql_file:
                    pg_restore_exe = find_pg_tool("pg_restore")
                    if not pg_restore_exe:
                        finish(False, "Für .backup/.dump-Dateien wird 'pg_restore.exe' (PostgreSQL Client Tools / pgAdmin 4) benötigt.")
                        return
                    ok, err_txt = self._run_pg_cli(
                        cfg,
                        [
                            pg_restore_exe,
                            "-h", cfg.pg_host,
                            "-p", str(cfg.pg_port),
                            "-U", cfg.pg_user,
                            "-d", db_name,
                            "--clean",
                            "--if-exists",
                            "--no-owner",
                            str(backup_path),
                        ],
                    )
                    if not ok:
                        finish(False, f"pg_restore fehlgeschlagen:\n{err_txt}")
                        return
                    finish(True, f"Restore in Datenbank '{db_name}' aus '{backup_path.name}' erfolgreich abgeschlossen.")
                    return

                psql_exe = find_pg_tool("psql")
                if psql_exe:
                    ok, err_txt = self._run_pg_cli(
                        cfg,
                        [
                            psql_exe,
                            "-h", cfg.pg_host,
                            "-p", str(cfg.pg_port),
                            "-U", cfg.pg_user,
                            "-d", db_name,
                            "-v", "ON_ERROR_STOP=1",
                            "-f", str(backup_path),
                        ],
                    )
                    if not ok:
                        finish(False, f"psql-Restore fehlgeschlagen:\n{err_txt}")
                        return
                else:
                    if psycopg is None:
                        finish(False, "Weder psql.exe noch psycopg verfügbar.")
                        return
                    sql_text = backup_path.read_text(encoding="utf-8")
                    with psycopg.connect(**self._pg_connect_kwargs(cfg, db_name)) as conn:
                        with conn.cursor() as cur:
                            cur.execute(sql_text)
                        conn.commit()

                finish(True, f"SQL-Restore in Datenbank '{db_name}' aus '{backup_path.name}' erfolgreich abgeschlossen.")
            except Exception as exc_res:
                finish(False, f"Restore fehlgeschlagen: {exc_res}")

        ok_res, msg_res = self._run_with_progress_dialog(
            f"PostgreSQL-Restore: {db_name}",
            f"Stelle '{db_name}' aus '{backup_path.name}' wieder her...",
            worker,
            geometry="470x145",
        )
        self._aktualisiere_datenbank_uebersicht()
        if ok_res:
            self._setze_status_hinweis(f"[Restore] {msg_res.replace(chr(10), ' ')}")
            messagebox.showinfo("Restore erfolgreich", msg_res)
        else:
            self._setze_status_hinweis(f"[Restore-Fehler] {msg_res.replace(chr(10), ' ')}")
            messagebox.showerror("Restore fehlgeschlagen", msg_res)

    def _mdb_in_postgres_importieren(
        self,
        pg_cfg: DbConfig,
        mdb_path: Path,
        ueberschreiben: bool = False,
        tabelle_neu_anlegen: bool = False,
    ) -> tuple[bool, str]:
        if not mdb_path.exists():
            return False, f"Datei '{mdb_path}' wurde nicht gefunden."
        if psycopg is None:
            return False, "Das Paket 'psycopg' ist nicht installiert."

        ok_schema, schema_hinweise = pg_repariere_adressen_schema(pg_cfg, pg_cfg.pg_dbname, neu_anlegen=tabelle_neu_anlegen)
        for h in schema_hinweise:
            self._log(f"[MDB->SQL] {h}")
        if not ok_schema:
            return False, "; ".join(schema_hinweise)

        def worker(cancel_ev, progress, finish) -> None:
            mdb_repo = AdressRepository(SiuManager(), DbConfig(backend="mdb", mdb_spiegel_aktiv=False))
            pg_repo = AdressRepository(SiuManager(), pg_cfg)
            try:
                mdb_rows = mdb_repo.lade_alle(order_by="ID")
            except Exception as exc_read:
                finish(False, f"Fehler beim Lesen aus '{mdb_path}': {exc_read}")
                return

            if ueberschreiben and not tabelle_neu_anlegen:
                progress(f"Leere PostgreSQL-Tabelle 'adressen' in '{pg_cfg.pg_dbname}'...", "Bitte warten...")
                try:
                    with psycopg.connect(**self._pg_connect_kwargs(pg_cfg, pg_cfg.pg_dbname)) as conn:
                        with conn.cursor() as cur:
                            cur.execute("SET LOCAL lock_timeout = '5s';")
                            cur.execute("TRUNCATE TABLE public.adressen RESTART IDENTITY;")
                        conn.commit()
                except Exception as exc_trunc:
                    finish(False, f"Fehler beim Leeren von 'public.adressen': {exc_trunc}")
                    return

            gesamt = len(mdb_rows)
            if gesamt == 0:
                prefix = "SQL-Tabelle neu aufgesetzt; " if (ueberschreiben or tabelle_neu_anlegen) else ""
                finish(True, f"{prefix}'{mdb_path.name}' enthält keine Datensätze zum Importieren.")
                return

            importiert = 0
            fehler = 0
            doppelte_ids = 0
            gesehene_ids: set[int] = set()

            for idx, rec in enumerate(mdb_rows, start=1):
                if cancel_ev.is_set():
                    finish(False, f"Import nach {idx - 1} von {gesamt} Datensätzen abgebrochen ({importiert} importiert, {fehler} übersprungen/Fehler).")
                    return

                rec_dict = dict(rec)
                raw_id = rec_dict.get("ID")
                try:
                    norm_id = int(raw_id) if raw_id is not None and str(raw_id).strip() != "" else None
                except (TypeError, ValueError):
                    norm_id = None

                rec_id_lbl = norm_id if norm_id is not None else "?"
                name_txt = f"{rec_dict.get('Name', '')}, {rec_dict.get('Vorname', '')}".strip(", ") or f"ID {rec_id_lbl}"

                if norm_id is not None and norm_id in gesehene_ids:
                    doppelte_ids += 1
                    fehler += 1
                    continue

                if norm_id is not None:
                    rec_dict["ID"] = norm_id

                try:
                    pg_repo.speichere_adresse(rec_dict, is_new=True)
                    importiert += 1
                    if norm_id is not None:
                        gesehene_ids.add(norm_id)
                except Exception as exc_row:
                    err_str = str(exc_row)
                    if "adressen_pkey" in err_str and "already exists" in err_str:
                        try:
                            with psycopg.connect(**self._pg_connect_kwargs(pg_cfg, pg_cfg.pg_dbname)) as c_chk:
                                with c_chk.cursor() as cur_chk:
                                    cur_chk.execute("SELECT COUNT(*) FROM public.adressen;")
                                    db_cnt = int((cur_chk.fetchone() or [0])[0])
                            if db_cnt > 0:
                                finish(True, f"SQL neu aufgesetzt & {db_cnt} von {gesamt} Adressen aus '{mdb_path.name}' in PostgreSQL übernommen.")
                                return
                        except Exception:
                            pass
                    fehler += 1
                    if (fehler - doppelte_ids) == 1:
                        self.root.after(0, lambda err=exc_row, rid=rec_id_lbl: self._log(f"[MDB->SQL-Fehler #1 bei ID {rid}] {type(err).__name__}: {err}"))

                if idx == 1 or idx % 5 == 0 or idx == gesamt:
                    prozent = int(round((idx / gesamt) * 100))
                    progress(
                        f"{idx} von {gesamt} Adressen verarbeitet ({prozent} %)",
                        f"Aktuell: ID {rec_id_lbl} – {name_txt} | Importiert: {importiert}, Überspr./Fehler: {fehler}",
                        val=idx,
                        maximum=gesamt,
                    )

            mode_txt = "SQL neu aufgesetzt & " if (ueberschreiben or tabelle_neu_anlegen) else ""
            dup_txt = f", davon {doppelte_ids} doppelte ID(s)" if doppelte_ids > 0 else ""
            finish(True, f"{mode_txt}{importiert} von {gesamt} Adressen aus '{mdb_path.name}' importiert ({fehler} übersprungen/Fehler{dup_txt}).")

        return self._run_with_progress_dialog(
            "MDB-Import nach PostgreSQL" + (" (SQL neu aufgebaut)" if (ueberschreiben or tabelle_neu_anlegen) else ""),
            f"Lese Datensätze aus '{mdb_path.name}'...",
            worker,
            geometry="500x170",
        )

    def _fibu_mdb_nach_postgres_importieren(self, pg_cfg: DbConfig, mdb_path: Path, neu_anlegen: bool = True) -> tuple[bool, str]:
        if psycopg is None or sql is None:
            return False, "Das Paket 'psycopg' ist nicht installiert."
        if pyodbc is None:
            return False, "Das Paket 'pyodbc' ist nicht installiert."
        if not mdb_path.exists():
            return False, f"Datei '{mdb_path}' wurde nicht gefunden."

        fibu_db = self._effektive_fibu_pg_db(pg_cfg)
        ok_schema, schema_hinweise = pg_repariere_aktenkonto_schema(pg_cfg, fibu_db, neu_anlegen=neu_anlegen)
        for h in schema_hinweise:
            self._log(f"[Fibu->SQL] {h}")
        if not ok_schema:
            return False, "; ".join(schema_hinweise)

        def _pick(row_obj, col_map: dict[str, int], *candidates: str):
            for c in candidates:
                idx = col_map.get(c.lower())
                if idx is not None and idx < len(row_obj):
                    return row_obj[idx]
            return None

        def _as_int(val):
            if val is None or isinstance(val, int):
                return val
            if isinstance(val, bool):
                return int(val)
            s = str(val).strip()
            if not s:
                return None
            try:
                return int(round(float(s.replace(",", "."))))
            except ValueError:
                return None

        def worker(cancel_ev, progress, finish) -> None:
            odbc_conn = None
            try:
                odbc_conn = _odbc_connect_mdb(mdb_path)
                cur = odbc_conn.cursor()
                try:
                    cur.execute("SELECT * FROM [Aktenkonto] ORDER BY [ID]")
                except Exception:
                    cur.execute("SELECT * FROM [Aktenkonto]")
                col_map = {str(d[0]).strip().lower(): i for i, d in enumerate(cur.description or []) if d and d[0]}
                rows = cur.fetchall()
                gesamt = len(rows)

                with psycopg.connect(**self._pg_connect_kwargs(pg_cfg, fibu_db)) as pg_conn:
                    with pg_conn.cursor() as pg_cur:
                        if not neu_anlegen:
                            pg_cur.execute("TRUNCATE TABLE public.aktenkonto;")
                        upsert_sql = """
                            INSERT INTO public.aktenkonto (
                                id, rechnungsnr, gegenkonto, wert, betrag, finanzkonto,
                                ust, azjahr, aznr, text, sachbearbeit, euumsatz, sync_uuid
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                        """
                        batch: list[tuple[object, ...]] = []
                        importiert = 0
                        for idx, r in enumerate(rows, start=1):
                            if cancel_ev.is_set():
                                finish(False, "FibuEA-Import abgebrochen.")
                                return
                            raw_id = _as_int(_pick(r, col_map, "ID"))
                            if raw_id is None:
                                continue
                            raw_wert = _pick(r, col_map, "Wert", "BuchDat", "Datum")
                            wert_val = raw_wert.date() if isinstance(raw_wert, datetime) else raw_wert
                            raw_rechnr = _pick(r, col_map, "RechnungsNr", "RechnungNr", "Rechnungsnr")
                            raw_gegen = _as_int(_pick(r, col_map, "Gegenkonto", "GegenKonto", "Konto"))
                            raw_betrag = _pick(r, col_map, "Betrag", "Umsatz")
                            raw_finanz = _as_int(_pick(r, col_map, "Finanzkonto", "FinanzKonto", "FKto"))
                            raw_ust = _pick(r, col_map, "USt", "Ust", "UStSatz")
                            raw_azj = _as_int(_pick(r, col_map, "AZJahr", "AzJahr", "AzJ"))
                            raw_azn = _as_int(_pick(r, col_map, "AZNr", "AzNr", "AzN"))
                            raw_text = _pick(r, col_map, "Text", "Buchungstext")
                            raw_sb = _pick(r, col_map, "Sachbearbeit", "Sachbearb", "SB")
                            raw_eu = _as_int(_pick(r, col_map, "EUUmsatz", "EuUmsatz", "EU"))
                            batch.append(
                                (
                                    raw_id,
                                    str(raw_rechnr).strip() if raw_rechnr is not None else None,
                                    raw_gegen,
                                    wert_val,
                                    raw_betrag,
                                    raw_finanz,
                                    raw_ust,
                                    raw_azj,
                                    raw_azn,
                                    str(raw_text) if raw_text is not None else None,
                                    str(raw_sb).strip() if raw_sb is not None else None,
                                    raw_eu if raw_eu is not None else 0,
                                    str(uuid.uuid4()),
                                )
                            )
                            if len(batch) >= 500:
                                pg_cur.executemany(upsert_sql, batch)
                                importiert += len(batch)
                                batch.clear()
                                progress(f"{idx} von {gesamt} Buchungen verarbeitet...", f"Tabelle: public.aktenkonto in '{fibu_db}'", val=idx, maximum=gesamt)
                        if batch:
                            pg_cur.executemany(upsert_sql, batch)
                            importiert += len(batch)
                    pg_conn.commit()
                finish(True, f"FibuEA: {importiert} von {gesamt} Buchungen aus '{mdb_path.name}' nach '{fibu_db}.public.aktenkonto' übernommen.")
            except Exception as exc_fibu:
                finish(False, f"FibuEA-Import fehlgeschlagen: {exc_fibu}")
            finally:
                if odbc_conn is not None:
                    try:
                        odbc_conn.close()
                    except Exception:
                        pass

        return self._run_with_progress_dialog(
            f"FibuEA-Import nach PostgreSQL ({fibu_db})",
            f"Lese 'Aktenkonto' aus '{mdb_path.name}'...",
            worker,
            geometry="510x170",
        )

    def _wiedervorlagen_mdb_nach_postgres_importieren(self, pg_cfg: DbConfig, mdb_path: Path, neu_anlegen: bool = True) -> tuple[bool, str]:
        if psycopg is None or sql is None:
            return False, "Das Paket 'psycopg' ist nicht installiert."
        if pyodbc is None:
            return False, "Das Paket 'pyodbc' ist nicht installiert."
        if not mdb_path.exists():
            return False, f"Datei '{mdb_path}' wurde nicht gefunden."

        fristen_db = self._effektive_fristen_pg_db(pg_cfg)
        ok_schema, schema_hinweise = pg_repariere_wiedervorlagen_schema(pg_cfg, fristen_db, neu_anlegen=neu_anlegen)
        for h in schema_hinweise:
            self._log(f"[Fristen->SQL] {h}")
        if not ok_schema:
            return False, "; ".join(schema_hinweise)

        def _pick(row_obj, col_map: dict[str, int], *candidates: str):
            for c in candidates:
                idx = col_map.get(c.lower())
                if idx is not None and idx < len(row_obj):
                    return row_obj[idx]
            return None

        def worker(cancel_ev, progress, finish) -> None:
            odbc_conn = None
            max_id_seen = 0
            try:
                odbc_conn = _odbc_connect_mdb(mdb_path)
                cur = odbc_conn.cursor()
                try:
                    cur.execute("SELECT * FROM [Wiedervorlagen] ORDER BY [Id]")
                except Exception:
                    cur.execute("SELECT * FROM [Wiedervorlagen]")
                col_map = {str(d[0]).strip().lower(): i for i, d in enumerate(cur.description or []) if d and d[0]}
                rows = cur.fetchall()
                gesamt = len(rows)

                with psycopg.connect(**self._pg_connect_kwargs(pg_cfg, fristen_db)) as pg_conn:
                    with pg_conn.cursor() as pg_cur:
                        if not neu_anlegen:
                            pg_cur.execute("TRUNCATE TABLE public.wiedervorlagen;")
                        upsert_sql = """
                            INSERT INTO public.wiedervorlagen (
                                id, aktenzeichen, datum, datum_serial, erledigt, erledigt_serial,
                                text, erledigungsvermerk, typ, sync_uuid
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (id) DO UPDATE SET
                                aktenzeichen = EXCLUDED.aktenzeichen,
                                datum = EXCLUDED.datum,
                                datum_serial = EXCLUDED.datum_serial,
                                erledigt = EXCLUDED.erledigt,
                                erledigt_serial = EXCLUDED.erledigt_serial,
                                text = EXCLUDED.text,
                                erledigungsvermerk = EXCLUDED.erledigungsvermerk,
                                typ = EXCLUDED.typ,
                                updated_at = CURRENT_TIMESTAMP;
                        """
                        batch: list[tuple[object, ...]] = []
                        importiert = 0
                        for idx, r in enumerate(rows, start=1):
                            if cancel_ev.is_set():
                                finish(False, "Fristen-Import abgebrochen.")
                                return
                            raw_id = _pick(r, col_map, "Id", "ID")
                            try:
                                rec_id = int(round(float(str(raw_id).replace(",", ".").strip())))
                            except (TypeError, ValueError):
                                continue
                            if rec_id > max_id_seen:
                                max_id_seen = rec_id
                            az_val = str(_pick(r, col_map, "Aktenzeichen", "AZ") or "").strip()
                            dt_datum, ser_datum = parse_cx_serial_datum(_pick(r, col_map, "Datum"))
                            dt_erl, ser_erl = parse_cx_serial_datum(_pick(r, col_map, "Erledigt"))
                            txt_val = str(_pick(r, col_map, "Text") or "")
                            verm_val = str(_pick(r, col_map, "Erledigungsvermerk") or "")
                            typ_val = str(_pick(r, col_map, "Typ") or "Wiedervorlage").strip() or "Wiedervorlage"
                            batch.append((rec_id, az_val, dt_datum, ser_datum, dt_erl, ser_erl, txt_val, verm_val, typ_val, f"wv-{rec_id}-{uuid.uuid4().hex[:8]}"))
                            if len(batch) >= 500:
                                pg_cur.executemany(upsert_sql, batch)
                                importiert += len(batch)
                                batch.clear()
                                progress(f"{idx} von {gesamt} Wiedervorlagen verarbeitet...", f"Tabelle: public.wiedervorlagen in '{fristen_db}'", val=idx, maximum=gesamt)
                        if batch:
                            pg_cur.executemany(upsert_sql, batch)
                            importiert += len(batch)
                    pg_conn.commit()

                id_hinweis = ""
                netz_file = self._netz_siu_path()
                if max_id_seen > 0 and netz_file.parent.exists():
                    netz_cp = read_ini_safe(netz_file)
                    akt_siu_id = get_int_flexible(netz_cp, "Wiedervorlagen", "ID", 0)
                    if max_id_seen > akt_siu_id:
                        if not netz_cp.has_section("Wiedervorlagen"):
                            netz_cp.add_section("Wiedervorlagen")
                        netz_cp.set("Wiedervorlagen", "ID", str(max_id_seen))
                        write_ini_cp1252(netz_file, netz_cp)
                        id_hinweis = f" ([Wiedervorlagen] ID in netz.siu auf {max_id_seen} aktualisiert)"

                finish(True, f"Fristen: {importiert} von {gesamt} Einträgen aus '{mdb_path.name}' nach '{fristen_db}.public.wiedervorlagen' übernommen{id_hinweis}.")
            except Exception as exc_wv_imp:
                finish(False, f"Fristen-Import fehlgeschlagen: {exc_wv_imp}")
            finally:
                if odbc_conn is not None:
                    try:
                        odbc_conn.close()
                    except Exception:
                        pass

        return self._run_with_progress_dialog(
            f"Fristen-Import nach PostgreSQL ({fristen_db})",
            f"Lese 'Wiedervorlagen' aus '{mdb_path.name}'...",
            worker,
            geometry="510x170",
        )

    def _mdb_modul_importieren(self, pg_cfg: DbConfig, mdb_path: Path, modul_prefix: str, neu_anlegen: bool = True) -> tuple[bool, str]:
        if psycopg is None or sql is None:
            return False, "Das Paket 'psycopg' ist nicht installiert."
        if pyodbc is None:
            return False, "Das Paket 'pyodbc' ist nicht installiert – Zugriff auf .mdb nicht möglich."
        if not mdb_path.exists():
            return False, f"Datei '{mdb_path}' wurde nicht gefunden."

        def worker(cancel_ev, progress, finish) -> None:
            clean_prefix = _sanitize_pg_identifier(modul_prefix, "modul")
            try:
                odbc_conn = _odbc_connect_mdb(mdb_path)
            except Exception as exc_odbc:
                finish(False, str(exc_odbc))
                return

            try:
                odbc_cur = odbc_conn.cursor()
                user_tables = [
                    str(row.table_name)
                    for row in odbc_cur.tables(tableType="TABLE")
                    if not str(row.table_name).startswith(("MSys", "~"))
                ]
                if not user_tables:
                    finish(False, f"In '{mdb_path.name}' wurden keine Benutzertabellen gefunden.")
                    return

                gesamt_tabellen = len(user_tables)
                gesamt_datensaetze = 0
                importierte_tabellen: list[str] = []

                with psycopg.connect(**self._pg_connect_kwargs(pg_cfg, pg_cfg.pg_dbname)) as pg_conn:
                    with pg_conn.cursor() as pg_cur:
                        pg_cur.execute("SET LOCAL lock_timeout = '5s';")
                        for t_idx, src_table in enumerate(user_tables, start=1):
                            if cancel_ev.is_set():
                                finish(False, "Modul-Import durch Benutzer abgebrochen.")
                                return

                            clean_tbl = _sanitize_pg_identifier(src_table, f"tab_{t_idx}")
                            target_table = (
                                clean_tbl
                                if clean_tbl == clean_prefix or clean_tbl.startswith(f"{clean_prefix}_")
                                else f"{clean_prefix}_{clean_tbl}"
                            )
                            progress(f"Tabelle {t_idx}/{gesamt_tabellen}: '{src_table}' -> 'public.{target_table}'", "Lese Quellzeilen...", val=t_idx - 1, maximum=gesamt_tabellen)

                            odbc_cur.execute(f"SELECT * FROM [{src_table}]")
                            desc = odbc_cur.description or []
                            src_rows = odbc_cur.fetchall()

                            col_specs: list[tuple[str, str]] = []
                            seen_cols: set[str] = set()
                            for c_idx, col_meta in enumerate(desc):
                                pg_c = _sanitize_pg_identifier(str(col_meta[0] or f"spalte_{c_idx + 1}"), f"spalte_{c_idx + 1}")
                                if pg_c in seen_cols:
                                    pg_c = f"{pg_c}_{c_idx + 1}"
                                seen_cols.add(pg_c)
                                col_specs.append((pg_c, _map_python_type_to_pg(col_meta[1])))

                            if neu_anlegen:
                                pg_cur.execute(sql.SQL("DROP TABLE IF EXISTS public.{} CASCADE").format(sql.Identifier(target_table)))

                            create_cols = [sql.SQL("{} {}").format(sql.Identifier(c), sql.SQL(t)) for c, t in col_specs]
                            if "sync_uuid" not in seen_cols:
                                create_cols.append(sql.SQL("sync_uuid TEXT"))
                            if "updated_at" not in seen_cols:
                                create_cols.append(sql.SQL("updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP"))

                            pg_cur.execute(sql.SQL("CREATE TABLE IF NOT EXISTS public.{} ({})").format(sql.Identifier(target_table), sql.SQL(", ").join(create_cols)))
                            pg_cur.execute(
                                sql.SQL("CREATE UNIQUE INDEX IF NOT EXISTS {} ON public.{} (sync_uuid)").format(
                                    sql.Identifier(f"uq_{target_table}_sync_uuid"[:60]),
                                    sql.Identifier(target_table),
                                )
                            )
                            if not neu_anlegen:
                                pg_cur.execute(sql.SQL("TRUNCATE TABLE public.{}").format(sql.Identifier(target_table)))

                            if src_rows:
                                insert_col_names = [c_name for c_name, _ in col_specs]
                                add_uuid = "sync_uuid" not in seen_cols
                                if add_uuid:
                                    insert_col_names.append("sync_uuid")
                                insert_stmt = sql.SQL("INSERT INTO public.{} ({}) VALUES ({})").format(
                                    sql.Identifier(target_table),
                                    sql.SQL(", ").join(sql.Identifier(c) for c in insert_col_names),
                                    sql.SQL(", ").join(sql.Placeholder() for _ in insert_col_names),
                                )
                                batch: list[tuple[object, ...]] = []
                                for r_i, raw_row in enumerate(src_rows, start=1):
                                    vals = [_normalize_odbc_value(v) for v in raw_row]
                                    if add_uuid:
                                        vals.append(str(uuid.uuid4()))
                                    batch.append(tuple(vals))
                                    if len(batch) >= 250:
                                        pg_cur.executemany(insert_stmt, batch)
                                        batch.clear()
                                        progress(
                                            f"Tabelle {t_idx}/{gesamt_tabellen}: '{src_table}' -> 'public.{target_table}'",
                                            f"Tabelle 'public.{target_table}': {r_i} von {len(src_rows)} Zeilen geschrieben...",
                                            val=t_idx - 1,
                                            maximum=gesamt_tabellen,
                                        )
                                if batch:
                                    pg_cur.executemany(insert_stmt, batch)

                            gesamt_datensaetze += len(src_rows)
                            importierte_tabellen.append(f"public.{target_table} ({len(src_rows)})")
                            progress(f"Tabelle {t_idx}/{gesamt_tabellen}: '{src_table}' -> 'public.{target_table}'", "Abgeschlossen", val=t_idx, maximum=gesamt_tabellen)

                    pg_conn.commit()

                finish(
                    True,
                    f"Modul '{modul_prefix}' aus '{mdb_path.name}' importiert ({gesamt_datensaetze} Zeilen in "
                    f"{len(importierte_tabellen)} Tabelle(n): {', '.join(importierte_tabellen)}).",
                )
            except Exception as exc_mod:
                finish(False, f"Modul-Import fehlgeschlagen: {exc_mod}")
            finally:
                try:
                    odbc_conn.close()
                except Exception:
                    pass

        return self._run_with_progress_dialog(
            f"Modul-MDB-Import ({modul_prefix}): {mdb_path.name}",
            f"Analysiere Tabellen in '{mdb_path.name}'...",
            worker,
            geometry="510x175",
        )

    def _mdb_waehlen_und_sql_ueberschreiben(self) -> None:
        cfg = self._aktuelle_db_cfg_aus_ui()
        if cfg is None:
            messagebox.showwarning("Ungültiger Port", "Der PostgreSQL-Port muss eine Zahl sein.")
            return
        if cfg.backend != "postgres":
            messagebox.showwarning("Warnung: Backend ist nicht PostgreSQL", "Bitte wählen Sie als Datenbank-Backend 'postgres', um den SQL-Bestand mit einer MDB-Datei neu aufzusetzen.")
            return

        start_dir = Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz))
        default_mdb = start_dir / "adressen.mdb"
        chosen = filedialog.askopenfilename(
            title="Vorhandene MDB-Datenbank als Quelle auswählen (Adressen, Fibu.mdb, Wiedervorlagen.mdb oder Modul-MDB)",
            initialdir=str(start_dir) if start_dir.exists() else None,
            initialfile="adressen.mdb" if default_mdb.exists() else "",
            filetypes=[("Access-Datenbank (*.mdb)", "*.mdb"), ("Alle Dateien (*.*)", "*.*")],
        )
        if not chosen:
            return

        mdb_path = Path(chosen)
        if not mdb_path.exists():
            messagebox.showwarning("Datei nicht gefunden", f"Die ausgewählte Datei '{mdb_path}' existiert nicht.")
            return

        stem_lower = mdb_path.stem.lower()
        ist_adressen_mdb = stem_lower == "adressen"
        ist_fibu_mdb = stem_lower == "fibu"
        ist_wv_mdb = stem_lower == "wiedervorlagen"

        if ist_adressen_mdb:
            modul_name, ziel_db_anzeige = "adressen", cfg.pg_dbname
        elif ist_fibu_mdb:
            modul_name, ziel_db_anzeige = "fibuea", self._effektive_fibu_pg_db(cfg)
        elif ist_wv_mdb:
            modul_name, ziel_db_anzeige = "fristen", self._effektive_fristen_pg_db(cfg)
        else:
            vorgabe_modul = _sanitize_pg_identifier(mdb_path.stem, "modul")
            gewaehltes_modul = simpledialog.askstring(
                "Modul / Tabellenpräfix festlegen",
                f"Die ausgewählte Datei '{mdb_path.name}' ist weder 'adressen.mdb', 'Fibu.mdb' noch 'Wiedervorlagen.mdb'.\n\n"
                f"Bitte geben Sie den Modul- bzw. Tabellenpräfix in PostgreSQL an (z. B. 'akte', 'zentrale' oder Name eines Zusatzmoduls):",
                initialvalue=vorgabe_modul,
                parent=self.root,
            )
            if not gewaehltes_modul:
                return
            modul_name, ziel_db_anzeige = _sanitize_pg_identifier(gewaehltes_modul, vorgabe_modul), cfg.pg_dbname

        db_komplett_neu = messagebox.askyesnocancel(
            "Warnung: PostgreSQL-Datenbank komplett löschen und neu anlegen?",
            f"Ausgewählte MDB-Quelle: {mdb_path.name} (Modul: {modul_name})\n"
            f"Ziel-Datenbank: {ziel_db_anzeige} ({cfg.pg_host}:{cfg.pg_port})\n\n"
            f"Wie soll die Ziel-Datenbank vorbereitet werden?\n\n"
            f"• JA = Komplette Datenbank '{ziel_db_anzeige}' in PostgreSQL LÖSCHEN (DROP DATABASE) und sauber NEU ANLEGEN.\n"
            f"• NEIN = Bestehende Datenbank behalten und nur die Zieltabelle(n) für '{modul_name}' neu anlegen / überschreiben.\n"
            f"• ABBRECHEN = Vorgang abbrechen.",
            icon=messagebox.WARNING,
        )
        if db_komplett_neu is None:
            self._log("[MDB->SQL] Vorgang durch Benutzer abgebrochen.")
            return

        if db_komplett_neu:
            ok_recreate, recreate_hinweise = self._pg_datenbank_komplett_neu_anlegen(cfg, ziel_db_anzeige)
            for h in recreate_hinweise:
                self._log(f"[MDB->SQL] {h}")
            if not ok_recreate:
                self._aktualisiere_datenbank_uebersicht()
                messagebox.showwarning("Datenbank-Neuaufbau fehlgeschlagen", "\n\n".join(recreate_hinweise))
                return
        else:
            ok_pg, pg_hinweise = self._pg_stelle_datenbank_und_tabelle_sicher(cfg)
            for h in pg_hinweise:
                self._log(f"[MDB->SQL] {h}")
            if not ok_pg:
                self._aktualisiere_datenbank_uebersicht()
                return

        if ist_adressen_mdb:
            ok_imp, imp_msg = self._mdb_in_postgres_importieren(cfg, mdb_path, ueberschreiben=True, tabelle_neu_anlegen=True)
        elif ist_fibu_mdb:
            ok_imp, imp_msg = self._fibu_mdb_nach_postgres_importieren(cfg, mdb_path, neu_anlegen=True)
        elif ist_wv_mdb:
            ok_imp, imp_msg = self._wiedervorlagen_mdb_nach_postgres_importieren(cfg, mdb_path, neu_anlegen=True)
        else:
            ok_imp, imp_msg = self._mdb_modul_importieren(cfg, mdb_path, modul_prefix=modul_name, neu_anlegen=True)

        self._log(f"[MDB->SQL] {imp_msg}")
        self._aktualisiere_datenbank_uebersicht()

        if not ok_imp:
            messagebox.showwarning("Warnung beim Import", imp_msg)
            return

        if ist_adressen_mdb or ist_fibu_mdb or ist_wv_mdb:
            if ist_fibu_mdb:
                self.var_mod_fibuea.set("aktiv")
            if ist_wv_mdb:
                self.var_mod_fristen.set("aktiv")
            if messagebox.askyesno(
                "Spiegel-Grundlage aktivieren (MdbSpiegelAktiv)?",
                f"Der SQL-Bestand in '{ziel_db_anzeige}' wurde erfolgreich aus '{mdb_path.name}' neu aufgebaut.\n\n"
                f"Soll die parallele MDB-Spiegelung aktiv bleiben, solange noch Alt-Programme auf MDB zugreifen?",
                icon=messagebox.WARNING,
            ):
                if ist_wv_mdb:
                    self.var_wv_mdb_spiegel.set(True)
                else:
                    self.var_mdb_spiegel.set(True)
                self._log("[MDB->SQL] Parallele MDB-Spiegelung ist aktiv (bitte Speichern klicken).")
        else:
            if modul_name == "akte":
                self.var_mod_akte.set("aktiv")
            elif modul_name == "zentrale":
                self.var_mod_zentrale.set("aktiv")
            else:
                bisher = [m.strip() for m in self.var_mod_extra.get().split(",") if m.strip()]
                if modul_name not in {m.lower() for m in bisher}:
                    bisher.append(modul_name)
                    self.var_mod_extra.set(", ".join(bisher))
            self._log(f"[MDB->SQL] Modul '{modul_name}' für die Nutzung in SokoIur vorgemerkt (bitte ggf. Speichern klicken).")

        messagebox.showinfo("Import abgeschlossen", f"{imp_msg}\n\nDer Bestand ist nun sauber für Spiegel & Module vorbereitet.")

    def _db_verbindung_testen(self) -> None:
        cfg = self._aktuelle_db_cfg_aus_ui()
        if cfg is None:
            messagebox.showwarning("Ungültiger Port", "Der PostgreSQL-Port muss eine Zahl sein.")
            return

        netz_dir = Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz))
        mdb_path = netz_dir / "adressen.mdb"
        akten_path = netz_dir / "akten.mdb"
        fibu_path = netz_dir / "fibu" / "Fibu.mdb"
        wv_path = self._finde_wv_mdb(netz_dir)

        mdb_info = f"adressen.mdb vorhanden ({mdb_path})" if mdb_path.exists() else f"adressen.mdb nicht gefunden ({mdb_path})"
        akten_info = f"akten.mdb vorhanden ({format_bytes(akten_path.stat().st_size)}, {akten_path})" if akten_path.exists() else f"akten.mdb nicht gefunden ({akten_path})"
        fibu_info = f"Fibu.mdb vorhanden ({format_bytes(fibu_path.stat().st_size)}, {fibu_path})" if fibu_path.exists() else f"Fibu.mdb nicht gefunden ({fibu_path})"
        wv_info = f"Wiedervorlagen.mdb vorhanden ({format_bytes(wv_path.stat().st_size)}, {wv_path})" if wv_path.exists() else f"Wiedervorlagen.mdb nicht gefunden ({wv_path})"

        if cfg.backend == "postgres":
            ok_pg, pg_hinweise = self._pg_stelle_datenbank_und_tabelle_sicher(cfg)
            for h in pg_hinweise:
                self._log(f"[DB-Test] {h}")
            self._aktualisiere_datenbank_uebersicht()

            if not ok_pg:
                messagebox.showwarning("Warnung: Datenbankprüfung unvollständig", "Die PostgreSQL-Prüfung konnte nicht vollständig abgeschlossen werden.\n\n" + "\n\n".join(pg_hinweise) + f"\n\n{mdb_info}\n{wv_info}\n{fibu_info}")
                return

            if mdb_path.exists() and messagebox.askyesno(
                "Warnung: Daten aus adressen.mdb importieren?",
                "Es wurde eine lokale/netzwerkweite Access-Datenbank gefunden:\n"
                + str(mdb_path)
                + "\n\nWarnung: Beim Importieren können bestehende Einträge in der PostgreSQL-Datenbank '"
                + cfg.pg_dbname
                + "' ergänzt oder überschrieben werden.\n\nMöchten Sie den Inhalt aus 'adressen.mdb' jetzt in PostgreSQL importieren?",
                icon=messagebox.WARNING,
            ):
                ok_imp, imp_msg = self._mdb_in_postgres_importieren(cfg, mdb_path, ueberschreiben=False, tabelle_neu_anlegen=False)
                self._log(f"[MDB-Import] {imp_msg}")
                pg_hinweise.append(imp_msg)
                self._aktualisiere_datenbank_uebersicht()
                if not ok_imp:
                    messagebox.showwarning("Warnung beim MDB-Import", imp_msg)

            if wv_path.exists() and messagebox.askyesno(
                "Fristen: Wiedervorlagen aus Wiedervorlagen.mdb importieren?",
                "Es wurde die Fristen-/Wiedervorlagen-Datenbank gefunden:\n"
                + str(wv_path)
                + "\n\nMöchten Sie die Tabelle 'Wiedervorlagen' jetzt nach PostgreSQL ('"
                + self._effektive_fristen_pg_db(cfg)
                + ".public.wiedervorlagen') importieren?",
                icon=messagebox.QUESTION,
            ):
                ok_w, w_msg = self._wiedervorlagen_mdb_nach_postgres_importieren(cfg, wv_path, neu_anlegen=False)
                self._log(f"[Fristen-Import] {w_msg}")
                pg_hinweise.append(w_msg)
                self._aktualisiere_datenbank_uebersicht()
                if not ok_w:
                    messagebox.showwarning("Warnung beim Fristen-Import", w_msg)

            if fibu_path.exists() and messagebox.askyesno(
                "FibuEA: Buchungen aus Fibu.mdb importieren?",
                "Es wurde die Fibu-Datenbank gefunden:\n"
                + str(fibu_path)
                + "\n\nMöchten Sie die Tabelle 'Aktenkonto' jetzt nach PostgreSQL ('"
                + self._effektive_fibu_pg_db(cfg)
                + ".public.aktenkonto') importieren?",
                icon=messagebox.QUESTION,
            ):
                ok_f, f_msg = self._fibu_mdb_nach_postgres_importieren(cfg, fibu_path, neu_anlegen=False)
                self._log(f"[Fibu-Import] {f_msg}")
                pg_hinweise.append(f_msg)
                self._aktualisiere_datenbank_uebersicht()
                if not ok_f:
                    messagebox.showwarning("Warnung beim Fibu-Import", f_msg)

            msg = "Backend-Erreichbarkeit: OK\n" + "\n\n".join(pg_hinweise) + f"\n\n{mdb_info}\n{akten_info}\n{wv_info}\n{fibu_info}"
            self._log(f"[DB-Test] {msg.replace(chr(10), ' | ')}")
            messagebox.showinfo("Datenbanktest erfolgreich", msg)
            return

        ok, grund = AdressRepository(SiuManager(), cfg).ist_online_erreichbar(timeout_sek=2.0)
        self._aktualisiere_datenbank_uebersicht()
        msg = f"Backend-Erreichbarkeit: {'OK' if ok else 'FEHLER'} ({grund})\n{mdb_info}\n{wv_info}\n{fibu_info}"
        self._log(f"[DB-Test] {msg.replace(chr(10), ' | ')}")
        if ok:
            messagebox.showinfo("Datenbanktest erfolgreich", msg)
        else:
            messagebox.showwarning("Datenbanktest", msg)

    def _ordner_waehlen(self, target_var: tk.StringVar) -> None:
        current = target_var.get().strip()
        chosen = filedialog.askdirectory(initialdir=current if current else None, title="Verzeichnis auswählen")
        if chosen:
            target_var.set(chosen)

    def _oeffne_ressource_im_browser(self, rel_path: str, fname: str, fallback_msg: str | None = None) -> None:
        for kand in (
            self.pfad_ressourcen / "html" / fname,
            get_bundled_resource(rel_path),
            Path(__file__).resolve().parent / rel_path,
            _PROJECT_ROOT / fname,
            _PROJECT_ROOT / "html" / fname,
        ):
            if kand is not None and kand.exists():
                webbrowser.open(kand.resolve().as_uri())
                return
        if fallback_msg is None:
            messagebox.showwarning("Hilfe", "Hilfedatei nicht gefunden.")
        else:
            messagebox.showinfo("Changelog", fallback_msg)

    def _hilfe_oeffnen(self, _event=None) -> None:
        self._oeffne_ressource_im_browser(self.HELP_REL_PATH, self.HELP_FILENAME)

    def _changelog_oeffnen(self, _event=None) -> None:
        self._oeffne_ressource_im_browser(
            self.CHANGELOG_REL_PATH,
            self.CHANGELOG_FILENAME,
            fallback_msg=f"SokoIur si_konfig V{self.version}",
        )

    def _log(self, text: str) -> None:
        if hasattr(self, "log_box"):
            self.log_box.configure(state="normal")
            self.log_box.insert(tk.END, f"{text}\n")
            self.log_box.see(tk.END)
            self.log_box.configure(state="disabled")

    def _spiegel_logabruf_oeffnen(self) -> None:
        self.siu.reload()
        try:
            tage = max(1, int(self.var_spiegel_log_tage.get().strip() or str(AKTEN_LOG_AUFBEWAHRUNG_TAGE)))
        except ValueError:
            tage = AKTEN_LOG_AUFBEWAHRUNG_TAGE
        log_pfad = ermittle_akten_spiegel_log_pfad(self.siu)

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Spiegel-Daemon Logabruf (Fehler der letzten {tage} Tage)")
        dlg.transient(self.root)
        dlg.grab_set()
        self._zentriere_toplevel_ueber_hauptfenster(dlg, 820, 460)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        ttk.Label(frm, text=f"Logdatei: {log_pfad}", font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 6)
        )

        txt_wrap = ttk.Frame(frm)
        txt_wrap.grid(row=1, column=0, sticky="nsew")
        txt_wrap.columnconfigure(0, weight=1)
        txt_wrap.rowconfigure(0, weight=1)

        txt = tk.Text(txt_wrap, wrap="word", font=("Consolas", 9), state="disabled")
        vsb = ttk.Scrollbar(txt_wrap, orient=tk.VERTICAL, command=txt.yview)
        txt.configure(yscrollcommand=vsb.set)
        txt.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")

        def laden() -> None:
            zeilen = bereinige_und_lese_fehlerlog(log_pfad, tage=tage)
            txt.configure(state="normal")
            txt.delete("1.0", tk.END)
            txt.insert(
                "1.0",
                "\n".join(zeilen) if zeilen else f"Keine Fehler in den letzten {tage} Tagen vorhanden.",
            )
            txt.configure(state="disabled")

        def log_leeren() -> None:
            if not log_pfad.exists():
                return
            if messagebox.askyesno(
                "Log leeren",
                "Gesamtes Fehlerprotokoll des Spiegel-Daemons wirklich löschen?",
                parent=dlg,
            ):
                log_pfad.write_text("", encoding="utf-8")
                laden()

        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(btns, text="Neu laden", command=laden).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Log leeren", command=log_leeren).pack(side=tk.LEFT)
        ttk.Button(btns, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        laden()

    def _ermittle_komponenten_pfade(self) -> list[dict[str, str]]:
        appdata_root = get_special_folder_26()
        prog_raw = self.var_pfad_prog.get().strip() if hasattr(self, "var_pfad_prog") else str(self.siu.pfad_prog)
        here = Path(__file__).resolve().parent

        dist_aktes_dir = here / "dist" / "aktes"
        if not dist_aktes_dir.exists():
            dist_aktes_dir = _PROJECT_ROOT / "Akte" / "dist" / "aktes"

        bekannte_labels: dict[str, tuple[str, Path]] = {
            "si_konfig.exe": ("si_konfig", appdata_root / "si_konfig"),
            "aktes.exe": ("Akte (aktes)", appdata_root / "SokoIur"),
            "akte.exe": ("Akte-Kompatibilität (akte.exe)", appdata_root / "SokoIur"),
            "akte_spiegel_daemon.exe": ("Spiegel-Daemon", appdata_root / "SokoIur" / "Spiegel"),
            "aeportal.exe": ("Aktenportal (AEPortal)", appdata_root / "SokoIur" / "AEPortal"),
            "adresse.exe": ("Adresse", appdata_root / "SokoIur"),
            "fibuea.exe": ("FibuEA", appdata_root / "SokoIur" / "FibuEA"),
            "fristen.exe": ("Fristen", appdata_root / "SokoIur" / "Fristen"),
            "sizentrale.exe": ("SiZentrale (sizentrale)", appdata_root / "SokoIur" / "SiZentrale"),
            "aktenbh.exe": ("SI Aktenbuchhaltung", appdata_root / "SokoIur" / "AktenBH"),
            "sokoiur_tb_host.exe": ("Thunderbird Native Host", appdata_root / "SokoIur"),
        }

        ignorierte_exes = {
            "python.exe",
            "pythonw.exe",
            "vc_redist.x64.exe",
            "unins000.exe",
        }

        kandidaten_exes: list[tuple[str, Path, Path]] = []
        gesehen_keys: set[str] = set()

        def _register_exe(exe_file: Path) -> None:
            low_name = exe_file.name.lower()
            if not low_name.endswith(".exe") or low_name in ignorierte_exes:
                return
            if low_name in gesehen_keys:
                return
            gesehen_keys.add(low_name)
            if low_name in bekannte_labels:
                label, appdata_dir = bekannte_labels[low_name]
            else:
                stem = exe_file.stem
                label = f"{stem} ({low_name})"
                appdata_dir = appdata_root / "SokoIur" / stem
            kandidaten_exes.append((label, exe_file, appdata_dir))

        if dist_aktes_dir.exists() and dist_aktes_dir.is_dir():
            try:
                for p in sorted(dist_aktes_dir.glob("*.exe"), key=lambda x: x.name.lower()):
                    if p.is_file():
                        _register_exe(p)
            except OSError:
                pass

        prog_dir = Path(prog_raw) if (prog_raw and prog_raw != ".") else None
        if prog_dir and prog_dir.exists() and prog_dir.is_dir():
            try:
                for p in sorted(prog_dir.glob("*.exe"), key=lambda x: x.name.lower()):
                    if p.is_file():
                        _register_exe(p)
            except OSError:
                pass

        tb_host_cand = Path(r"C:\Program Files\si_akte\thunderbird_bridge\sokoiur_tb_host.exe")
        if tb_host_cand.exists():
            _register_exe(tb_host_cand)

        if not kandidaten_exes:
            for low_name, (label, appdata_dir) in bekannte_labels.items():
                exe_name = "NcSiSync.exe" if low_name == "ncsisync.exe" else (
                    "AEPortal.exe" if low_name == "aeportal.exe" else (
                        "Adresse.exe" if low_name == "adresse.exe" else (
                            "FibuEA.exe" if low_name == "fibuea.exe" else (
                                "Fristen.exe" if low_name == "fristen.exe" else low_name
                            )
                        )
                    )
                )
                kandidaten_exes.append((label, dist_aktes_dir / exe_name, appdata_dir))

        zeilen: list[dict[str, str]] = []
        for label, prog_pfad, appdata_pfad in kandidaten_exes:
            try:
                if prog_pfad.exists() and prog_pfad.is_file():
                    exe_anzeige = str(prog_pfad)
                    status = "EXE gefunden"
                else:
                    exe_anzeige = f"{prog_pfad} (nicht gefunden)"
                    status = "Fehlt im Suchpfad"
            except OSError:
                exe_anzeige = f"{prog_pfad} (nicht erreichbar)"
                status = "Fehlt im Suchpfad"

            appdata_anzeige = f"{appdata_pfad} ({'vorhanden' if appdata_pfad.exists() else 'wird bei Bedarf angelegt'})"
            zeilen.append({
                "komponente": label,
                "exe_pfad": exe_anzeige,
                "appdata_pfad": appdata_anzeige,
                "status": status,
            })
        return zeilen

    def _aktualisiere_komponenten_pfade_tabelle(self) -> None:
        if not hasattr(self, "komp_tree"):
            return
        for item in self.komp_tree.get_children():
            self.komp_tree.delete(item)
        for eintrag in self._ermittle_komponenten_pfade():
            self.komp_tree.insert(
                "",
                tk.END,
                values=(
                    eintrag["komponente"],
                    eintrag["exe_pfad"],
                    eintrag["appdata_pfad"],
                    eintrag["status"],
                ),
            )

    def _ermittle_spiegel_daemon_pfad(self) -> Path:
        kandidaten: list[Path] = []
        prog_raw = self.var_pfad_prog.get().strip() if hasattr(self, "var_pfad_prog") else str(self.siu.pfad_prog)
        netz_raw = self.var_pfad_netz.get().strip() if hasattr(self, "var_pfad_netz") else str(self.siu.pfad_netz)
        here = Path(__file__).resolve().parent

        for basis_str in (prog_raw, netz_raw):
            if basis_str and basis_str != ".":
                b = Path(basis_str)
                kandidaten.extend([
                    b / "akte_spiegel_daemon.exe",
                    b / "akte_spiegel_daemon.py",
                ])

        kandidaten.extend([
            here / "akte_spiegel_daemon.exe",
            here / "akte_spiegel_daemon.py",
            Path(r"C:\Program Files\si_akte\akte_spiegel_daemon.exe"),
        ])

        for cand in kandidaten:
            if cand.exists():
                return cand

        if prog_raw and prog_raw != ".":
            return Path(prog_raw) / "akte_spiegel_daemon.exe"
        return here / "akte_spiegel_daemon.py"

    def _metadaten_abgleich_oeffnen(self) -> None:
        from si_konfig_abgleich import oeffne_akten_metadaten_abgleich_dialog

        cfg = self._aktuelle_db_cfg_aus_ui()
        if cfg is None:
            messagebox.showwarning("Ungültiger Port", "Der PostgreSQL-Port muss eine Zahl sein.")
            return
        netz_pfad = self._netz_siu_path().parent if hasattr(self, "_netz_siu_path") else self.siu.pfad_netz
        oeffne_akten_metadaten_abgleich_dialog(
            self.root,
            siu=self.siu,
            db_cfg=cfg,
            netz_pfad=netz_pfad,
        )

    def _fenster_aufbauen(self) -> None:
        self.root.title(f"SokoIur Konfiguration (si_konfig) V{self.version}")
        sw = max(640, int(self.root.winfo_screenwidth()))
        sh = max(420, int(self.root.winfo_screenheight()))
        init_w = min(1080, max(640, int(sw * 0.92)))
        init_h = min(820, max(420, int(sh * 0.82)))
        self.root.minsize(640, 420)
        self.root.geometry(f"{init_w}x{init_h}")

        icon_cand = get_bundled_resource(self.ICON_FILENAME) or (self.pfad_ressourcen / self.ICON_FILENAME)
        if platform.system() == "Windows" and icon_cand and icon_cand.exists():
            try:
                self.root.iconbitmap(default=str(icon_cand))
            except tk.TclError:
                pass

        menubar = tk.Menu(self.root)
        info_menu = tk.Menu(menubar, tearoff=0)
        info_menu.add_command(label="Hilfe (F1)", accelerator="F1", command=self._hilfe_oeffnen)
        info_menu.add_command(label="Changelog", command=self._changelog_oeffnen)
        menubar.add_cascade(label="Info", menu=info_menu)
        self.root.config(menu=menubar)

        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=0)
        self.root.rowconfigure(2, weight=0)

        nb = ttk.Notebook(self.root)
        nb.grid(row=0, column=0, sticky="nsew", padx=10, pady=(10, 4))

        # Tab 1: Pfade & Darstellung (lokal.siu)
        scroll_pfade = _ScrollableTab(nb, padding=12)
        nb.add(scroll_pfade, text="Pfade & Darstellung")
        tab_pfade = scroll_pfade.inner
        tab_pfade.columnconfigure(1, weight=1)

        pfad_rows = [
            ("Netzwerkpfad (Netz):", self.var_pfad_netz),
            ("cX-ProgOrdner (Prog):", self.var_pfad_prog),
            ("Offline-Puffer (Offline):", self.var_pfad_offline),
            ("Backup-Verzeichnis (Backup):", self.var_pfad_backup),
        ]
        for r_idx, (lbl, var) in enumerate(pfad_rows):
            ttk.Label(tab_pfade, text=lbl).grid(row=r_idx, column=0, sticky="e", padx=(0, 8), pady=4)
            ttk.Entry(tab_pfade, textvariable=var).grid(row=r_idx, column=1, sticky="ew", pady=4)
            ttk.Button(tab_pfade, text="...", width=4, command=lambda v=var: self._ordner_waehlen(v)).grid(
                row=r_idx, column=2, padx=(6, 0)
            )

        ttk.Checkbutton(tab_pfade, text="Offline-Modus aktiv (Offline=1)", variable=self.var_offline_aktiv).grid(
            row=4, column=1, sticky="w", pady=(8, 2)
        )
        ttk.Checkbutton(tab_pfade, text="Offline-Abgleich ausstehend (SyncAusstehend=1)", variable=self.var_offline_sync).grid(
            row=5, column=1, sticky="w", pady=2
        )

        fonts = sorted({f for f in tkfont.families() if not f.startswith("@")}) or ["Segoe UI", "Arial", "Consolas"]
        ttk.Label(tab_pfade, text="Schriftart:").grid(row=6, column=0, sticky="e", padx=(0, 8), pady=(12, 4))
        ttk.Combobox(tab_pfade, textvariable=self.var_font_family, values=fonts, state="readonly").grid(
            row=6, column=1, sticky="ew", pady=(12, 4)
        )
        ttk.Label(tab_pfade, text="Schriftgröße (pt):").grid(row=7, column=0, sticky="e", padx=(0, 8), pady=4)
        ttk.Spinbox(tab_pfade, from_=8, to=20, textvariable=self.var_font_size, width=8).grid(
            row=7, column=1, sticky="w", pady=4
        )
        ttk.Label(tab_pfade, text="Feldhöhe (Zuschlag px):").grid(row=8, column=0, sticky="e", padx=(0, 8), pady=4)
        ttk.Spinbox(tab_pfade, from_=0, to=12, textvariable=self.var_field_ipady, width=8).grid(
            row=8, column=1, sticky="w", pady=4
        )

        ffs_frame = ttk.LabelFrame(
            tab_pfade,
            text="Arbeitsplatz-Dateispiegelung (Notebook / FreeFileSync in lokal.siu – bei stationären PCs auslassen)",
            padding=8,
        )
        ffs_frame.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(10, 4))
        ffs_frame.columnconfigure(1, weight=1)

        ttk.Checkbutton(
            ffs_frame,
            text="Netzwerklaufwerk lokal spiegeln (für Notebooks aktivieren; stationäre Arbeitsplätze benötigen dies nicht)",
            variable=self.var_netz_spiegel_aktiv,
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))

        ttk.Label(ffs_frame, text="Lokaler Spiegelordner:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(ffs_frame, textvariable=self.var_netz_spiegel_ordner).grid(row=1, column=1, sticky="ew", pady=2)
        ttk.Button(ffs_frame, text="...", width=4, command=lambda: self._ordner_waehlen(self.var_netz_spiegel_ordner)).grid(
            row=1, column=2, padx=(6, 0)
        )

        ttk.Label(ffs_frame, text="FreeFileSync.exe:").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(ffs_frame, textvariable=self.var_netz_spiegel_ffs_exe).grid(row=2, column=1, sticky="ew", pady=2)
        ttk.Button(
            ffs_frame,
            text="...",
            width=4,
            command=lambda: self._datei_waehlen(
                self.var_netz_spiegel_ffs_exe,
                "FreeFileSync.exe auswählen",
                [("Ausführbare Datei (*.exe)", "*.exe"), ("Alle Dateien (*.*)", "*.*")],
            ),
        ).grid(row=2, column=2, padx=(6, 0))

        ttk.Label(ffs_frame, text="FreeFileSync-Batch (*.ffs_batch):").grid(row=3, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(ffs_frame, textvariable=self.var_netz_spiegel_batch).grid(row=3, column=1, sticky="ew", pady=2)
        ttk.Button(
            ffs_frame,
            text="...",
            width=4,
            command=lambda: self._datei_waehlen(
                self.var_netz_spiegel_batch,
                "FreeFileSync-Batchdatei auswählen",
                [("FreeFileSync Batch (*.ffs_batch)", "*.ffs_batch"), ("Alle Dateien (*.*)", "*.*")],
            ),
        ).grid(row=3, column=2, padx=(6, 0))

        ttk.Checkbutton(
            ffs_frame,
            text="Bei Online-Rückkehr automatisch zurückspiegeln",
            variable=self.var_netz_spiegel_auto_rueck,
        ).grid(row=4, column=1, columnspan=2, sticky="w", pady=(4, 0))

        ttk.Checkbutton(
            ffs_frame,
            text="Vor Rückspiegelung nach Online-Rückkehr abfragen (z. B. bei Tethering unterwegs)",
            variable=self.var_netz_spiegel_abfrage_vor_rueck,
        ).grid(row=5, column=1, columnspan=2, sticky="w", pady=(2, 0))

        ffs_ctrl = ttk.Frame(ffs_frame)
        ffs_ctrl.grid(row=6, column=1, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Button(
            ffs_ctrl,
            text="Sync entfernen",
            command=self._synchronisierung_entfernen,
        ).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(
            ffs_ctrl,
            text="FFS-Code prüfen",
            command=lambda: self._pruefe_freefilesync_veraenderung(interaktiv=True),
        ).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(
            ffs_ctrl,
            text="Notebook-Sync-Assistent…",
            command=self._notebook_sync_assistent_oeffnen,
        ).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(
            ffs_ctrl,
            text="Jetzt mit FreeFileSync abgleichen",
            command=self._freefilesync_jetzt_starten,
        ).pack(side=tk.RIGHT)

        tab_pfade.rowconfigure(10, weight=1)
        komp_frame = ttk.LabelFrame(
            tab_pfade,
            text="Tatsächliche Komponentenpfade (*.exe / Kompatibilitäts-Prog & %APPDATA%)",
            padding=8,
        )
        komp_frame.grid(row=10, column=0, columnspan=3, sticky="nsew", pady=(8, 0))
        komp_frame.columnconfigure(0, weight=1)
        komp_frame.rowconfigure(1, weight=1)

        ttk.Label(
            komp_frame,
            text="Hinweis: 'Prog' ist der Kompatibilitätsordner (alte EXE / Starter). Unten stehen der tatsächliche EXE-Fundort und der %APPDATA%-Pfad.",
            foreground="#475569",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))

        komp_cols = ("komponente", "exe_pfad", "appdata_pfad", "status")
        self.komp_tree = ttk.Treeview(komp_frame, columns=komp_cols, show="headings", height=5)
        self.komp_tree.heading("komponente", text="Komponente")
        self.komp_tree.heading("exe_pfad", text="Tatsächlicher *.exe-Pfad (Kompatibilität / Build / Netz)")
        self.komp_tree.heading("appdata_pfad", text="%APPDATA%-Pfad")
        self.komp_tree.heading("status", text="Status")

        self.komp_tree.column("komponente", width=185, anchor="w")
        self.komp_tree.column("exe_pfad", width=360, anchor="w")
        self.komp_tree.column("appdata_pfad", width=290, anchor="w")
        self.komp_tree.column("status", width=130, anchor="w")

        komp_scroll = ttk.Scrollbar(komp_frame, orient=tk.VERTICAL, command=self.komp_tree.yview)
        self.komp_tree.configure(yscrollcommand=komp_scroll.set)
        self.komp_tree.grid(row=1, column=0, sticky="nsew")
        komp_scroll.grid(row=1, column=1, sticky="ns")
        self._aktualisiere_komponenten_pfade_tabelle()

        # Tab 2: Datenbank & PostgreSQL (netz.siu)
        scroll_db = _ScrollableTab(nb, padding=10)
        nb.add(scroll_db, text="Datenbank & PostgreSQL")

        # Tab 3: Offlinepostgres
        scroll_off_pg = _ScrollableTab(nb, padding=12)
        nb.add(scroll_off_pg, text="Offlinepostgres")
        tab_off_pg = scroll_off_pg.inner
        tab_off_pg.columnconfigure(1, weight=1)
        tab_off_pg.rowconfigure(9, weight=1)

        ttk.Label(
            tab_off_pg,
            text="Lokale PostgreSQL-Datenbank für den Notebookbetrieb (Spiegelung aller Tabellen aus public – inkl. künftiger Tabellen)",
            font=("Segoe UI", 9, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        off_rows = [
            ("Lokaler Host / IP:", self.var_off_pg_host, False),
            ("Port:", self.var_off_pg_port, False),
            ("Lokaler Datenbankname:", self.var_off_pg_db, False),
            ("Benutzername:", self.var_off_pg_user, False),
            ("Passwort:", self.var_off_pg_pw, True),
            ("SSL-Modus:", self.var_off_pg_ssl, False),
        ]
        for r_i, (lbl, var, is_pw) in enumerate(off_rows, start=1):
            ttk.Label(tab_off_pg, text=lbl).grid(row=r_i, column=0, sticky="e", padx=(0, 8), pady=3)
            ttk.Entry(tab_off_pg, textvariable=var, show="*" if is_pw else "").grid(row=r_i, column=1, sticky="ew", pady=3)

        off_btn_bar = _FlowButtonBar(tab_off_pg)
        off_btn_bar.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(8, 4))
        for b_txt, b_cmd in (
            ("Einrichtungsassistent…", self._offline_pg_assistent_oeffnen),
            ("Verbindungsdaten speichern", lambda: self._speichere_offline_pg_aus_ui(True)),
            ("Netzwerk-DB jetzt spiegeln (alle Tabellen)", self._offline_pg_spiegeln_ausfuehren),
            ("Lokale Tabellen prüfen", self._offline_pg_tabellen_anzeigen),
        ):
            off_btn_bar.add_widget(ttk.Button(off_btn_bar, text=b_txt, command=b_cmd))

        ttk.Label(tab_off_pg, textvariable=self.var_off_pg_status, foreground="#334155").grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(2, 6)
        )

        off_list_frm = ttk.LabelFrame(tab_off_pg, text="Gespiegelte Tabellen in lokaler Offline-Postgres", padding=6)
        off_list_frm.grid(row=9, column=0, columnspan=2, sticky="nsew")
        off_list_frm.columnconfigure(0, weight=1)
        off_list_frm.rowconfigure(0, weight=1)

        self.off_pg_tree = ttk.Treeview(off_list_frm, columns=("tbl", "cnt", "st"), show="headings", height=6)
        self.off_pg_tree.heading("tbl", text="Tabelle")
        self.off_pg_tree.heading("cnt", text="Datensätze")
        self.off_pg_tree.heading("st", text="Status")
        self.off_pg_tree.column("tbl", width=260, anchor="w")
        self.off_pg_tree.column("cnt", width=110, anchor="e")
        self.off_pg_tree.column("st", width=240, anchor="w")
        self.off_pg_tree.grid(row=0, column=0, sticky="nsew")
        self._offline_pg_tabellen_anzeigen()
        tab_db = scroll_db.inner
        tab_db.columnconfigure(1, weight=1)
        tab_db.rowconfigure(17, weight=1)

        ttk.Label(tab_db, text="Datenbank-Backend:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Combobox(
            tab_db,
            textvariable=self.var_db_backend,
            values=["postgres", "mdb"],
            state="readonly",
            width=18,
        ).grid(row=0, column=1, sticky="w", pady=2)

        ttk.Checkbutton(
            tab_db,
            text="Parallele MDB-Spiegelung aktiv (MdbSpiegelAktiv – später abschaltbar)",
            variable=self.var_mdb_spiegel,
        ).grid(row=1, column=1, sticky="w", pady=1)

        ttk.Checkbutton(
            tab_db,
            text="Wiedervorlagen-MDB-Spiegel aktiv (WiedervorlagenMdbSpiegelAktiv – MDB gewinnt im Zweifel)",
            variable=self.var_wv_mdb_spiegel,
        ).grid(row=2, column=1, sticky="w", pady=1)

        ttk.Label(tab_db, text="Spiegel-Daemon ([AktenSpiegel]):").grid(row=3, column=0, sticky="e", padx=(0, 8), pady=2)
        daemon_row1 = ttk.Frame(tab_db)
        daemon_row1.grid(row=3, column=1, sticky="ew", pady=2)
        ttk.Label(daemon_row1, text="Intervall (Sek.):").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(daemon_row1, textvariable=self.var_spiegel_intervall, width=6).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(daemon_row1, text="Debounce (Sek.):").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(daemon_row1, textvariable=self.var_spiegel_debounce, width=5).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(daemon_row1, text="Ping-Intervall (Sek.):").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(daemon_row1, textvariable=self.var_spiegel_ping_intervall, width=6).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(daemon_row1, text="Log-Tage:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(daemon_row1, textvariable=self.var_spiegel_log_tage, width=5).pack(side=tk.LEFT)

        ttk.Label(tab_db, text="Arbeitsplätze (Ping, ';'-getrennt):").grid(row=4, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(tab_db, textvariable=self.var_spiegel_arbeitsplaetze).grid(row=4, column=1, sticky="ew", pady=2)

        ttk.Label(tab_db, text="Spiegel-Daemon Pfad:").grid(row=5, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(tab_db, textvariable=self.var_spiegel_daemon_pfad, state="readonly").grid(row=5, column=1, sticky="ew", pady=2)

        pg_fields = [
            ("PostgreSQL Host / IP:", self.var_pg_host, False),
            ("PostgreSQL Port:", self.var_pg_port, False),
            ("Datenbankname (Standard):", self.var_pg_db, False),
            ("FibuEA-Datenbank (optional):", self.var_pg_fibu_db, False),
            ("Fristen-Datenbank (optional):", self.var_pg_fristen_db, False),
            ("Benutzername:", self.var_pg_user, False),
            ("Passwort:", self.var_pg_pw, True),
            ("SSL-Modus:", self.var_pg_ssl, False),
        ]
        for idx, (lbl, var, is_pw) in enumerate(pg_fields, start=6):
            ttk.Label(tab_db, text=lbl).grid(row=idx, column=0, sticky="e", padx=(0, 8), pady=2)
            if lbl.startswith("Benutzername"):
                usr_row = ttk.Frame(tab_db)
                usr_row.grid(row=idx, column=1, sticky="ew", pady=2)
                usr_row.columnconfigure(0, weight=1)
                ttk.Entry(usr_row, textvariable=var).grid(row=0, column=0, sticky="ew")
                ttk.Checkbutton(
                    usr_row,
                    text="Automatisch in Kleinschreibung (PostgreSQL-Standard)",
                    variable=self.var_pg_user_lowercase,
                ).grid(row=0, column=1, padx=(8, 0))
            elif is_pw:
                pw_row = ttk.Frame(tab_db)
                pw_row.grid(row=idx, column=1, sticky="ew", pady=2)
                pw_row.columnconfigure(0, weight=1)
                ttk.Entry(pw_row, textvariable=var, show="*").grid(row=0, column=0, sticky="ew")
                ttk.Checkbutton(
                    pw_row,
                    text="Verschlüsselt speichern (DPAPI-Fallback; kein Credential-Store-Zwang)",
                    variable=self.var_pg_pw_verschluesseln,
                ).grid(row=0, column=1, padx=(8, 0))
            else:
                ttk.Entry(tab_db, textvariable=var).grid(row=idx, column=1, sticky="ew", pady=2)

        ttk.Label(tab_db, text="Backup-Verzeichnis:").grid(row=14, column=0, sticky="e", padx=(0, 8), pady=2)
        bkp_row_db = ttk.Frame(tab_db)
        bkp_row_db.grid(row=14, column=1, sticky="ew", pady=2)
        bkp_row_db.columnconfigure(0, weight=1)
        ttk.Entry(bkp_row_db, textvariable=self.var_pfad_backup).grid(row=0, column=0, sticky="ew")
        ttk.Button(
            bkp_row_db,
            text="...",
            width=4,
            command=lambda: self._ordner_waehlen(self.var_pfad_backup),
        ).grid(row=0, column=1, padx=(6, 0))

        db_btn_bar = _FlowButtonBar(tab_db)
        db_btn_bar.grid(row=15, column=0, columnspan=2, sticky="ew", pady=(6, 2))
        for btn_txt, cmd in (
            ("Datenbankverbindung testen", self._db_verbindung_testen),
            ("Bestand aktualisieren", self._aktualisiere_datenbank_uebersicht),
            ("MDB-Migration / Sync (manuell)…", lambda: oeffne_mdb_migration_dialog(self.root, siu=self.siu, db_cfg=self._aktuelle_db_cfg_aus_ui(), netz_pfad=self._netz_siu_path().parent, backup_dir=self._effektives_backup_verzeichnis())),
            ("Abgleich SIU ↔ PG (Beschreibungen, Rollen/Form & Spesen)…", self._metadaten_abgleich_oeffnen),
            ("DB-Backup erstellen…", self._pg_backup_erstellen),
            ("DB-Restore einspielen…", self._pg_restore_einspielen),
            ("Komprimieren / Reorganisieren…", self._datenbank_komprimieren_reorganisieren),
            ("Spiegel prüfen / reparieren…", self._spiegel_paare_pruefen_und_reparieren),
            ("Rückspiegelung prüfen / starten", lambda: self._rueckspiegelung_wenn_beides_online(interaktiv=True)),
            ("Spiegel-Logabruf…", self._spiegel_logabruf_oeffnen),
        ):
            db_btn_bar.add_widget(ttk.Button(db_btn_bar, text=btn_txt, command=cmd))

        db_status_row = ttk.Frame(tab_db)
        db_status_row.grid(row=16, column=0, columnspan=2, sticky="ew", pady=(0, 3))
        self.db_uebersicht_status_var = tk.StringVar(value="Bestand wird geladen...")
        ttk.Label(db_status_row, textvariable=self.db_uebersicht_status_var, foreground="#334155").pack(side=tk.LEFT)
        ttk.Label(
            db_status_row,
            text="(Markierte DB/MDB in der Tabelle wird für Backup, Restore & Reorganisation genutzt)",
            foreground="#64748b",
        ).pack(side=tk.RIGHT)

        list_frame = ttk.LabelFrame(tab_db, text="Vorhandene & erforderliche Datenbanken / Datensätze", padding=6)
        list_frame.grid(row=17, column=0, columnspan=2, sticky="nsew", pady=(2, 0))
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)

        cols = ("db", "rolle", "status", "anzahl", "info")
        self.db_tree = ttk.Treeview(list_frame, columns=cols, show="headings", height=6)
        self.db_tree.heading("db", text="Datenbank / Quelle")
        self.db_tree.heading("rolle", text="Typ / Rolle")
        self.db_tree.heading("status", text="Status / Tabelle")
        self.db_tree.heading("anzahl", text="Datensätze")
        self.db_tree.heading("info", text="Größe / Details")

        self.db_tree.column("db", width=165, anchor="w")
        self.db_tree.column("rolle", width=155, anchor="w")
        self.db_tree.column("status", width=220, anchor="w")
        self.db_tree.column("anzahl", width=115, anchor="e")
        self.db_tree.column("info", width=300, anchor="w")

        tree_scroll = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.db_tree.yview)
        self.db_tree.configure(yscrollcommand=tree_scroll.set)
        self.db_tree.grid(row=0, column=0, sticky="nsew")
        tree_scroll.grid(row=0, column=1, sticky="ns")

        # Tab 4: Nextcloud CardDAV, Passwort & Module
        scroll_nc = _ScrollableTab(nb, padding=12)
        nb.add(scroll_nc, text="Nextcloud, Schutz & Module")
        tab_nc = scroll_nc.inner
        tab_nc.columnconfigure(1, weight=1)

        nc_rows = [
            ("Nextcloud-URL (https):", self.var_nc_url, False),
            ("Nextcloud-Benutzer:", self.var_nc_user, False),
            ("CardDAV-URL / Slug:", self.var_carddav_url, False),
            ("Nextcloud App-Passwort:", self.var_nc_app_pw, True),
            ("Neues Sync-Passwort:", self.var_prog_pw_neu, True),
        ]
        for idx, (lbl, var, is_pw) in enumerate(nc_rows):
            ttk.Label(tab_nc, text=lbl).grid(row=idx, column=0, sticky="e", padx=(0, 8), pady=2)
            ttk.Entry(tab_nc, textvariable=var, show="*" if is_pw else "").grid(row=idx, column=1, sticky="ew", pady=2)

        ttk.Label(tab_nc, text="Status App-Passwort:").grid(row=5, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Label(tab_nc, textvariable=self.var_nc_app_pw_status, foreground="#334155").grid(
            row=5, column=1, sticky="w", pady=2
        )

        ttk.Label(tab_nc, text="Sync-Richtung:").grid(row=6, column=0, sticky="e", padx=(0, 8), pady=3)
        ttk.Combobox(
            tab_nc,
            textvariable=self.var_sync_dir,
            values=["BIDIREKTIONAL", "NUR_EXPORT", "NUR_IMPORT"],
            state="readonly",
            width=20,
        ).grid(row=6, column=1, sticky="w", pady=3)

        ttk.Checkbutton(tab_nc, text="Automatischer Sync beim Start", variable=self.var_auto_sync).grid(
            row=7, column=1, sticky="w", pady=1
        )
        ttk.Checkbutton(tab_nc, text="Sync-Programmpasswort aktiv", variable=self.var_prog_pw_aktiv).grid(
            row=8, column=1, sticky="w", pady=1
        )

        ttk.Separator(tab_nc, orient=tk.HORIZONTAL).grid(row=9, column=0, columnspan=2, sticky="ew", pady=6)
        ttk.Checkbutton(
            tab_nc,
            text="si_konfig beim Start mit Passwort schützen (in netz.siu)",
            variable=self.var_konfig_pw_aktiv,
        ).grid(row=10, column=1, sticky="w", pady=1)

        ttk.Label(tab_nc, text="Neues si_konfig-Passwort:").grid(row=11, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(tab_nc, textvariable=self.var_konfig_pw_neu, show="*").grid(row=11, column=1, sticky="ew", pady=2)

        ttk.Label(tab_nc, text="Passwort bestätigen:").grid(row=12, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(tab_nc, textvariable=self.var_konfig_pw_bestaetigen, show="*").grid(row=12, column=1, sticky="ew", pady=2)

        ttk.Separator(tab_nc, orient=tk.HORIZONTAL).grid(row=13, column=0, columnspan=2, sticky="ew", pady=6)
        ttk.Label(tab_nc, text="Modul Akte:").grid(row=14, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(tab_nc, textvariable=self.var_mod_akte).grid(row=14, column=1, sticky="ew", pady=2)
        ttk.Label(tab_nc, text="Modul Zentrale:").grid(row=15, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(tab_nc, textvariable=self.var_mod_zentrale).grid(row=15, column=1, sticky="ew", pady=2)
        ttk.Label(tab_nc, text="Modul FibuEA:").grid(row=16, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(tab_nc, textvariable=self.var_mod_fibuea).grid(row=16, column=1, sticky="ew", pady=2)
        ttk.Label(tab_nc, text="Modul Fristen:").grid(row=17, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(tab_nc, textvariable=self.var_mod_fristen).grid(row=17, column=1, sticky="ew", pady=2)
        ttk.Label(tab_nc, text="Aktennotizen-Ordner (relativ zu Netz):").grid(row=18, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(tab_nc, textvariable=self.var_fristen_notizen_dir).grid(row=18, column=1, sticky="ew", pady=2)
        ttk.Label(tab_nc, text="Weitere / künftige Module:").grid(row=19, column=0, sticky="e", padx=(0, 8), pady=2)
        ttk.Entry(tab_nc, textvariable=self.var_mod_extra).grid(row=19, column=1, sticky="ew", pady=2)

        # Tab 5: Thunderbird-Installer (MailEingang-Workflow ohne Native Messaging)
        scroll_tb = _ScrollableTab(nb, padding=12)
        nb.add(scroll_tb, text="Thunderbird-Installer")
        tab_tb = scroll_tb.inner
        tab_tb.columnconfigure(1, weight=1)

        ttk.Label(
            tab_tb,
            text=r"Thunderbird MailEingang-Export (Add-on .xpi & Ordner <Netzpfad>\MailEingang\)",
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        self.var_tb_maileingang_dir = tk.StringVar(
            value=str(Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz)) / "MailEingang")
        )
        self.var_tb_xpi_pfad = tk.StringVar(value="")
        self.var_tb_xpi_status_txt = tk.StringVar(value="Wird geprüft...")

        def _tb_installer_refresh() -> None:
            netz_p = Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz))
            me_dir = netz_p / "MailEingang"
            self.var_tb_maileingang_dir.set(str(me_dir))
            here = Path(__file__).resolve().parent
            kandidaten = [
                here / "thunderbird_bridge" / "sokoiur_akte_tb_maileingang.xpi",
                here / "thunderbird_bridge" / "sokoiur_akte_tb.xpi",
                Path(r"C:\Program Files\si_akte\thunderbird_bridge\sokoiur_akte_tb_maileingang.xpi"),
                Path(r"C:\Program Files\si_akte\thunderbird_bridge\sokoiur_akte_tb.xpi"),
            ]
            gefunden = next((p for p in kandidaten if p.exists()), kandidaten[0])
            self.var_tb_xpi_pfad.set(str(gefunden))
            me_status = "vorhanden" if me_dir.exists() else "wird beim Anlegen erstellt"
            xpi_status = "vorhanden" if gefunden.exists() else "nicht gefunden"
            self.var_tb_xpi_status_txt.set(f"XPI: {xpi_status} | MailEingang: {me_status}")

        def _tb_maileingang_anlegen() -> None:
            netz_p = Path(self.var_pfad_netz.get().strip() or str(self.siu.pfad_netz))
            me_dir = netz_p / "MailEingang"
            (me_dir / "_Importiert").mkdir(parents=True, exist_ok=True)
            _tb_installer_refresh()
            self._log(f"[Thunderbird-Installer] Ordner angelegt: {me_dir}")
            messagebox.showinfo("MailEingang angelegt", f"Ordner bereit:\n{me_dir}")

        def _tb_xpi_in_thunderbird_oeffnen() -> None:
            _tb_installer_refresh()
            xpi_p = Path(self.var_tb_xpi_pfad.get().strip())
            if not xpi_p.exists():
                messagebox.showwarning("XPI fehlt", f"Add-on-Datei nicht gefunden:\n{xpi_p}")
                return
            for tb_cand in (
                Path(r"C:\Program Files\Mozilla Thunderbird\thunderbird.exe"),
                Path(r"C:\Program Files (x86)\Mozilla Thunderbird\thunderbird.exe"),
            ):
                if tb_cand.exists():
                    subprocess.Popen([str(tb_cand), str(xpi_p)], cwd=str(tb_cand.parent))
                    self._log(f"[Thunderbird-Installer] Thunderbird mit {xpi_p.name} gestartet.")
                    return
            messagebox.showinfo(
                "Add-on installieren",
                f"Bitte in Thunderbird unter Extras -> Add-ons -> Zahnrad -> Add-on aus Datei installieren… wählen:\n{xpi_p}",
            )

        ttk.Label(tab_tb, text="MailEingang-Ordner:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=3)
        ttk.Entry(tab_tb, textvariable=self.var_tb_maileingang_dir, state="readonly").grid(row=1, column=1, sticky="ew", pady=3)

        ttk.Label(tab_tb, text="Add-on (.xpi):").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=3)
        ttk.Entry(tab_tb, textvariable=self.var_tb_xpi_pfad, state="readonly").grid(row=2, column=1, sticky="ew", pady=3)

        ttk.Label(tab_tb, text="Status:").grid(row=3, column=0, sticky="e", padx=(0, 8), pady=3)
        ttk.Label(tab_tb, textvariable=self.var_tb_xpi_status_txt, foreground="#1e293b").grid(row=3, column=1, sticky="w", pady=3)

        tb_btn_bar = _FlowButtonBar(tab_tb)
        tb_btn_bar.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(6, 10))
        for b_txt, b_cmd in (
            ("MailEingang-Ordner anlegen", _tb_maileingang_anlegen),
            ("Add-on in Thunderbird öffnen", _tb_xpi_in_thunderbird_oeffnen),
            ("Status aktualisieren", _tb_installer_refresh),
        ):
            tb_btn_bar.add_widget(ttk.Button(tb_btn_bar, text=b_txt, command=b_cmd))

        anl_tb = ttk.LabelFrame(tab_tb, text="Einrichtung ohne Native Messaging", padding=8)
        anl_tb.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        anl_tb.columnconfigure(0, weight=1)
        hinweis_tb_txt = (
            r"1. 'MailEingang-Ordner anlegen' erstellt <Netzpfad>\MailEingang\ und _Importiert\." + "\n"
            "2. 'Add-on in Thunderbird öffnen' startet Thunderbird mit der .xpi-Datei (alternativ über Add-on aus Datei installieren…).\n"
            r"3. In Thunderbird den Download-Ordner auf <Netzpfad> setzen (das Add-on schreibt nach SokoIur_MailEingang\)"
            r" oder .eml-Dateien nach <Netzpfad>\MailEingang\ kopieren." + "\n"
            "4. In aktes.exe oben zwischen Z und F den Button ✉ klicken, um E-Mails inkl. Anhängen in die Akte zu übernehmen."
        )
        ttk.Label(anl_tb, text=hinweis_tb_txt, justify=tk.LEFT, foreground="#334155").grid(row=0, column=0, sticky="w")
        _tb_installer_refresh()

        # Protokollleiste
        log_frame = ttk.LabelFrame(self.root, text="Konfigurationsprotokoll", padding=4)
        log_frame.grid(row=1, column=0, sticky="ew", padx=10, pady=(2, 4))
        self.log_box = tk.Text(log_frame, height=2, state="disabled", wrap="word", font=("Consolas", 9))
        self.log_box.pack(fill=tk.BOTH, expand=True)
        self._log(f"si_konfig V{self.version} bereit. lokal.siu: {self.lokal_siu_path} | netz.siu: {self._netz_siu_path()}")

        # Aktionsleiste unten
        btn_bar = _FlowButtonBar(self.root, gap_x=6, gap_y=4)
        btn_bar.grid(row=2, column=0, sticky="ew", padx=10, pady=(4, 10))
        btn_save = tk.Button(
            btn_bar,
            text="Speichern",
            bg="#2e9e44",
            fg="white",
            relief=tk.RAISED,
            padx=12,
            pady=2,
            command=self._alle_speichern,
        )
        btn_reload = ttk.Button(btn_bar, text="Neu laden", command=self._daten_laden)
        btn_reinit = ttk.Button(btn_bar, text="Ersteinrichtung erneut…", command=self._ersteinrichtung_erneut_durchfuehren)
        btn_close = ttk.Button(btn_bar, text="Schließen", command=self.root.destroy)
        for b_w in (btn_save, btn_reload, btn_reinit, btn_close):
            btn_bar.add_widget(b_w)
        self.root.bind("<F1>", self._hilfe_oeffnen)

    def _init_vars_off_pg(self) -> None:
        off_pg = lade_offline_pg_konfig(self.siu)
        self.var_off_pg_host = tk.StringVar(value=str(off_pg["host"]))
        self.var_off_pg_port = tk.StringVar(value=str(off_pg["port"]))
        self.var_off_pg_db = tk.StringVar(value=str(off_pg["dbname"]))
        self.var_off_pg_user = tk.StringVar(value=str(off_pg["user"]))
        self.var_off_pg_pw = tk.StringVar(value=str(off_pg["password"]))
        self.var_off_pg_ssl = tk.StringVar(value=str(off_pg["sslmode"]))
        self.var_off_pg_pw_enc = tk.BooleanVar(value=bool(off_pg["password_encrypted"]))
        self.var_off_pg_user_lc = tk.BooleanVar(value=bool(off_pg["user_lowercase"]))
        self.var_off_pg_status = tk.StringVar(value="Noch nicht geprüft oder gespiegelt.")

    def _aktuelle_offline_pg_cfg_aus_ui(self) -> DbConfig | None:
        try:
            port_num = int(self.var_off_pg_port.get().strip() or "5432")
            if not (1 <= port_num <= 65535):
                raise ValueError()
        except ValueError:
            return None
        user_val = self.var_off_pg_user.get().strip() or "postgres"
        if self.var_off_pg_user_lc.get():
            user_val = user_val.lower()
        return DbConfig(
            backend="postgres",
            mdb_spiegel_aktiv=False,
            akten_mdb_spiegel_aktiv=False,
            pg_host=(self.var_off_pg_host.get().strip() or "127.0.0.1"),
            pg_port=port_num,
            pg_dbname=(self.var_off_pg_db.get().strip() or "sokoiur_offline"),
            pg_user=user_val,
            pg_password=self.var_off_pg_pw.get(),
            pg_sslmode=(self.var_off_pg_ssl.get().strip() or "prefer"),
        )

    def _speichere_offline_pg_aus_ui(self, zeigen_meldung: bool = True) -> DbConfig | None:
        off_cfg = self._aktuelle_offline_pg_cfg_aus_ui()
        if off_cfg is None:
            messagebox.showwarning(
                "Ungültiger Port",
                "Bitte einen gültigen Port (1–65535) für die lokale Offline-Postgres-DB angeben.",
            )
            return None
        speichere_offline_pg_konfig(
            host=off_cfg.pg_host,
            port=off_cfg.pg_port,
            dbname=off_cfg.pg_dbname,
            user=off_cfg.pg_user,
            password=off_cfg.pg_password,
            user_lowercase=bool(self.var_off_pg_user_lc.get()),
            password_encrypted=bool(self.var_off_pg_pw_enc.get()),
            sslmode=off_cfg.pg_sslmode,
            siu=self.siu,
        )
        self._log(
            f"[Offlinepostgres] Verbindungsdaten gespeichert ({off_cfg.pg_host}:{off_cfg.pg_port}/{off_cfg.pg_dbname})."
        )
        if zeigen_meldung:
            messagebox.showinfo(
                "Offlinepostgres gespeichert",
                f"Lokale Offline-Postgres-Zugangsdaten gespeichert:\n"
                f"Host: {off_cfg.pg_host}:{off_cfg.pg_port}\n"
                f"Datenbank: {off_cfg.pg_dbname}\n"
                f"Benutzer: {off_cfg.pg_user}",
            )
        return off_cfg

    def _offline_pg_assistent_oeffnen(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Einrichtungsassistent – Lokale Offline-PostgreSQL-Datenbank")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._zentriere_toplevel_ueber_hauptfenster(dlg, 620, 390)

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(
            frm,
            text="1. Verbindungsdaten zur lokalen PostgreSQL-Instanz auf dem Notebook eingeben:",
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        felder = [
            ("Lokaler Host / IP:", self.var_off_pg_host, False),
            ("Port:", self.var_off_pg_port, False),
            ("Lokaler Datenbankname:", self.var_off_pg_db, False),
            ("Benutzername:", self.var_off_pg_user, False),
            ("Passwort:", self.var_off_pg_pw, True),
            ("SSL-Modus:", self.var_off_pg_ssl, False),
        ]
        for r_i, (lbl, var, is_pw) in enumerate(felder, start=1):
            ttk.Label(frm, text=lbl).grid(row=r_i, column=0, sticky="e", padx=(0, 8), pady=3)
            ttk.Entry(frm, textvariable=var, show="*" if is_pw else "").grid(row=r_i, column=1, sticky="ew", pady=3)

        v_sofort_spiegeln = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            frm,
            text="2. Nach dem Speichern direkt alle Tabellen (public) aus der Netzwerk-Postgres spiegeln (inkl. neuer Tabellen)",
            variable=v_sofort_spiegeln,
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(8, 12))

        def ausfuehren() -> None:
            off_cfg = self._speichere_offline_pg_aus_ui(zeigen_meldung=False)
            if off_cfg is None:
                return
            dlg.destroy()
            if v_sofort_spiegeln.get():
                self._offline_pg_spiegeln_ausfuehren()
            else:
                messagebox.showinfo(
                    "Assistent abgeschlossen",
                    f"Verbindungsdaten für '{off_cfg.pg_dbname}' wurden gespeichert.",
                )

        btns = ttk.Frame(frm)
        btns.grid(row=8, column=0, columnspan=2, sticky="ew")
        ttk.Button(btns, text="Speichern & Einrichten", command=ausfuehren).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self.root.wait_window(dlg)

    def _offline_pg_spiegeln_ausfuehren(self) -> None:
        off_cfg = self._speichere_offline_pg_aus_ui(zeigen_meldung=False)
        if off_cfg is None:
            return
        netz_cfg = self._aktuelle_db_cfg_aus_ui()
        if netz_cfg is None or not netz_cfg.pg_host:
            messagebox.showwarning(
                "Netzwerk-PostgreSQL fehlt",
                "Bitte zuerst die Verbindungsdaten der Netzwerk-PostgreSQL-Datenbank im Tab 'Datenbank & PostgreSQL' angeben.",
            )
            return

        bericht_holder: dict[str, Any] = {}

        def _worker(_cancel, progress, finish) -> None:
            try:
                res = spiegle_postgres_nach_offline_pg(
                    netz_cfg,
                    off_cfg,
                    datenbank_anlegen_falls_fehlend=True,
                    progress_cb=progress,
                )
                bericht_holder.clear()
                bericht_holder.update(res)
                finish(bool(res.get("ok")), "Spiegelung abgeschlossen.")
            except Exception as exc:
                finish(False, f"Spiegelung fehlgeschlagen: {exc}")

        ok, msg = self._run_with_progress_dialog(
            "Offlinepostgres – Spiegelung aller Tabellen",
            f"Spiegle {netz_cfg.pg_dbname} -> {off_cfg.pg_dbname}...",
            _worker,
            geometry="520x165",
        )
        tbl_count = len(bericht_holder.get("tabellen") or [])
        row_count = int(bericht_holder.get("zeilen_gesamt") or 0)
        neue_tbl = bericht_holder.get("neue_tabellen") or []
        info_txt = (
            f"Letzte Spiegelung: {datetime.now().strftime('%d.%m.%Y %H:%M:%S')} | "
            f"{tbl_count} Tabelle(n), {row_count} Datensätze"
            + (f" | Neu ergänzt: {', '.join(str(x) for x in neue_tbl)}" if neue_tbl else "")
        )
        self.var_off_pg_status.set(info_txt)
        self._log(f"[Offlinepostgres] {info_txt if ok else msg}")
        self._offline_pg_tabellen_anzeigen()
        if ok:
            messagebox.showinfo(
                "Offlinepostgres gespiegelt",
                f"Die Netzwerkdatenbank '{netz_cfg.pg_dbname}' wurde in die lokale Datenbank '{off_cfg.pg_dbname}' gespiegelt.\n\n"
                f"• Gespiegelte Tabellen (public): {tbl_count}\n"
                f"• Übernommene Datensätze: {row_count}\n"
                f"• Neu angelegte Tabellen/DBs: {', '.join(str(x) for x in neue_tbl) or 'keine'}",
            )
        else:
            messagebox.showwarning("Spiegelung fehlgeschlagen", msg)

    def _offline_pg_tabellen_anzeigen(self) -> None:
        off_cfg = self._aktuelle_offline_pg_cfg_aus_ui()
        if off_cfg is None or psycopg is None or sql is None:
            return
        if not hasattr(self, "off_pg_tree"):
            return
        for iid in self.off_pg_tree.get_children():
            self.off_pg_tree.delete(iid)
        try:
            with psycopg.connect(**self._pg_connect_kwargs(off_cfg, off_cfg.pg_dbname)) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT table_name
                        FROM information_schema.tables
                        WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                        ORDER BY table_name ASC;
                        """
                    )
                    tables = [str(r[0]) for r in (cur.fetchall() or [])]
                    for t_name in tables:
                        cur.execute(sql.SQL("SELECT COUNT(*) FROM public.{};").format(sql.Identifier(t_name)))
                        cnt = int((cur.fetchone() or [0])[0])
                        self.off_pg_tree.insert("", tk.END, values=(f"public.{t_name}", cnt, "Vorhanden in Offline-Postgres"))
            jnl_cnt = OfflinePgJournal(self.siu).anzahl_offen()
            self.var_off_pg_status.set(
                f"Offline-DB '{off_cfg.pg_dbname}': {len(tables)} Tabelle(n) | Offene Journal-Einträge: {jnl_cnt}"
            )
        except Exception as exc:
            self.var_off_pg_status.set(f"Offline-Postgres nicht erreichbar: {exc}")


def main() -> None:
    guard = _SingleInstanceKonfigGuard()
    if not guard.acquire_or_focus_existing():
        return
    try:
        root = tk.Tk()
        SokoIurSiKonfigApp(root, version=APP_VERSION)
        root.mainloop()
    finally:
        guard.release()

if __name__ == "__main__":
    main()
