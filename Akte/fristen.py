# -*- coding: utf-8 -*-
r"""
SokoIur Fristen & Wiedervorlagen (Fristen/fristen.py / Fristen.exe).
- Arbeitet gegen PostgreSQL (public.wiedervorlagen) sowie den Offline-Cache.
- Lädt standardmäßig offene Einträge sowie erledigte Einträge der letzten 12 Monate;
  ältere erledigte Einträge können bei Bedarf über eine Schaltfläche nachgeladen werden.
- Blendet Markdown-Notizen mit Fristenvermerk ('wv:DDMMYY') mit ihrem WV-Datum
  und der zugehörigen Akte (AZ) direkt in die Fristenliste ein.
- Enthält den Modus 'Erledigung' mit priorisierter Queue, Zukunfts-WV-Prüfung,
  optionalem Vermerk, Verschiebe-Zähler, JSON-Statistik und logicc.com-Prompts.
"""
from __future__ import annotations

import calendar
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import messagebox, ttk

_AKTE_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _AKTE_DIR.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
if str(_SI_CORE_DIR) in sys.path:
    sys.path.remove(str(_SI_CORE_DIR))
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
if str(_AKTE_DIR) not in sys.path:
    sys.path.insert(0, str(_AKTE_DIR))

from si_core import (
    DbConfig,
    ErledigungStatsStore,
    STANDARD_ARCHIV_MONATE,
    ermittle_ampel_und_db_status,
    FristenConfig,
    hat_zukuenftige_wv_fuer_akte,
    SiuManager,
    standard_frist_datum_ein_monat,
    WV_FRIST_TYPEN,
    WV_TYPEN,
    WiedervorlageEintrag,
    WiedervorlagenOfflineStore,
    WiedervorlagenRepository,
    datum_zu_wv_serial,
    get_bundled_resource as _si_get_bundled_resource,
    get_ini_ci,
    lade_db_config_aus_siu,
    lade_fristen_config,
    lese_akte_version,
    pruefe_netz_und_postgres_status,
    read_ini_safe,
    write_ini_cp1252,
)
from si_core.notizen_repo import NotizenRepository
from si_core.siu_io import lese_aktiven_basis_pfad

from fristen_dialoge import (
    akte_programm_dialog as _dlg_akte_programm,
    darstellung_einstellungen_dialog as _dlg_darstellung,
    eintrag_bearbeiten_dialog as _dlg_eintrag_bearbeiten,
    filter_speichern_oder_bearbeiten_dialog as _dlg_filter_speichern,
    oeffne_markdown_editor as _dlg_markdown_editor,
)
from fristen_erledigung_ui import (
    kopiere_logicc_prompt as _ui_kopiere_logicc_prompt,
    oeffne_erledigung_dialog as _ui_oeffne_erledigung,
    oeffne_stats_dialog as _ui_oeffne_stats,
)
from fristen_ui_helfer import (
    DatumPickerPopup,
    FristenStartCache,
    HoverTooltip,
    SingleInstanceFristenGuard,
    TYP_SYMBOLE_ALLGEMEIN,
    layout_zeile_umbrechend,
    typ_als_symbol,
)

try:
    from version import __version__ as _LOCAL_VERSION
    from version import __date__ as _LOCAL_DATE
except ImportError:
    _LOCAL_VERSION = ""
    _LOCAL_DATE = ""


def _ermittle_aktes_version() -> tuple[str, str]:
    ver_info = lese_akte_version(akte_pfad_hint=Path(__file__).resolve().parent)
    ver = str(ver_info.get("version") or _LOCAL_VERSION or "1.000001").strip().lstrip("Vv")
    stand = str(ver_info.get("date") or _LOCAL_DATE or datetime.now().strftime("%d.%m.%Y")).strip()
    return ver, stand


APP_VERSION, APP_DATE = _ermittle_aktes_version()


def _baue_reine_postgres_db_config(siu: SiuManager) -> DbConfig:
    from si_core import baue_offline_pg_db_config, lese_aktiven_db_modus, pruefe_offline_pg_verfuegbar

    if lese_aktiven_db_modus(siu) == "offline":
        off_ok, _, _ = pruefe_offline_pg_verfuegbar(siu, timeout_sek=0.6)
        if off_ok:
            off_pg = baue_offline_pg_db_config(siu, mdb_spiegel_aktiv=False)
            return DbConfig(
                backend="postgres",
                mdb_spiegel_aktiv=False,
                pg_host=off_pg.pg_host,
                pg_port=off_pg.pg_port,
                pg_dbname=off_pg.pg_dbname,
                pg_user=off_pg.pg_user,
                pg_password=off_pg.pg_password,
                pg_sslmode=off_pg.pg_sslmode,
            )

    basis = lade_db_config_aus_siu(siu)
    return DbConfig(
        backend="postgres",
        mdb_spiegel_aktiv=False,
        pg_host=basis.pg_host,
        pg_port=basis.pg_port,
        pg_dbname=basis.pg_dbname,
        pg_user=basis.pg_user,
        pg_password=basis.pg_password,
        pg_sslmode=basis.pg_sslmode,
    )


def get_bundled_resource(relative_path: str) -> Path | None:
    return _si_get_bundled_resource(relative_path, extra_dirs=[Path(__file__).resolve().parent])


class SokoIurFristenApp:
    SEKTION_LOKAL = "Fristens"
    ICON_FILENAME = "Fristen.ico"
    HELP_REL_PATH = "html/SokoIur_Akte_Hilfe.html"
    HELP_FILENAME = "SokoIur_Akte_Hilfe.html"
    CHANGELOG_REL_PATH = "html/changelog.html"
    CHANGELOG_FILENAME = "changelog.html"

    DEFAULT_FONT_FAMILY = "Segoe UI"
    DEFAULT_FONT_SIZE = 10
    DEFAULT_FIELD_IPADY = 2
    DEFAULT_AKTE_PROGRAMM = "aktes.exe"

    ZEITRAUM_OPTIONEN: tuple[tuple[str, str], ...] = (
        ("ALLE", "Alle"),
        ("UEBERFAELLIG_HEUTE", "Überfällig & Heute"),
        ("UEBERFAELLIG", "Überfällig"),
        ("HEUTE", "Heute"),
        ("NAECHSTE_7_TAGE", "Nächste 7 Tage"),
        ("DIESE_WOCHE", "Diese Woche"),
        ("NAECHSTE_WOCHE", "Nächste Woche"),
        ("NAECHSTE_30_TAGE", "Nächste 30 Tage"),
        ("DIESER_MONAT", "Dieser Monat"),
        ("NAECHSTER_MONAT", "Nächster Monat"),
        ("DIESES_JAHR", "Dieses Jahr (bis 31.12.)"),
    )
    ZEITRAUM_LABELS: dict[str, str] = dict(ZEITRAUM_OPTIONEN)
    ZEITRAUM_KEYS_BY_LABEL: dict[str, str] = {lbl: key for key, lbl in ZEITRAUM_OPTIONEN}

    SCHNELL_ZEITRAEUME: tuple[tuple[str, int, int], ...] = (
        ("1W", 7, 0),
        ("2W", 14, 0),
        ("3W", 21, 0),
        ("4W", 28, 0),
        ("6W", 42, 0),
        ("1M", 0, 1),
        ("2M", 0, 2),
        ("3M", 0, 3),
        ("6M", 0, 6),
        ("1J", 0, 12),
    )

    TYP_SYMBOLE: dict[str, str] = TYP_SYMBOLE_ALLGEMEIN

    DATUM_HINWEIS = (
        "Formate: ddmmyy (301126), dd.mm.yy (30.11.26), dd,mm,yy (30,11,26), "
        "TT.MM.JJJJ oder Seriennummer (40173,14)"
    )

    TYP_TAG_MAP: dict[str, str] = {
        "notfrist": "typ_notfrist",
        "vorfrist": "typ_vorfrist",
        "zahlung": "typ_zahlung",
        "abrechnen": "typ_abrechnen",
        "posteingang": "typ_posteingang",
    }

    def __init__(
        self,
        root: tk.Tk,
        cli_akte: str = "",
        version: str = APP_VERSION,
        stand_datum: str = APP_DATE,
    ) -> None:
        self.root = root
        self.cli_akte = (cli_akte or "").strip()
        ver_akt, stand_akt = _ermittle_aktes_version()
        self.version = (version or ver_akt).lstrip("Vv")
        self.stand_datum = stand_datum or stand_akt
        self.version_text = f"{self.version} vom {self.stand_datum}"

        self._sync_laeuft = False
        self._rubrum_sync_laeuft = False
        self._geom_save_after_id: str | None = None
        self._last_saved_filter_json: str = ""
        self.aeltere_erledigte_geladen: bool = False

        appdata_root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        self.pfad_ressourcen = appdata_root / "si_fristen"
        self.filter_datei = appdata_root / "SokoIur" / "fristen_filter.json"
        self.letzter_filter_datei = appdata_root / "SokoIur" / "fristen_letzter_filter.json"
        self.erledigung_state_datei = appdata_root / "SokoIur" / "erledigung_dialog_state.json"
        self.start_cache = FristenStartCache(appdata_root / "SokoIur" / "fristen_cache.json")
        self.stats_store = ErledigungStatsStore(appdata_root / "SokoIur" / "erledigung_stats.json")

        self.siu = SiuManager()
        self.aktiv_basis_pfad = lese_aktiven_basis_pfad(self.siu)
        self.notizen_repo = NotizenRepository(self.aktiv_basis_pfad)
        self.db_cfg = DbConfig(backend="postgres", mdb_spiegel_aktiv=False)
        self.fristen_cfg = FristenConfig(nur_postgres=True, mdb_spiegel_aktiv=False)
        self.repo = WiedervorlagenRepository(self.siu, self.db_cfg, self.fristen_cfg, nur_postgres=True)
        self.offline_store = WiedervorlagenOfflineStore(self.siu)
        self.systemstatus: dict[str, object] = {}
        self._ampel_tooltip_text: str = ""
        self.lbl_ampel_symbol: tk.Label | None = None

        self.win_x: int | None = None
        self.win_y: int | None = None
        self.win_w: int = 1280
        self.win_h: int = 720
        self.font_family = self.DEFAULT_FONT_FAMILY
        self.font_size = self.DEFAULT_FONT_SIZE
        self.field_ipady = self.DEFAULT_FIELD_IPADY
        self.akte_programm = self.DEFAULT_AKTE_PROGRAMM

        self.sort_col: str = "datum"
        self.sort_desc: bool = False
        self.aktive_filter_typen: list[str] = []
        self.db_items: list[WiedervorlageEintrag] = []
        self.notiz_items: list[WiedervorlageEintrag] = []
        self.all_items: list[WiedervorlageEintrag] = []
        self.filtered_items: list[WiedervorlageEintrag] = []
        self.selected_id: int | None = None
        self._erledigung_win: tk.Toplevel | None = None
        self._erledigung_save_state_fn = None
        self._stats_win: tk.Toplevel | None = None

        self.gespeicherte_filter: dict[str, dict[str, object]] = self._lade_gespeicherte_filter()

        self.konfiguration_laden()
        self.systemstatus = self._aktualisiere_systemstatus()
        self.db_items = self.start_cache.laden(
            include_archiv=self.aeltere_erledigte_geladen,
            archiv_monate=self.fristen_cfg.archiv_erledigt_monate,
        )
        self.notiz_items = self._lade_notiz_wv_eintraege()
        self.all_items = self._vereine_db_und_notiz_eintraege(self.db_items, self.notiz_items)
        self._fenster_aufbauen()
        if not self.cli_akte:
            letzter = self._lade_letzten_filter()
            if letzter:
                self._filter_dict_anwenden_auf_ui(letzter, apply_now=False)
        self._filter_anwenden(fast_first_paint=True)
        self.root.deiconify()
        self.root.lift()

        self.root.after(20, lambda: threading.Thread(target=self.ressourcen_bereitstellen, daemon=True).start())
        self.root.after(80, self._starte_hintergrund_sync)

    @classmethod
    def _normalisiere_zeitraum_key(cls, raw: str | None) -> str:
        val = (raw or "").strip().upper()
        if not val:
            return "ALLE"
        if val in cls.ZEITRAUM_LABELS:
            return val
        if raw in cls.ZEITRAUM_KEYS_BY_LABEL:
            return cls.ZEITRAUM_KEYS_BY_LABEL[raw]
        return "ALLE"

    def _lade_notiz_wv_eintraege(self) -> list[WiedervorlageEintrag]:
        if getattr(self, "notizen_repo", None) is None:
            self.notizen_repo = NotizenRepository(self.aktiv_basis_pfad)
        notiz_fristen = self.notizen_repo.lade_notiz_fristen(include_privat=True)
        ausgabe: list[WiedervorlageEintrag] = []
        for idx, nf in enumerate(notiz_fristen, start=1):
            dt_wv = datetime(nf.wv_datum.year, nf.wv_datum.month, nf.wv_datum.day, 0, 0, 0)
            ausgabe.append(
                WiedervorlageEintrag(
                    id=-100_000 - idx,
                    aktenzeichen=nf.az,
                    datum=dt_wv,
                    datum_serial=datum_zu_wv_serial(dt_wv),
                    text=f"[Notiz {nf.wv_code}] {nf.titel} ({nf.dateiname})",
                    typ="Wiedervorlage",
                    sterne=0,
                    notiz_pfad=str(nf.pfad),
                    sync_uuid=f"notiz-{nf.pfad}",
                    ist_notiz_vermerk=True,
                )
            )
        return ausgabe

    @staticmethod
    def _vereine_db_und_notiz_eintraege(
        db_liste: list[WiedervorlageEintrag],
        notiz_liste: list[WiedervorlageEintrag],
    ) -> list[WiedervorlageEintrag]:
        bereinigte_db = [x for x in db_liste if not x.ist_notiz_vermerk]
        return bereinigte_db + list(notiz_liste)

    def _aktualisiere_systemstatus(self) -> dict[str, object]:
        basis_cfg = lade_db_config_aus_siu(self.siu)
        status = ermittle_ampel_und_db_status(self.siu, basis_cfg, timeout_sek=0.6)
        self.systemstatus = status
        self._ampel_tooltip_text = str(status.get("ampel_tooltip") or status.get("ampel_text") or "")
        if self.lbl_ampel_symbol is not None and self.lbl_ampel_symbol.winfo_exists():
            self.lbl_ampel_symbol.configure(fg=str(status.get("ampel_farbe") or "#dc2626"))
        return status

    def _finde_fristen_icon(self) -> Path | None:
        kandidaten = [
            self.pfad_ressourcen / self.ICON_FILENAME,
            get_bundled_resource(self.ICON_FILENAME),
            Path(__file__).resolve().parent / self.ICON_FILENAME,
            self.siu.pfad_prog / self.ICON_FILENAME,
            self.aktiv_basis_pfad / self.ICON_FILENAME,
        ]
        for ic in kandidaten:
            if ic is not None and ic.exists() and ic.is_file():
                return ic
        return None

    @classmethod
    def _normalisiere_akte_programm(cls, raw: str) -> str:
        val = (raw or "").strip()
        if val.lower() == "akte.exe":
            return "Akte.exe"
        if val.lower() == "aktes.exe":
            return "aktes.exe"
        return cls.DEFAULT_AKTE_PROGRAMM

    @classmethod
    def _typ_als_symbol(cls, typ_wert: str) -> str:
        return typ_als_symbol(typ_wert)

    SORTABLE_BASE_TITLES: dict[str, str] = {
        "az": "AZ",
        "typ": "Typ",
        "datum": "Datum",
        "sterne": "Priorität",
    }

    TYP_SORT_RANK: dict[str, int] = {
        "notfrist": 1,
        "frist": 2,
        "vorfrist": 3,
        "wiedervorlage": 4,
        "posteingang": 5,
        "abrechnen": 6,
        "zahlung": 7,
        "sonstiges": 8,
    }

    def _on_heading_click(self, col: str) -> None:
        if col not in self.SORTABLE_BASE_TITLES:
            return
        if self.sort_col == col:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_col = col
            self.sort_desc = False
        self._update_headings()
        self._filter_anwenden(fast_first_paint=True)

    def _update_headings(self) -> None:
        if not hasattr(self, "tree"):
            return
        for c_key, base_txt in self.SORTABLE_BASE_TITLES.items():
            pfeil = ""
            if c_key == self.sort_col:
                pfeil = " ▼" if self.sort_desc else " ▲"
            self.tree.heading(
                c_key,
                text=f"{base_txt}{pfeil}",
                command=lambda c=c_key: self._on_heading_click(c),
            )

    def _datum_feld_mit_picker(
        self,
        parent: tk.Widget,
        var: tk.StringVar,
        entry_width: int | None = None,
        hover_text: str | None = None,
    ) -> tuple[ttk.Frame, ttk.Entry]:
        wrap = ttk.Frame(parent)
        wrap.columnconfigure(0, weight=1)
        entry_kwargs: dict[str, object] = {"textvariable": var}
        if entry_width is not None:
            entry_kwargs["width"] = entry_width
        ent = ttk.Entry(wrap, **entry_kwargs)
        ent.grid(row=0, column=0, sticky="ew")

        active_picker: list[DatumPickerPopup | None] = [None]

        def _open_picker() -> None:
            cur_p = active_picker[0]
            if cur_p is not None and not cur_p._closed and cur_p.win.winfo_exists():
                cur_p.close()
                active_picker[0] = None
                return
            active_picker[0] = DatumPickerPopup(parent, var, btn_pick)

        btn_pick = ttk.Button(wrap, text="📅", width=3, command=_open_picker)
        btn_pick.grid(row=0, column=1, padx=(4, 0))

        hint = hover_text if hover_text is not None else self.DATUM_HINWEIS
        if hint:
            HoverTooltip(ent, hint)
            HoverTooltip(btn_pick, hint)

        return wrap, ent

    def _font_tuple(self, delta: int = 0, weight: str = "normal") -> tuple[str, int, str]:
        sz = max(7, min(28, int(self.font_size) + int(delta)))
        return (self.font_family, sz, weight)

    def _font_anwenden(self) -> None:
        base_font = self._font_tuple(0, "normal")
        bold_font = self._font_tuple(0, "bold")
        heading_font = self._font_tuple(0, "bold")

        for fname in (
            "TkDefaultFont",
            "TkTextFont",
            "TkMenuFont",
            "TkHeadingFont",
            "TkCaptionFont",
            "TkSmallCaptionFont",
        ):
            try:
                fobj = tkfont.nametofont(fname)
                fobj.configure(family=self.font_family, size=self.font_size)
            except tk.TclError:
                pass

        style = ttk.Style(self.root)
        style.configure(".", font=base_font)
        style.configure("TLabel", font=base_font)
        style.configure("TButton", font=base_font)
        style.configure("TCheckbutton", font=base_font)
        style.configure("TRadiobutton", font=base_font)
        style.configure("TEntry", font=base_font)
        style.configure("TCombobox", font=base_font)
        style.configure("TLabelframe.Label", font=bold_font)
        style.configure(
            "Treeview",
            font=base_font,
            rowheight=max(20, int(self.font_size * 2.2) + self.field_ipady * 2),
        )
        style.configure("Treeview.Heading", font=heading_font)

        if hasattr(self, "lbl_treffer_widget") and self.lbl_treffer_widget.winfo_exists():
            self.lbl_treffer_widget.configure(font=bold_font)

        for btn_attr in ("btn_neu", "btn_erledigung", "btn_erledigen", "btn_neu_erl", "btn_loeschen", "btn_stats"):
            btn = getattr(self, btn_attr, None)
            if btn is not None and btn.winfo_exists():
                btn.configure(font=base_font)

    def speichere_akte_programm_einstellung(self) -> None:
        try:
            target_ini = self._find_lokal_siu() or self.siu.lokal_siu_path
            cp = read_ini_safe(target_ini)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "AkteProgramm", self._normalisiere_akte_programm(self.akte_programm))
            write_ini_cp1252(target_ini, cp)
        except Exception as exc:
            messagebox.showwarning(
                "Akte-Programm speichern",
                f"Die Einstellung für das Akte-Programm konnte nicht gespeichert werden:\n{exc}",
                parent=self.root,
            )

    def akte_programm_dialog(self) -> None:
        _dlg_akte_programm(self)

    def speichere_darstellung_einstellungen(self) -> None:
        try:
            target_ini = self._find_lokal_siu() or self.siu.lokal_siu_path
            cp = read_ini_safe(target_ini)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "Schriftart", str(self.font_family))
            cp.set(self.SEKTION_LOKAL, "Schriftgroesse", str(self.font_size))
            cp.set(self.SEKTION_LOKAL, "FeldHoehe", str(self.field_ipady))
            write_ini_cp1252(target_ini, cp)
        except Exception as exc:
            messagebox.showwarning(
                "Darstellung speichern",
                f"Die Darstellungseinstellungen konnten nicht gespeichert werden:\n{exc}",
                parent=self.root,
            )

    def darstellung_einstellungen_dialog(self) -> None:
        _dlg_darstellung(self)

    def _positioniere_im_hauptfenster(self, win: tk.Toplevel, width: int, height: int) -> None:
        self.root.update_idletasks()
        rx = int(self.root.winfo_rootx())
        ry = int(self.root.winfo_rooty())
        rw = int(self.root.winfo_width()) or self.win_w
        rh = int(self.root.winfo_height()) or self.win_h
        w_clamped = min(width, max(320, rw))
        h_clamped = min(height, max(220, rh))
        pos_x = rx + max(0, (rw - w_clamped) // 2)
        pos_y = ry + max(0, (rh - h_clamped) // 2)
        sw = int(self.root.winfo_screenwidth())
        sh = int(self.root.winfo_screenheight())
        if pos_x + w_clamped > sw:
            pos_x = max(0, sw - w_clamped)
        if pos_y + h_clamped > sh:
            pos_y = max(0, sh - h_clamped)
        win.geometry(f"{w_clamped}x{h_clamped}+{pos_x}+{pos_y}")

    def _lade_erledigung_state(self) -> dict:
        if not self.erledigung_state_datei.exists():
            return {}
        try:
            data = json.loads(self.erledigung_state_datei.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _speichere_erledigung_state(self, state: dict) -> None:
        try:
            self.erledigung_state_datei.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.erledigung_state_datei.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.erledigung_state_datei)
        except Exception:
            pass

    def _find_lokal_siu(self) -> Path | None:
        for name in ("lokal.siu", "Lokal.siu"):
            p = self.siu.pfad_lokal / name
            if p.exists():
                return p
        return None

    def _get_fristens_val(self, cp, key: str, fallback_sections: tuple[str, ...], default: str = "") -> str:
        val = get_ini_ci(cp, self.SEKTION_LOKAL, key, "")
        if val != "":
            return val
        for sec in fallback_sections:
            fb_val = get_ini_ci(cp, sec, key, "")
            if fb_val != "":
                return fb_val
        return default

    def _stelle_fristens_schluessel_sicher(self, cp, siu_path: Path) -> None:
        geaendert = False
        if not cp.has_section(self.SEKTION_LOKAL):
            cp.add_section(self.SEKTION_LOKAL)
            geaendert = True

        defaults: dict[str, str] = {
            "X": str(self.win_x if self.win_x is not None else 50),
            "Y": str(self.win_y if self.win_y is not None else 50),
            "Breite": str(self.win_w),
            "Hoehe": str(self.win_h),
            "Schriftart": self.font_family,
            "Schriftgroesse": str(self.font_size),
            "FeldHoehe": str(self.field_ipady),
            "AkteProgramm": self._normalisiere_akte_programm(self.akte_programm),
            "Version": self.version_text,
        }
        vorhanden = {k.lower() for k in cp.options(self.SEKTION_LOKAL)}
        for k, v in defaults.items():
            if k.lower() not in vorhanden:
                cp.set(self.SEKTION_LOKAL, k, v)
                geaendert = True

        if not cp.has_section("Versionen"):
            cp.add_section("Versionen")
            geaendert = True
        if get_ini_ci(cp, "Versionen", "Fristen.exe", "") != self.version_text:
            cp.set("Versionen", "Fristen.exe", self.version_text)
            geaendert = True

        if geaendert:
            try:
                write_ini_cp1252(siu_path, cp)
            except Exception:
                pass

    def konfiguration_laden(self) -> None:
        self.siu.reload()
        self.aktiv_basis_pfad = lese_aktiven_basis_pfad(self.siu)
        self.notizen_repo = NotizenRepository(self.aktiv_basis_pfad)

        siu_path = self._find_lokal_siu()
        if siu_path is None:
            messagebox.showerror(
                "Achtung!",
                f"Die Konfigurationsdatei {self.siu.pfad_lokal / 'lokal.siu'} fehlt!\nDas Programm wird beendet.",
                parent=self.root,
            )
            self.root.destroy()
            sys.exit(1)

        cp = read_ini_safe(siu_path)
        for attr, key in (("win_x", "X"), ("win_y", "Y")):
            raw = self._get_fristens_val(cp, key, ("FristenFenster",), "")
            if raw != "":
                try:
                    setattr(self, attr, int(round(float(raw.replace(",", ".")))))
                except ValueError:
                    pass
        b_raw = self._get_fristens_val(cp, "Breite", ("FristenFenster",), "")
        h_raw = self._get_fristens_val(cp, "Hoehe", ("FristenFenster",), "") or self._get_fristens_val(
            cp, "Höhe", ("FristenFenster",), ""
        )
        if b_raw != "":
            try:
                b_val = int(round(float(b_raw.replace(",", "."))))
                if b_val >= 500:
                    self.win_w = b_val
            except ValueError:
                pass
        if h_raw != "":
            try:
                h_val = int(round(float(h_raw.replace(",", "."))))
                if h_val >= 350:
                    self.win_h = h_val
            except ValueError:
                pass

        fam = self._get_fristens_val(cp, "Schriftart", ("FristenDarstellung",), self.DEFAULT_FONT_FAMILY)
        if fam:
            self.font_family = fam
        sz_raw = self._get_fristens_val(cp, "Schriftgroesse", ("FristenDarstellung",), str(self.DEFAULT_FONT_SIZE))
        try:
            sz = int(round(float(sz_raw.replace(",", "."))))
            if 7 <= sz <= 28:
                self.font_size = sz
        except ValueError:
            pass
        pad_raw = self._get_fristens_val(cp, "FeldHoehe", ("FristenDarstellung",), str(self.DEFAULT_FIELD_IPADY))
        try:
            pad = int(round(float(pad_raw.replace(",", "."))))
            if 0 <= pad <= 14:
                self.field_ipady = pad
        except ValueError:
            pass

        akte_prog_raw = self._get_fristens_val(cp, "AkteProgramm", ("FristenAkte",), "")
        if akte_prog_raw == "":
            akte_prog_raw = get_ini_ci(cp, "FristenAkte", "Programm", self.DEFAULT_AKTE_PROGRAMM)
        self.akte_programm = self._normalisiere_akte_programm(akte_prog_raw)

        self._stelle_fristens_schluessel_sicher(cp, siu_path)

        self.db_cfg = _baue_reine_postgres_db_config(self.siu)
        self.fristen_cfg = lade_fristen_config(self.siu, self.db_cfg, nur_postgres=True)
        self.repo = WiedervorlagenRepository(self.siu, self.db_cfg, self.fristen_cfg, nur_postgres=True)
        self.offline_store = WiedervorlagenOfflineStore(self.siu)

    def speichere_fenster_geometrie(self) -> None:
        try:
            if not self.root.winfo_exists() or self.root.state() in ("iconic", "zoomed"):
                return
            self.root.update_idletasks()
            x = int(self.root.winfo_x())
            y = int(self.root.winfo_y())
            w = int(self.root.winfo_width())
            h = int(self.root.winfo_height())
            if w < 400 or h < 250 or x < -3000 or y < -3000:
                return
            if self.win_x == x and self.win_y == y and self.win_w == w and self.win_h == h:
                return
            self.win_x, self.win_y, self.win_w, self.win_h = x, y, w, h
            target_ini = self._find_lokal_siu() or self.siu.lokal_siu_path
            cp = read_ini_safe(target_ini)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "X", str(x))
            cp.set(self.SEKTION_LOKAL, "Y", str(y))
            cp.set(self.SEKTION_LOKAL, "Breite", str(w))
            cp.set(self.SEKTION_LOKAL, "Hoehe", str(h))
            write_ini_cp1252(target_ini, cp)
        except Exception:
            pass

    def _schedule_geometrie_speichern(self, _event=None) -> None:
        if _event is not None and _event.widget is not self.root:
            return
        if self._geom_save_after_id is not None:
            try:
                self.root.after_cancel(self._geom_save_after_id)
            except Exception:
                pass
        try:
            self._geom_save_after_id = self.root.after(250, self.speichere_fenster_geometrie)
        except Exception:
            pass

    def ressourcen_bereitstellen(self) -> None:
        try:
            if hasattr(self, "notizen_repo") and self.notizen_repo is not None:
                self.notizen_repo.ensure_sonder_ordner()
            self.pfad_ressourcen.mkdir(parents=True, exist_ok=True)
            html_dir = self.pfad_ressourcen / "html"
            html_dir.mkdir(parents=True, exist_ok=True)
            for rel, fname in (
                (self.HELP_REL_PATH, self.HELP_FILENAME),
                (self.CHANGELOG_REL_PATH, self.CHANGELOG_FILENAME),
            ):
                src = get_bundled_resource(rel)
                if src is not None:
                    dst = html_dir / fname
                    if not dst.exists() or src.stat().st_size != dst.stat().st_size:
                        shutil.copy2(src, dst)
            ico = self._finde_fristen_icon()
            if ico is not None and not (self.pfad_ressourcen / self.ICON_FILENAME).exists():
                shutil.copy2(ico, self.pfad_ressourcen / self.ICON_FILENAME)
        except OSError:
            pass

    def _html_datei_oeffnen(self, rel_path: str, filename: str, anker: str = "") -> None:
        for cand in (
            self.pfad_ressourcen / "html" / filename,
            get_bundled_resource(rel_path),
            self.siu.pfad_prog / "html" / filename,
            self.aktiv_basis_pfad / "html" / filename,
            Path(__file__).resolve().parent / rel_path,
        ):
            if cand is not None and cand.exists():
                uri = cand.resolve().as_uri()
                if anker:
                    uri = f"{uri}{anker}"
                webbrowser.open(uri)
                return
        messagebox.showinfo("Hinweis", f"SokoIur Fristen & Wiedervorlagen V{self.version_text}", parent=self.root)

    def hilfe_oeffnen(self, _event=None) -> None:
        self._html_datei_oeffnen(self.HELP_REL_PATH, self.HELP_FILENAME, "#kap8")

    def changelog_oeffnen(self, _event=None) -> None:
        self._html_datei_oeffnen(self.CHANGELOG_REL_PATH, self.CHANGELOG_FILENAME, "")

    @property
    def ist_offline_aktiv(self) -> bool:
        return not bool(self.systemstatus.get("pg_online"))

    def _lade_db_eintraege_mit_zeitraum(self, *, include_archiv: bool | None = None) -> list[WiedervorlageEintrag]:
        inc_arch = self.aeltere_erledigte_geladen if include_archiv is None else bool(include_archiv)
        monate = int(
            getattr(self.fristen_cfg, "archiv_erledigt_monate", STANDARD_ARCHIV_MONATE)
            or STANDARD_ARCHIV_MONATE
        )
        return self.repo.lade_alle(include_archiv=inc_arch, archiv_monate=monate)

    def _wv_lade_aus_cache(self) -> list[WiedervorlageEintrag]:
        try:
            return self._lade_db_eintraege_mit_zeitraum(include_archiv=self.aeltere_erledigte_geladen)
        except Exception:
            return self.start_cache.laden(
                include_archiv=self.aeltere_erledigte_geladen,
                archiv_monate=self.fristen_cfg.archiv_erledigt_monate,
            )

    def _wv_speichere_in_cache(self, item: WiedervorlageEintrag, is_new: bool = False) -> WiedervorlageEintrag:
        return self.offline_store.speichere_offline(item, is_new=is_new)

    def _wv_loesche_in_cache(self, wv_id: int) -> None:
        self.offline_store.loesche_offline(wv_id)

    def _wv_sync_cache_to_repo(self) -> int:
        return self.offline_store.sync_pending_to_repo(self.repo)

    def _frage_und_synchronisiere_cache_wenn_online(self) -> None:
        if getattr(self, "_wv_sync_prompt_aktiv", False):
            return
        pending = self.offline_store.pending_count()
        if pending <= 0:
            return
        self._wv_sync_prompt_aktiv = True
        try:
            ok = messagebox.askyesno(
                "Stabile Verbindung erkannt – Rückabgleich?",
                f"Es besteht wieder eine Verbindung zu PostgreSQL und es liegen "
                f"{pending} lokale Fristen-/Wiedervorlagen-Änderungen vor.\n\n"
                "Sollen diese Offline-Änderungen jetzt mit PostgreSQL abgeglichen werden?",
                parent=self.root,
            )
            if ok:
                self._daten_neu_laden_async()
        finally:
            self._wv_sync_prompt_aktiv = False

    def aeltere_erledigte_laden(self) -> None:
        self.aeltere_erledigte_geladen = not self.aeltere_erledigte_geladen
        self._aktualisiere_aeltere_button_text()
        self._daten_neu_laden_async()

    def _aktualisiere_aeltere_button_text(self) -> None:
        btn = getattr(self, "btn_aeltere_erledigte", None)
        if btn is not None and btn.winfo_exists():
            if self.aeltere_erledigte_geladen:
                btn.configure(text="Nur ≤12M Erledigte")
            else:
                btn.configure(text="Erledigte > 12M")

    def _starte_hintergrund_sync(self) -> None:
        if self._sync_laeuft:
            return
        self._sync_laeuft = True
        if hasattr(self, "lbl_status"):
            self.lbl_status.set("Prüfe Systemstatus & synchronisiere PostgreSQL + Notizen...")

        def _worker() -> None:
            try:
                status = pruefe_netz_und_postgres_status(
                    self.siu,
                    pg_host=self.db_cfg.pg_host,
                    pg_port=self.db_cfg.pg_port,
                    timeout_sek=1.0,
                )
                pg_online = bool(status.get("pg_online"))
                notiz_eintraege = self._lade_notiz_wv_eintraege()

                if not pg_online:
                    off_items = self._wv_lade_aus_cache()
                    if self.root.winfo_exists():
                        self.root.after(
                            0,
                            lambda db_it=off_items, n_it=notiz_eintraege, st=status: (
                                setattr(self, "_sync_laeuft", False),
                                setattr(self, "systemstatus", st),
                                setattr(self, "db_items", db_it),
                                setattr(self, "notiz_items", n_it),
                                setattr(self, "all_items", self._vereine_db_und_notiz_eintraege(db_it, n_it)),
                                self._aktualisiere_statusleiste(),
                                self._filter_anwenden(fast_first_paint=True),
                            ),
                        )
                    return

                if str(status.get("modus")) == "network" and self.offline_store.pending_count() > 0 and self.root.winfo_exists():
                    self.root.after(50, self._frage_und_synchronisiere_cache_wenn_online)

                frische_db = self._lade_db_eintraege_mit_zeitraum(include_archiv=self.aeltere_erledigte_geladen)
                if not self.aeltere_erledigte_geladen:
                    self.start_cache.speichern(frische_db)

                if self.root.winfo_exists():
                    self.root.after(
                        0,
                        lambda db_it=frische_db, n_it=notiz_eintraege, st=status: (
                            setattr(self, "_sync_laeuft", False),
                            setattr(self, "systemstatus", st),
                            setattr(self, "db_items", db_it),
                            setattr(self, "notiz_items", n_it),
                            setattr(self, "all_items", self._vereine_db_und_notiz_eintraege(db_it, n_it)),
                            self._aktualisiere_statusleiste(),
                            self._filter_anwenden(fast_first_paint=True),
                        ),
                    )
            except Exception as exc:
                if self.root.winfo_exists():
                    self.root.after(
                        0,
                        lambda e=exc: (
                            setattr(self, "_sync_laeuft", False),
                            self.lbl_status.set(f"Sync-Hinweis: {e}") if hasattr(self, "lbl_status") else None,
                        ),
                    )

        threading.Thread(target=_worker, daemon=True).start()

    def _daten_neu_laden_async(self, select_id: int | None = None) -> None:
        if self._sync_laeuft:
            return
        self._sync_laeuft = True
        if hasattr(self, "lbl_status"):
            self.lbl_status.set("Aktualisiere Liste im Hintergrund...")

        def _worker() -> None:
            try:
                status = pruefe_netz_und_postgres_status(
                    self.siu,
                    pg_host=self.db_cfg.pg_host,
                    pg_port=self.db_cfg.pg_port,
                    timeout_sek=1.0,
                )
                pg_online = bool(status.get("pg_online"))
                notiz_eintraege = self._lade_notiz_wv_eintraege()

                if not pg_online:
                    db_it = self._wv_lade_aus_cache()
                else:
                    if str(status.get("modus")) == "network" and self.offline_store.pending_count() > 0:
                        try:
                            self._wv_sync_cache_to_repo()
                        except Exception:
                            pass
                    db_it = self._lade_db_eintraege_mit_zeitraum(include_archiv=self.aeltere_erledigte_geladen)
                    if not self.aeltere_erledigte_geladen:
                        self.start_cache.speichern(db_it)

                def _apply() -> None:
                    self._sync_laeuft = False
                    self.systemstatus = status
                    self.db_items = db_it
                    self.notiz_items = notiz_eintraege
                    self.all_items = self._vereine_db_und_notiz_eintraege(db_it, notiz_eintraege)
                    self._aktualisiere_statusleiste()
                    self._filter_anwenden(fast_first_paint=True)
                    if select_id is not None and hasattr(self, "tree"):
                        sid = str(select_id)
                        if self.tree.exists(sid):
                            self.tree.selection_set(sid)
                            self.tree.focus(sid)
                            self.tree.see(sid)

                if self.root.winfo_exists():
                    self.root.after(0, _apply)
            except Exception as exc:
                def _err() -> None:
                    self._sync_laeuft = False
                    if hasattr(self, "lbl_status"):
                        self.lbl_status.set(f"Aktualisierungshinweis: {exc}")

                if self.root.winfo_exists():
                    self.root.after(0, _err)

        threading.Thread(target=_worker, daemon=True).start()

    def status_neu_pruefen(self) -> None:
        self.siu.reload()
        self.aktiv_basis_pfad = lese_aktiven_basis_pfad(self.siu)
        self.db_cfg = _baue_reine_postgres_db_config(self.siu)
        self.fristen_cfg = lade_fristen_config(self.siu, self.db_cfg, nur_postgres=True)
        self.repo = WiedervorlagenRepository(self.siu, self.db_cfg, self.fristen_cfg, nur_postgres=True)
        status = self._aktualisiere_systemstatus()
        self._aktualisiere_statusleiste()
        self._daten_neu_laden_async()
        messagebox.showinfo(
            "Systemstatus aktualisiert",
            f"Aktueller Status ({status.get('ampel_code')}):\n{status.get('ampel_text')}",
            parent=self.root,
        )

    def _oeffne_zahnrad_menue(self) -> None:
        if not hasattr(self, "zahnrad_menu") or not hasattr(self, "btn_zahnrad"):
            return
        x = int(self.btn_zahnrad.winfo_rootx())
        y = int(self.btn_zahnrad.winfo_rooty()) - int(self.zahnrad_menu.winfo_reqheight()) - 2
        if y < 0:
            y = int(self.btn_zahnrad.winfo_rooty()) + int(self.btn_zahnrad.winfo_height()) + 2
        try:
            self.zahnrad_menu.tk_popup(x, y)
        finally:
            self.zahnrad_menu.grab_release()

    def akte_oeffnen(self, aktenzeichen: str) -> None:
        az = (aktenzeichen or "").strip()
        if not az:
            messagebox.showwarning(
                "Kein Aktenzeichen",
                "Für diesen Eintrag ist kein Aktenzeichen hinterlegt.",
                parent=self.root,
            )
            return

        basis_dirs: list[Path] = []
        for raw_dir in (
            Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None,
            Path(__file__).resolve().parent,
            Path(__file__).resolve().parent.parent,
            getattr(self.siu, "pfad_prog", None),
            getattr(self, "aktiv_basis_pfad", None),
            getattr(self.siu, "pfad_basis", None),
            getattr(self.siu, "pfad_netz", None),
            getattr(self.siu, "pfad_lokal", None),
        ):
            if not raw_dir:
                continue
            p = Path(raw_dir)
            if p not in basis_dirs:
                basis_dirs.append(p)

        exe: Path | None = None
        skript: Path | None = None

        if not getattr(sys, "frozen", False):
            for d in basis_dirs:
                try:
                    if not d.exists() or not d.is_dir():
                        continue
                    cand = d / "aktes.py"
                    if cand.exists() and cand.is_file():
                        skript = cand
                        break
                except OSError:
                    continue

        if skript is not None:
            cmd = [sys.executable, str(skript), f"-az{az}"]
            cwd = str(skript.parent)
        else:
            for d in basis_dirs:
                try:
                    if not d.exists() or not d.is_dir():
                        continue
                    for name in ("aktes.exe", "Akte.exe"):
                        cand = d / name
                        if cand.exists() and cand.is_file():
                            exe = cand
                            break
                    if exe is not None:
                        break
                except OSError:
                    continue

            if exe is None:
                geprueft = "\n".join(f"- {d}" for d in basis_dirs)
                messagebox.showerror(
                    "aktes.exe nicht gefunden",
                    f"Weder aktes.py noch aktes.exe wurde gefunden.\n\nGeprüfte Ordner:\n{geprueft}",
                    parent=self.root,
                )
                return
            cmd = [str(exe), f"-az{az}"]
            cwd = str(exe.parent)

        if hasattr(self, "lbl_status"):
            self.lbl_status.set(f"Starte: {' '.join(cmd)}")

        if platform.system() == "Windows":
            try:
                subprocess.Popen(cmd, cwd=cwd)
            except Exception as exc:
                messagebox.showerror(
                    "Fehler beim Starten",
                    f"Konnte aktes nicht starten:\n{' '.join(cmd)}\n\nFehler: {exc}",
                    parent=self.root,
                )
        else:
            messagebox.showinfo("Akte öffnen", f"Startbefehl:\n{' '.join(cmd)}", parent=self.root)
    
    def _oeffne_notiz_datei(self, item: WiedervorlageEintrag) -> None:
        pfad = Path(item.notiz_pfad or "")
        if not pfad.exists() or not pfad.is_file():
            messagebox.showwarning("Notiz nicht gefunden", f"Notizdatei nicht gefunden:\n{pfad}", parent=self.root)
            return
        if platform.system() == "Windows":
            try:
                os.startfile(str(pfad))  # type: ignore[attr-defined]
            except OSError as exc:
                messagebox.showerror("Fehler", f"Notiz konnte nicht geöffnet werden:\n{exc}", parent=self.root)
        else:
            messagebox.showinfo("Notiz", str(pfad), parent=self.root)

    def _hat_weitere_offene_frist_fuer_akte(self, aktenzeichen: str, ausschliessen_id: int) -> bool:
        az_norm = (aktenzeichen or "").strip().lower()
        if not az_norm:
            return True
        for it in self.db_items:
            if it.id == ausschliessen_id:
                continue
            if (it.aktenzeichen or "").strip().lower() == az_norm and not it.ist_erledigt:
                if (it.typ or "").strip().lower() in WV_FRIST_TYPEN:
                    return True
        return False

    def _pflichtfrist_sicherstellen_oder_abbrechen(self, item: WiedervorlageEintrag, aktion: str) -> bool:
        if item.ist_notiz_vermerk:
            return True
        if (item.typ or "").strip().lower() not in WV_FRIST_TYPEN:
            return True
        if self.repo.ist_akte_abgelegt(item.aktenzeichen):
            return True
        if self._hat_weitere_offene_frist_fuer_akte(item.aktenzeichen, ausschliessen_id=item.id):
            return True

        folge_anlegen = messagebox.askyesno(
            "Pflichtfrist der Akte fehlt",
            f"Die Akte '{item.aktenzeichen}' ist noch nicht abgelegt (AblageDat ist leer), "
            f"und dies ist die letzte offene Frist/Notfrist.\n\n"
            f"Ohne Folgefrist darf der Eintrag nicht {aktion} werden.\n"
            f"Möchten Sie jetzt direkt eine neue Frist/Notfrist für die Akte '{item.aktenzeichen}' anlegen?",
            icon=messagebox.WARNING,
            parent=self.root,
        )
        if not folge_anlegen:
            return False

        self.neu_dialog(
            preset_az=item.aktenzeichen,
            preset_text=f"Folgefrist zu: {item.text}".strip(),
            preset_typ="Notfrist" if (item.typ or "").strip().lower() == "notfrist" else "Vorfrist",
        )
        if self._hat_weitere_offene_frist_fuer_akte(item.aktenzeichen, ausschliessen_id=item.id):
            return True

        messagebox.showwarning(
            "Keine Folgefrist angelegt",
            f"Für die Akte '{item.aktenzeichen}' liegt weiterhin keine weitere offene Frist vor. "
            f"Der Eintrag wird nicht {aktion}.",
            parent=self.root,
        )
        return False

    def _zukunfts_wv_sicherstellen_oder_abbrechen(
        self,
        item: WiedervorlageEintrag,
        parent_win: tk.Widget | None = None,
    ) -> bool:
        parent = parent_win or self.root
        if item.ist_notiz_vermerk:
            return True
        if self.repo.ist_akte_abgelegt(item.aktenzeichen):
            return True
        if hat_zukuenftige_wv_fuer_akte(self.db_items, item.aktenzeichen, ausschliessen_id=item.id):
            return True

        anlegen = messagebox.askyesno(
            "Zukünftige Wiedervorlage erforderlich",
            f"Für die Akte '{item.aktenzeichen}' verbleibt nach der Erledigung keine offene "
            f"Wiedervorlage/Frist in der Zukunft.\n\n"
            f"Soll jetzt eine zukünftige Wiedervorlage in der Akte angelegt werden?",
            parent=parent,
        )
        if not anlegen:
            return False

        ziel_datum = standard_frist_datum_ein_monat()
        neu = WiedervorlageEintrag(
            id=0,
            aktenzeichen=item.aktenzeichen,
            datum=ziel_datum,
            datum_serial=datum_zu_wv_serial(ziel_datum),
            text=f"Folge-WV zu: {item.text}".strip(),
            typ="Wiedervorlage",
            sterne=max(1, int(item.sterne or 2)),
        )
        self._speichere_eintrag_sicher(neu, is_new=True)
        return hat_zukuenftige_wv_fuer_akte(self.db_items, item.aktenzeichen, ausschliessen_id=item.id)

    def _lade_letzten_filter(self) -> dict:
        if not self.letzter_filter_datei.exists():
            return {}
        try:
            raw_txt = self.letzter_filter_datei.read_text(encoding="utf-8")
            self._last_saved_filter_json = raw_txt
            data = json.loads(raw_txt)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {}

    def _speichere_letzten_filter(self, filter_dict: dict | None = None) -> None:
        if self.cli_akte:
            return
        try:
            payload = filter_dict if filter_dict is not None else self._aktueller_filter_dict()
            serialized = json.dumps(payload, ensure_ascii=False, indent=2)
            if serialized == self._last_saved_filter_json and self.letzter_filter_datei.exists():
                return
            self.letzter_filter_datei.parent.mkdir(parents=True, exist_ok=True)
            self.letzter_filter_datei.write_text(serialized, encoding="utf-8")
            self._last_saved_filter_json = serialized
        except Exception:
            pass

    def _standard_filter_vorlagen(self) -> dict[str, dict]:
        return {
            "Offene Fristen & WV": {
                "status": "OFFEN", "typ": "ALLE", "typen": [], "az": "", "text": "", "zeitraum": "ALLE", "min_sterne": "0"
            },
            "Notfristen (offen)": {
                "status": "OFFEN", "typ": "Notfrist", "typen": ["Notfrist"], "az": "", "text": "", "zeitraum": "ALLE", "min_sterne": "0"
            },
            "Heute & Überfällig": {
                "status": "OFFEN", "typ": "ALLE", "typen": [], "az": "", "text": "", "zeitraum": "UEBERFAELLIG_HEUTE", "min_sterne": "0"
            },
            "Erledigte Einträge": {
                "status": "ERLEDIGT", "typ": "ALLE", "typen": [], "az": "", "text": "", "zeitraum": "ALLE", "min_sterne": "0"
            },
        }

    def _lade_gespeicherte_filter(self) -> dict[str, dict]:
        vorlagen = self._standard_filter_vorlagen()
        if self.filter_datei.exists():
            try:
                loaded = json.loads(self.filter_datei.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for k, v in loaded.items():
                        if isinstance(v, dict):
                            vorlagen[str(k)] = dict(v)
            except Exception:
                pass
        return vorlagen

    def _speichere_gespeicherte_filter(self) -> None:
        try:
            self.filter_datei.parent.mkdir(parents=True, exist_ok=True)
            self.filter_datei.write_text(json.dumps(self.gespeicherte_filter, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            messagebox.showwarning("Filter speichern", f"Gespeicherte Filter konnten nicht gesichert werden:\n{exc}", parent=self.root)

    def _aktueller_filter_dict(
        self,
        typen_kombination: list[str] | None = None,
        zeitraum_override: str | None = None,
    ) -> dict:
        typen_list = [
            str(t).strip()
            for t in (typen_kombination if typen_kombination is not None else self.aktive_filter_typen)
            if str(t).strip()
        ]
        zr_raw = zeitraum_override if zeitraum_override is not None else self.var_flt_zeitraum.get()
        zr_key = self._normalisiere_zeitraum_key(zr_raw)
        typ_val = str(self.var_flt_typ.get())
        if len(typen_list) == 1:
            typ_val = typen_list[0]
        elif len(typen_list) > 1:
            typ_val = "ALLE"
        return {
            "status": str(self.var_flt_status.get()),
            "typ": typ_val,
            "typen": typen_list,
            "az": self.var_flt_az.get().strip(),
            "text": self.var_flt_text.get().strip(),
            "zeitraum": zr_key,
            "min_sterne": str(self.var_flt_sterne.get()),
        }

    def _filter_dict_anwenden_auf_ui(self, f: dict, apply_now: bool = True) -> None:
        self.var_flt_status.set(str(f.get("status", "OFFEN")))
        typen_raw = f.get("typen")
        typen_clean = [str(t).strip() for t in typen_raw if str(t).strip()] if isinstance(typen_raw, list) else []
        self.aktive_filter_typen = typen_clean
        if len(typen_clean) == 1:
            self.var_flt_typ.set(typen_clean[0])
        elif len(typen_clean) > 1:
            self.var_flt_typ.set("ALLE")
        else:
            self.var_flt_typ.set(str(f.get("typ", "ALLE")))
        self.var_flt_az.set(str(f.get("az", "")))
        self.var_flt_text.set(str(f.get("text", "")))
        zr_key = self._normalisiere_zeitraum_key(str(f.get("zeitraum", "ALLE")))
        self.var_flt_zeitraum.set(self.ZEITRAUM_LABELS.get(zr_key, "Alle"))
        self.var_flt_sterne.set(str(f.get("min_sterne", "0")))
        if apply_now:
            self._filter_anwenden()

    def _az_leeren_und_neu_laden(self) -> None:
        self.var_flt_az.set("")
        self._filter_anwenden()

    def filter_speichern_oder_bearbeiten_dialog(self) -> None:
        _dlg_filter_speichern(self)

    def _rubrum_im_hintergrund_nachladen(self, az_liste: list[str], on_complete=None) -> None:
        if self._rubrum_sync_laeuft or not az_liste:
            return
        self._rubrum_sync_laeuft = True

        def _worker(targets: list[str]) -> None:
            geaendert = False
            try:
                if hasattr(self.repo, "rubrum_fuer_akten_batch"):
                    batch_res = self.repo.rubrum_fuer_akten_batch(targets)
                    geaendert = bool(batch_res)
                elif hasattr(self.repo, "rubrum_fuer_akte"):
                    for az_item in dict.fromkeys(targets):
                        try:
                            self.repo.rubrum_fuer_akte(az_item)
                            geaendert = True
                        except Exception:
                            pass
            finally:
                def _done() -> None:
                    self._rubrum_sync_laeuft = False
                    if geaendert and self.root.winfo_exists():
                        self._filter_anwenden(fast_first_paint=True)
                        if callable(on_complete):
                            on_complete()

                if self.root.winfo_exists():
                    self.root.after(0, _done)

        threading.Thread(target=_worker, args=(az_liste,), daemon=True).start()

    def _filter_anwenden(self, _event=None, fast_first_paint: bool = False) -> None:
        if not hasattr(self, "tree"):
            return

        status_f = self.var_flt_status.get()
        typ_f = self.var_flt_typ.get()
        az_f = self.var_flt_az.get().strip().lower()
        text_f = self.var_flt_text.get().strip().lower()
        zr_f = self._normalisiere_zeitraum_key(self.var_flt_zeitraum.get())
        try:
            min_sterne = int(self.var_flt_sterne.get() or "0")
        except ValueError:
            min_sterne = 0

        if not self.cli_akte:
            self._speichere_letzten_filter(self._aktueller_filter_dict())

        now = datetime.now()
        heute_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        heute_ende = now.replace(hour=23, minute=59, second=59, microsecond=999999)
        woche_ende = heute_ende + timedelta(days=7)
        naechste_30_ende = heute_ende + timedelta(days=30)

        # Diese Woche: Montag 00:00:00 bis Sonntag 23:59:59
        diese_woche_start = heute_start - timedelta(days=heute_start.weekday())
        diese_woche_ende = (diese_woche_start + timedelta(days=6)).replace(
            hour=23, minute=59, second=59, microsecond=999999
        )
        # Nächste Woche: Montag bis Sonntag der Folgewoche
        naechste_woche_start = diese_woche_start + timedelta(days=7)
        naechste_woche_ende = (naechste_woche_start + timedelta(days=6)).replace(
            hour=23, minute=59, second=59, microsecond=999999
        )

        # Dieser Monat
        dieser_monat_start = heute_start.replace(day=1)
        dieser_monat_letzter_tag = calendar.monthrange(heute_start.year, heute_start.month)[1]
        dieser_monat_ende = heute_start.replace(
            day=dieser_monat_letzter_tag, hour=23, minute=59, second=59, microsecond=999999
        )

        # Nächster Monat
        if heute_start.month == 12:
            nm_jahr, nm_monat = heute_start.year + 1, 1
        else:
            nm_jahr, nm_monat = heute_start.year, heute_start.month + 1
        naechster_monat_start = datetime(nm_jahr, nm_monat, 1, 0, 0, 0)
        nm_letzter_tag = calendar.monthrange(nm_jahr, nm_monat)[1]
        naechster_monat_ende = datetime(nm_jahr, nm_monat, nm_letzter_tag, 23, 59, 59, 999999)

        # Dieses Jahr: bis inkl. 31.12. des laufenden Jahres
        dieses_jahr_ende = datetime(heute_start.year, 12, 31, 23, 59, 59, 999999)

        if _event is not None and typ_f and typ_f != "ALLE":
            self.aktive_filter_typen = [typ_f]
        elif _event is not None and typ_f == "ALLE":
            self.aktive_filter_typen = []
        erlaubte_typen = {t.strip().lower() for t in self.aktive_filter_typen if t.strip()}
        typ_f_low = typ_f.lower() if (typ_f and typ_f != "ALLE") else ""

        treffer: list[WiedervorlageEintrag] = []
        for it in self.all_items:
            ist_md = it.ist_notiz_vermerk
            ist_erl = it.ist_erledigt
            if not ist_md:
                if status_f == "OFFEN" and ist_erl:
                    continue
                if status_f == "ERLEDIGT" and not ist_erl:
                    continue
            elif status_f == "ERLEDIGT":
                continue

            it_typ_low = (it.typ or "").strip().lower()
            if erlaubte_typen:
                if it_typ_low not in erlaubte_typen:
                    continue
            elif typ_f_low:
                if it_typ_low != typ_f_low:
                    continue

            if az_f and az_f not in (it.aktenzeichen or "").lower():
                continue

            if text_f:
                hay = f"{it.text or ''} {it.erledigungsvermerk or ''}".lower()
                if text_f not in hay:
                    continue

            sterne_int = int(it.sterne or 0)
            if not ist_md and min_sterne > 0 and sterne_int < min_sterne:
                continue

            if zr_f != "ALLE":
                dt = it.datum
                if zr_f == "UEBERFAELLIG":
                    if dt is None or dt >= now:
                        continue
                elif zr_f == "HEUTE":
                    if dt is None or not (heute_start <= dt <= heute_ende):
                        continue
                elif zr_f == "UEBERFAELLIG_HEUTE":
                    if dt is None or dt > heute_ende:
                        continue
                elif zr_f == "NAECHSTE_7_TAGE":
                    if dt is None or not (heute_start <= dt <= woche_ende):
                        continue
                elif zr_f == "DIESE_WOCHE":
                    if dt is None or not (diese_woche_start <= dt <= diese_woche_ende):
                        continue
                elif zr_f == "NAECHSTE_WOCHE":
                    if dt is None or not (naechste_woche_start <= dt <= naechste_woche_ende):
                        continue
                elif zr_f == "NAECHSTE_30_TAGE":
                    if dt is None or not (heute_start <= dt <= naechste_30_ende):
                        continue
                elif zr_f == "DIESER_MONAT":
                    if dt is None or not (dieser_monat_start <= dt <= dieser_monat_ende):
                        continue
                elif zr_f == "NAECHSTER_MONAT":
                    if dt is None or not (naechster_monat_start <= dt <= naechster_monat_ende):
                        continue
                elif zr_f == "DIESES_JAHR":
                    if dt is None or dt > dieses_jahr_ende:
                        continue

            treffer.append(it)

        sort_col = self.sort_col
        sort_desc = self.sort_desc
        if sort_col == "az":
            treffer.sort(key=lambda x: ((x.aktenzeichen or "").strip().lower(), x.id), reverse=sort_desc)
        elif sort_col == "typ":
            rank_map = self.TYP_SORT_RANK
            treffer.sort(
                key=lambda x: (rank_map.get((x.typ or "").strip().lower(), 99), (x.typ or "").strip().lower(), x.id),
                reverse=sort_desc,
            )
        elif sort_col == "sterne":
            treffer.sort(key=lambda x: (int(x.sterne or 0), x.id), reverse=sort_desc)
        else:
            if sort_desc:
                treffer.sort(
                    key=lambda x: (
                        x.datum is None,
                        -(x.datum.timestamp()) if x.datum is not None else 0.0,
                        x.id,
                    )
                )
            else:
                treffer.sort(key=lambda x: (x.datum is None, x.datum or datetime.max, x.id))

        self.filtered_items = treffer
        existing_children = self.tree.get_children()
        if existing_children:
            self.tree.delete(*existing_children)

        fehlend_az: list[str] = []
        gesehen_fehlend: set[str] = set()
        rubrum_cache = getattr(self.repo, "_rubrum_cache", None)
        cache_is_dict = isinstance(rubrum_cache, dict)
        typ_tag_map = self.TYP_TAG_MAP
        typ_sym_fn = self._typ_als_symbol
        offen_cnt = 0
        notiz_cnt = 0

        for it in self.filtered_items:
            ist_md = it.ist_notiz_vermerk
            if ist_md:
                notiz_cnt += 1
            if not it.ist_erledigt:
                offen_cnt += 1

            dt = it.datum
            d_txt = dt.strftime("%d.%m.%y") if dt else ""
            erl_dt = it.erledigt
            e_txt = erl_dt.strftime("%d.%m.%y") if erl_dt else ""
            sterne_int = int(it.sterne or 0)
            sterne_txt = "📝" if ist_md else ("★" * sterne_int + "☆" * max(0, 5 - sterne_int))
            typ_sym = "📝" if ist_md else typ_sym_fn(it.typ)

            az_clean = (it.aktenzeichen or "").strip()
            rubrum_txt = ""
            if az_clean and cache_is_dict:
                az_low = az_clean.lower()
                cached_r = rubrum_cache.get(az_low)
                if cached_r is not None:
                    rubrum_txt = cached_r[0]
                elif az_low not in gesehen_fehlend:
                    gesehen_fehlend.add(az_low)
                    fehlend_az.append(az_clean)

            if ist_md:
                row_tags: tuple[str, ...] = ("notiz_wv",)
            else:
                t_tag = typ_tag_map.get((it.typ or "").strip().lower())
                row_tags = (t_tag,) if t_tag else ()

            id_anzeige = "MD" if ist_md else it.id
            self.tree.insert(
                "",
                tk.END,
                iid=str(it.id),
                tags=row_tags,
                values=(
                    id_anzeige,
                    it.aktenzeichen,
                    rubrum_txt,
                    typ_sym,
                    d_txt,
                    it.text,
                    sterne_txt,
                    e_txt,
                    it.erledigungsvermerk,
                ),
            )

        if fehlend_az and not self.ist_offline_aktiv:
            self._rubrum_im_hintergrund_nachladen(fehlend_az)

        if hasattr(self, "lbl_treffer"):
            zeitraum_hinweis = "alle Erledigten" if self.aeltere_erledigte_geladen else "Erledigte ≤12M"
            self.lbl_treffer.set(
                f"Treffer: {len(self.filtered_items)} (Offen: {offen_cnt}, Notiz-WV: {notiz_cnt}) "
                f"| Geladen: {len(self.all_items)} [{zeitraum_hinweis}]"
            )

    def _ausgewaehlten_eintrag(self) -> WiedervorlageEintrag | None:
        sel = self.tree.selection() if hasattr(self, "tree") else ()
        if not sel:
            return None
        try:
            wid = int(sel[0])
        except ValueError:
            return None
        for it in self.all_items:
            if it.id == wid:
                return it
        return None

    def oeffne_markdown_editor(self, item: WiedervorlageEintrag) -> None:
        _dlg_markdown_editor(self, item)

    def _on_tree_click(self, event: tk.Event) -> None:
        row_iid = self.tree.identify_row(event.y)
        if not row_iid:
            return
        self.tree.selection_set(row_iid)
        self.tree.focus(row_iid)
        it = self._ausgewaehlten_eintrag()
        if it is not None and it.ist_notiz_vermerk and it.notiz_pfad:
            self.oeffne_markdown_editor(it)

    def _on_tree_double_click(self, _event=None) -> None:
        it = self._ausgewaehlten_eintrag()
        if it is None:
            return
        if it.ist_notiz_vermerk and it.notiz_pfad:
            self.oeffne_markdown_editor(it)
            return
        if it.aktenzeichen:
            self.akte_oeffnen(it.aktenzeichen)

    def _persist_im_hintergrund(self, item: WiedervorlageEintrag, is_new: bool, select_id: int | None = None) -> None:
        if hasattr(self, "lbl_status"):
            self.lbl_status.set("Speichere in PostgreSQL...")

        def _worker() -> None:
            try:
                status = pruefe_netz_und_postgres_status(
                    self.siu,
                    pg_host=self.db_cfg.pg_host,
                    pg_port=self.db_cfg.pg_port,
                    timeout_sek=1.0,
                )
                pg_online = bool(status.get("pg_online"))
                notiz_eintraege = self._lade_notiz_wv_eintraege()

                if not pg_online:
                    saved = self._wv_speichere_in_cache(item, is_new=is_new)
                    frische_db = self._wv_lade_aus_cache()
                else:
                    saved = self.repo.speichere(item, is_new=is_new)
                    frische_db = self._lade_db_eintraege_mit_zeitraum(include_archiv=self.aeltere_erledigte_geladen)
                    if not self.aeltere_erledigte_geladen:
                        self.start_cache.speichern(frische_db)

                def _done() -> None:
                    self.systemstatus = status
                    self.db_items = frische_db
                    self.notiz_items = notiz_eintraege
                    self.all_items = self._vereine_db_und_notiz_eintraege(frische_db, notiz_eintraege)
                    self._aktualisiere_statusleiste()
                    self._filter_anwenden(fast_first_paint=True)
                    target_sid = str(select_id or saved.id)
                    if hasattr(self, "tree") and self.tree.exists(target_sid):
                        self.tree.selection_set(target_sid)
                        self.tree.focus(target_sid)
                        self.tree.see(target_sid)

                if self.root.winfo_exists():
                    self.root.after(0, _done)
            except Exception as exc:
                def _err() -> None:
                    self._aktualisiere_statusleiste()
                    messagebox.showerror("Speicherfehler", f"Eintrag konnte nicht gespeichert werden:\n{exc}", parent=self.root)

                if self.root.winfo_exists():
                    self.root.after(0, _err)

        threading.Thread(target=_worker, daemon=True).start()

    def _speichere_eintrag_sicher(self, item: WiedervorlageEintrag, is_new: bool) -> WiedervorlageEintrag:
        vorlaeufig = WiedervorlageEintrag.from_dict(item.to_dict())
        if vorlaeufig.id <= 0:
            if not self.ist_offline_aktiv:
                vorlaeufig.id = self.repo.naechste_wv_id_holen_und_erhoehen()
            else:
                vorlaeufig.id = min([x.id for x in self.db_items if x.id < 0] or [0]) - 1
        if not vorlaeufig.sync_uuid:
            vorlaeufig.sync_uuid = f"wv-{vorlaeufig.id}"

        ersetzt = False
        for idx, existing in enumerate(self.db_items):
            if existing.id == vorlaeufig.id:
                self.db_items[idx] = vorlaeufig
                ersetzt = True
                break
        if not ersetzt:
            self.db_items.append(vorlaeufig)

        self.all_items = self._vereine_db_und_notiz_eintraege(self.db_items, self.notiz_items)
        if self.db_items and not self.aeltere_erledigte_geladen:
            self.start_cache.speichern(self.db_items)
        self._filter_anwenden(fast_first_paint=True)
        if hasattr(self, "tree") and self.tree.exists(str(vorlaeufig.id)):
            self.tree.selection_set(str(vorlaeufig.id))
            self.tree.see(str(vorlaeufig.id))

        self._persist_im_hintergrund(vorlaeufig, is_new=is_new, select_id=vorlaeufig.id)
        return vorlaeufig

    def neu_dialog(self, preset_az: str = "", preset_text: str = "", preset_typ: str = "Wiedervorlage") -> None:
        start_datum = standard_frist_datum_ein_monat()
        self._eintrag_bearbeiten_dialog(
            WiedervorlageEintrag(
                id=0,
                aktenzeichen=preset_az or self.cli_akte or "",
                datum=start_datum,
                datum_serial=datum_zu_wv_serial(start_datum),
                text=preset_text,
                typ=preset_typ if preset_typ in WV_TYPEN else "Wiedervorlage",
                sterne=3,
            ),
            is_new=True,
        )

    def neu_und_erledigen_dialog(self) -> None:
        ziel_item = self._ausgewaehlten_eintrag()
        if not ziel_item:
            messagebox.showinfo(
                "Hinweis",
                "Bitte wählen Sie zuerst die Wiedervorlage aus, die nach der Neuanlage erledigt werden soll.",
                parent=self.root,
            )
            return
        if ziel_item.ist_notiz_vermerk:
            messagebox.showinfo(
                "Hinweis",
                "Markdown-Notiz-Wiedervorlagen können nicht direkt als DB-Eintrag erledigt werden.",
                parent=self.root,
            )
            return

        start_datum = standard_frist_datum_ein_monat()
        draft = WiedervorlageEintrag(
            id=0,
            aktenzeichen=ziel_item.aktenzeichen or self.cli_akte or "",
            datum=start_datum,
            datum_serial=datum_zu_wv_serial(start_datum),
            text="",
            typ="Wiedervorlage",
            sterne=max(1, int(ziel_item.sterne or 3)),
        )

        def _nach_neuanlage(_neu_gespeichert: WiedervorlageEintrag) -> None:
            now = datetime.now()
            updated = WiedervorlageEintrag.from_dict(ziel_item.to_dict())
            updated.erledigt = now
            updated.erledigt_serial = datum_zu_wv_serial(now)
            self._speichere_eintrag_sicher(updated, is_new=False)
            self.stats_store.registriere_erledigung(updated, zeitpunkt=now)

        self._eintrag_bearbeiten_dialog(draft, is_new=True, on_saved=_nach_neuanlage)

    def bearbeiten_dialog(self) -> None:
        it = self._ausgewaehlten_eintrag()
        if not it:
            messagebox.showinfo("Hinweis", "Bitte wählen Sie zuerst einen Eintrag aus.", parent=self.root)
            return
        if it.ist_notiz_vermerk:
            self._oeffne_notiz_datei(it)
            return
        self._eintrag_bearbeiten_dialog(WiedervorlageEintrag.from_dict(it.to_dict()), is_new=False)

    def _eintrag_bearbeiten_dialog(
        self,
        draft: WiedervorlageEintrag,
        is_new: bool,
        on_saved=None,
    ) -> None:
        _dlg_eintrag_bearbeiten(self, draft, is_new, on_saved=on_saved)

    def erledigen_mit_vermerk_dialog(self) -> None:
        it = self._ausgewaehlten_eintrag()
        if not it:
            messagebox.showinfo("Hinweis", "Bitte wählen Sie zuerst einen Eintrag aus.", parent=self.root)
            return
        if it.ist_notiz_vermerk:
            self._oeffne_notiz_datei(it)
            return
        if not self._pflichtfrist_sicherstellen_oder_abbrechen(it, "erledigen"):
            return
        now = datetime.now()
        updated = WiedervorlageEintrag.from_dict(it.to_dict())
        updated.erledigt = now
        updated.erledigt_serial = datum_zu_wv_serial(now)
        self._speichere_eintrag_sicher(updated, is_new=False)
        self.stats_store.registriere_erledigung(updated, zeitpunkt=now)

    def oeffne_stats_dialog(self) -> None:
        _ui_oeffne_stats(self)

    def _kopiere_logicc_prompt(self, text: str, _parent: tk.Widget | None = None) -> None:
        _ui_kopiere_logicc_prompt(self, text)

    def _speichere_erledigung_state_jetzt(self) -> None:
        fn = getattr(self, "_erledigung_save_state_fn", None)
        if callable(fn):
            fn()

    def oeffne_erledigung_dialog(self) -> None:
        _ui_oeffne_erledigung(self)

    def loeschen_eintrag(self) -> None:
        it = self._ausgewaehlten_eintrag()
        if not it:
            return
        if it.ist_notiz_vermerk:
            self._oeffne_notiz_datei(it)
            return
        if not self._pflichtfrist_sicherstellen_oder_abbrechen(it, "löschen"):
            return
        if not messagebox.askyesno("Löschen bestätigen", f"Eintrag #{it.id} ({it.aktenzeichen}) löschen?", parent=self.root):
            return
        wid = int(it.id)
        self.db_items = [x for x in self.db_items if x.id != wid]
        self.all_items = self._vereine_db_und_notiz_eintraege(self.db_items, self.notiz_items)
        if not self.aeltere_erledigte_geladen:
            self.start_cache.speichern(self.db_items)
        self._filter_anwenden(fast_first_paint=True)
        threading.Thread(target=lambda: (self.repo.loesche(wid), self._daten_neu_laden_async()), daemon=True).start()

    def _on_tree_right_click(self, event: tk.Event) -> None:
        row_iid = self.tree.identify_row(event.y)
        if not row_iid:
            return
        self.tree.selection_set(row_iid)
        self.tree.focus(row_iid)
        item = self._ausgewaehlten_eintrag()
        if item is None:
            return
        menu = tk.Menu(self.root, tearoff=0, font=self._font_tuple(0, "normal"))
        if item.ist_notiz_vermerk:
            menu.add_command(label="Notiz-Editor öffnen", command=lambda it=item: self.oeffne_markdown_editor(it))
            if item.aktenzeichen:
                menu.add_command(label="Akte öffnen", command=lambda it=item: self.akte_oeffnen(it.aktenzeichen))
        else:
            menu.add_command(label="Bearbeiten", command=lambda it=item: self._eintrag_bearbeiten_dialog(WiedervorlageEintrag.from_dict(it.to_dict()), False))
            menu.add_command(label="Erledigen", command=self.erledigen_mit_vermerk_dialog)
            menu.add_command(label="Neu + Erl.", command=self.neu_und_erledigen_dialog)
            menu.add_command(label="In Erledigung öffnen", command=self.oeffne_erledigung_dialog)
            menu.add_command(label="Stats", command=self.oeffne_stats_dialog)
            menu.add_command(label="Akte öffnen", command=lambda it=item: self.akte_oeffnen(it.aktenzeichen))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _aktualisiere_statusleiste(self) -> None:
        pg_online = bool(self.systemstatus.get("pg_online"))
        ampel_farbe = str(self.systemstatus.get("ampel_farbe") or "#dc2626")
        ampel_txt = str(self.systemstatus.get("ampel_text") or "PG offline | Netz offline")
        if self.lbl_ampel_symbol is not None and self.lbl_ampel_symbol.winfo_exists():
            self.lbl_ampel_symbol.configure(fg=ampel_farbe)
        modus_str = str(self.systemstatus.get("modus") or "network")
        titel_tag = f"Offline-PG: {self.fristen_cfg.pg_dbname}" if modus_str == "offline" else (f"PG: {self.fristen_cfg.pg_dbname}" if pg_online else "PG-AUS")
        title = f"SokoIur Fristen & Wiedervorlagen V{self.version} [{titel_tag}]"
        if not getattr(sys, "frozen", False):
            title += " PYTHON"
        self.root.title(title)
        if hasattr(self, "lbl_status"):
            self.lbl_status.set(f"{ampel_txt}  |  PG + Notizen (wv:DDMMYY)  |  Netz: {self.aktiv_basis_pfad}")

    def _fenster_aufbauen(self) -> None:
        if self.win_x is not None and self.win_y is not None:
            self.root.geometry(f"{self.win_w}x{self.win_h}+{self.win_x}+{self.win_y}")
        else:
            self.root.geometry(f"{self.win_w}x{self.win_h}")

        ico = self._finde_fristen_icon()
        if platform.system() == "Windows" and ico and ico.exists():
            try:
                self.root.iconbitmap(default=str(ico))
            except tk.TclError:
                pass

        self._font_anwenden()

        top = ttk.Frame(self.root, padding=(10, 6, 10, 4))
        top.pack(fill=tk.X)
        self.lbl_treffer = tk.StringVar(value="Treffer: 0")
        self.lbl_treffer_widget = ttk.Label(top, textvariable=self.lbl_treffer, font=self._font_tuple(0, "bold"))
        self.lbl_treffer_widget.pack(side=tk.LEFT)
        ttk.Label(top, text=f"Fristen V {self.version_text}", foreground="#475569").pack(side=tk.RIGHT)

        flt = ttk.LabelFrame(self.root, text="Filter & gespeicherte Suchfilter", padding=8)
        flt.pack(fill=tk.X, padx=10, pady=(0, 6))

        r1 = ttk.Frame(flt)
        r1.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(r1, text="Gespeicherter Filter:").pack(side=tk.LEFT)
        self.var_gespeicherter_filter = tk.StringVar(value="Offene Fristen & WV")
        self.cb_gespeicherte_filter = ttk.Combobox(
            r1, textvariable=self.var_gespeicherter_filter, values=sorted(self.gespeicherte_filter.keys()), state="readonly", width=26
        )
        self.cb_gespeicherte_filter.pack(side=tk.LEFT, padx=(4, 6))
        self.cb_gespeicherte_filter.bind("<<ComboboxSelected>>", lambda _e: self._filter_dict_anwenden_auf_ui(self.gespeicherte_filter.get(self.var_gespeicherter_filter.get(), {})))
        ttk.Button(r1, text="Filter speichern…", command=self.filter_speichern_oder_bearbeiten_dialog).pack(side=tk.LEFT, padx=2)
        self.btn_aeltere_erledigte = ttk.Button(
            r1,
            text="Erledigte > 12M",
            command=self.aeltere_erledigte_laden,
        )
        self.btn_aeltere_erledigte.pack(side=tk.LEFT, padx=(8, 2))
        HoverTooltip(
            self.btn_aeltere_erledigte,
            "Standardmäßig werden nur erledigte Einträge der letzten 12 Monate geladen. "
            "Hiermit können ältere erledigte Einträge bei Bedarf nachgeladen werden.",
        )
        self.btn_stats = ttk.Button(r1, text="Stats", command=self.oeffne_stats_dialog)
        self.btn_stats.pack(side=tk.LEFT, padx=(4, 2))
        self.btn_erledigung = ttk.Button(r1, text="Erledigung", command=self.oeffne_erledigung_dialog)
        self.btn_erledigung.pack(side=tk.LEFT, padx=(4, 2))

        r2 = tk.Frame(flt)
        r2.pack(fill=tk.X)
        self.var_flt_status = tk.StringVar(value="OFFEN")
        self.var_flt_typ = tk.StringVar(value="ALLE")
        self.var_flt_az = tk.StringVar(value=self.cli_akte)
        self.var_flt_text = tk.StringVar(value="")
        self.var_flt_zeitraum = tk.StringVar(value=self.ZEITRAUM_LABELS["ALLE"])
        self.var_flt_sterne = tk.StringVar(value="0")

        btn_az_clear = ttk.Button(r2, text="🗑", width=3, command=self._az_leeren_und_neu_laden)
        HoverTooltip(btn_az_clear, "Löscht das Aktenzeichen und lädt die Liste neu")

        zeitraum_labels = [lbl for _key, lbl in self.ZEITRAUM_OPTIONEN]

        r2_widgets: list[tk.Widget] = [
            ttk.Label(r2, text="Status:"),
            ttk.Combobox(r2, textvariable=self.var_flt_status, values=["OFFEN", "ERLEDIGT", "ALLE"], state="readonly", width=10),
            ttk.Label(r2, text="Typ:"),
            ttk.Combobox(r2, textvariable=self.var_flt_typ, values=["ALLE"] + list(WV_TYPEN), state="readonly", width=14),
            ttk.Label(r2, text="AZ:"),
            ttk.Entry(r2, textvariable=self.var_flt_az, width=12),
            btn_az_clear,
            ttk.Label(r2, text="Text:"),
            ttk.Entry(r2, textvariable=self.var_flt_text, width=16),
            ttk.Label(r2, text="Zeitraum:"),
            ttk.Combobox(r2, textvariable=self.var_flt_zeitraum, values=zeitraum_labels, state="readonly", width=22),
            ttk.Label(r2, text="Min. Sterne:"),
            ttk.Combobox(r2, textvariable=self.var_flt_sterne, values=["0", "1", "2", "3", "4", "5"], state="readonly", width=4),
            ttk.Button(r2, text="Filtern", command=self._filter_anwenden),
        ]
        layout_zeile_umbrechend(r2, r2_widgets)

        status_bar = tk.Frame(self.root, bg="#e2e8f0", padx=10, pady=4)
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)
        self.lbl_ampel_symbol = tk.Label(
            status_bar, text="●", bg="#e2e8f0", fg=str(self.systemstatus.get("ampel_farbe") or "#dc2626"), font=("Segoe UI", 12, "bold"), cursor="hand2"
        )
        self.lbl_ampel_symbol.pack(side=tk.LEFT, padx=(0, 6))
        self.lbl_ampel_symbol.bind("<Button-1>", lambda _e: self.status_neu_pruefen())
        self.lbl_status = tk.StringVar(value="Bereit")
        tk.Label(status_bar, textvariable=self.lbl_status, anchor="w", bg="#e2e8f0", fg="#334155", font=(self.font_family, max(8, self.font_size))).pack(side=tk.LEFT)
        self._aktualisiere_statusleiste()

        bar_outer = ttk.Frame(self.root, padding=(10, 6))
        bar_outer.pack(fill=tk.X, side=tk.BOTTOM)
        bar_wrap = tk.Frame(bar_outer)
        bar_wrap.pack(fill=tk.X)

        self.zahnrad_menu = tk.Menu(self.root, tearoff=0, font=self._font_tuple(0, "normal"))
        self.zahnrad_menu.add_command(label="Schrift", command=self.darstellung_einstellungen_dialog)

        self.btn_neu = tk.Button(bar_wrap, text="Neu", bg="#f2c900", fg="black", font=self._font_tuple(0, "normal"), padx=10, pady=2, command=self.neu_dialog)
        btn_bearbeiten = ttk.Button(bar_wrap, text="Bearbeiten", command=self.bearbeiten_dialog)
        self.btn_erledigen = tk.Button(
            bar_wrap,
            text="Erledigen",
            bg="#bbf7d0",
            fg="#0f172a",
            relief=tk.RAISED,
            cursor="hand2",
            font=self._font_tuple(0, "normal"),
            padx=10,
            pady=2,
            command=self.erledigen_mit_vermerk_dialog,
        )
        self.btn_neu_erl = ttk.Button(bar_wrap, text="Neu + Erl.", command=self.neu_und_erledigen_dialog)
        self.btn_loeschen = tk.Button(bar_wrap, text="Löschen", bg="#d93829", fg="white", font=self._font_tuple(0, "normal"), padx=8, pady=2, command=self.loeschen_eintrag)
        btn_akte_oeffnen = ttk.Button(
            bar_wrap,
            text="Akte öffnen",
            command=lambda: self.akte_oeffnen(self._ausgewaehlten_eintrag().aktenzeichen if self._ausgewaehlten_eintrag() else self.cli_akte),
        )
        btn_neu_laden = ttk.Button(bar_wrap, text="Neu laden", command=self._daten_neu_laden_async)
        self.btn_zahnrad = ttk.Button(bar_wrap, text="⚙", width=3, command=self._oeffne_zahnrad_menue)
        btn_chg = ttk.Button(bar_wrap, text="≡", width=3, command=self.changelog_oeffnen)
        btn_hilfe = ttk.Button(bar_wrap, text="?", width=3, command=self.hilfe_oeffnen)
        btn_schliessen = ttk.Button(bar_wrap, text="Schließen", command=self._beenden)

        layout_zeile_umbrechend(
            bar_wrap,
            [
                self.btn_neu,
                btn_bearbeiten,
                self.btn_erledigen,
                self.btn_neu_erl,
                self.btn_loeschen,
                btn_akte_oeffnen,
                btn_neu_laden,
                self.btn_zahnrad,
                btn_chg,
                btn_hilfe,
                btn_schliessen,
            ],
            pad_x=3,
            pad_y=2,
        )

        tbl_frame = ttk.Frame(self.root, padding=(10, 0, 10, 0))
        tbl_frame.pack(fill=tk.BOTH, expand=True)
        tbl_frame.columnconfigure(0, weight=1)
        tbl_frame.rowconfigure(0, weight=1)

        cols = ("id", "az", "rubrum", "typ", "datum", "text", "sterne", "erledigt", "vermerk")
        self.tree = ttk.Treeview(tbl_frame, columns=cols, show="headings", selectmode="browse")
        headings = {
            "id": ("ID", 45, "e"),
            "az": ("AZ", 80, "w"),
            "rubrum": ("Rubrum", 210, "w"),
            "typ": ("Typ", 45, "c"),
            "datum": ("Datum", 95, "w"),
            "text": ("Text", 300, "w"),
            "sterne": ("Priorität", 90, "c"),
            "erledigt": ("Erledigt", 95, "w"),
            "vermerk": ("ErlV", 120, "w"),
        }
        self.tree.tag_configure("notiz_wv", background="#e0f2fe", foreground="#0f172a")
        self.tree.tag_configure("typ_notfrist", background="#ffd6d6", foreground="#1e293b")
        self.tree.tag_configure("typ_vorfrist", background="#fceae0", foreground="#1e293b")
        self.tree.tag_configure("typ_zahlung", background="#f3fee8", foreground="#1e293b")
        self.tree.tag_configure("typ_abrechnen", background="#cefad4", foreground="#1e293b")
        self.tree.tag_configure("typ_posteingang", background="#f1fff5", foreground="#1e293b")

        for c_key, (h_txt, w_px, anchor) in headings.items():
            self.tree.heading(c_key, text=h_txt)
            self.tree.column(c_key, width=w_px, anchor=anchor)
        self._update_headings()

        ysb = ttk.Scrollbar(tbl_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=ysb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<ButtonRelease-1>", self._on_tree_click)
        self.tree.bind("<Double-Button-1>", self._on_tree_double_click)
        self.tree.bind("<Button-3>", self._on_tree_right_click)

        self.root.bind("<F1>", self.hilfe_oeffnen)
        self.root.bind("<Configure>", self._schedule_geometrie_speichern)
        self.root.protocol("WM_DELETE_WINDOW", self._beenden)
        self.root.bind("<Destroy>", self._on_destroy)

    def _on_destroy(self, event) -> None:
        if event.widget is self.root:
            self.speichere_fenster_geometrie()

    def _beenden(self) -> None:
        self._speichere_erledigung_state_jetzt()
        if self._erledigung_win is not None and self._erledigung_win.winfo_exists():
            try:
                self._erledigung_win.destroy()
            except Exception:
                pass
        if self._geom_save_after_id is not None:
            try:
                self.root.after_cancel(self._geom_save_after_id)
                self._geom_save_after_id = None
            except Exception:
                pass
        self.speichere_fenster_geometrie()
        self.root.destroy()


def main() -> None:
    cli_akte = ""
    for i, arg in enumerate(sys.argv[1:]):
        if arg.lower() in ("--akte", "-akte", "/akte") and i + 2 < len(sys.argv):
            cli_akte = sys.argv[i + 2].strip()
            break
        if arg.lower().startswith(("--akte=", "-akte=", "/akte=")):
            cli_akte = arg.split("=", 1)[1].strip()
            break

    root = tk.Tk()
    _app = SokoIurFristenApp(root, cli_akte=cli_akte, version=APP_VERSION, stand_datum=APP_DATE)
    root.mainloop()


if __name__ == "__main__":
    main()