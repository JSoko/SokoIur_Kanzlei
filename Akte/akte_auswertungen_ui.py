# -*- coding: utf-8 -*-
r"""
Aktenkonto-Ansicht, Aktensuche, Kanzlei-Auswertungen und Recherche-Dialoge.
"""
from __future__ import annotations

import os
import platform
import subprocess
import tkinter as tk
import webbrowser
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

from si_core import format_de_betrag, parse_datum_flexibel
from si_core.siu_io import ist_systemstatus_online
from akte_config import split_aktenzeichen


class AkteAuswertungenUiMixin:
    """Mixin für Aktenkonto, Suche, Auswertungen und Recherche."""

    @staticmethod
    def _ak_round2(val: float | Decimal) -> Decimal:
        return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @staticmethod
    def _ak_to_float(val: Any, default: float = 0.0) -> float:
        if val is None:
            return default
        if isinstance(val, Decimal):
            return float(val)
        if isinstance(val, (int, float)):
            return float(val)
        s = str(val).strip().replace("€", "").strip()
        if not s:
            return default
        if "," in s and "." in s:
            s = s.replace(".", "").replace(",", ".")
        elif "," in s:
            s = s.replace(",", ".")
        try:
            return float(s)
        except ValueError:
            return default

    @staticmethod
    def _ak_to_int(val: Any, default: int = 0) -> int:
        if val is None or isinstance(val, bool):
            return default
        if isinstance(val, int):
            return val
        s = str(val).strip()
        if not s:
            return default
        try:
            return int(round(float(s.replace(",", "."))))
        except ValueError:
            return default

    @classmethod
    def _fmt_eur(cls, val: Any) -> str:
        d = val if isinstance(val, Decimal) else cls._ak_round2(cls._ak_to_float(val, 0.0))
        return format_de_betrag(float(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)), False)

    def _lade_aktenkonto_rohdaten(self, az: str) -> list[dict[str, Any]]:
        jahr_s, nr_s = split_aktenzeichen(az)
        jahr_i = self._ak_to_int(jahr_s, 0)
        nr_i = self._ak_to_int(nr_s, 0)
        if not jahr_i or not nr_i:
            return []

        if ist_systemstatus_online(self.siu) and self.service.akten_repo.ist_pg_erreichbar(max_alter_sek=5.0, timeout_sek=0.5):
            try:
                with self.service.akten_repo._connect_pg(timeout_sek=2) as conn:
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
                        cols = [str(d[0]).lower() for d in (cur.description or [])]
                        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
                return rows
            except Exception:
                pass

        return []

    def _zeige_aktenkonto_ansicht(self, az: str) -> str:
        self.text_detail.grid_remove()
        self.file_frame.grid_remove()
        if hasattr(self, "fristen_frame"):
            self.fristen_frame.grid_remove()
        self.aktenkonto_frame.grid(row=0, column=0, sticky="nsew")

        for iid in self.tree_aktenkonto.get_children():
            self.tree_aktenkonto.delete(iid)

        rohdaten = self._lade_aktenkonto_rohdaten(az)

        geb_sum = Decimal("0.00")
        aus_sum = Decimal("0.00")
        fremd_sum = Decimal("0.00")
        netto_erloes = Decimal("0.00")

        for idx, row in enumerate(rohdaten):
            dt_wert = parse_datum_flexibel(row.get("wert"), fallback=date.today())
            datum_str = dt_wert.strftime("%d.%m.%y")
            gkto = self._ak_to_int(row.get("gegenkonto"), 0)
            fkto = self._ak_to_int(row.get("finanzkonto"), 0)
            betrag_d = Decimal(str(self._ak_to_float(row.get("betrag"), 0.0)))
            ust_d = Decimal(str(self._ak_to_float(row.get("ust"), 0.0)))

            if (Decimal("100.00") + ust_d) != 0:
                netto_d = self._ak_round2(betrag_d / ((ust_d / Decimal("100.00")) + Decimal("1.00")))
            else:
                netto_d = Decimal("0.00")

            geb_cell = Decimal("0.00")
            aus_cell = Decimal("0.00")
            fremd_cell = Decimal("0.00")

            if gkto == 2000:
                geb_sum += betrag_d
                geb_cell = self._ak_round2(betrag_d)
                if fkto != 8400:
                    netto_erloes += netto_d
            elif gkto == 4000:
                aus_cell = self._ak_round2(betrag_d)
                aus_sum += betrag_d
            else:
                fremd_cell = self._ak_round2(betrag_d)
                fremd_sum += betrag_d

            self.tree_aktenkonto.insert(
                "",
                tk.END,
                iid=str(row.get("id") or idx),
                values=(
                    datum_str,
                    format_de_betrag(float(geb_cell), False),
                    format_de_betrag(float(aus_cell), False),
                    format_de_betrag(float(fremd_cell), False),
                    str(row.get("text") or ""),
                ),
            )

        geb_s = format_de_betrag(float(self._ak_round2(geb_sum)), False)
        aus_s = format_de_betrag(float(self._ak_round2(aus_sum)), False)
        fremd_s = format_de_betrag(float(self._ak_round2(fremd_sum)), False)
        netto_s = format_de_betrag(float(self._ak_round2(netto_erloes)), False)
        return f"Gebühren: {geb_s} € - Auslagen: {aus_s} € - Fremdgeld: {fremd_s} € - Nettoerlös: {netto_s} €"

    def dialog_suche_oeffnen(self, kriterium: str = "rubrum") -> None:
        krit = kriterium.lower()
        if krit == "rechnungsnummer":
            rnr = self._frage_text("Akte nach Rechnungsnummer suchen", "Rechnungsnummer (z. B. 100123):")
            if not rnr:
                return
            az = self.service.suche_nach_rechnungsnummer(rnr)
            if az:
                self.akte_laden_und_anzeigen(az)
            else:
                messagebox.showinfo("Nicht gefunden", f"Zur Rechnungsnummer '{rnr}' wurde keine Akte gefunden.", parent=self.root)
            return

        if krit in ("adresse", "mandant", "gegner", "andere", "gerichte"):
            adr_id = self._adresse_auswaehlen_ueber_dialog(0)
            if not adr_id:
                return
            treffer = self.service.akten_suchen(kriterium=krit, adresse_id=adr_id, status_filter="alle")
            self._zeige_suchergebnisse(treffer, neues_fenster=False, titel=f"Suche ({krit} #{adr_id})")
            return

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Aktensuche nach {kriterium.capitalize()}")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, 460, 235)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        v_wert = tk.StringVar(value="")
        v_status = tk.StringVar(value="alle")
        v_neu_fenster = tk.BooleanVar(value=False)

        ttk.Label(frm, text="Suchbegriff / Wert:").grid(row=0, column=0, sticky="e", padx=6, pady=4)
        if krit == "referat":
            werte = self.service.liste_referate()
            if werte:
                v_wert.set(werte[0])
            cb = ttk.Combobox(frm, textvariable=v_wert, values=werte, state="readonly")
            cb.grid(row=0, column=1, sticky="ew", pady=4)
            cb.focus_set()
        elif krit == "anlagejahr":
            jahre = [str(y) for y in range(datetime.now().year, datetime.now().year - 30, -1)]
            v_wert.set(jahre[0])
            cb = ttk.Combobox(frm, textvariable=v_wert, values=jahre, state="readonly")
            cb.grid(row=0, column=1, sticky="ew", pady=4)
            cb.focus_set()
        else:
            ent = ttk.Entry(frm, textvariable=v_wert)
            ent.grid(row=0, column=1, sticky="ew", pady=4)
            ent.focus_set()

        st_frm = ttk.Frame(frm)
        st_frm.grid(row=1, column=0, columnspan=2, sticky="w", pady=6)
        ttk.Radiobutton(st_frm, text="Alle", variable=v_status, value="alle").pack(side=tk.LEFT, padx=4)
        ttk.Radiobutton(st_frm, text="Aktive", variable=v_status, value="aktive").pack(side=tk.LEFT, padx=4)
        ttk.Radiobutton(st_frm, text="Abgelegte", variable=v_status, value="abgelegte").pack(side=tk.LEFT, padx=4)
        ttk.Checkbutton(frm, text="Gefundene Akte in neuem Fenster öffnen", variable=v_neu_fenster).grid(row=2, column=0, columnspan=2, sticky="w", pady=4)

        def starten(_e=None):
            treffer = self.service.akten_suchen(kriterium=krit, wert=v_wert.get(), status_filter=v_status.get())
            neu_f = v_neu_fenster.get()
            dlg.destroy()
            self._zeige_suchergebnisse(treffer, neues_fenster=neu_f, titel=f"Suchergebnis ({krit})")

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="Suchen", command=starten).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Return>", starten)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _zeige_suchergebnisse(self, treffer: list[dict[str, object]], neues_fenster: bool, titel: str) -> None:
        if not treffer:
            messagebox.showinfo("Keine Treffer", "Keine passende Akte gefunden.", parent=self.root)
            return
        if len(treffer) == 1:
            az = str(treffer[0].get("az") or "")
            if neues_fenster:
                self._starte_modul("aktes.exe", [f"-az{az}"])
            else:
                self.akte_laden_und_anzeigen(az)
            return

        dlg = tk.Toplevel(self.root)
        dlg.title(f"{titel} – {len(treffer)} Akten")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 760, 420)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(0, weight=1)

        cols = ("az", "rubrum", "referat", "sb", "ablage")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="browse")
        for cid, h, w in (("az", "AZ", 95), ("rubrum", "Rubrum", 310), ("referat", "Referat", 120), ("sb", "Sachb.", 100), ("ablage", "Ablage-Nr.", 95)):
            tree.heading(cid, text=h)
            tree.column(cid, width=w, anchor="w")
        sb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")

        for idx, row in enumerate(treffer):
            tree.insert("", tk.END, iid=str(idx), values=(row.get("az", ""), row.get("rubrum", ""), row.get("referat", ""), row.get("sachbearbeiter", ""), row.get("ablagenummer", "")))

        def auswaehlen(im_neuen_fenster: bool) -> None:
            sel = tree.selection()
            if not sel:
                return
            az = str(treffer[int(sel[0])].get("az") or "")
            dlg.destroy()
            if im_neuen_fenster:
                self._starte_modul("aktes.exe", [f"-az{az}"])
            else:
                self.akte_laden_und_anzeigen(az)

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn_bar, text="Öffnen", command=lambda: auswaehlen(neues_fenster)).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="In neuem Fenster", command=lambda: auswaehlen(True)).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT, padx=2)
        tree.bind("<Double-Button-1>", lambda _e: auswaehlen(neues_fenster))
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _recherche_ziel_starten(self, ziel_roh: str, suchbegriff: str = "") -> None:
        az_akt = self.aktuelle_akte.az if self.aktuelle_akte else ""
        rub_akt = self.aktuelle_akte.rubrum if self.aktuelle_akte else ""
        ziel = self.service.recherche_ziel_aufbereiten(ziel_roh=ziel_roh, suchbegriff=suchbegriff, az=az_akt, rubrum=rub_akt)
        if not ziel:
            return
        if ziel.lower().startswith(("http://", "https://")):
            webbrowser.open(ziel)
            self.var_status.set(f"Recherche geöffnet: {ziel}")
            return
        ziel_pfad = Path(ziel)
        if ziel_pfad.exists() and platform.system() == "Windows":
            if ziel_pfad.suffix.lower() == ".exe":
                subprocess.Popen([str(ziel_pfad)])
            else:
                os.startfile(str(ziel_pfad))  # type: ignore[attr-defined]
            self.var_status.set(f"Recherche gestartet: {ziel_pfad}")
            return
        messagebox.showwarning("Recherche-Ziel nicht gefunden", f"Das konfigurierte Ziel konnte nicht geöffnet werden:\n{ziel}", parent=self.root)

    def dialog_recherche(self, vorauswahl_idx: int | None = None) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Recherche-Ziele")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 720, 410)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(2, weight=1)

        v_such = tk.StringVar(value=self.aktuelle_akte.rubrum if self.aktuelle_akte else "")
        ttk.Label(frm, text="Optionaler Suchbegriff ({suchbegriff}):").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ent_such = ttk.Entry(frm, textvariable=v_such)
        ent_such.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ent_such.focus_set()

        cols = ("name", "ziel")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="browse")
        tree.heading("name", text="Bezeichnung")
        tree.heading("ziel", text="Ziel (URL / Programm / Pfad)")
        tree.column("name", width=210, anchor="w")
        tree.column("ziel", width=460, anchor="w")

        sb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.grid(row=2, column=0, sticky="nsew")
        sb.grid(row=2, column=1, sticky="ns")

        ziele = self.service.recherche_ziele_laden()
        for idx, z in enumerate(ziele):
            tree.insert("", tk.END, iid=str(idx), values=(z["name"], z["ziel"]))

        if vorauswahl_idx is not None and 0 <= vorauswahl_idx < len(ziele):
            tree.selection_set(str(vorauswahl_idx))
            tree.focus(str(vorauswahl_idx))
            tree.see(str(vorauswahl_idx))

        def oeffnen(_e=None) -> None:
            sel = tree.selection()
            if not sel:
                return
            ziel_wahl = ziele[int(sel[0])]["ziel"]
            such_wahl = v_such.get()
            dlg.destroy()
            self._recherche_ziel_starten(ziel_wahl, suchbegriff=such_wahl)

        def neues_ziel() -> None:
            if not self._pruefe_admin_passwort():
                return
            name = self._frage_text("Neues Recherche-Ziel", "Name im Recherche-Menü:")
            if not name:
                return
            ziel = self._frage_text("Ziel angeben", "URL oder Pfad (Platzhalter möglich: {suchbegriff}, {az}, {rubrum}):", initial="https://")
            if not ziel:
                return
            try:
                self.service.recherche_ziel_hinzufuegen(name, ziel)
                neu_idx = len(ziele)
                dlg.destroy()
                self._menueleiste_bauen()
                self.dialog_recherche(vorauswahl_idx=neu_idx)
            except Exception as exc:
                messagebox.showerror("Fehler", str(exc), parent=dlg)

        def ziel_bearbeiten() -> None:
            if not self._pruefe_admin_passwort():
                return
            sel = tree.selection()
            if not sel:
                messagebox.showinfo("Auswahl fehlt", "Bitte wählen Sie zuerst einen Eintrag zum Bearbeiten aus.", parent=dlg)
                return
            idx = int(sel[0])
            akt = ziele[idx]
            name = self._frage_text("Recherche-Ziel bearbeiten", "Name im Recherche-Menü:", initial=akt["name"])
            if not name:
                return
            ziel = self._frage_text("Ziel bearbeiten", "URL oder Pfad (Platzhalter möglich: {suchbegriff}, {az}, {rubrum}):", initial=akt["ziel"])
            if not ziel:
                return
            try:
                self.service.recherche_ziel_aktualisieren(idx, name, ziel)
                dlg.destroy()
                self._menueleiste_bauen()
                self.dialog_recherche(vorauswahl_idx=idx)
            except Exception as exc:
                messagebox.showerror("Fehler", str(exc), parent=dlg)

        def ziel_verschieben(richtung: int) -> None:
            if not self._pruefe_admin_passwort():
                return
            sel = tree.selection()
            if not sel:
                messagebox.showinfo("Auswahl fehlt", "Bitte wählen Sie zuerst einen Eintrag aus.", parent=dlg)
                return
            idx = int(sel[0])
            try:
                neu_idx = self.service.recherche_ziel_verschieben(idx, richtung)
                dlg.destroy()
                self._menueleiste_bauen()
                self.dialog_recherche(vorauswahl_idx=neu_idx)
            except Exception as exc:
                messagebox.showerror("Fehler", str(exc), parent=dlg)

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn_bar, text="Öffnen", command=oeffnen).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="+ Ziel hinzufügen…", command=neues_ziel).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Bearbeiten…", command=ziel_bearbeiten).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="↑ Hoch", command=lambda: ziel_verschieben(-1)).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="↓ Runter", command=lambda: ziel_verschieben(1)).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT, padx=2)
        tree.bind("<Double-Button-1>", oeffnen)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_auswertung_nettoerloes_ablagejahr(self) -> None:
        daten = self.service.auswertung_nettoerloes_nach_ablagejahr()

        dlg = tk.Toplevel(self.root)
        dlg.title("Auswertung: Nettoerlös nach Ablagejahr")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 720, 460)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        sum_txt = (
            f"Gesamt (abgelegte Akten): {self._fmt_eur(daten['gesamt_netto'])} €  |  "
            f"Akten: {daten['gesamt_akten']}  |  "
            f"Ø pro abgelegter Akte: {self._fmt_eur(daten['gesamt_pro_akte'])} €"
        )
        ttk.Label(frm, text=sum_txt, font=("Segoe UI", 10, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        cols = ("jahr", "akten", "netto", "pro_akte")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="browse")
        tree.heading("jahr", text="Ablagejahr")
        tree.heading("akten", text="Abgelegte Akten")
        tree.heading("netto", text="Nettoerlös gesamt (€)")
        tree.heading("pro_akte", text="Nettoerlös / Akte (€)")
        tree.column("jahr", width=130, anchor="w")
        tree.column("akten", width=130, anchor="e")
        tree.column("netto", width=210, anchor="e")
        tree.column("pro_akte", width=210, anchor="e")

        sb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.grid(row=1, column=0, sticky="nsew")
        sb.grid(row=1, column=1, sticky="ns")

        for idx, item in enumerate(daten["jahre"]):
            tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(
                    str(item["jahr"]),
                    int(item["akten"]),
                    self._fmt_eur(item["netto"]),
                    self._fmt_eur(item["pro_akte"]),
                ),
            )

        tree.insert(
            "",
            tk.END,
            iid="GESAMT",
            values=(
                "Gesamt",
                int(daten["gesamt_akten"]),
                self._fmt_eur(daten["gesamt_netto"]),
                self._fmt_eur(daten["gesamt_pro_akte"]),
            ),
        )

        def akten_anzeigen() -> None:
            sel = tree.selection()
            if not sel or sel[0] == "GESAMT":
                return
            jahr_str = str(daten["jahre"][int(sel[0])]["jahr"])
            dlg.destroy()
            treffer = self.service.akten_suchen(kriterium="ablagejahr", wert=jahr_str, status_filter="abgelegte")
            self._zeige_suchergebnisse(treffer, neues_fenster=False, titel=f"Abgelegte Akten {jahr_str}")

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn_bar, text="Akten anzeigen", command=akten_anzeigen).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT, padx=2)
        tree.bind("<Double-Button-1>", lambda _e: akten_anzeigen())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_auswertung_nettoerloes_anlagejahr(self) -> None:
        daten = self.service.auswertung_nettoerloes_nach_anlagejahr()

        dlg = tk.Toplevel(self.root)
        dlg.title("Auswertung: Nettoerlös nach Anlagejahr")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 720, 460)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        sum_txt = (
            f"Gesamt: {self._fmt_eur(daten['gesamt_netto'])} €  |  "
            f"Akten: {daten['gesamt_akten']}  |  "
            f"Ø pro angelegter Akte: {self._fmt_eur(daten['gesamt_pro_akte'])} €"
        )
        ttk.Label(frm, text=sum_txt, font=("Segoe UI", 10, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        cols = ("jahr", "akten", "netto", "pro_akte")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="browse")
        tree.heading("jahr", text="Anlagejahr")
        tree.heading("akten", text="Angelegte Akten")
        tree.heading("netto", text="Nettoerlös gesamt (€)")
        tree.heading("pro_akte", text="Nettoerlös / Akte (€)")
        tree.column("jahr", width=130, anchor="w")
        tree.column("akten", width=130, anchor="e")
        tree.column("netto", width=210, anchor="e")
        tree.column("pro_akte", width=210, anchor="e")

        sb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.grid(row=1, column=0, sticky="nsew")
        sb.grid(row=1, column=1, sticky="ns")

        for idx, item in enumerate(daten["jahre"]):
            tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(
                    str(item["jahr"]),
                    int(item["akten"]),
                    self._fmt_eur(item["netto"]),
                    self._fmt_eur(item["pro_akte"]),
                ),
            )

        tree.insert(
            "",
            tk.END,
            iid="GESAMT",
            values=(
                "Gesamt",
                int(daten["gesamt_akten"]),
                self._fmt_eur(daten["gesamt_netto"]),
                self._fmt_eur(daten["gesamt_pro_akte"]),
            ),
        )

        def akten_anzeigen() -> None:
            sel = tree.selection()
            if not sel or sel[0] == "GESAMT":
                return
            jahr_str = str(daten["jahre"][int(sel[0])]["jahr"])
            dlg.destroy()
            treffer = self.service.akten_suchen(kriterium="anlagejahr", wert=jahr_str, status_filter="alle")
            self._zeige_suchergebnisse(treffer, neues_fenster=False, titel=f"Anlagejahr {jahr_str}")

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn_bar, text="Akten anzeigen", command=akten_anzeigen).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT, padx=2)
        tree.bind("<Double-Button-1>", lambda _e: akten_anzeigen())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_auswertung_akten_uebersicht(self) -> None:
        basis_daten = self.service.auswertung_akten_uebersicht()

        dlg = tk.Toplevel(self.root)
        dlg.title("Auswertung: Akten")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 720, 500)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(2, weight=1)

        filter_bar = ttk.Frame(frm)
        filter_bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))

        v_sg = tk.StringVar(value="Alle")
        v_sb = tk.StringVar(value="Alle")

        sg_werte = ["Alle"] + list(basis_daten.get("sachgebiete") or [])
        sb_werte = ["Alle"] + list(basis_daten.get("sachbearbeiter") or [])

        ttk.Label(filter_bar, text="Sachgebiet:").pack(side=tk.LEFT, padx=(0, 4))
        cb_sg = ttk.Combobox(filter_bar, textvariable=v_sg, values=sg_werte, state="readonly", width=22)
        cb_sg.pack(side=tk.LEFT, padx=(0, 12))

        ttk.Label(filter_bar, text="Sachbearbeiter:").pack(side=tk.LEFT, padx=(0, 4))
        cb_sb = ttk.Combobox(filter_bar, textvariable=v_sb, values=sb_werte, state="readonly", width=22)
        cb_sb.pack(side=tk.LEFT, padx=(0, 12))

        lbl_sum = ttk.Label(frm, text="", font=("Segoe UI", 10, "bold"))
        lbl_sum.grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 6))

        cols = ("jahr", "alle", "aktiv", "abgelegt")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="browse")
        tree.heading("jahr", text="Jahr")
        tree.heading("alle", text="Alle Akten")
        tree.heading("aktiv", text="Aktive Akten")
        tree.heading("abgelegt", text="Abgelegte Akten")
        tree.column("jahr", width=140, anchor="w")
        tree.column("alle", width=180, anchor="e")
        tree.column("aktiv", width=180, anchor="e")
        tree.column("abgelegt", width=180, anchor="e")

        sb_y = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb_y.set)
        tree.grid(row=2, column=0, sticky="nsew")
        sb_y.grid(row=2, column=1, sticky="ns")

        aktuelle_daten: dict[str, Any] = {"jahre": []}

        def laden_und_fuellen(_event=None) -> None:
            daten = self.service.auswertung_akten_uebersicht(
                sachgebiet=v_sg.get(),
                sachbearbeiter=v_sb.get(),
            )
            aktuelle_daten.clear()
            aktuelle_daten.update(daten)

            lbl_sum.configure(
                text=(
                    f"Insgesamt: Alle {daten['gesamt_alle']}  |  "
                    f"Aktiv {daten['gesamt_aktiv']}  |  "
                    f"Abgelegt {daten['gesamt_abgelegt']}"
                )
            )

            for iid in tree.get_children():
                tree.delete(iid)

            for idx, item in enumerate(daten["jahre"]):
                tree.insert(
                    "",
                    tk.END,
                    iid=str(idx),
                    values=(str(item["jahr"]), int(item["alle"]), int(item["aktiv"]), int(item["abgelegt"])),
                )

            tree.insert(
                "",
                tk.END,
                iid="INSGESAMT",
                values=(
                    "Insgesamt",
                    int(daten["gesamt_alle"]),
                    int(daten["gesamt_aktiv"]),
                    int(daten["gesamt_abgelegt"]),
                ),
            )

        cb_sg.bind("<<ComboboxSelected>>", laden_und_fuellen)
        cb_sb.bind("<<ComboboxSelected>>", laden_und_fuellen)
        laden_und_fuellen()

        def akten_anzeigen() -> None:
            sel = tree.selection()
            if not sel:
                return
            sg_val = v_sg.get()
            sb_val = v_sb.get()
            if sel[0] == "INSGESAMT":
                treffer = self.service.akten_suchen(kriterium="alle", wert="", status_filter="alle")
                titel = "Alle Akten"
            else:
                jahr_str = str(aktuelle_daten["jahre"][int(sel[0])]["jahr"])
                treffer = self.service.akten_suchen(kriterium="anlagejahr", wert=jahr_str, status_filter="alle")
                titel = f"Akten Anlagejahr {jahr_str}"
            if sg_val and sg_val != "Alle":
                treffer = [r for r in treffer if str(r.get("referat") or "").strip() == sg_val]
            if sb_val and sb_val != "Alle":
                treffer = [r for r in treffer if str(r.get("sachbearbeiter") or "").strip() == sb_val]
            dlg.destroy()
            self._zeige_suchergebnisse(treffer, neues_fenster=False, titel=titel)

        def filter_zuruecksetzen() -> None:
            v_sg.set("Alle")
            v_sb.set("Alle")
            laden_und_fuellen()

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn_bar, text="Akten anzeigen", command=akten_anzeigen).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Filter zurücksetzen", command=filter_zuruecksetzen).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT, padx=2)
        tree.bind("<Double-Button-1>", lambda _e: akten_anzeigen())
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    # Rückwärtskompatible Aliase für bestehende Aufrufer (z. B. Menü Buchhaltung)
    def dialog_auswertung_nettoerloese(self, bezug: str = "anlagejahr") -> None:
        if bezug == "ablagejahr":
            self.dialog_auswertung_nettoerloes_ablagejahr()
        else:
            self.dialog_auswertung_nettoerloes_anlagejahr()

    def dialog_auswertung_spesen(self) -> None:
        self.dialog_auswertung_akten_uebersicht()