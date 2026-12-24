# -*- coding: utf-8 -*-
"""Darstellungseinstellungen, Akten-Verknüpfungsanzeige und Feld-Validierungen für SokoIur Adresse."""
from __future__ import annotations

import platform
import subprocess
import sys
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import ttk

from si_core.akten_repo import ermittle_akten_fuer_adresse
from si_core.passwort_generator import generiere_deutsches_passwort
from si_core.siu_io import ist_systemstatus_online

try:
    import pyodbc
except ImportError:
    pyodbc = None


class AdresseDialogeMixin:
    """Mixin für Darstellungsdialog, Akten-Links, Cloud-Passwort und IBAN/BIC/PLZ-Prüfung."""

    # -----------------------------------------------------------------------
    # Cloud-Passwort-Generator-Dialog
    # -----------------------------------------------------------------------

    def cloud_passwort_dialog_oeffnen(self) -> None:
        var = self.field_vars.get("Cloudpw")
        if var is None:
            return

        dlg = tk.Toplevel(self.root)
        dlg.title("Cloud-Passwort vorschlagen")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        self._positioniere_im_hauptfenster(dlg, 480, 235)

        vorschlag_var = tk.StringVar(value=generiere_deutsches_passwort(4, 2, "-"))
        status_var = tk.StringVar(value="")

        frame = ttk.Frame(dlg, padding=14)
        frame.pack(fill=tk.BOTH, expand=True)
        frame.columnconfigure(0, weight=1)

        ttk.Label(
            frame,
            text="Passwortvorschlag (4 deutsche Wörter mit Großschreibung, mind. 2 Zahlen):",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))

        ent_pw = ttk.Entry(frame, textvariable=vorschlag_var, font=self.entry_font or ("Segoe UI", 10))
        ent_pw.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8), ipady=3)
        ent_pw.select_range(0, tk.END)
        ent_pw.focus_set()

        def neu_wuerfeln() -> None:
            vorschlag_var.set(generiere_deutsches_passwort(4, 2, "-"))
            status_var.set("")
            ent_pw.select_range(0, tk.END)

        def in_zwischenablage_kopieren() -> None:
            pw = vorschlag_var.get().strip()
            if not pw:
                return
            dlg.clipboard_clear()
            dlg.clipboard_append(pw)
            status_var.set("In die Zwischenablage kopiert.")

        def uebernehmen() -> None:
            pw = vorschlag_var.get().strip()
            if not pw:
                self._msg_warn("Hinweis", "Bitte ein Passwort eingeben oder vorschlagen lassen.", parent=dlg)
                return

            vorhanden = var.get().strip()
            if vorhanden and vorhanden != pw:
                bestaetigt = self._msg_ask_yes_no(
                    "Passwort überschreiben?",
                    "Für Cloud-PW ist bereits ein Eintrag vorhanden.\n\n"
                    "Soll das bestehende Passwort überschrieben werden?",
                    parent=dlg,
                )
                if not bestaetigt:
                    return

            var.set(pw)
            dlg.destroy()

        action_row = ttk.Frame(frame)
        action_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Button(action_row, text="Neu würfeln", command=neu_wuerfeln).pack(side=tk.LEFT)
        ttk.Button(action_row, text="Kopieren", command=in_zwischenablage_kopieren).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Label(action_row, textvariable=status_var, foreground="#15803d").pack(side=tk.LEFT, padx=(10, 0))

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn_row, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_row, text="Übernehmen", command=uebernehmen).pack(side=tk.RIGHT)

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.bind("<Return>", lambda _e: uebernehmen())

    # -----------------------------------------------------------------------
    # Feld-Logik (IBAN / BIC / PLZ)
    # -----------------------------------------------------------------------

    def _on_kto_blur(self, _event=None) -> None:
        var = self.field_vars.get("Kto")
        if var is None:
            return
        eingabe = var.get().strip()
        if not eingabe:
            return

        code = ord(eingabe[0])
        if code < 65 or code > 122:
            self._msg_info(
                "IBAN",
                "Sie haben offensichtlich keine IBAN, sondern eine Kontonummer eingegeben.\n\n"
                "Bitte beachten Sie, dass ab dem 1. Februar 2014 die Verwendung der alten "
                "Kontonummern nicht mehr möglich ist!",
            )
            return

        links2 = eingabe[:2].upper()
        mitte5_8 = eingabe[4:8] if len(eingabe) >= 8 else ""
        if links2 == "DE" and mitte5_8 == "50652124":
            if "BLZ" in self.field_vars:
                self.field_vars["BLZ"].set("HELADEF1SLS")
            if "Bank" in self.field_vars:
                self.field_vars["Bank"].set("Sparkasse Langen-Seligenstadt")
        elif links2 == "DE" and mitte5_8 == "50592200":
            if "BLZ" in self.field_vars:
                self.field_vars["BLZ"].set("GENODE51DRE")
            if "Bank" in self.field_vars:
                self.field_vars["Bank"].set("Volksbank Dreieich")

    def _on_blz_blur(self, _event=None) -> None:
        var = self.field_vars.get("BLZ")
        if var is None:
            return
        eingabe = var.get().strip()
        if not eingabe:
            return

        code = ord(eingabe[0])
        if code < 65 or code > 122:
            self._msg_info(
                "IBAN",
                "Sie haben offensichtlich keine BIC, sondern eine Bankleitzahl eingegeben.\n\n"
                "Bitte beachten Sie, dass ab dem 1. Februar 2014 die Verwendung der alten "
                "Bankleitzahl nicht mehr möglich ist!",
            )
            return

        links11 = eingabe[:11].upper()
        if links11 == "GENODE51DRE" and "Bank" in self.field_vars:
            self.field_vars["Bank"].set("Volksbank Dreieich")
        elif links11 == "HELADEF1SLS" and "Bank" in self.field_vars:
            self.field_vars["Bank"].set("Sparkasse Langen-Seligenstadt")

    def _on_plz_blur(self, _event=None) -> None:
        var = self.field_vars.get("PLZ")
        if var is None:
            return
        plz_val = var.get().strip()
        if not plz_val:
            return

        plz_mdb = self._netz_file("plz.mdb")
        if pyodbc is None or not plz_mdb.exists():
            return

        conn = None
        try:
            conn_str = r"DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};" f"DBQ={plz_mdb};"
            conn = pyodbc.connect(conn_str, autocommit=True)
            cur = conn.cursor()
            cur.execute("SELECT Ort FROM PLZ WHERE PLZ = ?", (plz_val,))
            row = cur.fetchone()
            if row and row[0]:
                ort = str(row[0]).strip()
                if ort and "Ort" in self.field_vars:
                    self.field_vars["Ort"].set(ort)
                    self.root.bell()
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    # -----------------------------------------------------------------------
    # Darstellungseinstellungen & Arbeitsplatz-Programmwahl
    # -----------------------------------------------------------------------

    def _darstellung_anwenden(self) -> None:
        if self.entry_font is not None:
            self.entry_font.configure(family=self.font_family, size=self.font_size)
        if self.label_font is not None:
            self.label_font.configure(family=self.font_family, size=self.font_size)

        for entry in self.field_widgets.values():
            try:
                entry.grid_configure(ipady=self.field_ipady)
            except tk.TclError:
                pass

    def darstellung_dialog_oeffnen(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Einstellungen: Darstellung & Akte-Programm")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        self._positioniere_im_hauptfenster(dlg, 460, 340)

        alt_family = self.font_family
        alt_size = self.font_size
        alt_ipady = self.field_ipady
        alt_akte_modus = self.akte_exe_modus

        frame = ttk.Frame(dlg, padding=14)
        frame.pack(fill=tk.BOTH, expand=True)
        frame.columnconfigure(1, weight=1)

        ttk.Label(
            frame,
            text="Schriftart, Schriftgröße und Höhe der Eingabefelder festlegen\n"
                 "(Änderungen werden sofort als Vorschau angezeigt):",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))

        ttk.Label(frame, text="Schriftart:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
        verfuegbare_schriften = sorted({f for f in tkfont.families() if not f.startswith("@")})
        bevorzugte = ["Segoe UI", "Arial", "Calibri", "Consolas", "Tahoma", "Verdana", "Times New Roman"]
        auswahl_liste = [s for s in bevorzugte if s in verfuegbare_schriften] + [
            s for s in verfuegbare_schriften if s not in bevorzugte
        ]

        family_var = tk.StringVar(value=self.font_family)
        cb_family = ttk.Combobox(frame, textvariable=family_var, values=auswahl_liste, state="readonly")
        cb_family.grid(row=1, column=1, sticky="ew", pady=4)

        ttk.Label(frame, text="Schriftgröße (pt):").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=4)
        size_var = tk.IntVar(value=self.font_size)
        spin_size = ttk.Spinbox(frame, from_=8, to=20, increment=1, textvariable=size_var, width=8)
        spin_size.grid(row=2, column=1, sticky="w", pady=4)

        ttk.Label(frame, text="Feldhöhe (Zuschlag px):").grid(row=3, column=0, sticky="e", padx=(0, 8), pady=4)
        ipady_var = tk.IntVar(value=self.field_ipady)
        spin_ipady = ttk.Spinbox(frame, from_=0, to=12, increment=1, textvariable=ipady_var, width=8)
        spin_ipady.grid(row=3, column=1, sticky="w", pady=4)

        ttk.Separator(frame, orient=tk.HORIZONTAL).grid(row=4, column=0, columnspan=2, sticky="ew", pady=(10, 8))

        ttk.Label(frame, text="Aufruf akte.exe:").grid(row=5, column=0, sticky="ne", padx=(0, 8), pady=4)
        akte_modus_var = tk.StringVar(value=self.akte_exe_modus)
        akte_frame = ttk.Frame(frame)
        akte_frame.grid(row=5, column=1, sticky="w", pady=2)
        ttk.Radiobutton(
            akte_frame,
            text="akte.exe (cXProgramm)",
            variable=akte_modus_var,
            value="cx",
        ).pack(anchor="w")
        ttk.Radiobutton(
            akte_frame,
            text="aktes.exe (Python)",
            variable=akte_modus_var,
            value="python",
        ).pack(anchor="w", pady=(2, 0))

        def vorschau_aktualisieren(*_args) -> None:
            try:
                fam = family_var.get().strip() or self.DEFAULT_FONT_FAMILY
                sz = int(size_var.get())
                pad = int(ipady_var.get())
                if 7 <= sz <= 24 and 0 <= pad <= 14:
                    self.font_family = fam
                    self.font_size = sz
                    self.field_ipady = pad
                    self._darstellung_anwenden()
            except (ValueError, tk.TclError):
                pass

        cb_family.bind("<<ComboboxSelected>>", vorschau_aktualisieren)
        size_var.trace_add("write", vorschau_aktualisieren)
        ipady_var.trace_add("write", vorschau_aktualisieren)

        def standard_setzen() -> None:
            family_var.set(self.DEFAULT_FONT_FAMILY)
            size_var.set(self.DEFAULT_FONT_SIZE)
            ipady_var.set(self.DEFAULT_FIELD_IPADY)
            akte_modus_var.set("cx")
            vorschau_aktualisieren()

        def uebernehmen() -> None:
            vorschau_aktualisieren()
            self.akte_exe_modus = akte_modus_var.get()
            self.speichere_darstellung_einstellungen()
            dlg.destroy()

        def abbrechen() -> None:
            self.font_family = alt_family
            self.font_size = alt_size
            self.field_ipady = alt_ipady
            self.akte_exe_modus = alt_akte_modus
            self._darstellung_anwenden()
            dlg.destroy()

        def vkorr_starten() -> None:
            vorschau_aktualisieren()
            self.akte_exe_modus = akte_modus_var.get()
            self.speichere_darstellung_einstellungen()
            dlg.destroy()
            self.root.after(10, self.vornamen_korrigieren)

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        ttk.Button(btn_row, text="Standard", command=standard_setzen).pack(side=tk.LEFT)
        ttk.Button(btn_row, text="VKorr", command=vkorr_starten).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(btn_row, text="Abbrechen", command=abbrechen).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btn_row, text="Übernehmen", command=uebernehmen).pack(side=tk.RIGHT)

        dlg.protocol("WM_DELETE_WINDOW", abbrechen)
        dlg.bind("<Escape>", lambda _e: abbrechen())
        dlg.bind("<Return>", lambda _e: uebernehmen())

    # -----------------------------------------------------------------------
    # Weitere Akten zur Adresse (greift auf si_core.akten_repo zu)
    # -----------------------------------------------------------------------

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
        for exe_name in ("aktes.exe", "Akte.exe"):
            for base in (Path(__file__).resolve().parent, self.siu.pfad_prog, getattr(self, "aktiv_basis_pfad", self.siu.pfad_netz)):
                cand = base / exe_name
                if cand.exists() and platform.system() == "Windows":
                    subprocess.Popen([str(cand), *args], cwd=str(cand.parent))
                    return
        aktes_py = Path(__file__).resolve().parent / "aktes.py"
        if aktes_py.exists():
            subprocess.Popen([sys.executable, str(aktes_py), *args], cwd=str(aktes_py.parent))

    def _aktualisiere_andere_akten_anzeige(self, rec: dict[str, object] | None) -> None:
        if not hasattr(self, "andere_akten_text") or self.andere_akten_text is None:
            return
        if not self.andere_akten_text.winfo_exists():
            return

        aid = 0
        if rec:
            raw_id = self._get_record_value(rec, "ID")
            try:
                if raw_id is not None and str(raw_id).strip() != "":
                    aid = int(round(float(str(raw_id).strip().replace(",", "."))))
            except ValueError:
                aid = 0

        pg_ok = (
            not self.ist_offline_aktiv
            and ist_systemstatus_online(self.siu)
            and getattr(self.repo, "cfg", None) is not None
            and str(getattr(self.repo.cfg, "backend", "")).lower() == "postgres"
        )
        akten_liste = (
            ermittle_akten_fuer_adresse(
                aid,
                connect_pg_fn=getattr(self.repo, "_connect_pg", None),
                pg_erlaubt=pg_ok,
            )
            if aid > 0
            else []
        )

        self.andere_akten_text.configure(state="normal")
        self.andere_akten_text.delete("1.0", tk.END)
        self.andere_akten_text.configure(font=(self.font_family, self.font_size))

        if akten_liste:
            aktive_akten = [ak for ak in akten_liste if not bool(ak.get("ist_abgelegt"))]
            abgelegte_akten = [ak for ak in akten_liste if bool(ak.get("ist_abgelegt"))]

            if aktive_akten:
                for idx_ak, ak_item in enumerate(aktive_akten):
                    if idx_ak > 0:
                        self.andere_akten_text.insert(tk.END, ", ")
                    az_str = str(ak_item["az"])
                    tag_ak = f"ak_aktiv_{idx_ak}"
                    self.andere_akten_text.tag_configure(
                        tag_ak,
                        foreground="#15803d",
                        underline=True,
                        font=(self.font_family, self.font_size, "bold"),
                    )
                    self.andere_akten_text.tag_bind(
                        tag_ak,
                        "<Button-1>",
                        lambda _e, target_az=az_str: self._starte_akte_in_neuem_fenster(target_az),
                    )
                    self.andere_akten_text.tag_bind(
                        tag_ak,
                        "<Enter>",
                        lambda _e: self.andere_akten_text.configure(cursor="hand2"),
                    )
                    self.andere_akten_text.tag_bind(
                        tag_ak,
                        "<Leave>",
                        lambda _e: self.andere_akten_text.configure(cursor=""),
                    )
                    self.andere_akten_text.insert(tk.END, az_str, (tag_ak,))
                if abgelegte_akten:
                    self.andere_akten_text.insert(tk.END, "\n")

            if abgelegte_akten:
                self.andere_akten_text.insert(tk.END, "abgelegt: ")
                for idx_ak, ak_item in enumerate(abgelegte_akten):
                    if idx_ak > 0:
                        self.andere_akten_text.insert(tk.END, ", ")
                    az_str = str(ak_item["az"])
                    tag_ak = f"ak_abl_{idx_ak}"
                    self.andere_akten_text.tag_configure(
                        tag_ak,
                        foreground="#64748b",
                        underline=True,
                        font=(self.font_family, self.font_size),
                    )
                    self.andere_akten_text.tag_bind(
                        tag_ak,
                        "<Button-1>",
                        lambda _e, target_az=az_str: self._starte_akte_in_neuem_fenster(target_az),
                    )
                    self.andere_akten_text.tag_bind(
                        tag_ak,
                        "<Enter>",
                        lambda _e: self.andere_akten_text.configure(cursor="hand2"),
                    )
                    self.andere_akten_text.tag_bind(
                        tag_ak,
                        "<Leave>",
                        lambda _e: self.andere_akten_text.configure(cursor=""),
                    )
                    self.andere_akten_text.insert(tk.END, az_str, (tag_ak,))
        else:
            self.andere_akten_text.insert(tk.END, "–")

        self.andere_akten_text.configure(state="disabled")