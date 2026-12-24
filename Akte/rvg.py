# -*- coding: utf-8 -*-
r"""
SI RVG (rvg.py) — RVG-Rechnungsvorbereitung, Zwischenspeicherung (*.sur),
RTF-Ausgabe ohne Rechnungsnummer und Uebergabe an SokoIur_eRechnung.exe.

Regeln:
- Liegt im selben Verzeichnis wie aktes.py, heisst "SI RVG", nutzt rvgrech.ico.
- Arbeitet ausschliesslich mit PostgreSQL und dem lokalen SQLite-Offlinespiegel (keine .mdb).
- Online/Offline wird ausschliesslich aus dem Systemstatus gelesen/geschrieben (keine Online-Offline-Anzeige).
- Lokale Einstellungen liegen unter [sirvg] in lokal.siu; eRech-Profile auswaehlbar.
- Uebergabe an SokoIur_eRechnung.exe nur bei Online-Status von Datenbank und Netz.
- Keine adressbezogene Rechnung ohne zugeordnete Akte.
- Alle Dialoge und Meldungen werden im Bereich des Hauptfensters zentriert.
- Fensterposition, Fenstergroesse, Baumbreite, Spaltenbreiten und Schriftgroesse werden gespeichert und wiederhergestellt.
- Nach Schliessen von SI RVG erhaelt aktes gezielt den Fokus zurueck.
- Mitgelieferte gebuehrenkatalog.json, gebuehrenkatalog.schema.json und wertgebuehren.json im Programm-/Bundleordner
  werden NIEMALS ueberschrieben; Aenderungen erfolgen ausschliesslich in Arbeitskopien im RVG-Arbeitsordner.
"""
from __future__ import annotations

import ctypes
import importlib
import importlib.util
import json
import os
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tkinter import ttk
from typing import Any

_HERE = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd()
_PARENT = _HERE.parent

_SEARCH_DIRS: list[Path] = [_HERE, _PARENT, _PARENT / "si_core"]
if getattr(sys, "frozen", False):
    try:
        _exe_dir = Path(sys.executable).resolve().parent
        _SEARCH_DIRS.extend([_exe_dir, _exe_dir / "Akte", _exe_dir / "_internal", _exe_dir / "_internal" / "Akte"])
    except OSError:
        pass
_meipass = getattr(sys, "_MEIPASS", None)
if _meipass:
    _mp = Path(_meipass)
    _SEARCH_DIRS.extend([_mp, _mp / "Akte"])

for p in _SEARCH_DIRS:
    try:
        if p.exists() and str(p) not in sys.path:
            sys.path.insert(0, str(p))
    except OSError:
        pass

from si_core import (
    AdressRepository,
    AktenMetadatenAbgleich,
    AktenRepository,
    DbConfig,
    GebuehrenBaumKnoten,
    GebuehrenEintrag,
    SiuManager,
    ermittle_erech_profile,
    get_bundled_resource,
    get_ini_ci,
    lade_db_config_aus_siu,
    lese_systemstatus,
    pruefe_netz_und_postgres_status,
    read_ini_safe,
    resolve_active_pg_config,
    resolve_pg_password,
    write_ini_cp1252,
)
from si_core.siu_io import ist_systemstatus_online
from si_core.rvg_repo import (
    Anlage1Auszug,
    RVG_ANLAGE1_URL,
    aktualisiere_anlage1_cache,
    baue_rvg_anlage1_url,
    extrahiere_vv_nummer,
    haenge_anlage1_block_an,
    lese_anlage1_auszug_aus_cache,
    wiederherstelle_katalog_texte_aus_siu,
)


def _import_rvg_submodul(name: str) -> Any:
    """Laedt ein RVG-Teilmodul robust aus Paket, sys.path oder Datei-Fallback."""
    if name in sys.modules:
        return sys.modules[name]

    pkg_prefix = f"{__package__}." if __package__ else ""
    candidates = [f"{pkg_prefix}{name}", f"Akte.{name}", name]
    for mod_name in candidates:
        try:
            mod = importlib.import_module(mod_name)
            sys.modules.setdefault(name, mod)
            return mod
        except ModuleNotFoundError:
            continue

    file_candidates: list[Path] = []
    for base in _SEARCH_DIRS:
        for cand in (base / f"{name}.py", base / "Akte" / f"{name}.py"):
            if cand not in file_candidates:
                file_candidates.append(cand)

    for fp in file_candidates:
        try:
            if fp.exists() and fp.is_file():
                spec = importlib.util.spec_from_file_location(name, str(fp))
                if spec is not None and spec.loader is not None:
                    mod = importlib.util.module_from_spec(spec)
                    sys.modules[name] = mod
                    spec.loader.exec_module(mod)
                    return mod
        except Exception:
            continue

    raise ModuleNotFoundError(f"No module named '{name}' (gesucht in: {[str(p) for p in file_candidates]})")


_rvg_dialoge = _import_rvg_submodul("rvg_dialoge")
_rvg_katalog = _import_rvg_submodul("rvg_katalog")
_rvg_rechnung = _import_rvg_submodul("rvg_rechnung")

dialog_einstellungen = _rvg_dialoge.dialog_einstellungen
dialog_gebuehr_erfassen = _rvg_dialoge.dialog_gebuehr_erfassen
dialog_info_bearbeiten = _rvg_dialoge.dialog_info_bearbeiten
dialog_knoten_bearbeiten = _rvg_dialoge.dialog_knoten_bearbeiten
dialog_position_bearbeiten = _rvg_dialoge.dialog_position_bearbeiten
frage_text_zentriert = _rvg_dialoge.frage_text_zentriert
msg_info = _rvg_dialoge.msg_info
msg_ja_nein = _rvg_dialoge.msg_ja_nein
waehle_erech_profil_dialog = _rvg_dialoge.waehle_erech_profil_dialog

ART_ZU_FASSUNG = _rvg_katalog.ART_ZU_FASSUNG
GUELTIGE_KATALOG_ARTEN = _rvg_katalog.GUELTIGE_KATALOG_ARTEN
_d = _rvg_katalog.dec
_default_wertgebuehren_tabellen = _rvg_katalog.default_wertgebuehren_tabellen
_ermittle_rvg_arbeitsverzeichnis = _rvg_katalog.ermittle_rvg_arbeitsverzeichnis
_finde_erech_exe = _rvg_katalog.finde_erech_exe
_finde_erech_profile = _rvg_katalog.finde_erech_profile
_finde_gebuehren_schema_json = _rvg_katalog.finde_gebuehren_schema_json
_finde_oder_initialisiere_wertgebuehren_json = _rvg_katalog.finde_oder_initialisiere_wertgebuehren_json
_finde_vorlage_gebuehrenkatalog_json = _rvg_katalog.finde_vorlage_gebuehrenkatalog_json
_fmt2 = _rvg_katalog.fmt2
_geschuetzte_programm_ordner = _rvg_katalog.geschuetzte_programm_ordner
_ist_in_geschuetztem_ordner = _rvg_katalog.ist_in_geschuetztem_ordner
_parse_cli_cmdline = _rvg_katalog.parse_cli_cmdline
_r2 = _rvg_katalog.r2
_schreibe_json_atomar = _rvg_katalog.schreibe_json_atomar
_validiere_katalog_gegen_schema = _rvg_katalog.validiere_katalog_gegen_schema

entwurf_laden = _rvg_rechnung.entwurf_laden
entwurf_speichern = _rvg_rechnung.entwurf_speichern
in_zwischenablage_kopieren = _rvg_rechnung.in_zwischenablage_kopieren
rechnung_mit_nr_an_erech = _rvg_rechnung.rechnung_mit_nr_an_erech
rechnung_ohne_nr_erstellen = _rvg_rechnung.rechnung_ohne_nr_erstellen

try:
    from version import __version__ as APP_VERSION
except ImportError:
    APP_VERSION = "1.000010"


SEKTION_SIRVG = "sirvg"

LISTE_SPALTEN_DEFAULTS: tuple[tuple[str, str, int, str], ...] = (
    ("bezeichnung", "Bezeichnung", 320, "w"),
    ("wert", "Wert", 85, "e"),
    ("anzahl", "Anz.", 60, "e"),
    ("gebuehr", "Gebühr", 85, "e"),
    ("auslagen", "Auslagen", 85, "e"),
    ("ust_p", "USt %", 60, "e"),
    ("ust", "USt", 80, "e"),
)


class SiRvgApp:
    def __init__(self, root: tk.Tk, cli_params: dict[str, str], version: str = APP_VERSION) -> None:
        self.root = root
        self.cli = cli_params
        self.version = version.lstrip("Vv")
        self.siu = SiuManager()
        netz_cfg = self._lade_reine_pg_db_config()
        _, self.db_cfg = resolve_active_pg_config(self.siu, netz_cfg)
        self.akten_repo = AktenRepository(self.siu, self.db_cfg)
        self.adr_repo = AdressRepository(self.siu, self.db_cfg)

        self.fenster_x: int | None = None
        self.fenster_y: int | None = None
        self.fenster_b = 980
        self.fenster_h = 680
        self.baum_breite = 320
        self.trenner_hoehe: int | None = None
        self.spalten_breiten: dict[str, int] = {cid: w for cid, _, w, _ in LISTE_SPALTEN_DEFAULTS}
        self.schrift_art = "Segoe UI"
        self.schrift_groesse = 10
        self.erech_profil = "RA_Sokolowski"
        self._erech_profil_explizit_gespeichert = False
        self._lade_sirvg_lokal_konfig()

        self.wertgebuehren_json_pfad: Path | None = None
        self.wertgebuehren_daten: dict[str, Any] = _default_wertgebuehren_tabellen()
        self.katalog_json_pfad: Path | None = None
        self.katalog_daten: dict[str, Any] = {}
        self.katalog_knoten_map: dict[str, dict[str, Any]] = {}
        self.gebuehren_map: dict[str, GebuehrenEintrag] = {}

        self.aktuell_gebuehren_id: str = ""
        self.aktuell_gebuehren_text: str = ""
        self.gesetzes_text: str = ""
        self.gebuehren_info_text: str = ""

        self.summe_gebuehren = Decimal("0.00")
        self.summe_auslagen = Decimal("0.00")
        self.summe_ust = Decimal("0.00")
        self.summe_gesamt = Decimal("0.00")

        self.positionen: list[list[str]] = []
        self.adresse_daten: dict[str, Any] = {}
        self.akte_daten: dict[str, Any] = {}
        self.akte_rollen_map: dict[str, int] = {}

        self._fenster_aufbauen()
        self._pruefe_und_aktualisiere_systemstatus()
        self._lade_akte_und_adresse()
        self._pruefe_und_waehle_erech_profil_beim_start()
        self._lade_wertgebuehren_tabellen()
        self._lade_baum_und_gebuehren()

    def _oeffne_standardhilfe(self) -> None:
        netz = self._effektiver_netzpfad()
        kandidaten = [
            netz / "html" / "SokoIur_Akte_Hilfe.html",
            _HERE / "html" / "SokoIur_Akte_Hilfe.html",
            _PARENT / "html" / "SokoIur_Akte_Hilfe.html",
            Path("/html/SokoIur_Akte_Hilfe.html"),
        ]
        ziel = next((p for p in kandidaten if p.exists() and p.is_file()), kandidaten[0])
        try:
            webbrowser.open(ziel.as_uri())
        except Exception:
            webbrowser.open(str(ziel))

    def _verfuegbare_schriftarten(self) -> list[str]:
        standard = ["Segoe UI", "Arial", "Calibri", "Tahoma", "Verdana", "Consolas", "Times New Roman"]
        try:
            familien = sorted({f.strip() for f in tkfont.families(self.root) if f and not f.startswith("@")})
        except Exception:
            familien = []
        ergebnis: list[str] = []
        for s in standard + familien:
            if s and s not in ergebnis:
                ergebnis.append(s)
        return ergebnis

    def _wende_schrift_auf_ui_an(self) -> None:
        font_normal = (self.schrift_art, self.schrift_groesse)
        try:
            style = ttk.Style(self.root)
            style.configure(".", font=font_normal)
            style.configure("Treeview", font=font_normal, rowheight=max(20, int(self.schrift_groesse * 2.2)))
            style.configure("Treeview.Heading", font=(self.schrift_art, self.schrift_groesse, "bold"))
        except Exception:
            pass
        if hasattr(self, "txt_gesetz") and self.txt_gesetz.winfo_exists():
            try:
                self.txt_gesetz.configure(font=font_normal)
            except Exception:
                pass

    def _positioniere_im_hauptfenster(self, win: tk.Toplevel, width: int, height: int) -> None:
        try:
            self.root.update_idletasks()
            win.update_idletasks()
        except Exception:
            pass

        rx = int(self.root.winfo_x())
        ry = int(self.root.winfo_y())
        rw = int(self.root.winfo_width())
        rh = int(self.root.winfo_height())

        if rw <= 10 or rh <= 10:
            rw = int(self.fenster_b or 980)
            rh = int(self.fenster_h or 680)
        if rx <= -3000 or ry <= -3000:
            rx = int(self.fenster_x if self.fenster_x is not None else 60)
            ry = int(self.fenster_y if self.fenster_y is not None else 60)

        pos_x = rx + max(0, (rw - width) // 2)
        pos_y = ry + max(0, (rh - height) // 2)

        sw = int(self.root.winfo_screenwidth())
        sh = int(self.root.winfo_screenheight())
        pos_x = max(0, min(pos_x, max(0, sw - width)))
        pos_y = max(0, min(pos_y, max(0, sh - height)))

        geom = f"{int(width)}x{int(height)}+{int(pos_x)}+{int(pos_y)}"
        win.geometry(geom)
        try:
            win.update_idletasks()
            win.geometry(geom)
            win.lift(self.root)
            win.lift()
        except Exception:
            pass

    def _msg_info(self, titel: str, text: str, kind: str = "info") -> None:
        msg_info(self, titel, text, kind=kind)

    def _msg_ja_nein(self, titel: str, text: str) -> bool:
        return msg_ja_nein(self, titel, text)

    def _frage_text_zentriert(self, titel: str, prompt: str, initial: str = "") -> str | None:
        return frage_text_zentriert(self, titel, prompt, initial=initial)

    def _lade_reine_pg_db_config(self) -> DbConfig:
        cfg = lade_db_config_aus_siu(self.siu)
        cfg.backend = "postgres"
        cfg.mdb_spiegel_aktiv = False
        cfg.akten_mdb_spiegel_aktiv = False
        lokal_cp = read_ini_safe(self.siu.lokal_siu_path)
        netz_cp = self.siu.read_netz_config()

        def _get(sec: str, opt: str, fb: str = "") -> str:
            v_netz = get_ini_ci(netz_cp, sec, opt, "")
            return v_netz if v_netz != "" else get_ini_ci(lokal_cp, sec, opt, fb)

        host = _get("PostgreSQL", "Host", cfg.pg_host).strip()
        port_raw = _get("PostgreSQL", "Port", str(cfg.pg_port or 5432)).strip()
        try:
            port = int(port_raw)
        except ValueError:
            port = 5432
        dbname = (_get("PostgreSQL", "Datenbank", "") or cfg.pg_dbname or "sokoiur_adressen").strip()
        user = _get("PostgreSQL", "Benutzer", cfg.pg_user).strip()
        pw_raw = _get("PostgreSQL", "Passwort", cfg.pg_password).strip()
        cred_target = _get("PostgreSQL", "CredentialTarget", f"SokoIur/PG/{host}/{dbname}/{user}").strip()
        try:
            pw = pw_raw if (not pw_raw or not pw_raw.startswith("ENC_DPAPI:")) else (resolve_pg_password(pw_raw, cred_target=cred_target) or pw_raw)
        except Exception:
            pw = pw_raw
        sslmode = (_get("PostgreSQL", "SslMode", cfg.pg_sslmode or "prefer")).strip() or "prefer"

        return DbConfig(
            backend="postgres",
            mdb_spiegel_aktiv=False,
            akten_mdb_spiegel_aktiv=False,
            pg_host=host,
            pg_port=port,
            pg_dbname=dbname,
            pg_user=user,
            pg_password=pw,
            pg_sslmode=sslmode,
        )

    def _parse_spalten_breiten(self, raw: str) -> dict[str, int]:
        res = {cid: w for cid, _, w, _ in LISTE_SPALTEN_DEFAULTS}
        for teil in (raw or "").split(";"):
            teil = teil.strip()
            if "=" not in teil:
                continue
            col, val = teil.split("=", 1)
            c_low = col.strip().lower()
            if c_low in res:
                try:
                    res[c_low] = max(40, min(1200, int(round(float(val.strip().replace(",", "."))))))
                except ValueError:
                    pass
        return res

    @staticmethod
    def _format_spalten_breiten(breiten: dict[str, int]) -> str:
        return ";".join(f"{cid}={int(w)}" for cid, _, _, _ in LISTE_SPALTEN_DEFAULTS for w in [breiten.get(cid, 80)])

    def _lade_sirvg_lokal_konfig(self) -> None:
        cp = read_ini_safe(self.siu.lokal_siu_path)
        x_raw = get_ini_ci(cp, SEKTION_SIRVG, "X", "")
        y_raw = get_ini_ci(cp, SEKTION_SIRVG, "Y", "")
        w_raw = get_ini_ci(cp, SEKTION_SIRVG, "FensterBreite", "")
        h_raw = get_ini_ci(cp, SEKTION_SIRVG, "FensterHoehe", "")
        b_raw = get_ini_ci(cp, SEKTION_SIRVG, "BaumBreite", "")
        th_raw = get_ini_ci(cp, SEKTION_SIRVG, "TrennerHoehe", "")
        sp_raw = get_ini_ci(cp, SEKTION_SIRVG, "SpaltenBreiten", "")
        fa_raw = get_ini_ci(cp, SEKTION_SIRVG, "Schriftart", "").strip()
        s_raw = get_ini_ci(cp, SEKTION_SIRVG, "Schriftgroesse", "")
        prof_raw = get_ini_ci(cp, SEKTION_SIRVG, "eRechProfil", "").strip()

        if fa_raw:
            self.schrift_art = fa_raw

        if th_raw:
            try:
                th_val = int(round(float(th_raw.replace(",", "."))))
                if th_val >= 40:
                    self.trenner_hoehe = th_val
            except ValueError:
                self.trenner_hoehe = None

        for raw_xy, attr_xy in ((x_raw, "fenster_x"), (y_raw, "fenster_y")):
            if raw_xy:
                try:
                    setattr(self, attr_xy, int(round(float(raw_xy.replace(",", ".")))))
                except ValueError:
                    setattr(self, attr_xy, None)

        for raw, attr, min_v, def_v in (
            (w_raw, "fenster_b", 600, 980),
            (h_raw, "fenster_h", 420, 680),
            (b_raw, "baum_breite", 160, 320),
            (s_raw, "schrift_groesse", 8, 18),
        ):
            if raw:
                try:
                    v = int(round(float(raw.replace(",", "."))))
                    setattr(self, attr, max(min_v, v))
                except ValueError:
                    setattr(self, attr, def_v)

        if sp_raw:
            self.spalten_breiten = self._parse_spalten_breiten(sp_raw)

        profile = ermittle_erech_profile(_HERE)
        self._erech_profil_explizit_gespeichert = bool(prof_raw)
        if prof_raw:
            self.erech_profil = prof_raw
        elif profile:
            self.erech_profil = profile[0]

        geaendert = False
        if not cp.has_section(SEKTION_SIRVG):
            cp.add_section(SEKTION_SIRVG)
            geaendert = True
        defaults_map = {
            "X": str(self.fenster_x if self.fenster_x is not None else 60),
            "Y": str(self.fenster_y if self.fenster_y is not None else 60),
            "FensterBreite": str(self.fenster_b),
            "FensterHoehe": str(self.fenster_h),
            "BaumBreite": str(self.baum_breite),
            "TrennerHoehe": str(self.trenner_hoehe if self.trenner_hoehe is not None else max(90, int(self.fenster_h * 0.3))),
            "SpaltenBreiten": self._format_spalten_breiten(self.spalten_breiten),
            "Schriftart": self.schrift_art,
            "Schriftgroesse": str(self.schrift_groesse),
            "eRechProfil": self.erech_profil,
        }
        for k, v in defaults_map.items():
            if not get_ini_ci(cp, SEKTION_SIRVG, k, ""):
                cp.set(SEKTION_SIRVG, k, v)
                geaendert = True
        if geaendert:
            try:
                write_ini_cp1252(self.siu.lokal_siu_path, cp)
            except Exception:
                pass

    def _aktualisiere_eigene_fensterdaten_aus_ui(self) -> None:
        if not hasattr(self, "root") or not self.root.winfo_exists():
            return
        try:
            if self.root.state() == "iconic":
                return
            self.root.update_idletasks()
            x_val = int(self.root.winfo_x())
            y_val = int(self.root.winfo_y())
            w_val = int(self.root.winfo_width())
            h_val = int(self.root.winfo_height())
            if x_val > -3000 and y_val > -3000:
                self.fenster_x = x_val
                self.fenster_y = y_val
            if w_val >= 600:
                self.fenster_b = w_val
            if h_val >= 420:
                self.fenster_h = h_val
        except Exception:
            pass

    def _speichere_sirvg_lokal_konfig(self) -> None:
        self._aktualisiere_eigene_fensterdaten_aus_ui()
        if hasattr(self, "tree_liste") and self.tree_liste.winfo_exists():
            for cid, _, _, _ in LISTE_SPALTEN_DEFAULTS:
                try:
                    w_val = int(self.tree_liste.column(cid, "width"))
                    if w_val > 0:
                        self.spalten_breiten[cid] = max(40, w_val)
                except Exception:
                    pass
        if hasattr(self, "paned_main") and self.paned_main.winfo_exists():
            try:
                sash_pos = int(self.paned_main.sashpos(0))
                if sash_pos >= 160:
                    self.baum_breite = sash_pos
            except Exception:
                pass
        if hasattr(self, "right_pane") and self.right_pane.winfo_exists():
            try:
                vert_pos = int(self.right_pane.sashpos(0))
                if vert_pos >= 40:
                    self.trenner_hoehe = vert_pos
            except Exception:
                pass

        cp = read_ini_safe(self.siu.lokal_siu_path)
        if not cp.has_section(SEKTION_SIRVG):
            cp.add_section(SEKTION_SIRVG)
        if self.fenster_x is not None:
            cp.set(SEKTION_SIRVG, "X", str(int(self.fenster_x)))
        if self.fenster_y is not None:
            cp.set(SEKTION_SIRVG, "Y", str(int(self.fenster_y)))
        cp.set(SEKTION_SIRVG, "FensterBreite", str(int(self.fenster_b)))
        cp.set(SEKTION_SIRVG, "FensterHoehe", str(int(self.fenster_h)))
        cp.set(SEKTION_SIRVG, "BaumBreite", str(int(self.baum_breite)))
        if self.trenner_hoehe is not None and int(self.trenner_hoehe) >= 40:
            cp.set(SEKTION_SIRVG, "TrennerHoehe", str(int(self.trenner_hoehe)))
        cp.set(SEKTION_SIRVG, "SpaltenBreiten", self._format_spalten_breiten(self.spalten_breiten))
        cp.set(SEKTION_SIRVG, "Schriftart", str(self.schrift_art or "Segoe UI").strip())
        cp.set(SEKTION_SIRVG, "Schriftgroesse", str(int(self.schrift_groesse)))
        cp.set(SEKTION_SIRVG, "eRechProfil", str(self.erech_profil or "").strip())
        write_ini_cp1252(self.siu.lokal_siu_path, cp)

    def _waehle_erech_profil_dialog(self, profile: list[str], titel: str = "SI RVG - eRech-Profil waehlen") -> str | None:
        return waehle_erech_profil_dialog(self, profile, titel=titel)

    def _pruefe_und_waehle_erech_profil_beim_start(self) -> None:
        if not self.adresse_daten:
            return
        profile = ermittle_erech_profile(_HERE)
        if not profile:
            return
        if self.erech_profil not in profile:
            self.erech_profil = profile[0]
            self._speichere_sirvg_lokal_konfig()
        if not self._erech_profil_explizit_gespeichert and len(profile) > 1:
            gewaehlt = self._waehle_erech_profil_dialog(profile, titel="SI RVG - eRech-Profil waehlen")
            if gewaehlt:
                self.erech_profil = gewaehlt
                self._erech_profil_explizit_gespeichert = True
                self._speichere_sirvg_lokal_konfig()

    def _pruefe_und_aktualisiere_systemstatus(self) -> dict[str, object]:
        st = lese_systemstatus(self.siu)
        akt_str = str(st.get("aktualisiert") or "").strip()
        if akt_str:
            try:
                dt_akt = datetime.fromisoformat(akt_str)
                if abs((datetime.now() - dt_akt).total_seconds()) < 10.0:
                    return st
            except Exception:
                pass
        return pruefe_netz_und_postgres_status(
            self.siu,
            pg_host=self.db_cfg.pg_host,
            pg_port=self.db_cfg.pg_port,
            timeout_sek=0.25,
        )

    def _ist_online_voll(self) -> bool:
        st = lese_systemstatus(self.siu)
        return bool(st.get("pg_online")) and bool(st.get("netz_online")) and ist_systemstatus_online(self.siu)

    def _ist_pg_online(self) -> bool:
        return bool(lese_systemstatus(self.siu).get("pg_online"))

    def _ist_netz_online(self) -> bool:
        return bool(lese_systemstatus(self.siu).get("netz_online"))

    def _effektiver_netzpfad(self) -> Path:
        if self.siu.pfad_netz and str(self.siu.pfad_netz) != ".":
            return self.siu.pfad_netz
        return _PARENT

    def _anlage1_cache_dir(self) -> Path:
        arbeits_dir = _ermittle_rvg_arbeitsverzeichnis(self.siu, self._effektiver_netzpfad(), _HERE, _PARENT)
        return arbeits_dir / "cache"

    def _akten_daten_ordner(self, az: str) -> Path:
        if "/" in az:
            j, n = az.split("/", 1)
            return self._effektiver_netzpfad() / "Akten" / "Daten" / j.strip() / n.strip()
        return self._effektiver_netzpfad() / "Akten" / "Daten"

    def _schreibe_rvg_debug_log(self, msg: str) -> Path:
        temp_dir = (os.environ.get("TEMP") or os.environ.get("TMP") or "").strip()
        log_p = (Path(temp_dir) if temp_dir else _HERE) / "sirvg_debug.log"
        try:
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            with log_p.open("a", encoding="utf-8") as fh:
                fh.write(f"[{ts}] {msg}\n")
        except Exception:
            pass
        return log_p

    def _lade_akte_und_adresse(self) -> None:
        az = (self.cli.get("az") or "").strip()
        adr_id_str = (self.cli.get("adresse_id") or "").strip()

        if not az:
            self._msg_info(
                "SI RVG - Keine Akte zugeordnet",
                "Eine adressbezogene Rechnung ohne zugeordnete Akte ist nicht zulaessig.\n"
                "Bitte starten Sie SI RVG aus einer geoeffneten Akte mit ausgewaehlter Adresse.",
                kind="error",
            )
            self.root.after(20, self._beenden)
            return

        if "/" in az:
            j_s, n_s = az.split("/", 1)
            self.akte_daten = {
                "az": az,
                "az_jahr": j_s.strip(),
                "az_nr": n_s.strip(),
                "sachbearbeiter": (self.cli.get("sachbearbeiter") or "").strip(),
                "rubrum": (self.cli.get("rubrum") or "").strip(),
                "anlage_dat": "",
            }

        adr_id = int(adr_id_str) if adr_id_str.lstrip("-").isdigit() else 0

        try:
            ak_pg = self.akten_repo.lade_akte_nach_az(az)
            if isinstance(ak_pg, dict) and ak_pg:
                low_ak = {str(k).lower(): v for k, v in ak_pg.items()}
                self.akte_daten["rubrum"] = str(low_ak.get("rubrum") or self.akte_daten.get("rubrum") or "").strip()
                self.akte_daten["sachbearbeiter"] = str(low_ak.get("sachbearbeiter") or self.akte_daten.get("sachbearbeiter") or "").strip()
                self.akte_daten["anlage_dat"] = str(low_ak.get("anlagedat") or low_ak.get("anlage_dat") or "").strip()
                for kat in ("mandant", "gegner", "gerichte", "andere"):
                    for slot in range(1, 10):
                        k_slot = f"{kat}{slot}"
                        try:
                            val_id = int(low_ak.get(k_slot) or 0)
                        except (TypeError, ValueError):
                            val_id = 0
                        if val_id > 0:
                            self.akte_rollen_map[k_slot] = val_id

            if adr_id > 0 and hasattr(self, "adr_repo"):
                pg_adr = self.adr_repo.lade_nach_id(adr_id)
                if isinstance(pg_adr, dict) and pg_adr:
                    self.adresse_daten = dict(pg_adr)
        except Exception:
            pass

        if not self.adresse_daten and adr_id > 0:
            self.adresse_daten = {
                "ID": adr_id,
                "Vorname": "",
                "Name": "",
                "Strasse": "",
                "PLZ": "",
                "Ort": "",
                "EMailGeschäftl": "",
                "EMailPrivat": "",
            }

        if not self.adresse_daten:
            self._msg_info(
                "SI RVG - Adresse nicht gefunden",
                f"Zur Akte {az} konnte keine gueltige Adresse (ID: {adr_id or 'fehlend'}) geladen werden.\n"
                "Eine adressbezogene Rechnung erfordert eine ausgewaehlte Adresse.",
                kind="warn",
            )
            self.root.after(20, self._beenden)
            return

        self.adresse_daten["ID"] = adr_id
        adr_name_anzeige = " ".join(
            p.strip()
            for p in (self.adresse_daten.get("Titel"), self.adresse_daten.get("Vorname"), self.adresse_daten.get("Name"))
            if str(p or "").strip()
        ).strip()
        self.var_kopf_info.set(f"{az} an: {adr_name_anzeige}  |  {self.akte_daten.get('rubrum', '')}")
        self._aktualisiere_spesen_label()

    def _ermittle_aktenzeichen_fuer_empfaenger(self) -> str:
        az = (self.akte_daten.get("az") or "").strip()
        adr = self.adresse_daten or {}
        try:
            adr_id = int(self.cli.get("adresse_id") or adr.get("ID") or 0)
        except (TypeError, ValueError):
            adr_id = 0

        passende_slots: list[tuple[str, int]] = []
        if adr_id > 0 and self.akte_rollen_map:
            for kat_low, kat_display in (("mandant", "Mandant"), ("gegner", "Gegner"), ("gerichte", "Gerichte"), ("andere", "Andere")):
                for slot in range(1, 10):
                    if self.akte_rollen_map.get(f"{kat_low}{slot}") == adr_id:
                        passende_slots.append((kat_display, slot))

        if az and passende_slots:
            try:
                abgleich = AktenMetadatenAbgleich(self.siu, self.db_cfg, netz_pfad=self._effektiver_netzpfad())
                rf_daten = abgleich.lade_rollen_und_form(az)
                beteiligte = rf_daten.get("beteiligte") or {}
                for kat_display, slot in passende_slots:
                    eintrag = beteiligte.get((kat_display.lower(), slot)) or {}
                    zeichen = str(eintrag.get("zeichen") or "").strip()
                    if zeichen and zeichen != "-":
                        return zeichen
            except Exception:
                pass

            if "/" in az:
                j, n = az.split("/", 1)
                akten_siu = self._effektiver_netzpfad() / "Akten" / "Daten" / j.strip() / n.strip() / f"{j.strip()}_{n.strip()}.siu"
                if akten_siu.exists():
                    cp_ak = read_ini_safe(akten_siu)
                    for kat_display, slot in passende_slots:
                        opt_z = f"{slot}z"
                        zeichen = str(get_ini_ci(cp_ak, kat_display, opt_z, "") or "").strip()
                        if not zeichen and kat_display == "Gerichte":
                            zeichen = str(get_ini_ci(cp_ak, "Gericht", opt_z, "") or "").strip()
                        if zeichen and zeichen != "-":
                            return zeichen

        for cand in (self.cli.get("kunde_az"), adr.get("Fremdzeichen"), adr.get("IhrZeichen"), adr.get("Aktenzeichen"), adr.get("KundeAktenzeichen")):
            val = str(cand or "").strip()
            if val and val != "-":
                return val
        return "-"

    def _aktualisiere_spesen_label(self) -> None:
        az = self.akte_daten.get("az", "")
        if "/" not in az:
            self.var_spesen.set("0 Kopien gefertigt - Porto: 0,00 € brutto - 0,00 € netto")
            return
        j, n = az.split("/", 1)
        siu_file = self._effektiver_netzpfad() / "Akten" / "Daten" / j.strip() / n.strip() / f"{j.strip()}_{n.strip()}.siu"
        kopien = "0"
        p_brutto = Decimal("0.00")
        p_netto = Decimal("0.00")
        if siu_file.exists():
            cp = read_ini_safe(siu_file)
            kopien = get_ini_ci(cp, "Spesen", "Kopien", "0") or "0"
            p_brutto = _r2(get_ini_ci(cp, "Spesen", "PortoBrutto", "0"))
            p_netto = _r2(get_ini_ci(cp, "Spesen", "PortoNetto", "0"))
        self.var_spesen.set(
            f"{kopien} Kopien gefertigt - Porto: {_fmt2(p_brutto).replace('.', ',')} € brutto - {_fmt2(p_netto).replace('.', ',')} € netto"
        )

    def _lade_wertgebuehren_tabellen(self) -> None:
        netz = self._effektiver_netzpfad()
        try:
            self.wertgebuehren_json_pfad = _finde_oder_initialisiere_wertgebuehren_json(self.siu, netz, _HERE, _PARENT)
            raw = json.loads(self.wertgebuehren_json_pfad.read_text(encoding="utf-8"))
            self.wertgebuehren_daten = raw if (isinstance(raw, dict) and isinstance(raw.get("fassungen"), dict)) else _default_wertgebuehren_tabellen()
        except Exception:
            self.wertgebuehren_daten = _default_wertgebuehren_tabellen()

    def _lade_baum_und_gebuehren(self) -> None:
        netz = self._effektiver_netzpfad()
        arbeits_dir = _ermittle_rvg_arbeitsverzeichnis(self.siu, netz, _HERE, _PARENT)
        arbeits_pfad = arbeits_dir / "gebuehrenkatalog.json"
        schema_pfad = _finde_gebuehren_schema_json(netz, _HERE, _PARENT)

        self.katalog_json_pfad = arbeits_pfad
        self.katalog_daten = {}
        self.katalog_knoten_map = {}
        self.gebuehren_map = {}
        self.tree_baum.delete(*self.tree_baum.get_children())

        raw: Any = None
        if arbeits_pfad.exists() and arbeits_pfad.is_file():
            try:
                raw = json.loads(arbeits_pfad.read_text(encoding="utf-8"))
            except Exception as exc:
                self._msg_info("Gebuehrenkatalog fehlerhaft", f"Die Arbeitsdatei '{arbeits_pfad}' konnte nicht gelesen werden:\n{exc}", kind="error")
                return
        else:
            vorlage_pfad = _finde_vorlage_gebuehrenkatalog_json(netz, _HERE, _PARENT)
            if vorlage_pfad is None:
                self._msg_info("Gebuehrenkatalog fehlt", "Die Datei 'gebuehrenkatalog.json' wurde weder im Programmordner noch im Netzpfad gefunden.", kind="error")
                return
            try:
                raw = json.loads(vorlage_pfad.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    _schreibe_json_atomar(arbeits_pfad, raw, _HERE, _PARENT)
            except Exception as exc:
                self._msg_info("Gebuehrenkatalog fehlerhaft", f"Die Vorlage '{vorlage_pfad}' konnte nicht gelesen oder initialisiert werden:\n{exc}", kind="error")
                return

        if not isinstance(raw, dict):
            self.katalog_daten = {"schema_version": 1, "wurzeln": []}
        else:
            ok_schema, schema_err = _validiere_katalog_gegen_schema(raw, schema_pfad)
            if not ok_schema:
                self._schreibe_rvg_debug_log(f"Schema-Hinweis beim Laden von {arbeits_pfad}: {schema_err}")
            self.katalog_daten = raw
            try:
                _merge_stats = wiederherstelle_katalog_texte_aus_siu(self.katalog_daten, netz, _HERE)
                if _merge_stats.get("gesetzestext_ergaenzt") or _merge_stats.get("info_ergaenzt"):
                    self._schreibe_rvg_debug_log(f"SIU-Text-Merge: {_merge_stats}")
                    if arbeits_pfad == self.katalog_json_pfad:
                        _schreibe_json_atomar(arbeits_pfad, self.katalog_daten, _HERE, _PARENT)
            except Exception as _merge_exc:
                self._schreibe_rvg_debug_log(f"SIU-Text-Merge Hinweis: {_merge_exc}")

        def _registriere_knoten(node: dict[str, Any]) -> GebuehrenBaumKnoten | None:
            if not isinstance(node, dict) or node.get("aktiv") is False:
                return None
            kid = str(node.get("id") or "").strip()
            if not kid:
                return None
            titel = str(node.get("titel") or kid).strip()
            geb = node.get("gebuehr") if isinstance(node.get("gebuehr"), dict) else {}
            self.katalog_knoten_map[kid] = node
            self.gebuehren_map[kid] = GebuehrenEintrag(
                gebuehren_id=kid,
                art=str(geb.get("art") or "").strip(),
                min_wert=str(geb.get("min") or "").strip(),
                mit_wert=str(geb.get("mit") or "").strip(),
                max_wert=str(geb.get("max") or "").strip(),
                fst_wert=str(geb.get("fst") or "").strip(),
                pv_wert=str(geb.get("pv") or "").strip(),
                gesetzestext=str(geb.get("gesetzestext") or ""),
                info_text=str(node.get("info") or ""),
            )
            kinder_objs = [k_obj for ch in (node.get("children") or []) if (k_obj := _registriere_knoten(ch)) is not None]
            return GebuehrenBaumKnoten(knoten_id=kid, text=titel, kinder=kinder_objs)

        wurzeln = [w_obj for w_raw in (self.katalog_daten.get("wurzeln") or []) if (w_obj := _registriere_knoten(w_raw)) is not None]

        def _insert_knoten(parent_iid: str, knoten: GebuehrenBaumKnoten) -> None:
            iid = knoten.knoten_id if not self.tree_baum.exists(knoten.knoten_id) else f"{knoten.knoten_id}_{id(knoten)}"
            self.tree_baum.insert(parent_iid, tk.END, iid=iid, text=knoten.text, open=False)
            for kind in knoten.kinder:
                _insert_knoten(iid, kind)

        for w in wurzeln:
            _insert_knoten("", w)

        self._schliesse_alle_baumknoten_rekursiv("")
        self.tree_baum.selection_remove(*self.tree_baum.selection())
        for delay_ms in (80, 250, 600):
            try:
                self.root.after(delay_ms, lambda: self._schliesse_alle_baumknoten_rekursiv(""))
            except Exception:
                pass

    def _speichere_katalog_json(self) -> bool:
        netz = self._effektiver_netzpfad()
        if self.katalog_json_pfad is None or _ist_in_geschuetztem_ordner(self.katalog_json_pfad, _HERE, _PARENT):
            self.katalog_json_pfad = _ermittle_rvg_arbeitsverzeichnis(self.siu, netz, _HERE, _PARENT) / "gebuehrenkatalog.json"

        schema_pfad = _finde_gebuehren_schema_json(netz, _HERE, _PARENT)
        ok_schema, schema_err = _validiere_katalog_gegen_schema(self.katalog_daten, schema_pfad)
        if not ok_schema:
            self._msg_info("Schema-Validierung fehlgeschlagen", f"Der Gebuehrenkatalog entspricht nicht 'gebuehrenkatalog.schema.json':\n{schema_err}", kind="error")
            return False

        try:
            _schreibe_json_atomar(self.katalog_json_pfad, self.katalog_daten, _HERE, _PARENT)
            return True
        except Exception as exc:
            self._msg_info("Speicherfehler", f"gebuehrenkatalog.json konnte nicht gespeichert werden:\n{exc}", kind="error")
            return False

    def _on_strg_x(self, event: tk.Event) -> str | None:
        widget = event.widget
        if isinstance(widget, (tk.Text, ttk.Entry, tk.Entry, ttk.Combobox)):
            return None
        self._beenden()
        return "break"

    def _fenster_aufbauen(self) -> None:
        self.root.title(f"SI RVG V{self.version}")
        self.root.minsize(640, 420)
        if self.fenster_x is not None and self.fenster_y is not None:
            self.root.geometry(f"{self.fenster_b}x{self.fenster_h}+{self.fenster_x}+{self.fenster_y}")
        else:
            self.root.geometry(f"{self.fenster_b}x{self.fenster_h}")

        icon_res = get_bundled_resource("rvgrech.ico", extra_dirs=[_HERE, _PARENT / "_icons und design"])
        if os.name == "nt" and icon_res and icon_res.exists():
            try:
                self.root.iconbitmap(default=str(icon_res))
            except tk.TclError:
                pass

        menubar = tk.Menu(self.root)
        m_datei = tk.Menu(menubar, tearoff=0)
        m_datei.add_command(label="Entwurf speichern…", command=self.entwurf_speichern)
        m_datei.add_command(label="Entwurf laden…", command=self.entwurf_laden)
        m_datei.add_separator()
        m_datei.add_command(label="Beenden (Strg+X)", command=self._beenden)
        menubar.add_cascade(label="Datei", menu=m_datei)

        m_einst = tk.Menu(menubar, tearoff=0)
        m_einst.add_command(label="eRech-Profil & Einstellungen…", command=self.dialog_einstellungen)
        menubar.add_cascade(label="Einstellungen", menu=m_einst)

        menubar.add_command(label="?", command=self._oeffne_standardhilfe)
        self.root.config(menu=menubar)
        self.root.bind("<F1>", lambda _e: self._oeffne_standardhilfe())
        self.root.bind("<Control-x>", self._on_strg_x, add="+")
        self.root.bind("<Control-X>", self._on_strg_x, add="+")

        self._wende_schrift_auf_ui_an()

        act_bar = ttk.Frame(self.root, padding=(10, 6))
        act_bar.pack(side=tk.BOTTOM, fill=tk.X)

        ttk.Button(act_bar, text="R ohne Nr.", command=self.rechnung_ohne_nr_erstellen).pack(side=tk.LEFT, padx=2)
        self.btn_erech_mit_nr = ttk.Button(act_bar, text="eR mit Nr.", command=self.rechnung_mit_nr_an_erech)
        self.btn_erech_mit_nr.pack(side=tk.LEFT, padx=2)
        ttk.Button(act_bar, text="Clipboard", command=self.in_zwischenablage_kopieren).pack(side=tk.LEFT, padx=2)
        ttk.Button(act_bar, text="§", width=4, command=self._oeffne_standardhilfe).pack(side=tk.LEFT, padx=2)
        ttk.Button(act_bar, text="speichern", command=self.entwurf_speichern).pack(side=tk.LEFT, padx=2)
        ttk.Button(act_bar, text="laden", command=self.entwurf_laden).pack(side=tk.LEFT, padx=2)
        ttk.Button(act_bar, text="schliessen", command=self._beenden).pack(side=tk.RIGHT, padx=2)

        top = ttk.Frame(self.root, padding=(10, 6))
        top.pack(side=tk.TOP, fill=tk.X)

        self.var_kopf_info = tk.StringVar(value="")
        ttk.Label(top, textvariable=self.var_kopf_info, font=(self.schrift_art, self.schrift_groesse + 1, "bold")).pack(side=tk.LEFT)

        ttk.Label(top, text="Streitwert in €:").pack(side=tk.RIGHT, padx=(8, 4))
        self.var_streitwert = tk.StringVar(value="0,00")
        ttk.Entry(top, textvariable=self.var_streitwert, width=14, justify=tk.RIGHT).pack(side=tk.RIGHT)

        self.var_pkh = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="PKH / PV", variable=self.var_pkh).pack(side=tk.RIGHT, padx=(8, 4))

        self.var_spesen = tk.StringVar(value="")
        lbl_spesen = tk.Label(top, textvariable=self.var_spesen, background="#e0f2fe", foreground="#0f172a", padx=8, pady=2)
        lbl_spesen.pack(side=tk.TOP, fill=tk.X, padx=10, pady=(2, 4))

        self.paned_main = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        self.paned_main.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        left_frm = ttk.Frame(self.paned_main, width=self.baum_breite)
        self.tree_baum = ttk.Treeview(left_frm, show="tree", selectmode="browse")
        sb_tree = ttk.Scrollbar(left_frm, orient=tk.VERTICAL, command=self.tree_baum.yview)
        self.tree_baum.configure(yscrollcommand=sb_tree.set)
        self.tree_baum.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb_tree.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree_baum.bind("<<TreeviewSelect>>", self._on_baum_auswahl)
        self.tree_baum.bind("<Button-1>", self._on_baum_mausklick)
        self.tree_baum.bind("<Double-Button-1>", self._on_baum_doppelklick)
        self.tree_baum.bind("<Button-3>", self._on_baum_rechtsklick)
        self.paned_main.add(left_frm, weight=1)

        self.right_pane = ttk.PanedWindow(self.paned_main, orient=tk.VERTICAL)
        self.paned_main.add(self.right_pane, weight=3)

        def _setze_trenner_positionen() -> None:
            try:
                if self.paned_main.winfo_exists() and self.baum_breite >= 160:
                    self.paned_main.sashpos(0, int(self.baum_breite))
            except Exception:
                pass
            try:
                if hasattr(self, "right_pane") and self.right_pane.winfo_exists():
                    th = self.trenner_hoehe if self.trenner_hoehe is not None else max(90, int(self.fenster_h * 0.3))
                    if th >= 40:
                        self.right_pane.sashpos(0, int(th))
            except Exception:
                pass

        self.root.after(60, _setze_trenner_positionen)
        self.root.after(180, _setze_trenner_positionen)

        top_right = ttk.Frame(self.right_pane)
        top_right.columnconfigure(0, weight=1)
        top_right.rowconfigure(0, weight=1)

        self.txt_gesetz = tk.Text(top_right, wrap="word", height=7, font=(self.schrift_art, self.schrift_groesse), state="disabled", background="#f8fafc")
        self.txt_gesetz.grid(row=0, column=0, sticky="nsew")

        btn_ges_bar = ttk.Frame(top_right)
        btn_ges_bar.grid(row=1, column=0, sticky="ew", pady=(4, 2))
        self.btn_edit_gesetz = ttk.Button(btn_ges_bar, text="§ Gebuehr / Gesetzestext", command=self.dialog_gesetzestext_bearbeiten)
        self.btn_edit_gesetz.pack(side=tk.LEFT, padx=2)
        self.btn_edit_info = ttk.Button(btn_ges_bar, text="ℹ Anmerkung", command=self.dialog_info_bearbeiten)
        self.btn_edit_info.pack(side=tk.LEFT, padx=2)
        self.btn_gesetz_web = ttk.Button(
            btn_ges_bar,
            text="🌐 VV-Text (Web)",
            command=self.dialog_vv_anlage1_anzeigen,
            state="disabled",
        )
        self.btn_gesetz_web.pack(side=tk.LEFT, padx=2)
        self.right_pane.add(top_right, weight=1)

        bot_right = ttk.Frame(self.right_pane)
        bot_right.columnconfigure(0, weight=1)
        bot_right.rowconfigure(0, weight=1)

        cols = tuple(cid for cid, _, _, _ in LISTE_SPALTEN_DEFAULTS)
        self.tree_liste = ttk.Treeview(bot_right, columns=cols, show="headings", selectmode="browse")
        for cid, h_txt, def_w, anc in LISTE_SPALTEN_DEFAULTS:
            w_px = max(40, int(self.spalten_breiten.get(cid, def_w)))
            self.tree_liste.heading(cid, text=h_txt)
            self.tree_liste.column(cid, width=w_px, minwidth=40, stretch=False, anchor=anc)
        self.tree_liste.grid(row=0, column=0, sticky="nsew")
        self.tree_liste.bind("<Double-Button-1>", self._on_liste_doppelklick)
        self.tree_liste.bind("<Button-3>", self._on_liste_kontextmenue)
        self.tree_liste.bind("<ButtonRelease-1>", lambda _e: self._speichere_sirvg_lokal_konfig(), add="+")

        sum_bar = ttk.Frame(bot_right)
        sum_bar.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.var_zs = tk.StringVar(value="Zwischensumme -> Gebuehren: 0,00 | Auslagen: 0,00 | USt: 0,00")
        self.var_summe = tk.StringVar(value="Rechnungsbetrag: 0,00 €")
        ttk.Label(sum_bar, textvariable=self.var_zs, font=("Consolas", self.schrift_groesse)).pack(side=tk.LEFT)
        ttk.Label(sum_bar, textvariable=self.var_summe, font=(self.schrift_art, self.schrift_groesse + 1, "bold")).pack(side=tk.RIGHT)

        self.right_pane.add(bot_right, weight=2)

        def _on_root_configure(event: tk.Event) -> None:
            if event.widget is self.root and self.root.state() != "iconic":
                if int(event.width) >= 600 and int(event.height) >= 420:
                    self.fenster_b = int(event.width)
                    self.fenster_h = int(event.height)
                if int(event.x) > -3000 and int(event.y) > -3000:
                    self.fenster_x = int(event.x)
                    self.fenster_y = int(event.y)

        self.root.bind("<Configure>", _on_root_configure, add="+")
        self.root.protocol("WM_DELETE_WINDOW", self._beenden)

    def _schliesse_alle_baumknoten_rekursiv(self, parent_id: str = "") -> None:
        if not hasattr(self, "tree_baum") or not self.tree_baum.winfo_exists():
            return
        try:
            for child_id in self.tree_baum.get_children(parent_id):
                self.tree_baum.item(child_id, open=False)
                self._schliesse_alle_baumknoten_rekursiv(child_id)
        except Exception:
            pass

    def _on_baum_mausklick(self, event: tk.Event) -> str | None:
        if not hasattr(self, "tree_baum") or not self.tree_baum.winfo_exists():
            return None
        iid = self.tree_baum.identify_row(event.y)
        if not iid:
            return None
        elem = self.tree_baum.identify("element", event.x, event.y)
        self.tree_baum.selection_set(iid)
        self.tree_baum.focus(iid)
        if elem == "indicator" and self.tree_baum.get_children(iid):
            aktuell_offen = bool(self.tree_baum.item(iid, "open"))
            self.tree_baum.item(iid, open=not aktuell_offen)
            return "break"
        return None

    def _on_baum_rechtsklick(self, event: tk.Event) -> None:
        if not hasattr(self, "tree_baum") or not self.tree_baum.winfo_exists():
            return
        iid = self.tree_baum.identify_row(event.y)
        if iid:
            self.tree_baum.selection_set(iid)
            self.tree_baum.focus(iid)
            self._on_baum_auswahl()
        if self.katalog_json_pfad is None:
            return
        menu = tk.Menu(self.root, tearoff=0)
        if iid and self.aktuell_gebuehren_id:
            menu.add_command(label="Gebuehr / Knoten bearbeiten…", command=self.dialog_knoten_bearbeiten)
            menu.add_command(label="Anmerkung bearbeiten…", command=self.dialog_info_bearbeiten)
            if extrahiere_vv_nummer(self.aktuell_gebuehren_id, self.aktuell_gebuehren_text):
                menu.add_command(label="VV-Text (Anlage 1 / Web)…", command=self.dialog_vv_anlage1_anzeigen)
            menu.add_separator()
            menu.add_command(label="Neuer Unterknoten…", command=lambda: self.dialog_neuer_knoten(self.aktuell_gebuehren_id))
            menu.add_command(label="Nach oben verschieben", command=lambda: self._verschiebe_knoten_im_katalog(-1))
            menu.add_command(label="Nach unten verschieben", command=lambda: self._verschiebe_knoten_im_katalog(1))
            menu.add_separator()
            menu.add_command(label="Knoten deaktivieren (ausblenden)", command=self._deaktiviere_aktuellen_knoten)
        else:
            menu.add_command(label="Neue Wurzelgruppe anlegen…", command=lambda: self.dialog_neuer_knoten(None))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _on_baum_auswahl(self, _event=None) -> None:
        sel = self.tree_baum.selection()
        if not sel:
            return
        iid = sel[0]
        geb_id = iid.split("_", 1)[0] if "_" in iid and iid not in self.gebuehren_map else iid
        text_baum = self.tree_baum.item(iid, "text") or ""

        self.aktuell_gebuehren_id = geb_id
        self.aktuell_gebuehren_text = text_baum

        vv_nr = extrahiere_vv_nummer(geb_id, text_baum)
        if hasattr(self, "btn_gesetz_web") and self.btn_gesetz_web.winfo_exists():
            self.btn_gesetz_web.configure(state="normal" if vv_nr else "disabled")

        eintrag = self.gebuehren_map.get(geb_id) or GebuehrenEintrag(gebuehren_id=geb_id)
        self.gesetzes_text = eintrag.gesetzestext
        self.gebuehren_info_text = eintrag.info_text

        anzeige = self.gesetzes_text
        if self.gebuehren_info_text.strip():
            anzeige = f"{anzeige}\n\n-----Anmerkung:\n{self.gebuehren_info_text}".strip()
            self.btn_edit_info.configure(text="ℹ Anmerkung aendern")
        else:
            self.btn_edit_info.configure(text="ℹ Anmerkung")

        self.txt_gesetz.configure(state="normal")
        self.txt_gesetz.delete("1.0", tk.END)
        self.txt_gesetz.insert("1.0", anzeige)
        self.txt_gesetz.configure(state="disabled")

    def dialog_vv_anlage1_anzeigen(self) -> None:
        """Zeigt den Auszug aus dem lokalen Cache von RVG Anlage 1 (inkl. manueller Aktualisierung)."""
        gid = self.aktuell_gebuehren_id
        titel = self.aktuell_gebuehren_text
        vv_nr = extrahiere_vv_nummer(gid, titel)
        if not vv_nr:
            self._msg_info(
                "SI RVG - Keine VV-Nummer",
                "Fuer den ausgewaehlten Katalogeintrag konnte keine VV-Gebuehrennummer ermittelt werden.",
                kind="warn",
            )
            return

        cache_dir = self._anlage1_cache_dir()
        dlg = tk.Toplevel(self.root)
        dlg.title(f"SI RVG - Anlage 1 RVG (Nr. {vv_nr})")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 780, 560)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(2, weight=1)

        var_meta = tk.StringVar(value="")
        var_warn = tk.StringVar(value="")
        var_ersetzen = tk.BooleanVar(value=False)
        aktueller_auszug: dict[str, Anlage1Auszug | None] = {"val": None}

        ttk.Label(
            frm,
            textvariable=var_meta,
            font=(self.schrift_art, self.schrift_groesse, "bold"),
        ).grid(row=0, column=0, sticky="w", pady=(0, 2))

        lbl_warn = ttk.Label(
            frm,
            textvariable=var_warn,
            foreground="#b45309",
            wraplength=740,
            justify=tk.LEFT,
            font=(self.schrift_art, max(8, self.schrift_groesse - 1)),
        )
        lbl_warn.grid(row=1, column=0, sticky="w", pady=(0, 6))

        txt_frame = ttk.Frame(frm)
        txt_frame.grid(row=2, column=0, sticky="nsew")
        txt_frame.columnconfigure(0, weight=1)
        txt_frame.rowconfigure(0, weight=1)

        txt = tk.Text(
            txt_frame,
            wrap="word",
            font=(self.schrift_art, self.schrift_groesse),
            background="#f8fafc",
            state="disabled",
        )
        sb = ttk.Scrollbar(txt_frame, orient=tk.VERTICAL, command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")

        opt_bar = ttk.Frame(frm)
        opt_bar.grid(row=3, column=0, sticky="ew", pady=(6, 2))
        ttk.Checkbutton(
            opt_bar,
            text="Bestehenden Gesetzestext ersetzen (Standard: als Block anhängen)",
            variable=var_ersetzen,
        ).pack(side=tk.LEFT)

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=4, column=0, sticky="ew", pady=(6, 0))

        def _render() -> None:
            auszug = lese_anlage1_auszug_aus_cache(cache_dir, gid, titel)
            aktueller_auszug["val"] = auszug
            stand_txt = auszug.cache_stand or "kein Cache"
            var_meta.set(f"VV-Nr. {auszug.nummer or vv_nr}  |  Stand: {stand_txt}  |  Quelle: {auszug.quelle_url}")
            var_warn.set(auszug.warnung or "")
            txt.configure(state="normal")
            txt.delete("1.0", tk.END)
            if auszug.gefunden and auszug.text:
                txt.insert("1.0", auszug.text)
            elif auszug.warnung:
                txt.insert("1.0", auszug.warnung)
            txt.configure(state="disabled")
            btn_uebernehmen.configure(state="normal" if (auszug.gefunden and auszug.text and self.katalog_json_pfad is not None) else "disabled")
            btn_copy.configure(state="normal" if (auszug.gefunden and auszug.text) else "disabled")

        def _cache_aktualisieren() -> None:
            if not self._msg_ja_nein(
                "Cache aktualisieren",
                f"Soll '{RVG_ANLAGE1_URL}' jetzt heruntergeladen und lokal zwischengespeichert werden?",
            ):
                return
            ok, msg, _pfad, _stand = aktualisiere_anlage1_cache(cache_dir)
            if ok:
                self._msg_info("SI RVG - Cache aktualisiert", msg, kind="info")
            else:
                self._msg_info("SI RVG - Cache-Aktualisierung fehlgeschlagen", msg, kind="warn")
            _render()

        def _in_zwischenablage() -> None:
            auszug = aktueller_auszug["val"]
            if auszug is None or not auszug.text:
                return
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(auszug.text)
                self._msg_info("SI RVG", "Auszug wurde in die Zwischenablage kopiert.", kind="info")
            except Exception as exc:
                self._msg_info("SI RVG", f"Kopieren fehlgeschlagen: {exc}", kind="warn")

        def _im_browser() -> None:
            url = baue_rvg_anlage1_url(gid, titel)
            try:
                webbrowser.open(url)
            except Exception as exc:
                self._msg_info("SI RVG", f"Browser konnte nicht geoeffnet werden: {exc}", kind="warn")

        def _in_katalog_uebernehmen() -> None:
            auszug = aktueller_auszug["val"]
            if auszug is None or not auszug.gefunden or not auszug.text:
                return
            node = self.katalog_knoten_map.get(gid)
            if node is None:
                self._msg_info("SI RVG", "Katalogknoten nicht gefunden.", kind="warn")
                return
            geb = node.setdefault("gebuehr", {})
            alt_text = str(geb.get("gesetzestext") or "")
            neu_text, geaendert = haenge_anlage1_block_an(alt_text, auszug, ersetzen=bool(var_ersetzen.get()))
            if not geaendert:
                self._msg_info(
                    "SI RVG",
                    "Dieser Anlage-1-Stand ist bereits im Gesetzestext des Arbeits-Katalogs vorhanden.",
                    kind="info",
                )
                return
            geb["gesetzestext"] = neu_text
            if not self._speichere_katalog_json():
                return
            gid_merk = gid
            self._lade_baum_und_gebuehren()
            if self.tree_baum.exists(gid_merk):
                self.tree_baum.selection_set(gid_merk)
                self.tree_baum.see(gid_merk)
            self._on_baum_auswahl()
            self._msg_info("SI RVG", "Auszug wurde in die Arbeitskopie von gebuehrenkatalog.json uebernommen.", kind="info")

        ttk.Button(btn_bar, text="Cache aktualisieren", command=_cache_aktualisieren).pack(side=tk.LEFT, padx=2)
        btn_copy = ttk.Button(btn_bar, text="In Zwischenablage", command=_in_zwischenablage)
        btn_copy.pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Im Browser öffnen", command=_im_browser).pack(side=tk.LEFT, padx=2)
        btn_uebernehmen = ttk.Button(btn_bar, text="In Arbeits-Katalog übernehmen", command=_in_katalog_uebernehmen)
        btn_uebernehmen.pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT, padx=2)

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        _render()

    def dialog_gesetzestext_bearbeiten(self) -> None:
        if self.aktuell_gebuehren_id:
            self.dialog_knoten_bearbeiten()

    def dialog_info_bearbeiten(self) -> None:
        dialog_info_bearbeiten(self)

    def dialog_knoten_bearbeiten(self) -> None:
        dialog_knoten_bearbeiten(self)

    def dialog_neuer_knoten(self, parent_id: str | None) -> None:
        if self.katalog_json_pfad is None:
            return
        neue_id = self._frage_text_zentriert("Neuer Katalogeintrag", "Eindeutige ID fuer den neuen Eintrag (z. B. vv2300aR25 oder GruppeR25):")
        if not neue_id:
            return
        neue_id = neue_id.strip()
        if neue_id in self.katalog_knoten_map:
            self._msg_info("ID vergeben", f"Die ID '{neue_id}' existiert bereits im Katalog.", kind="warn")
            return
        neuer_titel = self._frage_text_zentriert("Titel", "Anzeigetext im Gebuehrenbaum:", initial=neue_id)
        if not neuer_titel:
            return
        neuer_eintrag: dict[str, Any] = {
            "id": neue_id,
            "titel": neuer_titel.strip(),
            "aktiv": True,
            "gebuehr": {"art": "W25" if neue_id.lower().startswith("vv") else None, "min": None, "mit": None, "max": None, "pv": None, "fst": None, "gesetzestext": ""},
            "info": "",
            "children": [],
        }
        if parent_id and parent_id in self.katalog_knoten_map:
            self.katalog_knoten_map[parent_id].setdefault("children", []).append(neuer_eintrag)
        else:
            self.katalog_daten.setdefault("wurzeln", []).append(neuer_eintrag)
        if not self._speichere_katalog_json():
            return
        self._lade_baum_und_gebuehren()
        if self.tree_baum.exists(neue_id):
            self.tree_baum.selection_set(neue_id)
            self.tree_baum.see(neue_id)
        self._on_baum_auswahl()
        self.dialog_knoten_bearbeiten()

    def _finde_liste_und_index(self, ziel_id: str, liste: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int] | None:
        for idx, item in enumerate(liste):
            if str(item.get("id") or "") == ziel_id:
                return liste, idx
            sub = self._finde_liste_und_index(ziel_id, item.get("children") or [])
            if sub is not None:
                return sub
        return None

    def _verschiebe_knoten_im_katalog(self, richtung: int) -> None:
        if not self.aktuell_gebuehren_id or self.katalog_json_pfad is None:
            return
        treffer = self._finde_liste_und_index(self.aktuell_gebuehren_id, self.katalog_daten.get("wurzeln") or [])
        if treffer is None:
            return
        liste, idx = treffer
        neu_idx = idx + richtung
        if not (0 <= neu_idx < len(liste)):
            return
        liste[idx], liste[neu_idx] = liste[neu_idx], liste[idx]
        if not self._speichere_katalog_json():
            return
        gid_merk = self.aktuell_gebuehren_id
        self._lade_baum_und_gebuehren()
        if self.tree_baum.exists(gid_merk):
            self.tree_baum.selection_set(gid_merk)
            self.tree_baum.see(gid_merk)

    def _deaktiviere_aktuellen_knoten(self) -> None:
        if not self.aktuell_gebuehren_id or self.katalog_json_pfad is None:
            return
        node = self.katalog_knoten_map.get(self.aktuell_gebuehren_id)
        if node is None:
            return
        if not self._msg_ja_nein("Knoten deaktivieren", f"Soll '{node.get('titel', self.aktuell_gebuehren_id)}' ausgeblendet (aktiv=false) werden?"):
            return
        node["aktiv"] = False
        if self._speichere_katalog_json():
            self._lade_baum_und_gebuehren()

    def _on_baum_doppelklick(self, _event=None) -> str | None:
        self._on_baum_auswahl()
        gid = self.aktuell_gebuehren_id
        if not gid:
            return None
        eintrag = self.gebuehren_map.get(gid)
        if eintrag is None:
            return None
        art = (eintrag.art or "").strip()
        if not art:
            if gid.lower().startswith("vv"):
                self._msg_info("PROGRAMMFEHLER", f"Die Gebuehrenart '{art}' ist unbekannt!\nBitte pruefen Sie den Gebuehrenschluessel!", kind="warn")
            return None
        self._dialog_gebuehr_erfassen(eintrag)
        return None

    def _berechne_wertgebuehr_einzel(self, art_low: str, streitwert: Decimal, pkh: bool) -> Decimal:
        fassung = ART_ZU_FASSUNG.get(art_low, "R25")
        return _rvg_katalog.berechne_wertgebuehr_aus_json(self.wertgebuehren_daten, fassung, streitwert, pkh=pkh)

    def _dialog_gebuehr_erfassen(self, eintrag: GebuehrenEintrag) -> None:
        dialog_gebuehr_erfassen(self, eintrag, _HERE)

    def _summen_neu_berechnen(self) -> None:
        g_sum = sum((_d(row[3] if len(row) > 3 else "0") for row in self.positionen), Decimal("0.00"))
        a_sum = sum((_d(row[4] if len(row) > 4 else "0") for row in self.positionen), Decimal("0.00"))
        u_sum = sum((_d(row[6] if len(row) > 6 else "0") for row in self.positionen), Decimal("0.00"))
        self.summe_gebuehren = _r2(g_sum)
        self.summe_auslagen = _r2(a_sum)
        self.summe_ust = _r2(u_sum)
        self.summe_gesamt = _r2(self.summe_gebuehren + self.summe_auslagen + self.summe_ust)
        self.var_zs.set(
            f"Zwischensumme -> Gebuehren: {_fmt2(self.summe_gebuehren).replace('.', ',')} | "
            f"Auslagen: {_fmt2(self.summe_auslagen).replace('.', ',')} | "
            f"USt: {_fmt2(self.summe_ust).replace('.', ',')}"
        )
        self.var_summe.set(f"Rechnungsbetrag: {_fmt2(self.summe_gesamt).replace('.', ',')} €")

    def _liste_rendern(self) -> None:
        self.tree_liste.delete(*self.tree_liste.get_children())
        for idx, row in enumerate(self.positionen, start=1):
            self.tree_liste.insert("", tk.END, iid=str(idx), values=tuple(row[:7]))

    def _dialog_position_bearbeiten(self, row_id: str) -> None:
        dialog_position_bearbeiten(self, row_id)

    def _oeffne_liste_menue(self, event: tk.Event) -> None:
        row_id = self.tree_liste.identify_row(event.y)
        if not row_id:
            return
        self.tree_liste.selection_set(row_id)
        self.tree_liste.focus(row_id)
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Bearbeiten", command=lambda r=row_id: self._dialog_position_bearbeiten(r))
        menu.add_separator()
        menu.add_command(label="Nach oben", command=lambda r=row_id: self._zeile_verschieben(r, -1))
        menu.add_command(label="Nach unten", command=lambda r=row_id: self._zeile_verschieben(r, 1))
        menu.add_command(label="LOESCHEN", command=lambda r=row_id: self._zeile_loeschen(r))
        menu.add_separator()
        menu.add_command(label="Abbruch", command=menu.unpost)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _on_liste_kontextmenue(self, event: tk.Event) -> None:
        self._oeffne_liste_menue(event)

    def _on_liste_doppelklick(self, event: tk.Event) -> None:
        row_id = self.tree_liste.identify_row(event.y)
        if not row_id:
            return
        self.tree_liste.selection_set(row_id)
        self.tree_liste.focus(row_id)
        self._dialog_position_bearbeiten(row_id)

    def _zeile_verschieben(self, row_id: str, richtung: int) -> None:
        try:
            idx = int(row_id) - 1
        except ValueError:
            return
        neu_idx = idx + richtung
        if 0 <= idx < len(self.positionen) and 0 <= neu_idx < len(self.positionen):
            self.positionen[idx], self.positionen[neu_idx] = self.positionen[neu_idx], self.positionen[idx]
            self._summen_neu_berechnen()
            self._liste_rendern()
            ziel_iid = str(neu_idx + 1)
            if self.tree_liste.exists(ziel_iid):
                self.tree_liste.selection_set(ziel_iid)
                self.tree_liste.focus(ziel_iid)
                self.tree_liste.see(ziel_iid)

    def _zeile_loeschen(self, row_id: str) -> None:
        idx = int(row_id) - 1
        if 0 <= idx < len(self.positionen):
            self.positionen.pop(idx)
            self._summen_neu_berechnen()
            self._liste_rendern()

    def entwurf_speichern(self) -> None:
        entwurf_speichern(self)

    def entwurf_laden(self) -> None:
        entwurf_laden(self)

    def in_zwischenablage_kopieren(self) -> None:
        in_zwischenablage_kopieren(self)

    def rechnung_ohne_nr_erstellen(self) -> None:
        rechnung_ohne_nr_erstellen(self)

    def rechnung_mit_nr_an_erech(self) -> None:
        rechnung_mit_nr_an_erech(self, _HERE, _PARENT)

    def dialog_einstellungen(self) -> None:
        dialog_einstellungen(self, _HERE)

    def _aktiviere_aktes_fenster(self) -> None:
        try:
            cp = read_ini_safe(self.siu.lokal_siu_path)
            if not cp.has_section(SEKTION_SIRVG):
                cp.add_section(SEKTION_SIRVG)
            cp.set(SEKTION_SIRVG, "LetztesSchliessenTs", f"{time.time():.6f}")
            write_ini_cp1252(self.siu.lokal_siu_path, cp)
        except Exception:
            pass

        if os.name == "nt":
            try:
                user32 = ctypes.windll.user32
                enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
                buf = ctypes.create_unicode_buffer(512)
                mein_hwnd = int(self.root.winfo_id()) if self.root.winfo_exists() else 0

                def _cb(hwnd, _lparam):
                    if not hwnd or int(hwnd) == mein_hwnd:
                        return True
                    if not user32.IsWindowVisible(hwnd):
                        return True
                    user32.GetWindowTextW(hwnd, buf, 512)
                    title = (buf.value or "").strip()
                    if title.startswith("SokoIurAkte:"):
                        user32.ShowWindow(hwnd, 9)
                        user32.BringWindowToTop(hwnd)
                        user32.SetForegroundWindow(hwnd)
                        return False
                    return True

                user32.EnumWindows(enum_proc(_cb), 0)
            except Exception:
                pass

    def _beenden(self) -> None:
        try:
            if self.root.winfo_exists() and self.root.state() != "iconic":
                self.root.update_idletasks()
                self.fenster_x = int(self.root.winfo_x())
                self.fenster_y = int(self.root.winfo_y())
                self.fenster_b = max(600, int(self.root.winfo_width()))
                self.fenster_h = max(420, int(self.root.winfo_height()))
                self._speichere_sirvg_lokal_konfig()
        except Exception:
            pass
        if self.root.winfo_exists():
            self.root.destroy()
        try:
            self._aktiviere_aktes_fenster()
        except Exception:
            pass


def main() -> None:
    cli_params = _parse_cli_cmdline(sys.argv[1:])
    root = tk.Tk()
    SiRvgApp(root, cli_params=cli_params, version=APP_VERSION)
    root.mainloop()


if __name__ == "__main__":
    main()
