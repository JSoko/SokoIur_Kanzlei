# -*- coding: utf-8 -*-
r"""
SokoIur Akte: Zins- und Basiszinssatzrechner (nach si_zinsrechnercx5.txt).
"""
from __future__ import annotations

import platform
import re
import sys
import tkinter as tk
import webbrowser
from datetime import date
from decimal import Decimal
from pathlib import Path
from tkinter import messagebox, ttk

_AKTE_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _AKTE_DIR.parent
for _p in (_PROJECT_ROOT, _AKTE_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from si_core.siu_io import SiuManager, get_ini_ci, read_ini_safe, write_ini_cp1252
from si_core.zins_repo import (
    BasiszinssatzEintrag,
    aktuellem_halbjahr_stichtag,
    berechne_zinsen,
    format_de_betrag,
    format_de_prozent,
    lade_basiszins_tabelle,
    parse_de_datum,
    parse_de_decimal,
    pruefe_aktuellen_basiszins_status,
    speichere_basiszins_netzweit,
)

BUNDESBANK_URL = "https://www.bundesbank.de/action/de/747716/bbksearch?query=basiszinssatz"
FENSTER_SEKTION = "ZinsrechnerFenster"
DIALOG_PIN = "63263"


class ZinsrechnerFenster:
    def __init__(
        self,
        parent: tk.Misc,
        siu: SiuManager | None = None,
        netz_verzeichnis: Path | None = None,
        version: str = "",
    ) -> None:
        self.parent = parent
        self.siu = siu if siu is not None else SiuManager()
        self.netz_verzeichnis = netz_verzeichnis if netz_verzeichnis is not None else self.siu.pfad_netz
        self.version = (version or "").strip()
        self._save_job: str | None = None
        self._erstes_entry: ttk.Entry | None = None

        self.tabelle, self.basiszins_pfad, _ = lade_basiszins_tabelle(self.siu, self.netz_verzeichnis)
        aktuell_ok, stichtag, _ = pruefe_aktuellen_basiszins_status(self.tabelle)
        if not aktuell_ok:
            # Vorlaeufigen Wert mit Warnvermerk anlegen, bis der geaenderte Wert eingegeben wird.
            vorlaeufig_satz = self.tabelle[-1].satz_prozent if self.tabelle else Decimal("1.27")
            self.tabelle = [e for e in self.tabelle if e.ab_datum != stichtag] + [
                BasiszinssatzEintrag(ab_datum=stichtag, satz_prozent=vorlaeufig_satz, vorlaeufig=True)
            ]
            self.tabelle.sort(key=lambda e: e.ab_datum)

        self.win = tk.Toplevel(parent)
        titel = "SokoIurAkte: Zinsen" + (f" V{self.version}" if self.version else "")
        self.win.title(titel)
        self.win.transient(parent)
        self.win.resizable(True, True)
        self._setze_icon()
        self._stelle_fenster_wieder_her()

        self.var_betrag = tk.StringVar(value="0,00")
        self.var_von = tk.StringVar(value=date.today().strftime("%d.%m.%Y"))
        self.var_bis = tk.StringVar(value=date.today().strftime("%d.%m.%Y"))
        self.var_zinssatz = tk.StringVar(value="5,00")
        self.var_modus = tk.StringVar(value="PP")

        self.var_zinsbetrag = tk.StringVar(value="0,00")
        self.var_gesamt = tk.StringVar(value="0,00")
        self.var_avg_tag = tk.StringVar(value="0,00")
        self.var_avg_jahr = tk.StringVar(value="0,00")
        self.var_zinstage = tk.StringVar(value="0")
        self.var_avg_pct = tk.StringVar(value="0,00")
        self.var_kuenftig_tag = tk.StringVar(value="0,00")
        self.var_kuenftig_jahr = tk.StringVar(value="0,00")
        self.var_warnung = tk.StringVar(value="")

        self._bau_ui()
        self.berechnen()

        self.win.bind("<Return>", self._on_enter_rechnen, add="+")
        self.win.bind("<KP_Enter>", self._on_enter_rechnen, add="+")
        self.win.bind("<Configure>", self._on_configure, add="+")
        self.win.protocol("WM_DELETE_WINDOW", self.schliessen)

        self.win.after(50, self._fokus_in_vordergrund)
        if not aktuell_ok:
            self.win.after(200, lambda: self._dialog_basiszins_pflegen(stichtag))

    def _fokus_in_vordergrund(self) -> None:
        if not self.win.winfo_exists():
            return
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
            if self._erstes_entry is not None and self._erstes_entry.winfo_exists():
                self._erstes_entry.focus_set()
                self._markiere_entry_inhalt(self._erstes_entry)
        except tk.TclError:
            pass

    @staticmethod
    def _markiere_entry_inhalt(entry: ttk.Entry) -> None:
        def _select() -> None:
            if not entry.winfo_exists():
                return
            try:
                entry.selection_range(0, tk.END)
                entry.icursor(tk.END)
            except tk.TclError:
                pass

        entry.after_idle(_select)

    def _on_enter_rechnen(self, _event=None) -> str:
        self.berechnen()
        return "break"

    def _setze_icon(self) -> None:
        if platform.system() != "Windows":
            return
        kandidaten = [
            _AKTE_DIR / "rvgrech.ico",
            Path(getattr(sys, "_MEIPASS", "")) / "rvgrech.ico" if getattr(sys, "_MEIPASS", None) else Path(),
            _AKTE_DIR / "SokoIur.ico",
        ]
        for p in kandidaten:
            if p and p.exists() and p.is_file():
                try:
                    self.win.iconbitmap(default=str(p))
                    return
                except tk.TclError:
                    pass

    def _stelle_fenster_wieder_her(self) -> None:
        cp = read_ini_safe(self.siu.lokal_siu_path)
        geom = get_ini_ci(cp, FENSTER_SEKTION, "Geometrie", "").strip()
        if re.fullmatch(r"\d+x\d+[+-]\d+[+-]\d+", geom):
            try:
                self.win.geometry(geom)
                return
            except tk.TclError:
                pass
        x_raw = get_ini_ci(cp, FENSTER_SEKTION, "X", "25").strip()
        y_raw = get_ini_ci(cp, FENSTER_SEKTION, "Y", "25").strip()
        w_raw = get_ini_ci(cp, FENSTER_SEKTION, "Breite", "430").strip()
        h_raw = get_ini_ci(cp, FENSTER_SEKTION, "Hoehe", "620").strip()
        try:
            x = int(float(x_raw.replace(",", ".")))
            y = int(float(y_raw.replace(",", ".")))
            w = max(360, int(float(w_raw.replace(",", "."))))
            h = max(500, int(float(h_raw.replace(",", "."))))
            self.win.geometry(f"{w}x{h}+{x}+{y}")
        except ValueError:
            self.win.geometry("430x620+25+25")

    def _speichere_fenster_position(self) -> None:
        if not self.win.winfo_exists():
            return
        geom = self.win.geometry()
        m = re.match(r"^(\d+)x(\d+)([+-]\d+)([+-]\d+)$", geom)
        if not m:
            return
        w, h, x, y = m.groups()
        if int(x) <= -16000 or int(y) <= -16000:
            return
        cp = read_ini_safe(self.siu.lokal_siu_path)
        if not cp.has_section(FENSTER_SEKTION):
            cp.add_section(FENSTER_SEKTION)
        cp.set(FENSTER_SEKTION, "X", x)
        cp.set(FENSTER_SEKTION, "Y", y)
        cp.set(FENSTER_SEKTION, "Breite", w)
        cp.set(FENSTER_SEKTION, "Hoehe", h)
        cp.set(FENSTER_SEKTION, "Geometrie", geom)
        try:
            write_ini_cp1252(self.siu.lokal_siu_path, cp)
        except OSError:
            pass

    def _on_configure(self, event=None) -> None:
        if event is not None and event.widget is not self.win:
            return
        if self._save_job is not None:
            try:
                self.win.after_cancel(self._save_job)
            except tk.TclError:
                pass
        self._save_job = self.win.after(250, self._speichere_fenster_position)

    def _bau_ui(self) -> None:
        root_frm = ttk.Frame(self.win, padding=10)
        root_frm.pack(fill=tk.BOTH, expand=True)
        root_frm.columnconfigure(1, weight=1)

        self.lbl_warn = tk.Label(
            root_frm,
            textvariable=self.var_warnung,
            bg="#fef3c7",
            fg="#92400e",
            justify=tk.LEFT,
            anchor="w",
            padx=8,
            pady=6,
            wraplength=390,
            relief=tk.SOLID,
            bd=1,
        )
        self.lbl_warn.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self.lbl_warn.grid_remove()

        eingaben = [
            ("Betrag €:", self.var_betrag),
            ("Von:", self.var_von),
            ("Bis:", self.var_bis),
            ("Zinssatz:", self.var_zinssatz),
        ]
        for idx, (label, var) in enumerate(eingaben, start=1):
            ttk.Label(root_frm, text=label).grid(row=idx, column=0, sticky="e", padx=(0, 8), pady=3)
            ent = ttk.Entry(root_frm, textvariable=var, justify=tk.RIGHT, width=18)
            ent.grid(row=idx, column=1, sticky="ew", pady=3)
            ent.bind("<FocusIn>", lambda _e, w=ent: self._markiere_entry_inhalt(w), add="+")
            if self._erstes_entry is None:
                self._erstes_entry = ent
            if label == "Zinssatz:":
                ttk.Label(root_frm, text="PP über BZ").grid(row=idx, column=2, sticky="w", padx=(6, 0))

        verz_row = len(eingaben) + 1
        ttk.Label(root_frm, text="Verzinsung:").grid(row=verz_row, column=0, sticky="e", padx=(0, 8), pady=4)
        mode_frm = ttk.Frame(root_frm)
        mode_frm.grid(row=verz_row, column=1, columnspan=2, sticky="w", pady=4)
        ttk.Radiobutton(mode_frm, text="PP über Basiszinssatz", variable=self.var_modus, value="PP", command=self.berechnen).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Radiobutton(mode_frm, text="% Festzins", variable=self.var_modus, value="PCT", command=self.berechnen).pack(side=tk.LEFT)

        sep = ttk.Separator(root_frm, orient=tk.HORIZONTAL)
        sep.grid(row=verz_row + 1, column=0, columnspan=3, sticky="ew", pady=6)

        ausgaben = [
            ("Zinsbetrag €:", self.var_zinsbetrag),
            ("Gesamt €:", self.var_gesamt),
            ("Ø € / Tag:", self.var_avg_tag),
            ("Ø € / Jahr:", self.var_avg_jahr),
            ("Zinstage:", self.var_zinstage),
            ("Ø Prozent:", self.var_avg_pct),
            ("Künftig/Tag €:", self.var_kuenftig_tag),
            ("Künftig/Jahr €:", self.var_kuenftig_jahr),
        ]
        base_out_row = verz_row + 2
        for offset, (label, var) in enumerate(ausgaben):
            r = base_out_row + offset
            ttk.Label(root_frm, text=label).grid(row=r, column=0, sticky="e", padx=(0, 8), pady=2)
            ent = ttk.Entry(root_frm, textvariable=var, justify=tk.RIGHT, width=18, state="readonly")
            ent.grid(row=r, column=1, sticky="ew", pady=2)

        btn_row = base_out_row + len(ausgaben) + 1
        btn_frm = ttk.Frame(root_frm)
        btn_frm.grid(row=btn_row, column=0, columnspan=3, sticky="ew", pady=(10, 4))

        ttk.Button(btn_frm, text="i", width=3, command=self._zeige_info).pack(side=tk.LEFT, padx=(0, 2))
        btn_bz = ttk.Button(
            btn_frm,
            text="⚙",
            width=3,
            command=lambda: self._dialog_basiszins_pflegen(aktuellem_halbjahr_stichtag()),
        )
        btn_bz.pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_frm, text="Rechnen", command=self.berechnen).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(btn_frm, text="ClipB", command=self._kopiere_clipboard).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(btn_frm, text="Beenden", command=self.schliessen).pack(side=tk.RIGHT)

    def _naechster_stichtag_nach(self, tag: date) -> date:
        if tag.month < 7:
            return date(tag.year, 7, 1)
        return date(tag.year + 1, 1, 1)

    def _fehlende_stichtage_im_zeitraum(self, von_dt: date, bis_dt: date) -> tuple[list[date], list[date]]:
        if bis_dt < von_dt:
            return [], []
        vorhandene_endgueltig = {e.ab_datum for e in self.tabelle if not e.vorlaeufig}
        stichtag_jetzt = aktuellem_halbjahr_stichtag()
        fehlend_aktuell_oder_aelter: list[date] = []
        fehlend_zukuenftig: list[date] = []

        # Alle Halbjahres-Stichtage pruefen, die im Berechnungszeitraum (von_dt < cur <= bis_dt) liegen
        cur = aktuellem_halbjahr_stichtag(von_dt)
        if cur < von_dt:
            cur = self._naechster_stichtag_nach(cur)
        while cur <= bis_dt:
            if cur not in vorhandene_endgueltig:
                if cur <= stichtag_jetzt:
                    fehlend_aktuell_oder_aelter.append(cur)
                else:
                    fehlend_zukuenftig.append(cur)
            cur = self._naechster_stichtag_nach(cur)
        return fehlend_aktuell_oder_aelter, fehlend_zukuenftig

    def _aktualisiere_warnbanner(self, von_dt: date, bis_dt: date, nach_bz: bool) -> None:
        aktuell_ok, stichtag, _ = pruefe_aktuellen_basiszins_status(self.tabelle)
        fehlend_alt, fehlend_neu = self._fehlende_stichtage_im_zeitraum(von_dt, bis_dt) if nach_bz else ([], [])
        geht_ueber_aktuellen_stichtag = nach_bz and (bis_dt >= stichtag) and (not aktuell_ok)

        if not aktuell_ok and (not nach_bz or geht_ueber_aktuellen_stichtag):
            self.var_warnung.set(
                f"WARNUNG – Vorläufiger Basiszinssatz ab {stichtag.strftime('%d.%m.%Y')} aktiv "
                f"(noch nicht endgültig eingegeben). Bitte Bundesbank-Wert erfassen."
            )
            self.lbl_warn.configure(bg="#fef3c7", fg="#92400e")
            self.lbl_warn.grid()
        elif fehlend_alt or fehlend_neu:
            teile: list[str] = []
            if fehlend_alt:
                teile.append("fehlende Stichtage: " + ", ".join(d.strftime("%d.%m.%Y") for d in fehlend_alt))
            if fehlend_neu:
                teile.append("noch nicht bekanntgegebene Stichtage: " + ", ".join(d.strftime("%d.%m.%Y") for d in fehlend_neu))
            self.var_warnung.set(
                "WARNUNG – Berechnung geht über Basiszinssatz-Termin(e) ohne vorliegenden Satz hinaus ("
                + "; ".join(teile)
                + ")."
            )
            self.lbl_warn.configure(bg="#fef3c7", fg="#92400e")
            self.lbl_warn.grid()
        else:
            self.var_warnung.set("")
            self.lbl_warn.grid_remove()

    def _pruefe_pin(self) -> bool:
        dlg = tk.Toplevel(self.win)
        dlg.title("Sicherheitsabfrage (PIN)")
        dlg.transient(self.win)
        dlg.grab_set()
        dlg.resizable(False, False)

        result = {"ok": False}
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frm, text="Bitte PIN für netzweite Aktualisierung des Basiszinssatzes eingeben:").pack(anchor="w", pady=(0, 6))
        var_pin = tk.StringVar()
        ent = ttk.Entry(frm, textvariable=var_pin, show="*")
        ent.pack(fill=tk.X, pady=(0, 10))
        ent.focus_set()

        def _ok(_e=None) -> None:
            if var_pin.get().strip() == DIALOG_PIN:
                result["ok"] = True
                dlg.destroy()
            else:
                messagebox.showerror("PIN ungültig", "Die eingegebene PIN ist nicht korrekt.", parent=dlg)

        btns = ttk.Frame(frm)
        btns.pack(fill=tk.X)
        ttk.Button(btns, text="OK", command=_ok).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        ent.bind("<Return>", _ok)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self.win.wait_window(dlg)
        return result["ok"]

    def _dialog_basiszins_pflegen(self, ziel_stichtag: date) -> None:
        dlg = tk.Toplevel(self.win)
        dlg.title("Basiszinssatz aktualisieren")
        dlg.transient(self.win)
        dlg.grab_set()
        dlg.resizable(False, False)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        aktuell_eintrag = next((e for e in self.tabelle if e.ab_datum == ziel_stichtag), None)
        var_datum = tk.StringVar(value=ziel_stichtag.strftime("%d.%m.%Y"))
        var_satz = tk.StringVar(value=format_de_prozent(aktuell_eintrag.satz_prozent) if aktuell_eintrag else "1,27")
        var_vorl = tk.BooleanVar(value=bool(aktuell_eintrag.vorlaeufig) if aktuell_eintrag else True)

        ttk.Label(
            frm,
            text=(
                f"Der Basiszinssatz ab {ziel_stichtag.strftime('%d.%m.%Y')} ist noch nicht endgültig gepflegt.\n"
                "Es wird bis zur Eingabe ein vorläufiger Wert mit Warnvermerk verwendet."
            ),
            wraplength=420,
            justify=tk.LEFT,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ttk.Label(frm, text="Gültig ab:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_datum = ttk.Entry(frm, textvariable=var_datum, width=16)
        ent_datum.grid(row=1, column=1, sticky="w", pady=4)
        ent_datum.bind("<FocusIn>", lambda _e, w=ent_datum: self._markiere_entry_inhalt(w), add="+")

        ttk.Label(frm, text="Basiszinssatz (%):").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_satz = ttk.Entry(frm, textvariable=var_satz, width=16)
        ent_satz.grid(row=2, column=1, sticky="w", pady=4)
        ent_satz.bind("<FocusIn>", lambda _e, w=ent_satz: self._markiere_entry_inhalt(w), add="+")

        ttk.Checkbutton(frm, text="Als vorläufig (Warnvermerk) markieren", variable=var_vorl).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=4
        )

        btn_bbk = ttk.Button(frm, text="Bundesbank öffnen", command=lambda: webbrowser.open(BUNDESBANK_URL))
        btn_bbk.grid(row=4, column=0, sticky="w", pady=(8, 0))

        def _speichern() -> None:
            dt = parse_de_datum(var_datum.get())
            satz = parse_de_decimal(var_satz.get())
            if dt is None or satz is None:
                messagebox.showwarning("Ungültige Eingabe", "Bitte gültiges Datum und gültigen Zinssatz eingeben.", parent=dlg)
                return
            if not self._pruefe_pin():
                return
            neue_tabelle = [e for e in self.tabelle if e.ab_datum != dt]
            neue_tabelle.append(BasiszinssatzEintrag(ab_datum=dt, satz_prozent=satz, vorlaeufig=bool(var_vorl.get())))
            neue_tabelle.sort(key=lambda e: e.ab_datum)
            try:
                self.basiszins_pfad = speichere_basiszins_netzweit(self.siu, neue_tabelle, self.netz_verzeichnis)
                self.tabelle = neue_tabelle
                self.berechnen()
                messagebox.showinfo("Gespeichert", f"Basiszinssatz netzweit gespeichert:\n{self.basiszins_pfad}", parent=dlg)
                dlg.destroy()
            except Exception as exc:
                messagebox.showerror("Fehler beim Speichern", str(exc), parent=dlg)

        act_frm = ttk.Frame(frm)
        act_frm.grid(row=4, column=1, sticky="e", pady=(8, 0))
        ttk.Button(act_frm, text="Netzweit speichern", command=_speichern).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(act_frm, text="Schließen", command=dlg.destroy).pack(side=tk.LEFT)

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self.win.wait_window(dlg)

    def berechnen(self) -> None:
        betrag = parse_de_decimal(self.var_betrag.get()) or Decimal("0.00")
        von_dt = parse_de_datum(self.var_von.get()) or date.today()
        bis_dt = parse_de_datum(self.var_bis.get()) or von_dt
        zinssatz = parse_de_decimal(self.var_zinssatz.get()) or Decimal("0.00")
        nach_bz = (self.var_modus.get() == "PP")

        self._aktualisiere_warnbanner(von_dt, bis_dt, nach_bz)

        erg = berechne_zinsen(
            betrag=betrag,
            von_datum=von_dt,
            bis_datum=bis_dt,
            zinssatz=zinssatz,
            nach_basiszins=nach_bz,
            tabelle=self.tabelle,
        )
        self.var_zinsbetrag.set(format_de_betrag(erg.zinsbetrag))
        self.var_gesamt.set(format_de_betrag(erg.gesamt))
        self.var_avg_tag.set(format_de_betrag(erg.durchschnitt_tag))
        self.var_avg_jahr.set(format_de_betrag(erg.durchschnitt_jahr))
        self.var_zinstage.set(str(erg.zinstage))
        self.var_avg_pct.set(format_de_prozent(erg.durchschnitt_prozent))
        self.var_kuenftig_tag.set(format_de_betrag(erg.kuenftig_tag))
        self.var_kuenftig_jahr.set(format_de_betrag(erg.kuenftig_jahr))

    def _kopiere_clipboard(self) -> None:
        self.berechnen()
        modus_txt = (
            f"{self.var_zinssatz.get().strip()} Prozentpunkte über dem Basiszinssatz"
            if self.var_modus.get() == "PP"
            else f"{self.var_zinssatz.get().strip()} % Zinsen"
        )
        warn_txt = " [HINWEIS: Vorläufiger Basiszinssatz]" if self.var_warnung.get().strip() else ""
        text = (
            f"Zinsberechnung ({self.var_von.get().strip()} bis {self.var_bis.get().strip()}, "
            f"{self.var_zinstage.get().strip()} Tage): Betrag {self.var_betrag.get().strip()} € | "
            f"{modus_txt} | Zinsen {self.var_zinsbetrag.get().strip()} € | Gesamt {self.var_gesamt.get().strip()} €{warn_txt}"
        )
        self.win.clipboard_clear()
        self.win.clipboard_append(text)
        messagebox.showinfo("Zwischenablage", "Zinsberechnung wurde in die Zwischenablage kopiert.", parent=self.win)

    def _zeige_info(self) -> None:
        messagebox.showinfo(
            "Info – Zinsrechner",
            f"SokoIur Zinsrechner\nBasiszinssatz-Datei: {self.basiszins_pfad}\n"
            f"Stichtage: 01.01. und 01.07. (Bundesbank)",
            parent=self.win,
        )

    def schliessen(self) -> None:
        if self._save_job is not None:
            try:
                self.win.after_cancel(self._save_job)
            except tk.TclError:
                pass
            self._save_job = None
        self._speichere_fenster_position()
        self.win.destroy()


def oeffne_zinsrechner(
    parent: tk.Misc,
    siu: SiuManager | None = None,
    netz_verzeichnis: Path | None = None,
    version: str = "",
) -> ZinsrechnerFenster:
    return ZinsrechnerFenster(parent=parent, siu=siu, netz_verzeichnis=netz_verzeichnis, version=version)
