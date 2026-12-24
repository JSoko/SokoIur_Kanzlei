# -*- coding: utf-8 -*-
"""
SokoIur Fensterübersicht (si_fenster.py)
Einstiegs- und App-Modul mit Startpositions-Fix und Modularisierung in:
- Akte.si_fenster_modelle
- Akte.si_fenster_win32
- Akte.si_fenster_ui
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import shlex
import subprocess
import sys
import tkinter as tk
import uuid
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, font as tkfont, ttk
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
if _SI_CORE_DIR.exists() and str(_SI_CORE_DIR) in sys.path:
    sys.path.remove(str(_SI_CORE_DIR))
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from si_core import (  # type: ignore
    SiuManager,
    get_ini_ci,
    get_int_flexible,
    read_ini_safe,
    write_ini_cp1252,
)

try:
    from si_core import (  # type: ignore
        ermittle_arbeitsplatz_schluessel as _siu_arbeitsplatz_schluessel,
        starte_akte_programm as _siu_starte_akte_programm,
    )
except Exception:
    _siu_arbeitsplatz_schluessel = None
    _siu_starte_akte_programm = None

from Akte.si_fenster_modelle import (
    ALPHA_OHNE_FOKUS_OHNE_MAUS,
    ALPHA_VOLL,
    DEFAULT_FONT_FAMILY,
    DEFAULT_FONT_SIZE,
    DEFAULT_HEIGHT,
    DEFAULT_SPALTE_AZ_BREITE,
    DEFAULT_SPALTE_RUBRUM_BREITE,
    DEFAULT_WIDTH,
    DEFAULT_X,
    DEFAULT_Y,
    FENSTER_TITEL,
    FENSTERLISTEN_DATEINAME,
    ICON_FILENAME,
    MAX_FENSTERLISTEN,
    MAX_SCHNELLSTART,
    MIN_FONT_SIZE,
    MAX_FONT_SIZE,
    REFRESH_INTERVAL_MS,
    SEKTION_FENSTER,
    FensterEintrag,
    GespeicherteFensterListe,
    SchnellstartProgramm,
    ist_gueltiges_az,
    parse_aktes_titel,
    titel_passt_auf_filter,
)
from Akte.si_fenster_ui import _HoverTooltip, _UmbruchButtonLeiste
from Akte.si_fenster_win32 import (
    _Win32FensterHelfer,
    bring_existing_fensteruebersicht_to_front,
    _erstelle_bearbeiten_icon_photoimage,
    _erstelle_rechner_icon_photoimage,
    _erstelle_speichern_icon_photoimage,
    _erstelle_standard_programm_icon_photoimage,
)


def _get_bundled_resource(relative_path: str) -> Path | None:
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
        try:
            if cand.exists() and cand.is_file():
                return cand
        except OSError:
            continue
    return None


class FensterUebersichtApp:
    SPALTEN_TITEL: dict[str, str] = {
        "az": "Aktenzeichen / Programm",
        "rubrum": "Rubrum / Fenstertitel",
    }

    def __init__(
        self,
        win: tk.Tk | tk.Toplevel,
        siu: SiuManager | None = None,
        eigene_root: bool = True,
    ) -> None:
        self.win = win
        self.siu = siu or SiuManager()
        self.eigene_root = eigene_root
        self._win32 = _Win32FensterHelfer()
        self._eintraege_nach_iid: dict[str, FensterEintrag] = {}
        self._fenster_icon_cache: dict[str, tk.PhotoImage] = {}
        self._aktuelle_tree_icons: list[tk.PhotoImage] = []
        self._fallback_prog_icon: tk.PhotoImage | None = None
        self._refresh_job: str | None = None
        self._save_job: str | None = None
        self._hat_fokus: bool = False
        self._maus_darueber: bool = False
        self._rechner_icon: tk.PhotoImage | None = None
        self._speichern_icon: tk.PhotoImage | None = None
        self._bearbeiten_icon: tk.PhotoImage | None = None
        self._schnellstart_programme: list[SchnellstartProgramm] = []
        self._schnellstart_hotkeys: dict[str, str] = {}
        self._geometrie_speichern_aktiv: bool = False
        self._letzte_geometrie: tuple[int, int, int, int] | None = None

        if bring_existing_fensteruebersicht_to_front():
            self._beende_doppelte_instanz()
            return

        self.var_topmost = tk.BooleanVar(value=False)
        self.filter_muster: list[str] = []
        self.sort_col: str = ""
        self.sort_desc: bool = False
        self.spalte_az_breite: int = DEFAULT_SPALTE_AZ_BREITE
        self.spalte_rubrum_breite: int = DEFAULT_SPALTE_RUBRUM_BREITE
        self.font_familie: str = DEFAULT_FONT_FAMILY
        self.font_groesse: int = DEFAULT_FONT_SIZE

        try:
            self.win.withdraw()
        except Exception:
            pass

        self._einstellungen_laden()
        self._ui_aufbauen()
        self._schnellstart_buttons_und_hotkeys_aktualisieren()
        self._topmost_und_transparenz_anwenden(speichern=False)
        self._spalten_ueberschriften_aktualisieren()
        self._liste_aktualisieren()

        self._geometrie_anwenden(self.pos_x, self.pos_y, self.breite, self.hoehe)
        try:
            self.win.deiconify()
        except Exception:
            pass
        self._geometrie_anwenden(self.pos_x, self.pos_y, self.breite, self.hoehe)

        own_hwnd = self._eigener_top_hwnd()
        if bring_existing_fensteruebersicht_to_front(own_hwnd=own_hwnd):
            self._beende_doppelte_instanz()
            return

        self._aktiviere_geometrie_speichern()
        self._timer_starten()
        self.win.protocol("WM_DELETE_WINDOW", self._beenden)

    def _geometrie_anwenden(self, x: int, y: int, w: int, h: int) -> None:
        if not self.win.winfo_exists():
            return
        try:
            self.win.geometry(f"{int(w)}x{int(h)}+{int(x)}+{int(y)}")
            self.win.update_idletasks()
            self._letzte_geometrie = (int(x), int(y), int(w), int(h))
        except tk.TclError:
            pass

    def _beende_doppelte_instanz(self) -> None:
        try:
            self.win.destroy()
        except Exception:
            pass
        if self.eigene_root:
            sys.exit(0)

    def _eigener_top_hwnd(self) -> int | None:
        if not self._win32.ist_windows:
            return None
        try:
            self.win.update_idletasks()
            hwnd = int(self.win.winfo_id())
            root_hwnd = ctypes.windll.user32.GetAncestor(hwnd, 2) or hwnd
            return int(root_hwnd)
        except Exception:
            return None

    def _finde_icon(self) -> Path | None:
        kandidaten: list[Path | None] = [
            _get_bundled_resource(ICON_FILENAME),
            Path(__file__).resolve().parent / ICON_FILENAME,
            self.siu.pfad_prog / ICON_FILENAME,
            self.siu.pfad_netz / ICON_FILENAME,
            self.siu.pfad_lokal / ICON_FILENAME,
        ]
        for cand in kandidaten:
            try:
                if cand is not None and cand.exists() and cand.is_file():
                    return cand
            except OSError:
                continue
        return None

    def _icon_anwenden(self, ico: Path | None) -> None:
        if ico is None or not ico.exists():
            return
        try:
            if isinstance(self.win, tk.Toplevel):
                self.win.iconbitmap(str(ico))
            else:
                self.win.iconbitmap(default=str(ico))
        except tk.TclError:
            pass

    def _parse_schnellstart_ini(self, raw: str) -> list[SchnellstartProgramm]:
        if not raw or not raw.strip():
            return []
        try:
            data = json.loads(raw)
        except Exception:
            return []
        if not isinstance(data, list):
            return []
        ergebnis: list[SchnellstartProgramm] = []
        belegte_buchstaben: set[str] = set()
        for item in data:
            if not isinstance(item, dict):
                continue
            prog = SchnellstartProgramm.from_dict(item)
            if prog is None or prog.buchstabe in belegte_buchstaben:
                continue
            belegte_buchstaben.add(prog.buchstabe)
            ergebnis.append(prog)
            if len(ergebnis) >= MAX_SCHNELLSTART:
                break
        return ergebnis

    def _einstellungen_laden(self) -> None:
        cp = read_ini_safe(self.siu.lokal_siu_path)
        raw_x = get_int_flexible(cp, SEKTION_FENSTER, "X", DEFAULT_X)
        raw_y = get_int_flexible(cp, SEKTION_FENSTER, "Y", DEFAULT_Y)
        raw_b = max(120, get_int_flexible(cp, SEKTION_FENSTER, "Breite", DEFAULT_WIDTH))
        raw_h = max(180, get_int_flexible(cp, SEKTION_FENSTER, "Höhe", DEFAULT_HEIGHT))

        try:
            if self._win32.ist_windows:
                user32 = ctypes.windll.user32
                vx = int(user32.GetSystemMetrics(76))
                vy = int(user32.GetSystemMetrics(77))
                vw = int(user32.GetSystemMetrics(78))
                vh = int(user32.GetSystemMetrics(79))
                if vw > 0 and vh > 0:
                    sichtbar_x = min(raw_x + raw_b, vx + vw) - max(raw_x, vx)
                    sichtbar_y = min(raw_y + raw_h, vy + vh) - max(raw_y, vy)
                    if sichtbar_x < 24 or sichtbar_y < 24:
                        raw_x, raw_y = DEFAULT_X, DEFAULT_Y
            else:
                sw = int(self.win.winfo_screenwidth())
                sh = int(self.win.winfo_screenheight())
                sichtbar_x = min(raw_x + raw_b, sw) - max(raw_x, 0)
                sichtbar_y = min(raw_y + raw_h, sh) - max(raw_y, 0)
                if sichtbar_x < 24 or sichtbar_y < 24:
                    raw_x, raw_y = DEFAULT_X, DEFAULT_Y
        except Exception:
            raw_x, raw_y = DEFAULT_X, DEFAULT_Y

        self.pos_x, self.pos_y, self.breite, self.hoehe = raw_x, raw_y, raw_b, raw_h
        self._letzte_geometrie = (self.pos_x, self.pos_y, self.breite, self.hoehe)

        top_raw = get_ini_ci(cp, SEKTION_FENSTER, "ImmerImVordergrund", "0").strip().lower()
        self.var_topmost.set(top_raw in ("1", "true", "ja", "yes"))
        self.filter_muster = self._parse_filter_text(get_ini_ci(cp, SEKTION_FENSTER, "Filter", ""))

        sort_col_raw = get_ini_ci(cp, SEKTION_FENSTER, "SortierSpalte", "").strip().lower()
        self.sort_col = sort_col_raw if sort_col_raw in ("az", "rubrum") else ""
        self.sort_desc = get_ini_ci(cp, SEKTION_FENSTER, "SortierAbsteigend", "0").strip().lower() in ("1", "true", "ja", "yes")

        self.spalte_az_breite = max(50, get_int_flexible(cp, SEKTION_FENSTER, "SpalteAzBreite", DEFAULT_SPALTE_AZ_BREITE))
        self.spalte_rubrum_breite = max(80, get_int_flexible(cp, SEKTION_FENSTER, "SpalteRubrumBreite", DEFAULT_SPALTE_RUBRUM_BREITE))

        font_fam_raw = get_ini_ci(cp, SEKTION_FENSTER, "FontFamilie", DEFAULT_FONT_FAMILY).strip()
        self.font_familie = font_fam_raw or DEFAULT_FONT_FAMILY
        self.font_groesse = max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, get_int_flexible(cp, SEKTION_FENSTER, "FontGroesse", DEFAULT_FONT_SIZE)))
        self._schnellstart_programme = self._parse_schnellstart_ini(get_ini_ci(cp, SEKTION_FENSTER, "SchnellstartProgramme", ""))

    @staticmethod
    def _parse_filter_text(raw: str) -> list[str]:
        if not raw:
            return []
        teile: list[str] = []
        for linie in raw.replace("\r\n", "\n").split("\n"):
            for token in re.split(r"[;]", linie):
                t = token.strip()
                if t and t not in teile:
                    teile.append(t)
        return teile

    def _merke_spaltenbreiten_aus_ui(self) -> None:
        if not hasattr(self, "tree") or not self.tree.winfo_exists():
            return
        try:
            w_az = int(self.tree.column("az", "width"))
            w_rub = int(self.tree.column("rubrum", "width"))
            if w_az >= 40:
                self.spalte_az_breite = w_az
            if w_rub >= 60:
                self.spalte_rubrum_breite = w_rub
        except Exception:
            pass

    def _lese_aktuelle_fenstergeometrie(self) -> bool:
        if not self.win.winfo_exists():
            return False
        try:
            state = self.win.state()
            if state == "iconic":
                return False
            if state == "zoomed":
                rect = self._win32.normal_rect_fuer_hwnd(self._eigener_top_hwnd() or 0)
                if rect is not None:
                    self.pos_x, self.pos_y, self.breite, self.hoehe = rect
                    self._letzte_geometrie = rect
                    return True
                return False
            self.win.update_idletasks()
            cur_x, cur_y = int(self.win.winfo_x()), int(self.win.winfo_y())
            cur_w, cur_h = int(self.win.winfo_width()), int(self.win.winfo_height())
            if cur_w >= 120 and cur_h >= 180:
                self.pos_x, self.pos_y, self.breite, self.hoehe = cur_x, cur_y, cur_w, cur_h
                self._letzte_geometrie = (cur_x, cur_y, cur_w, cur_h)
                return True
        except tk.TclError:
            pass
        return False

    def _einstellungen_speichern(self) -> None:
        if not self.win.winfo_exists():
            return
        self._merke_spaltenbreiten_aus_ui()
        if self._geometrie_speichern_aktiv:
            self._lese_aktuelle_fenstergeometrie()

        cp = read_ini_safe(self.siu.lokal_siu_path)
        if not cp.has_section(SEKTION_FENSTER):
            cp.add_section(SEKTION_FENSTER)

        cp.set(SEKTION_FENSTER, "X", str(int(self.pos_x)))
        cp.set(SEKTION_FENSTER, "Y", str(int(self.pos_y)))
        cp.set(SEKTION_FENSTER, "Breite", str(int(self.breite)))
        cp.set(SEKTION_FENSTER, "Höhe", str(int(self.hoehe)))
        cp.set(SEKTION_FENSTER, "ImmerImVordergrund", "1" if self.var_topmost.get() else "0")
        cp.set(SEKTION_FENSTER, "Filter", "; ".join(self.filter_muster))
        cp.set(SEKTION_FENSTER, "SortierSpalte", self.sort_col)
        cp.set(SEKTION_FENSTER, "SortierAbsteigend", "1" if self.sort_desc else "0")
        cp.set(SEKTION_FENSTER, "SpalteAzBreite", str(int(self.spalte_az_breite)))
        cp.set(SEKTION_FENSTER, "SpalteRubrumBreite", str(int(self.spalte_rubrum_breite)))
        cp.set(SEKTION_FENSTER, "FontFamilie", self.font_familie)
        cp.set(SEKTION_FENSTER, "FontGroesse", str(int(self.font_groesse)))
        cp.set(
            SEKTION_FENSTER,
            "SchnellstartProgramme",
            json.dumps([p.to_dict() for p in self._schnellstart_programme[:MAX_SCHNELLSTART]], ensure_ascii=False),
        )
        try:
            write_ini_cp1252(self.siu.lokal_siu_path, cp)
        except Exception:
            pass

    def _aktiviere_geometrie_speichern(self) -> None:
        if self.win.winfo_exists():
            self._geometrie_speichern_aktiv = True

    def _on_configure_fenster(self, event: tk.Event[Any]) -> None:
        if event.widget is not self.win or not self._geometrie_speichern_aktiv:
            return
        self._geometrie_verzoegert_speichern()

    def _geometrie_verzoegert_speichern(self, _event: Any = None) -> None:
        if not self._geometrie_speichern_aktiv:
            return
        if self._save_job is not None:
            try:
                self.win.after_cancel(self._save_job)
            except Exception:
                pass
        self._save_job = self.win.after(150, self._geometrie_jetzt_speichern)

    def _geometrie_jetzt_speichern(self) -> None:
        self._save_job = None
        if not self.win.winfo_exists() or not self._geometrie_speichern_aktiv:
            return
        vorher = (self._letzte_geometrie, self.spalte_az_breite, self.spalte_rubrum_breite)
        self._lese_aktuelle_fenstergeometrie()
        self._merke_spaltenbreiten_aus_ui()
        nachher = (self._letzte_geometrie, self.spalte_az_breite, self.spalte_rubrum_breite)
        if vorher != nachher:
            self._einstellungen_speichern()

    def _maus_ueber_fenster_pruefen(self) -> bool:
        if not self.win.winfo_exists():
            return False
        try:
            px, py = int(self.win.winfo_pointerx()), int(self.win.winfo_pointery())
            x0, y0 = int(self.win.winfo_rootx()), int(self.win.winfo_rooty())
            x1, y1 = x0 + int(self.win.winfo_width()), y0 + int(self.win.winfo_height())
            return x0 <= px < x1 and y0 <= py < y1
        except tk.TclError:
            return False

    def _aktualisiere_transparenz(self) -> None:
        if not self.win.winfo_exists():
            return
        try:
            alpha = (
                ALPHA_OHNE_FOKUS_OHNE_MAUS
                if (self.var_topmost.get() and not self._hat_fokus and not self._maus_darueber)
                else ALPHA_VOLL
            )
            self.win.attributes("-alpha", alpha)
        except tk.TclError:
            pass

    def _on_fenster_enter(self, _event: Any = None) -> None:
        self._maus_darueber = True
        self._aktualisiere_transparenz()

    def _on_fenster_leave(self, event: tk.Event[Any]) -> None:
        if event.widget is self.win:
            self.win.after(20, self._pruefe_maus_und_fokus_status)

    def _pruefe_maus_und_fokus_status(self) -> None:
        if not self.win.winfo_exists():
            return
        self._maus_darueber = self._maus_ueber_fenster_pruefen()
        self._pruefe_fokus_status()

    def _on_focus_in(self, event: tk.Event[Any]) -> None:
        if event.widget is self.win:
            self._hat_fokus = True
            self._aktualisiere_transparenz()

    def _on_focus_out(self, event: tk.Event[Any]) -> None:
        if event.widget is self.win:
            self.win.after(20, self._pruefe_maus_und_fokus_status)

    def _pruefe_fokus_status(self) -> None:
        if not self.win.winfo_exists():
            return
        try:
            fokus_widget = self.win.focus_get()
        except tk.TclError:
            fokus_widget = None
        hat_fokus = False
        if fokus_widget is not None:
            try:
                hat_fokus = fokus_widget.winfo_toplevel() is self.win
            except tk.TclError:
                hat_fokus = False
        if not hat_fokus and self._win32.ist_windows and self._win32._user32 is not None:
            fg = int(self._win32._user32.GetForegroundWindow() or 0)
            hat_fokus = fg in self._eigene_hwnds()
        self._hat_fokus = hat_fokus
        self._maus_darueber = self._maus_ueber_fenster_pruefen()
        self._aktualisiere_transparenz()

    def _topmost_und_transparenz_anwenden(self, speichern: bool = True) -> None:
        try:
            self.win.attributes("-topmost", bool(self.var_topmost.get()))
        except tk.TclError:
            pass
        self._pruefe_maus_und_fokus_status()
        if speichern:
            self._einstellungen_speichern()

    def _aktueller_font(self, groesse: int | None = None, weight: str = "normal") -> tuple[str, int, str]:
        sz = self.font_groesse if groesse is None else max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, int(groesse)))
        return (self.font_familie, sz, weight)

    def _font_auf_ui_anwenden(self) -> None:
        if not self.win.winfo_exists():
            return
        style = ttk.Style(self.win)
        font_normal = self._aktueller_font()
        font_heading = self._aktueller_font(weight="bold")
        row_h = max(22, int(round(self.font_groesse * 2.2)))
        try:
            style.configure(".", font=font_normal)
            style.configure("TLabel", font=font_normal)
            style.configure("TButton", font=font_normal)
            style.configure("Treeview", font=font_normal, rowheight=row_h)
            style.configure("Treeview.Heading", font=font_heading)
        except tk.TclError:
            pass
        if hasattr(self, "tree") and self.tree.winfo_exists():
            try:
                self.tree.column("#0", width=max(26, self.font_groesse + 18), minwidth=24, stretch=False)
                self.tree.column("az", minwidth=max(40, self.font_groesse * 5))
                self.tree.column("rubrum", minwidth=max(60, self.font_groesse * 8))
            except tk.TclError:
                pass

    def _menue_aufbauen(self) -> None:
        menubar = tk.Menu(self.win, tearoff=0)
        menu_haupt = tk.Menu(menubar, tearoff=0)
        menu_haupt.add_checkbutton(label="Im Vordergrund halten", variable=self.var_topmost, command=self._topmost_und_transparenz_anwenden)
        menu_haupt.add_separator()
        menu_haupt.add_command(label="Schnellstarteinstellungen…", command=self.dialog_schnellstart_programme)
        menu_haupt.add_command(label="Filter…", command=self.dialog_filter_einstellungen)
        menu_haupt.add_command(label="Schriftart…", command=self.dialog_schriftart_einstellungen)
        menu_haupt.add_command(label="Aktualisieren", command=self._liste_aktualisieren)
        menu_haupt.add_separator()
        menu_haupt.add_command(label="Beenden", command=self._beenden)
        menubar.add_cascade(label="Menü", menu=menu_haupt)
        try:
            self.win.configure(menu=menubar)
        except tk.TclError:
            pass

    def _konfiguriere_schmale_scrollbars(self) -> None:
        style = ttk.Style(self.win)
        try:
            style.configure("Slim.Horizontal.TScrollbar", width=8, arrowsize=8, relief="flat", borderwidth=0)
        except tk.TclError:
            pass

    def _ui_aufbauen(self) -> None:
        self.win.title(FENSTER_TITEL)
        self.win.minsize(1, 180)
        self.win.geometry(f"{self.breite}x{self.hoehe}+{self.pos_x}+{self.pos_y}")

        self._icon_anwenden(self._finde_icon())
        self._konfiguriere_schmale_scrollbars()
        self._font_auf_ui_anwenden()
        self._menue_aufbauen()

        bottom_wrap = ttk.Frame(self.win, padding=(8, 4, 8, 8))
        bottom_wrap.pack(side=tk.BOTTOM, fill=tk.X)

        self.button_bar = _UmbruchButtonLeiste(bottom_wrap, hgap=4, vgap=4)
        self.button_bar.pack(fill=tk.X)
        self._rechner_icon = _erstelle_rechner_icon_photoimage()
        self._speichern_icon = _erstelle_speichern_icon_photoimage()
        self._bearbeiten_icon = _erstelle_bearbeiten_icon_photoimage()
        self._fallback_prog_icon = _erstelle_standard_programm_icon_photoimage()

        liste_frm = ttk.Frame(self.win, padding=(8, 4, 8, 2))
        liste_frm.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        liste_frm.columnconfigure(0, weight=1)
        liste_frm.rowconfigure(0, weight=1)

        spalten = ("az", "rubrum")
        self.tree = ttk.Treeview(liste_frm, columns=spalten, show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="", command=lambda: self._on_spalte_klick("az"))
        self.tree.column("#0", width=max(26, self.font_groesse + 18), minwidth=24, stretch=False, anchor="center")
        for cid in spalten:
            self.tree.heading(cid, text=self.SPALTEN_TITEL[cid], command=lambda c=cid: self._on_spalte_klick(c))
        self.tree.column("az", width=self.spalte_az_breite, minwidth=40, stretch=False, anchor="w")
        self.tree.column("rubrum", width=self.spalte_rubrum_breite, minwidth=60, stretch=True, anchor="w")
        self.tree.tag_configure("filter_treffer", background="#fef9c3", foreground="#1e293b")

        sb_x = ttk.Scrollbar(liste_frm, orient=tk.HORIZONTAL, style="Slim.Horizontal.TScrollbar", command=self.tree.xview)
        self.tree.configure(xscrollcommand=sb_x.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb_x.grid(row=1, column=0, sticky="ew")

        self.tree.bind("<ButtonRelease-1>", self._on_tree_maus_release)
        self.tree.bind("<Return>", self._on_eintrag_klick)
        self.tree.bind("<MouseWheel>", self._on_tree_mousewheel)

        self.win.bind("<Enter>", self._on_fenster_enter, add="+")
        self.win.bind("<Leave>", self._on_fenster_leave, add="+")
        self.win.bind("<FocusIn>", self._on_focus_in, add="+")
        self.win.bind("<FocusOut>", self._on_focus_out, add="+")
        self.win.bind("<Alt-r>", lambda _e: self.rechner_schnellstart())
        self.win.bind("<Alt-R>", lambda _e: self.rechner_schnellstart())
        self.win.bind("<Configure>", self._on_configure_fenster, add="+")
        self.win.bind("<Escape>", lambda _e: self._beenden())

    def _on_tree_mousewheel(self, event: tk.Event[Any]) -> str:
        delta = getattr(event, "delta", 0)
        if delta:
            self.tree.yview_scroll(-1 if delta > 0 else 1, "units")
        return "break"

    def _icon_fuer_gefiltertes_fenster(self, hwnd: int) -> tk.PhotoImage | None:
        if not self._win32.ist_windows or not hwnd:
            return self._fallback_prog_icon
        exe_pfad = self._win32.prozesspfad_fuer_hwnd(hwnd)
        cache_key = exe_pfad.lower() if exe_pfad else f"hwnd:{hwnd}"
        if cache_key in self._fenster_icon_cache:
            return self._fenster_icon_cache[cache_key]
        img = self._win32.photoimage_fuer_hwnd(hwnd, size=16)
        if img is not None:
            self._fenster_icon_cache[cache_key] = img
            return img
        return self._fallback_prog_icon

    def _schnellstart_buttons_und_hotkeys_aktualisieren(self) -> None:
        for seq in list(self._schnellstart_hotkeys.keys()):
            try:
                self.win.unbind(seq)
            except Exception:
                pass
        self._schnellstart_hotkeys.clear()

        widgets: list[tk.Widget] = []
        btn_rechner = ttk.Button(self.button_bar, image=self._rechner_icon, width=3, command=self.rechner_schnellstart)
        _HoverTooltip(btn_rechner, "Rechner (Alt+R)")
        widgets.append(btn_rechner)

        for prog in self._schnellstart_programme[:MAX_SCHNELLSTART]:
            b_upper, b_lower = prog.buchstabe.upper(), prog.buchstabe.lower()
            btn_prog = ttk.Button(self.button_bar, text=b_upper, width=3, command=lambda p=prog: self._starte_schnellstart_programm(p))
            _HoverTooltip(btn_prog, f"{prog.kommandozeile_anzeige} (Alt+{b_upper})")
            widgets.append(btn_prog)
            for seq in (f"<Alt-{b_lower}>", f"<Alt-{b_upper}>"):
                self.win.bind(seq, lambda _e, p=prog: self._starte_schnellstart_programm(p))
                self._schnellstart_hotkeys[seq] = prog.kommandozeile_anzeige

        btn_save_fl = ttk.Button(self.button_bar, image=self._speichern_icon, width=3, command=self.dialog_fensterliste_speichern)
        _HoverTooltip(btn_save_fl, "Fensterliste speichern…")
        widgets.append(btn_save_fl)

        btn_edit_fl = ttk.Button(self.button_bar, image=self._bearbeiten_icon, width=3, command=self.dialog_fensterlisten_verwalten)
        _HoverTooltip(btn_edit_fl, "Fensterlisten verwalten / bearbeiten…")
        widgets.append(btn_edit_fl)

        self.button_bar.clear_and_set_buttons(widgets)

    def _starte_schnellstart_programm(self, prog: SchnellstartProgramm) -> None:
        pfad = (prog.pfad or "").strip()
        if not pfad:
            return
        param_str = (prog.parameter or "").strip()
        try:
            args = shlex.split(param_str, posix=not self._win32.ist_windows) if param_str else []
            subprocess.Popen([pfad, *args], shell=False)
        except Exception as exc:
            self._zeige_alert("Schnellstart fehlgeschlagen", f"Programm konnte nicht gestartet werden:\n{prog.kommandozeile_anzeige}\n\n{exc}", kind="error")

    def rechner_schnellstart(self) -> None:
        vorhanden_hwnd = self._win32.suche_rechner_fenster()
        if vorhanden_hwnd and self._win32.in_vordergrund_holen(vorhanden_hwnd):
            return
        try:
            subprocess.Popen(["calc.exe" if self._win32.ist_windows else "gnome-calculator"], shell=False)
        except Exception as exc:
            self._zeige_alert("Rechner starten", f"Der Rechner konnte nicht gestartet werden:\n{exc}", kind="error")

    def _spalten_ueberschriften_aktualisieren(self) -> None:
        if not hasattr(self, "tree") or not self.tree.winfo_exists():
            return
        for cid, basis_text in self.SPALTEN_TITEL.items():
            pfeil = (" ▼" if self.sort_desc else " ▲") if self.sort_col == cid else ""
            self.tree.heading(cid, text=f"{basis_text}{pfeil}")

    def _on_spalte_klick(self, col: str) -> None:
        self.sort_desc = (not self.sort_desc) if self.sort_col == col else False
        self.sort_col = col
        self._spalten_ueberschriften_aktualisieren()
        self._einstellungen_speichern()
        self._liste_aktualisieren()

    @staticmethod
    def _az_sort_key(eintrag: FensterEintrag) -> tuple[int, tuple[int, ...], str]:
        kat_prio = 0 if eintrag.kategorie == "Aktes" else 1
        zahlen = tuple(int(m) for m in re.findall(r"\d+", eintrag.az))
        return (kat_prio, zahlen, eintrag.filter_treffer.lower() or eintrag.az.lower())

    def _sortiere_eintraege(self, eintraege: list[FensterEintrag]) -> list[FensterEintrag]:
        if not self.sort_col:
            return eintraege
        if self.sort_col == "az":
            return sorted(eintraege, key=self._az_sort_key, reverse=self.sort_desc)
        if self.sort_col == "rubrum":
            return sorted(eintraege, key=lambda item: (item.rubrum.lower(), item.az.lower()), reverse=self.sort_desc)
        return eintraege

    def _eigene_hwnds(self) -> set[int]:
        if not self._win32.ist_windows:
            return set()
        try:
            self.win.update_idletasks()
            hwnd = int(self.win.winfo_id())
            root_hwnd = ctypes.windll.user32.GetAncestor(hwnd, 2) or hwnd
            return {hwnd, int(root_hwnd)}
        except Exception:
            return set()

    def _sammle_fenster(self) -> list[FensterEintrag]:
        eigene = self._eigene_hwnds()
        alle = self._win32.alle_sichtbaren_fenster()
        treffer: list[FensterEintrag] = []
        gesehene_hwnds: set[int] = set()
        for hwnd, titel in alle:
            if hwnd in eigene:
                continue
            parsed = parse_aktes_titel(titel)
            if parsed is not None:
                az, rubrum = parsed
                treffer.append(FensterEintrag(hwnd=hwnd, titel=titel, az=az or "(ohne Akte)", rubrum=rubrum, kategorie="Aktes"))
                gesehene_hwnds.add(hwnd)
        if self.filter_muster:
            for hwnd, titel in alle:
                if hwnd in eigene or hwnd in gesehene_hwnds:
                    continue
                for muster in self.filter_muster:
                    if titel_passt_auf_filter(titel, muster):
                        treffer.append(FensterEintrag(hwnd=hwnd, titel=titel, az="", rubrum=titel, kategorie="Filter", filter_treffer=muster))
                        gesehene_hwnds.add(hwnd)
                        break
        return self._sortiere_eintraege(treffer)

    def _ermittle_aktuelle_az_liste(self) -> list[str]:
        az_liste: list[str] = []
        gesehen: set[str] = set()
        for item in self._sammle_fenster():
            if item.kategorie == "Aktes":
                az = (item.az or "").strip()
                if ist_gueltiges_az(az) and az not in gesehen:
                    gesehen.add(az)
                    az_liste.append(az)
        return az_liste

    def _ermittle_arbeitsplatz(self) -> str:
        if callable(_siu_arbeitsplatz_schluessel):
            try:
                key = (_siu_arbeitsplatz_schluessel("") or "").strip()
                if key:
                    return key
            except Exception:
                pass
        return (os.environ.get("COMPUTERNAME") or platform.node() or "").strip() or "Unbekannt"

    def _fensterlisten_pfad(self) -> Path:
        return Path(self.siu.pfad_netz) / FENSTERLISTEN_DATEINAME

    def _lade_fensterlisten(self) -> list[GespeicherteFensterListe]:
        pfad = self._fensterlisten_pfad()
        if not pfad.exists() or not pfad.is_file():
            return []
        try:
            raw = json.loads(pfad.read_text(encoding="utf-8"))
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        listen = [GespeicherteFensterListe.from_dict(entry) for entry in raw if isinstance(entry, dict)]
        listen.sort(key=lambda item: item.erstellt_ts, reverse=True)
        return listen

    def _speichere_fensterlisten_roh(self, listen: list[GespeicherteFensterListe]) -> None:
        aufsteigend = sorted(listen, key=lambda item: item.erstellt_ts)
        if len(aufsteigend) > MAX_FENSTERLISTEN:
            aufsteigend = aufsteigend[-MAX_FENSTERLISTEN:]
        pfad = self._fensterlisten_pfad()
        pfad.parent.mkdir(parents=True, exist_ok=True)
        tmp_pfad = pfad.with_suffix(".tmp")
        tmp_pfad.write_text(json.dumps([item.to_dict() for item in aufsteigend], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_pfad, pfad)

    def _liste_aktualisieren(self) -> None:
        if not self.win.winfo_exists():
            return
        eintraege = self._sammle_fenster()
        self._eintraege_nach_iid.clear()
        self._aktuelle_tree_icons.clear()
        self.tree.delete(*self.tree.get_children())
        for idx, item in enumerate(eintraege):
            iid = f"win_{idx}_{item.hwnd}"
            self._eintraege_nach_iid[iid] = item
            if item.kategorie == "Filter":
                icon_img = self._icon_fuer_gefiltertes_fenster(item.hwnd)
                if icon_img is not None:
                    self._aktuelle_tree_icons.append(icon_img)
                insert_kwargs: dict[str, Any] = {"values": ("", item.rubrum), "tags": ("filter_treffer",)}
                if icon_img is not None:
                    insert_kwargs["image"] = icon_img
                self.tree.insert("", tk.END, iid=iid, **insert_kwargs)
            else:
                self.tree.insert("", tk.END, iid=iid, values=(item.az, item.rubrum))

    def _on_tree_maus_release(self, event: tk.Event[Any]) -> None:
        region = self.tree.identify_region(event.x, event.y)
        self.win.after_idle(self._geometrie_verzoegert_speichern)
        if region != "separator" and region in ("cell", "tree"):
            self._on_eintrag_klick(event)

    def _on_eintrag_klick(self, event: tk.Event[Any] | None = None) -> None:
        iid = ""
        if event is not None and getattr(event, "widget", None) is self.tree and hasattr(event, "y"):
            iid = self.tree.identify_row(event.y)
        if not iid:
            sel = self.tree.selection()
            if sel:
                iid = sel[0]
        if not iid:
            return
        eintrag = self._eintraege_nach_iid.get(iid)
        if eintrag is None:
            return
        if not self._win32.in_vordergrund_holen(eintrag.hwnd):
            self._zeige_alert("Fenster nicht erreichbar", f"Das Fenster konnte nicht in den Vordergrund geholt werden:\n{eintrag.titel}", kind="warning")
            self._liste_aktualisieren()

    def _positioniere_im_fenster(self, dlg: tk.Toplevel, width: int, height: int, parent: tk.Misc | None = None) -> None:
        anchor = parent if parent is not None and parent.winfo_exists() else self.win
        anchor.update_idletasks()
        dlg.update_idletasks()
        rx, ry = int(anchor.winfo_rootx()), int(anchor.winfo_rooty())
        rw = int(anchor.winfo_width()) or self.breite
        rh = int(anchor.winfo_height()) or self.hoehe
        pos_x = max(0, min(rx + max(0, (rw - width) // 2), int(self.win.winfo_screenwidth()) - width))
        pos_y = max(0, min(ry + max(0, (rh - height) // 2), int(self.win.winfo_screenheight()) - height))
        dlg.geometry(f"{width}x{height}+{pos_x}+{pos_y}")
        dlg.lift()

    def _zeige_alert(self, titel: str, nachricht: str, kind: str = "info", parent: tk.Misc | None = None) -> None:
        host = parent if parent is not None and parent.winfo_exists() else self.win
        dlg = tk.Toplevel(host)
        dlg.title(titel)
        dlg.transient(host)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_fenster(dlg, 400, 175, parent=host)
        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)
        frm.rowconfigure(0, weight=1)
        ttk.Label(frm, text={"info": "ℹ", "warning": "⚠", "error": "✖"}.get(kind, "ℹ"), font=("Segoe UI", 18)).grid(row=0, column=0, padx=(0, 12), sticky="n")
        ttk.Label(frm, text=nachricht, wraplength=320, justify=tk.LEFT).grid(row=0, column=1, sticky="nw")
        btn = ttk.Button(frm, text="OK", width=12, command=dlg.destroy)
        btn.grid(row=1, column=0, columnspan=2, pady=(12, 0), sticky="e")
        btn.focus_set()
        dlg.bind("<Return>", lambda _e: dlg.destroy())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        host.wait_window(dlg)

    def _frage_ja_nein(self, titel: str, nachricht: str, parent: tk.Misc | None = None) -> bool:
        host = parent if parent is not None and parent.winfo_exists() else self.win
        dlg = tk.Toplevel(host)
        dlg.title(titel)
        dlg.transient(host)
        dlg.grab_set()
        dlg.resizable(False, False)
        ergebnis = {"ja": False}
        self._positioniere_im_fenster(dlg, 410, 180, parent=host)
        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)
        frm.rowconfigure(0, weight=1)
        ttk.Label(frm, text="?", font=("Segoe UI", 18, "bold")).grid(row=0, column=0, padx=(0, 12), sticky="n")
        ttk.Label(frm, text=nachricht, wraplength=330, justify=tk.LEFT).grid(row=0, column=1, sticky="nw")

        def _ja() -> None:
            ergebnis["ja"] = True
            dlg.destroy()

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=1, column=0, columnspan=2, pady=(12, 0), sticky="e")
        ttk.Button(btn_bar, text="Nein", width=10, command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        btn_ja = ttk.Button(btn_bar, text="Ja", width=10, command=_ja)
        btn_ja.pack(side=tk.RIGHT)
        btn_ja.focus_set()
        dlg.bind("<Return>", lambda _e: _ja())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        host.wait_window(dlg)
        return ergebnis["ja"]

    def _abfrage_buchstabe_dialog(self, belegte: set[str], vorbelegung: str = "", parent: tk.Misc | None = None) -> str | None:
        host = parent if parent is not None and parent.winfo_exists() else self.win
        dlg = tk.Toplevel(host)
        dlg.title("Schnellstart – Buchstabe")
        dlg.transient(host)
        dlg.grab_set()
        dlg.resizable(False, False)
        ergebnis: dict[str, str | None] = {"val": None}
        self._positioniere_im_fenster(dlg, 390, 185, parent=host)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        ttk.Label(frm, text="Bitte einen Buchstaben (A–Z) eingeben. Dieser erscheint auf dem Button und startet das Programm mit Alt+<Buchstabe>:", wraplength=360, justify=tk.LEFT).grid(row=0, column=0, sticky="w", pady=(0, 8))
        var_b = tk.StringVar(value=(vorbelegung or "").strip().upper()[:1])
        entry = ttk.Entry(frm, textvariable=var_b, width=8, font=("Segoe UI", 12))
        entry.grid(row=1, column=0, sticky="w")
        entry.focus_set()
        entry.select_range(0, tk.END)

        def _ok(_event: Any = None) -> None:
            txt = (var_b.get() or "").strip()
            if len(txt) != 1 or not txt.isalpha():
                self._zeige_alert("Ungültige Eingabe", "Bitte genau einen einzelnen Buchstaben (A–Z) eingeben.", kind="warning", parent=dlg)
                return
            b_up = txt.upper()
            if b_up in belegte:
                self._zeige_alert("Buchstabe bereits vergeben", f"Der Buchstabe '{b_up}' wird bereits für ein Schnellstartprogramm genutzt.", kind="warning", parent=dlg)
                return
            ergebnis["val"] = b_up
            dlg.destroy()

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=2, column=0, sticky="e", pady=(14, 0))
        ttk.Button(btn_bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_bar, text="Weiter", command=_ok).pack(side=tk.RIGHT)
        entry.bind("<Return>", _ok)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        host.wait_window(dlg)
        return ergebnis["val"]

    def _abfrage_programmpfad_dialog(self, buchstabe: str, vorbelegung_pfad: str = "", vorbelegung_param: str = "", parent: tk.Misc | None = None) -> tuple[str, str] | None:
        host = parent if parent is not None and parent.winfo_exists() else self.win
        dlg = tk.Toplevel(host)
        dlg.title(f"Schnellstart ({buchstabe}) – Programm / Parameter")
        dlg.transient(host)
        dlg.grab_set()
        dlg.resizable(False, False)
        ergebnis: dict[str, tuple[str, str] | None] = {"daten": None}
        self._positioniere_im_fenster(dlg, 520, 235, parent=host)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        ttk.Label(frm, text=f"Programmpfad und EXE für Button '{buchstabe}' (Alt+{buchstabe}) auswählen:", wraplength=490, justify=tk.LEFT).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        var_pfad = tk.StringVar(value=vorbelegung_pfad)
        entry_pfad = ttk.Entry(frm, textvariable=var_pfad)
        entry_pfad.grid(row=1, column=0, sticky="ew", padx=(0, 6))
        entry_pfad.focus_set()

        def _durchsuchen() -> None:
            aktuell = Path((var_pfad.get() or "").strip().strip('"'))
            start_dir = str(aktuell.parent) if aktuell.parent.exists() else str(getattr(self.siu, "pfad_prog", "C:\\"))
            auswahl = filedialog.askopenfilename(parent=dlg, title="Programm / EXE auswählen", initialdir=start_dir, filetypes=[("Programme (*.exe)", "*.exe"), ("Alle Dateien (*.*)", "*.*")])
            if auswahl:
                var_pfad.set(auswahl)

        ttk.Button(frm, text="Durchsuchen…", command=_durchsuchen).grid(row=1, column=1, sticky="e")
        ttk.Label(frm, text="Kommandozeilenparameter (optional):", wraplength=490, justify=tk.LEFT).grid(row=2, column=0, columnspan=2, sticky="w", pady=(10, 4))
        var_param = tk.StringVar(value=vorbelegung_param)
        entry_param = ttk.Entry(frm, textvariable=var_param)
        entry_param.grid(row=3, column=0, columnspan=2, sticky="ew")

        def _ok(_event: Any = None) -> None:
            pfad = (var_pfad.get() or "").strip().strip('"')
            if not pfad:
                self._zeige_alert("Pfad fehlt", "Bitte einen Programmpfad bzw. eine EXE-Datei auswählen.", kind="warning", parent=dlg)
                return
            ergebnis["daten"] = (pfad, (var_param.get() or "").strip())
            dlg.destroy()

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=4, column=0, columnspan=2, sticky="e", pady=(16, 0))
        ttk.Button(btn_bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_bar, text="Übernehmen", command=_ok).pack(side=tk.RIGHT)
        entry_pfad.bind("<Return>", _ok)
        entry_param.bind("<Return>", _ok)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        host.wait_window(dlg)
        return ergebnis["daten"]

    def dialog_schnellstart_programme(self) -> None:
        dlg = tk.Toplevel(self.win)
        dlg.title("Schnellstarteinstellungen")
        dlg.transient(self.win)
        dlg.grab_set()
        self._positioniere_im_fenster(dlg, 680, 320)
        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)
        var_hinweis = tk.StringVar(value="")
        ttk.Label(frm, textvariable=var_hinweis, foreground="#475569").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        tree = ttk.Treeview(frm, columns=("buchstabe", "shortcut", "pfad", "parameter"), show="headings", selectmode="browse")
        for col, txt, w, anc in (("buchstabe", "Button", 65, "center"), ("shortcut", "Shortcut", 85, "center"), ("pfad", "Programm / EXE", 290, "w"), ("parameter", "Kommandozeilenparameter", 200, "w")):
            tree.heading(col, text=txt)
            tree.column(col, width=w, anchor=anc, stretch=(col == "pfad"))
        sb_y = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb_y.set)
        tree.grid(row=1, column=0, sticky="nsew")
        sb_y.grid(row=1, column=1, sticky="ns")
        arbeitsliste = [SchnellstartProgramm(p.buchstabe, p.pfad, p.parameter) for p in self._schnellstart_programme[:MAX_SCHNELLSTART]]

        def _aktualisiere(waehle_idx: int | None = None) -> None:
            tree.delete(*tree.get_children())
            var_hinweis.set(f"Konfiguriert: {len(arbeitsliste)} von maximal {MAX_SCHNELLSTART} Schnellstartprogrammen")
            for idx, item in enumerate(arbeitsliste):
                tree.insert("", tk.END, iid=f"sp_{idx}", values=(item.buchstabe, f"Alt+{item.buchstabe}", item.pfad, item.parameter))
            if arbeitsliste:
                iid = f"sp_{0 if waehle_idx is None else max(0, min(waehle_idx, len(arbeitsliste) - 1))}"
                tree.selection_set(iid)

        def _idx() -> int | None:
            sel = tree.selection()
            return int(sel[0].split("_", 1)[1]) if sel else None

        def _add() -> None:
            if len(arbeitsliste) >= MAX_SCHNELLSTART:
                return
            b = self._abfrage_buchstabe_dialog({p.buchstabe.upper() for p in arbeitsliste}, parent=dlg)
            if b and (d := self._abfrage_programmpfad_dialog(b, parent=dlg)):
                arbeitsliste.append(SchnellstartProgramm(b, d[0], d[1]))
                _aktualisiere(len(arbeitsliste) - 1)

        def _edit(_e: Any = None) -> None:
            i = _idx()
            if i is None:
                return
            cur = arbeitsliste[i]
            b = self._abfrage_buchstabe_dialog({p.buchstabe.upper() for j, p in enumerate(arbeitsliste) if j != i}, cur.buchstabe, parent=dlg)
            if b and (d := self._abfrage_programmpfad_dialog(b, cur.pfad, cur.parameter, parent=dlg)):
                arbeitsliste[i] = SchnellstartProgramm(b, d[0], d[1])
                _aktualisiere(i)

        def _del() -> None:
            i = _idx()
            if i is not None:
                del arbeitsliste[i]
                _aktualisiere(i)

        def _save() -> None:
            self._schnellstart_programme = arbeitsliste[:MAX_SCHNELLSTART]
            self._einstellungen_speichern()
            self._schnellstart_buttons_und_hotkeys_aktualisieren()
            dlg.destroy()

        _aktualisiere()
        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btn_bar, text="Hinzufügen…", command=_add).pack(side=tk.LEFT)
        ttk.Button(btn_bar, text="Bearbeiten…", command=_edit).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(btn_bar, text="Entfernen", command=_del).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(btn_bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_bar, text="Speichern", command=_save).pack(side=tk.RIGHT)
        tree.bind("<Double-1>", _edit)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def speichere_aktuelle_fensterliste_still(
        self,
        kommentar: str = "Auto-Speichern beim Beenden",
    ) -> GespeicherteFensterListe | None:
        """Speichert alle aktuell geoeffneten Aktes-Fenster still (ohne Rueckfrage-Dialog)."""
        az_liste = self._ermittle_aktuelle_az_liste()
        if not az_liste:
            return None
        now = datetime.now()
        zeit_str = now.strftime("%d.%m.%y %H:%M")
        arbeitsplatz = self._ermittle_arbeitsplatz()
        eintrag = GespeicherteFensterListe(
            uuid.uuid4().hex,
            arbeitsplatz,
            zeit_str,
            az_liste,
            (kommentar or "").strip(),
            now.timestamp(),
        )
        bestehende = self._lade_fensterlisten()
        bestehende.append(eintrag)
        self._speichere_fensterlisten_roh(bestehende)
        return eintrag

    def dialog_fensterliste_speichern(self) -> None:
        az_liste = self._ermittle_aktuelle_az_liste()
        if not az_liste:
            self._zeige_alert("Fensterliste speichern", "Es sind aktuell keine Aktes-Fenster mit gültigem Aktenzeichen (nn/mmm) geöffnet.", kind="warning")
            return
        now = datetime.now()
        zeit_str, arbeitsplatz = now.strftime("%d.%m.%y %H:%M"), self._ermittle_arbeitsplatz()
        dlg = tk.Toplevel(self.win)
        dlg.title("Fensterliste speichern")
        dlg.transient(self.win)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_fenster(dlg, 470, 265)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        ttk.Label(frm, text=f"Arbeitsplatz: {arbeitsplatz}    |    Zeit: {zeit_str}\nAkten ({len(az_liste)}): {', '.join(az_liste)}", wraplength=440, justify=tk.LEFT).grid(row=0, column=0, sticky="w", pady=(0, 10))
        ttk.Label(frm, text="Kommentar (optional):").grid(row=1, column=0, sticky="w", pady=(0, 4))
        var_kommentar = tk.StringVar(value="")
        entry = ttk.Entry(frm, textvariable=var_kommentar)
        entry.grid(row=2, column=0, sticky="ew")
        entry.focus_set()

        def _speichern(_e: Any = None) -> None:
            eintrag = GespeicherteFensterListe(uuid.uuid4().hex, arbeitsplatz, zeit_str, az_liste, var_kommentar.get().strip(), now.timestamp())
            bestehende = self._lade_fensterlisten()
            bestehende.append(eintrag)
            self._speichere_fensterlisten_roh(bestehende)
            dlg.destroy()

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=3, column=0, sticky="e", pady=(16, 0))
        ttk.Button(btn_bar, text="Abbruch", command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_bar, text="Speichern", command=_speichern).pack(side=tk.RIGHT)
        entry.bind("<Return>", _speichern)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _baue_akte_start_kommando(self, az: str) -> tuple[list[str], str | None]:
        basis_dirs = [Path(p) for p in (getattr(self.siu, "pfad_prog", None), getattr(self.siu, "pfad_lokal", None), Path(__file__).resolve().parent, _PROJECT_ROOT / "Akte") if p is not None]
        for d in basis_dirs:
            for exe_name in ("aktes.exe", "aktet.exe"):
                cand = d / exe_name
                if cand.exists() and cand.is_file():
                    return ([str(cand), f"--akte={az}"], str(d))
        return (["aktes.exe", f"--akte={az}"], None)

    def _bereits_geoeffnete_az(self) -> set[str]:
        return {(item.az or "").strip().lower() for item in self._sammle_fenster() if item.kategorie == "Aktes" and (item.az or "").strip()}

    def _oeffne_aktenzeichen_liste(self, az_liste: list[str], parent: tk.Misc | None = None) -> None:
        bereits_offen = self._bereits_geoeffnete_az()
        gestartet: set[str] = set()
        for az in az_liste:
            az_clean = (az or "").strip()
            az_key = az_clean.lower()
            if not az_clean or az_key in bereits_offen or az_key in gestartet:
                continue
            gestartet.add(az_key)
            if callable(_siu_starte_akte_programm):
                try:
                    _siu_starte_akte_programm(args=[f"--akte={az_clean}"], siu=self.siu)
                    continue
                except Exception:
                    pass
            cmd, cwd = self._baue_akte_start_kommando(az_clean)
            try:
                subprocess.Popen(cmd, cwd=cwd, shell=False)
            except Exception as exc:
                self._zeige_alert("Fehler beim Öffnen", f"{az_clean}: {exc}", kind="error", parent=parent)

    def dialog_fensterlisten_verwalten(self) -> None:
        dlg = tk.Toplevel(self.win)
        dlg.title("Gespeicherte Fensterlisten")
        dlg.transient(self.win)
        dlg.grab_set()
        self._positioniere_im_fenster(dlg, 640, 340)
        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(0, weight=1)
        tree = ttk.Treeview(frm, columns=("arbeitsplatz", "zeit", "anzahl", "kommentar"), show="headings", selectmode="browse")
        for col, txt, w, anc in (("arbeitsplatz", "Arbeitsplatz", 140, "w"), ("zeit", "Gespeichert am", 120, "w"), ("anzahl", "Anzahl Akten", 95, "e"), ("kommentar", "Kommentar", 250, "w")):
            tree.heading(col, text=txt)
            tree.column(col, width=w, anchor=anc)
        sb_y = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb_y.set)
        tree.grid(row=0, column=0, sticky="nsew")
        sb_y.grid(row=0, column=1, sticky="ns")
        map_iid: dict[str, GespeicherteFensterListe] = {}

        def _laden(waehle_id: str | None = None) -> None:
            map_iid.clear()
            tree.delete(*tree.get_children())
            for idx, item in enumerate(self._lade_fensterlisten()):
                iid = f"fl_{idx}_{item.id}"
                map_iid[iid] = item
                tree.insert("", tk.END, iid=iid, values=(item.arbeitsplatz, item.zeit, item.anzahl_akten, item.kommentar))
                if waehle_id == item.id:
                    tree.selection_set(iid)
            if not tree.selection() and tree.get_children():
                tree.selection_set(tree.get_children()[0])

        def _oeffnen(_e: Any = None) -> None:
            sel = tree.selection()
            if sel and (item := map_iid.get(sel[0])):
                dlg.destroy()
                self._oeffne_aktenzeichen_liste(item.aktenzeichen)

        def _loeschen() -> None:
            sel = tree.selection()
            if sel and (item := map_iid.get(sel[0])) and self._frage_ja_nein("Fensterliste löschen", f"Eintrag von '{item.arbeitsplatz}' ({item.zeit}) wirklich löschen?", parent=dlg):
                self._speichere_fensterlisten_roh([x for x in self._lade_fensterlisten() if x.id != item.id])
                _laden()

        _laden()
        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=1, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(btn_bar, text="Abbruch", command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_bar, text="Löschen", command=_loeschen).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_bar, text="Öffnen", command=_oeffnen).pack(side=tk.RIGHT)
        tree.bind("<Double-1>", _oeffnen)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_filter_einstellungen(self) -> None:
        dlg = tk.Toplevel(self.win)
        dlg.title("Titelfilter einstellen")
        dlg.transient(self.win)
        dlg.grab_set()
        self._positioniere_im_fenster(dlg, 460, 270)
        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)
        ttk.Label(frm, text="Ein Filter pro Zeile (Groß-/Kleinschreibung wird ignoriert). Platzhalter '*' und '?' werden unterstützt.", wraplength=435, justify=tk.LEFT).grid(row=0, column=0, sticky="w", pady=(0, 6))
        txt = tk.Text(frm, height=8, wrap="word", font=self._aktueller_font())
        txt.grid(row=1, column=0, sticky="nsew")
        if self.filter_muster:
            txt.insert("1.0", "\n".join(self.filter_muster))
        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=2, column=0, sticky="e", pady=(10, 0))

        def _speichern() -> None:
            self.filter_muster = self._parse_filter_text(txt.get("1.0", tk.END))
            self._einstellungen_speichern()
            self._liste_aktualisieren()
            dlg.destroy()

        ttk.Button(btn_bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_bar, text="Speichern", command=_speichern).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_schriftart_einstellungen(self) -> None:
        dlg = tk.Toplevel(self.win)
        dlg.title("Schriftart einstellen")
        dlg.transient(self.win)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_fenster(dlg, 430, 230)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)
        fonts = sorted({f for f in tkfont.families(self.win) if f and not f.startswith("@")}, key=str.lower)
        if self.font_familie not in fonts:
            fonts.insert(0, self.font_familie)
        var_fam = tk.StringVar(value=self.font_familie)
        var_sz = tk.IntVar(value=self.font_groesse)
        ttk.Label(frm, text="Schriftart:").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 8))
        ttk.Combobox(frm, textvariable=var_fam, values=fonts, state="readonly").grid(row=0, column=1, sticky="ew", pady=(0, 8))
        ttk.Label(frm, text="Schriftgröße:").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=(0, 8))
        ttk.Spinbox(frm, from_=MIN_FONT_SIZE, to=MAX_FONT_SIZE, textvariable=var_sz, width=6).grid(row=1, column=1, sticky="w", pady=(0, 8))
        lbl_vorschau = tk.Label(frm, text="25/1234  |  Mustermann ./. Musterfirma – Vorschau", anchor="w")
        lbl_vorschau.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 8))

        def _vorschau(_e: Any = None) -> None:
            lbl_vorschau.configure(font=(var_fam.get() or DEFAULT_FONT_FAMILY, max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, int(var_sz.get() or DEFAULT_FONT_SIZE))), "normal"))

        _vorschau()

        def _speichern(_e: Any = None) -> None:
            self.font_familie = (var_fam.get() or DEFAULT_FONT_FAMILY).strip() or DEFAULT_FONT_FAMILY
            self.font_groesse = max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, int(var_sz.get() or DEFAULT_FONT_SIZE)))
            self._font_auf_ui_anwenden()
            self._einstellungen_speichern()
            dlg.destroy()

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=3, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(btn_bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_bar, text="Übernehmen", command=_speichern).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _timer_starten(self) -> None:
        if not self.win.winfo_exists():
            return
        self._liste_aktualisieren()
        self._refresh_job = self.win.after(REFRESH_INTERVAL_MS, self._timer_starten)

    def _beenden(self) -> None:
        for job in (self._refresh_job, self._save_job):
            if job is not None:
                try:
                    self.win.after_cancel(job)
                except Exception:
                    pass
        self._geometrie_speichern_aktiv = True
        self._einstellungen_speichern()
        try:
            self.win.destroy()
        except Exception:
            pass


def oeffne_fensteruebersicht(master: tk.Misc | None = None, siu: SiuManager | None = None) -> FensterUebersichtApp | None:
    if bring_existing_fensteruebersicht_to_front():
        return None
    if master is not None:
        win = tk.Toplevel(master)
        app = FensterUebersichtApp(win, siu=siu, eigene_root=False)
        return app if win.winfo_exists() else None
    root = tk.Tk()
    app = FensterUebersichtApp(root, siu=siu, eigene_root=True)
    if not root.winfo_exists():
        return None
    root.mainloop()
    return app


def main() -> None:
    oeffne_fensteruebersicht(master=None)


if __name__ == "__main__":
    main()