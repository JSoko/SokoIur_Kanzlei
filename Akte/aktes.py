# -*- coding: utf-8 -*-
r"""
Zentrales SokoIur Aktenverwaltungsprogramm
"""
# Datei: si/Akte/aktes.py  (wird als aktes.exe kompiliert)
from __future__ import annotations

import importlib.util
import os
import platform
import re
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
import types
import webbrowser
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable

_AKTE_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _AKTE_DIR.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
if str(_SI_CORE_DIR) in sys.path:
    sys.path.remove(str(_SI_CORE_DIR))
for _p in (_AKTE_DIR, _PROJECT_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _lade_modul_aus_akte(modul_name: str) -> types.ModuleType | None:
    """Lädt ein Modul explizit aus dem Akte-Verzeichnis und registriert es."""
    if modul_name in sys.modules:
        return sys.modules[modul_name]
    ziel_datei = _AKTE_DIR / f"{modul_name}.py"
    if not ziel_datei.is_file():
        return None
    spec = importlib.util.spec_from_file_location(modul_name, ziel_datei)
    if spec is None or spec.loader is None:
        return None
    modul = importlib.util.module_from_spec(spec)
    sys.modules[modul_name] = modul
    spec.loader.exec_module(modul)
    return modul


def _sichere_akte_module(namen: tuple[str, ...]) -> None:
    """Stellt sicher, dass Akte-Module sowohl direkt als auch unter si_core.* auflösbar sind."""
    si_core_pkg = sys.modules.get("si_core")
    for name in namen:
        mod = _lade_modul_aus_akte(name)
        if mod is None:
            continue
        alias_name = f"si_core.{name}"
        sys.modules.setdefault(alias_name, mod)
        if si_core_pkg is not None and not hasattr(si_core_pkg, name):
            setattr(si_core_pkg, name, mod)


_sichere_akte_module(("siu_io", "fristen", "akte_notizen_ui", "akte_fristen_ui"))

from si_core import (
    SiuManager,
    WiedervorlageEintrag,
    WiedervorlagenOfflineStore,
    WiedervorlagenRepository,
    ermittle_ampel_und_db_status,
    formatiere_datum_oder_serial,
    get_ini_ci,
    lade_fristen_config,
    parse_datum_flexibel,
    read_ini_safe,
    write_ini_cp1252,
)
from si_core.markdown_tk import (
    drucke_markdown_dokument,
    lade_markdown_schrift_einstellungen,
    oeffne_markdown_schrift_dialog,
    oeffne_markdown_suche_dialog,
    rendere_markdown_in_tk_text,
)

from akte_auswertungen_ui import AkteAuswertungenUiMixin
from akte_cli_scan import (
    AkteCliScanMixin,
    _ermittle_cache_log_pfad,
    _ermittle_scan_log_pfad,
    _fuehre_cli_cache_aktualisierung,
    _ist_scansnap_pfad,
    _logge_cache_fehler,
    _logge_scan_aufruf,
    parse_cli_args,
)
from akte_config import (
    AKTE_SCHRIFT_BEREICHE,
    lade_akte_konfiguration,
    speichere_akte_schriften_in_ini,
    speichere_letzte_akte_in_lokal_siu,
    split_aktenzeichen,
)
from akte_dateien_ui import AkteDateienUiMixin
from akte_dialoge_einst import AkteDialogeEinstMixin
from akte_doku_dialoge_ui import AkteDokuDialogeUiMixin
from akte_fenster_persistenz import AkteFensterPersistenzMixin
from akte_fristen_ui import AkteFristenUiMixin
from akte_kopf_status_ui import AkteKopfStatusUiMixin
from akte_markdown_word_ui import AkteMarkdownWordUiMixin
from akte_notizen_ui import AkteNotizenUiMixin
from akte_service import (
    AkteService,
    AktenDetail,
    DateiEintrag,
    formatiere_beteiligter_baum_text,
    formatiere_beteiligter_hover_text,
)

try:
    from version import __version__ as APP_VERSION
except ImportError:
    APP_VERSION = "1.000010"


def get_bundled_resource(relative_path: str) -> Path | None:
    rel = Path(relative_path)
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.extend([Path(meipass) / rel, Path(meipass) / rel.name])
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for base in (exe_dir, exe_dir / "_internal"):
            candidates.extend([base / rel, base / rel.name])
    script_dir = Path(__file__).resolve().parent
    candidates.extend([script_dir / rel, script_dir / rel.name])
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand
    return None


class SokoIurAkteApp(
    AkteCliScanMixin,
    AkteFristenUiMixin,
    AkteNotizenUiMixin,
    AkteMarkdownWordUiMixin,
    AkteDateienUiMixin,
    AkteAuswertungenUiMixin,
    AkteDialogeEinstMixin,
    AkteFensterPersistenzMixin,
    AkteKopfStatusUiMixin,
    AkteDokuDialogeUiMixin,
):
    SEKTION_LOKAL = "Aktess"
    HELP_REL_PATH = "html/SokoIur_Akte_Hilfe.html"
    CHANGELOG_MD_FILE = "changelog.md"
    CLI_DOC_MD_FILE = "aktesCzeile.md"
    ADMIN_PASSWORT = "63263"

    SORTIERBARE_SPALTEN: dict[str, str] = {
        "beschreibung": "Beschreibung",
        "dateiname": "Dateiname",
        "datum": "Datum",
        "kb": "KB",
    }

    DATEISPALTE_DEFAULTS: dict[str, tuple[str, int, int, str]] = {
        "typ": ("Typ", 39, 34, "w"),
        "kurz": ("Bezeichnung", 160, 90, "w"),
        "beschreibung": ("Beschreibung", 260, 110, "w"),
        "datum": ("Datum", 74, 64, "w"),
        "kb": ("KB", 54, 44, "e"),
        "dateiname": ("Dateiname", 260, 120, "w"),
    }
    DATEI_BEREICHE = ("Dokumente", "Cloud", "Bea")

    def __init__(self, root: tk.Tk, cli: dict[str, object], version: str = APP_VERSION) -> None:
        self.root = root
        self.cli = cli
        self.version = version.lstrip("Vv")
        self.siu = SiuManager()

        force_off = cli.get("offline")
        self.cfg, self.db_cfg = lade_akte_konfiguration(
            self.siu,
            force_offline=bool(force_off) if force_off is not None else None,
            pruefe_verfuegbarkeit=True,
        )
        start_fallback_hinweis = self.cfg.start_hinweis or ""
        if force_off is True and not self.cfg.offline_modus:
            start_fallback_hinweis = (
                "Offline-Postgres ist nicht eingerichtet oder nicht erreichbar – "
                "Netzwerk-Postgres bleibt aktiv."
            )

        self._lade_und_sichere_aktess_sektion()
        self._sichere_sizentrale_sektion()
        self.db_cfg.backend = "postgres"
        self.db_cfg.mdb_spiegel_aktiv = False
        self.db_cfg.akten_mdb_spiegel_aktiv = False
        self.service = AkteService(self.siu, self.cfg, self.db_cfg)
        self.fristen_cfg = lade_fristen_config(self.siu, self.db_cfg, nur_postgres=True)
        self.wv_repo = WiedervorlagenRepository(self.siu, self.db_cfg, self.fristen_cfg, nur_postgres=True)
        self.wv_offline_store = WiedervorlagenOfflineStore(self.siu)
        self.aktuelle_fristen: list[WiedervorlageEintrag] = []
        self.fristen_sort_col: str = "datum"
        self.fristen_sort_desc: bool = False
        self._fristen_archiv_geladen: bool = False
        self.systemstatus: dict[str, object] = {}
        self._last_status_check_ts: float = 0.0
        self.lbl_ampel_symbol: tk.Label | None = None
        self._ampel_tooltip_text: str = "Verbindungsstatus (Klick: Online/Offline wechseln)"

        self.aktuelle_akte: AktenDetail | None = None
        self.aktueller_knoten: str = "Rubrum"
        self.basis_unterordner: str = ""
        self.aktueller_unterordner: str = ""
        self.aktuelle_dateien: list[DateiEintrag] = []
        self.btn_beschreibung_aendern: ttk.Button | None = None
        self.btn_datei_umbenennen: ttk.Button | None = None
        self.update_gestartet: bool = False
        self._letzte_normale_geometrie: tuple[int, int, int, int] | None = None
        self._fenster_init_fertig: bool = False

        self.file_sort_col: str = "datum"
        self.file_sort_desc: bool = True

        self._fenster_aufbauen()
        if start_fallback_hinweis:
            self.var_status.set(start_fallback_hinweis)
        self._spalten_save_job: str | None = None
        self._aktiver_dateibereich: str = "Dokumente"
        self._datei_spaltenbreiten_cache: dict[tuple[str, str, str], dict[str, int]] = {}
        self._lade_alle_dateispalteneinstellungen()
        self._wende_dateispaltenbreiten_an(self._aktiver_dateibereich)
        self._hover_job: str | None = None
        self._hover_win: tk.Toplevel | None = None
        self._hover_row_iid: str = ""
        self._hover_photo_ref: Any = None
        self._pdf_vorschau_cache: dict[str, Path] = {}
        cp_hov = read_ini_safe(self.siu.lokal_siu_path)
        raw_w = get_ini_ci(cp_hov, self.SEKTION_LOKAL, "VorschauBreite", "380")
        raw_h = get_ini_ci(cp_hov, self.SEKTION_LOKAL, "VorschauHoehe", "460")
        try:
            self._hover_max_w = max(200, min(900, int(float(raw_w.replace(",", ".")))))
        except ValueError:
            self._hover_max_w = 380
        try:
            self._hover_max_h = max(200, min(900, int(float(raw_h.replace(",", ".")))))
        except ValueError:
            self._hover_max_h = 460
        self.icon_ordner = self._erstelle_ordner_icon()

        scan_file = str(cli.get("scan_datei") or "").strip()
        eml_file = str(cli.get("eml_datei") or "").strip()
        eml_posteingang = bool(cli.get("eml_posteingang", True))
        explicit_az = str(cli.get("az") or "").strip()

        if (scan_file or eml_file) and not explicit_az:
            try:
                self.root.withdraw()
            except Exception:
                pass
            initial_az = ""
        else:
            initial_az = explicit_az
            if not initial_az and not cli.get("neu") and self.cfg.letzte_akten:
                initial_az = self.cfg.letzte_akten[0]

        if initial_az:
            self.root.after(10, lambda az=initial_az: self._initiale_akte_laden(az))
        else:
            self._ansicht_aktualisieren()

        if scan_file:
            self.root.after(120, lambda sf=Path(scan_file): self._scan_datei_verarbeiten(sf))

        if eml_file:
            self.root.after(
                140,
                lambda ef=Path(eml_file), az_v=explicit_az, pe=eml_posteingang: self._eml_datei_verarbeiten(
                    ef,
                    az_vorgabe=az_v,
                    posteingang=pe,
                ),
            )

        self.root.after(300, self._pruefe_externe_scan_uebergabe)

    def _schrift_fuer_bereich(
        self,
        bereich: str,
        *,
        delta_groesse: int = 0,
        extra_weight: str = "",
    ) -> tuple[Any, ...]:
        if hasattr(self.cfg, "schrift_tuple"):
            return self.cfg.schrift_tuple(bereich, delta_groesse=delta_groesse, extra_weight=extra_weight)
        sz = max(7, int(getattr(self.cfg, "schriftgroesse", 10)) + int(delta_groesse))
        fam = str(getattr(self.cfg, "schriftart", "Segoe UI") or "Segoe UI")
        return (fam, sz, extra_weight) if extra_weight else (fam, sz)

    def _initiale_akte_laden(self, az: str) -> None:
        try:
            self.akte_laden_und_anzeigen(az)
        except Exception as exc:
            self.var_status.set(f"Start mit Offline-Fallback – Akte '{az}' nicht geladen: {exc}")
            self._ansicht_aktualisieren()

    @staticmethod
    def _erstelle_ordner_icon() -> tk.PhotoImage:
        img = tk.PhotoImage(width=16, height=14)
        for x in range(1, 7):
            for y in range(1, 3):
                img.put("#d97706", (x, y))
        for x in range(1, 15):
            for y in range(3, 13):
                img.put("#f59e0b", (x, y))
        for x in range(1, 15):
            img.put("#b45309", (x, 12))
        for y in range(3, 13):
            img.put("#b45309", (14, y))
        return img

    def _positioniere_im_hauptfenster(self, win: tk.Toplevel, width: int, height: int) -> None:
        self.root.update_idletasks()
        win.update_idletasks()
        rx = int(self.root.winfo_rootx())
        ry = int(self.root.winfo_rooty())
        rw = int(self.root.winfo_width())
        rh = int(self.root.winfo_height())

        if rw <= 1 or rh <= 1:
            rw = self.cfg.fenster_b
            rh = self.cfg.fenster_h

        pos_x = rx + max(0, (rw - width) // 2)
        pos_y = ry + max(0, (rh - height) // 2)

        sw = int(self.root.winfo_screenwidth())
        sh = int(self.root.winfo_screenheight())
        if pos_x + width > sw:
            pos_x = max(0, sw - width)
        if pos_y + height > sh:
            pos_y = max(0, sh - height)
        if pos_x < 0:
            pos_x = 0
        if pos_y < 0:
            pos_y = 0

        win.geometry(f"{width}x{height}+{pos_x}+{pos_y}")
        win.lift()

    def _frage_text(
        self,
        title: str,
        prompt: str,
        initial: str = "",
        width: int = 480,
        height: int = 165,
        passwort: bool = False,
    ) -> str | None:
        dlg = tk.Toplevel(self.root)
        dlg.title(title)
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, width, height)

        result: dict[str, str | None] = {"val": None}
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)

        ttk.Label(frm, text=prompt, wraplength=width - 28, justify=tk.LEFT, font=self._schrift_fuer_bereich("ui")).grid(row=0, column=0, sticky="w", pady=(0, 8))
        var = tk.StringVar(value=initial)
        ent = ttk.Entry(frm, textvariable=var, show="*" if passwort else "")
        ent.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        ent.focus_set()
        ent.select_range(0, tk.END)

        def on_ok(_e=None):
            result["val"] = var.get()
            dlg.destroy()

        def on_cancel(_e=None):
            result["val"] = None
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, sticky="ew")
        ttk.Button(btns, text="OK", command=on_ok).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=on_cancel).pack(side=tk.RIGHT)
        ent.bind("<Return>", on_ok)
        dlg.bind("<Escape>", on_cancel)
        dlg.protocol("WM_DELETE_WINDOW", on_cancel)
        self.root.wait_window(dlg)
        return result["val"]

    def _frage_zahl(self, title: str, prompt: str, min_val: int = 1, width: int = 440, height: int = 160) -> int | None:
        raw = self._frage_text(title, prompt, initial="", width=width, height=height)
        if raw is None or not raw.strip():
            return None
        try:
            num = int(raw.strip())
            if num < min_val:
                messagebox.showwarning("Ungültige Zahl", f"Bitte eine Zahl ab {min_val} eingeben.", parent=self.root)
                return None
            return num
        except ValueError:
            messagebox.showwarning("Ungültige Zahl", "Bitte eine gültige Zahl eingeben.", parent=self.root)
            return None

    def _pruefe_admin_passwort(self) -> bool:
        if not bool(self.systemstatus.get("netz_online", True)):
            messagebox.showwarning("Netzpfad offline", "Diese Einstellung ist nur bei erreichbarem Netzwerkpfad verfügbar.", parent=self.root)
            return False
        pw = self._frage_text(
            "Passwort für Systemeinstellungen",
            "Bitte geben Sie das Passwort für Systemeinstellungen ein:",
            passwort=True,
        )
        if pw is None:
            return False
        if pw.strip() != self.ADMIN_PASSWORT:
            messagebox.showerror("Falsches Passwort", "Das eingegebene Passwort ist nicht korrekt.", parent=self.root)
            return False
        return True

    def _pruefe_spesen_erlaubt(self) -> bool:
        if self.aktuelle_akte is None:
            messagebox.showinfo(
                "Keine Akte geöffnet",
                "Bitte öffnen Sie zuerst eine Akte, um Spesen zu erfassen oder zu verwalten.",
                parent=self.root,
            )
            return False
        if self.aktuelle_akte.ist_abgelegt:
            messagebox.showwarning(
                "Akte abgelegt",
                f"Die Akte {self.aktuelle_akte.az} ist abgelegt.",
                parent=self.root,
            )
            return False
        return True

    def _tooltip_hinzufuegen(self, widget: tk.Widget, text: str | Callable[[], str]) -> None:
        tip_win: dict[str, tk.Toplevel | None] = {"win": None}

        def show_tip(_event=None) -> None:
            if tip_win["win"] is not None:
                return
            tip_str = text() if callable(text) else str(text)
            if not tip_str:
                return
            w = tk.Toplevel(self.root)
            w.wm_overrideredirect(True)
            x = int(widget.winfo_rootx()) + 10
            y = int(widget.winfo_rooty()) + int(widget.winfo_height()) + 4
            w.wm_geometry(f"+{x}+{y}")
            lbl = tk.Label(
                w,
                text=tip_str,
                background="#ffffe0",
                foreground="#111827",
                relief=tk.SOLID,
                borderwidth=1,
                padx=6,
                pady=3,
                justify=tk.LEFT,
                font=("Segoe UI", 9),
            )
            lbl.pack()
            tip_win["win"] = w

        def hide_tip(_event=None) -> None:
            w = tip_win.get("win")
            if w is not None:
                w.destroy()
                tip_win["win"] = None

        widget.bind("<Enter>", show_tip)
        widget.bind("<Leave>", hide_tip)

    def _fenster_aufbauen(self) -> None:
        self._wende_gespeicherte_fenstergeometrie_an()

        ico = get_bundled_resource("SokoIur.ico")
        if platform.system() == "Windows" and ico and ico.exists():
            try:
                self.root.iconbitmap(default=str(ico))
            except tk.TclError:
                pass

        self._menueleiste_bauen()

        top = ttk.Frame(self.root, padding=(10, 6))
        top.pack(fill=tk.X)

        self.var_az_titel = tk.StringVar(value="Keine Akte geladen")
        self.var_rubrum_titel = tk.StringVar(value="")
        self.lbl_az_titel = ttk.Label(top, textvariable=self.var_az_titel, font=self._schrift_fuer_bereich("kopf", delta_groesse=1, extra_weight="bold"))
        self.lbl_az_titel.pack(side=tk.LEFT)
        self.lbl_rubrum_titel = ttk.Label(top, textvariable=self.var_rubrum_titel, font=self._schrift_fuer_bereich("kopf", extra_weight="bold"))
        self.lbl_rubrum_titel.pack(side=tk.LEFT, padx=(12, 0))

        ttk.Button(top, text="F", width=3, command=self._starte_fensteruebersicht).pack(side=tk.RIGHT, padx=2)
        self.btn_mail_eingang = tk.Button(
            top,
            text="✉",
            width=4,
            bg="#eff6ff",
            activebackground="#dbeafe",
            fg="#1f538d",
            relief=tk.RAISED,
            bd=1,
            command=self.dialog_mail_eingang_import,
        )
        self.btn_mail_eingang.pack(side=tk.RIGHT, padx=2)
        self._tooltip_hinzufuegen(
            self.btn_mail_eingang,
            lambda: f"E-Mails aus MailEingang übernehmen ({len(self.service.liste_mail_eingang())})",
        )
        ttk.Button(top, text="Z", width=3, command=self._starte_zentrale).pack(side=tk.RIGHT, padx=2)
        ttk.Button(top, text="S", width=3, command=lambda: self.dialog_suche_oeffnen("rubrum")).pack(side=tk.RIGHT, padx=2)

        btn_az = tk.Button(
            top,
            text="AZ",
            bg="#fde047",
            activebackground="#facc15",
            relief=tk.RAISED,
            bd=1,
            padx=8,
            pady=1,
            command=self.dialog_akte_oeffnen,
        )
        btn_az.pack(side=tk.RIGHT, padx=2)

        self.lbl_dropfeld = tk.Label(
            top,
            text="Drop",
            bg="#dcfce7",
            fg="#166534",
            relief=tk.RIDGE,
            bd=1,
            padx=8,
            pady=1,
        )

        btn_p = tk.Button(
            top,
            text="P",
            bg="#bae6fd",
            activebackground="#7dd3fc",
            relief=tk.RAISED,
            bd=1,
            padx=8,
            pady=1,
            command=self.dialog_posteingang,
        )
        btn_p.pack(side=tk.RIGHT, padx=2)

        # WICHTIG: status_bar und aktion_bar VOR paned packen, damit die Buttons unten
        # auch bei sehr geringer Fensterhöhe (wie bei Dokumenten) immer sichtbar bleiben!
        status_bar = ttk.Frame(self.root, padding=(10, 4))
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)

        self.aktion_bar = ttk.Frame(self.root, padding=(10, 6))
        self.aktion_bar.pack(fill=tk.X, side=tk.BOTTOM)

        paned = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        baum_font = tkfont.Font(root=self.root, name="AkteBaumFont", family=self._schrift_fuer_bereich("baum")[0], size=self._schrift_fuer_bereich("baum")[1])
        dateien_font = tkfont.Font(root=self.root, name="AkteDateienFont", family=self._schrift_fuer_bereich("dateien")[0], size=self._schrift_fuer_bereich("dateien")[1])
        fristen_font = tkfont.Font(root=self.root, name="AkteFristenFont", family=self._schrift_fuer_bereich("fristen")[0], size=self._schrift_fuer_bereich("fristen")[1])
        konto_font = tkfont.Font(root=self.root, name="AkteKontoFont", family=self._schrift_fuer_bereich("aktenkonto")[0], size=self._schrift_fuer_bereich("aktenkonto")[1])
        _ = (baum_font, dateien_font, fristen_font, konto_font)

        left_frm = ttk.Frame(paned, width=290)
        self.tree_akte = ttk.Treeview(left_frm, show="tree", selectmode="browse")
        tree_scroll = ttk.Scrollbar(left_frm, orient=tk.VERTICAL, command=self.tree_akte.yview)
        self.tree_akte.configure(yscrollcommand=tree_scroll.set)
        self.tree_akte.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree_akte.bind("<<TreeviewSelect>>", self._on_baum_auswahl)
        self._baum_hover_win: tk.Toplevel | None = None
        self._baum_hover_iid: str = ""
        self.tree_akte.bind("<Motion>", self._on_baum_hover_motion)
        self.tree_akte.bind("<Leave>", self._baum_hover_schliessen)
        self.tree_akte.bind("<ButtonPress>", self._baum_hover_schliessen, add="+")
        paned.add(left_frm, weight=1)

        right_frm = ttk.Frame(paned)
        right_frm.columnconfigure(0, weight=1)
        right_frm.rowconfigure(0, weight=1)
        paned.add(right_frm, weight=3)

        self.text_detail = tk.Text(
            right_frm,
            wrap="word",
            height=4,
            font=self._schrift_fuer_bereich("detail"),
            background="#f8fafc",
            state="disabled",
        )
        self.text_detail.grid(row=0, column=0, sticky="nsew")

        self.file_frame = ttk.Frame(right_frm)
        self.file_frame.columnconfigure(0, weight=1)
        self.file_frame.rowconfigure(0, weight=1)

        cols = ("typ", "kurz", "beschreibung", "datum", "kb", "dateiname")
        self.tree_files = ttk.Treeview(self.file_frame, columns=cols, show="headings", selectmode="browse")
        for cid, title, w, min_w, anc in (
            ("typ", "Typ", 39, 34, "w"),
            ("kurz", "Bezeichnung", 160, 90, "w"),
            ("beschreibung", "Beschreibung", 260, 110, "w"),
            ("datum", "Datum", 74, 64, "w"),
            ("kb", "KB", 54, 44, "e"),
            ("dateiname", "Dateiname", 260, 120, "w"),
        ):
            self.tree_files.column(cid, width=w, minwidth=min_w, stretch=False, anchor=anc)
            if cid in self.SORTIERBARE_SPALTEN:
                self.tree_files.heading(cid, text=title, command=lambda c=cid: self._on_dateispalte_klick(c))
            else:
                self.tree_files.heading(cid, text=title)

        f_scroll_y = ttk.Scrollbar(self.file_frame, orient=tk.VERTICAL, command=self.tree_files.yview)
        f_scroll_x = ttk.Scrollbar(self.file_frame, orient=tk.HORIZONTAL, command=self.tree_files.xview)
        self.tree_files.configure(yscrollcommand=f_scroll_y.set, xscrollcommand=f_scroll_x.set)

        self.tree_files.grid(row=0, column=0, sticky="nsew")
        f_scroll_y.grid(row=0, column=1, sticky="ns")
        f_scroll_x.grid(row=1, column=0, sticky="ew")

        self.tree_files.bind("<<TreeviewSelect>>", self._on_datei_auswahl)
        self.tree_files.bind("<ButtonRelease-1>", lambda _e: self._merke_aktuelle_dateispaltenbreiten(), add="+")
        self.tree_files.bind("<Double-Button-1>", lambda _e: self.oeffne_ausgewaehlte_datei_oder_notiz())
        self.tree_files.bind("<Return>", self._on_datei_enter)
        self.tree_files.bind("<KP_Enter>", self._on_datei_enter)
        self.tree_files.bind("<Delete>", self._on_datei_delete)
        self.tree_files.bind("<Button-3>", self._on_datei_rechtsklick)
        self.tree_files.bind("<Motion>", self._on_datei_hover_motion)
        self.tree_files.bind("<Leave>", self._datei_hover_schliessen)

        self.fristen_frame = ttk.Frame(right_frm)
        self.fristen_frame.columnconfigure(0, weight=1)
        self.fristen_frame.rowconfigure(1, weight=1)

        fristen_head_bar = ttk.Frame(self.fristen_frame, padding=(0, 0, 0, 4))
        fristen_head_bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.var_fristen_ansicht = tk.StringVar(value="OFFEN")
        ttk.Label(fristen_head_bar, text="Anzeige:").pack(side=tk.LEFT, padx=(0, 6))
        for val_st, lbl_st in (("OFFEN", "Offene"), ("ALLE", "Alle"), ("ERLEDIGT", "Erledigte")):
            ttk.Radiobutton(
                fristen_head_bar,
                text=lbl_st,
                variable=self.var_fristen_ansicht,
                value=val_st,
                command=self._on_fristen_ansicht_wechsel,
            ).pack(side=tk.LEFT, padx=4)

        self.var_fristen_archiv = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            fristen_head_bar,
            text="Archiv laden",
            variable=self.var_fristen_archiv,
            command=self._on_fristen_archiv_toggle,
        ).pack(side=tk.LEFT, padx=(10, 4))

        self.var_fristen_info = tk.StringVar(value="")
        ttk.Label(fristen_head_bar, textvariable=self.var_fristen_info, foreground="#475569").pack(side=tk.RIGHT)

        wv_cols = ("id", "typ", "datum", "text", "notiz", "sterne", "erledigt", "vermerk")
        wv_disp_cols = ("typ", "datum", "text", "notiz", "sterne", "erledigt", "vermerk")
        self.tree_fristen = ttk.Treeview(
            self.fristen_frame,
            columns=wv_cols,
            displaycolumns=wv_disp_cols,
            show="headings",
            selectmode="extended",
        )
        for cid, title, w_px, min_w, anc in (
            ("id", "ID", 46, 36, "e"),
            ("typ", "Typ", 42, 36, "c"),
            ("datum", "Datum", 88, 72, "w"),
            ("text", "Text", 310, 140, "w"),
            ("notiz", "N", 28, 24, "c"),
            ("sterne", "Priorität", 84, 70, "c"),
            ("erledigt", "Erledigt", 84, 72, "w"),
            ("vermerk", "ErlV", 150, 80, "w"),
        ):
            self.tree_fristen.column(cid, width=w_px, minwidth=min_w, stretch=(cid == "text"), anchor=anc)
            if cid in ("typ", "datum", "sterne"):
                self.tree_fristen.heading(cid, text=title, command=lambda c=cid: self._on_fristen_spalte_klick(c))
            else:
                self.tree_fristen.heading(cid, text=title)

        self.tree_fristen.tag_configure("typ_notfrist", background="#ffd6d6", foreground="#1e293b")
        self.tree_fristen.tag_configure("typ_vorfrist", background="#fceae0", foreground="#1e293b")
        self.tree_fristen.tag_configure("typ_zahlung", background="#f3fee8", foreground="#1e293b")
        self.tree_fristen.tag_configure("typ_abrechnen", background="#cefad4", foreground="#1e293b")
        self.tree_fristen.tag_configure("typ_posteingang", background="#f1fff5", foreground="#1e293b")
        self.tree_fristen.tag_configure("erledigt_row", foreground="#64748b")

        wv_scroll_y = ttk.Scrollbar(self.fristen_frame, orient=tk.VERTICAL, command=self.tree_fristen.yview)
        wv_scroll_x = ttk.Scrollbar(self.fristen_frame, orient=tk.HORIZONTAL, command=self.tree_fristen.xview)
        self.tree_fristen.configure(yscrollcommand=wv_scroll_y.set, xscrollcommand=wv_scroll_x.set)
        self.tree_fristen.grid(row=1, column=0, sticky="nsew")
        wv_scroll_y.grid(row=1, column=1, sticky="ns")
        wv_scroll_x.grid(row=2, column=0, sticky="ew")

        self.tree_fristen.bind("<Double-Button-1>", lambda _e: self._fristen_bearbeiten_dialog())
        self.tree_fristen.bind("<Button-3>", self._on_fristen_rechtsklick)

        self.aktenkonto_frame = ttk.Frame(right_frm)
        self.aktenkonto_frame.columnconfigure(0, weight=1)
        self.aktenkonto_frame.rowconfigure(0, weight=1)

        ak_cols = ("datum", "gebuehren", "auslagen", "fremdgeld", "text")
        self.tree_aktenkonto = ttk.Treeview(
            self.aktenkonto_frame,
            columns=ak_cols,
            show="headings",
            selectmode="browse",
        )
        for cid, title, w_px, min_w, anc, stretch_col in (
            ("datum", "Datum", 84, 70, "w", False),
            ("gebuehren", "Gebühren", 98, 80, "e", False),
            ("auslagen", "Auslagen", 98, 80, "e", False),
            ("fremdgeld", "Fremdgeld", 98, 80, "e", False),
            ("text", "Text", 320, 140, "w", True),
        ):
            self.tree_aktenkonto.column(cid, width=w_px, minwidth=min_w, stretch=stretch_col, anchor=anc)
            self.tree_aktenkonto.heading(cid, text=title)

        ak_scroll_y = ttk.Scrollbar(self.aktenkonto_frame, orient=tk.VERTICAL, command=self.tree_aktenkonto.yview)
        ak_scroll_x = ttk.Scrollbar(self.aktenkonto_frame, orient=tk.HORIZONTAL, command=self.tree_aktenkonto.xview)
        self.tree_aktenkonto.configure(yscrollcommand=ak_scroll_y.set, xscrollcommand=ak_scroll_x.set)
        self.tree_aktenkonto.grid(row=0, column=0, sticky="nsew")
        ak_scroll_y.grid(row=0, column=1, sticky="ns")
        ak_scroll_x.grid(row=1, column=0, sticky="ew")
        self.tree_aktenkonto.bind("<Double-Button-1>", lambda _e: self._starte_aktenbh())



        self.lbl_ampel_symbol = tk.Label(
            status_bar,
            text="●",
            fg="#dc2626",
            font=("Segoe UI", 12, "bold"),
            cursor="hand2",
        )
        self.lbl_ampel_symbol.pack(side=tk.LEFT, padx=(0, 6))
        self.lbl_ampel_symbol.bind("<Button-1>", lambda _e: self._systemstatus_umschalten())
        self._tooltip_hinzufuegen(
            self.lbl_ampel_symbol,
            lambda: f"{self._ampel_tooltip_text}\n\n(Klick: Online/Offline wechseln)",
        )

        self.var_status = tk.StringVar(value="")
        self.lbl_status_text = ttk.Label(status_bar, textvariable=self.var_status, font=self._schrift_fuer_bereich("ui"))
        self.lbl_status_text.pack(side=tk.LEFT)

        ttk.Button(status_bar, text="Beenden", command=self._beenden).pack(side=tk.RIGHT, padx=2)
        ttk.Button(status_bar, text="?", width=3, command=self._hilfe_oeffnen).pack(side=tk.RIGHT, padx=2)

        self.var_online_anzeige = tk.StringVar(value="")

        self.root.bind("<Configure>", self._on_root_configure, add="+")
        self.root.bind("<F1>", self._hilfe_oeffnen)
        self.root.bind("<Control-d>", lambda _e: self._starte_express_dictate())
        self.root.bind("<Control-D>", lambda _e: self._starte_express_dictate())
        self.root.bind("<Control-f>", lambda _e: self._starte_fristen_programm([]))
        self.root.bind("<Control-F>", lambda _e: self._starte_fristen_programm([]))
        self.root.bind("<Control-h>", lambda _e: self._starte_fristen_programm([]))
        self.root.bind("<Control-H>", lambda _e: self._starte_fristen_programm([]))
        self.root.bind("<Control-j>", lambda _e: self._starte_fristen_programm([]))
        self.root.bind("<Control-J>", lambda _e: self._starte_fristen_programm([]))
        self.root.bind("<Control-m>", lambda _e: (self._starte_notizen_eigenstaendig(), "break")[1])
        self.root.bind("<Control-M>", lambda _e: (self._starte_notizen_eigenstaendig(), "break")[1])
        self.root.bind("<Control-n>", lambda _e: self._starte_neues_aktenfenster())
        self.root.bind("<Control-N>", lambda _e: self._starte_neues_aktenfenster())
        self.root.bind("<Control-o>", lambda _e: (self.dialog_akte_oeffnen(), "break")[1])
        self.root.bind("<Control-O>", lambda _e: (self.dialog_akte_oeffnen(), "break")[1])
        self.root.bind("<Control-p>", lambda _e: self.dialog_posteingang())
        self.root.bind("<Control-P>", lambda _e: self.dialog_posteingang())
        self.root.bind("<Control-r>", lambda _e: self._starte_rechner())
        self.root.bind("<Control-R>", lambda _e: self._starte_rechner())
        self.root.bind("<Control-s>", lambda _e: self.dialog_suche_oeffnen("rubrum"))
        self.root.bind("<Control-S>", lambda _e: self.dialog_suche_oeffnen("rubrum"))
        self.root.bind("<Control-t>", lambda _e: self._starte_aktenbh())
        self.root.bind("<Control-T>", lambda _e: self._starte_aktenbh())
        self.root.bind("<Control-w>", lambda _e: self._starte_fristen_programm(["--Akte", self.aktuelle_akte.az] if self.aktuelle_akte else []))
        self.root.bind("<Control-W>", lambda _e: self._starte_fristen_programm(["--Akte", self.aktuelle_akte.az] if self.aktuelle_akte else []))
        self.root.bind("<Control-x>", lambda _e: self._beenden())
        self.root.bind("<Control-X>", lambda _e: self._beenden())
        self.root.protocol("WM_DELETE_WINDOW", self._beenden)
        self._wende_akte_schriften_an()
        self._aktualisiere_status(force_check=True)

    def _menueleiste_bauen(self) -> None:
        menubar = tk.Menu(self.root)

        m_datei = tk.Menu(menubar, tearoff=0)
        m_datei.add_command(label="Alle Fenster speichern & schließen", command=self._alle_fenster_speichern_und_schliessen)
        m_datei.add_command(label="Gespeicherte Fensterlisten", command=self._oeffne_gespeicherte_fensterlisten)
        m_datei.add_separator()
        m_datei.add_command(label="Fensterübersicht", command=self._starte_fensteruebersicht)
        m_datei.add_command(label="Zentrale starten", command=self._starte_zentrale)
        m_datei.add_command(label="NcSiSync (Nextcloud-Synchronisation)", command=self._starte_ncsisync)
        m_datei.add_command(label="Notizen… (Strg+M)", command=self._starte_notizen_eigenstaendig)
        m_datei.add_command(label="Zinsrechner…", command=self._starte_zinsrechner)
        m_datei.add_command(label="Forderungsaufstellung…", command=self._starte_forderungsrechner)
        m_datei.add_command(label="Akteneinsichtsportal", command=self._starte_aeportal)
        m_datei.add_separator()
        letzte_eintraege = self._lade_letzte_akten_mit_rubrum(limit=20)
        for idx, (az_item, rub_item) in enumerate(letzte_eintraege, start=1):
            rub_kurz = (rub_item or "").strip()[:10]
            label_txt = f"{idx}: {az_item}  {rub_kurz}".rstrip()
            m_datei.add_command(label=label_txt, command=lambda a=az_item: self.akte_laden_und_anzeigen(a))
        if letzte_eintraege:
            m_datei.add_separator()
        m_datei.add_command(label="Beenden (Strg+X)", command=self._beenden)
        menubar.add_cascade(label="Datei", menu=m_datei)

        m_akte = tk.Menu(menubar, tearoff=0)
        m_akte.add_command(label="Öffnen… (Strg+O)", command=self.dialog_akte_oeffnen)

        m_suchen = tk.Menu(m_akte, tearoff=0)
        for krit, titel in (
            ("rubrum", "Rubrum… (Strg+S)"),
            ("bemerkung", "Bemerkungen…"),
            ("az", "Aktenzeichen…"),
            ("rechnungsnummer", "Rechnungsnummer…"),
            ("adresse", "Adresse…"),
            ("mandant", "Mandant…"),
            ("gegner", "Gegner…"),
            ("andere", "Andere…"),
            ("gerichte", "Gerichte/Behörden…"),
            ("referat", "Referat…"),
            ("anlagejahr", "Anlagejahr…"),
            ("ablagenummer", "Ablagenummer…"),
        ):
            m_suchen.add_command(label=titel, command=lambda k=krit: self.dialog_suche_oeffnen(k))
        m_akte.add_cascade(label="Suchen", menu=m_suchen)

        m_akte.add_command(label="Posteingang… (Strg+P)", command=self.dialog_posteingang)
        m_akte.add_command(label="Schreiben (RTF)…", command=lambda: self.dialog_schreiben_erstellen(self._aktiver_beteiligter_aus_baum()))
        m_akte.add_command(label="Dokumentvorlagen (docx)…", command=lambda: self.dialog_docx_vorlagen_auswahl(self._aktiver_beteiligter_aus_baum()))
        m_akte.add_command(label="Rechnung", command=lambda: self._rechnung_erstellen(self._aktiver_beteiligter_aus_baum()))
        m_akte.add_command(label="E-Mail", command=lambda: self.dialog_email_an_beteiligten(self._aktiver_beteiligter_aus_baum()))
        m_akte.add_command(label="Wiedervorlagen & Fristen (Strg+W)", command=lambda: self._starte_fristen_programm(["--Akte", self.aktuelle_akte.az] if self.aktuelle_akte else []))
        m_akte.add_separator()
        m_akte.add_command(label="Form ändern (E-Akte / Papierakte)…", command=self.dialog_form_aendern)
        m_akte.add_command(label="Neu anlegen…", command=self.dialog_neue_akte)
        m_akte.add_command(label="Ablegen / Reaktivieren…", command=self.dialog_ablegen_oder_reaktivieren)
        menubar.add_cascade(label="Akte", menu=m_akte)

        m_inhalt = tk.Menu(menubar, tearoff=0)
        m_inhalt.add_command(label="Dokument direkt öffnen…", command=self.dialog_dokument_direkt)
        m_inhalt.add_command(label="Neue Notiz erstellen…", command=self.dialog_notiz_erstellen)
        m_inhalt.add_command(label="Cloud-Zugang / Aufruf…", command=self.dialog_cloud_zugang)
        m_inhalt.add_command(label="Kopien…", command=self.dialog_kopien_hinzufuegen)
        m_inhalt.add_command(label="Porto…", command=self.dialog_porto_hinzufuegen)
        m_inhalt.add_command(label="Reisen…", command=self.dialog_reisen_hinzufuegen)
        m_inhalt.add_command(label="Spesen verwalten / löschen…", command=self.dialog_spesen_verwalten)
        m_inhalt.add_separator()

        m_ausw = tk.Menu(m_inhalt, tearoff=0)
        m_ausw.add_command(label="Nettoerlös nach Ablagejahr…", command=self.dialog_auswertung_nettoerloes_ablagejahr)
        m_ausw.add_command(label="Nettoerlös nach Anlagejahr…", command=self.dialog_auswertung_nettoerloes_anlagejahr)
        m_ausw.add_command(label="Akten…", command=self.dialog_auswertung_akten_uebersicht)
        m_inhalt.add_cascade(label="Auswertungen", menu=m_ausw)

        m_inhalt.add_separator()
        m_inhalt.add_command(label="Textvorlagen", command=lambda: self.dialog_docx_vorlagen_auswahl(self._aktiver_beteiligter_aus_baum()))
        m_inhalt.add_command(label="Markdown-Konverter (Word)…", command=self.dialog_markdown_word_konverter)
        m_inhalt.add_command(label="GiroCode", command=lambda: self._starte_modul("GiroCode.exe", []))
        m_inhalt.add_command(label="beA Web", command=lambda: self._starte_modul("SokoIur_Webview.exe", ["bea"]))
        m_inhalt.add_command(label="Fensterliste", command=lambda: self._starte_modul("SokoIur_Fensterliste.exe", []))
        m_inhalt.add_command(label="Pfändungsfreibeträge", command=lambda: self._starte_modul("SokoIur_Pfändungsrechner.exe", []))
        m_inhalt.add_command(label="Zinsberechnung", command=lambda: self._starte_modul("Zinsen.exe", []))
        menubar.add_cascade(label="Inhalt", menu=m_inhalt)

        m_recherche = tk.Menu(menubar, tearoff=0)
        for eintrag in self.service.recherche_ziele_laden():
            m_recherche.add_command(
                label=eintrag["name"],
                command=lambda z=eintrag["ziel"]: self._recherche_ziel_starten(z),
            )
        if m_recherche.index("end") is not None:
            m_recherche.add_separator()
        m_recherche.add_command(label="Recherche öffnen / konfigurieren…", command=self.dialog_recherche)
        menubar.add_cascade(label="Recherche", menu=m_recherche)

        m_bh = tk.Menu(menubar, tearoff=0)
        m_bh.add_command(label="Akte STRG+T (Aktenbuchhaltung)", command=self._starte_aktenbh)
        m_bh.add_command(label="Konten (Finanzbuchhaltung)", command=self._starte_fibu)
        m_bh.add_command(label="FibuEA (Einnahmen/Ausgaben)", command=self._starte_fibuea)
        m_bh.add_separator()
        m_bh.add_command(label="Saldenliste", command=lambda: self._starte_modul("FiBuSalden.exe", []))
        m_bh.add_command(label="Journal", command=lambda: self._starte_modul("FiBuJournal.exe", []))
        m_bh.add_command(label="Kosten", command=self.dialog_auswertung_akten_uebersicht)
        m_bh.add_command(label="OP-Liste", command=lambda: self._starte_modul("OP-Liste.exe", []))
        m_bh.add_command(label="Nettoerlös", command=lambda: self.dialog_auswertung_nettoerloes("anlagejahr"))
        menubar.add_cascade(label="Buchhaltung", menu=m_bh)

        m_einst = tk.Menu(menubar, tearoff=0)
        m_einst.add_command(label="Einstellungen öffnen (si_konfig)", command=self._starte_si_konfig)
        m_einst.add_command(label="NcSiSync (Nextcloud-Synchronisation)", command=self._starte_ncsisync)
        m_einst.add_separator()
        m_prog = tk.Menu(m_einst, tearoff=0)
        m_prog.add_command(label="Aktenzeichen…", command=self.einst_aktenzeichen)
        m_prog.add_command(label="Ablagenummer…", command=self.einst_ablagenummer)
        m_prog.add_command(label="Sachbearbeiter…", command=self.einst_sachbearbeiter)
        m_prog.add_command(label="Referate…", command=self.einst_referate)
        m_prog.add_command(label="Rechnungsnummer…", command=self.einst_rechnungsnummer)
        m_prog.add_command(label="Recherche-Ziele…", command=self.dialog_recherche)
        m_prog.add_command(label="Dateifilter…", command=lambda: self.einst_dateifilter("Endung", "Dateifilter"))
        m_prog.add_command(label="Cloud-URL & Filter…", command=self.einst_cloud)
        m_prog.add_command(label="beA-Dateifilter…", command=lambda: self.einst_dateifilter("Bea", "beA-Dateifilter"))
        m_prog.add_command(label="PDF-Unterstützung…", command=self.einst_pdf)
        m_prog.add_command(label="Schrift…", command=self.einst_schrift)
        m_prog.add_command(label="Vorschaugröße…", command=self.dialog_vorschau_groesse)
        m_prog.add_command(label="E-Mail-Vorlagen (Editor)…", command=self.dialog_email_vorlagen_editor)
        m_prog.add_command(label="E-Mail-Vorlagen (Datei)…", command=self.einst_email_vorlagen)
        m_prog.add_command(label="Version als stabil setzen", command=lambda: self.einst_release_kanal("stabil"))
        m_prog.add_command(label="Version als Beta setzen", command=lambda: self.einst_release_kanal("beta"))
        m_einst.add_cascade(label="Programmeinstellungen", menu=m_prog)
        m_einst.add_separator()
        m_einst.add_command(label="Offline Postgres sync", command=self.dialog_postgres_sync)
        m_einst.add_command(label="Offline Postgres", command=self.dialog_offline_postgres_umschalten)
        m_einst.add_separator()
        m_einst.add_command(label="Arbeitsplatz-Update", command=self._arbeitsplatz_update_starten)

        m_bkp = tk.Menu(m_einst, tearoff=0)
        m_bkp.add_command(label="Backup Arbeitsplatz (7z)", command=lambda: self._backup_ausfuehren("arbeitsplatz"))
        m_bkp.add_command(label="Backup Daten (7z)", command=lambda: self._backup_ausfuehren("daten"))
        m_bkp.add_command(label="Backup einrichten…", command=self.einst_backup)
        m_einst.add_cascade(label="Backup", menu=m_bkp)

        m_tw = tk.Menu(m_einst, tearoff=0)
        m_tw.add_command(label="Tageszahl anzeigen…", command=self.dialog_tageszahl)
        m_einst.add_cascade(label="Tweaks", menu=m_tw)

        menubar.add_cascade(label="⚙", menu=m_einst)

        m_hilfe = tk.Menu(menubar, tearoff=0)
        m_hilfe.add_command(label="Hilfe (F1)", command=self._hilfe_oeffnen)
        m_hilfe.add_command(label="Änderungen", command=self._aenderungen_oeffnen)
        m_hilfe.add_command(label="Tastaturkürzel", command=self.dialog_shortcuts)
        m_hilfe.add_command(label="Kommandozeilenparameter", command=self._kommandozeile_oeffnen)
        m_hilfe.add_command(label="Info", command=self.dialog_info)

        menubar.add_cascade(label="?", menu=m_hilfe)

        self.root.config(menu=menubar)

    def akte_laden_und_anzeigen(self, az: str) -> None:
        self.root.config(cursor="watch")
        self.root.update_idletasks()
        try:
            detail = self.service.akte_laden(az)
        except Exception as exc:
            if self.root.winfo_exists():
                self.root.config(cursor="")
            messagebox.showwarning(
                "Offline-Hinweis",
                f"Akte '{az}' konnte im aktuellen Zustand nicht geladen werden:\n{exc}",
                parent=self.root,
            )
            self._aktualisiere_status(force_check=True)
            return
        finally:
            if self.root.winfo_exists():
                self.root.config(cursor="")

        if detail is None:
            pg_ok = self.service.akten_repo.ist_pg_erreichbar(max_alter_sek=3.0, timeout_sek=0.4)
            hinweis = (
                f"Die Akte '{az}' wurde nicht gefunden."
                if pg_ok
                else f"PostgreSQL ist offline und die Akte '{az}' ist nicht im lokalen Offlinespiegel enthalten."
            )
            messagebox.showwarning("Akte nicht gefunden", hinweis, parent=self.root)
            self._aktualisiere_status(force_check=False)
            return

        self.aktuelle_akte = detail
        try:
            speichere_letzte_akte_in_lokal_siu(self.siu, detail.az)
            self._speichere_letzte_akte_rubrum_arbeitsplatz(detail.az, detail.rubrum)
        except Exception:
            pass

        az_anzeige = f"{detail.az} (Abl.: {detail.ablage_nummer})" if detail.ist_abgelegt else f"{detail.az}{detail.form}"
        self.var_az_titel.set(az_anzeige)
        self.var_rubrum_titel.set(detail.rubrum)
        self._aktualisiere_kopf_farbe()

        self.tree_akte.delete(*self.tree_akte.get_children())
        self.tree_akte.insert("", tk.END, iid="Akte", text=az_anzeige, open=True)
        for node_id, label in (
            ("Rubrum", f"📖 {detail.rubrum or 'Rubrum'}"),
            ("Dokumente", "📄 Dokumente"),
            ("Cloud", "☁ Cloud"),
            ("Bea", "✉ beA"),
            ("Fristen", "⏰ Fristen (Strg+W)"),
            ("Aktenkonto", "💵 Aktenkonto"),
            ("Spesen", "🪙 Spesen"),
        ):
            self.tree_akte.insert("Akte", tk.END, iid=node_id, text=label)

        for kat in self.service.KATEGORIEN:
            self.tree_akte.insert("Akte", tk.END, iid=f"KAT_{kat}", text=kat, open=True)
            for bet in detail.beteiligte.get(kat, []):
                self.tree_akte.insert(f"KAT_{kat}", tk.END, iid=f"BET_{kat}_{bet.slot}", text=formatiere_beteiligter_baum_text(bet))

        self.aktueller_knoten = "Rubrum"
        self.tree_akte.selection_set("Rubrum")
        self._ansicht_aktualisieren()
        self._aktualisiere_status(force_check=False)

    def _on_datei_enter(self, _event=None) -> str:
        eintrag = self._ausgewaehlte_datei() if hasattr(self, "_ausgewaehlte_datei") else None
        if eintrag is None:
            return "break"
        if hasattr(self, "oeffne_ausgewaehlte_datei_oder_notiz"):
            self.oeffne_ausgewaehlte_datei_oder_notiz()
        elif hasattr(self, "_on_datei_doppelklick"):
            self._on_datei_doppelklick()
        return "break"

    def _on_datei_delete(self, _event=None) -> str:
        eintrag = self._ausgewaehlte_datei() if hasattr(self, "_ausgewaehlte_datei") else None
        if eintrag is None or eintrag.name == ".." or eintrag.ist_ablage:
            return "break"
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return "break"
        if hasattr(self, "_kontext_papierkorb"):
            self._kontext_papierkorb(eintrag)
        return "break"

    def _baum_hover_schliessen(self, _event=None) -> None:
        self._baum_hover_iid = ""
        win = getattr(self, "_baum_hover_win", None)
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
            self._baum_hover_win = None

    def _on_baum_hover_motion(self, event) -> None:
        if self.aktuelle_akte is None or not hasattr(self, "tree_akte"):
            self._baum_hover_schliessen()
            return
        row_iid = self.tree_akte.identify_row(event.y)
        if not row_iid or not row_iid.startswith("BET_"):
            self._baum_hover_schliessen()
            return

        parts = row_iid.split("_", 2)
        if len(parts) < 3:
            self._baum_hover_schliessen()
            return
        kat = parts[1]
        try:
            slot = int(parts[2])
        except ValueError:
            self._baum_hover_schliessen()
            return

        bet = next((b for b in self.aktuelle_akte.beteiligte.get(kat, []) if b.slot == slot), None)
        tip_text = formatiere_beteiligter_hover_text(bet)
        if not tip_text:
            self._baum_hover_schliessen()
            return

        x_pos = int(event.x_root) + 14
        y_pos = int(event.y_root) + 12

        if self._baum_hover_win is not None and self._baum_hover_win.winfo_exists() and self._baum_hover_iid == row_iid:
            self._baum_hover_win.wm_geometry(f"+{x_pos}+{y_pos}")
            return

        self._baum_hover_schliessen()
        self._baum_hover_iid = row_iid
        w = tk.Toplevel(self.root)
        w.wm_overrideredirect(True)
        w.wm_geometry(f"+{x_pos}+{y_pos}")
        lbl = tk.Label(
            w,
            text=tip_text,
            background="#ffffe0",
            foreground="#111827",
            relief=tk.SOLID,
            borderwidth=1,
            padx=6,
            pady=3,
            justify=tk.LEFT,
            font=("Segoe UI", 9),
        )
        lbl.pack()
        self._baum_hover_win = w

    def _on_baum_auswahl(self, _event=None) -> None:
        sel = self.tree_akte.selection()
        if not sel:
            return
        self.aktueller_knoten = sel[0]
        self._ansicht_aktualisieren()

    def _ansicht_aktualisieren(self) -> None:
        self._dropfeld_aktualisieren()
        for w in self.aktion_bar.winfo_children():
            w.destroy()
        self.btn_beschreibung_aendern = None
        self.btn_datei_umbenennen = None

        if self.aktuelle_akte is None:
            self._zeige_text("Bitte öffnen Sie über 'AZ' (Strg+O) oder 'Suchen…' (Strg+S) eine Akte.")
            return

        knoten = self.aktueller_knoten
        jahr, nr = split_aktenzeichen(self.aktuelle_akte.az)

        if knoten in ("Dokumente", "Cloud", "Bea"):
            self.basis_unterordner = f"{jahr}\\{nr}"
            self.aktueller_unterordner = self.basis_unterordner
            if knoten == "Cloud":
                try:
                    self.service.cloud_readme_bei_aenderung_aktualisieren(
                        self.aktuelle_akte,
                        self.aktueller_unterordner,
                        erzwingen=False,
                    )
                except Exception:
                    pass
            self._zeige_dateiliste(knoten, self.aktueller_unterordner)
            if knoten == "Cloud":
                if self._hat_cloud_zugang_komplett(self.aktuelle_akte.az):
                    btn_cloud = tk.Button(
                        self.aktion_bar,
                        text="Cloud",
                        background="#2e9e44",
                        activebackground="#237d34",
                        foreground="white",
                        activeforeground="white",
                        relief=tk.RAISED,
                        borderwidth=1,
                        padx=8,
                        pady=1,
                        command=self.dialog_cloud_zugang,
                    )
                    btn_cloud.pack(side=tk.LEFT, padx=2)
                else:
                    btn_cloud = tk.Button(
                        self.aktion_bar,
                        text="Cloud",
                        relief=tk.RAISED,
                        borderwidth=1,
                        padx=8,
                        pady=1,
                        command=self.dialog_cloud_zugang,
                    )
                    btn_cloud.pack(side=tk.LEFT, padx=2)
            ttk.Button(self.aktion_bar, text="Öffnen", command=self.oeffne_ausgewaehlte_datei_oder_notiz).pack(side=tk.LEFT, padx=2)
            self.btn_beschreibung_aendern = ttk.Button(
                self.aktion_bar,
                text="Beschreibung",
                state="disabled",
                command=self.dialog_beschreibung_aendern,
            )
            self.btn_beschreibung_aendern.pack(side=tk.LEFT, padx=2)
            self.btn_datei_umbenennen = ttk.Button(
                self.aktion_bar,
                text="Umbenennen",
                state="disabled",
                command=self.dialog_datei_umbenennen,
            )
            self.btn_datei_umbenennen.pack(side=tk.LEFT, padx=2)
            ttk.Button(
                self.aktion_bar,
                text="Laden",
                command=lambda k=knoten: self._zeige_dateiliste(k, self.aktueller_unterordner),
            ).pack(side=tk.LEFT, padx=2)
            btn_pfad = ttk.Button(
                self.aktion_bar,
                text="Pfad",
                command=lambda k=knoten: self._pfad_in_zwischenablage_kopieren(k),
            )
            btn_pfad.pack(side=tk.LEFT, padx=2)
            self._tooltip_hinzufuegen(btn_pfad, "Den aktuellen Pfad in die Zwischenablage kopieren")
            if knoten == "Dokumente":
                if not self.aktuelle_akte.ist_abgelegt:
                    btn_notiz = ttk.Button(
                        self.aktion_bar,
                        text="Notiz",
                        command=self.dialog_notiz_erstellen,
                    )
                    btn_notiz.pack(side=tk.LEFT, padx=(2, 1))
                    self._tooltip_hinzufuegen(btn_notiz, "Neue Markdown-Notiz in notes erstellen und öffnen")
                self.btn_notiz_eingang = ttk.Button(
                    self.aktion_bar,
                    text=str(self.eingang_notizen_anzahl())[:3],
                    width=3,
                    command=self.dialog_notiz_eingang,
                )
                self.btn_notiz_eingang.pack(side=tk.LEFT, padx=(0, 2))
                self._tooltip_hinzufuegen(self.btn_notiz_eingang, "Notiz-Eingang (_Eingang) öffnen")
            ttk.Button(
                self.aktion_bar,
                text="Explorer",
                command=lambda k=knoten: self._ordner_im_explorer_oeffnen(k, self.aktueller_unterordner),
            ).pack(side=tk.LEFT, padx=2)
            if knoten == "Dokumente":
                btn_pk = ttk.Button(
                    self.aktion_bar,
                    text="🗑",
                    width=3,
                    command=self.dialog_papierkorb_wiederherstellen,
                )
                btn_pk.pack(side=tk.LEFT, padx=(1, 2))
                self._tooltip_hinzufuegen(btn_pk, "Papierkorb für diese Akte öffnen & Dateien wiederherstellen")
            self._on_datei_auswahl()
            return

        if knoten in ("Fristen", "Wiedervorlagen"):
            self._zeige_fristen_ansicht(self.aktuelle_akte.az)

            btn_fristen_icon = tk.Button(
                self.aktion_bar,
                text="⏰",
                width=4,
                bg="#FFFFFF",
                activebackground="#000000",
                fg="#FF0000",
                relief=tk.RAISED,
                bd=1,
                command=lambda az=self.aktuelle_akte.az: self._starte_fristen_programm(["--Akte", az]),
            )
            btn_fristen_icon.pack(side=tk.LEFT, padx=(2, 4))
            self._tooltip_hinzufuegen(btn_fristen_icon, "Aufruf der Fristenverwaltung")

            btn_wv_neu = tk.Button(
                self.aktion_bar,
                text="Neu",
                bg="#f2c900",
                activebackground="#e0b800",
                fg="#000000",
                relief=tk.RAISED,
                bd=1,
                padx=8,
                pady=1,
                command=self._fristen_neu_dialog,
            )
            btn_wv_neu.pack(side=tk.LEFT, padx=2)

            ttk.Button(
                self.aktion_bar,
                text="Bearb.",
                command=self._fristen_bearbeiten_dialog,
            ).pack(side=tk.LEFT, padx=2)

            btn_wv_erl = tk.Button(
                self.aktion_bar,
                text="Erl",
                bg="#2e9e44",
                activebackground="#238236",
                fg="#ffffff",
                relief=tk.RAISED,
                bd=1,
                padx=8,
                pady=1,
                command=self._fristen_erledigen_direkt,
            )
            btn_wv_erl.pack(side=tk.LEFT, padx=2)

            ttk.Button(
                self.aktion_bar,
                text="Erl. und Neu",
                command=self._fristen_erl_und_neu_dialog,
            ).pack(side=tk.LEFT, padx=2)

            btn_wv_post = tk.Button(
                self.aktion_bar,
                text="Post",
                bg="#bae6fd",
                activebackground="#7dd3fc",
                fg="#0f172a",
                relief=tk.RAISED,
                bd=1,
                padx=8,
                pady=1,
                command=self._fristen_posteingang_dialog,
            )
            btn_wv_post.pack(side=tk.LEFT, padx=2)
            return

        if knoten == "Aktenkonto":
            summen_zeile = self._zeige_aktenkonto_ansicht(self.aktuelle_akte.az)
            ttk.Button(self.aktion_bar, text="AktenBH", command=self._starte_aktenbh).pack(side=tk.LEFT, padx=(2, 12))
            ttk.Label(
                self.aktion_bar,
                text=summen_zeile,
                font=self._schrift_fuer_bereich("aktenkonto", extra_weight="bold"),
            ).pack(side=tk.LEFT, padx=4)
            return

        if knoten == "Spesen":
            info = self.service.spesen_listen_laden(self.aktuelle_akte.az)
            zeilen = ["Kopien:", "======="]
            if info["kopien_zeilen"]:
                for z in info["kopien_zeilen"]:
                    zeilen.append(f"  {z[0]}  |  {z[1]} Stk.  |  {z[2]}")
                zeilen.append(f"Gesamt {info['kopien_gesamt']} Kopien")
            else:
                zeilen.append("  Zu dieser Akte sind noch keine Kopien erfasst.")

            zeilen.extend(["", "Porto:", "======"])
            if info["porto_zeilen"]:
                for z in info["porto_zeilen"]:
                    zeilen.append(f"  {z[0]}  |  {z[1]} € brutto ({z[2]} € netto)  |  {z[3]}")
                zeilen.append(f"Gesamt {info['porto_brutto']} EUR Brutto - {info['porto_netto']} EUR netto")
            else:
                zeilen.append("  Zu dieser Akte ist noch kein Porto erfasst.")

            zeilen.extend(["", "Reisekosten:", "============"])
            if info["reisen_zeilen"]:
                for z in info["reisen_zeilen"]:
                    zeilen.append(f"  {z[0]}  |  {z[1]}  |  {z[2]} €  |  {z[3]}")
                zeilen.append(f"Gesamt {info['reisen_gesamt']} EUR Reisekosten")
            else:
                zeilen.append("  Zu dieser Akte sind noch keine Reisekosten erfasst.")

            self._zeige_text("\n".join(zeilen))
            if not self.aktuelle_akte.ist_abgelegt:
                ttk.Button(self.aktion_bar, text="+ Kopien…", command=self.dialog_kopien_hinzufuegen).pack(side=tk.LEFT, padx=2)
                ttk.Button(self.aktion_bar, text="+ Porto…", command=self.dialog_porto_hinzufuegen).pack(side=tk.LEFT, padx=2)
                ttk.Button(self.aktion_bar, text="+ Reisen…", command=self.dialog_reisen_hinzufuegen).pack(side=tk.LEFT, padx=2)
                ttk.Button(self.aktion_bar, text="Spesen verwalten / löschen…", command=self.dialog_spesen_verwalten).pack(side=tk.LEFT, padx=2)
            return

        if knoten.startswith("BET_"):
            _, kat, slot_str = knoten.split("_", 2)
            slot = int(slot_str)
            bet = next((b for b in self.aktuelle_akte.beteiligte.get(kat, []) if b.slot == slot), None)
            self._zeige_beteiligten(bet)
            if not self.aktuelle_akte.ist_abgelegt and bet is not None:
                btn_aendern = ttk.Button(self.aktion_bar, text="ändern", command=lambda b=bet: self.dialog_beteiligten_aendern(b))
                btn_aendern.pack(side=tk.LEFT, padx=2)
                self._tooltip_hinzufuegen(btn_aendern, "Die Adressdaten eines beteiligten löschen.")
                ttk.Button(self.aktion_bar, text="Rolle / AZ…", command=lambda b=bet: self.dialog_beteiligten_rolle_az(b)).pack(side=tk.LEFT, padx=2)
                ttk.Button(self.aktion_bar, text="Entfernen", command=lambda b=bet: self.dialog_beteiligten_entfernen(b)).pack(side=tk.LEFT, padx=2)
                btn_docx = tk.Button(
                    self.aktion_bar,
                    text="Schreiben",
                    bg="#dcfce7",
                    activebackground="#bbf7d0",
                    fg="#166534",
                    activeforeground="#14532d",
                    relief=tk.RAISED,
                    bd=1,
                    padx=8,
                    pady=1,
                    command=lambda b=bet: self.dialog_docx_vorlagen_auswahl(b),
                )
                btn_docx.pack(side=tk.LEFT, padx=(2, 1))
                self._tooltip_hinzufuegen(btn_docx, "DOCX-Textvorlagen verwalten und Dokument erstellen")
                btn_rechnung = tk.Button(
                    self.aktion_bar,
                    text="Rechnung",
                    bg="#fef9c3",
                    activebackground="#fef08a",
                    fg="#713f12",
                    activeforeground="#713f12",
                    relief=tk.RAISED,
                    bd=1,
                    padx=8,
                    pady=1,
                    command=lambda b=bet: self._rechnung_erstellen(b),
                )
                btn_rechnung.pack(side=tk.LEFT, padx=2)
                btn_email = tk.Button(
                    self.aktion_bar,
                    text="E-Mail",
                    bg="#dbeafe",
                    activebackground="#bfdbfe",
                    fg="#1e3a8a",
                    activeforeground="#1e3a8a",
                    relief=tk.RAISED,
                    bd=1,
                    padx=8,
                    pady=1,
                    command=lambda b=bet: self.dialog_email_an_beteiligten(b),
                )
                btn_email.pack(side=tk.LEFT, padx=2)
            return

        if knoten.startswith("KAT_") and not self.aktuelle_akte.ist_abgelegt:
            kat = knoten[4:]
            ttk.Button(
                self.aktion_bar,
                text=f"Beteiligten zu '{kat}' hinzufügen…",
                command=lambda k=kat: self.dialog_beteiligten_hinzufuegen(k),
            ).pack(side=tk.LEFT, padx=2)

        a = self.aktuelle_akte
        verjaehrt_fmt = self._formatiere_tageszahl_oder_datum(a.verjaehrt)
        anlage_fmt = self._formatiere_tageszahl_oder_datum(a.anlage_dat)
        aenderung_fmt = self._formatiere_tageszahl_oder_datum(a.aenderung_dat)
        zeilen = [
            f"Aktenzeichen:   {a.az}{a.form}",
            f"Rubrum:         {a.rubrum}",
            f"Bemerkung 1:    {a.bemerkung1}",
            f"Bemerkung 2:    {a.bemerkung2}",
            f"Referat:        {a.referat}",
            f"Sachbearbeiter: {a.sachbearbeiter} ({a.sachbearbeiter_kuerzel})",
            f"Verjährt:       {verjaehrt_fmt}",
            f"Angelegt:       {anlage_fmt}",
            f"Geändert:       {aenderung_fmt}",
        ]
        if a.ist_abgelegt:
            zeilen.append(f"Abgelegt:       {a.ablage_dat} (Ablage-Nr.: {a.ablage_nummer})")
        if a.abgelegt_historie:
            zeilen.append(f"Ablage-Historie:{a.abgelegt_historie}")
        self._zeige_text("\n".join(zeilen))

        if not a.ist_abgelegt:
            ttk.Button(self.aktion_bar, text="Rubrum…", command=self.dialog_rubrum_aendern).pack(side=tk.LEFT, padx=2)
            ttk.Button(self.aktion_bar, text="Bemerkung…", command=self.dialog_bemerkung_aendern).pack(side=tk.LEFT, padx=2)
            ttk.Button(self.aktion_bar, text="Sachb.…", command=self.dialog_sachbearbeiter_aendern).pack(side=tk.LEFT, padx=2)
            ttk.Button(self.aktion_bar, text="Referat…", command=self.dialog_referat_aendern).pack(side=tk.LEFT, padx=2)
            ttk.Button(self.aktion_bar, text="Verjährung…", command=self.dialog_verjaehrung_aendern).pack(side=tk.LEFT, padx=2)
            ttk.Button(self.aktion_bar, text="Anlage…", command=self.dialog_anlagedatum_aendern).pack(side=tk.LEFT, padx=2)
            btn_schreiben_root = ttk.Button(self.aktion_bar, text="📄 Schreiben", command=lambda: self.dialog_docx_vorlagen_auswahl(None))
            btn_schreiben_root.pack(side=tk.LEFT, padx=2)
            self._tooltip_hinzufuegen(btn_schreiben_root, "Vorlagenverwaltung öffnen und Schreiben erstellen")
            ttk.Button(self.aktion_bar, text="Ablegen…", command=self.dialog_ablegen_oder_reaktivieren).pack(side=tk.LEFT, padx=2)
        else:
            ttk.Button(self.aktion_bar, text="Akte reaktivieren…", command=self.dialog_ablegen_oder_reaktivieren).pack(side=tk.LEFT, padx=2)

    @staticmethod
    def _formatiere_tageszahl_oder_datum(wert: Any) -> str:
        r"""Wandelt Excel-/SIU-Tageszahlen (Tage seit 30.12.1899) oder Datumswerte in dd.mm.yyyy um."""
        if wert is None or isinstance(wert, bool):
            return ""
        if isinstance(wert, datetime):
            return wert.strftime("%d.%m.%Y")
        if isinstance(wert, date):
            return wert.strftime("%d.%m.%Y")
        if isinstance(wert, int):
            if abs(wert) > 100_000_000:
                try:
                    return datetime.fromtimestamp(wert).strftime("%d.%m.%Y")
                except (ValueError, OSError):
                    return ""
            if -400000 <= wert <= 400000:
                try:
                    return (date(1899, 12, 30) + timedelta(days=wert)).strftime("%d.%m.%Y")
                except OverflowError:
                    return ""
            return str(wert)
        s = str(wert).strip()
        if not s:
            return ""
        if s.lstrip("-").isdigit():
            try:
                num = int(s)
                if abs(num) > 100_000_000:
                    return datetime.fromtimestamp(num).strftime("%d.%m.%Y")
                if -400000 <= num <= 400000:
                    return (date(1899, 12, 30) + timedelta(days=num)).strftime("%d.%m.%Y")
            except (ValueError, OSError, OverflowError):
                pass
        try:
            formatted = formatiere_datum_oder_serial(wert, allow_unix_seconds=False, default="")
            if formatted:
                return formatted
        except OverflowError:
            pass
        parsed = parse_datum_flexibel(s, fallback=None)
        if parsed is not None:
            return parsed.strftime("%d.%m.%Y")
        return s.split(" ")[0].split("T")[0]

    def _zeige_text(self, inhalt: str) -> None:
        self.file_frame.grid_remove()
        if hasattr(self, "fristen_frame"):
            self.fristen_frame.grid_remove()
        if hasattr(self, "aktenkonto_frame"):
            self.aktenkonto_frame.grid_remove()
        self.text_detail.grid()
        self.text_detail.configure(state="normal")
        self.text_detail.delete("1.0", tk.END)
        for tag_name in tuple(self.text_detail.tag_names()):
            if tag_name != "sel":
                self.text_detail.tag_delete(tag_name)
        self.text_detail.configure(font=self._schrift_fuer_bereich("detail"), background="#f8fafc", foreground="#0f172a")
        self.text_detail.insert("1.0", inhalt)
        self.text_detail.configure(state="disabled")

    def dialog_akte_oeffnen(self) -> None:
        vorgabe = self.aktuelle_akte.az if self.aktuelle_akte else ""
        eingabe = self._frage_text("Akte öffnen", "Bitte Aktenzeichen eingeben (z. B. 25/555):", initial=vorgabe)
        if not eingabe:
            return
        az = eingabe.strip()
        if "/" not in az and len(az) >= 3 and az[:2].isdigit():
            az = f"{az[:2]}/{az[2:]}"
        self.akte_laden_und_anzeigen(az)

    def _starte_notizen_eigenstaendig(self) -> None:
        import subprocess

        args = ["--notizen"]
        if getattr(self.cli, "offline", None) is True or (isinstance(self.cli, dict) and self.cli.get("offline") is True):
            args.append("--offline")

        try:
            if getattr(sys, "frozen", False):
                exe = Path(sys.executable).resolve()
                subprocess.Popen([str(exe), *args], cwd=str(exe.parent))
            else:
                script = Path(__file__).resolve()
                subprocess.Popen([sys.executable, str(script), *args], cwd=str(script.parent))
            return
        except Exception:
            pass
        self.dialog_notizen_uebersicht()

    def _starte_aeportal(self) -> None:
        import subprocess

        if getattr(sys, "frozen", False):
            lokales_dir = Path(sys.executable).resolve().parent
            kandidaten = [
                lokales_dir / "AEPortal.exe",
                lokales_dir / "AEportal.exe",
            ]
        else:
            lokales_dir = Path(__file__).resolve().parent
            kandidaten = [
                lokales_dir / "AEPortal.exe",
                lokales_dir / "AEportal.exe",
                lokales_dir / "AEPortal.py",
            ]

        for cand in kandidaten:
            try:
                if cand.exists() and cand.is_file():
                    if cand.suffix.lower() == ".py":
                        subprocess.Popen([sys.executable, str(cand)], cwd=str(lokales_dir))
                    else:
                        subprocess.Popen([str(cand)], cwd=str(lokales_dir))
                    return
            except Exception as exc:
                messagebox.showerror(
                    "Akteneinsichtsportal",
                    f"Fehler beim Starten von {cand.name}:\n{exc}",
                    parent=self.root,
                )
                return

        messagebox.showwarning(
            "Akteneinsichtsportal",
            f"AEPortal.exe / AEPortal.py wurde im Verzeichnis '{lokales_dir}' nicht gefunden.",
            parent=self.root,
        )

    def _oeffne_gespeicherte_fensterlisten(self) -> None:
        try:
            from si_fenster import oeffne_fensteruebersicht
            app = oeffne_fensteruebersicht(master=self.root, siu=self.siu)
            if app is not None and hasattr(app, "dialog_fensterlisten_verwalten"):
                app.win.after(150, app.dialog_fensterlisten_verwalten)
        except Exception as exc:
            messagebox.showerror("Gespeicherte Fensterlisten", f"Fehler beim Oeffnen der Fensterlisten:\n{exc}", parent=self.root)

    def _beenden(self) -> None:
        try:
            self._baum_hover_schliessen()
        except Exception:
            pass
        try:
            self._datei_hover_schliessen()
        except Exception:
            pass
        try:
            self._merke_aktuelle_dateispaltenbreiten(sofort_pg=True)
        except Exception:
            pass
        try:
            self._speichere_fensterdaten_in_lokal_siu()
        except Exception:
            pass
        self.root.destroy()

    def _aktualisiere_mail_eingang_button(self) -> None:
        btn = getattr(self, "btn_mail_eingang", None)
        if btn is None or not btn.winfo_exists():
            return
        try:
            anz = len(self.service.liste_mail_eingang())
        except Exception:
            anz = 0
        if anz > 0:
            btn.configure(text=f"✉ {anz}", bg="#fef08a", activebackground="#fde047", fg="#0f172a")
        else:
            btn.configure(text="✉", bg="#eff6ff", activebackground="#dbeafe", fg="#1f538d")

    def dialog_mail_eingang_import(self) -> None:
        eingang = self.service.mail_eingang_verzeichnis()
        eingang.mkdir(parents=True, exist_ok=True)
        dateien = self.service.liste_mail_eingang()
        if not dateien:
            messagebox.showinfo(
                "Mail-Eingang leer",
                f"Im Ordner '{eingang}' liegen aktuell keine .eml-Dateien.\n\n"
                "Legen Sie E-Mails (inkl. Anlagen als .eml) in diesen Ordner ab und klicken Sie erneut auf ✉.",
                parent=self.root,
            )
            self._aktualisiere_mail_eingang_button()
            return

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Mail-Eingang übernehmen ({len(dateien)} E-Mail(s))")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 780, 420)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        ttk.Label(frm, text=f"Ordner: {eingang}", font=self._schrift_fuer_bereich("kopf", extra_weight="bold")).grid(
            row=0, column=0, sticky="w", pady=(0, 6)
        )

        cols = ("datei", "az_vorschlag", "betreff", "anhaenge")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="browse")
        tree.heading("datei", text="EML-Datei")
        tree.heading("az_vorschlag", text="AZ-Vorschlag")
        tree.heading("betreff", text="Betreff / Absender")
        tree.heading("anhaenge", text="Anh.")
        tree.column("datei", width=220, anchor="w")
        tree.column("az_vorschlag", width=105, anchor="w")
        tree.column("betreff", width=365, anchor="w")
        tree.column("anhaenge", width=55, anchor="e")

        for p in dateien:
            try:
                parsed, _konf = self.service.eml_konflikt_pruefen(p)
                az_v = parsed.erkanntes_az or (self.aktuelle_akte.az if self.aktuelle_akte else "")
                subj = f"{parsed.betreff or p.stem} — {parsed.absender}".strip(" —")
                anh_cnt = len(parsed.anhaenge)
            except Exception as exc:
                az_v = self.aktuelle_akte.az if self.aktuelle_akte else ""
                subj = f"Fehler beim Lesen: {exc}"
                anh_cnt = 0
            tree.insert("", tk.END, iid=str(p), values=(p.name, az_v, subj, anh_cnt))

        vsb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.grid(row=1, column=0, sticky="nsew")
        vsb.grid(row=1, column=1, sticky="ns")
        tree.selection_set(str(dateien[0]))

        opts = ttk.Frame(frm)
        opts.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 4))
        var_post = tk.BooleanVar(value=True)
        var_move = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="Posteingang in Fristen anlegen", variable=var_post).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Checkbutton(opts, text="Nach Import nach _Importiert verschieben", variable=var_move).pack(side=tk.LEFT)

        def _uebernehmen() -> None:
            sel = tree.selection()
            if not sel:
                return
            eml_p = Path(sel[0])
            vals = tree.item(sel[0], "values")
            vorgabe = str(vals[1] if len(vals) > 1 else "").strip()
            ziel_az = self._frage_text(
                "E-Mail Akte zuordnen",
                f"Ziel-Aktenzeichen für '{eml_p.name}':",
                initial=vorgabe,
            )
            if not ziel_az:
                return
            ziel_az = ziel_az.strip()

            parsed, konflikte = self.service.eml_konflikt_pruefen(eml_p)
            konflikt_aktion = "umbenennen"
            if konflikte:
                konflikt_aktion = self._frage_eml_konflikt(parsed, konflikte)
                if konflikt_aktion == "abbrechen":
                    return

            try:
                erg = self.service.eml_aus_eingang_uebernehmen(
                    eml_pfad=eml_p,
                    ziel_az=ziel_az,
                    konflikt_aktion=konflikt_aktion,
                    posteingang_anlegen=bool(var_post.get()),
                    nach_import_verschieben=bool(var_move.get()),
                )
                self.akte_laden_und_anzeigen(ziel_az)
                self.aktueller_knoten = "Dokumente"
                if self.tree_akte.exists("Dokumente"):
                    self.tree_akte.selection_set("Dokumente")
                self._ansicht_aktualisieren()
                self._aktualisiere_mail_eingang_button()
                pe_txt = f", Posteingang #{erg['posteingang_id']}" if erg.get("posteingang_id") else ""
                self.var_status.set(
                    f"E-Mail ({len(erg.get('dateien') or [])} Datei(en)) nach {ziel_az} übernommen{pe_txt}."
                )
                dlg.destroy()
            except Exception as exc:
                messagebox.showerror("Fehler beim E-Mail-Import", str(exc), parent=dlg)

        def _ordner_oeffnen() -> None:
            if platform.system() == "Windows":
                try:
                    os.startfile(str(eingang))
                except OSError as exc:
                    messagebox.showwarning("Ordner öffnen", f"Ordner konnte nicht geöffnet werden:\n{exc}", parent=dlg)

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Button(btns, text="In Akte übernehmen", command=_uebernehmen).pack(side=tk.LEFT)
        ttk.Button(btns, text="Ordner öffnen", command=_ordner_oeffnen).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(btns, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _starte_zinsrechner(self) -> None:
        try:
            from zinsrechner_ui import oeffne_zinsrechner

            oeffne_zinsrechner(
                self.root,
                siu=self.siu,
                netz_verzeichnis=self.cfg.effektives_netz_verzeichnis,
                version=self.version,
            )
        except Exception as exc:
            messagebox.showerror(
                "Zinsrechner",
                f"Zinsrechner konnte nicht geöffnet werden:\n{exc}",
                parent=self.root,
            )
    def _starte_forderungsrechner(self) -> None:
        try:
            from forderungsrechner_ui import oeffne_forderungsrechner

            akt_akte = getattr(self, "aktuelle_akte", None)
            akt_az = str(getattr(akt_akte, "az", "") or "").strip()
            akt_rub = str(getattr(akt_akte, "rubrum", "") or "").strip()

            if not akt_az:
                title_txt = str(self.root.title() or "")
                m = re.search(r"SokoIurAkte:\s*([^\s|]+)", title_txt)
                if m and m.group(1).lower() != "keine":
                    akt_az = m.group(1).strip()

            if not akt_az:
                letzte = self._lade_letzte_akten_mit_rubrum(limit=1)
                if letzte:
                    akt_az, akt_rub = letzte[0][0].strip(), (akt_rub or letzte[0][1].strip())

            oeffne_forderungsrechner(
                self.root,
                siu=self.siu,
                netz_verzeichnis=self.cfg.effektives_netz_verzeichnis,
                version=self.version,
                aktenzeichen=akt_az,
                rubrum=akt_rub,
                service=getattr(self, "service", None),
            )
        except Exception as exc:
            messagebox.showerror(
                "Forderungsaufstellung",
                f"Forderungsrechner konnte nicht geöffnet werden:\n{exc}",
                parent=self.root,
            )

def main() -> None:
    raw_argv = sys.argv[1:]
    try:
        from si_core.drop_fenster import run_drop_window_from_argv

        drop_rc = run_drop_window_from_argv(raw_argv)
        if drop_rc is not None:
            sys.exit(drop_rc)
    except SystemExit:
        raise
    except Exception:
        pass

    cli = parse_cli_args(raw_argv)
    try:
        log_pfad = _logge_scan_aufruf(raw_argv, cli=cli)
    except Exception:
        log_pfad = _ermittle_scan_log_pfad()

    if cli.get("unbekannt"):
        try:
            _logge_scan_aufruf(
                raw_argv,
                cli=cli,
                hinweis=f"Parameterfehler abgewiesen: {cli['unbekannt']!r}",
            )
        except Exception:
            pass
        messagebox.showerror(
            "SokoIur Akte – Parameterfehler",
            f"Der Aufrufparameter '{cli['unbekannt']}' konnte nicht verarbeitet werden.\n\n"
            f"Aufruf protokolliert in:\n{log_pfad}",
        )
        sys.exit(1)

    if cli.get("test_scan"):
        messagebox.showinfo(
            "Scan-Aufruf Test",
            f"Aufruf wurde protokolliert in:\n{log_pfad}\n\n"
            f"argv: {raw_argv!r}\n"
            f"cli : {cli!r}",
        )

    if bool(cli.get("cache_aktualisieren")):
        exit_code = _fuehre_cli_cache_aktualisierung(cli.get("offline"))
        sys.exit(exit_code)

    if bool(cli.get("sizentrale")):
        from sizentrale import oeffne_sizentrale_fenster

        oeffne_sizentrale_fenster(master=None, version=APP_VERSION)
        return

    if bool(cli.get("sifenster")):
        from si_fenster import oeffne_fensteruebersicht

        oeffne_fensteruebersicht(master=None)
        return

    if bool(cli.get("notizen")):
        from akte_notizen_ui import oeffne_notizen_verwaltung_ohne_akte_gui

        off_raw = cli.get("offline")
        oeffne_notizen_verwaltung_ohne_akte_gui(force_offline=bool(off_raw) if off_raw is not None else None)
        return

    root = tk.Tk()
    SokoIurAkteApp(root, cli=cli, version=APP_VERSION)
    root.mainloop()


if __name__ == "__main__":
    main()