# -*- coding: utf-8 -*-
r"""
SI FiBu (fibu.py) - Finanzbuchhaltung fuer SokoIur.
Arbeitet ausschliesslich mit PostgreSQL und dem lokalen SQLite-Offlinespiegel
(keine .mdb-Datenbanken). Liest/schreibt Online/Offline ausschliesslich ueber
den Systemstatus (systemstatus.json), speichert lokale Einstellungen unter
[sifibu] in lokal.siu und enthaelt die untere Online/Offline-Statusanzeige.
"""
from __future__ import annotations

import calendar
import os
import platform
import re
import subprocess
import sys
import tkinter as tk
import webbrowser
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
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
    SiuManager,
    datum_zu_cx_serial,
    detect_and_decode,
    format_de_betrag,
    get_bundled_resource,
    get_ini_ci,
    get_int_flexible,
    lade_db_config_aus_siu,
    lese_akte_version,
    lese_systemstatus,
    parse_cx_serial_datum,
    parse_datum_flexibel,
    pruefe_netz_und_postgres_status,
    read_ini_safe,
    sync_pending_aktenkonto_to_postgres,
    write_ini_cp1252,
    write_text_cp1252,
)
from si_core.siu_io import ist_systemstatus_online, setze_systemstatus_online
from si_core.fibu_repo import (
    buche_aktenkonto_postgres,
    lade_konto_buchungen_postgres_mit_cache,
    loesche_aktenkonto_buchung_postgres,
    parse_konten_zeilen,
)

try:
    from si_core.siu_io import zentriere_fenster_ueber_parent as _si_zentriere_fenster
except ImportError:
    _si_zentriere_fenster = None

try:
    from version import __version__ as _LOCAL_VERSION
    from version import __date__ as _LOCAL_DATE
except ImportError:
    _LOCAL_VERSION = ""
    _LOCAL_DATE = ""


def _ermittle_version() -> tuple[str, str]:
    ver_info = lese_akte_version(akte_pfad_hint=Path(__file__).resolve().parent)
    ver = str(ver_info.get("version") or _LOCAL_VERSION or "1.000001").strip().lstrip("Vv")
    stand = str(ver_info.get("date") or _LOCAL_DATE or datetime.now().strftime("%d.%m.%Y")).strip()
    return ver, stand


APP_VERSION, APP_DATE = _ermittle_version()


def _round2_dec(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _vormonat_zeitraum(ref_datum: date | None = None) -> tuple[date, date]:
    """Liefert (erster_tag_vormonat, letzter_tag_vormonat) für ref_datum (Standard: heute)."""
    basis = ref_datum or date.today()
    if basis.month == 1:
        jahr = basis.year - 1
        monat = 12
    else:
        jahr = basis.year
        monat = basis.month - 1
    letzter_tag = calendar.monthrange(jahr, monat)[1]
    return date(jahr, monat, 1), date(jahr, monat, letzter_tag)


def _platziere_dialog_im_hauptfenster(dialog: tk.Toplevel, parent: tk.Misc) -> None:
    """Positioniert einen Toplevel-Dialog zentriert im Bereich des Haupt-/Elternfensters."""
    if _si_zentriere_fenster is not None:
        _si_zentriere_fenster(dialog, parent)
        return
    try:
        dialog.update_idletasks()
        dw = int(dialog.winfo_reqwidth() or dialog.winfo_width() or 320)
        dh = int(dialog.winfo_reqheight() or dialog.winfo_height() or 200)
        pw = int(parent.winfo_width())
        ph = int(parent.winfo_height())
        px = int(parent.winfo_rootx())
        py = int(parent.winfo_rooty())
        if pw > 1 and ph > 1:
            x = px + (pw - dw) // 2
            y = py + (ph - dh) // 2
        else:
            x = (dialog.winfo_screenwidth() - dw) // 2
            y = (dialog.winfo_screenheight() - dh) // 2
        dialog.geometry(f"{dw}x{dh}+{x}+{y}")
        dialog.lift()
    except Exception:
        pass


def parse_fibu_datum(raw_str: str) -> date | None:
    """
    Akzeptiert ddmmyy, dd.mm.yy, dd.mm.yyyy sowie dd,mm,yyyy / dd,mm,yy.
    Gibt bei ungültiger oder leerer Eingabe None zurück.
    """
    s = (raw_str or "").strip()
    if not s:
        return None

    def _expand_yy(yy: int) -> int:
        return 2000 + yy if yy <= 79 else 1900 + yy

    if re.fullmatch(r"\d{6}", s):
        dd = int(s[0:2])
        mm = int(s[2:4])
        yy = _expand_yy(int(s[4:6]))
        try:
            return date(yy, mm, dd)
        except ValueError:
            return None

    m = re.fullmatch(r"(\d{1,2})[.,](\d{1,2})[.,](\d{2}|\d{4})", s)
    if m:
        dd = int(m.group(1))
        mm = int(m.group(2))
        yr_raw = m.group(3)
        yy = _expand_yy(int(yr_raw)) if len(yr_raw) == 2 else int(yr_raw)
        try:
            return date(yy, mm, dd)
        except ValueError:
            return None

    dt, _ = parse_cx_serial_datum(s)
    if dt is not None:
        return dt.date()
    return None


def parse_geld_betrag(raw_str: str) -> Decimal | None:
    """
    Akzeptiert Geldeingaben mit Komma (n,nn) wie auch Punkt (n.nn)
    (inkl. optionalem Tausendertrenner und '€').
    Gibt bei ungültiger oder leerer Eingabe None zurück.
    """
    s = (raw_str or "").strip().replace("€", "").replace(" ", "")
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        val = Decimal(s)
        if not val.is_finite():
            return None
        return _round2_dec(val)
    except InvalidOperation:
        return None


def _encode_rtf_cp1252(text: str) -> str:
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


def _extr_kontonr_aus_zeile(zeile: str) -> int | None:
    t = (zeile or "").strip()
    if not t:
        return None
    erstes = t.split()[0].strip()
    if erstes.isdigit():
        return int(erstes)
    return None


class SokoIurFiBuApp:
    SEKTION_LOKAL = "sifibu"
    HELP_REL_PATH = "html/SokoIur_Akte_Hilfe.html"
    HELP_FILENAME = "SokoIur_Akte_Hilfe.html"
    CHANGELOG_REL_PATH = "html/changelog.html"
    CHANGELOG_FILENAME = "changelog.html"

    COLUMNS: list[tuple[str, str, int, str]] = [
        ("datum", "Datum", 84, "center"),
        ("betrag", "Betrag", 95, "e"),
        ("netto", "Netto", 95, "e"),
        ("steuer", "Steuer", 85, "e"),
        ("ust", "USt", 56, "e"),
        ("kto", "Kto", 64, "e"),
        ("gkto", "GKto", 64, "e"),
        ("text", "Text", 300, "w"),
        ("az", "Az", 74, "center"),
        ("sb", "Sachbearb", 105, "w"),
        ("rgnr", "RgNr", 85, "w"),
        ("id", "ID", 64, "e"),
    ]

    def __init__(self, root: tk.Tk, version: str = APP_VERSION, stand_datum: str = APP_DATE) -> None:
        self.root = root
        ver_akt, stand_akt = _ermittle_version()
        self.version = (version or ver_akt).lstrip("Vv")
        self.stand_datum = stand_datum or stand_akt

        self.siu = SiuManager()
        self.db_cfg: DbConfig = DbConfig(backend="postgres", mdb_spiegel_aktiv=False)

        self.fenster_x: int | None = None
        self.fenster_y: int | None = None
        self.fenster_b: int = 1280
        self.fenster_h: int = 740
        self._geom_save_after_id: str | None = None

        self.fibu_von: date = date(2000, 1, 1)
        self.fibu_bis: date = date(date.today().year, 12, 31)
        self.fibu_aufsteigend: bool = False
        self.akt_konto: int = 0
        self.akt_konto_bez: str = ""
        self.letztes_geldkto_nr: int = 0
        self.sachbearbeiter_filter: str = "Sachbearbeiter"
        self.zeilen_daten: list[dict[str, object]] = []
        self.systemstatus: dict[str, object] = {}

        self.lokal_siu_einlesen()
        self._sync_ausstehende_offline_falls_online()
        self.fenster_aufbauen()
        self._aktualisiere_statusanzeige(force_check=True)
        self.liste_neu_aufbauen()

    def _find_lokal_siu(self) -> Path | None:
        for name in ("lokal.siu", "Lokal.siu"):
            p = self.siu.pfad_lokal / name
            if p.exists():
                return p
        return None

    def _target_lokal_siu(self) -> Path:
        return self._find_lokal_siu() or self.siu.lokal_siu_path

    def _stelle_sifibu_schluessel_sicher(self, cp, siu_path: Path) -> None:
        geaendert = False
        if not cp.has_section(self.SEKTION_LOKAL):
            cp.add_section(self.SEKTION_LOKAL)
            geaendert = True

        defaults: dict[str, str] = {
            "X": str(self.fenster_x if self.fenster_x is not None else 20),
            "Y": str(self.fenster_y if self.fenster_y is not None else 20),
            "Breite": str(self.fenster_b),
            "Hoehe": str(self.fenster_h),
            "von": str(datum_zu_cx_serial(self.fibu_von)),
            "bis": str(datum_zu_cx_serial(self.fibu_bis)),
            "Aufsteigend": "1" if self.fibu_aufsteigend else "0",
            "LetztesKonto": str(self.akt_konto),
            "LetztesGeldKonto": str(self.letztes_geldkto_nr),
            "Version": self.version,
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

        cp = read_ini_safe(siu_path)
        for key, attr, min_v in (
            ("X", "fenster_x", -3200),
            ("Y", "fenster_y", -3200),
            ("Breite", "fenster_b", 680),
            ("Hoehe", "fenster_h", 420),
        ):
            raw = get_ini_ci(cp, self.SEKTION_LOKAL, key, "")
            if raw != "":
                try:
                    val = int(round(float(raw.replace(",", "."))))
                    if val >= min_v:
                        setattr(self, attr, val)
                except ValueError:
                    pass

        von_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "von", "") or get_ini_ci(cp, "FiBu", "von", "36526")
        bis_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "bis", "") or get_ini_ci(cp, "FiBu", "bis", "54788")
        self.fibu_von = parse_datum_flexibel(von_raw, fallback=date(2000, 1, 1))
        self.fibu_bis = parse_datum_flexibel(bis_raw, fallback=date(date.today().year, 12, 31))
        if self.fibu_von > self.fibu_bis:
            self.fibu_von = date(self.fibu_bis.year, 1, 1)

        auf_raw = (get_ini_ci(cp, self.SEKTION_LOKAL, "Aufsteigend", "") or get_ini_ci(cp, "FiBu", "Aufsteigend", "0")).strip()
        self.fibu_aufsteigend = auf_raw in ("-1", "1", "true", "yes")

        kto_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "LetztesKonto", "0").strip()
        if kto_raw.isdigit():
            self.akt_konto = int(kto_raw)

        geldkto_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "LetztesGeldKonto", "0").strip()
        if geldkto_raw.isdigit():
            self.letztes_geldkto_nr = int(geldkto_raw)

        self._stelle_sifibu_schluessel_sicher(cp, siu_path)

        from si_core import baue_offline_pg_db_config, lese_aktiven_db_modus, pruefe_offline_pg_verfuegbar
        from si_core.siu_io import lese_aktiven_basis_pfad

        self.aktiv_basis_pfad = lese_aktiven_basis_pfad(self.siu)
        modus_aktes = lese_aktiven_db_modus(self.siu)
        if modus_aktes == "offline":
            off_ok, _, _ = pruefe_offline_pg_verfuegbar(self.siu, timeout_sek=1.2)
            if off_ok:
                self.aktiv_db_modus = "offline"
                off_pg = baue_offline_pg_db_config(self.siu, mdb_spiegel_aktiv=False)
                self.db_cfg = DbConfig(
                    backend="postgres",
                    mdb_spiegel_aktiv=False,
                    pg_host=off_pg.pg_host,
                    pg_port=off_pg.pg_port,
                    pg_dbname=off_pg.pg_dbname,
                    pg_user=off_pg.pg_user,
                    pg_password=off_pg.pg_password,
                    pg_sslmode=off_pg.pg_sslmode,
                )
                return

        self.aktiv_db_modus = "network"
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

    def speichere_sifibu_einstellungen(self) -> None:
        try:
            target = self._target_lokal_siu()
            cp = read_ini_safe(target)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "von", str(datum_zu_cx_serial(self.fibu_von)))
            cp.set(self.SEKTION_LOKAL, "bis", str(datum_zu_cx_serial(self.fibu_bis)))
            cp.set(self.SEKTION_LOKAL, "Aufsteigend", "1" if self.fibu_aufsteigend else "0")
            cp.set(self.SEKTION_LOKAL, "LetztesKonto", str(self.akt_konto))
            cp.set(self.SEKTION_LOKAL, "LetztesGeldKonto", str(self.letztes_geldkto_nr))
            write_ini_cp1252(target, cp)
        except Exception:
            pass

    def speichere_fenster_geometrie(self, _event=None) -> None:
        try:
            if not self.root.winfo_exists() or self.root.state() in ("iconic", "zoomed"):
                return
            self.root.update_idletasks()
            x = int(self.root.winfo_x())
            y = int(self.root.winfo_y())
            w = int(self.root.winfo_width())
            h = int(self.root.winfo_height())
            if w < 500 or h < 300 or x < -3200 or y < -3200:
                return
            self.fenster_x, self.fenster_y, self.fenster_b, self.fenster_h = x, y, w, h
            target = self._target_lokal_siu()
            cp = read_ini_safe(target)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "X", str(x))
            cp.set(self.SEKTION_LOKAL, "Y", str(y))
            cp.set(self.SEKTION_LOKAL, "Breite", str(w))
            cp.set(self.SEKTION_LOKAL, "Hoehe", str(h))
            write_ini_cp1252(target, cp)
        except Exception:
            pass

    def _schedule_geometrie_speichern(self, event=None) -> None:
        if event is not None and event.widget is not self.root:
            return
        if self._geom_save_after_id is not None:
            try:
                self.root.after_cancel(self._geom_save_after_id)
            except Exception:
                pass
        self._geom_save_after_id = self.root.after(250, self.speichere_fenster_geometrie)

    def _ist_online(self) -> bool:
        return bool(self.systemstatus.get("pg_online"))

    def _sync_ausstehende_offline_falls_online(self) -> None:
        """Spielt ausstehende lokale Offline-Änderungen sicher in PostgreSQL ein, sobald Netzwerk-PG aktiv & erreichbar."""
        status = pruefe_netz_und_postgres_status(
            self.siu,
            pg_host=self.db_cfg.pg_host,
            pg_port=self.db_cfg.pg_port,
            timeout_sek=0.8,
        )
        self.systemstatus = status
        if getattr(self, "aktiv_db_modus", "network") == "network" and bool(status.get("pg_online")):
            try:
                synced = sync_pending_aktenkonto_to_postgres(self.siu, self.db_cfg)
                if synced > 0:
                    self.siu.set_offline_sync_ausstehend(False)
            except Exception:
                pass

    def _aktualisiere_statusanzeige(self, force_check: bool = False) -> None:
        if force_check:
            self.lokal_siu_einlesen()
            self.systemstatus = pruefe_netz_und_postgres_status(
                self.siu,
                pg_host=self.db_cfg.pg_host,
                pg_port=self.db_cfg.pg_port,
                timeout_sek=0.6,
            )
        else:
            self.systemstatus = lese_systemstatus(self.siu)

        pg_ok = bool(self.systemstatus.get("pg_online"))
        ist_offline_pg = getattr(self, "aktiv_db_modus", "network") == "offline"
        farbe = "#16a34a" if pg_ok else "#dc2626"
        modus_label = "OFFLINE-PG" if ist_offline_pg else ("ONLINE-PG" if pg_ok else "OFFLINE (NUR ANZEIGE)")
        basis_pfad = getattr(self, "aktiv_basis_pfad", getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz))

        if hasattr(self, "lbl_ampel") and self.lbl_ampel.winfo_exists():
            self.lbl_ampel.configure(fg=farbe)
        if hasattr(self, "var_online_status"):
            self.var_online_status.set(modus_label)
        if hasattr(self, "lbl_online_status") and self.lbl_online_status.winfo_exists():
            self.lbl_online_status.configure(fg=farbe)
        if hasattr(self, "var_statusleiste"):
            self.var_statusleiste.set(
                f"{modus_label}  |  DB: {self.db_cfg.pg_dbname} ({self.db_cfg.pg_host})  |  Pfad: {basis_pfad}"
            )

        darf_buchen = bool(pg_ok and self.akt_konto > 0 and self.akt_konto not in (2000, 4000, 6000, 8400, 29999))
        if hasattr(self, "btn_buchen") and self.btn_buchen.winfo_exists():
            self.btn_buchen.configure(state="normal" if darf_buchen else "disabled")

        modus_tag = "OFFLINE-PG" if ist_offline_pg else ("PG" if pg_ok else "OFFLINE")
        self.root.title(f"SI FiBu V{self.version} [{modus_tag}]")

    def _zustand_aus_aktes_uebernehmen(self) -> None:
        """Übernimmt ausschließlich die in Aktes gespeicherten DB- und Pfadeinstellungen."""
        self.lokal_siu_einlesen()
        self._sync_ausstehende_offline_falls_online()
        self._aktualisiere_statusanzeige(force_check=True)
        self.liste_neu_aufbauen()

    def _finde_fibu_icon(self) -> Path | None:
        kandidaten = [
            Path(__file__).resolve().parent / "fibu.icon",
            get_bundled_resource("fibu.icon"),
            Path(__file__).resolve().parent / "FibuEA.ico",
            get_bundled_resource("FibuEA.ico"),
            get_bundled_resource("SokoIur.ico"),
        ]
        for ic in kandidaten:
            if ic is not None and ic.exists() and ic.is_file():
                return ic
        return None

    def _lese_kontodatei_zeilen(self, dateiname: str) -> list[str]:
        kandidaten = [
            getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "Fibu" / dateiname,
            getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "fibu" / dateiname,
        ]
        for p in kandidaten:
            if p.exists() and p.is_file():
                txt, _ = detect_and_decode(p.read_bytes())
                return [ln.strip() for ln in txt.splitlines() if ln.strip()]
        return []

    def _lade_sachbearbeiter(self) -> list[str]:
        netz_cp = self.siu.read_netz_config()
        raw = get_ini_ci(netz_cp, "Sachbearbeiter", "Namen", "Mustermann")
        namen = [s.strip() for s in raw.replace(";", "\n").splitlines() if s.strip()]
        return ["Sachbearbeiter"] + (namen or ["Mustermann"])

    def _lade_umsatzsteuersaetze(self) -> list[str]:
        zeilen = self._lese_kontodatei_zeilen("umsatzsteuersaetze.siu")
        if zeilen:
            return zeilen
        return ["19", "0", "16", "7", "5"]

    def _lade_konto_bezeichnung(self, kto_nr: int) -> str:
        netz_cp = self.siu.read_netz_config()
        bez = get_ini_ci(netz_cp, "Kontobezeichnungen", str(kto_nr), "")
        if not bez:
            fibu_bez_cp = read_ini_safe(getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "fibu" / "kontobezeichnungen.siu")
            bez = get_ini_ci(fibu_bez_cp, "Kostenkonten", str(kto_nr), "")
            if not bez:
                bez = get_ini_ci(fibu_bez_cp, "Geldkonten", str(kto_nr), "")
        return bez.strip() or f"Konto {kto_nr}"

    def _kontenbaum_fuellen(self) -> None:
        self.tree_konten.delete(*self.tree_konten.get_children())

        gruppen: list[tuple[str, str, str, list[str]]] = [
            ("Anlagekonten", "Anlagekonten", "Anlagekonten.siu", []),
            ("Finanzkonten", "Finanzkonten", "Finanzkonten.siu", []),
            ("Diversekonten", "Diversekonten", "Diversekonten.siu", []),
            ("Kostenkonten", "Kostenkonten", "Kostenkonten.siu", []),
            ("Aktenkonten", "Aktenkonten", "Aktenkonten.siu", ["2000 Honorar ohne Sollstellungen"]),
        ]

        for iid_grp, label_grp, fname, extra_zeilen in gruppen:
            self.tree_konten.insert("", tk.END, iid=iid_grp, text=label_grp, open=False)
            raw_zeilen = self._lese_kontodatei_zeilen(fname) + extra_zeilen
            for idx, (_, anzeige, _) in enumerate(parse_konten_zeilen(raw_zeilen)):
                kto_num = _extr_kontonr_aus_zeile(anzeige)
                if kto_num is not None:
                    child_iid = f"K{kto_num}_{idx}"
                    self.tree_konten.insert(iid_grp, tk.END, iid=child_iid, text=anzeige)

        if self.tree_konten.exists("Finanzkonten"):
            self.tree_konten.item("Finanzkonten", open=True)

    def fenster_aufbauen(self) -> None:
        w = max(680, self.fenster_b)
        h = max(420, self.fenster_h)
        if self.fenster_x is not None and self.fenster_y is not None:
            self.root.geometry(f"{w}x{h}+{self.fenster_x}+{self.fenster_y}")
        else:
            self.root.geometry(f"{w}x{h}")

        ico = self._finde_fibu_icon()
        if platform.system() == "Windows" and ico is not None:
            try:
                self.root.iconbitmap(default=str(ico))
            except tk.TclError:
                pass

        self.root.configure(bg="#eef2f6")

        top = tk.Frame(self.root, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1, padx=8, pady=6)
        top.pack(fill=tk.X, padx=10, pady=(8, 4))

        ttk.Button(top, text="Zeitraum:", command=self.zeitraum_dialog_oeffnen).pack(side=tk.LEFT)
        self.var_von_bis = tk.StringVar(value=f"{self.fibu_von.strftime('%d.%m.%Y')} bis {self.fibu_bis.strftime('%d.%m.%Y')}")
        tk.Label(
            top,
            textvariable=self.var_von_bis,
            bg="#f1f5f9",
            fg="#0f172a",
            relief=tk.FLAT,
            highlightbackground="#94a3b8",
            highlightthickness=1,
            padx=8,
            pady=2,
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=(6, 8))

        self.btn_buchen = tk.Button(
            top,
            text="Buchen",
            bg="#2563eb",
            fg="white",
            activebackground="#1d4ed8",
            activeforeground="white",
            relief=tk.FLAT,
            padx=10,
            pady=2,
            state="disabled",
            command=self.dialog_buchen_oeffnen,
        )
        self.btn_buchen.pack(side=tk.LEFT, padx=(0, 8))

        self.var_gewaehltes_konto = tk.StringVar(value="Konto: ---")
        tk.Label(
            top,
            textvariable=self.var_gewaehltes_konto,
            bg="#f8fafc",
            fg="#0f172a",
            highlightbackground="#cbd5e1",
            highlightthickness=1,
            padx=8,
            pady=2,
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.var_aufsteigend = tk.BooleanVar(value=self.fibu_aufsteigend)
        ttk.Checkbutton(top, text="aufsteigend", variable=self.var_aufsteigend, command=self._on_aufsteigend_klick).pack(side=tk.LEFT, padx=(0, 8))

        sb_werte = self._lade_sachbearbeiter()
        self.var_sachbearbeiter = tk.StringVar(value=self.sachbearbeiter_filter if self.sachbearbeiter_filter in sb_werte else sb_werte[0])
        cb_sb = ttk.Combobox(top, textvariable=self.var_sachbearbeiter, values=sb_werte, state="readonly", width=18)
        cb_sb.pack(side=tk.LEFT, padx=(0, 8))
        cb_sb.bind("<<ComboboxSelected>>", lambda _e: self.liste_neu_aufbauen())

        ttk.Button(top, text="schließen", command=self._beenden).pack(side=tk.RIGHT, padx=(4, 0))
        ttk.Button(top, text="Ausgeben", command=self.ausgeben_rtf).pack(side=tk.RIGHT, padx=2)

        self.var_saldo = tk.StringVar(value="Saldo: 0,00 € brutto | 0,00 € netto | 0,00 € Steuer")
        tk.Label(
            self.root,
            textvariable=self.var_saldo,
            anchor="w",
            bg="#ffffff",
            fg="#0f172a",
            font=("Consolas", 9, "bold"),
            padx=10,
            pady=4,
            highlightbackground="#cbd5e1",
            highlightthickness=1,
        ).pack(fill=tk.X, padx=10, pady=(0, 4))

        pane = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        pane.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 4))

        tree_left = ttk.Frame(pane, width=270)
        self.tree_konten = ttk.Treeview(tree_left, show="tree", selectmode="browse")
        ksb = ttk.Scrollbar(tree_left, orient=tk.VERTICAL, command=self.tree_konten.yview)
        self.tree_konten.configure(yscrollcommand=ksb.set)
        self.tree_konten.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ksb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree_konten.bind("<<TreeviewSelect>>", self._on_baum_auswahl)
        self.tree_konten.bind("<Double-Button-1>", self._on_baum_doppelklick)
        pane.add(tree_left, weight=1)

        list_right = ttk.Frame(pane)
        list_right.columnconfigure(0, weight=1)
        list_right.rowconfigure(0, weight=1)

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("FiBu.Treeview", rowheight=22, font=("Segoe UI", 9))
        style.configure("FiBu.Treeview.Heading", font=("Segoe UI", 9, "bold"))

        col_ids = [c[0] for c in self.COLUMNS]
        self.tree_buchungen = ttk.Treeview(list_right, columns=col_ids, show="headings", selectmode="browse", style="FiBu.Treeview")
        for cid, title, w_px, anc in self.COLUMNS:
            self.tree_buchungen.heading(cid, text=title)
            self.tree_buchungen.column(cid, width=w_px, minwidth=40, anchor=anc, stretch=(cid == "text"))

        vsb = ttk.Scrollbar(list_right, orient=tk.VERTICAL, command=self.tree_buchungen.yview)
        hsb = ttk.Scrollbar(list_right, orient=tk.HORIZONTAL, command=self.tree_buchungen.xview)
        self.tree_buchungen.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree_buchungen.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        self.tree_buchungen.bind("<Double-Button-1>", self._on_buchung_doppelklick)
        pane.add(list_right, weight=4)

        self._kontenbaum_fuellen()

        status_bar = ttk.Frame(self.root, padding=(10, 4))
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)

        self.lbl_ampel = tk.Label(status_bar, text="●", fg="#dc2626", font=("Segoe UI", 12, "bold"), cursor="hand2")
        self.lbl_ampel.pack(side=tk.LEFT, padx=(0, 6))
        self.lbl_ampel.bind("<Button-1>", lambda _e: self._zustand_aus_aktes_uebernehmen())

        self.var_online_status = tk.StringVar(value="OFFLINE")
        self.lbl_online_status = tk.Label(
            status_bar,
            textvariable=self.var_online_status,
            fg="#dc2626",
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )
        self.lbl_online_status.pack(side=tk.LEFT, padx=(0, 10))
        self.lbl_online_status.bind("<Button-1>", lambda _e: self._zustand_aus_aktes_uebernehmen())

        self.var_statusleiste = tk.StringVar(value="")
        ttk.Label(status_bar, textvariable=self.var_statusleiste).pack(side=tk.LEFT)

        ttk.Button(status_bar, text="Online/Offline", command=self._zustand_aus_aktes_uebernehmen).pack(side=tk.RIGHT, padx=2)

        self.root.bind("<Configure>", self._schedule_geometrie_speichern)
        self.root.protocol("WM_DELETE_WINDOW", self._beenden)

    def _on_aufsteigend_klick(self) -> None:
        self.fibu_aufsteigend = bool(self.var_aufsteigend.get())
        self.speichere_sifibu_einstellungen()
        self.liste_neu_aufbauen()

    def _on_baum_auswahl(self, _event=None) -> None:
        sel = self.tree_konten.selection()
        if not sel:
            return
        iid = sel[0]
        kto_num = 0
        if iid.startswith("K") and "_" in iid:
            part = iid[1:].split("_", 1)[0]
            if part.isdigit():
                kto_num = int(part)

        self.akt_konto = kto_num
        if kto_num == 0:
            self.var_gewaehltes_konto.set("Konto: ---")
        elif kto_num == 29999:
            self.var_gewaehltes_konto.set("Konto: 29999")
        else:
            self.var_gewaehltes_konto.set(f"Konto: {kto_num:04d}")

        self.speichere_sifibu_einstellungen()
        self._aktualisiere_statusanzeige(force_check=False)
        self.liste_neu_aufbauen()

    def _on_baum_doppelklick(self, _event=None) -> None:
        if self._ist_online() and self.akt_konto > 0 and self.akt_konto not in (2000, 4000, 6000, 8400, 29999):
            self.dialog_buchen_oeffnen()

    def liste_neu_aufbauen(self) -> None:
        self.var_von_bis.set(f"{self.fibu_von.strftime('%d.%m.%Y')} bis {self.fibu_bis.strftime('%d.%m.%Y')}")
        for iid in self.tree_buchungen.get_children():
            self.tree_buchungen.delete(iid)
        self.zeilen_daten.clear()

        if self.akt_konto <= 0:
            self.var_saldo.set("Saldo: 0,00 € brutto | 0,00 € netto | 0,00 € Steuer")
            return

        pg_online = bool(self.systemstatus.get("pg_online"))
        sb_val = self.var_sachbearbeiter.get() if hasattr(self, "var_sachbearbeiter") else ""

        try:
            rows, quelle = lade_konto_buchungen_postgres_mit_cache(
                self.siu,
                self.db_cfg,
                konto_nr=self.akt_konto,
                von=self.fibu_von,
                bis=self.fibu_bis,
                sachbearbeiter=sb_val,
                aufsteigend=self.fibu_aufsteigend,
                pg_online=pg_online,
            )
        except Exception as exc:
            messagebox.showerror("Fehler beim Laden der Kontobuchungen", str(exc), parent=self.root)
            return

        sum_brutto = Decimal("0.00")
        sum_netto = Decimal("0.00")
        sum_steuer = Decimal("0.00")

        for r in rows:
            dt_wert = parse_datum_flexibel(r.get("wert"), fallback=date.today())
            datum_iso = dt_wert.strftime("%Y-%m-%d")
            betrag_raw = Decimal(str(r.get("betrag") or 0))
            fkto = int(r.get("finanzkonto") or 0)
            gkto = int(r.get("gegenkonto") or 0)
            ust_p = Decimal(str(r.get("ust") or 0))

            if gkto == self.akt_konto:
                anderes_kto = fkto
                betrag_eff = betrag_raw
            else:
                anderes_kto = gkto
                betrag_eff = -betrag_raw

            # Honorar ohne Sollstellungen (Konto 2000): Buchungen mit Kto 8400 ausblenden
            if self.akt_konto == 2000 and anderes_kto == 8400:
                continue

            betrag_r = _round2_dec(betrag_eff)
            divisor = (ust_p / Decimal("100")) + Decimal("1")
            netto_r = _round2_dec(betrag_r / divisor) if divisor != 0 else Decimal("0.00")
            steuer_r = _round2_dec(betrag_r - netto_r)

            sum_brutto += betrag_r
            sum_netto += netto_r
            sum_steuer += steuer_r

            az_jahr = r.get("azjahr")
            az_nr = r.get("aznr")
            az_txt = ""
            if az_nr not in (None, "", 0, "0"):
                j_short = int(str(az_jahr)) % 100 if str(az_jahr).lstrip("-").isdigit() else 0
                az_txt = f"{j_short:02d}/{str(az_nr).strip()}"

            sb_txt = str(r.get("sachbearbeit") or "").strip()
            rgnr_txt = str(r.get("rechnungsnr") or "").strip()
            ds_id = int(r.get("id") or 0)
            b_txt = str(r.get("text") or "").strip()

            vals = (
                datum_iso,
                format_de_betrag(float(betrag_r), False),
                format_de_betrag(float(netto_r), False),
                format_de_betrag(float(steuer_r), False),
                format_de_betrag(float(ust_p), False),
                str(anderes_kto),
                str(gkto if gkto == self.akt_konto else fkto),
                b_txt,
                az_txt,
                sb_txt,
                rgnr_txt,
                str(ds_id),
            )
            iid_neu = str(len(self.zeilen_daten))
            self.tree_buchungen.insert("", tk.END, iid=iid_neu, values=vals)
            self.zeilen_daten.append({"id": ds_id, "az": az_txt, "text": b_txt})

        self.var_saldo.set(
            f"Saldo: {format_de_betrag(float(_round2_dec(sum_brutto)), True)} brutto | "
            f"{format_de_betrag(float(_round2_dec(sum_netto)), True)} netto | "
            f"{format_de_betrag(float(_round2_dec(sum_steuer)), True)} Steuer"
        )
        quelle_lbl = "PostgreSQL" if quelle == "postgres" else "SQLite-Cache (nur Anzeige)"
        self.var_statusleiste.set(
            f"{self.systemstatus.get('ampel_text', '')}  |  {len(self.zeilen_daten)} Buchungen  |  Quelle: {quelle_lbl}"
        )

    def _on_buchung_doppelklick(self, _event=None) -> None:
        if not self._ist_online():
            messagebox.showinfo(
                "Offlinemodus",
                "Bearbeitung/Löschung ist im Offlinemodus nicht möglich (nur Anzeige).\nBitte wechseln Sie in den Onlinemodus.",
                parent=self.root,
            )
            return

        sel = self.tree_buchungen.selection()
        if not sel:
            return
        try:
            info = self.zeilen_daten[int(sel[0])]
        except (ValueError, IndexError):
            return

        az_txt = str(info.get("az") or "").strip()
        if az_txt:
            return

        ds_id = int(info.get("id") or 0)
        if ds_id <= 0:
            return

        ja = messagebox.askyesno(
            "Eintrag löschen?",
            f"Soll der aktuelle Datensatz mit der ID Nr. {ds_id} wirklich gelöscht werden?\n\nDas Löschen kann nicht rückgängig gemacht werden!",
            icon=messagebox.WARNING,
            parent=self.root,
        )
        if not ja:
            return

        try:
            loesche_aktenkonto_buchung_postgres(self.siu, self.db_cfg, ds_id)
            self.liste_neu_aufbauen()
        except Exception as exc:
            messagebox.showerror("Fehler beim Löschen", str(exc), parent=self.root)

    def dialog_buchen_oeffnen(self) -> None:
        if not self._ist_online():
            messagebox.showwarning(
                "Offlinemodus",
                "Im Offlinemodus ist nur Anzeige möglich – Buchen ist gesperrt.",
                parent=self.root,
            )
            self._aktualisiere_statusanzeige(force_check=True)
            return

        if self.akt_konto <= 0 or self.akt_konto in (2000, 4000, 6000, 8400, 29999):
            messagebox.showwarning("Kein buchbares Konto", "Bitte wählen Sie zuerst ein buchbares Konto aus.", parent=self.root)
            return

        anlage = [z for _, z, _ in parse_konten_zeilen(self._lese_kontodatei_zeilen("anlagekonten.siu"))]
        diverse = [z for _, z, _ in parse_konten_zeilen(self._lese_kontodatei_zeilen("diversekonten.siu"))]
        kosten = [z for _, z, _ in parse_konten_zeilen(self._lese_kontodatei_zeilen("kostenkonten.siu"))]
        finanz = [z for _, z, _ in parse_konten_zeilen(self._lese_kontodatei_zeilen("finanzkonten.siu"))]
        ust_liste = self._lade_umsatzsteuersaetze()

        kto_bez = self._lade_konto_bezeichnung(self.akt_konto)
        gegenkonto_werte = [f"{self.akt_konto} {kto_bez}"] + anlage + diverse + kosten

        geldkto_start = finanz[0] if finanz else ""
        if self.letztes_geldkto_nr > 0:
            for eintrag in finanz:
                if _extr_kontonr_aus_zeile(eintrag) == self.letztes_geldkto_nr:
                    geldkto_start = eintrag
                    break

        dlg = tk.Toplevel(self.root)
        dlg.title(f"FiBu buchen - SI FiBu V{self.version}")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        var_datum = tk.StringVar(value=date.today().strftime("%d.%m.%Y"))
        var_art = tk.StringVar(value="Einzahlung")
        var_betrag = tk.StringVar(value="0,00")
        var_ust = tk.StringVar(value=ust_liste[0] if ust_liste else "19")
        var_eu = tk.BooleanVar(value=False)
        var_geldkto = tk.StringVar(value=geldkto_start)
        var_kostenkto = tk.StringVar(value=gegenkonto_werte[0] if gegenkonto_werte else "")
        var_text = tk.StringVar(value="Zahlung")
        var_mehrfach = tk.BooleanVar(value=False)

        ttk.Label(frm, text="Datum:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_datum = ttk.Entry(frm, textvariable=var_datum, width=18)
        ent_datum.grid(row=0, column=1, sticky="w", pady=4)

        ttk.Label(frm, text="Art:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
        cb_art = ttk.Combobox(frm, textvariable=var_art, values=["Auszahlung", "Einzahlung"], state="readonly", width=16)
        cb_art.grid(row=1, column=1, sticky="w", pady=4)

        ttk.Label(frm, text="Betrag (€):").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_betrag = ttk.Entry(frm, textvariable=var_betrag, width=18)
        ent_betrag.grid(row=2, column=1, sticky="w", pady=4)

        ttk.Label(frm, text="USt %:").grid(row=3, column=0, sticky="e", padx=(0, 8), pady=4)
        cb_ust = ttk.Combobox(frm, textvariable=var_ust, values=ust_liste, state="readonly", width=12)
        cb_ust.grid(row=3, column=1, sticky="w", pady=4)

        ttk.Checkbutton(frm, text="EU-Umsatz", variable=var_eu).grid(row=4, column=1, sticky="w", pady=2)

        ttk.Label(frm, text="GeldKto:").grid(row=5, column=0, sticky="e", padx=(0, 8), pady=4)
        cb_geldkto = ttk.Combobox(frm, textvariable=var_geldkto, values=finanz, state="readonly", width=36)
        cb_geldkto.grid(row=5, column=1, sticky="ew", pady=4)

        ttk.Label(frm, text="KostenKto:").grid(row=6, column=0, sticky="e", padx=(0, 8), pady=4)
        cb_kostenkto = ttk.Combobox(frm, textvariable=var_kostenkto, values=gegenkonto_werte, state="readonly", width=36)
        cb_kostenkto.grid(row=6, column=1, sticky="ew", pady=4)

        ttk.Label(frm, text="Text:").grid(row=7, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_text = ttk.Entry(frm, textvariable=var_text, width=38)
        ent_text.grid(row=7, column=1, sticky="ew", pady=4)

        ttk.Checkbutton(frm, text="mehrfach", variable=var_mehrfach).grid(row=8, column=1, sticky="w", pady=4)

        def buchen_ausfuehren(_event=None) -> None:
            if not self._ist_online():
                messagebox.showwarning("Offlinemodus", "Im Offlinemodus ist nur Anzeige möglich.", parent=dlg)
                dlg.destroy()
                return

            dt_val = parse_fibu_datum(var_datum.get())
            if dt_val is None:
                messagebox.showwarning(
                    "Datum fehlt / ungültig",
                    "Bitte ein gültiges Datum eingeben (ddmmyy, dd.mm.yy, dd.mm.yyyy oder dd,mm,yyyy).",
                    parent=dlg,
                )
                ent_datum.focus_set()
                return

            art_val = var_art.get().strip()
            if art_val not in ("Einzahlung", "Auszahlung"):
                messagebox.showwarning("Ein-/Auszahlung fehlt", "Bitte wählen Sie Einzahlung oder Auszahlung.", parent=dlg)
                cb_art.focus_set()
                return

            betrag_abs = parse_geld_betrag(var_betrag.get())
            if betrag_abs is None or betrag_abs <= Decimal("0.00"):
                messagebox.showwarning("Ungültiger Betrag", "Eine Buchung über 0,00 € macht keinen Sinn!", parent=dlg)
                ent_betrag.focus_set()
                return

            ust_dec = parse_geld_betrag(var_ust.get())
            if ust_dec is None or ust_dec < Decimal("0.00"):
                messagebox.showwarning("Umsatzsteuersatz fehlt", "Bitte wählen oder geben Sie einen Umsatzsteuersatz an.", parent=dlg)
                cb_ust.focus_set()
                return

            gkto_num = _extr_kontonr_aus_zeile(var_kostenkto.get())
            if gkto_num is None or gkto_num <= 0:
                messagebox.showwarning("KostenKto fehlt", "Bitte wählen Sie ein KostenKto aus.", parent=dlg)
                cb_kostenkto.focus_set()
                return

            fkto_num = _extr_kontonr_aus_zeile(var_geldkto.get())
            if fkto_num is None or fkto_num <= 0:
                messagebox.showwarning("GeldKto fehlt", "Bitte wählen Sie ein GeldKto aus.", parent=dlg)
                cb_geldkto.focus_set()
                return

            betrag_signed = float(betrag_abs if art_val == "Einzahlung" else -betrag_abs)
            sb_akt = self.var_sachbearbeiter.get().strip()
            if sb_akt.lower() in ("", "sachbearbeiter"):
                sb_akt = ""

            try:
                buche_aktenkonto_postgres(
                    self.siu,
                    self.db_cfg,
                    wert_datum=dt_val,
                    betrag_signed=betrag_signed,
                    ust_satz=float(ust_dec),
                    finanzkonto=fkto_num,
                    gegenkonto=gkto_num,
                    text=var_text.get().strip(),
                    eu_umsatz=1 if var_eu.get() else 0,
                    sachbearbeiter=sb_akt,
                )
            except Exception as exc:
                messagebox.showerror("Buchungsfehler (PostgreSQL)", f"Buchung konnte nicht gespeichert werden:\n{exc}", parent=dlg)
                return

            self.letztes_geldkto_nr = fkto_num
            self.speichere_sifibu_einstellungen()
            self.liste_neu_aufbauen()
            if var_mehrfach.get():
                var_betrag.set("0,00")
                ent_betrag.focus_set()
                ent_betrag.select_range(0, tk.END)
            else:
                dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="Buchen", command=buchen_ausfuehren).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)

        dlg.bind("<Return>", buchen_ausfuehren)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        _platziere_dialog_im_hauptfenster(dlg, self.root)
        ent_betrag.focus_set()
        ent_betrag.select_range(0, tk.END)

    def zeitraum_dialog_oeffnen(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Fibu Anzeigezeitraum ändern")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)

        var_von = tk.StringVar(value=self.fibu_von.strftime("%d.%m.%Y"))
        var_bis = tk.StringVar(value=self.fibu_bis.strftime("%d.%m.%Y"))

        def set_range(v: date, b: date) -> None:
            var_von.set(v.strftime("%d.%m.%Y"))
            var_bis.set(b.strftime("%d.%m.%Y"))

        heute = date.today()
        vormonat_von, vormonat_bis = _vormonat_zeitraum(heute)

        preset_row = ttk.Frame(frm)
        preset_row.pack(fill=tk.X, pady=(0, 8))
        ttk.Button(preset_row, text="Alles", command=lambda: set_range(date(2000, 1, 1), date(heute.year, 12, 31))).pack(side=tk.LEFT, padx=2)
        ttk.Button(preset_row, text="Jahr", command=lambda: set_range(date(heute.year, 1, 1), date(heute.year, 12, 31))).pack(side=tk.LEFT, padx=2)
        ttk.Button(preset_row, text="Vorjahr", command=lambda: set_range(date(heute.year - 1, 1, 1), date(heute.year - 1, 12, 31))).pack(side=tk.LEFT, padx=2)
        ttk.Button(preset_row, text="Monat", command=lambda: set_range(date(heute.year, heute.month, 1), date(heute.year, heute.month, calendar.monthrange(heute.year, heute.month)[1]))).pack(side=tk.LEFT, padx=2)
        ttk.Button(preset_row, text="Vormonat", command=lambda: set_range(vormonat_von, vormonat_bis)).pack(side=tk.LEFT, padx=2)

        g = ttk.Frame(frm)
        g.pack(fill=tk.X, pady=4)
        ttk.Label(g, text="Von:").grid(row=0, column=0, sticky="e", padx=4, pady=3)
        ent_von = ttk.Entry(g, textvariable=var_von, width=16)
        ent_von.grid(row=0, column=1, sticky="w", pady=3)
        ttk.Label(g, text="Bis:").grid(row=1, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(g, textvariable=var_bis, width=16).grid(row=1, column=1, sticky="w", pady=3)

        def uebernehmen(_e=None) -> None:
            v_dt = parse_fibu_datum(var_von.get())
            b_dt = parse_fibu_datum(var_bis.get())
            if v_dt is None or b_dt is None or v_dt > b_dt:
                messagebox.showwarning("Ungültiger Zeitraum", "Bitte gültige Von-/Bis-Daten angeben.", parent=dlg)
                return
            self.fibu_von, self.fibu_bis = v_dt, b_dt
            self.speichere_sifibu_einstellungen()
            dlg.destroy()
            self.liste_neu_aufbauen()

        bbar = ttk.Frame(frm)
        bbar.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(bbar, text="Übernehmen", command=uebernehmen).pack(side=tk.RIGHT, padx=4)
        ttk.Button(bbar, text="Abbruch", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Return>", uebernehmen)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        _platziere_dialog_im_hauptfenster(dlg, self.root)
        ent_von.focus_set()

    def ausgeben_rtf(self) -> None:
        children = self.tree_buchungen.get_children()
        if not children:
            messagebox.showinfo("Liste ist leer", "Die Ausgabe einer leeren Liste macht wenig Sinn.", parent=self.root)
            return

        vorlage_path = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "Vorlagen" / "fibu" / "konten.rtf"
        if not vorlage_path.exists():
            messagebox.showerror("RTF-Vorlage fehlt", f"Die Vorlagendatei wurde nicht gefunden:\n{vorlage_path}", parent=self.root)
            return

        try:
            netz_siu_path = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "netz.siu"
            netz_cp = read_ini_safe(netz_siu_path)
            nr = get_int_flexible(netz_cp, "Temp", "Nr", 0) + 1
            if not netz_cp.has_section("Temp"):
                netz_cp.add_section("Temp")
            netz_cp.set("Temp", "Nr", str(nr))
            write_ini_cp1252(netz_siu_path, netz_cp)

            vorlage_txt, _ = detect_and_decode(vorlage_path.read_bytes())
            zeilen_rtf: list[str] = [
                r"\par \trowd\cellx1000\cellx2000\cellx3000\cellx4000\cellx4500\cellx5250\cellx6000\cellx10000\cellx10500\cellx11250\cellx12600\cellx13200\cellx13900\pard",
                r"\intbl\b\qr  Datum \cell Betrag \cell  Netto \cell Steuer \cell  USt \cell  Kto  \cell\ql GKto \cell\ql  Text \cell\qr  Az \cell  \cell\ql  Sachbearb \cell\ql  RgNr \cell\ql  ID \cell\b0 \row",
            ]
            for iid in children:
                vals = self.tree_buchungen.item(iid, "values")
                if self.akt_konto == 2000 and str(vals[5]).strip() == "8400":
                    continue
                zeilen_rtf.append(
                    f"\\intbl\\qr {vals[0]} \\cell {vals[1]} \\cell {vals[2]} \\cell {vals[3]} \\cell "
                    f"{vals[4]} \\cell {vals[5]} \\cell\\ql {vals[6]} \\cell\\ql {_encode_rtf_cp1252(str(vals[7]))} \\cell"
                    f"\\qr {vals[8]} \\cell  \\cell\\ql {_encode_rtf_cp1252(str(vals[9]))} \\cell"
                    f"\\ql {_encode_rtf_cp1252(str(vals[10]))} \\cell\\ql {vals[11]} \\cell\\row"
                )
            zeilen_rtf.append(r"\pard")

            sb_sel = self.var_sachbearbeiter.get().strip()
            kopf_txt = (
                f"Fibu Konto Nr. {self.akt_konto} {self.var_saldo.get()}"
                if sb_sel in ("", "Sachbearbeiter")
                else f"{sb_sel}: Fibu Konto Nr. {self.akt_konto} {self.var_saldo.get()}"
            )
            fuss_txt = f"Fibu Konto Nr. {self.akt_konto} {self.var_saldo.get()} -"
            ausgabe_txt = (
                vorlage_txt.replace("###~Text#", _encode_rtf_cp1252(kopf_txt))
                .replace("###~Fuss#", _encode_rtf_cp1252(fuss_txt))
                .replace("###~Datum#", _encode_rtf_cp1252(date.today().strftime("%d.%m.%Y")))
                .replace("###~Tabelle#", "\n".join(zeilen_rtf))
            )

            temp_dir = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "temp"
            temp_dir.mkdir(parents=True, exist_ok=True)
            out_file = temp_dir / f"fibu-{nr}-tmp.rtf"
            write_text_cp1252(out_file, ausgabe_txt)

            if platform.system() == "Windows":
                os.startfile(str(out_file))  # type: ignore[attr-defined]
            else:
                webbrowser.open(out_file.resolve().as_uri())
        except Exception as exc:
            messagebox.showerror("Fehler bei RTF-Ausgabe", str(exc), parent=self.root)

    def _beenden(self) -> None:
        if self._geom_save_after_id is not None:
            try:
                self.root.after_cancel(self._geom_save_after_id)
                self._geom_save_after_id = None
            except Exception:
                pass
        self.speichere_sifibu_einstellungen()
        self.speichere_fenster_geometrie()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    SokoIurFiBuApp(root, version=APP_VERSION, stand_datum=APP_DATE)
    root.mainloop()


if __name__ == "__main__":
    main()
