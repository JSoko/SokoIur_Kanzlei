# -*- coding: utf-8 -*-
"""Suche-Dialog, Trefferliste und Vornamen-Korrektur (VKorr) für SokoIur Adresse."""
from __future__ import annotations

import re
import tkinter as tk
from tkinter import ttk

from si_core import cx_datum_zeit


class AdresseSucheVkorrMixin:
    """Mixin für Adresssuche und Vornamen-Bereinigung (VKorr)."""

    # -----------------------------------------------------------------------
    # Vornamen-Korrektur (VKorr)
    # -----------------------------------------------------------------------

    @staticmethod
    def _vorname_ist_namen_ohne_letztes_wort(name_val: str, vorname_val: str) -> bool:
        vorname_clean = " ".join(vorname_val.strip().split())
        if not vorname_clean:
            return False

        name_woerter = name_val.strip().split()
        if len(name_woerter) < 2:
            return False

        name_ohne_letztes = " ".join(name_woerter[:-1])
        return vorname_clean == name_ohne_letztes

    def _vkorr_einzel_dialog(
        self,
        name_val: str,
        vorname_val: str,
        treffer_nr: int,
        gesamt_treffer: int,
    ) -> str:
        dlg = tk.Toplevel(self.root)
        dlg.title(f"VKorr — Eintrag {treffer_nr} von {gesamt_treffer}")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, 620, 240)

        entscheidung = {"aktion": "cancel"}

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(
            frm,
            text="Der Vorname entspricht allen Wörtern des Namens ohne das letzte Wort.\n"
                 "Soll der Vorname gelöscht werden?",
            justify=tk.LEFT,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))

        ttk.Label(frm, text="Name:", font=("Segoe UI", 10, "bold")).grid(
            row=1, column=0, sticky="ne", padx=(0, 8), pady=4
        )
        ttk.Label(frm, text=name_val, wraplength=480, justify=tk.LEFT).grid(
            row=1, column=1, sticky="w", pady=4
        )

        ttk.Label(frm, text="Vorname:", font=("Segoe UI", 10, "bold")).grid(
            row=2, column=0, sticky="ne", padx=(0, 8), pady=4
        )
        ttk.Label(frm, text=vorname_val, wraplength=480, justify=tk.LEFT).grid(
            row=2, column=1, sticky="w", pady=4
        )

        def setze_aktion(wert: str):
            entscheidung["aktion"] = wert
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(16, 0))

        ttk.Button(btns, text="Vorname löschen", command=lambda: setze_aktion("delete")).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Ohne Nachfrage", command=lambda: setze_aktion("all_delete")).pack(side=tk.LEFT, padx=6)
        ttk.Button(btns, text="Überspringen", command=lambda: setze_aktion("skip")).pack(side=tk.LEFT, padx=6)
        ttk.Button(btns, text="Abbrechen", command=lambda: setze_aktion("cancel")).pack(side=tk.RIGHT)

        dlg.protocol("WM_DELETE_WINDOW", lambda: setze_aktion("cancel"))
        dlg.bind("<Escape>", lambda _e: setze_aktion("cancel"))

        self.root.wait_window(dlg)
        return entscheidung["aktion"]

    def _vorname_in_datensatz_loeschen(self, rec: dict[str, object]) -> dict[str, object]:
        stand_wert = cx_datum_zeit()
        updated = dict(rec)
        updated["Stand"] = stand_wert

        aliases = self.canonical_aliases.get("Vorname", ["Vorname"])
        target_col = aliases[0]
        updated[target_col] = ""
        for al in aliases:
            for key in list(updated.keys()):
                if key.lower() == al.lower():
                    updated[key] = ""

        return self.repo.speichere_adresse(updated, is_new=False)

    def vornamen_korrigieren(self) -> None:
        self.adressen_laden(order_by="Name", where_sql="", params=())

        kandidaten: list[int] = []
        for idx, rec in enumerate(self.records):
            name_val = str(self._get_record_value(rec, "Name") or "")
            vorname_val = str(self._get_record_value(rec, "Vorname") or "")
            if self._vorname_ist_namen_ohne_letztes_wort(name_val, vorname_val):
                kandidaten.append(idx)

        if not kandidaten:
            self._msg_info(
                "VKorr",
                "Es wurden keine Einträge gefunden, bei denen der Vorname dem Namen "
                "ohne das letzte Wort entspricht.",
            )
            return

        geloescht_anzahl = 0
        uebersprungen_anzahl = 0
        abgebrochen = False
        ohne_nachfrage = False
        letzter_idx = self.current_idx
        geprueft_anzahl = 0

        gesamt = len(kandidaten)
        for nr, rec_idx in enumerate(kandidaten, start=1):
            geprueft_anzahl = nr
            rec = self.records[rec_idx]
            name_val = str(self._get_record_value(rec, "Name") or "")
            vorname_val = str(self._get_record_value(rec, "Vorname") or "")

            letzter_idx = rec_idx

            if not ohne_nachfrage:
                self.adresse_anzeigen(rec_idx)
                aktion = self._vkorr_einzel_dialog(
                    name_val=name_val,
                    vorname_val=vorname_val,
                    treffer_nr=nr,
                    gesamt_treffer=gesamt,
                )

                if aktion == "cancel":
                    abgebrochen = True
                    break
                if aktion == "skip":
                    uebersprungen_anzahl += 1
                    continue
                if aktion == "all_delete":
                    ohne_nachfrage = True
            else:
                self.adresse_anzeigen(rec_idx)
                self.root.update_idletasks()

            try:
                saved_rec = self._vorname_in_datensatz_loeschen(rec)
                self.records[rec_idx] = saved_rec
                geloescht_anzahl += 1
                self.adresse_anzeigen(rec_idx)
            except Exception as exc:
                self._msg_error(
                    "Fehler beim Speichern",
                    f"Der Vorname für '{name_val}' konnte nicht gelöscht werden:\n{exc}",
                )
                uebersprungen_anzahl += 1

        if geloescht_anzahl > 0 and not self.ist_offline_aktiv:
            self.aktualisiere_datenstand(mit_ticks=False)

        self.adressen_laden(order_by="Name", where_sql="", params=())
        if self.records:
            ziel_idx = max(0, min(letzter_idx, len(self.records) - 1))
            self.adresse_anzeigen(ziel_idx)
        else:
            self.adresse_anzeigen(-1)

        status_zeile = "Vorgang abgebrochen." if abgebrochen else "Vorgang abgeschlossen."
        self._msg_info(
            "VKorr — Ergebnis",
            f"{status_zeile}\n\n"
            f"Treffer geprüft: {geprueft_anzahl} von {gesamt}\n"
            f"Vornamen gelöscht: {geloescht_anzahl}\n"
            f"Übersprungen: {uebersprungen_anzahl}",
        )

    # -----------------------------------------------------------------------
    # Suche über Dialog & Ergebnisliste
    # -----------------------------------------------------------------------

    def suche_dialog_oeffnen(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Suchebegriffe eingeben")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(True, True)

        dlg_w = min(580, max(430, int(self.root.winfo_width() * 0.65)))
        dlg_h = min(500, max(380, int(self.root.winfo_height() * 0.72)))
        self._positioniere_im_hauptfenster(dlg, dlg_w, dlg_h)

        frame = ttk.Frame(dlg, padding=12)
        frame.pack(fill=tk.BOTH, expand=True)
        frame.columnconfigure(1, weight=1)

        ttk.Label(
            frame,
            text="Bitte geben Sie Suchbegriffe ein und wählen Sie,\n"
                 "ob die Suchbegriffe durch UND oder ODER verknüpft sein sollen (* als Platzhalter):",
            justify=tk.CENTER,
        ).grid(row=0, column=0, columnspan=2, pady=(0, 10))

        search_fields = [
            ("Name", "&Name:", "Name"),
            ("Vorname", "&Vorname:", "Vorname"),
            ("Strasse", "&Straße:", "Strasse"),
            ("PLZ", "&Plz:", "PLZ"),
            ("Ort", "&Ort:", "Ort"),
            ("Cloudlink", "&Cloudlink:", "Cloudlink"),
            ("Telefon-Mobil", "Telefon Mobil:", "HandyGeschäftl"),
            ("Bemerkung", "Bemerkung:", "Bemerkungen1"),
        ]

        entries: dict[str, tuple[str, ttk.Entry]] = {}
        for idx, (_label_id, lbl_text, db_col) in enumerate(search_fields, start=1):
            ttk.Label(frame, text=lbl_text.replace("&", ""), font=self.label_font).grid(
                row=idx, column=0, sticky="e", padx=(0, 8), pady=3
            )
            ent = ttk.Entry(frame, width=32, font=self.entry_font)
            ent.grid(row=idx, column=1, sticky="ew", pady=3, ipady=self.field_ipady)
            entries[_label_id] = (db_col, ent)

        entries["Name"][1].focus_set()

        op_var = tk.StringVar(value="AND")
        op_frame = ttk.Frame(frame)
        op_frame.grid(row=len(search_fields) + 1, column=0, columnspan=2, pady=(8, 8))
        ttk.Radiobutton(op_frame, text="Und", variable=op_var, value="AND").pack(side=tk.LEFT, padx=10)
        ttk.Radiobutton(op_frame, text="Oder", variable=op_var, value="OR").pack(side=tk.LEFT, padx=10)

        def ausfuehren(_event=None):
            criteria: list[tuple[str, str]] = []
            verkn = "OR" if op_var.get() == "OR" else "AND"

            for _lid, (db_col, ent) in entries.items():
                raw_term = ent.get().strip()
                if not raw_term:
                    continue
                like_term = raw_term.replace("*", "%")
                if not like_term.startswith("%"):
                    like_term = f"%{like_term}"
                if not like_term.endswith("%"):
                    like_term = f"{like_term}%"
                like_term = re.sub(r"%+", "%", like_term)
                criteria.append((db_col, like_term))

            dlg.destroy()

            if not criteria:
                self.adressen_laden(order_by="Name", where_sql="", params=())
                self.adresse_anzeigen(0 if self.records else -1)
                return

            self.suche_where = f" {verkn} ".join(f"[{c}] LIKE ?" for c, _ in criteria)
            self._suche_durchfuehren(criteria, verkn)

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=len(search_fields) + 2, column=0, columnspan=2, pady=(4, 0))
        ttk.Button(btn_row, text="Suchen", command=ausfuehren).pack(side=tk.LEFT, padx=6)
        ttk.Button(btn_row, text="Abbrechen", command=dlg.destroy).pack(side=tk.LEFT, padx=6)
        dlg.bind("<Return>", ausfuehren)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _suche_durchfuehren(self, criteria: list[tuple[str, str]], verkn: str) -> None:
        self.adressen_laden(order_by="Name", where_sql="", params=())
        treffer: list[tuple[str, int]] = []

        for idx, rec in enumerate(self.records):
            checks: list[bool] = []
            for db_col, pattern in criteria:
                val = str(self._get_record_value(rec, db_col) or "")
                checks.append(self._matches_like_clause(val, pattern))
            matched = any(checks) if verkn == "OR" else all(checks)
            if matched:
                zeile = (
                    f"{rec.get('Name', '')}, {rec.get('Vorname', '')}, "
                    f"{rec.get('Ort', '')}, {rec.get('Strasse', '')} :{idx}"
                )
                treffer.append((zeile, idx))

        if not treffer:
            self._msg_info(
                "Nichts gefunden",
                f'"{self.suche_where}" wurde nicht gefunden...\n...bitte versuchen Sie es erneut',
            )
            self.suche_dialog_oeffnen()
            return

        res_win = tk.Toplevel(self.root)
        res_win.title(f"SokoIur Suchergebnis... ({len(treffer)} Treffer)")
        res_win.transient(self.root)
        res_win.grab_set()
        res_win.resizable(True, True)

        res_w = max(460, int(self.root.winfo_width() * 0.85))
        res_h = max(320, int(self.root.winfo_height() * 0.80))
        self._positioniere_im_hauptfenster(res_win, res_w, res_h)

        top_frame = ttk.Frame(res_win, padding=8)
        top_frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            top_frame,
            text='Bitte markieren Sie einen Eintrag und drücken Sie dann "Wählen"',
        ).pack(anchor="w", pady=(0, 6))

        listbox = tk.Listbox(top_frame, exportselection=False, font=self.entry_font)
        listbox.pack(fill=tk.BOTH, expand=True)
        for text_item, _ in sorted(treffer, key=lambda x: x[0].lower()):
            listbox.insert(tk.END, text_item)
        listbox.selection_set(0)
        listbox.focus_set()

        def waehlen_treffer(_event=None):
            sel = listbox.curselection()
            if not sel:
                return
            chosen_text = listbox.get(sel[0])
            try:
                idx_val = int(chosen_text.rsplit(":", 1)[1].strip())
            except ValueError:
                idx_val = 0
            res_win.destroy()
            self.adresse_anzeigen(idx_val)
            if "ID" in self.field_vars:
                self.adresse_aktiv = self.field_vars["ID"].get().strip()

        def abbrechen_treffer(_event=None):
            res_win.destroy()
            self.adresse_anzeigen(0 if self.records else -1)

        btn_bar = ttk.Frame(top_frame)
        btn_bar.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(btn_bar, text="Wählen", command=waehlen_treffer).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_bar, text="Abbrechen", command=abbrechen_treffer).pack(side=tk.LEFT, padx=4)

        listbox.bind("<Double-Button-1>", waehlen_treffer)
        listbox.bind("<Return>", waehlen_treffer)
        res_win.bind("<Escape>", abbrechen_treffer)
