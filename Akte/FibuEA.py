# -*- coding: utf-8 -*-
r"""
SokoIur FibuEA - Reine Einnahmen-/Ausgaben-Auswertung (ausschliesslich PostgreSQL + SQLite-Cache).
Nutzt den gemeinsamen Kern (si_core), uebernimmt die Version von aktes, verwendet FibuEA.ico,
steuert den Verbindungsstatus ausschliesslich ueber systemstatus.json (4-Farben-Ampel) und
speichert lokale Konfigurationen unter [FibuEAs] in lokal.siu.
"""
from __future__ import annotations

import calendar
import os
import platform
import shutil
import subprocess
import sys
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import messagebox, ttk

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
if str(_SI_CORE_DIR) in sys.path:
    sys.path.remove(str(_SI_CORE_DIR))
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from si_core import (
    DbConfig,
    FibuBuchung,
    FibuRepository,
    FibuSummen,
    SiuManager,
    datum_zu_cx_serial,
    detect_and_decode,
    format_de_betrag,
    formatiere_summen_zeile,
    get_bundled_resource,
    get_ini_ci,
    get_int_flexible,
    get_special_folder_26,
    ermittle_ampel_und_db_status,
    lade_db_config_aus_siu,
    resolve_active_pg_config,
    lese_akte_version,
    parse_datum_flexibel,
    pruefe_netz_und_postgres_status,
    read_ini_safe,
    werte_buchungen_aus,
    write_ini_cp1252,
    write_text_cp1252,
)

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


def _encode_rtf_cp1252(text: str) -> str:
    r"""Maskiert Umlaute/Sonderzeichen fuer RTF-Dokumente (cp1252)."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch in ("\\", "{", "}"):
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\par ")
        elif 32 <= code <= 126:
            out.append(ch)
        else:
            try:
                b = ch.encode("cp1252")[0]
                out.append(f"\\'{b:02x}")
            except UnicodeEncodeError:
                out.append(f"\\u{code}?")
    return "".join(out)


def _vorjahres_zeitraum(von: date, bis: date, heute: date | None = None) -> tuple[date, date]:
    vj_jahr_von = von.year - 1
    tag_von = 28 if (von.month == 2 and von.day == 29 and not calendar.isleap(vj_jahr_von)) else von.day
    vj_von = date(vj_jahr_von, von.month, tag_von)

    eff_bis = bis
    if heute is not None and bis.year == heute.year and bis > heute:
        eff_bis = heute

    vj_jahr_bis = eff_bis.year - 1
    max_tag_bis = calendar.monthrange(vj_jahr_bis, eff_bis.month)[1]
    tag_bis = min(eff_bis.day, max_tag_bis)
    vj_bis = date(vj_jahr_bis, eff_bis.month, tag_bis)
    return vj_von, vj_bis


class SokoIurFibuEAApp:
    SEKTION_LOKAL = "FibuEAs"
    HELP_REL_PATH = "html/SokoIur_Akte_Hilfe.html"
    HELP_FILENAME = "SokoIur_Akte_Hilfe.html"
    CHANGELOG_REL_PATH = "html/changelog.html"
    CHANGELOG_FILENAME = "changelog.html"

    DEFAULT_FONT_FAMILY = "Segoe UI"
    DEFAULT_FONT_SIZE = 9

    # Spalten ohne 'datzahl'; sortierbar per Kopf-Klick: datum, konto, fkonto, umsatz, ust_satz
    COLUMNS: list[tuple[str, str, int, str]] = [
        ("datum", "Datum", 78, "center"),
        ("konto", "Konto", 62, "e"),
        ("fkonto", "FKto", 62, "e"),
        ("az", "Az", 74, "center"),
        ("text", "Text", 320, "w"),
        ("umsatz", "Umsatz", 96, "e"),
        ("einnahmen", "Einnahmen", 96, "e"),
        ("ausgaben", "Ausgaben", 96, "e"),
        ("ust_ein", "Ust. Einn.", 88, "e"),
        ("ust_aus", "Ust. Ausg.", 88, "e"),
        ("ust_satz", "USt %", 58, "e"),
    ]

    SORTIERBARE_SPALTEN: set[str] = {"datum", "konto", "fkonto", "umsatz", "ust_satz"}

    def __init__(self, root: tk.Tk, version: str = APP_VERSION, stand_datum: str = APP_DATE):
        self.root = root
        ver_akt, stand_akt = _ermittle_aktes_version()
        self.version = (version or ver_akt).lstrip("Vv")
        self.stand_datum = stand_datum or stand_akt
        self.version_text = f"{self.version} vom {self.stand_datum}"

        appdata_root = get_special_folder_26()
        self.pfad_ressourcen: Path = appdata_root / "si_fibuea"

        self.siu = SiuManager()
        self.db_cfg: DbConfig = DbConfig(backend="postgres", mdb_spiegel_aktiv=False)
        self.repo: FibuRepository = FibuRepository(self.siu, self.db_cfg)

        self.fenster_x: int | None = None
        self.fenster_y: int | None = None
        self.fenster_b: int = 1220
        self.fenster_h: int = 720
        self._geom_save_after_id: str | None = None
        self._col_save_after_id: str | None = None

        self.font_family: str = self.DEFAULT_FONT_FAMILY
        self.font_size: int = self.DEFAULT_FONT_SIZE
        self.ui_font: tkfont.Font | None = None
        self.ui_bold_font: tkfont.Font | None = None
        self.mono_font: tkfont.Font | None = None
        self.mono_bold_font: tkfont.Font | None = None
        self.tree_style: ttk.Style | None = None

        self.fibu_von: date = date(date.today().year, 1, 1)
        self.fibu_bis: date = date.today()
        self.zeitraum_modus: str = "frei"
        self.fibu_aufsteigend: bool = False
        self.eu_modus: int = 1
        self.text_filter: str = ""
        self._sort_col: str | None = "datum"
        self._sort_reverse: bool = True
        self.spalten_breiten: dict[str, int] = {col_id: width for col_id, _, width, _ in self.COLUMNS}

        self.buchungen: list[FibuBuchung] = []
        self.summen_aktuell: FibuSummen = FibuSummen()
        self.summen_vorjahr: FibuSummen = FibuSummen()
        self._vj_cache: dict[tuple[date, date, int, bool, bool], list[dict[str, object]]] = {}

        self.lokal_siu_path_active: Path = self.siu.lokal_siu_path
        self.systemstatus: dict[str, object] = {}
        self.status_var: tk.StringVar | None = None
        self.lbl_ampel_symbol: tk.Label | None = None
        self.ctx_menu: tk.Menu | None = None

        self.lokal_siu_einlesen()
        self.systemstatus = self._aktualisiere_systemstatus()
        self.ressourcen_bereitstellen()
        self.fenster_aufbauen()
        self.root.after(20, self._start_daten_laden)

    def _aktualisiere_systemstatus(self) -> dict[str, object]:
        basis_cfg = lade_db_config_aus_siu(self.siu)
        _, eff_cfg = resolve_active_pg_config(self.siu, basis_cfg)
        self.db_cfg = eff_cfg
        self.repo = FibuRepository(self.siu, self.db_cfg)
        status = ermittle_ampel_und_db_status(self.siu, basis_cfg, timeout_sek=1.5)
        self.systemstatus = status
        if self.lbl_ampel_symbol is not None and self.lbl_ampel_symbol.winfo_exists():
            self.lbl_ampel_symbol.configure(fg=str(status.get("ampel_farbe") or "#dc2626"))
        return status

    def _start_daten_laden(self) -> None:
        self.liste_neu_aufbauen()

    def _finde_fibuea_icon(self) -> Path | None:
        kandidaten = [
            self.pfad_ressourcen / "FibuEA.ico",
            get_bundled_resource("FibuEA.ico"),
            Path(__file__).resolve().parent / "FibuEA.ico",
            self.siu.pfad_prog / "FibuEA.ico",
            self.siu.pfad_netz / "FibuEA.ico",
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

            src_ico = self._finde_fibuea_icon()
            if src_ico is not None:
                dst_ico = self.pfad_ressourcen / "FibuEA.ico"
                if not dst_ico.exists():
                    shutil.copy2(src_ico, dst_ico)
        except OSError:
            pass

    def _html_datei_oeffnen(self, rel_path: str, filename: str, anker: str = "") -> None:
        kandidaten = [
            self.pfad_ressourcen / "html" / filename,
            get_bundled_resource(rel_path),
            self.siu.pfad_prog / "html" / filename,
            self.siu.pfad_netz / "html" / filename,
            self.siu.pfad_lokal / "html" / filename,
        ]
        quelle: Path | None = None
        for kand in kandidaten:
            if kand is not None and kand.exists() and kand.is_file():
                quelle = kand
                break

        if quelle is None:
            messagebox.showwarning(
                "Datei nicht gefunden",
                f"Die Datei '{rel_path}' wurde weder unter '{self.pfad_ressourcen}' noch im Programmverzeichnis gefunden.",
            )
            return

        uri = quelle.resolve().as_uri()
        if anker:
            uri = f"{uri}{anker}"
        webbrowser.open(uri)

    def hilfe_oeffnen(self, _event=None) -> None:
        self._html_datei_oeffnen(self.HELP_REL_PATH, self.HELP_FILENAME, "#kap10")

    def changelog_oeffnen(self, _event=None) -> None:
        self._html_datei_oeffnen(self.CHANGELOG_REL_PATH, self.CHANGELOG_FILENAME, "")

    def _find_lokal_siu(self) -> Path | None:
        for name in ("lokal.siu", "Lokal.siu"):
            p = self.siu.pfad_lokal / name
            if p.exists():
                return p
        return None

    def _target_lokal_siu(self) -> Path:
        return self._find_lokal_siu() or self.lokal_siu_path_active or self.siu.lokal_siu_path

    def _get_fibuea_val(self, cp, key: str, fallback_sections: tuple[str, ...], default: str = "") -> str:
        val = get_ini_ci(cp, self.SEKTION_LOKAL, key, "")
        if val != "":
            return val
        for sec in fallback_sections:
            fb_val = get_ini_ci(cp, sec, key, "")
            if fb_val != "":
                return fb_val
        return default

    def _formatiere_spaltenbreiten_str(self) -> str:
        return ";".join(
            f"{col_id}:{max(35, int(self.spalten_breiten.get(col_id, default_w)))}"
            for col_id, _, default_w, _ in self.COLUMNS
        )

    def _parse_spaltenbreiten_str(self, raw_str: str) -> None:
        defaults = {col_id: width for col_id, _, width, _ in self.COLUMNS}
        parsed = dict(defaults)
        for token in (raw_str or "").split(";"):
            part = token.strip()
            if not part or ":" not in part:
                continue
            col_k, w_v = part.split(":", 1)
            col_k = col_k.strip()
            if col_k in parsed:
                try:
                    w_num = int(round(float(w_v.strip().replace(",", "."))))
                    if 35 <= w_num <= 2000:
                        parsed[col_k] = w_num
                except ValueError:
                    pass
        self.spalten_breiten = parsed

    @staticmethod
    def _berechne_zeitraum_fuer_modus(
        modus: str,
        bezugsdatum: date | None = None,
        heute: date | None = None,
    ) -> tuple[date, date] | None:
        ref = bezugsdatum or heute or date.today()
        akt_heute = heute or date.today()
        m = (modus or "frei").strip().lower()
        if m in ("monat", "vormonat"):
            last_day = calendar.monthrange(ref.year, ref.month)[1]
            return date(ref.year, ref.month, 1), date(ref.year, ref.month, last_day)
        if m in ("jahr", "vorjahr"):
            return date(ref.year, 1, 1), date(ref.year, 12, 31)
        if m == "alles":
            return date(2000, 1, 1), akt_heute
        return None

    @staticmethod
    def _erkenne_zeitraum_modus_aus_daten(von: date, bis: date, heute: date | None = None) -> str:
        ref = heute or date.today()
        if von == date(2000, 1, 1):
            return "alles"
        if von.month == 1 and von.day == 1:
            if bis >= date(von.year, 12, 31) or (von.year == ref.year and bis >= ref):
                return "jahr"
        if von.day == 1:
            last_day = calendar.monthrange(von.year, von.month)[1]
            if bis >= date(von.year, von.month, last_day) or (
                von.year == ref.year and von.month == ref.month and bis >= ref
            ):
                return "monat"
        return "frei"

    def _normalisiere_zeitraum_fuer_modus(self, heute: date | None = None) -> None:
        akt_heute = heute or date.today()
        preset_range = self._berechne_zeitraum_fuer_modus(
            self.zeitraum_modus,
            bezugsdatum=self.fibu_von,
            heute=akt_heute,
        )
        if preset_range is not None:
            self.fibu_von, self.fibu_bis = preset_range
            return
        if self.fibu_bis > akt_heute:
            self.fibu_bis = akt_heute
        if self.fibu_von > self.fibu_bis:
            self.fibu_von = date(self.fibu_bis.year, 1, 1)

    def _stelle_fibueas_schluessel_sicher(self, cp, siu_path: Path) -> None:
        geaendert = False
        if not cp.has_section(self.SEKTION_LOKAL):
            cp.add_section(self.SEKTION_LOKAL)
            geaendert = True

        defaults: dict[str, str] = {
            "X": str(self.fenster_x if self.fenster_x is not None else 10),
            "Y": str(self.fenster_y if self.fenster_y is not None else 10),
            "breite": str(self.fenster_b),
            "Hoehe": str(self.fenster_h),
            "Schriftart": self.font_family,
            "Schriftgroesse": str(self.font_size),
            "von": str(datum_zu_cx_serial(self.fibu_von)),
            "bis": str(datum_zu_cx_serial(self.fibu_bis)),
            "ZeitraumModus": self.zeitraum_modus,
            "EUAlle": str(int(self.eu_modus)),
            "SortSpalte": self._sort_col or "datum",
            "SortAbsteigend": "1" if self._sort_reverse else "0",
            "SpaltenBreiten": self._formatiere_spaltenbreiten_str(),
            "Version": self.version_text,
        }
        vorhandene_keys = {k.lower() for k in cp.options(self.SEKTION_LOKAL)}
        for k, v in defaults.items():
            if k.lower() not in vorhandene_keys:
                cp.set(self.SEKTION_LOKAL, k, v)
                geaendert = True

        if not cp.has_section("Versionen"):
            cp.add_section("Versionen")
            geaendert = True
        if get_ini_ci(cp, "Versionen", "FibuEA.exe", "") != self.version_text:
            cp.set("Versionen", "FibuEA.exe", self.version_text)
            geaendert = True

        if geaendert:
            try:
                write_ini_cp1252(siu_path, cp)
            except Exception:
                pass

    def lokal_siu_einlesen(self) -> None:
        self.siu.reload()
        siu_path = self._find_lokal_siu()
        if siu_path is None:
            missing = self.siu.pfad_lokal / "lokal.siu"
            messagebox.showerror(
                "Achtung!",
                f"Die Konfigurationsdatei {missing} fehlt!\nDas Programm wird nun abgebrochen!",
            )
            self.root.destroy()
            sys.exit(1)

        self.lokal_siu_path_active = siu_path
        cp = read_ini_safe(siu_path)

        x_raw = self._get_fibuea_val(cp, "X", ("FibuEAFenster",), "")
        y_raw = self._get_fibuea_val(cp, "Y", ("FibuEAFenster",), "")
        b_raw = self._get_fibuea_val(cp, "breite", ("FibuEAFenster",), "")
        h_raw = self._get_fibuea_val(cp, "Hoehe", ("FibuEAFenster",), "")

        if x_raw != "":
            try:
                self.fenster_x = int(round(float(x_raw.replace(",", "."))))
            except ValueError:
                pass
        if y_raw != "":
            try:
                self.fenster_y = int(round(float(y_raw.replace(",", "."))))
            except ValueError:
                pass
        if b_raw != "":
            try:
                b_val = int(round(float(b_raw.replace(",", "."))))
                if b_val >= 640:
                    self.fenster_b = b_val
            except ValueError:
                pass
        if h_raw != "":
            try:
                h_val = int(round(float(h_raw.replace(",", "."))))
                if h_val >= 360:
                    self.fenster_h = h_val
            except ValueError:
                pass

        fam_raw = self._get_fibuea_val(cp, "Schriftart", ("FibuEADarstellung",), "").strip()
        if fam_raw:
            self.font_family = fam_raw

        sz_raw = self._get_fibuea_val(cp, "Schriftgroesse", ("FibuEADarstellung", "FibuEAFenster"), "").strip()
        if sz_raw:
            try:
                sz_val = int(round(float(sz_raw.replace(",", "."))))
                if 7 <= sz_val <= 24:
                    self.font_size = sz_val
            except ValueError:
                pass

        heute = date.today()
        default_von = date(heute.year, 1, 1)
        von_raw = self._get_fibuea_val(cp, "von", ("FiBu",), "")
        bis_raw = self._get_fibuea_val(cp, "bis", ("FiBu",), "")

        von_parsed = parse_datum_flexibel(von_raw, fallback=default_von) if von_raw else default_von
        bis_parsed = parse_datum_flexibel(bis_raw, fallback=heute) if bis_raw else heute

        modus_raw = self._get_fibuea_val(cp, "ZeitraumModus", ("FiBu",), "").strip().lower()
        if modus_raw in ("frei", "monat", "vormonat", "jahr", "vorjahr", "alles"):
            self.zeitraum_modus = modus_raw
        else:
            self.zeitraum_modus = self._erkenne_zeitraum_modus_aus_daten(von_parsed, bis_parsed, heute)

        self.fibu_von = von_parsed
        self.fibu_bis = bis_parsed
        self._normalisiere_zeitraum_fuer_modus(heute)

        eu_raw = self._get_fibuea_val(cp, "EUAlle", ("FiBu",), "1").strip()
        try:
            eu_val = int(round(float(eu_raw.replace(",", "."))))
            if eu_val in (0, 1, 2):
                self.eu_modus = eu_val
        except ValueError:
            pass

        sort_col_raw = self._get_fibuea_val(cp, "SortSpalte", ("FiBu",), "datum").strip()
        if sort_col_raw in self.SORTIERBARE_SPALTEN:
            self._sort_col = sort_col_raw
        else:
            self._sort_col = "datum"

        sort_rev_raw = self._get_fibuea_val(cp, "SortAbsteigend", ("FiBu",), "1").strip().lower()
        self._sort_reverse = sort_rev_raw in ("1", "-1", "true", "yes")
        self.fibu_aufsteigend = not self._sort_reverse

        breiten_raw = self._get_fibuea_val(cp, "SpaltenBreiten", (), "")
        self._parse_spaltenbreiten_str(breiten_raw)

        self._stelle_fibueas_schluessel_sicher(cp, siu_path)

        basis_cfg = lade_db_config_aus_siu(self.siu)
        self.db_cfg = DbConfig(
            backend="postgres",
            mdb_spiegel_aktiv=False,
            pg_host=basis_cfg.pg_host,
            pg_port=basis_cfg.pg_port,
            pg_dbname=basis_cfg.pg_dbname,
            pg_user=basis_cfg.pg_user,
            pg_password=basis_cfg.pg_password,
            pg_sslmode=basis_cfg.pg_sslmode,
        )
        self.repo = FibuRepository(self.siu, self.db_cfg)
        self._vj_cache.clear()

    def speichere_fibu_einstellungen(self) -> None:
        try:
            target = self._target_lokal_siu()
            cp = read_ini_safe(target)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "von", str(datum_zu_cx_serial(self.fibu_von)))
            cp.set(self.SEKTION_LOKAL, "bis", str(datum_zu_cx_serial(self.fibu_bis)))
            cp.set(self.SEKTION_LOKAL, "ZeitraumModus", self.zeitraum_modus)
            cp.set(self.SEKTION_LOKAL, "EUAlle", str(int(self.eu_modus)))
            cp.set(self.SEKTION_LOKAL, "SortSpalte", self._sort_col or "datum")
            cp.set(self.SEKTION_LOKAL, "SortAbsteigend", "1" if self._sort_reverse else "0")
            cp.set(self.SEKTION_LOKAL, "SpaltenBreiten", self._formatiere_spaltenbreiten_str())
            write_ini_cp1252(target, cp)
        except Exception:
            pass

    def speichere_spaltenbreiten(self, _event=None) -> None:
        try:
            if not hasattr(self, "tree") or not self.tree.winfo_exists():
                return
            geaendert = False
            for col_id, _, default_w, _ in self.COLUMNS:
                try:
                    w_akt = int(self.tree.column(col_id, "width"))
                except Exception:
                    continue
                if w_akt >= 35 and self.spalten_breiten.get(col_id, default_w) != w_akt:
                    self.spalten_breiten[col_id] = w_akt
                    geaendert = True
            if not geaendert:
                return
            target = self._target_lokal_siu()
            cp = read_ini_safe(target)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "SpaltenBreiten", self._formatiere_spaltenbreiten_str())
            write_ini_cp1252(target, cp)
        except Exception:
            pass

    def _schedule_spaltenbreiten_speichern(self, _event=None) -> None:
        if self._col_save_after_id is not None:
            try:
                self.root.after_cancel(self._col_save_after_id)
            except Exception:
                pass
        try:
            self._col_save_after_id = self.root.after(250, self.speichere_spaltenbreiten)
        except Exception:
            pass

    def speichere_font_einstellungen(self) -> None:
        try:
            target = self._target_lokal_siu()
            cp = read_ini_safe(target)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "Schriftart", self.font_family)
            cp.set(self.SEKTION_LOKAL, "Schriftgroesse", str(int(self.font_size)))
            write_ini_cp1252(target, cp)
        except Exception as exc:
            messagebox.showwarning("Hinweis", f"Schriftgröße konnte nicht gespeichert werden:\n{exc}")

    def speichere_fenster_geometrie(self, _event=None) -> None:
        try:
            if not self.root.winfo_exists():
                return
            state = self.root.state()
            if state in ("iconic", "zoomed"):
                return
            self.root.update_idletasks()
            x = int(self.root.winfo_x())
            y = int(self.root.winfo_y())
            w = int(self.root.winfo_width())
            h = int(self.root.winfo_height())

            if w < 400 or h < 250 or x < -3200 or y < -3200:
                return
            if self.fenster_x == x and self.fenster_y == y and self.fenster_b == w and self.fenster_h == h:
                return

            self.fenster_x = x
            self.fenster_y = y
            self.fenster_b = w
            self.fenster_h = h

            target = self._target_lokal_siu()
            cp = read_ini_safe(target)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "X", str(x))
            cp.set(self.SEKTION_LOKAL, "Y", str(y))
            cp.set(self.SEKTION_LOKAL, "breite", str(w))
            cp.set(self.SEKTION_LOKAL, "Hoehe", str(h))
            write_ini_cp1252(target, cp)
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

    def _schrift_anwenden(self) -> None:
        sz = max(7, min(24, int(self.font_size)))
        fam = self.font_family or self.DEFAULT_FONT_FAMILY

        if self.ui_font is not None:
            self.ui_font.configure(family=fam, size=sz)
        if self.ui_bold_font is not None:
            self.ui_bold_font.configure(family=fam, size=sz, weight="bold")
        if self.mono_font is not None:
            self.mono_font.configure(family="Consolas", size=sz, weight="normal")
        if self.mono_bold_font is not None:
            self.mono_bold_font.configure(family="Consolas", size=sz, weight="bold")

        row_h = max(20, int(round(sz * 2.45)))
        if self.tree_style is not None:
            self.tree_style.configure("Fibu.Treeview", rowheight=row_h, font=(fam, sz))
            self.tree_style.configure("Fibu.Treeview.Heading", font=(fam, sz, "bold"))

        if hasattr(self, "lbl_von_bis") and self.lbl_von_bis.winfo_exists():
            self.lbl_von_bis.configure(font=(fam, sz, "bold"))
        if hasattr(self, "lbl_info_ver") and self.lbl_info_ver.winfo_exists():
            self.lbl_info_ver.configure(font=(fam, sz))
        if hasattr(self, "lbl_sum_akt") and self.lbl_sum_akt.winfo_exists():
            self.lbl_sum_akt.configure(font=("Consolas", sz, "bold"))
        if hasattr(self, "lbl_sum_vj") and self.lbl_sum_vj.winfo_exists():
            self.lbl_sum_vj.configure(font=("Consolas", sz))
        if hasattr(self, "ent_text_filter") and self.ent_text_filter.winfo_exists():
            self.ent_text_filter.configure(font=(fam, sz))
        if hasattr(self, "lbl_status") and self.lbl_status.winfo_exists():
            self.lbl_status.configure(font=(fam, max(8, sz)))

    def schriftgroesse_dialog_oeffnen(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Schriftgröße einstellen (FibuEA)")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        self.root.update_idletasks()
        w, h = 390, 215
        px = max(0, self.root.winfo_rootx() + (self.root.winfo_width() - w) // 2)
        py = max(0, self.root.winfo_rooty() + (self.root.winfo_height() - h) // 2)
        dlg.geometry(f"{w}x{h}+{px}+{py}")

        alt_size = self.font_size
        alt_family = self.font_family

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(
            frm,
            text="Schriftgröße für Tabelle, Summenzeilen und Menüleiste festlegen\n(Änderungen werden sofort als Vorschau angezeigt):",
            justify=tk.LEFT,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=0)

        fonts = sorted({f for f in tkfont.families() if not f.startswith("@")}) or [self.DEFAULT_FONT_FAMILY, "Arial", "Consolas"]
        fam_var = tk.StringVar(value=self.font_family)
        ttk.Label(frm, text="Schriftart:").grid(row=1, column=0, sticky="e", padx=0, pady=4)
        cb_fam = ttk.Combobox(frm, textvariable=fam_var, values=fonts, state="readonly")
        cb_fam.grid(row=1, column=1, sticky="ew", pady=4)

        size_var = tk.IntVar(value=self.font_size)
        ttk.Label(frm, text="Schriftgröße (pt):").grid(row=2, column=0, sticky="e", padx=0, pady=4)
        spin_sz = ttk.Spinbox(frm, from_=7, to=22, increment=1, textvariable=size_var, width=8)
        spin_sz.grid(row=2, column=1, sticky="w", pady=4)

        scale_row = ttk.Frame(frm)
        scale_row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=2)
        ttk.Button(scale_row, text="- Kleiner", command=lambda: size_var.set(max(7, int(size_var.get()) - 1))).pack(side=tk.LEFT)
        ttk.Button(scale_row, text="+ Größer", command=lambda: size_var.set(min(22, int(size_var.get()) + 1))).pack(side=tk.LEFT)

        def vorschau(*_args) -> None:
            try:
                f_val = fam_var.get().strip() or self.DEFAULT_FONT_FAMILY
                s_val = int(size_var.get())
                if 7 <= s_val <= 24:
                    self.font_family = f_val
                    self.font_size = s_val
                    self._schrift_anwenden()
            except (ValueError, tk.TclError):
                pass

        cb_fam.bind("<<ComboboxSelected>>", vorschau)
        size_var.trace_add("write", vorschau)

        def standard_setzen() -> None:
            fam_var.set(self.DEFAULT_FONT_FAMILY)
            size_var.set(self.DEFAULT_FONT_SIZE)
            vorschau()

        def uebernehmen(_event=None) -> None:
            vorschau()
            self.speichere_font_einstellungen()
            dlg.destroy()

        def abbrechen(_event=None) -> None:
            self.font_family = alt_family
            self.font_size = alt_size
            self._schrift_anwenden()
            dlg.destroy()

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=4, column=0, columnspan=2, sticky="ew", pady=8)
        ttk.Button(btn_row, text="Standard", command=standard_setzen).pack(side=tk.LEFT)
        ttk.Button(btn_row, text="Abbrechen", command=abbrechen).pack(side=tk.RIGHT, padx=6)
        ttk.Button(btn_row, text="Übernehmen", command=uebernehmen).pack(side=tk.RIGHT)

        dlg.protocol("WM_DELETE_WINDOW", abbrechen)
        dlg.bind("<Return>", uebernehmen)
        dlg.bind("<Escape>", abbrechen)
        spin_sz.focus_set()

    def _apply_initial_geometry(self) -> None:
        w = max(640, self.fenster_b)
        h = max(360, self.fenster_h)
        if self.fenster_x is not None and self.fenster_y is not None:
            self.root.geometry(f"{w}x{h}+{self.fenster_x}+{self.fenster_y}")
        else:
            self.root.update_idletasks()
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            cx = max(0, (sw - w) // 2)
            cy = max(0, (sh - h) // 2)
            self.root.geometry(f"{w}x{h}+{cx}+{cy}")

    def _aktualisiere_spaltenkoepfe(self) -> None:
        if not hasattr(self, "tree"):
            return
        for col_id, title, _, _ in self.COLUMNS:
            if col_id in self.SORTIERBARE_SPALTEN and self._sort_col == col_id:
                pfeil = " ▼" if self._sort_reverse else " ▲"
                self.tree.heading(col_id, text=f"{title}{pfeil}")
            else:
                self.tree.heading(col_id, text=title)

    def _fuellen_tree_aus_buchungen(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        for idx, b in enumerate(self.buchungen):
            vals = (
                b.datum_str,
                str(b.konto),
                str(b.fkonto),
                b.az_str,
                b.text,
                format_de_betrag(b.betrag, False),
                format_de_betrag(b.einnahme_netto, False),
                format_de_betrag(b.ausgabe_netto, False),
                format_de_betrag(b.ust_einnahme, False),
                format_de_betrag(b.ust_ausgabe, False),
                format_de_betrag(b.ust_satz, False) if b.ust_satz else "0,00",
            )
            zebra = "even" if idx % 2 == 0 else "odd"
            self.tree.insert("", tk.END, iid=str(idx), values=vals, tags=(f"{b.kategorie}_{zebra}",))

    def fenster_aufbauen(self) -> None:
        self.root.title(f"SokoIur - FiBuEA V{self.version} [PG]")
        self._apply_initial_geometry()

        self.ui_font = tkfont.Font(family=self.font_family, size=self.font_size)
        self.ui_bold_font = tkfont.Font(family=self.font_family, size=self.font_size, weight="bold")
        self.mono_font = tkfont.Font(family="Consolas", size=self.font_size)
        self.mono_bold_font = tkfont.Font(family="Consolas", size=self.font_size, weight="bold")

        icon_candidates = [
            self._finde_fibuea_icon(),
            self.siu.pfad_lokal / "Icons" / "FibuEA.ico",
        ]
        if platform.system() == "Windows":
            for ic in icon_candidates:
                if ic is not None and ic.exists():
                    try:
                        self.root.iconbitmap(default=str(ic))
                        break
                    except tk.TclError:
                        pass

        self.root.configure(bg="#eef2f6")

        top_frame = tk.Frame(self.root, bg="#eef2f6", padx=10, pady=8)
        top_frame.pack(fill=tk.X)

        ctrl_row = tk.Frame(top_frame, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1, padx=8, pady=6)
        ctrl_row.pack(fill=tk.X)

        ttk.Button(ctrl_row, text="Zeitraum:", command=self.zeitraum_dialog_oeffnen).pack(side=tk.LEFT, padx=0)

        self.var_von_bis = tk.StringVar()
        self._aktualisiere_von_bis_label()
        self.lbl_von_bis = tk.Label(
            ctrl_row,
            textvariable=self.var_von_bis,
            bg="#f1f5f9",
            fg="#0f172a",
            relief=tk.FLAT,
            highlightbackground="#94a3b8",
            highlightthickness=1,
            padx=10,
            pady=3,
            font=self.ui_bold_font,
        )
        self.lbl_von_bis.pack(side=tk.LEFT, padx=(6, 10))

        eu_box = tk.Frame(ctrl_row, bg="#f8fafc", highlightbackground="#e2e8f0", highlightthickness=1, padx=6, pady=1)
        eu_box.pack(side=tk.LEFT, padx=(0, 10))
        self.var_eu_modus = tk.IntVar(value=self.eu_modus)
        ttk.Radiobutton(eu_box, text="alle", variable=self.var_eu_modus, value=0, command=self._on_eu_filter_change).pack(side=tk.LEFT, padx=2)
        ttk.Radiobutton(eu_box, text="Keine", variable=self.var_eu_modus, value=1, command=self._on_eu_filter_change).pack(side=tk.LEFT, padx=2)
        ttk.Radiobutton(eu_box, text="Nur EU", variable=self.var_eu_modus, value=2, command=self._on_eu_filter_change).pack(side=tk.LEFT, padx=2)

        filter_box = tk.Frame(ctrl_row, bg="#ffffff")
        filter_box.pack(side=tk.LEFT, padx=0)
        ttk.Label(filter_box, text="Text:", font=self.ui_bold_font).pack(side=tk.LEFT, padx=(0, 4))
        self.var_text_filter = tk.StringVar(value=self.text_filter)
        self.ent_text_filter = ttk.Entry(filter_box, textvariable=self.var_text_filter, width=22, font=self.ui_font)
        self.ent_text_filter.pack(side=tk.LEFT)
        self.ent_text_filter.bind("<KeyRelease>", self._on_text_filter_change)
        self.ent_text_filter.bind("<Return>", self._on_text_filter_change)
        self.ent_text_filter.bind("<Escape>", lambda _e: self._text_filter_leeren())
        ttk.Button(filter_box, text="×", width=2, command=self._text_filter_leeren).pack(side=tk.LEFT, padx=2)

        action_row = tk.Frame(top_frame, bg="#eef2f6", pady=5)
        action_row.pack(fill=tk.X)

        self.lbl_info_ver = tk.Label(
            action_row,
            text=f"FiBuEA V {self.version_text}  •  Doppelklick auf Zeile öffnet Akte",
            bg="#eef2f6",
            fg="#475569",
            font=self.ui_font,
        )
        self.lbl_info_ver.pack(side=tk.LEFT)

        btn_beenden = tk.Button(
            action_row,
            text="Schließen",
            bg="#dc2626",
            fg="white",
            activebackground="#b91c1c",
            activeforeground="white",
            relief=tk.FLAT,
            padx=12,
            pady=2,
            command=self._beenden,
        )
        btn_beenden.pack(side=tk.RIGHT, padx=6)

        ttk.Button(action_row, text="?", width=3, command=self.hilfe_oeffnen).pack(side=tk.RIGHT, padx=2)
        ttk.Button(action_row, text="≡", width=3, command=self.changelog_oeffnen).pack(side=tk.RIGHT, padx=2)
        ttk.Button(action_row, text="Schrift", width=7, command=self.schriftgroesse_dialog_oeffnen).pack(side=tk.RIGHT, padx=2)
        tk.Button(
            action_row,
            text="Ausgeben (RTF)",
            bg="#2563eb",
            fg="white",
            activebackground="#1d4ed8",
            activeforeground="white",
            relief=tk.FLAT,
            padx=10,
            pady=2,
            command=self.ausgeben_rtf,
        ).pack(side=tk.RIGHT, padx=2)

        self.var_summen_aktuell = tk.StringVar(value="AKTUELL: Buchungen werden eingelesen. Bitte warten...")
        self.var_summen_vorjahr = tk.StringVar(value="VORJAHR: Bitte warten...")

        sum_frame = tk.Frame(top_frame, bg="#eef2f6")
        sum_frame.pack(fill=tk.X, pady=6)

        self.lbl_sum_akt = tk.Label(
            sum_frame,
            textvariable=self.var_summen_aktuell,
            anchor="w",
            bg="#ffffff",
            fg="#0f172a",
            font=self.mono_bold_font,
            padx=10,
            pady=5,
            highlightbackground="#2563eb",
            highlightthickness=1,
        )
        self.lbl_sum_akt.pack(fill=tk.X, pady=0)

        self.lbl_sum_vj = tk.Label(
            sum_frame,
            textvariable=self.var_summen_vorjahr,
            anchor="w",
            bg="#f8fafc",
            fg="#334155",
            font=self.mono_font,
            padx=10,
            pady=4,
            highlightbackground="#cbd5e1",
            highlightthickness=1,
        )
        self.lbl_sum_vj.pack(fill=tk.X)

        status_bar = tk.Frame(self.root, bg="#e2e8f0", padx=10, pady=4)
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)
        self.lbl_ampel_symbol = tk.Label(
            status_bar,
            text="●",
            bg="#e2e8f0",
            fg=str(self.systemstatus.get("ampel_farbe") or "#dc2626"),
            font=("Segoe UI", 12, "bold"),
        )
        self.lbl_ampel_symbol.pack(side=tk.LEFT, padx=(0, 6))
        self.status_var = tk.StringVar(value="Bereit")
        self.lbl_status = tk.Label(
            status_bar,
            textvariable=self.status_var,
            anchor="w",
            bg="#e2e8f0",
            fg="#334155",
            font=(self.font_family, max(8, self.font_size)),
        )
        self.lbl_status.pack(side=tk.LEFT)

        list_frame = tk.Frame(self.root, bg="#eef2f6", padx=10, pady=2)
        list_frame.pack(fill=tk.BOTH, expand=True)
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)

        self.tree_style = ttk.Style()
        try:
            self.tree_style.theme_use("clam")
        except tk.TclError:
            pass

        row_h = max(22, int(round(self.font_size * 2.55)))
        self.tree_style.configure(
            "Fibu.Treeview",
            rowheight=row_h,
            font=(self.font_family, self.font_size),
            background="#ffffff",
            fieldbackground="#ffffff",
            borderwidth=0,
        )
        self.tree_style.configure(
            "Fibu.Treeview.Heading",
            font=(self.font_family, self.font_size, "bold"),
            background="#e2e8f0",
            foreground="#0f172a",
            relief=tk.FLAT,
            padding=(4, 4),
        )
        self.tree_style.map(
            "Fibu.Treeview",
            background=[("selected", "#dbeafe")],
            foreground=[("selected", "#0f172a")],
        )

        col_ids = [c[0] for c in self.COLUMNS]
        self.tree = ttk.Treeview(list_frame, columns=col_ids, show="headings", selectmode="browse", style="Fibu.Treeview")
        for col_id, title, default_w, anchor in self.COLUMNS:
            w_saved = max(35, int(self.spalten_breiten.get(col_id, default_w)))
            if col_id in self.SORTIERBARE_SPALTEN:
                self.tree.heading(col_id, text=title, command=lambda c=col_id: self._on_heading_click(c))
            else:
                self.tree.heading(col_id, text=title)
            self.tree.column(col_id, width=w_saved, minwidth=35, anchor=anchor, stretch=(col_id == "text"))

        self._aktualisiere_spaltenkoepfe()

        self.tree.tag_configure("einnahme_even", background="#f0fdf4", foreground="#14532d")
        self.tree.tag_configure("einnahme_odd", background="#dcfce7", foreground="#14532d")
        self.tree.tag_configure("ausgabe_even", background="#fff8f8", foreground="#7f1d1d")
        self.tree.tag_configure("ausgabe_odd", background="#fef2f2", foreground="#7f1d1d")
        self.tree.tag_configure("eu_erwerb_even", background="#eff6ff", foreground="#1e3a8a")
        self.tree.tag_configure("eu_erwerb_odd", background="#dbeafe", foreground="#1e3a8a")
        self.tree.tag_configure("neutral_even", background="#f8fafc", foreground="#475569")
        self.tree.tag_configure("neutral_odd", background="#f1f5f9", foreground="#475569")

        vsb = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.tree.yview)
        hsb = ttk.Scrollbar(list_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")

        self.tree.bind("<ButtonRelease-1>", self._schedule_spaltenbreiten_speichern)

        self.ctx_menu = tk.Menu(self.root, tearoff=0)
        self.ctx_menu.add_command(label="Akte öffnen (Doppelklick)", command=self._on_liste_doppelklick)
        self.ctx_menu.add_command(label="Buchungstext kopieren", command=self._kopiere_markierten_text)
        self.ctx_menu.add_command(label="Nach diesem Text filtern", command=self._filtern_nach_markiertem_text)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="Textfilter zurücksetzen", command=self._text_filter_leeren)

        self.tree.bind("<Double-Button-1>", self._on_liste_doppelklick)
        self.tree.bind("<Button-3>", self._on_liste_rechtsklick)
        self.root.bind("<F1>", self.hilfe_oeffnen)
        self.root.bind("<Configure>", self._schedule_geometrie_speichern)
        self.root.protocol("WM_DELETE_WINDOW", self._beenden)
        self.root.bind("<Destroy>", self._on_root_destroy)

    def _aktualisiere_von_bis_label(self) -> None:
        self.var_von_bis.set(f"{self.fibu_von.strftime('%d.%m.%Y')} bis {self.fibu_bis.strftime('%d.%m.%Y')}")

    def _lade_vorjahr_rohdaten_cached(self, vj_von: date, vj_bis: date, pg_online: bool) -> list[dict[str, object]]:
        cache_key = (vj_von, vj_bis, int(self.eu_modus), not bool(self._sort_reverse), bool(pg_online))
        if cache_key in self._vj_cache:
            return self._vj_cache[cache_key]
        roh_vj, _ = self.repo.lade_buchungen_postgres_mit_cache(
            von=vj_von,
            bis=vj_bis,
            eu_modus=self.eu_modus,
            aufsteigend=not bool(self._sort_reverse),
            pg_online=pg_online,
        )
        self._vj_cache[cache_key] = roh_vj
        return roh_vj

    def liste_neu_aufbauen(self) -> None:
        heute = date.today()
        self._normalisiere_zeitraum_fuer_modus(heute)
        self._aktualisiere_von_bis_label()

        status = self._aktualisiere_systemstatus()
        pg_online = bool(status.get("pg_online"))
        modus_str = str(status.get("modus") or "network")
        titel_suffix = "OFFLINE-PG" if modus_str == "offline" else ("PG" if pg_online else "PG-AUS")
        self.root.title(f"SokoIur - FiBuEA V{self.version} [{titel_suffix}]")

        self.var_summen_aktuell.set("AKTUELL: Buchungen werden eingelesen...")
        self.var_summen_vorjahr.set("VORJAHR: Buchungen werden eingelesen...")
        self.root.update_idletasks()

        try:
            roh_akt, quelle_akt = self.repo.lade_buchungen_postgres_mit_cache(
                von=self.fibu_von,
                bis=self.fibu_bis,
                eu_modus=self.eu_modus,
                aufsteigend=not bool(self._sort_reverse),
                pg_online=pg_online,
            )
        except Exception as exc:
            messagebox.showerror(
                "Datenbankfehler (FiBuEA)",
                f"Fehler beim Einlesen der Buchungen aus PostgreSQL:\n{exc}",
            )
            self.var_summen_aktuell.set("AKTUELL: Fehler beim Einlesen der Buchungen.")
            self.var_summen_vorjahr.set("VORJAHR: ---")
            return

        gefilterte_roh = self._filtere_nach_text(roh_akt)
        self.buchungen, self.summen_aktuell = werte_buchungen_aus(
            gefilterte_roh,
            von=self.fibu_von,
            bis=self.fibu_bis,
            erzeuge_zeilen=True,
        )

        self._sortiere_buchungen_liste()
        self._aktualisiere_spaltenkoepfe()
        self._fuellen_tree_aus_buchungen()

        self.var_summen_aktuell.set(formatiere_summen_zeile(self.summen_aktuell, ist_vorjahr=False))
        self._aktualisiere_statusleiste(gesamt_roh=len(roh_akt), angezeigt=len(self.buchungen), quelle=quelle_akt)

        vj_von, vj_bis = _vorjahres_zeitraum(self.fibu_von, self.fibu_bis, heute=heute)
        try:
            roh_vj = self._lade_vorjahr_rohdaten_cached(vj_von, vj_bis, pg_online=pg_online)
            gefilterte_vj = self._filtere_nach_text(roh_vj)
            _, self.summen_vorjahr = werte_buchungen_aus(
                gefilterte_vj,
                von=vj_von,
                bis=vj_bis,
                erzeuge_zeilen=False,
            )
            self.var_summen_vorjahr.set(formatiere_summen_zeile(self.summen_vorjahr, ist_vorjahr=True))
        except Exception as exc_vj:
            self.var_summen_vorjahr.set(f"VORJAHR: Fehler beim Einlesen ({exc_vj})")

    def _filtere_nach_text(self, rohdaten: list[dict[str, object]]) -> list[dict[str, object]]:
        suchtext = (self.text_filter or "").strip().lower()
        if not suchtext:
            return rohdaten
        return [row for row in rohdaten if suchtext in str(row.get("text") or "").strip().lower()]

    def _on_text_filter_change(self, _event=None) -> None:
        self.text_filter = self.var_text_filter.get() if hasattr(self, "var_text_filter") else ""
        self.liste_neu_aufbauen()

    def _text_filter_leeren(self) -> None:
        if hasattr(self, "var_text_filter"):
            self.var_text_filter.set("")
        self.text_filter = ""
        self.liste_neu_aufbauen()

    def _aktualisiere_statusleiste(self, gesamt_roh: int = 0, angezeigt: int = 0, quelle: str = "postgres") -> None:
        if self.status_var is None:
            return
        ampel_txt = str(self.systemstatus.get("ampel_text") or "")
        quelle_txt = "Offline-PostgreSQL" if quelle == "offline_pg" else "Netzwerk-PostgreSQL"
        filter_txt = f"  |  Textfilter: '{self.text_filter.strip()}'" if (self.text_filter or "").strip() else ""
        anz_txt = f"{angezeigt} von {gesamt_roh} Buchungen" if filter_txt else f"{angezeigt} Buchungen"
        self.status_var.set(f"{ampel_txt}  |  {anz_txt}  |  Quelle: {quelle_txt}{filter_txt}")

    def _get_selected_buchung(self) -> FibuBuchung | None:
        sel = self.tree.selection()
        if not sel:
            return None
        try:
            return self.buchungen[int(sel[0])]
        except (ValueError, IndexError):
            return None

    def _on_liste_rechtsklick(self, event) -> None:
        row_id = self.tree.identify_row(event.y)
        if row_id:
            self.tree.selection_set(row_id)
        if self.ctx_menu is not None:
            try:
                self.ctx_menu.tk_popup(event.x_root, event.y_root)
            finally:
                self.ctx_menu.grab_release()

    def _kopiere_markierten_text(self) -> None:
        b = self._get_selected_buchung()
        if b is None:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(b.text)
            if self.status_var is not None:
                self.status_var.set(f"Buchungstext in Zwischenablage kopiert: {b.text[:70]}")
        except Exception:
            pass

    def _filtern_nach_markiertem_text(self) -> None:
        b = self._get_selected_buchung()
        if b is None or not b.text:
            return
        suchbegriff = b.text.strip()
        if hasattr(self, "var_text_filter"):
            self.var_text_filter.set(suchbegriff)
        self.text_filter = suchbegriff
        self.liste_neu_aufbauen()

    def _on_eu_filter_change(self) -> None:
        self.eu_modus = int(self.var_eu_modus.get())
        self.speichere_fibu_einstellungen()
        self.liste_neu_aufbauen()

    def _sortiere_buchungen_liste(self) -> None:
        if not self._sort_col or self._sort_col not in self.SORTIERBARE_SPALTEN or not self.buchungen:
            return
        key_map = {
            "datum": lambda b: (b.datum_wert, b.id),
            "konto": lambda b: (b.konto, b.datum_wert, b.id),
            "fkonto": lambda b: (b.fkonto, b.datum_wert, b.id),
            "umsatz": lambda b: (b.betrag, b.datum_wert, b.id),
            "ust_satz": lambda b: (b.ust_satz, b.datum_wert, b.id),
        }
        key_fn = key_map.get(self._sort_col)
        if key_fn is not None:
            self.buchungen.sort(key=key_fn, reverse=self._sort_reverse)

    def _on_heading_click(self, col_id: str) -> None:
        if col_id not in self.SORTIERBARE_SPALTEN or not self.buchungen:
            return
        if self._sort_col == col_id:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_col = col_id
            self._sort_reverse = False

        self.fibu_aufsteigend = not bool(self._sort_reverse)
        self.speichere_fibu_einstellungen()
        self._sortiere_buchungen_liste()
        self._aktualisiere_spaltenkoepfe()
        self._fuellen_tree_aus_buchungen()

    def _on_liste_doppelklick(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        try:
            buchung = self.buchungen[int(sel[0])]
        except (ValueError, IndexError):
            return

        az_raw = (buchung.az_str or "").strip()
        if not az_raw:
            return

        if "/" in az_raw:
            teil_j, teil_n = az_raw.split("/", 1)
            az_kurz = f"{teil_j.strip()}/{teil_n.strip().lstrip('0') or '0'}"
        else:
            az_kurz = az_raw

        kandidaten: list[Path] = [
            Path(__file__).resolve().parent / "aktes.exe",
            self.siu.pfad_prog / "aktes.exe",
            self.siu.pfad_lokal / "aktes.exe",
        ]
        for env_key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            base_pf = (os.environ.get(env_key) or "").strip()
            if base_pf:
                kandidaten.append(Path(base_pf) / "si_akte" / "aktes.exe")
        kandidaten.extend([
            Path(r"C:\Program Files\si_akte\aktes.exe"),
            self.siu.pfad_netz / "aktes.exe",
        ])
        akte_exe: Path | None = None
        for kand in kandidaten:
            try:
                if kand is not None and kand.exists() and kand.is_file():
                    akte_exe = kand
                    break
            except OSError:
                continue

        if akte_exe is None:
            gesucht = ", ".join(str(p) for p in kandidaten if p is not None)
            messagebox.showwarning(
                "Akte-Programm nicht gefunden",
                f"Das Aktenprogramm wurde in den lokalen/Programmverzeichnissen nicht gefunden "
                f"(Aktenzeichen: {az_kurz}).\nGeprüft: {gesucht}",
            )
            return

        try:
            subprocess.Popen([str(akte_exe), f"-az{az_kurz}"])
        except Exception as exc:
            messagebox.showerror("Fehler beim Starten der Akte", str(exc))

    def zeitraum_dialog_oeffnen(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Fibu Anzeigezeitraum ändern")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        self.root.update_idletasks()
        w, h = 460, 225
        px = max(0, self.root.winfo_rootx() + (self.root.winfo_width() - w) // 2)
        py = max(0, self.root.winfo_rooty() + (self.root.winfo_height() - h) // 2)
        dlg.geometry(f"{w}x{h}+{px}+{py}")

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frm, text="Bitte wählen Sie den Zeitraum, der angezeigt werden soll:", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        ttk.Label(frm, text=f"Derzeit: {self.fibu_von.strftime('%d.%m.%Y')} bis {self.fibu_bis.strftime('%d.%m.%Y')}", foreground="#475569").pack(anchor="w", pady=2)

        var_von_txt = tk.StringVar(value=self.fibu_von.strftime("%d.%m.%Y"))
        var_bis_txt = tk.StringVar(value=self.fibu_bis.strftime("%d.%m.%Y"))
        modus_var = tk.StringVar(value=self.zeitraum_modus)
        _syncing_preset = False

        def set_presets(modus_key: str) -> None:
            nonlocal _syncing_preset
            heute = date.today()
            if modus_key == "vormonat":
                vormonat_ende = date(heute.year, heute.month, 1) - timedelta(days=1)
                bezug = date(vormonat_ende.year, vormonat_ende.month, 1)
            elif modus_key == "vorjahr":
                bezug = date(heute.year - 1, 1, 1)
            else:
                bezug = heute
            preset = self._berechne_zeitraum_fuer_modus(modus_key, bezugsdatum=bezug, heute=heute)
            if preset is None:
                return
            v, b = preset
            modus_var.set(modus_key)
            _syncing_preset = True
            try:
                var_von_txt.set(v.strftime("%d.%m.%Y"))
                var_bis_txt.set(b.strftime("%d.%m.%Y"))
            finally:
                _syncing_preset = False

        def _on_manual_date_change(*_args) -> None:
            if not _syncing_preset:
                modus_var.set("frei")

        var_von_txt.trace_add("write", _on_manual_date_change)
        var_bis_txt.trace_add("write", _on_manual_date_change)

        preset_row = ttk.Frame(frm)
        preset_row.pack(fill=tk.X, pady=0)
        for txt, modus_key in (
            ("Alles", "alles"),
            ("Jahr", "jahr"),
            ("Vorjahr", "vorjahr"),
            ("Monat", "monat"),
            ("Vormonat", "vormonat"),
        ):
            ttk.Button(preset_row, text=txt, width=10, command=lambda mk=modus_key: set_presets(mk)).pack(side=tk.LEFT, padx=2)

        grid_f = ttk.Frame(frm)
        grid_f.pack(fill=tk.X, pady=0)
        ttk.Label(grid_f, text="Von (TT.MM.JJJJ):").grid(row=0, column=0, sticky="e", padx=0, pady=3)
        ent_von = ttk.Entry(grid_f, textvariable=var_von_txt, width=16)
        ent_von.grid(row=0, column=1, sticky="w", pady=3)

        ttk.Label(grid_f, text="Bis (TT.MM.JJJJ):").grid(row=1, column=0, sticky="e", padx=0, pady=3)
        ent_bis = ttk.Entry(grid_f, textvariable=var_bis_txt, width=16)
        ent_bis.grid(row=1, column=1, sticky="w", pady=3)

        def uebernehmen(_event=None):
            gewaehlter_modus = modus_var.get() or "frei"
            v_neu = parse_datum_flexibel(var_von_txt.get(), fallback=self.fibu_von)
            b_neu = parse_datum_flexibel(var_bis_txt.get(), fallback=self.fibu_bis)
            preset = self._berechne_zeitraum_fuer_modus(
                gewaehlter_modus,
                bezugsdatum=v_neu,
                heute=date.today(),
            )
            if preset is not None:
                v_neu, b_neu = preset
            if v_neu > b_neu:
                messagebox.showwarning("Ungültiger Zeitraum", "Das Startdatum liegt nach dem Enddatum.", parent=dlg)
                return
            self.zeitraum_modus = gewaehlter_modus
            self.fibu_von = v_neu
            self.fibu_bis = b_neu
            self.speichere_fibu_einstellungen()
            dlg.destroy()
            self.liste_neu_aufbauen()

        btn_row = ttk.Frame(frm)
        btn_row.pack(fill=tk.X)
        ttk.Button(btn_row, text="Übernehmen", command=uebernehmen).pack(side=tk.RIGHT, padx=6)
        ttk.Button(btn_row, text="Abbruch (ESC)", command=dlg.destroy).pack(side=tk.RIGHT)

        dlg.bind("<Return>", uebernehmen)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        ent_von.focus_set()

    def ausgeben_rtf(self) -> None:
        if not self.buchungen:
            messagebox.showinfo("Liste ist leer", "Die Ausgabe einer leeren Liste macht wenig Sinn.")
            return

        vorlage_path = self.siu.pfad_netz / "Vorlagen" / "fibu" / "konten.rtf"
        if not vorlage_path.exists():
            messagebox.showerror("RTF-Vorlage fehlt", f"Die Vorlagendatei wurde nicht gefunden:\n{vorlage_path}")
            return

        try:
            netz_siu_path = self.siu.pfad_netz / "netz.siu"
            netz_cp = read_ini_safe(netz_siu_path)
            nr = get_int_flexible(netz_cp, "Temp", "Nr", 0) + 1
            if not netz_cp.has_section("Temp"):
                netz_cp.add_section("Temp")
            netz_cp.set("Temp", "Nr", str(nr))
            write_ini_cp1252(netz_siu_path, netz_cp)

            raw_bytes = vorlage_path.read_bytes()
            vorlage_txt, _ = detect_and_decode(raw_bytes)

            zeilen_rtf: list[str] = [
                r"\par \trowd\cellx900\cellx1600\cellx2300\cellx3100\cellx6900\cellx8100\cellx9300\cellx10400\cellx11500\cellx12200\pard",
                r"\intbl\b\qr Datum \cell Konto \cell FKonto \cell Az \cell\ql Text \cell\qr Einnahmen \cell Ausgaben \cell Ust. Einn. \cell Ust. Ausg. \cell USt % \cell\b0\row",
            ]

            for b in self.buchungen:
                txt_enc = _encode_rtf_cp1252(b.text)
                ein_s = format_de_betrag(b.einnahme_netto, False)
                aus_s = format_de_betrag(b.ausgabe_netto, False)
                ue_s = format_de_betrag(b.ust_einnahme, False)
                ua_s = format_de_betrag(b.ust_ausgabe, False)
                ust_p_s = format_de_betrag(b.ust_satz, False) if b.ust_satz else "0,00"
                zeilen_rtf.append(
                    f"\\intbl\\qr {b.datum_str} \\cell {b.konto} \\cell {b.fkonto} \\cell "
                    f"{b.az_str} \\cell\\ql {txt_enc} \\cell\\qr {ein_s} \\cell "
                    f"{aus_s} \\cell {ue_s} \\cell {ua_s} \\cell {ust_p_s} \\cell\\row"
                )
            zeilen_rtf.append(r"\pard")
            rtf_tabelle = "\n".join(zeilen_rtf)

            summen_komplett = f"{self.var_summen_aktuell.get()}\n{self.var_summen_vorjahr.get()}"
            fuss_txt = f"Fibu E/A {self.fibu_von.strftime('%d.%m.%y')} - {self.fibu_bis.strftime('%d.%m.%y')}"
            heute_txt = date.today().strftime("%d.%m.%Y")

            ausgabe_txt = (
                vorlage_txt.replace("###~Text#", _encode_rtf_cp1252(summen_komplett))
                .replace("###~Fuss#", _encode_rtf_cp1252(fuss_txt))
                .replace("###~Datum#", _encode_rtf_cp1252(heute_txt))
                .replace("###~Tabelle#", rtf_tabelle)
            )

            temp_dir = self.siu.pfad_netz / "temp"
            temp_dir.mkdir(parents=True, exist_ok=True)
            out_file = temp_dir / f"fibu-{nr}-tmp.rtf"
            write_text_cp1252(out_file, ausgabe_txt)

            if platform.system() == "Windows":
                os.startfile(str(out_file))
            else:
                webbrowser.open(out_file.resolve().as_uri())
        except Exception as exc:
            messagebox.showerror("Fehler bei RTF-Ausgabe", f"Die RTF-Ausgabe ist fehlgeschlagen:\n{exc}")

    def _beenden(self) -> None:
        if self._geom_save_after_id is not None:
            try:
                self.root.after_cancel(self._geom_save_after_id)
                self._geom_save_after_id = None
            except Exception:
                pass
        if self._col_save_after_id is not None:
            try:
                self.root.after_cancel(self._col_save_after_id)
                self._col_save_after_id = None
            except Exception:
                pass
        self.speichere_spaltenbreiten()
        self.speichere_fenster_geometrie()
        self.root.destroy()

    def _on_root_destroy(self, event) -> None:
        if event.widget is self.root:
            self.speichere_spaltenbreiten()
            self.speichere_fenster_geometrie()


def main() -> None:
    root = tk.Tk()
    SokoIurFibuEAApp(root, version=APP_VERSION, stand_datum=APP_DATE)
    root.mainloop()


if __name__ == "__main__":
    main()
