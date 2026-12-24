# -*- coding: utf-8 -*-
"""SI Aktenbuchhaltung (aktenbh.py) - Reine PostgreSQL-Aktenbuchhaltung fuer SokoIur. Erfasst Rechnungen sowie Zahlungs ein-  und Ausgänge der betreffenden Akte."""
from __future__ import annotations

import os
import platform
import sys
import tkinter as tk
import webbrowser
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
if _SI_CORE_DIR.exists() and str(_SI_CORE_DIR) not in sys.path:
    sys.path.insert(0, str(_SI_CORE_DIR))
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from si_core import (
    DbConfig,
    FibuRepository,
    OfflinePgJournal,
    ermittle_ampel_und_db_status,
    offline_pg_schreiben_und_stagen,
    SiuManager,
    baue_offline_pg_db_config,
    datum_zu_cx_serial,
    detect_and_decode,
    format_de_betrag,
    get_bundled_resource,
    get_ini_ci,
    get_int_flexible,
    lade_db_config_aus_siu,
    lese_akte_version,
    lese_aktiven_db_modus,
    lese_systemstatus,
    parse_datum_flexibel,
    pruefe_netz_und_postgres_status,
    pruefe_offline_pg_verfuegbar,
    read_ini_safe,
    write_ini_cp1252,
    write_text_cp1252,
)
from si_core.fibu_repo import sync_pending_aktenkonto_to_postgres
from si_core.siu_io import schreibe_systemstatus

try:
    from si_core import ist_offline_pg_konfiguriert  # type: ignore[attr-defined]
except ImportError:
    try:
        from si_core.offline_pg import ist_offline_pg_konfiguriert  # type: ignore[import-not-found]
    except ImportError:
        def ist_offline_pg_konfiguriert(_siu: SiuManager) -> bool:
            ok_p, _, _ = pruefe_offline_pg_verfuegbar(_siu, timeout_sek=1.0)
            return bool(ok_p)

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
    ver_info = lese_akte_version(akte_pfad_hint=Path(__file__).resolve().parent)
    ver = str(ver_info.get("version") or _LOCAL_VERSION or "1.000001").strip().lstrip("Vv")
    stand = str(ver_info.get("date") or _LOCAL_DATE or datetime.now().strftime("%d.%m.%Y")).strip()
    return ver, stand


APP_VERSION, APP_DATE = _ermittle_aktes_version()


def _round2(val: float | Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (int, float)):
        return float(val)
    txt = str(val).strip().replace("€", "").strip()
    if not txt:
        return default
    if "," in txt and "." in txt:
        txt = txt.replace(".", "").replace(",", ".")
    elif "," in txt:
        txt = txt.replace(",", ".")
    try:
        return float(txt)
    except ValueError:
        return default


def _to_int(val: Any, default: int = 0) -> int:
    if val is None:
        return default
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, int):
        return val
    txt = str(val).strip()
    if not txt:
        return default
    try:
        return int(round(float(txt.replace(",", "."))))
    except ValueError:
        return default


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


def parse_aktenbh_cmdline(argv: list[str]) -> dict[str, str]:
    """
    Parst Kommandozeilenparameter analog AktenBHcx4.txt:
    R;<AkteAzJahr>;<AkteAzNr>;<AkteSachbearbeiter>;<AkteAdresseAktuellID>;<AkteRubrum>;<AktuellArt>;<AktuellNr>
    """
    joined = ";".join(argv).strip() if len(argv) > 1 and ";" not in argv[0] else (argv[0].strip() if argv else "")
    res = {
        "raw": joined,
        "az_jahr": "",
        "az_nr": "",
        "az": "",
        "sachbearbeiter": "",
        "adresse_id": "0",
        "rubrum": "",
        "aktuell_art": "",
        "aktuell_nr": "",
    }
    if not joined:
        return res

    parts = joined.split(";")
    if parts[0].strip().upper() == "R":
        res["az_jahr"] = parts[1].strip() if len(parts) > 1 else ""
        res["az_nr"] = parts[2].strip() if len(parts) > 2 else ""
        res["sachbearbeiter"] = parts[3].strip() if len(parts) > 3 else ""
        res["adresse_id"] = parts[4].strip() if len(parts) > 4 and parts[4].strip() else "0"
        res["rubrum"] = parts[5].strip() if len(parts) > 5 else ""
        res["aktuell_art"] = parts[6].strip() if len(parts) > 6 else ""
        res["aktuell_nr"] = parts[7].strip() if len(parts) > 7 else ""
        if res["az_jahr"] and res["az_nr"]:
            res["az"] = f"{res['az_jahr']}/{res['az_nr']}"
    return res


class SokoIurAktenBHApp:
    SEKTION_LOKAL = "aktenbhs"

    COLUMNS: list[tuple[str, str, int, str]] = [
        ("datum", "Datum", 76, "w"),
        ("gebuehren", "Gebühren", 88, "e"),
        ("auslagen", "Auslagen", 88, "e"),
        ("fremdgeld", "Fremdgeld", 88, "e"),
        ("netto", "Netto", 88, "e"),
        ("steuer", "Steuer", 82, "e"),
        ("ust", "USt %", 64, "e"),
        ("konto", "Konto", 66, "e"),
        ("text", "Text", 290, "w"),
        ("sb", "Sachbearb.", 95, "w"),
        ("gegenkto", "Gegenkto", 76, "e"),
        ("id", "ID", 64, "e"),
        ("renr", "ReNr", 76, "e"),
    ]

    SORTIERBARE_SPALTEN: set[str] = {
        "datum",
        "gebuehren",
        "auslagen",
        "fremdgeld",
        "ust",
        "sb",
        "konto",
        "gegenkto",
    }

    def __init__(self, root: tk.Tk, params: dict[str, str], version: str = APP_VERSION, stand: str = APP_DATE) -> None:
        self.root = root
        self.params = params
        self.version = (version or APP_VERSION).lstrip("Vv")
        self.stand_datum = stand or APP_DATE

        self.siu = SiuManager()
        self.lokal_siu_path_active: Path = self.siu.lokal_siu_path

        self.az_jahr = params.get("az_jahr", "")
        self.az_nr = params.get("az_nr", "")
        self.az = params.get("az", "")
        self.sachbearbeiter = params.get("sachbearbeiter", "")
        self.adresse_id = params.get("adresse_id", "0")
        self.rubrum = params.get("rubrum", "")

        self.fenster_x: int | None = None
        self.fenster_y: int | None = None
        self.fenster_b: int = 1180
        self.fenster_h: int = 620
        self.aufsteigend: bool = False
        self.font_size: int = 9
        self.aktiv_db_modus: str = "network"

        self._sort_col: str = "datum"
        self._sort_reverse: bool = True
        self.spalten_breiten: dict[str, int] = {cid: width for cid, _, width, _ in self.COLUMNS}
        self._col_save_after_id: str | None = None
        self._geom_save_after_id: str | None = None

        self.db_cfg: DbConfig = DbConfig(backend="postgres", mdb_spiegel_aktiv=False, akten_mdb_spiegel_aktiv=False)
        self.repo: FibuRepository = FibuRepository(self.siu, self.db_cfg)
        self.journal = OfflinePgJournal(self.siu)
        self.systemstatus: dict[str, object] = lese_systemstatus(self.siu)

        self.zeilen_daten: list[dict[str, Any]] = []
        self.summen: dict[str, Decimal] = {
            "gebuehren": Decimal("0.00"),
            "auslagen": Decimal("0.00"),
            "fremdgeld": Decimal("0.00"),
            "nettoerloes": Decimal("0.00"),
        }

        self.lbl_ampel_symbol: tk.Label | None = None
        self.var_status = tk.StringVar(value="Bereit")
        self.var_summen = tk.StringVar(
            value="Gebühren: 0,00 € - Auslagen: 0,00 € - Fremdgeld: 0,00 € - Nettoerlös: 0,00 €"
        )

        self._konfiguration_laden()
        self._aktualisiere_systemstatus(pruefen_live=True)
        self._fenster_aufbauen()
        self.liste_neu_aufbauen()

    # -----------------------------------------------------------------------
    # Zentrierte Dialoge & Meldungen im Bereich des Hauptfensters
    # -----------------------------------------------------------------------

    def _positioniere_im_hauptfenster(self, win: tk.Toplevel, width: int | None = None, height: int | None = None) -> None:
        self.root.update_idletasks()
        win.update_idletasks()

        w = int(width) if width is not None else max(320, int(win.winfo_reqwidth()))
        h = int(height) if height is not None else max(140, int(win.winfo_reqheight()))

        rx = int(self.root.winfo_rootx())
        ry = int(self.root.winfo_rooty())
        rw = int(self.root.winfo_width())
        rh = int(self.root.winfo_height())

        if rw <= 1 or rh <= 1:
            rw = self.fenster_b
            rh = self.fenster_h

        pos_x = rx + max(0, (rw - w) // 2)
        pos_y = ry + max(0, (rh - h) // 2)

        sw = int(self.root.winfo_screenwidth())
        sh = int(self.root.winfo_screenheight())
        if pos_x + w > sw:
            pos_x = max(0, sw - w)
        if pos_y + h > sh:
            pos_y = max(0, sh - h)
        if pos_x < 0:
            pos_x = 0
        if pos_y < 0:
            pos_y = 0

        if width is not None and height is not None:
            win.geometry(f"{w}x{h}+{pos_x}+{pos_y}")
        else:
            win.geometry(f"+{pos_x}+{pos_y}")
        win.lift()

    def _zeige_meldung(self, title: str, text: str, art: str = "info", parent: tk.Misc | None = None) -> bool:
        host = parent if parent is not None else self.root
        dlg = tk.Toplevel(host)
        dlg.title(title)
        dlg.transient(host)
        dlg.grab_set()
        dlg.resizable(False, False)

        result = {"ok": False}
        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        icon_map = {
            "info": ("ℹ", "#2563eb"),
            "warn": ("⚠", "#d97706"),
            "error": ("✖", "#dc2626"),
            "yesno": ("?", "#2563eb"),
        }
        sym, color = icon_map.get(art, ("ℹ", "#2563eb"))
        tk.Label(frm, text=sym, fg=color, font=("Segoe UI", 18, "bold")).grid(row=0, column=0, sticky="nw", padx=(0, 12))
        ttk.Label(frm, text=text, wraplength=420, justify=tk.LEFT).grid(row=0, column=1, sticky="w", pady=(2, 12))

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=1, column=0, columnspan=2, sticky="e")

        def on_yes(_e=None) -> None:
            result["ok"] = True
            dlg.destroy()

        def on_no(_e=None) -> None:
            result["ok"] = False
            dlg.destroy()

        if art == "yesno":
            btn_ja = ttk.Button(btn_bar, text="Ja", command=on_yes)
            btn_ja.pack(side=tk.LEFT, padx=(0, 6))
            ttk.Button(btn_bar, text="Nein", command=on_no).pack(side=tk.LEFT)
            dlg.bind("<Return>", on_yes)
            dlg.bind("<Escape>", on_no)
            btn_ja.focus_set()
        else:
            btn_ok = ttk.Button(btn_bar, text="OK", command=on_yes)
            btn_ok.pack(side=tk.LEFT)
            dlg.bind("<Return>", on_yes)
            dlg.bind("<Escape>", on_yes)
            btn_ok.focus_set()

        dlg.protocol("WM_DELETE_WINDOW", on_no if art == "yesno" else on_yes)
        self._positioniere_im_hauptfenster(dlg)
        host.wait_window(dlg)
        return result["ok"]

    def _msg_info(self, title: str, text: str, parent: tk.Misc | None = None) -> None:
        self._zeige_meldung(title, text, art="info", parent=parent)

    def _msg_warn(self, title: str, text: str, parent: tk.Misc | None = None) -> None:
        self._zeige_meldung(title, text, art="warn", parent=parent)

    def _msg_error(self, title: str, text: str, parent: tk.Misc | None = None) -> None:
        self._zeige_meldung(title, text, art="error", parent=parent)

    def _msg_yesno(self, title: str, text: str, parent: tk.Misc | None = None) -> bool:
        return self._zeige_meldung(title, text, art="yesno", parent=parent)

    # -----------------------------------------------------------------------
    # Konfiguration, Aktes-Zustand & Spaltenbreiten
    # -----------------------------------------------------------------------

    def _find_lokal_siu(self) -> Path:
        for name in ("lokal.siu", "Lokal.siu"):
            p = self.siu.pfad_lokal / name
            if p.exists():
                return p
        return self.siu.lokal_siu_path

    def _formatiere_spaltenbreiten_str(self) -> str:
        return ";".join(
            f"{cid}:{max(35, int(self.spalten_breiten.get(cid, default_w)))}"
            for cid, _, default_w, _ in self.COLUMNS
        )

    def _parse_spaltenbreiten_str(self, raw_str: str) -> None:
        defaults = {cid: width for cid, _, width, _ in self.COLUMNS}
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

    def _uebernehme_aktiven_zustand_aus_aktes(self) -> tuple[str, DbConfig]:
        """
        Übernimmt ausschließlich den in Aktes aktiven Online-/Offline-Zustand
        inklusive des aktiven Basisverzeichnisses.
        """
        from si_core.siu_io import lese_aktiven_basis_pfad

        self.siu.reload()
        self.aktiv_basis_pfad = lese_aktiven_basis_pfad(self.siu)
        modus_siu = (lese_aktiven_db_modus(self.siu) or "network").strip().lower()

        if modus_siu == "offline" and ist_offline_pg_konfiguriert(self.siu):
            off_ok, _, _ = pruefe_offline_pg_verfuegbar(self.siu, timeout_sek=1.5)
            if off_ok:
                off_cfg = baue_offline_pg_db_config(self.siu, mdb_spiegel_aktiv=False)
                off_cfg.backend = "postgres"
                off_cfg.mdb_spiegel_aktiv = False
                off_cfg.akten_mdb_spiegel_aktiv = False
                return "offline", off_cfg

        basis_cfg = lade_db_config_aus_siu(self.siu)
        netz_cfg = DbConfig(
            backend="postgres",
            mdb_spiegel_aktiv=False,
            akten_mdb_spiegel_aktiv=False,
            pg_host=basis_cfg.pg_host,
            pg_port=basis_cfg.pg_port,
            pg_dbname=basis_cfg.pg_dbname,
            pg_user=basis_cfg.pg_user,
            pg_password=basis_cfg.pg_password,
            pg_sslmode=basis_cfg.pg_sslmode,
        )
        return "network", netz_cfg

    def _konfiguration_laden(self) -> None:
        self.siu.reload()
        siu_path = self._find_lokal_siu()
        self.lokal_siu_path_active = siu_path
        cp = read_ini_safe(siu_path)

        x_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "X", "")
        y_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "Y", "")
        b_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "Breite", "")
        h_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "Hoehe", "")
        auf_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "Aufsteigend", "0").strip()
        sz_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "Schriftgroesse", "9").strip()
        sort_col_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "SortSpalte", "datum").strip().lower()
        sort_rev_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "SortAbsteigend", "").strip().lower()
        breiten_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "SpaltenBreiten", "")

        for raw, attr, min_v in ((x_raw, "fenster_x", -3200), (y_raw, "fenster_y", -3200)):
            if raw:
                try:
                    val = int(round(float(raw.replace(",", "."))))
                    if val >= min_v:
                        setattr(self, attr, val)
                except ValueError:
                    pass

        for raw, attr, min_v in ((b_raw, "fenster_b", 600), (h_raw, "fenster_h", 360)):
            if raw:
                try:
                    val = int(round(float(raw.replace(",", "."))))
                    if val >= min_v:
                        setattr(self, attr, val)
                except ValueError:
                    pass

        self.aufsteigend = auf_raw in ("1", "-1", "true", "yes")
        if sort_col_raw in self.SORTIERBARE_SPALTEN:
            self._sort_col = sort_col_raw
        else:
            self._sort_col = "datum"

        if sort_rev_raw != "":
            self._sort_reverse = sort_rev_raw in ("1", "-1", "true", "yes")
        else:
            self._sort_reverse = not self.aufsteigend
        self.aufsteigend = not self._sort_reverse

        self._parse_spaltenbreiten_str(breiten_raw)

        try:
            self.font_size = max(7, min(20, int(round(float(sz_raw.replace(",", "."))))))
        except ValueError:
            self.font_size = 9

        geaendert = False
        if not cp.has_section(self.SEKTION_LOKAL):
            cp.add_section(self.SEKTION_LOKAL)
            geaendert = True
        defaults = {
            "X": str(self.fenster_x if self.fenster_x is not None else 25),
            "Y": str(self.fenster_y if self.fenster_y is not None else 25),
            "Breite": str(self.fenster_b),
            "Hoehe": str(self.fenster_h),
            "Aufsteigend": "1" if self.aufsteigend else "0",
            "SortSpalte": self._sort_col,
            "SortAbsteigend": "1" if self._sort_reverse else "0",
            "SpaltenBreiten": self._formatiere_spaltenbreiten_str(),
            "Schriftgroesse": str(self.font_size),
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

        self.aktiv_db_modus, self.db_cfg = self._uebernehme_aktiven_zustand_aus_aktes()
        self.repo = FibuRepository(self.siu, self.db_cfg)
        self.journal = OfflinePgJournal(self.siu)

    def _lese_aktuelle_spaltenbreiten_aus_tree(self) -> None:
        if not hasattr(self, "tree") or not self.tree.winfo_exists():
            return
        for cid, _, default_w, _ in self.COLUMNS:
            try:
                w_akt = int(self.tree.column(cid, "width"))
                if w_akt >= 35:
                    self.spalten_breiten[cid] = w_akt
            except Exception:
                self.spalten_breiten.setdefault(cid, default_w)

    def _speichere_spalten_und_sortierung(self) -> None:
        try:
            self._lese_aktuelle_spaltenbreiten_aus_tree()
            target = self._find_lokal_siu()
            cp = read_ini_safe(target)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "Aufsteigend", "1" if not self._sort_reverse else "0")
            cp.set(self.SEKTION_LOKAL, "SortSpalte", self._sort_col)
            cp.set(self.SEKTION_LOKAL, "SortAbsteigend", "1" if self._sort_reverse else "0")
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
            self._col_save_after_id = self.root.after(250, self._speichere_spalten_und_sortierung)
        except Exception:
            pass

    def _speichere_konfiguration(self) -> None:
        try:
            self._lese_aktuelle_spaltenbreiten_aus_tree()
            target = self._find_lokal_siu()
            cp = read_ini_safe(target)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)

            if self.root.winfo_exists() and self.root.state() not in ("iconic", "zoomed"):
                self.root.update_idletasks()
                x = int(self.root.winfo_x())
                y = int(self.root.winfo_y())
                w = int(self.root.winfo_width())
                h = int(self.root.winfo_height())
                if w >= 400 and h >= 250 and x >= -3200 and y >= -3200:
                    self.fenster_x = x
                    self.fenster_y = y
                    self.fenster_b = w
                    self.fenster_h = h
                    cp.set(self.SEKTION_LOKAL, "X", str(x))
                    cp.set(self.SEKTION_LOKAL, "Y", str(y))
                    cp.set(self.SEKTION_LOKAL, "Breite", str(w))
                    cp.set(self.SEKTION_LOKAL, "Hoehe", str(h))

            cp.set(self.SEKTION_LOKAL, "Aufsteigend", "1" if not self._sort_reverse else "0")
            cp.set(self.SEKTION_LOKAL, "SortSpalte", self._sort_col)
            cp.set(self.SEKTION_LOKAL, "SortAbsteigend", "1" if self._sort_reverse else "0")
            cp.set(self.SEKTION_LOKAL, "SpaltenBreiten", self._formatiere_spaltenbreiten_str())
            cp.set(self.SEKTION_LOKAL, "Schriftgroesse", str(int(self.font_size)))
            cp.set(self.SEKTION_LOKAL, "Version", self.version)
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
        try:
            self._geom_save_after_id = self.root.after(300, self._speichere_konfiguration)
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # Systemstatus (übernommen aus Aktes) & UI
    # -----------------------------------------------------------------------

    def _ist_pg_online(self) -> bool:
        return bool(self.systemstatus.get("pg_online"))

    def _ist_netz_online(self) -> bool:
        return bool(self.systemstatus.get("netz_online"))

    def _aktualisiere_fenstertitel(self) -> None:
        if not hasattr(self, "root") or not self.root.winfo_exists():
            return
        az_info = f"{self.az} " if self.az else ""
        rub_info = f"{self.rubrum} " if self.rubrum else ""
        tag = "OFFLINE-PG" if self.aktiv_db_modus == "offline" else "ONLINE-PG"
        self.root.title(f"SI Aktenbuchhaltung {az_info}{rub_info}V {self.version} [{tag}]".strip())

    def _aktualisiere_systemstatus(self, pruefen_live: bool = True) -> dict[str, object]:
        self.aktiv_db_modus, self.db_cfg = self._uebernehme_aktiven_zustand_aus_aktes()
        self.repo = FibuRepository(self.siu, self.db_cfg)

        basis_cfg = lade_db_config_aus_siu(self.siu)
        status = ermittle_ampel_und_db_status(self.siu, basis_cfg, timeout_sek=1.5)
        self.systemstatus = status
        if self.lbl_ampel_symbol is not None and self.lbl_ampel_symbol.winfo_exists():
            self.lbl_ampel_symbol.configure(fg=str(status.get("ampel_farbe") or "#dc2626"))
        self._aktualisiere_fenstertitel()
        return status

    def _finde_aktenbh_icon(self) -> Path | None:
        kandidaten = [
            get_bundled_resource("aktenbh.ico"),
            Path(__file__).resolve().parent / "aktenbh.ico",
            self.siu.pfad_prog / "aktenbh.ico",
            getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "aktenbh.ico",
            self.siu.pfad_lokal / "Icons" / "aktenbh.ico",
        ]
        for ic in kandidaten:
            if ic is not None and ic.exists() and ic.is_file():
                return ic
        return None

    def _fenster_aufbauen(self) -> None:
        self._aktualisiere_fenstertitel()

        if self.fenster_x is not None and self.fenster_y is not None:
            self.root.geometry(f"{self.fenster_b}x{self.fenster_h}+{self.fenster_x}+{self.fenster_y}")
        else:
            self.root.geometry(f"{self.fenster_b}x{self.fenster_h}")

        ico = self._finde_aktenbh_icon()
        if platform.system() == "Windows" and ico and ico.exists():
            try:
                self.root.iconbitmap(default=str(ico))
            except tk.TclError:
                pass

        top_bar = ttk.Frame(self.root, padding=(8, 6))
        top_bar.pack(fill=tk.X)

        ttk.Button(top_bar, text="Buchen", command=self.dialog_buchen).pack(side=tk.LEFT, padx=2)
        ttk.Button(top_bar, text="Rechnung", command=self.dialog_rechnung).pack(side=tk.LEFT, padx=2)
        ttk.Button(top_bar, text="AuslPausch", command=self.dialog_auslpausch).pack(side=tk.LEFT, padx=2)
        ttk.Button(top_bar, text="OPL5", command=self.opl5_ausfuehren).pack(side=tk.LEFT, padx=2)
        ttk.Button(top_bar, text="Ausgeben", command=self.ausgeben_rtf).pack(side=tk.LEFT, padx=(10, 2))
        ttk.Button(top_bar, text="Laden", command=self.liste_neu_aufbauen).pack(side=tk.LEFT, padx=2)
        ttk.Button(top_bar, text="schließen", command=self._beenden).pack(side=tk.RIGHT, padx=2)

        sum_bar = ttk.Frame(self.root, padding=(8, 2))
        sum_bar.pack(fill=tk.X)
        ttk.Label(
            sum_bar,
            textvariable=self.var_summen,
            font=("Consolas", self.font_size, "bold"),
        ).pack(side=tk.LEFT)

        list_frame = ttk.Frame(self.root, padding=(8, 4))
        list_frame.pack(fill=tk.BOTH, expand=True)
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)

        col_ids = [c[0] for c in self.COLUMNS]
        self.tree = ttk.Treeview(list_frame, columns=col_ids, show="headings", selectmode="browse")
        for cid, title, default_w, anc in self.COLUMNS:
            w_saved = max(35, int(self.spalten_breiten.get(cid, default_w)))
            if cid in self.SORTIERBARE_SPALTEN:
                self.tree.heading(cid, text=title, command=lambda c=cid: self._on_heading_click(c))
            else:
                self.tree.heading(cid, text=title)
            self.tree.column(cid, width=w_saved, minwidth=35, anchor=anc, stretch=(cid == "text"))

        self._aktualisiere_spaltenkoepfe()

        ysb = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.tree.yview)
        xsb = ttk.Scrollbar(list_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")

        self.tree.bind("<Double-Button-1>", self._bei_doppelklick_loeschen)
        self.tree.bind("<ButtonRelease-1>", self._schedule_spaltenbreiten_speichern)

        status_bar = ttk.Frame(self.root, padding=(8, 4))
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)
        self.lbl_ampel_symbol = tk.Label(
            status_bar,
            text="●",
            fg=str(self.systemstatus.get("ampel_farbe") or "#dc2626"),
            font=("Segoe UI", 12, "bold"),
        )
        self.lbl_ampel_symbol.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Label(status_bar, textvariable=self.var_status).pack(side=tk.LEFT)

        self.root.bind("<Configure>", self._schedule_geometrie_speichern)
        self.root.protocol("WM_DELETE_WINDOW", self._beenden)

    # -----------------------------------------------------------------------
    # Sortierung & Rendering der Buchungsliste
    # -----------------------------------------------------------------------

    def _aktualisiere_spaltenkoepfe(self) -> None:
        if not hasattr(self, "tree"):
            return
        for cid, title, _, _ in self.COLUMNS:
            if cid in self.SORTIERBARE_SPALTEN and self._sort_col == cid:
                pfeil = " ▼" if self._sort_reverse else " ▲"
                self.tree.heading(cid, text=f"{title}{pfeil}")
            else:
                self.tree.heading(cid, text=title)

    def _sortiere_zeilen_daten(self) -> None:
        if not self.zeilen_daten or self._sort_col not in self.SORTIERBARE_SPALTEN:
            return
        key_map = {
            "datum": lambda z: (z["datum_sort"], z["id"]),
            "gebuehren": lambda z: (z["gebuehren_num"], z["datum_sort"], z["id"]),
            "auslagen": lambda z: (z["auslagen_num"], z["datum_sort"], z["id"]),
            "fremdgeld": lambda z: (z["fremdgeld_num"], z["datum_sort"], z["id"]),
            "ust": lambda z: (z["ust_num"], z["datum_sort"], z["id"]),
            "sb": lambda z: (z["sb"].lower(), z["datum_sort"], z["id"]),
            "konto": lambda z: (z["konto_num"], z["datum_sort"], z["id"]),
            "gegenkto": lambda z: (z["gegenkto_num"], z["datum_sort"], z["id"]),
        }
        key_fn = key_map.get(self._sort_col)
        if key_fn is not None:
            self.zeilen_daten.sort(key=key_fn, reverse=self._sort_reverse)

    def _fuelle_tree_aus_zeilen(self) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for idx, z in enumerate(self.zeilen_daten):
            self.tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(
                    z["datum"],
                    z["gebuehren"],
                    z["auslagen"],
                    z["fremdgeld"],
                    z["netto"],
                    z["steuer"],
                    z["ust"],
                    z["konto"],
                    z["text"],
                    z["sb"],
                    z["gegenkto"],
                    z["id"],
                    z["renr"],
                ),
            )

    def _on_heading_click(self, col_id: str) -> None:
        if col_id not in self.SORTIERBARE_SPALTEN:
            return
        if self._sort_col == col_id:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_col = col_id
            self._sort_reverse = col_id in ("datum", "gebuehren", "auslagen", "fremdgeld")
        self.aufsteigend = not self._sort_reverse
        self._sortiere_zeilen_daten()
        self._aktualisiere_spaltenkoepfe()
        self._fuelle_tree_aus_zeilen()
        self._speichere_spalten_und_sortierung()

    # -----------------------------------------------------------------------
    # PostgreSQL & SQLite-Cache
    # -----------------------------------------------------------------------

    def _connect_pg(self):
        if psycopg is None:
            raise RuntimeError("Das Paket 'psycopg' ist nicht installiert.")
        if not self.db_cfg.pg_host:
            raise RuntimeError("Kein PostgreSQL-Host konfiguriert.")
        return psycopg.connect(
            host=self.db_cfg.pg_host,
            port=self.db_cfg.pg_port,
            dbname=self.db_cfg.pg_dbname or "sokoiur_adressen",
            user=self.db_cfg.pg_user,
            password=self.db_cfg.pg_password,
            sslmode=self.db_cfg.pg_sslmode or "prefer",
            connect_timeout=3,
        )

    def _lade_aktenbuchungen_pg_oder_cache(self) -> tuple[list[dict[str, Any]], str]:
        if not self.az_jahr or not self.az_nr:
            return [], "postgres"

        jahr_i = _to_int(self.az_jahr, 0)
        nr_i = _to_int(self.az_nr, 0)

        if self._ist_pg_online():
            try:
                if self.aktiv_db_modus == "network":
                    sync_pending_aktenkonto_to_postgres(self.siu, self.db_cfg)
                self.repo.ensure_postgres_schema()
                with self._connect_pg() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            SELECT
                                id,
                                rechnungsnr,
                                gegenkonto,
                                wert,
                                betrag,
                                finanzkonto,
                                ust,
                                azjahr,
                                aznr,
                                text,
                                sachbearbeit,
                                euumsatz
                            FROM public.aktenkonto
                            WHERE azjahr = %s AND aznr = %s
                            ORDER BY wert DESC, id DESC;
                            """,
                            (jahr_i, nr_i),
                        )
                        cols = [d[0] for d in cur.description]
                        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
                return rows, "offline_pg" if self.aktiv_db_modus == "offline" else "postgres"
            except Exception:
                pass

        return [], "offline"

    def _berechne_zeilen_und_summen(self, rohdaten: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Decimal]]:
        geb_sum = Decimal("0.00")
        aus_sum = Decimal("0.00")
        fremd_sum = Decimal("0.00")
        netto_erloes = Decimal("0.00")

        zeilen: list[dict[str, Any]] = []
        for row in rohdaten:
            dt_wert = parse_datum_flexibel(row.get("wert"), fallback=date.today())
            datum_str = dt_wert.strftime("%d.%m.%y")
            gkto = _to_int(row.get("gegenkonto"), 0)
            fkto = _to_int(row.get("finanzkonto"), 0)
            betrag_f = _to_float(row.get("betrag"), 0.0)
            ust_f = _to_float(row.get("ust"), 0.0)

            betrag_d = Decimal(str(betrag_f))
            ust_d = Decimal(str(ust_f))

            if (Decimal("100.00") + ust_d) != 0:
                netto_d = _round2(betrag_d / ((ust_d / Decimal("100.00")) + Decimal("1.00")))
                steuer_d = _round2((betrag_d / (Decimal("100.00") + ust_d)) * ust_d)
            else:
                netto_d = Decimal("0.00")
                steuer_d = Decimal("0.00")

            geb_cell = Decimal("0.00")
            aus_cell = Decimal("0.00")
            fremd_cell = Decimal("0.00")

            if gkto == 2000:
                geb_sum += betrag_d
                geb_cell = _round2(betrag_d)
                if fkto != 8400:
                    netto_erloes += netto_d
            elif gkto == 4000:
                aus_cell = _round2(betrag_d)
                aus_sum += betrag_d
            else:
                fremd_cell = _round2(betrag_d)
                fremd_sum += betrag_d

            zeilen.append(
                {
                    "id": _to_int(row.get("id"), 0),
                    "datum": datum_str,
                    "datum_sort": datum_zu_cx_serial(dt_wert),
                    "gebuehren": format_de_betrag(float(geb_cell), False),
                    "gebuehren_num": float(geb_cell),
                    "auslagen": format_de_betrag(float(aus_cell), False),
                    "auslagen_num": float(aus_cell),
                    "fremdgeld": format_de_betrag(float(fremd_cell), False),
                    "fremdgeld_num": float(fremd_cell),
                    "netto": format_de_betrag(float(netto_d), False),
                    "steuer": format_de_betrag(float(steuer_d), False),
                    "ust": format_de_betrag(ust_f, False),
                    "ust_num": float(ust_f),
                    "konto": str(fkto),
                    "konto_num": fkto,
                    "text": str(row.get("text") or ""),
                    "sb": str(row.get("sachbearbeit") or ""),
                    "gegenkto": str(gkto),
                    "gegenkto_num": gkto,
                    "renr": str(row.get("rechnungsnr") or ""),
                    "betrag_raw": betrag_d,
                }
            )

        summen = {
            "gebuehren": _round2(geb_sum),
            "auslagen": _round2(aus_sum),
            "fremdgeld": _round2(fremd_sum),
            "nettoerloes": _round2(netto_erloes),
        }
        return zeilen, summen

    def _aktualisiere_akten_summen_und_siu(self) -> None:
        geb_s = format_de_betrag(float(self.summen["gebuehren"]), False)
        aus_s = format_de_betrag(float(self.summen["auslagen"]), False)
        fremd_s = format_de_betrag(float(self.summen["fremdgeld"]), False)
        netto_s = format_de_betrag(float(self.summen["nettoerloes"]), False)

        self.var_summen.set(
            f"Gebühren: {geb_s} € - Auslagen: {aus_s} € - Fremdgeld: {fremd_s} € - Nettoerlös: {netto_s} €"
        )

        if self._ist_netz_online() and self.az_jahr and self.az_nr:
            try:
                siu_dir = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "Akten" / "Daten" / self.az_jahr / self.az_nr
                siu_dir.mkdir(parents=True, exist_ok=True)
                if not self.zeilen_daten:
                    inhalt = f"Keine Buchungen zur Akte vorhanden\r\nStand:  {date.today().strftime('%d.%m.%Y')}\r\n"
                else:
                    lines = [
                        "Summen:\r",
                        f"{geb_s} Eur Gebühren\r",
                        f"{aus_s} Eur Auslagen\r",
                        f"{fremd_s} Eur Fremdgeld\r",
                        f"{netto_s} Eur Nettoerlös\r\n",
                        f"Aktenkonto Stand: {date.today().strftime('%d.%m.%Y')}\r",
                        "Datum\t\tBetrag\tBuchungstext\r",
                    ]
                    for z in self.zeilen_daten:
                        b_fmt = format_de_betrag(float(z["betrag_raw"]), False)
                        lines.append(f"{z['datum']}\t{b_fmt}\t{z['text']}\r")
                    inhalt = "\n".join(lines)
                write_text_cp1252(siu_dir / "Aktenkto.siu", inhalt)
            except OSError:
                pass

    def liste_neu_aufbauen(self) -> None:
        self._aktualisiere_systemstatus(pruefen_live=True)

        try:
            roh, quelle = self._lade_aktenbuchungen_pg_oder_cache()
        except Exception as exc:
            roh, quelle = [], "postgres"
            self._msg_error("Datenbankfehler", f"Buchungen konnten nicht geladen werden:\n{exc}")

        self.zeilen_daten, self.summen = self._berechne_zeilen_und_summen(roh)
        self._sortiere_zeilen_daten()
        self._aktualisiere_spaltenkoepfe()
        self._fuelle_tree_aus_zeilen()

        self._aktualisiere_akten_summen_und_siu()
        ampel_txt = str(self.systemstatus.get("ampel_text") or "")
        pending = self.journal.anzahl_offen()
        quelle_map = {
            "postgres": "Online-Postgres",
            "offline_pg": "Offline-Postgres",
            "offline": "Keine Datenbank erreichbar",
        }
        quelle_txt = quelle_map.get(quelle, "Online-Postgres")
        pending_txt = f" | {pending} gepuffert" if pending > 0 else ""
        self.var_status.set(f"{ampel_txt} | {len(self.zeilen_daten)} Buchungen | {quelle_txt}{pending_txt}")

    def _naechste_buchungs_id_pg(self, pcur) -> int:
        pcur.execute("SELECT COALESCE(MAX(id), 0) FROM public.aktenkonto;")
        row = pcur.fetchone()
        max_pg = int(row[0] or 0) if row else 0
        neuer_id = max_pg + 1
        if self._ist_netz_online():
            fibu_siu = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "Fibu" / "fibu.siu"
            cp = read_ini_safe(fibu_siu)
            siu_id = get_int_flexible(cp, "LetzteBuchung", "ID", 0)
            neuer_id = max(neuer_id, siu_id + 1)
            if not cp.has_section("LetzteBuchung"):
                cp.add_section("LetzteBuchung")
            cp.set("LetzteBuchung", "ID", str(neuer_id))
            write_ini_cp1252(fibu_siu, cp)
        return neuer_id

    def _naechste_rechnungsnummer(self) -> str:
        if not self._ist_netz_online():
            return ""
        fibu_siu = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "Fibu" / "fibu.siu"
        cp = read_ini_safe(fibu_siu)
        nr = get_int_flexible(cp, "LetzteRechnung", "Nr", 0) + 1
        if not cp.has_section("LetzteRechnung"):
            cp.add_section("LetzteRechnung")
        cp.set("LetzteRechnung", "Nr", str(nr))
        write_ini_cp1252(fibu_siu, cp)

        rnr_siu = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "Fibu" / "rechnungsnummern.siu"
        rcp = read_ini_safe(rnr_siu)
        sec = str(nr)
        if not rcp.has_section(sec):
            rcp.add_section(sec)
        rcp.set(sec, "Datum", date.today().strftime("%d.%m.%Y"))
        rcp.set(sec, "Az", self.az)
        rcp.set(sec, "Rubrum", self.rubrum)
        write_ini_cp1252(rnr_siu, rcp)
        return str(nr)

    def _opl_eintrag_loeschen_oder_setzen(self, tage_ausblenden: int | None = None) -> None:
        if not self._ist_netz_online() or not self.az:
            return
        opl_siu = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "FiBu" / "opl.siu"
        cp = read_ini_safe(opl_siu)
        if not cp.has_section("AusblendenBis"):
            if tage_ausblenden is None:
                return
            cp.add_section("AusblendenBis")
        if tage_ausblenden is None:
            if cp.has_option("AusblendenBis", self.az):
                cp.remove_option("AusblendenBis", self.az)
                write_ini_cp1252(opl_siu, cp)
        else:
            ziel_serial = datum_zu_cx_serial(date.today() + timedelta(days=tage_ausblenden))
            cp.set("AusblendenBis", self.az, str(ziel_serial))
            write_ini_cp1252(opl_siu, cp)

    def _buchung_speichern_pg_oder_puffer(
        self,
        *,
        wert_dt: date,
        betrag: Decimal,
        ust: Decimal,
        gegenkonto: int,
        finanzkonto: int,
        text: str,
        rechnungsnr: str = "",
    ) -> int:
        jahr_i = _to_int(self.az_jahr, 0)
        nr_i = _to_int(self.az_nr, 0)

        if not self._ist_pg_online():
            raise RuntimeError("Weder Netzwerk-PostgreSQL noch Offline-PostgreSQL ist erreichbar.")

        self.repo.ensure_postgres_schema()
        with self._connect_pg() as conn:
            with conn.cursor() as cur:
                new_id = self._naechste_buchungs_id_pg(cur)
                if self.aktiv_db_modus == "offline" and new_id > 0:
                    cur.execute("SELECT COALESCE(MIN(id), 0) FROM public.aktenkonto WHERE id < 0;")
                    min_r = cur.fetchone()
                    new_id = (int(min_r[0] or 0) if min_r else 0) - 1
                cur.execute(
                    """
                    INSERT INTO public.aktenkonto (
                        id, rechnungsnr, gegenkonto, wert, betrag,
                        finanzkonto, ust, azjahr, aznr, text,
                        sachbearbeit, euumsatz
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        new_id,
                        rechnungsnr,
                        gegenkonto,
                        wert_dt,
                        _round2(betrag),
                        finanzkonto,
                        _round2(ust),
                        jahr_i,
                        nr_i,
                        text[:250],
                        self.sachbearbeiter[:60],
                        0,
                    ),
                )
            conn.commit()
        if self.aktiv_db_modus == "offline":
            self.journal.erfasse_aenderung(
                tabelle="aktenkonto",
                pk_spalte="id",
                pk_wert=new_id,
                operation="INSERT",
                payload={
                    "id": new_id,
                    "rechnungsnr": rechnungsnr,
                    "gegenkonto": gegenkonto,
                    "wert": wert_dt.isoformat(),
                    "betrag": float(_round2(betrag)),
                    "finanzkonto": finanzkonto,
                    "ust": float(_round2(ust)),
                    "azjahr": jahr_i,
                    "aznr": nr_i,
                    "text": text[:250],
                    "sachbearbeit": self.sachbearbeiter[:60],
                    "euumsatz": 0,
                },
            )
        self._opl_eintrag_loeschen_oder_setzen(None)
        return new_id

    def _lade_liste_aus_netz_siu(self, rel_fname: str, fallback: list[str]) -> list[str]:
        if self._ist_netz_online():
            p = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "Fibu" / rel_fname
            if p.exists() and p.is_file():
                txt, _ = detect_and_decode(p.read_bytes())
                zeilen = [z.strip() for z in txt.splitlines() if z.strip()]
                if zeilen:
                    return zeilen
        return fallback

    def dialog_buchen(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title(f"Zur Akte buchen - SokoIur V {self.version}")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        v_datum = tk.StringVar(value=date.today().strftime("%d.%m.%Y"))
        v_art = tk.StringVar(value="Einzahlung")
        v_betrag = tk.StringVar(value="0,00")
        ust_werte = self._lade_liste_aus_netz_siu("umsatzsteuersaetze.siu", ["19", "7", "0"])
        v_ust = tk.StringVar(value=ust_werte[0])
        geld_werte = self._lade_liste_aus_netz_siu("Finanzkonten.siu", ["1200 Bank", "1000 Kasse"])
        v_geld = tk.StringVar(value=geld_werte[0])
        v_kategorie = tk.StringVar(value="2000")
        v_text = tk.StringVar(value="Zahlung")

        ttk.Label(frm, text="Akte:").grid(row=0, column=0, sticky="e", padx=6, pady=3)
        ttk.Label(frm, text=f"{self.az}  {self.rubrum}".strip()).grid(row=0, column=1, sticky="w", pady=3)

        ttk.Label(frm, text="Datum:").grid(row=1, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=v_datum, width=16).grid(row=1, column=1, sticky="w", pady=3)

        ttk.Label(frm, text="Vorgang:").grid(row=2, column=0, sticky="e", padx=6, pady=3)
        ttk.Combobox(frm, textvariable=v_art, values=["Einzahlung", "Auszahlung"], state="readonly", width=16).grid(row=2, column=1, sticky="w", pady=3)

        ttk.Label(frm, text="Betrag (€):").grid(row=3, column=0, sticky="e", padx=6, pady=3)
        ent_bet = ttk.Entry(frm, textvariable=v_betrag, width=16)
        ent_bet.grid(row=3, column=1, sticky="w", pady=3)

        ttk.Label(frm, text="USt %:").grid(row=4, column=0, sticky="e", padx=6, pady=3)
        ttk.Combobox(frm, textvariable=v_ust, values=ust_werte, width=12).grid(row=4, column=1, sticky="w", pady=3)

        ttk.Label(frm, text="GeldKto:").grid(row=5, column=0, sticky="e", padx=6, pady=3)
        ttk.Combobox(frm, textvariable=v_geld, values=geld_werte, width=28).grid(row=5, column=1, sticky="ew", pady=3)

        rb_frm = ttk.Frame(frm)
        rb_frm.grid(row=6, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Radiobutton(rb_frm, text="Gebühren (2000)", variable=v_kategorie, value="2000").pack(side=tk.LEFT, padx=4)
        ttk.Radiobutton(rb_frm, text="Auslagen (4000)", variable=v_kategorie, value="4000").pack(side=tk.LEFT, padx=4)
        ttk.Radiobutton(rb_frm, text="Fremdgeld (6000)", variable=v_kategorie, value="6000").pack(side=tk.LEFT, padx=4)

        ttk.Label(frm, text="Text:").grid(row=7, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=v_text, width=38).grid(row=7, column=1, sticky="ew", pady=3)
        ent_bet.focus_set()

        def ausfuehren(_e=None):
            bet_f = _to_float(v_betrag.get(), 0.0)
            if bet_f == 0.0:
                self._msg_warn("0 Euro buchen???", "Das Buchen von 0,00 € macht keinen Sinn!", parent=dlg)
                return
            dt_w = parse_datum_flexibel(v_datum.get(), fallback=date.today())
            ust_d = Decimal(str(_to_float(v_ust.get(), 0.0)))
            bet_d = Decimal(str(abs(bet_f)))
            if v_art.get() != "Einzahlung":
                bet_d = -bet_d
            gkto = _to_int(v_kategorie.get(), 2000)
            fkto_str = v_geld.get().strip().split(" ", 1)[0]
            fkto = _to_int(fkto_str, 1200)
            try:
                self._buchung_speichern_pg_oder_puffer(
                    wert_dt=dt_w,
                    betrag=bet_d,
                    ust=ust_d,
                    gegenkonto=gkto,
                    finanzkonto=fkto,
                    text=v_text.get().strip() or "Zahlung",
                    rechnungsnr="",
                )
                dlg.destroy()
                self.liste_neu_aufbauen()
            except Exception as exc:
                self._msg_error("Buchungsfehler", str(exc), parent=dlg)

        btns = ttk.Frame(frm)
        btns.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="Buchen", command=ausfuehren).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Return>", ausfuehren)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self._positioniere_im_hauptfenster(dlg)

    def dialog_rechnung(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title(f"Rechnung manuell buchen - SokoIur V {self.version}")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        v_datum = tk.StringVar(value=date.today().strftime("%d.%m.%Y"))
        v_art = tk.StringVar(value="Rechnung")
        v_betrag = tk.StringVar(value="0,00")
        ust_werte = self._lade_liste_aus_netz_siu("umsatzsteuersaetze.siu", ["19", "7", "0"])
        v_ust = tk.StringVar(value=ust_werte[0])
        v_rnr_vergeben = tk.BooleanVar(value=False)
        v_text = tk.StringVar(value="Honorar / Rechnung")

        ttk.Label(frm, text="Akte:").grid(row=0, column=0, sticky="e", padx=6, pady=3)
        ttk.Label(frm, text=f"{self.az}  {self.rubrum}".strip()).grid(row=0, column=1, sticky="w", pady=3)

        ttk.Label(frm, text="Datum:").grid(row=1, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=v_datum, width=16).grid(row=1, column=1, sticky="w", pady=3)

        ttk.Label(frm, text="Belegart:").grid(row=2, column=0, sticky="e", padx=6, pady=3)
        ttk.Combobox(frm, textvariable=v_art, values=["Rechnung", "Gutschrift"], state="readonly", width=16).grid(row=2, column=1, sticky="w", pady=3)

        ttk.Label(frm, text="Brutto Betrag (€):").grid(row=3, column=0, sticky="e", padx=6, pady=3)
        ent_bet = ttk.Entry(frm, textvariable=v_betrag, width=16)
        ent_bet.grid(row=3, column=1, sticky="w", pady=3)

        ttk.Label(frm, text="incl. USt %:").grid(row=4, column=0, sticky="e", padx=6, pady=3)
        ttk.Combobox(frm, textvariable=v_ust, values=ust_werte, width=12).grid(row=4, column=1, sticky="w", pady=3)

        ttk.Label(frm, text="GeldKto:").grid(row=5, column=0, sticky="e", padx=6, pady=3)
        ttk.Label(frm, text="8400 Honorarkonto").grid(row=5, column=1, sticky="w", pady=3)

        ttk.Checkbutton(frm, text="Fortlaufende Rechnungsnummer vergeben", variable=v_rnr_vergeben).grid(row=6, column=1, sticky="w", pady=4)

        ttk.Label(frm, text="Text:").grid(row=7, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=v_text, width=38).grid(row=7, column=1, sticky="ew", pady=3)
        ent_bet.focus_set()

        def ausfuehren(_e=None):
            bet_f = _to_float(v_betrag.get(), 0.0)
            if bet_f == 0.0:
                self._msg_warn("0 Euro buchen???", "Das Buchen von 0,00 € macht keinen Sinn!", parent=dlg)
                return
            dt_w = parse_datum_flexibel(v_datum.get(), fallback=date.today())
            ust_d = Decimal(str(_to_float(v_ust.get(), 0.0)))
            bet_d = Decimal(str(abs(bet_f)))
            if v_art.get() != "Gutschrift":
                bet_d = -bet_d

            rnr_str = self._naechste_rechnungsnummer() if v_rnr_vergeben.get() else ""
            basis_txt = v_text.get().strip() or "Rechnung"
            final_txt = f"RNr{rnr_str}-{basis_txt}"[:59] if rnr_str else basis_txt[:59]

            try:
                self._buchung_speichern_pg_oder_puffer(
                    wert_dt=dt_w,
                    betrag=bet_d,
                    ust=ust_d,
                    gegenkonto=2000,
                    finanzkonto=8400,
                    text=final_txt,
                    rechnungsnr=rnr_str,
                )
                dlg.destroy()
                self.liste_neu_aufbauen()
            except Exception as exc:
                self._msg_error("Buchungsfehler", str(exc), parent=dlg)

        btns = ttk.Frame(frm)
        btns.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="Buchen", command=ausfuehren).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Return>", ausfuehren)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self._positioniere_im_hauptfenster(dlg)

    def dialog_auslpausch(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Nettoauslage umbuchen")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(
            frm,
            text="Umbuchung einer USt-pflichtigen Nettoauslage (über 4000 / 1360 / 2000 / 8400).\n"
            "Bitte den Nettobetrag eingeben (auch negativ für Rück-/Gegenbuchung):",
            justify=tk.LEFT,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        v_netto = tk.StringVar(value="0,00")
        ent = ttk.Entry(frm, textvariable=v_netto, width=16)
        ent.grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 10))
        ent.focus_set()

        def ausfuehren(_e=None):
            val_f = _to_float(v_netto.get(), 0.0)
            if val_f == 0.0:
                dlg.destroy()
                return
            netto_d = Decimal(str(abs(val_f)))
            vorzeichen = Decimal("-1") if val_f < 0.0 else Decimal("1")
            heute = date.today()
            txt = (
                "Storno Umbuchung USt-pflichtige Nettoauslage"
                if val_f < 0.0
                else "Umbuchung USt-pflichtige Nettoauslage"
            )
            try:
                self._buchung_speichern_pg_oder_puffer(
                    wert_dt=heute,
                    betrag=vorzeichen * netto_d,
                    ust=Decimal("0.00"),
                    gegenkonto=4000,
                    finanzkonto=1360,
                    text=txt,
                )
                self._buchung_speichern_pg_oder_puffer(
                    wert_dt=heute,
                    betrag=-vorzeichen * netto_d,
                    ust=Decimal("0.00"),
                    gegenkonto=2000,
                    finanzkonto=1360,
                    text=txt,
                )
                self._buchung_speichern_pg_oder_puffer(
                    wert_dt=heute,
                    betrag=vorzeichen * netto_d,
                    ust=Decimal("0.00"),
                    gegenkonto=2000,
                    finanzkonto=8400,
                    text=txt,
                )
                dlg.destroy()
                self.liste_neu_aufbauen()
            except Exception as exc:
                self._msg_error("Fehler bei Auslagenpauschale", str(exc), parent=dlg)

        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, columnspan=2, sticky="ew")
        ttk.Button(btns, text="Umbuchen", command=ausfuehren).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Return>", ausfuehren)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self._positioniere_im_hauptfenster(dlg)

    def opl5_ausfuehren(self) -> None:
        if not self.az:
            return
        if not self._ist_netz_online():
            self._msg_info(
                "Netzwerkpfad offline",
                "OPL5 wird im Online-Modus in FiBu\\opl.siu geschrieben, sobald der Netzwerkpfad erreichbar ist.",
            )
            return
        self._opl_eintrag_loeschen_oder_setzen(35)
        self.var_status.set(f"Akte {self.az} für 5 Wochen in OPL ausgeblendet.")

    def _bei_doppelklick_loeschen(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        try:
            idx = int(sel[0])
            row = self.zeilen_daten[idx]
        except (ValueError, IndexError):
            return

        ds_id = _to_int(row.get("id"), 0)
        if ds_id == 0:
            return

        if not self._msg_yesno(
            "Eintrag löschen?",
            f"Soll der aktuelle Datensatz ID {ds_id} ({row.get('datum')} | {row.get('text')}) wirklich gelöscht werden?",
        ):
            return

        try:
            if not self._ist_pg_online():
                raise RuntimeError("Weder Netzwerk-PostgreSQL noch Offline-PostgreSQL ist erreichbar.")
            if self.aktiv_db_modus == "offline":
                offline_pg_schreiben_und_stagen(
                    self.siu,
                    tabelle="aktenkonto",
                    pk_spalte="id",
                    pk_wert=ds_id,
                    operation="DELETE",
                    payload={"id": ds_id},
                    journal=self.journal,
                )
            else:
                with self._connect_pg() as conn:
                    with conn.cursor() as cur:
                        cur.execute("DELETE FROM public.aktenkonto WHERE id = %s;", (ds_id,))
                    conn.commit()
                self._opl_eintrag_loeschen_oder_setzen(None)
            self.liste_neu_aufbauen()
        except Exception as exc:
            self._msg_error("Löschen fehlgeschlagen", str(exc))

    def ausgeben_rtf(self) -> None:
        if not self.zeilen_daten:
            self._msg_info("Liste ist leer", "Die Ausgabe einer leeren Liste macht wenig Sinn.")
            return

        vorlage_path = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "Vorlagen" / "fibu" / "konten.rtf"
        if not vorlage_path.exists():
            self._msg_error("RTF-Vorlage fehlt", f"Die Vorlagendatei wurde nicht gefunden:\n{vorlage_path}")
            return

        try:
            nr = 1
            if self._ist_netz_online():
                netz_siu = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "netz.siu"
                ncp = read_ini_safe(netz_siu)
                nr = get_int_flexible(ncp, "Temp", "Nr", 0) + 1
                if not ncp.has_section("Temp"):
                    ncp.add_section("Temp")
                ncp.set("Temp", "Nr", str(nr))
                write_ini_cp1252(netz_siu, ncp)

            vorlage_txt, _ = detect_and_decode(vorlage_path.read_bytes())
            rtf_rows = [
                r"\par \trowd\cellx1000\cellx2000\cellx3000\cellx4000\cellx5000\cellx6000\cellx6500\cellx7500\cellx10000\cellx11000\cellx12000\cellx13000\cellx14000\pard",
                r"\intbl\b\qr Datum \cell Gebühren \cell Auslagen \cell Fremdgeld \cell Netto \cell Steuer \cell USt \cell Konto \cell\ql Text \cell Sachbearb \cell\qr Gegenkto \cell ID \cell ReNr \cell\b0\row",
            ]
            for z in self.zeilen_daten:
                rtf_rows.append(
                    f"\\intbl\\qr {z['datum']} \\cell {z['gebuehren']} \\cell {z['auslagen']} \\cell "
                    f"{z['fremdgeld']} \\cell {z['netto']} \\cell {z['steuer']} \\cell {z['ust']} \\cell "
                    f"{z['konto']} \\cell\\ql {_encode_rtf_cp1252(z['text'])} \\cell {_encode_rtf_cp1252(z['sb'])} \\cell"
                    f"\\qr {z['gegenkto']} \\cell {z['id']} \\cell {z['renr']} \\cell\\row"
                )
            rtf_rows.append(r"\pard")
            rtf_tabelle = "\n".join(rtf_rows)

            ausgabe_txt = (
                vorlage_txt.replace("###~Text#", _encode_rtf_cp1252(f"Aktenkonto {self.az} {self.rubrum}".strip()))
                .replace("###~Fuss#", _encode_rtf_cp1252(self.var_summen.get()))
                .replace("###~Datum#", _encode_rtf_cp1252(date.today().strftime("%d.%m.%Y")))
                .replace("###~Tabelle#", rtf_tabelle)
            )

            temp_dir = getattr(self, 'aktiv_basis_pfad', self.siu.pfad_netz) / "temp" if self._ist_netz_online() else (self.siu.pfad_lokal / "temp")
            temp_dir.mkdir(parents=True, exist_ok=True)
            out_file = temp_dir / f"fibu-{nr}-tmp.rtf"
            write_text_cp1252(out_file, ausgabe_txt)

            if platform.system() == "Windows":
                os.startfile(str(out_file))  # type: ignore[attr-defined]
            else:
                webbrowser.open(out_file.resolve().as_uri())
        except Exception as exc:
            self._msg_error("Fehler bei RTF-Ausgabe", str(exc))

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
        self._speichere_konfiguration()
        self.root.destroy()


def main() -> None:
    params = parse_aktenbh_cmdline(sys.argv[1:])
    if not params.get("az"):
        root_err = tk.Tk()
        root_err.withdraw()
        messagebox.showerror(
            "SI Aktenbuchhaltung – Aufruffehler",
            "Erwarteter Parameter: R;<Jahr>;<Nr>;<Sachbearbeiter>;<AdresseID>[;<Rubrum>;<Art>;<Nr>]",
            parent=root_err,
        )
        root_err.destroy()
        sys.exit(1)

    root = tk.Tk()
    SokoIurAktenBHApp(root, params=params, version=APP_VERSION, stand=APP_DATE)
    root.mainloop()


if __name__ == "__main__":
    main()