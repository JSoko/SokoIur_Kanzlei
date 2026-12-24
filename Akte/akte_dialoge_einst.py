# -*- coding: utf-8 -*-
r""""
Beteiligten-Ansicht, Stammdaten-, Spesen-, Cloud-, E-Mail-Vorlagen-,
DOCX-Textvorlagen-, Einstellungs-, Backup-, Update- und Offline-Postgres-Dialoge.
"""
from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
import tkinter as tk
import urllib.parse
import webbrowser
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk
from typing import Any

from si_core import (
    AdressRepository,
    SiuManager,
    WiedervorlagenRepository,
    get_ini_ci,
    read_ini_safe,
    write_ini_cp1252,
)
from si_core.docx_vorlagen import (
    DocxVorlageMeta,
    baue_variablen_kontext,
    bereinige_vorlagen_dateiname,
    ist_docx_vorlage_gesperrt,
    loese_vorlagen_vorgaben,
    oeffne_docx_und_springe_zu_cursor,
    parse_schlagwoerter,
    pruefe_python_docx_verfuegbar,
)
from si_core.siu_io import (
    ist_systemstatus_online,
    lese_sync_profil_fuer_arbeitsplatz,
    starte_freefilesync_spiegelung,
)
from akte_config import (
    AKTE_SCHRIFT_BEREICHE,
    lade_akte_konfiguration,
    speichere_akte_schriften_in_ini,
    split_aktenzeichen,
)
from akte_pg_umschalter import (
    synchronisiere_beide_postgres_datenbanken,
    wechsle_offline_online_mit_retry,
)
from akte_service import BeteiligterEintrag, _wert_ci


class AkteDialogeEinstMixin:
    """Mixin für Stammdaten-, Beteiligten-, E-Mail-, DOCX-Vorlagen-, Einstellungs- und Sync-Dialoge."""

    def _kopiere_in_zwischenablage(self, text_wert: str, meldung: str = "") -> None:
        val = (text_wert or "").strip()
        if not val:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(val)
        self.root.update()
        self.var_status.set(meldung or f"In Zwischenablage kopiert: {val}")

    def _oeffne_webadresse_im_browser(self, url_raw: str) -> None:
        ziel = (url_raw or "").strip()
        if not ziel:
            return
        if not ziel.lower().startswith(("http://", "https://")):
            ziel = f"https://{ziel}"
        webbrowser.open(ziel)
        self.var_status.set(f"Webadresse geöffnet: {ziel}")

    def _lade_adresse_aus_postgres(self, adresse_id: int, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
        aid = int(adresse_id or 0)
        if aid <= 0:
            return dict(fallback or {})
        status = self._pruefe_verbindung_und_schalte_offline(timeout_sek=2.0)
        if bool(status.get("pg_online")):
            try:
                adr_repo = AdressRepository(self.siu, self.db_cfg)
                rec = adr_repo.lade_nach_id(aid)
                if rec:
                    return rec
            except Exception:
                self._pruefe_verbindung_und_schalte_offline(timeout_sek=2.0)
        return dict(fallback or {})

    def _zeige_beteiligten(self, bet: BeteiligterEintrag | None) -> None:
        if bet is None:
            self._zeige_text("Beteiligter nicht gefunden.")
            return
        adr = self._lade_adresse_aus_postgres(bet.adresse_id, bet.adresse_daten)
        bet.adresse_daten = adr
        if adr:
            n_val = _wert_ci(adr, "Name")
            v_val = _wert_ci(adr, "Vorname")
            bet.anzeige = f"{bet.slot}: {bet.rolle} {n_val}, {v_val} {bet.zeichen} #{bet.adresse_id}".replace("  ", " ").strip()

        self.file_frame.grid_remove()
        if hasattr(self, "fristen_frame"):
            self.fristen_frame.grid_remove()
        if hasattr(self, "aktenkonto_frame"):
            self.aktenkonto_frame.grid_remove()
        self.text_detail.grid()
        self.text_detail.configure(state="normal")
        self.text_detail.delete("1.0", tk.END)

        self.text_detail.tag_configure("kopf", font=self._schrift_fuer_bereich("detail", delta_groesse=1, extra_weight="bold"), spacing3=4)
        self.text_detail.tag_configure("abschnitt", font=self._schrift_fuer_bereich("detail", extra_weight="bold"), spacing1=6, spacing3=2)

        link_counter = 0

        def _insert_klickbarer_bezeichner(bezeichner: str, wert: str, on_click, wert_anklickbar: bool = False) -> None:
            nonlocal link_counter
            val = (wert or "").strip()
            if not val:
                return
            link_counter += 1
            tag_bez = f"bez_{link_counter}"
            self.text_detail.tag_configure(tag_bez, foreground="#1d4ed8", underline=True)
            self.text_detail.tag_bind(tag_bez, "<Button-1>", lambda _e, cb=on_click: cb())
            self.text_detail.tag_bind(tag_bez, "<Enter>", lambda _e: self.text_detail.configure(cursor="hand2"))
            self.text_detail.tag_bind(tag_bez, "<Leave>", lambda _e: self.text_detail.configure(cursor=""))

            self.text_detail.insert(tk.END, bezeichner, (tag_bez,))
            if wert_anklickbar:
                link_counter += 1
                tag_val = f"val_{link_counter}"
                self.text_detail.tag_configure(tag_val, foreground="#1d4ed8", underline=True)
                self.text_detail.tag_bind(tag_val, "<Button-1>", lambda _e, cb=on_click: cb())
                self.text_detail.tag_bind(tag_val, "<Enter>", lambda _e: self.text_detail.configure(cursor="hand2"))
                self.text_detail.tag_bind(tag_val, "<Leave>", lambda _e: self.text_detail.configure(cursor=""))
                self.text_detail.insert(tk.END, val, (tag_val,))
            else:
                self.text_detail.insert(tk.END, val)
            self.text_detail.insert(tk.END, "\n")

        def _get_f(*keys: str) -> str:
            low = {str(k).lower(): v for k, v in adr.items()}
            for k in keys:
                v = low.get(k.lower())
                if v is not None and str(v).strip() != "":
                    return str(v).strip()
            return ""

        kopf_txt = f"{bet.kategorie} #{bet.slot} (Adress-ID: {bet.adresse_id})"
        self.text_detail.insert(tk.END, kopf_txt + "\n", ("kopf",))
        if bet.rolle:
            self.text_detail.insert(tk.END, f"Rolle:          {bet.rolle}\n")
        if bet.zeichen:
            _insert_klickbarer_bezeichner(
                "Fremdes AZ:     ",
                bet.zeichen,
                lambda v=bet.zeichen: self._kopiere_in_zwischenablage(v, f"Fremdes AZ in Zwischenablage: {v}"),
            )
        if bet.fremdes_rubrum:
            _insert_klickbarer_bezeichner(
                "Fremdes Rubrum: ",
                bet.fremdes_rubrum,
                lambda v=bet.fremdes_rubrum: self._kopiere_in_zwischenablage(v, f"Fremdes Rubrum in Zwischenablage: {v}"),
            )

        self.text_detail.insert(tk.END, "\nAnschrift\n", ("abschnitt",))
        anrede_val = _get_f("Anrede")
        titel_val = _get_f("Titel")
        anrede_titel = " ".join(x for x in (anrede_val, titel_val) if x)
        if anrede_titel:
            kopier_anrede = anrede_val or titel_val
            _insert_klickbarer_bezeichner(
                "Anrede/Titel:   ",
                anrede_titel,
                lambda v=kopier_anrede: self._kopiere_in_zwischenablage(v, f"Anrede/Titel in Zwischenablage: {v}"),
            )

        vorname_val = _get_f("Vorname")
        name_val = _get_f("Name")
        name_voll = " ".join(x for x in (vorname_val, name_val) if x)
        if name_voll:
            _insert_klickbarer_bezeichner(
                "Name:           ",
                name_voll,
                lambda v=name_voll: self._kopiere_in_zwischenablage(v, f"Name in Zwischenablage: {v}"),
            )

        strasse_val = _get_f("Strasse", "Straße")
        if strasse_val:
            _insert_klickbarer_bezeichner(
                "Straße:         ",
                strasse_val,
                lambda v=strasse_val: self._kopiere_in_zwischenablage(v, f"Straße in Zwischenablage: {v}"),
            )

        plz_val = _get_f("PLZ")
        ort_val = _get_f("Ort")
        plz_ort = " ".join(x for x in (plz_val, ort_val) if x)
        if plz_ort:
            _insert_klickbarer_bezeichner(
                "PLZ / Ort:      ",
                plz_ort,
                lambda v=plz_ort: self._kopiere_in_zwischenablage(v, f"PLZ / Ort in Zwischenablage: {v}"),
            )

        tel_eintraege = [
            ("Tel. gesch.:    ", ("TelGeschäftl", "Telgeschaeftl", "tel_geschaeftl")),
            ("Handy gesch.:   ", ("HandyGeschäftl", "Handygeschaeftl", "handy_geschaeftl")),
            ("Fax gesch.:     ", ("FaxGeschäftl", "Faxgeschaeftl", "fax_geschaeftl")),
            ("Tel. priv.:     ", ("TelPrivat", "tel_privat")),
            ("Handy priv.:    ", ("HandyPrivat", "handy_privat")),
            ("Fax priv.:      ", ("FaxPrivat", "fax_privat")),
        ]
        mail_eintraege = [
            ("E-Mail gesch.:  ", ("EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl")),
            ("E-Mail priv.:   ", ("EMailPrivat", "Emailprivat", "email_privat")),
            ("E-Mail:         ", ("EMail", "Email", "email")),
        ]
        web_eintraege = [
            ("WWW:            ", ("Homepage", "homepage", "WWW", "www")),
            ("WWW priv.:      ", ("HomepagePrivat", "homepage_privat")),
        ]

        hat_komm = any(_get_f(*ks) for _, ks in (tel_eintraege + mail_eintraege + web_eintraege))
        if hat_komm:
            self.text_detail.insert(tk.END, "\nTelefon, E-Mail & WEB\n", ("abschnitt",))
            for lbl, keys in tel_eintraege:
                tel_val = _get_f(*keys)
                if tel_val:
                    _insert_klickbarer_bezeichner(lbl, tel_val, lambda nr=tel_val: self._waehle_nummer_ueber_zentrale(nr), wert_anklickbar=False)
            for lbl, keys in mail_eintraege:
                mail_val = _get_f(*keys)
                if mail_val:
                    _insert_klickbarer_bezeichner(
                        lbl,
                        mail_val,
                        lambda m=mail_val, b=bet: self.dialog_email_vorlagen_editor(
                            vorauswahl_titel="Standardanschreiben",
                            empfaenger_email=m,
                            adresse_daten=b.adresse_daten,
                        ),
                        wert_anklickbar=False,
                    )
            for lbl, keys in web_eintraege:
                web_val = _get_f(*keys)
                if web_val:
                    _insert_klickbarer_bezeichner(lbl, web_val, lambda u=web_val: self._oeffne_webadresse_im_browser(u), wert_anklickbar=False)

        bank_eintraege = [
            ("Kto:            ", ("Kto", "kto", "IBAN", "iban")),
            ("BLZ:            ", ("BLZ", "blz", "BIC", "bic")),
            ("Bank:           ", ("Bank", "bank")),
        ]
        if any(_get_f(*ks) for _, ks in bank_eintraege):
            self.text_detail.insert(tk.END, "\nBankdaten\n", ("abschnitt",))
            for lbl, keys in bank_eintraege:
                b_val = _get_f(*keys)
                if b_val:
                    _insert_klickbarer_bezeichner(lbl, b_val, lambda v=b_val, l=lbl.strip(): self._kopiere_in_zwischenablage(v, f"{l} in Zwischenablage: {v}"))

        sonstige_eintraege = [
            ("Nat.:           ", ("Nationalität", "nationalitaet", "Nat.", "nat")),
            ("Famstand:       ", ("Familienstand", "familienstand", "Famstand", "famstand")),
            ("Beruf:          ", ("Beruf", "beruf")),
            ("Funktion:       ", ("Funktion", "funktion")),
            ("Geb.datum:      ", ("Geburtsdatum", "geburtsdatum")),
            ("Geb.name:       ", ("Geburtsname", "geburtsname")),
            ("Geb.ort:        ", ("Geburtsort", "geburtsort")),
            ("Bemerkung1:     ", ("Bemerkung1", "Bemerkungen1", "bemerkung1", "bemerkungen1")),
            ("Bemerkung2:     ", ("Bemerkung2", "Bemerkungen2", "bemerkung2", "bemerkungen2")),
            ("Cloudlink:      ", ("Cloudlink", "Cloudling", "cloudlink")),
            ("CloudPW:        ", ("Cloudpw", "Cloudpasswort", "cloudpw")),
        ]
        if any(_get_f(*ks) for _, ks in sonstige_eintraege):
            self.text_detail.insert(tk.END, "\nSonstige\n", ("abschnitt",))
            for lbl, keys in sonstige_eintraege:
                s_val = _get_f(*keys)
                if s_val:
                    _insert_klickbarer_bezeichner(lbl, s_val, lambda v=s_val, l=lbl.rstrip(": "): self._kopiere_in_zwischenablage(v, f"{l} in Zwischenablage: {v}"))

        name_kompakt = " ".join(x for x in (vorname_val, name_val) if x).strip()
        plz_ort_kompakt = " ".join(x for x in (plz_val, ort_val) if x).strip()
        gesamt_zeile = ", ".join(x for x in (name_kompakt, strasse_val, plz_ort_kompakt) if x).strip()
        if gesamt_zeile:
            self.text_detail.insert(tk.END, "\n")
            link_counter += 1
            tag_ges = f"ges_{link_counter}"
            self.text_detail.tag_configure(tag_ges, foreground="#1d4ed8", underline=True, font=self._schrift_fuer_bereich("detail", extra_weight="bold"))
            self.text_detail.tag_bind(tag_ges, "<Button-1>", lambda _e, v=gesamt_zeile: self._kopiere_in_zwischenablage(v, f"Adresse in Zwischenablage kopiert: {v}"))
            self.text_detail.tag_bind(tag_ges, "<Enter>", lambda _e: self.text_detail.configure(cursor="hand2"))
            self.text_detail.tag_bind(tag_ges, "<Leave>", lambda _e: self.text_detail.configure(cursor=""))
            self.text_detail.insert(tk.END, gesamt_zeile, (tag_ges,))
            self.text_detail.insert(tk.END, "\n")

        weitere_akten = self._ermittle_weitere_akten_fuer_adresse(bet.adresse_id)
        if weitere_akten:
            aktive_akten = [ak for ak in weitere_akten if not bool(ak.get("ist_abgelegt"))]
            abgelegte_akten = [ak for ak in weitere_akten if bool(ak.get("ist_abgelegt"))]
            self.text_detail.insert(tk.END, "\nandere Akten\n", ("abschnitt",))
            if aktive_akten:
                for idx_ak, ak_item in enumerate(aktive_akten):
                    if idx_ak > 0:
                        self.text_detail.insert(tk.END, ", ")
                    az_str = str(ak_item["az"])
                    link_counter += 1
                    tag_ak = f"ak_aktiv_{link_counter}"
                    self.text_detail.tag_configure(tag_ak, foreground="#15803d", underline=True, font=self._schrift_fuer_bereich("detail", extra_weight="bold"))
                    self.text_detail.tag_bind(tag_ak, "<Button-1>", lambda _e, target_az=az_str: self._starte_akte_in_neuem_fenster(target_az))
                    self.text_detail.tag_bind(tag_ak, "<Enter>", lambda _e: self.text_detail.configure(cursor="hand2"))
                    self.text_detail.tag_bind(tag_ak, "<Leave>", lambda _e: self.text_detail.configure(cursor=""))
                    self.text_detail.insert(tk.END, az_str, (tag_ak,))
                self.text_detail.insert(tk.END, "\n")
            if abgelegte_akten:
                self.text_detail.insert(tk.END, "abgelegt: ")
                for idx_ak, ak_item in enumerate(abgelegte_akten):
                    if idx_ak > 0:
                        self.text_detail.insert(tk.END, ", ")
                    az_str = str(ak_item["az"])
                    link_counter += 1
                    tag_ak = f"ak_abl_{link_counter}"
                    self.text_detail.tag_configure(tag_ak, foreground="#64748b", underline=True, font=self._schrift_fuer_bereich("detail"))
                    self.text_detail.tag_bind(tag_ak, "<Button-1>", lambda _e, target_az=az_str: self._starte_akte_in_neuem_fenster(target_az))
                    self.text_detail.tag_bind(tag_ak, "<Enter>", lambda _e: self.text_detail.configure(cursor="hand2"))
                    self.text_detail.tag_bind(tag_ak, "<Leave>", lambda _e: self.text_detail.configure(cursor=""))
                    self.text_detail.insert(tk.END, az_str, (tag_ak,))
                self.text_detail.insert(tk.END, "\n")

        self.text_detail.configure(state="disabled")

    def _ermittle_weitere_akten_fuer_adresse(self, adresse_id: int) -> list[dict[str, Any]]:
        from si_core.akten_repo import ermittle_akten_fuer_adresse
        akt_az = (self.aktuelle_akte.az if self.aktuelle_akte else "").strip()
        return ermittle_akten_fuer_adresse(
            adresse_id,
            akten_repo=getattr(self.service, "akten_repo", None),
            pg_erlaubt=ist_systemstatus_online(self.siu),
            exclude_az=akt_az,
        )

    def _url_in_cloud_oder_browser_oeffnen(self, url: str, nutze_webview: bool = False) -> None:
        ziel = (url or "").strip()
        if not ziel:
            return
        if nutze_webview and platform.system() == "Windows":
            wv_exe = self.cfg.pfad_prog / "SokoIur_WebView.exe"
            if wv_exe.exists():
                subprocess.Popen([str(wv_exe), ziel])
                self.var_status.set(f"Cloud in SokoIur_WebView geöffnet: {ziel}")
                return
        webbrowser.open(ziel)
        self.var_status.set(f"Cloud im Browser geöffnet: {ziel}")

    def _hat_cloud_zugang_komplett(self, az: str) -> bool:
        az_clean = (az or "").strip()
        if not az_clean:
            return False
        jahr, nr = split_aktenzeichen(az_clean)
        url_val = ""
        pw_val = ""
        if self.aktuelle_akte is not None and self.aktuelle_akte.az.strip().lower() == az_clean.lower():
            try:
                daten = self.service.cloud_zugang_laden(self.aktuelle_akte)
                url_val = str(getattr(daten, "mandant_url", "") or "").strip()
                pw_val = str(getattr(daten, "mandant_passwort", "") or "").strip()
            except Exception:
                pass
        if not (url_val and pw_val):
            kandidaten = [
                self.cfg.effektives_netz_verzeichnis / "Akten" / "Daten" / jahr / nr / "cloud.siu",
                self.cfg.effektives_netz_verzeichnis / "Daten" / jahr / nr / "cloud.siu",
                self.cfg.effektives_netz_verzeichnis / "Akten" / "Cloud" / jahr / nr / "cloud.siu",
            ]
            for cloud_siu in kandidaten:
                if cloud_siu.exists() and cloud_siu.is_file():
                    cp = read_ini_safe(cloud_siu)
                    for sec in cp.sections():
                        u_cand = (get_ini_ci(cp, sec, "URL", "") or get_ini_ci(cp, sec, "Url", "") or get_ini_ci(cp, sec, "MandantUrl", "") or get_ini_ci(cp, sec, "Mandant_URL", "")).strip()
                        p_cand = (get_ini_ci(cp, sec, "Passwort", "") or get_ini_ci(cp, sec, "PW", "") or get_ini_ci(cp, sec, "PasswortKlartext", "") or get_ini_ci(cp, sec, "MandantPasswort", "") or get_ini_ci(cp, sec, "MandantPW", "")).strip()
                        if u_cand and not url_val:
                            url_val = u_cand
                        if p_cand and not pw_val:
                            pw_val = p_cand
                    if url_val and pw_val:
                        break
        return bool(url_val and pw_val)

    def dialog_cloud_zugang(self) -> None:
        if self.aktuelle_akte is None:
            messagebox.showinfo("Keine Akte geöffnet", "Bitte öffnen Sie zuerst eine Akte, um die Cloud oder Zugangsdaten aufzurufen.", parent=self.root)
            return
        akte = self.aktuelle_akte
        daten = self.service.cloud_zugang_laden(akte)
        dlg = tk.Toplevel(self.root)
        dlg.title(f"SokoIur Akte: Clouddaten – {akte.az}")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, 580, 360)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        ttk.Label(frm, text=f"Cloud Akte {akte.az} – {akte.rubrum}", font=self._schrift_fuer_bereich("kopf", extra_weight="bold")).grid(row=0, column=0, sticky="w", pady=(0, 8))
        lf_nutzer = ttk.LabelFrame(frm, text="1. Cloud als Nutzer aufrufen (Kanzlei)", padding=10)
        lf_nutzer.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        lf_nutzer.columnconfigure((0, 1, 2), weight=1)
        ttk.Label(lf_nutzer, text=f"Basis-Cloud: {daten.basis_url}").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        ttk.Button(lf_nutzer, text="Aktenordner (Nutzer)", command=lambda: self._url_in_cloud_oder_browser_oeffnen(daten.nutzer_akte_url)).grid(row=1, column=0, sticky="ew", padx=(0, 4))
        ttk.Button(lf_nutzer, text="Jahresordner (Nutzer)", command=lambda: self._url_in_cloud_oder_browser_oeffnen(daten.nutzer_jahr_url)).grid(row=1, column=1, sticky="ew", padx=4)
        ttk.Button(lf_nutzer, text="Cloud-Startseite", command=lambda: self._url_in_cloud_oder_browser_oeffnen(daten.basis_url)).grid(row=1, column=2, sticky="ew", padx=(4, 0))
        lf_mandant = ttk.LabelFrame(frm, text="2. Cloudzugang für den Mandanten (Freigabe)", padding=10)
        lf_mandant.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        lf_mandant.columnconfigure(1, weight=1)
        v_url = tk.StringVar(value=daten.mandant_url)
        v_pw = tk.StringVar(value=daten.mandant_passwort)
        ttk.Label(lf_mandant, text="Mandanten-URL:").grid(row=0, column=0, sticky="e", padx=(0, 6), pady=4)
        ttk.Entry(lf_mandant, textvariable=v_url, state="readonly").grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Label(lf_mandant, text="Passwort:").grid(row=1, column=0, sticky="e", padx=(0, 6), pady=4)
        ttk.Entry(lf_mandant, textvariable=v_pw, state="readonly").grid(row=1, column=1, sticky="ew", pady=4)

        def _speichern_ui(neue_url: str, neues_pw: str) -> None:
            try:
                siu_p = self.service.cloud_zugang_speichern(akte, neue_url, neues_pw)
                v_url.set(neue_url.strip())
                v_pw.set(neues_pw.strip())
                self.var_status.set(f"Clouddaten gespeichert in: {siu_p}")
                if self.aktueller_knoten == "Cloud":
                    self._ansicht_aktualisieren()
            except Exception as exc:
                messagebox.showerror("Fehler beim Speichern", str(exc), parent=dlg)

        def url_aendern() -> None:
            neu = self._frage_text("Cloud-URL (Mandant)", "URL für den Mandanten-Cloudzugriff eingeben bzw. ändern:", initial=v_url.get(), width=520, height=165)
            if neu is None:
                return
            if not neu.strip() and v_url.get() and not messagebox.askyesno("URL löschen?", "Wollen Sie die Cloud-URL wirklich löschen?", parent=dlg):
                return
            _speichern_ui(neu, v_pw.get())

        def pw_aendern() -> None:
            neu = self._frage_text("Cloud-Passwort (Mandant)", "Passwort für den Mandanten-Cloudzugriff eingeben bzw. ändern:", initial=v_pw.get(), width=480, height=165)
            if neu is None:
                return
            if not neu.strip() and v_pw.get() and not messagebox.askyesno("Passwort löschen?", "Wollen Sie das Cloud-Passwort wirklich löschen?", parent=dlg):
                return
            _speichern_ui(v_url.get(), neu)

        def pw_kopieren() -> None:
            self.root.clipboard_clear()
            self.root.clipboard_append(v_pw.get())
            self.root.update()
            self.var_status.set("Cloud-Passwort in die Zwischenablage kopiert.")

        def mandant_oeffnen() -> None:
            ziel = v_url.get().strip()
            if not ziel:
                messagebox.showinfo("Keine Mandanten-URL", "Für diese Akte ist noch keine Mandanten-Cloud-URL hinterlegt.", parent=dlg)
                return
            if v_pw.get():
                pw_kopieren()
            self._url_in_cloud_oder_browser_oeffnen(ziel, nutze_webview=True)

        if not akte.ist_abgelegt:
            ttk.Button(lf_mandant, text="URL ändern…", command=url_aendern).grid(row=0, column=2, padx=(6, 0), pady=4)
            ttk.Button(lf_mandant, text="PW ändern…", command=pw_aendern).grid(row=1, column=2, padx=(6, 0), pady=4)

        m_btns = ttk.Frame(lf_mandant)
        m_btns.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        ttk.Button(m_btns, text="Passwort kopieren", command=pw_kopieren).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(m_btns, text="Mandantenzugang öffnen (inkl. PW-Kopie)", command=mandant_oeffnen).pack(side=tk.LEFT, padx=4)
        foot = ttk.Frame(frm)
        foot.grid(row=3, column=0, sticky="ew")
        ttk.Button(foot, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_rubrum_aendern(self) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        neu = self._frage_text("Rubrum ändern", "Neues Rubrum:", initial=self.aktuelle_akte.rubrum)
        if neu and neu.strip():
            self.service.aktendaten_aktualisieren(self.aktuelle_akte.az, {"rubrum": neu.strip()})
            self.akte_laden_und_anzeigen(self.aktuelle_akte.az)

    def dialog_bemerkung_aendern(self) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        b1 = self._frage_text("Bemerkung 1 ändern", "Bemerkung 1:", initial=self.aktuelle_akte.bemerkung1)
        if b1 is None:
            return
        b2 = self._frage_text("Bemerkung 2 ändern", "Bemerkung 2:", initial=self.aktuelle_akte.bemerkung2)
        if b2 is None:
            return
        self.service.aktendaten_aktualisieren(self.aktuelle_akte.az, {"bemerkung1": b1.strip(), "bemerkung2": b2.strip()})
        self.akte_laden_und_anzeigen(self.aktuelle_akte.az)

    def dialog_sachbearbeiter_aendern(self) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        liste = self.service.liste_sachbearbeiter()
        if not liste:
            return
        dlg = tk.Toplevel(self.root)
        dlg.title("Sachbearbeiter ändern")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, 380, 150)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        v_sb = tk.StringVar(value=self.aktuelle_akte.sachbearbeiter if self.aktuelle_akte.sachbearbeiter in liste else liste[0])
        ttk.Label(frm, text="Sachbearbeiter auswählen:").pack(anchor="w", pady=(0, 6))
        ttk.Combobox(frm, textvariable=v_sb, values=liste, state="readonly").pack(fill=tk.X, pady=(0, 10))

        def ok(_e=None):
            self.service.aktendaten_aktualisieren(self.aktuelle_akte.az, {"sachbearbeiter": v_sb.get()})
            dlg.destroy()
            self.akte_laden_und_anzeigen(self.aktuelle_akte.az)

        ttk.Button(frm, text="OK", command=ok).pack(side=tk.LEFT)
        ttk.Button(frm, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Return>", ok)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_referat_aendern(self) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        liste = self.service.liste_referate()
        if not liste:
            return
        dlg = tk.Toplevel(self.root)
        dlg.title("Referat ändern")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, 380, 150)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        v_ref = tk.StringVar(value=self.aktuelle_akte.referat if self.aktuelle_akte.referat in liste else liste[0])
        ttk.Label(frm, text="Referat auswählen:").pack(anchor="w", pady=(0, 6))
        ttk.Combobox(frm, textvariable=v_ref, values=liste, state="readonly").pack(fill=tk.X, pady=(0, 10))

        def ok(_e=None):
            self.service.aktendaten_aktualisieren(self.aktuelle_akte.az, {"referat": v_ref.get()})
            dlg.destroy()
            self.akte_laden_und_anzeigen(self.aktuelle_akte.az)

        ttk.Button(frm, text="OK", command=ok).pack(side=tk.LEFT)
        ttk.Button(frm, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Return>", ok)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_anlagedatum_aendern(self) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        eingabe = self._frage_text("Anlagedatum ändern", "Neues Anlagedatum (TT.MM.JJJJ):", initial=self.aktuelle_akte.anlage_dat or datetime.now().strftime("%d.%m.%Y"))
        if not eingabe:
            return
        try:
            dt = datetime.strptime(eingabe.strip(), "%d.%m.%Y")
            self.service.aktendaten_aktualisieren(self.aktuelle_akte.az, {"anlagedat": dt})
            self.akte_laden_und_anzeigen(self.aktuelle_akte.az)
        except ValueError:
            messagebox.showwarning("Ungültiges Datum", "Bitte Datum im Format TT.MM.JJJJ eingeben.", parent=self.root)

    def dialog_form_aendern(self) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        ist_e = self.aktuelle_akte.form.lower() == "e"
        ziel_text = "Papierakte" if ist_e else "E-Akte ('e')"
        if messagebox.askyesno("Aktenform ändern", f"Soll die Akte {self.aktuelle_akte.az} auf {ziel_text} umgestellt werden?", parent=self.root):
            self.service.aktendaten_aktualisieren(self.aktuelle_akte.az, {}, form="" if ist_e else "e")
            self.akte_laden_und_anzeigen(self.aktuelle_akte.az)

    def dialog_verjaehrung_aendern(self) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        dlg = tk.Toplevel(self.root)
        dlg.title(f"Verjährung ändern – Akte {self.aktuelle_akte.az}")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, 460, 225)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)
        v_dat = tk.StringVar(value=self.aktuelle_akte.verjaehrt or f"31.12.{str(datetime.now().year + 3)[-2:]}")
        v_3112 = tk.BooleanVar(value=True)
        v_wv = tk.BooleanVar(value=True)
        ttk.Label(frm, text="Datum oder Jahr (z. B. 311228, 31.12.28, 31,12,28 oder 2028):").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        ent = ttk.Entry(frm, textvariable=v_dat, width=20)
        ent.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ent.focus_set()
        ent.select_range(0, tk.END)
        ttk.Checkbutton(frm, text="Auf 31.12. des Jahres normieren", variable=v_3112).grid(row=2, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(frm, text="Notfrist-Wiedervorlage 'Verjährung' anlegen", variable=v_wv).grid(row=3, column=0, columnspan=2, sticky="w", pady=(2, 10))

        def speichern(_event=None):
            try:
                gesetzt = self.service.verjaehrung_aendern(
                    az=self.aktuelle_akte.az,
                    neues_datum_str=v_dat.get(),
                    als_jahresende_3112=v_3112.get(),
                    wv_anlegen=v_wv.get(),
                )
                dlg.destroy()
                self.akte_laden_und_anzeigen(self.aktuelle_akte.az)
                self.var_status.set(f"Verjährung auf {gesetzt} geändert.")
            except Exception as exc:
                messagebox.showerror("Fehler bei Verjährung", str(exc), parent=dlg)

        btns = ttk.Frame(frm)
        btns.grid(row=4, column=0, columnspan=2, sticky="ew")
        ttk.Button(btns, text="Speichern", command=speichern).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Return>", speichern)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_ablegen_oder_reaktivieren(self) -> None:
        if self.aktuelle_akte is None:
            return
        a = self.aktuelle_akte
        if a.ist_abgelegt:
            if not messagebox.askyesno("Akte reaktivieren", f"Die Akte {a.az} wurde am {a.ablage_dat} als Ablage-Nr. {a.ablage_nummer} abgelegt.\n\nMöchten Sie die Akte reaktivieren?", parent=self.root):
                return
            als_eakte = messagebox.askyesno("Akte-Form wählen", "Soll die reaktivierte Akte als E-Akte ('e') geführt werden?\n('Ja' = E-Akte, 'Nein' = Papierakte)", parent=self.root)
            try:
                self.service.akte_reaktivieren(a.az, bisherige_ablagenr=a.ablage_nummer, als_e_akte=als_eakte)
                self.akte_laden_und_anzeigen(a.az)
                self.var_status.set(f"Akte {a.az} wurde reaktiviert.")
            except Exception as exc:
                messagebox.showerror("Fehler beim Reaktivieren", str(exc), parent=self.root)
            return
        if not messagebox.askyesno("Akte ablegen", f"Möchten Sie die Akte {a.az} – {a.rubrum} wirklich ablegen?", parent=self.root):
            return
        try:
            abl_nr = self.service.akte_ablegen(a.az, rubrum=a.rubrum)
            self.akte_laden_und_anzeigen(a.az)
            self.var_status.set(f"Akte {a.az} unter Ablage-Nr. {abl_nr} abgelegt.")
        except Exception as exc:
            messagebox.showerror("Fehler beim Ablegen", str(exc), parent=self.root)

    def dialog_neue_akte(self) -> None:
        vorschlag = self.service.vorschlag_neue_akte()
        dlg = tk.Toplevel(self.root)
        dlg.title("Neue Akte anlegen")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, 520, 368)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)
        v_vz = tk.StringVar(value=str(vorschlag["vorzeichen"]))
        v_nr = tk.StringVar(value=str(vorschlag["nummer"]))
        v_rub = tk.StringVar(value="")
        v_sb = tk.StringVar(value=vorschlag["sachbearbeiter"][0] if vorschlag["sachbearbeiter"] else "")
        v_ref = tk.StringVar(value=vorschlag["referate"][0] if vorschlag["referate"] else "")
        v_verj = tk.StringVar(value=str(vorschlag["verjaehrt"]))
        v_eakte = tk.BooleanVar(value=False)
        v_ausser_reihe = tk.BooleanVar(value=False)
        ttk.Label(frm, text=f"Letzte Anlage: {vorschlag['letzte_anlage']}").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        ttk.Label(frm, text="Vorzeichen (Jahr):").grid(row=1, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=v_vz, width=10).grid(row=1, column=1, sticky="w", pady=3)
        ttk.Label(frm, text="Aktennummer:").grid(row=2, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=v_nr, width=15).grid(row=2, column=1, sticky="w", pady=3)
        ttk.Label(frm, text="Rubrum:").grid(row=3, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=v_rub, width=42).grid(row=3, column=1, sticky="ew", pady=3)
        ttk.Label(frm, text="Sachbearbeiter:").grid(row=4, column=0, sticky="e", padx=6, pady=3)
        ttk.Combobox(frm, textvariable=v_sb, values=vorschlag["sachbearbeiter"], state="readonly").grid(row=4, column=1, sticky="ew", pady=3)
        ttk.Label(frm, text="Referat:").grid(row=5, column=0, sticky="e", padx=6, pady=3)
        ttk.Combobox(frm, textvariable=v_ref, values=vorschlag["referate"], state="readonly").grid(row=5, column=1, sticky="ew", pady=3)
        ttk.Label(frm, text="Verjährung:").grid(row=6, column=0, sticky="e", padx=6, pady=3)
        ttk.Entry(frm, textvariable=v_verj, width=15).grid(row=6, column=1, sticky="w", pady=3)
        ttk.Checkbutton(frm, text="Als E-Akte anlegen", variable=v_eakte).grid(row=7, column=1, sticky="w", pady=4)
        ttk.Checkbutton(frm, text="Außerhalb der Reihe anlegen (Nummer nicht hochzählen)", variable=v_ausser_reihe).grid(row=8, column=1, sticky="w", pady=2)

        def speichern(_e=None):
            try:
                neu_az = self.service.neue_akte_anlegen(
                    vorzeichen=v_vz.get(),
                    nummer=int(v_nr.get()),
                    rubrum=v_rub.get(),
                    sachbearbeiter=v_sb.get(),
                    referat=v_ref.get(),
                    verjaehrt=v_verj.get(),
                    ist_e_akte=v_eakte.get(),
                    ausser_der_reihe=v_ausser_reihe.get(),
                )
                dlg.destroy()
                self.akte_laden_und_anzeigen(neu_az)
            except Exception as exc:
                messagebox.showerror("Fehler bei Aktenanlage", str(exc), parent=dlg)

        ttk.Button(frm, text="Akte anlegen", command=speichern).grid(row=9, column=1, sticky="e", pady=(10, 0))
        dlg.bind("<Return>", speichern)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _adresse_auswaehlen_ueber_dialog(self, vorauswahl_id: int) -> int | None:
        wahl_file = self.cfg.pfad_lokal / "Adresswahl.siu"
        try:
            wahl_file.parent.mkdir(parents=True, exist_ok=True)
            wahl_file.write_text("0", encoding="cp1252")
        except OSError:
            pass
        args_cli = [str(vorauswahl_id)] if int(vorauswahl_id or 0) > 0 else ["suche"]
        kandidaten_exe: list[Path] = []
        if getattr(sys, "frozen", False):
            kandidaten_exe.append(Path(sys.executable).resolve().parent / "Adresse.exe")
        here = Path(__file__).resolve().parent
        kandidaten_exe.extend([here / "Adresse.exe", self.cfg.pfad_prog / "Adresse.exe", self.cfg.effektives_netz_verzeichnis / "Adresse.exe"])
        gestartet = False
        for exe_p in kandidaten_exe:
            if exe_p.exists() and platform.system() == "Windows":
                subprocess.run([str(exe_p), *args_cli], cwd=str(exe_p.parent), check=False)
                gestartet = True
                break
        if not gestartet:
            py_p = here / "Adresse.py"
            if py_p.exists():
                subprocess.run([sys.executable, str(py_p), *args_cli], cwd=str(py_p.parent), check=False)
                gestartet = True
        adr_id = 0
        if wahl_file.exists():
            raw = wahl_file.read_text(encoding="cp1252", errors="ignore").strip()
            if raw.lstrip("-").isdigit():
                adr_id = int(raw)
        if adr_id <= 0:
            if not gestartet:
                eingabe_id = self._frage_zahl("Adress-ID", "Adress-ID eingeben (0 / Abbrechen = keine Änderung):", min_val=1)
                if not eingabe_id:
                    return None
                adr_id = int(eingabe_id)
            else:
                return None
        return adr_id

    def _rolle_und_zeichen_abfragen(
        self,
        rolle_init: str,
        zeichen_init: str,
        fremdes_rubrum_init: str = "",
    ) -> tuple[str, str, str] | None:
        if hasattr(self, "_baum_hover_schliessen"):
            try:
                self._baum_hover_schliessen()
            except Exception:
                pass
        if hasattr(self, "_datei_hover_schliessen"):
            try:
                self._datei_hover_schliessen()
            except Exception:
                pass

        dlg = tk.Toplevel(self.root)
        dlg.title("Rolle und Aktenzeichen der Adresse")
        dlg.transient(self.root)
        dlg.resizable(False, False)
        dlg.withdraw()

        res: dict[str, tuple[str, str, str] | None] = {"val": None}
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        v_rolle = tk.StringVar(value=str(rolle_init or ""))
        v_zeichen = tk.StringVar(value=str(zeichen_init or ""))
        v_fremdes_rubrum = tk.StringVar(value=str(fremdes_rubrum_init or ""))

        ttk.Label(frm, text="Rolle (z. B. Versicherung, 1. Instanz):").grid(row=0, column=0, sticky="e", padx=6, pady=6)
        ent_r = ttk.Entry(frm, textvariable=v_rolle)
        ent_r.grid(row=0, column=1, sticky="ew", pady=6)

        ttk.Label(frm, text="Fremdes Aktenzeichen:").grid(row=1, column=0, sticky="e", padx=6, pady=6)
        ent_z = ttk.Entry(frm, textvariable=v_zeichen)
        ent_z.grid(row=1, column=1, sticky="ew", pady=6)

        ttk.Label(frm, text="Fremdes Rubrum:").grid(row=2, column=0, sticky="e", padx=6, pady=6)
        ent_fr = ttk.Entry(frm, textvariable=v_fremdes_rubrum)
        ent_fr.grid(row=2, column=1, sticky="ew", pady=6)
        self._tooltip_hinzufuegen(
            ent_fr,
            "Hier bitte das Rubrum der Sache eingeben, z.B. In dem Rechtsstreit Müller gegen Schulz, oder In der Strafsache gegen Schneegestöber",
        )

        def ok(_e=None):
            res["val"] = (v_rolle.get(), v_zeichen.get(), v_fremdes_rubrum.get())
            if dlg.winfo_exists():
                dlg.destroy()

        def cancel(_e=None):
            res["val"] = None
            if dlg.winfo_exists():
                dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="OK", command=ok).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=cancel).pack(side=tk.RIGHT)

        dlg.bind("<Return>", ok)
        dlg.bind("<Escape>", cancel)
        dlg.protocol("WM_DELETE_WINDOW", cancel)

        dlg.update_idletasks()
        req_w = max(520, int(dlg.winfo_reqwidth()))
        req_h = max(230, int(dlg.winfo_reqheight()))
        self._positioniere_im_hauptfenster(dlg, req_w, req_h)
        dlg.deiconify()
        try:
            dlg.grab_set()
        except tk.TclError:
            pass
        dlg.lift()
        try:
            dlg.focus_force()
            ent_r.focus_set()
        except tk.TclError:
            pass
        self.root.wait_window(dlg)
        return res["val"]

    def dialog_beteiligten_hinzufuegen(self, kategorie: str) -> None:
        if self.aktuelle_akte is None:
            return
        belegte_slots = {b.slot for b in self.aktuelle_akte.beteiligte.get(kategorie, [])}
        freier_slot = next((s for s in range(1, 10) if s not in belegte_slots), None)
        if freier_slot is None:
            messagebox.showwarning("Maximum erreicht", f"Pro Kategorie '{kategorie}' sind maximal 9 Einträge möglich.", parent=self.root)
            return
        adr_id = self._adresse_auswaehlen_ueber_dialog(0)
        if adr_id is None or adr_id <= 0:
            return
        rz = self._rolle_und_zeichen_abfragen("", "", "")
        rolle, zeichen, fremdes_rubrum = rz if rz is not None else ("", "", "")
        self.service.beteiligten_speichern(self.aktuelle_akte.az, kategorie, freier_slot, adr_id, rolle, zeichen, fremdes_rubrum)
        az_aktuell = self.aktuelle_akte.az
        self.akte_laden_und_anzeigen(az_aktuell)
        ziel_iid = f"BET_{kategorie}_{freier_slot}"
        if self.tree_akte.exists(ziel_iid):
            self.tree_akte.selection_set(ziel_iid)
            self.tree_akte.focus(ziel_iid)
            self.tree_akte.see(ziel_iid)
            self.aktueller_knoten = ziel_iid
            self._ansicht_aktualisieren()

    def dialog_beteiligten_aendern(self, beteiligter: BeteiligterEintrag) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        adr_id = self._adresse_auswaehlen_ueber_dialog(beteiligter.adresse_id)
        if adr_id is None or adr_id <= 0:
            return
        rz = self._rolle_und_zeichen_abfragen(beteiligter.rolle, beteiligter.zeichen, beteiligter.fremdes_rubrum)
        rolle, zeichen, fremdes_rubrum = rz if rz is not None else (beteiligter.rolle, beteiligter.zeichen, beteiligter.fremdes_rubrum)
        self.service.beteiligten_speichern(self.aktuelle_akte.az, beteiligter.kategorie, beteiligter.slot, adr_id, rolle, zeichen, fremdes_rubrum)
        az_aktuell = self.aktuelle_akte.az
        self.akte_laden_und_anzeigen(az_aktuell)
        ziel_iid = f"BET_{beteiligter.kategorie}_{beteiligter.slot}"
        if self.tree_akte.exists(ziel_iid):
            self.tree_akte.selection_set(ziel_iid)
            self.tree_akte.focus(ziel_iid)
            self.tree_akte.see(ziel_iid)
            self.aktueller_knoten = ziel_iid
            self._ansicht_aktualisieren()

    def dialog_beteiligten_rolle_az(self, beteiligter: BeteiligterEintrag) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        rz = self._rolle_und_zeichen_abfragen(beteiligter.rolle, beteiligter.zeichen, beteiligter.fremdes_rubrum)
        if rz is None:
            return
        self.service.beteiligten_speichern(self.aktuelle_akte.az, beteiligter.kategorie, beteiligter.slot, beteiligter.adresse_id, rz[0], rz[1], rz[2])
        az_aktuell = self.aktuelle_akte.az
        self.akte_laden_und_anzeigen(az_aktuell)
        ziel_iid = f"BET_{beteiligter.kategorie}_{beteiligter.slot}"
        if self.tree_akte.exists(ziel_iid):
            self.tree_akte.selection_set(ziel_iid)
            self.tree_akte.focus(ziel_iid)
            self.tree_akte.see(ziel_iid)
            self.aktueller_knoten = ziel_iid
            self._ansicht_aktualisieren()

    def dialog_beteiligten_entfernen(self, beteiligter: BeteiligterEintrag) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        if not messagebox.askyesno("Beteiligten entfernen", f"Möchten Sie '{beteiligter.anzeige}' wirklich aus dieser Akte entfernen?\n(Im Adressverzeichnis bleibt die Adresse erhalten.)", parent=self.root):
            return
        self.service.beteiligten_speichern(self.aktuelle_akte.az, beteiligter.kategorie, beteiligter.slot, 0, "", "", "")
        self.akte_laden_und_anzeigen(self.aktuelle_akte.az)

    def dialog_schreiben_erstellen(self, beteiligter: BeteiligterEintrag | None) -> None:
        if self.aktuelle_akte is None:
            return
        vorlagen_dir = self.cfg.effektives_netz_verzeichnis / "Vorlagen" / "txt"
        vorlage = filedialog.askopenfilename(title="RTF-Vorlage auswählen", initialdir=str(vorlagen_dir) if vorlagen_dir.exists() else None, filetypes=[("RTF-Vorlagen (*.rtf)", "*.rtf")], parent=self.root)
        if not vorlage:
            return
        name = self._frage_text("Dateiname", "Name des Schreibens (ohne Endung):", initial="Schreiben")
        if not name:
            return
        bem = self._frage_text("Bemerkung", "Dateibemerkung (optional):", initial="") or ""
        try:
            ziel = self.service.rtf_schreiben_erstellen(self.aktuelle_akte, Path(vorlage), name, beteiligter, bem)
            if platform.system() == "Windows":
                os.startfile(str(ziel))  # type: ignore[attr-defined]
            self.akte_laden_und_anzeigen(self.aktuelle_akte.az)
        except Exception as exc:
            messagebox.showerror("Fehler beim Schreiben", str(exc), parent=self.root)

    def _alle_beteiligten_liste_der_akte(self) -> list[BeteiligterEintrag]:
        if self.aktuelle_akte is None:
            return []
        ergebnis: list[BeteiligterEintrag] = []
        for kat in self.service.KATEGORIEN:
            ergebnis.extend(self.aktuelle_akte.beteiligte.get(kat, []))
        return ergebnis

    def dialog_docx_vorlage_editor(self, vorlage: DocxVorlageMeta | None = None, beteiligter: BeteiligterEintrag | None = None, on_saved=None) -> None:
        if vorlage is not None and vorlage.pfad is not None and vorlage.pfad.exists():
            if ist_docx_vorlage_gesperrt(vorlage.pfad):
                messagebox.showwarning(
                    "Vorlage gesperrt",
                    f"Die Vorlage {vorlage.dateiname} ist aktuell gesperrt. Bitte schließen Sie sie und versuchen Sie es erneut.",
                    parent=self.root,
                )
                return

        ok_docx, msg_docx = pruefe_python_docx_verfuegbar()
        if not ok_docx:
            messagebox.showerror("python-docx fehlt", msg_docx, parent=self.root)
            return
        alle_vorlagen = self.service.docx_vorlagen_liste()
        kategorien_liste, schlagwoerter_liste = self.service.docx_kategorien_und_schlagwoerter(alle_vorlagen)
        ist_neu = vorlage is None
        std_briefkopf_name = self.service.docx_standard_briefkopf_lesen()
        briefkopf_vorlagen = self.service.docx_briefkopf_liste()
        init_dateiname = vorlage.dateiname if vorlage else "Neue_Vorlage.docx"
        init_titel = vorlage.titel if vorlage else "Neue Vorlage"
        init_kategorie = vorlage.kategorie if vorlage else ""
        init_schlagw = vorlage.schlagwoerter_text if vorlage else ""
        init_beschr = vorlage.beschreibung if vorlage else ""
        init_std_datei = vorlage.standard_dateiname if vorlage else ""
        init_std_bem = vorlage.standard_bemerkung if vorlage else ""
        init_ist_std_bk = bool(vorlage.ist_standard_briefkopf) if vorlage else False

        bk_optionen = ["(Kein Briefkopf – leeres Dokument)"]
        bk_lookup: dict[str, str] = {"(Kein Briefkopf – leeres Dokument)": ""}
        start_bk_label = "(Kein Briefkopf – leeres Dokument)"
        for bkv in briefkopf_vorlagen:
            tag_std = " [Standard]" if bkv.ist_standard_briefkopf else ""
            lbl_bk = f"{bkv.titel} ({bkv.dateiname}){tag_std}"
            bk_optionen.append(lbl_bk)
            bk_lookup[lbl_bk] = bkv.dateiname
            if vorlage and vorlage.briefkopf_dateiname and bkv.dateiname.lower() == vorlage.briefkopf_dateiname.lower():
                start_bk_label = lbl_bk
            elif not (vorlage and vorlage.briefkopf_dateiname) and (
                bkv.ist_standard_briefkopf or (std_briefkopf_name and bkv.dateiname.lower() == std_briefkopf_name.lower())
            ):
                start_bk_label = lbl_bk

        inhalt_dict = {"kopfzeile": "", "text": "", "fusszeile": ""}
        if vorlage is not None and vorlage.pfad is not None and vorlage.pfad.exists():
            try:
                inhalt_dict = self.service.docx_vorlage_lesen(vorlage.pfad)
            except Exception as exc:
                messagebox.showerror("Fehler beim Lesen der Vorlage", str(exc), parent=self.root)
                return
        else:
            inhalt_dict["text"] = "{{Cursor}}\n\nMit freundlichen Grüßen\n{{Akte.Sachbearbeiter}}" if bk_lookup.get(start_bk_label) else "{{Adresse.AnschriftBlock}}\n\n{{Cursor}}"

        dlg = tk.Toplevel(self.root)
        dlg.title(f"DOCX-Vorlage bearbeiten – {init_titel}" if not ist_neu else "Neue DOCX-Vorlage erstellen")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 1080, 660)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        v_titel = tk.StringVar(value=init_titel)
        v_datei = tk.StringVar(value=init_dateiname)
        v_kat = tk.StringVar(value=init_kategorie)
        v_tags = tk.StringVar(value=init_schlagw)
        v_beschr = tk.StringVar(value=init_beschr)
        v_bk = tk.StringVar(value=start_bk_label)
        v_ist_std_bk = tk.BooleanVar(value=init_ist_std_bk)
        v_std_datei = tk.StringVar(value=init_std_datei)
        v_std_bem = tk.StringVar(value=init_std_bem)

        meta_lf = ttk.LabelFrame(frm, text="Vorlagen-Eigenschaften & Briefkopf", padding=8)
        meta_lf.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        meta_lf.columnconfigure(1, weight=1)
        meta_lf.columnconfigure(3, weight=1)

        ttk.Label(meta_lf, text="Titel:").grid(row=0, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(meta_lf, textvariable=v_titel).grid(row=0, column=1, sticky="ew", padx=4, pady=3)
        ttk.Label(meta_lf, text="Dateiname:").grid(row=0, column=2, sticky="e", padx=4, pady=3)
        ttk.Entry(meta_lf, textvariable=v_datei).grid(row=0, column=3, sticky="ew", padx=4, pady=3)

        ttk.Label(meta_lf, text="Kategorie:").grid(row=1, column=0, sticky="e", padx=4, pady=3)
        ttk.Combobox(meta_lf, textvariable=v_kat, values=kategorien_liste).grid(row=1, column=1, sticky="ew", padx=4, pady=3)

        ttk.Label(meta_lf, text="Schlagworte:").grid(row=1, column=2, sticky="e", padx=4, pady=3)
        tags_frm = ttk.Frame(meta_lf)
        tags_frm.grid(row=1, column=3, sticky="ew", padx=4, pady=3)
        tags_frm.columnconfigure(0, weight=1)
        ttk.Entry(tags_frm, textvariable=v_tags).grid(row=0, column=0, sticky="ew")
        if schlagwoerter_liste:
            v_tag_pick = tk.StringVar(value="")

            def _tag_hinzufuegen(_e=None) -> None:
                pick = (v_tag_pick.get() or "").strip()
                if not pick:
                    return
                akt_tags = parse_schlagwoerter(v_tags.get())
                if pick.lower() not in {t.lower() for t in akt_tags}:
                    akt_tags.append(pick)
                    v_tags.set(", ".join(akt_tags))

            cb_tag = ttk.Combobox(tags_frm, textvariable=v_tag_pick, values=schlagwoerter_liste, state="readonly", width=16)
            cb_tag.grid(row=0, column=1, padx=(4, 0))
            cb_tag.bind("<<ComboboxSelected>>", _tag_hinzufuegen)

        ttk.Label(meta_lf, text="Briefkopf:").grid(row=2, column=0, sticky="e", padx=4, pady=3)
        bk_frm = ttk.Frame(meta_lf)
        bk_frm.grid(row=2, column=1, columnspan=3, sticky="ew", padx=4, pady=3)
        bk_frm.columnconfigure(0, weight=1)
        ttk.Combobox(bk_frm, textvariable=v_bk, values=bk_optionen, state="readonly").grid(row=0, column=0, sticky="ew")
        ttk.Checkbutton(bk_frm, text="Als Standard-Briefkopf festlegen", variable=v_ist_std_bk).grid(row=0, column=1, padx=(10, 0))

        ttk.Label(meta_lf, text="Beschreibung:").grid(row=3, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(meta_lf, textvariable=v_beschr).grid(row=3, column=1, columnspan=3, sticky="ew", padx=4, pady=3)

        ttk.Label(meta_lf, text="Standard-Name:").grid(row=4, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(meta_lf, textvariable=v_std_datei).grid(row=4, column=1, sticky="ew", padx=4, pady=3)
        ttk.Label(meta_lf, text="Standard-Bem.:").grid(row=4, column=2, sticky="e", padx=4, pady=3)
        ttk.Entry(meta_lf, textvariable=v_std_bem).grid(row=4, column=3, sticky="ew", padx=4, pady=3)

        pane = ttk.PanedWindow(frm, orient=tk.HORIZONTAL)
        pane.grid(row=1, column=0, sticky="nsew")

        editor_frm = ttk.Frame(pane)
        editor_frm.columnconfigure(0, weight=1)
        editor_frm.rowconfigure(1, weight=1)

        fmt_bar = ttk.Frame(editor_frm)
        fmt_bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))

        txt_body = tk.Text(editor_frm, wrap="word", font=self._schrift_fuer_bereich("detail"), undo=True)
        txt_body.insert("1.0", inhalt_dict.get("text", ""))
        sb_body = ttk.Scrollbar(editor_frm, orient=tk.VERTICAL, command=txt_body.yview)
        txt_body.configure(yscrollcommand=sb_body.set)
        txt_body.grid(row=1, column=0, sticky="nsew")
        sb_body.grid(row=1, column=1, sticky="ns")

        def _umschliessen(prefix: str, suffix: str, platzhalter: str) -> None:
            try:
                sel_start = txt_body.index(tk.SEL_FIRST)
                sel_end = txt_body.index(tk.SEL_LAST)
                selected = txt_body.get(sel_start, sel_end)
                txt_body.delete(sel_start, sel_end)
                txt_body.insert(sel_start, f"{prefix}{selected}{suffix}")
            except tk.TclError:
                txt_body.insert(tk.INSERT, f"{prefix}{platzhalter}{suffix}")
            txt_body.focus_set()

        def _liste_formatieren(nummeriert: bool = False) -> None:
            try:
                start_line = int(txt_body.index(tk.SEL_FIRST).split(".")[0])
                end_line = int(txt_body.index(tk.SEL_LAST).split(".")[0])
            except tk.TclError:
                start_line = end_line = int(txt_body.index(tk.INSERT).split(".")[0])

            for idx_offset, line_no in enumerate(range(start_line, end_line + 1), start=1):
                line_start = f"{line_no}.0"
                line_end = f"{line_no}.end"
                akt_zeile = txt_body.get(line_start, line_end)
                if not akt_zeile.strip() and start_line != end_line:
                    continue
                bereinigt = re.sub(r"^(?:[-*]|\d+\.)\s+", "", akt_zeile)
                praefix = f"{idx_offset}. " if nummeriert else "- "
                txt_body.delete(line_start, line_end)
                txt_body.insert(line_start, f"{praefix}{bereinigt}")
            txt_body.focus_set()

        ttk.Label(fmt_bar, text="Format:").pack(side=tk.LEFT, padx=(0, 6))
        basis_font = tkfont.Font(font=txt_body.cget("font"))
        fam_base = basis_font.actual("family")
        sz_base = int(basis_font.actual("size"))
        txt_body.tag_configure("md_bold", font=(fam_base, sz_base, "bold"))
        txt_body.tag_configure("md_italic", font=(fam_base, sz_base, "italic"))

        def _aktualisiere_editor_tags(_e=None) -> None:
            txt_body.tag_remove("md_bold", "1.0", tk.END)
            txt_body.tag_remove("md_italic", "1.0", tk.END)
            inhalt_ed = txt_body.get("1.0", tk.END)
            for m in re.finditer(r"\*\*[^*\n]+?\*\*", inhalt_ed):
                txt_body.tag_add("md_bold", f"1.0+{m.start()}c", f"1.0+{m.end()}c")
            for m in re.finditer(r"(?<!\*)\*[^*\n]+?\*(?!\*)", inhalt_ed):
                txt_body.tag_add("md_italic", f"1.0+{m.start()}c", f"1.0+{m.end()}c")

        txt_body.bind("<KeyRelease>", _aktualisiere_editor_tags, add="+")
        txt_body.bind("<<Modified>>", lambda _e: (txt_body.edit_modified(False), _aktualisiere_editor_tags()), add="+")

        ttk.Button(fmt_bar, text="Fett (**)", width=10, command=lambda: (_umschliessen("**", "**", "Text"), _aktualisiere_editor_tags())).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(fmt_bar, text="Kursiv (*)", width=10, command=lambda: (_umschliessen("*", "*", "Text"), _aktualisiere_editor_tags())).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(fmt_bar, text="• Liste (- )", width=11, command=lambda: (_liste_formatieren(nummeriert=False), _aktualisiere_editor_tags())).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(fmt_bar, text="1. Liste (1.)", width=11, command=lambda: (_liste_formatieren(nummeriert=True), _aktualisiere_editor_tags())).pack(side=tk.LEFT)
        _aktualisiere_editor_tags()

        pane.add(editor_frm, weight=3)

        var_lf = ttk.LabelFrame(pane, text="Variablen (Doppelklick zum Einfügen)", padding=6)
        var_lf.columnconfigure(0, weight=1)
        var_lf.rowconfigure(1, weight=1)
        v_var_filter = tk.StringVar(value="")
        ent_var_filter = ttk.Entry(var_lf, textvariable=v_var_filter)
        ent_var_filter.grid(row=0, column=0, sticky="ew", pady=(0, 4))

        var_werte = self.service.docx_variablen_werte(self.aktuelle_akte, beteiligter)
        katalog_var = self.service.docx_variablen_katalog()
        var_cols = ("platzhalter", "vorschau")
        tree_var = ttk.Treeview(var_lf, columns=var_cols, show="headings", selectmode="browse", height=16)
        tree_var.heading("platzhalter", text="Variable")
        tree_var.heading("vorschau", text="Aktueller Wert / Hinweis")
        tree_var.column("platzhalter", width=180, anchor="w")
        tree_var.column("vorschau", width=170, anchor="w")
        sb_var = ttk.Scrollbar(var_lf, orient=tk.VERTICAL, command=tree_var.yview)
        tree_var.configure(yscrollcommand=sb_var.set)
        tree_var.grid(row=1, column=0, sticky="nsew")
        sb_var.grid(row=1, column=1, sticky="ns")

        var_by_iid: dict[str, str] = {}

        def _fuellen_variablen() -> None:
            q = (v_var_filter.get() or "").strip().lower()
            tree_var.delete(*tree_var.get_children())
            var_by_iid.clear()
            for idx_v, (grp, ph, desc) in enumerate(katalog_var):
                key_clean = ph.strip("{}").strip()
                val_live = str(var_werte.get(key_clean) or "").replace("\n", " / ")
                anzeige_val = val_live if val_live else desc
                if q and q not in ph.lower() and q not in grp.lower() and q not in desc.lower() and q not in anzeige_val.lower():
                    continue
                iid = f"var_{idx_v}"
                var_by_iid[iid] = ph
                tree_var.insert("", tk.END, iid=iid, values=(ph, anzeige_val))

        def _var_einfuegen(_e=None) -> None:
            sel = tree_var.selection()
            if not sel:
                return
            ph = var_by_iid.get(sel[0])
            if not ph:
                return
            txt_body.insert(tk.INSERT, ph)
            txt_body.focus_set()

        tree_var.bind("<Double-1>", _var_einfuegen)
        v_var_filter.trace_add("write", lambda *_args: _fuellen_variablen())
        ttk.Button(var_lf, text="Variable einfügen", command=_var_einfuegen).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 6))

        fmt_lf = ttk.LabelFrame(var_lf, text="Formatierungs-Platzhalter (Doppelklick zum Einfügen)", padding=4)
        fmt_lf.grid(row=3, column=0, columnspan=2, sticky="ew")
        fmt_lf.columnconfigure(0, weight=1)
        tree_fmt = ttk.Treeview(fmt_lf, columns=("platzhalter", "beschreibung"), show="headings", selectmode="browse", height=4)
        tree_fmt.heading("platzhalter", text="Platzhalter / Syntax")
        tree_fmt.heading("beschreibung", text="Wirkung")
        tree_fmt.column("platzhalter", width=130, anchor="w")
        tree_fmt.column("beschreibung", width=210, anchor="w")
        tree_fmt.grid(row=0, column=0, sticky="ew")

        fmt_by_iid: dict[str, str] = {}
        katalog_fmt = self.service.docx_formatierung_katalog() if hasattr(self.service, "docx_formatierung_katalog") else [
            ("Formatierung", "**Text**", "Fett formatieren"),
            ("Formatierung", "*Text*", "Kursiv formatieren"),
            ("Formatierung", "- Eintrag", "Ungeordnete Liste (Aufzählung)"),
            ("Formatierung", "1. Eintrag", "Geordnete Liste (Nummerierung)"),
        ]
        for idx_f, (_grp_f, ph_f, desc_f) in enumerate(katalog_fmt):
            iid_f = f"fmt_{idx_f}"
            fmt_by_iid[iid_f] = ph_f
            tree_fmt.insert("", tk.END, iid=iid_f, values=(ph_f, desc_f))

        def _fmt_einfuegen(_e=None) -> None:
            sel_f = tree_fmt.selection()
            if not sel_f:
                return
            ph_f = fmt_by_iid.get(sel_f[0])
            if not ph_f:
                return
            txt_body.insert(tk.INSERT, ph_f)
            txt_body.focus_set()

        tree_fmt.bind("<Double-1>", _fmt_einfuegen)

        _fuellen_variablen()
        pane.add(var_lf, weight=2)

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=2, column=0, sticky="ew", pady=(8, 0))

        def _speichern() -> None:
            datei_val = bereinige_vorlagen_dateiname(v_datei.get() or v_titel.get())
            bk_datei = bk_lookup.get(v_bk.get(), "")
            basis_bk_pfad: Path | None = None
            if bk_datei:
                cand_bk = self.service.docx_briefkopf_verzeichnis(erstellen=True) / bk_datei
                if cand_bk.exists() and cand_bk.is_file():
                    basis_bk_pfad = cand_bk
            try:
                gespeichert = self.service.docx_vorlage_speichern(
                    dateiname=datei_val,
                    titel=v_titel.get().strip() or "Vorlage",
                    kategorie=v_kat.get().strip(),
                    schlagwoerter=v_tags.get(),
                    beschreibung=v_beschr.get().strip(),
                    standard_dateiname=v_std_datei.get().strip(),
                    standard_bemerkung=v_std_bem.get().strip(),
                    briefkopf_dateiname=bk_datei,
                    als_standard_briefkopf=bool(v_ist_std_bk.get()),
                    basis_briefkopf_dateiname=bk_datei if (ist_neu and basis_bk_pfad is not None) else "",
                    text=txt_body.get("1.0", tk.END).rstrip("\n"),
                    alter_dateiname=init_dateiname if not ist_neu else "",
                )
            except PermissionError:
                messagebox.showwarning(
                    "Datei geöffnet",
                    f"Die Vorlage '{datei_val}' ist vermutlich noch geöffnet (z. B. in Word) "
                    "oder gesperrt.\n\nBitte schließen Sie die Datei und versuchen Sie es erneut.",
                    parent=dlg,
                )
                return
            if callable(on_saved):
                on_saved(gespeichert)
            dlg.destroy()

        def _oeffne_docx_vorlage() -> None:
            datei_val = bereinige_vorlagen_dateiname(v_datei.get() or v_titel.get())
            kandidat_pfad: Path | None = None
            if vorlage is not None and vorlage.pfad is not None and vorlage.pfad.exists():
                kandidat_pfad = vorlage.pfad
            else:
                vorlagen_dir = self.service.docx_vorlagen_verzeichnis(erstellen=True)
                p_cand = vorlagen_dir / datei_val
                if p_cand.exists():
                    kandidat_pfad = p_cand
            if kandidat_pfad is None or not kandidat_pfad.exists():
                messagebox.showinfo(
                    "Vorlage nicht gefunden",
                    "Die zugehörige .docx-Vorlage existiert noch nicht.\n"
                    "Bitte speichern Sie die Vorlage zuerst.",
                    parent=dlg,
                )
                return
            try:
                if platform.system() == "Windows":
                    os.startfile(str(kandidat_pfad))  # type: ignore[attr-defined]
                elif platform.system() == "Darwin":
                    subprocess.Popen(["open", str(kandidat_pfad)])
                else:
                    subprocess.Popen(["xdg-open", str(kandidat_pfad)])
            except Exception as exc:
                messagebox.showerror("Fehler beim Öffnen", str(exc), parent=dlg)

        ttk.Button(btn_bar, text="Speichern", command=_speichern).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="docx", command=_oeffne_docx_vorlage).pack(side=tk.LEFT)
        ttk.Button(btn_bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_docx_vorlagen_auswahl(self, beteiligter: BeteiligterEintrag | None = None) -> None:
        if self.aktuelle_akte is None:
            return
        ok_docx, msg_docx = pruefe_python_docx_verfuegbar()
        if not ok_docx:
            messagebox.showerror("python-docx fehlt", msg_docx, parent=self.root)
            return

        akte = self.aktuelle_akte
        vorlagen_alle = self.service.docx_vorlagen_liste()
        bet_ziel = beteiligter or self._aktiver_beteiligter_aus_baum()
        briefkoepfe = self.service.docx_briefkopf_liste()
        bk_dir = self.service.docx_briefkopf_verzeichnis(erstellen=True)

        dlg = tk.Toplevel(self.root)
        bet_info = f" – {bet_ziel.kategorie} #{bet_ziel.slot}" if bet_ziel is not None else ""
        dlg.title(f"DOCX-Vorlage auswählen – Akte {akte.az}{bet_info}")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 920, 580)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(2, weight=1)

        top_frm = ttk.Frame(frm)
        top_frm.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        top_frm.columnconfigure(1, weight=1)

        bet_label_txt = (
            f"Empfänger: {bet_ziel.anzeige or f'{bet_ziel.kategorie} #{bet_ziel.slot}'}"
            if bet_ziel is not None
            else "Empfänger: (kein Beteiligter ausgewählt – Aktenvariablen aktiv)"
        )
        ttk.Label(top_frm, text=bet_label_txt, font=self._schrift_fuer_bereich("detail", extra_weight="bold")).grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 6)
        )

        v_filter = tk.StringVar(value="")
        ttk.Label(top_frm, text="Filter:").grid(row=1, column=0, sticky="w", padx=(0, 6))
        ent_filter = ttk.Entry(top_frm, textvariable=v_filter)
        ent_filter.grid(row=1, column=1, sticky="ew", padx=(0, 6))
        ttk.Button(top_frm, text="Leeren", command=lambda: v_filter.set("")).grid(row=1, column=2, sticky="e")

        cols = ("titel", "kategorie", "schlagwoerter", "dateiname")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="browse", height=12)
        tree.heading("titel", text="Titel")
        tree.heading("kategorie", text="Kategorie")
        tree.heading("schlagwoerter", text="Schlagworte")
        tree.heading("dateiname", text="Datei")
        tree.column("titel", width=270, anchor="w")
        tree.column("kategorie", width=130, anchor="w")
        tree.column("schlagwoerter", width=230, anchor="w")
        tree.column("dateiname", width=210, anchor="w")

        scroll = ttk.Scrollbar(frm, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=2, column=0, sticky="nsew")
        scroll.grid(row=2, column=1, sticky="ns")

        opt_lf = ttk.LabelFrame(frm, text="Ausgabe-Optionen", padding=8)
        opt_lf.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(10, 8))
        opt_lf.columnconfigure(1, weight=1)

        bk_labels = ["(Vorlage unverändert / kein Briefkopf)"]
        bk_map: dict[str, Path | None] = {"(Vorlage unverändert / kein Briefkopf)": None}
        for bkv in briefkoepfe:
            tag = " [Standard]" if bkv.ist_standard_briefkopf else ""
            lbl = f"{bkv.titel} ({bkv.dateiname}){tag}"
            bk_labels.append(lbl)
            bk_map[lbl] = bk_dir / bkv.dateiname

        v_bk = tk.StringVar(value=bk_labels[0])
        v_name = tk.StringVar(value="")
        v_bem = tk.StringVar(value="")

        ttk.Label(opt_lf, text="Briefkopf:").grid(row=0, column=0, sticky="e", padx=(0, 6), pady=3)
        cb_bk = ttk.Combobox(opt_lf, textvariable=v_bk, values=bk_labels, state="readonly")
        cb_bk.grid(row=0, column=1, sticky="ew", pady=3)

        ttk.Label(opt_lf, text="Dateiname:").grid(row=1, column=0, sticky="e", padx=(0, 6), pady=3)
        ttk.Entry(opt_lf, textvariable=v_name).grid(row=1, column=1, sticky="ew", pady=3)

        ttk.Label(opt_lf, text="Bemerkung:").grid(row=2, column=0, sticky="e", padx=(0, 6), pady=3)
        ttk.Entry(opt_lf, textvariable=v_bem).grid(row=2, column=1, sticky="ew", pady=3)

        vorlagen_by_iid: dict[str, DocxVorlageMeta] = {}
        aktuelle_vorlagen: list[DocxVorlageMeta] = list(vorlagen_alle)

        def _get_ausgewaehlte_vorlage() -> DocxVorlageMeta | None:
            sel = tree.selection()
            if not sel:
                return None
            return vorlagen_by_iid.get(sel[0])

        def _vorgaben_fuer_vorlage_laden(meta: DocxVorlageMeta | None) -> None:
            if meta is None:
                v_name.set("")
                v_bem.set("")
                return
            variablen = baue_variablen_kontext(akte, bet_ziel, netz_pfad=self.cfg.effektives_netz_verzeichnis)
            name_res, bem_res = loese_vorlagen_vorgaben(meta, variablen)
            v_name.set(name_res)
            v_bem.set(bem_res)
            if meta.briefkopf_dateiname:
                for lbl, p_bk in bk_map.items():
                    if p_bk is not None and p_bk.name.lower() == meta.briefkopf_dateiname.lower():
                        v_bk.set(lbl)
                        break

        def _tabelle_fuellen(select_filename: str = "") -> None:
            q = (v_filter.get() or "").strip().lower()
            tree.delete(*tree.get_children())
            vorlagen_by_iid.clear()
            treffer = [
                v for v in aktuelle_vorlagen
                if not q
                or q in v.titel.lower()
                or q in v.kategorie.lower()
                or q in v.schlagwoerter_text.lower()
                or q in v.dateiname.lower()
            ]
            ziel_iid = ""
            for idx, v in enumerate(treffer):
                iid = f"tpl_{idx}"
                vorlagen_by_iid[iid] = v
                tree.insert("", tk.END, iid=iid, values=(v.titel, v.kategorie, v.schlagwoerter_text, v.dateiname))
                if select_filename and v.dateiname.lower() == select_filename.lower():
                    ziel_iid = iid
            if treffer:
                use_iid = ziel_iid or "tpl_0"
                tree.selection_set(use_iid)
                tree.focus(use_iid)
                tree.see(use_iid)
                _vorgaben_fuer_vorlage_laden(vorlagen_by_iid.get(use_iid))
            else:
                _vorgaben_fuer_vorlage_laden(None)

        def _erstellen(_event=None) -> None:
            meta = _get_ausgewaehlte_vorlage()
            if meta is None or meta.pfad is None:
                messagebox.showwarning("Keine Auswahl", "Bitte wählen Sie eine DOCX-Vorlage aus.", parent=dlg)
                return
            bk_wahl = v_bk.get()
            bk_pfad = bk_map.get(bk_wahl)
            bk_explizit = bk_wahl == "(Vorlage unverändert / kein Briefkopf)"
            try:
                ziel = self.service.docx_schreiben_erstellen(
                    akte=akte,
                    vorlage_pfad=meta.pfad,
                    wunsch_name=v_name.get().strip() or meta.titel,
                    beteiligter=bet_ziel,
                    bemerkung=v_bem.get().strip(),
                    briefkopf_pfad=bk_pfad,
                    briefkopf_explizit=bk_explizit,
                )
                dlg.destroy()
                oeffne_docx_und_springe_zu_cursor(ziel)
                self.akte_laden_und_anzeigen(akte.az)
                self.var_status.set(f"DOCX-Schreiben erstellt: {ziel.name}")
            except Exception as exc:
                messagebox.showerror("Fehler beim Erstellen", str(exc), parent=dlg)

        def _after_save_refresh(gespeichert: DocxVorlageMeta) -> None:
            nonlocal aktuelle_vorlagen
            aktuelle_vorlagen = self.service.docx_vorlagen_liste()
            _tabelle_fuellen(select_filename=gespeichert.dateiname)

        def _bearbeiten_gewaehlte() -> None:
            meta = _get_ausgewaehlte_vorlage()
            if meta is None:
                return
            self.dialog_docx_vorlage_editor(meta, beteiligter=bet_ziel, on_saved=_after_save_refresh)

        def _neue_vorlage() -> None:
            self.dialog_docx_vorlage_editor(None, beteiligter=bet_ziel, on_saved=_after_save_refresh)

        def _vorlage_kopieren() -> None:
            meta = _get_ausgewaehlte_vorlage()
            if meta is None or meta.pfad is None or not meta.pfad.exists():
                messagebox.showwarning("Keine Auswahl", "Bitte wählen Sie eine vorhandene DOCX-Vorlage zum Kopieren aus.", parent=dlg)
                return
            vorlagen_dir = self.service.docx_vorlagen_verzeichnis(erstellen=True)
            basis_stem = bereinige_vorlagen_dateiname(f"{meta.titel}_Kopie")[:-5]
            kandidat_name = f"{basis_stem}.docx"
            zaehler = 1
            while (vorlagen_dir / kandidat_name).exists():
                zaehler += 1
                kandidat_name = f"{basis_stem}_{zaehler}.docx"
            ziel_pfad = vorlagen_dir / kandidat_name
            try:
                import shutil
                shutil.copy2(str(meta.pfad), str(ziel_pfad))
                inhalt_dict = self.service.docx_vorlage_lesen(meta.pfad)
                gespeichert = self.service.docx_vorlage_speichern(
                    dateiname=kandidat_name,
                    titel=f"{meta.titel} (Kopie)",
                    kategorie=meta.kategorie,
                    schlagwoerter=meta.schlagwoerter,
                    beschreibung=meta.beschreibung,
                    standard_dateiname=meta.standard_dateiname,
                    standard_bemerkung=meta.standard_bemerkung,
                    briefkopf_dateiname=meta.briefkopf_dateiname,
                    als_standard_briefkopf=False,
                    text=inhalt_dict.get("text", ""),
                )
                _after_save_refresh(gespeichert)
                self.var_status.set(f"DOCX-Vorlage kopiert: {gespeichert.dateiname}")
            except Exception as exc:
                messagebox.showerror("Fehler beim Kopieren", str(exc), parent=dlg)

        def _vorlage_loeschen() -> None:
            meta = _get_ausgewaehlte_vorlage()
            if meta is None or meta.pfad is None:
                messagebox.showwarning("Keine Auswahl", "Bitte markieren Sie eine DOCX-Vorlage zum Löschen.", parent=dlg)
                return
            if not messagebox.askyesno(
                "Vorlage löschen",
                f"Soll die Vorlage '{meta.titel}' ({meta.dateiname}) wirklich gelöscht werden?",
                parent=dlg,
            ):
                return
            try:
                if meta.pfad.exists():
                    meta.pfad.unlink()
                vorlagen_dir = self.service.docx_vorlagen_verzeichnis(erstellen=True)
                katalog_pfad = vorlagen_dir / "_vorlagen_katalog.json"
                if katalog_pfad.exists():
                    import json
                    daten = json.loads(katalog_pfad.read_text(encoding="utf-8"))
                    if isinstance(daten, dict) and isinstance(daten.get("vorlagen"), dict):
                        for k in [k for k in daten["vorlagen"] if str(k).lower() == meta.dateiname.lower()]:
                            daten["vorlagen"].pop(k, None)
                        katalog_pfad.write_text(json.dumps(daten, indent=2, ensure_ascii=False), encoding="utf-8")
                nonlocal aktuelle_vorlagen
                aktuelle_vorlagen = self.service.docx_vorlagen_liste()
                _tabelle_fuellen()
                self.var_status.set(f"DOCX-Vorlage gelöscht: {meta.dateiname}")
            except Exception as exc:
                messagebox.showerror("Fehler beim Löschen", str(exc), parent=dlg)

        tree.bind("<<TreeviewSelect>>", lambda _e: _vorgaben_fuer_vorlage_laden(_get_ausgewaehlte_vorlage()))
        tree.bind("<Double-1>", _erstellen)
        v_filter.trace_add("write", lambda *_args: _tabelle_fuellen())

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=4, column=0, columnspan=2, sticky="ew")
        btn_erstellen = tk.Button(
            btn_bar,
            text="Schreiben erstellen",
            bg="#dcfce7",
            activebackground="#bbf7d0",
            fg="#14532d",
            activeforeground="#14532d",
            relief=tk.RAISED,
            bd=1,
            padx=10,
            pady=2,
            command=_erstellen,
        )
        btn_erstellen.pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Vorlage bearbeiten…", command=_bearbeiten_gewaehlte).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Vorlage kopieren", command=_vorlage_kopieren).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Neue Vorlage", command=_neue_vorlage).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Löschen", command=_vorlage_loeschen).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)

        dlg.bind("<Return>", _erstellen)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        _tabelle_fuellen()
        ent_filter.focus_set()

    def dialog_kopien_hinzufuegen(self) -> None:
        if not self._pruefe_spesen_erlaubt():
            return
        assert self.aktuelle_akte is not None
        anz = self._frage_zahl("Kopien", "Anzahl Kopien:", min_val=1)
        if anz:
            self.service.kopie_hinzufuegen(az=self.aktuelle_akte.az, datum_str=datetime.now().strftime("%d.%m.%Y"), anzahl=anz, text="Kopien")
            self._ansicht_aktualisieren()

    def dialog_porto_hinzufuegen(self) -> None:
        if not self._pruefe_spesen_erlaubt():
            return
        assert self.aktuelle_akte is not None
        raw = self._frage_text("Porto", "Betrag brutto (€):", initial="0,95")
        if raw:
            self.service.porto_hinzufuegen(az=self.aktuelle_akte.az, datum_str=datetime.now().strftime("%d.%m.%Y"), betrag_brutto=float(raw.replace(",", ".")), ust_prozent=0.0, text="Porto")
            self._ansicht_aktualisieren()

    def dialog_reisen_hinzufuegen(self) -> None:
        if not self._pruefe_spesen_erlaubt():
            return
        assert self.aktuelle_akte is not None
        ort = self._frage_text("Reisekosten", "Ziel / Gericht:", initial="")
        if ort is None:
            return
        raw = self._frage_text("Reisekosten", "Betrag (€):", initial="0,00")
        if raw:
            self.service.reise_hinzufuegen(az=self.aktuelle_akte.az, datum_str=datetime.now().strftime("%d.%m.%Y"), ziel_ort=ort, betrag=float(raw.replace(",", ".")), text="Terminswahrnehmung")
            self._ansicht_aktualisieren()

    def dialog_spesen_verwalten(self) -> None:
        if self.aktuelle_akte is None:
            return
        self._ansicht_aktualisieren()

    def dialog_fenster_speichern(self) -> None:
        if self.aktuelle_akte is None:
            return
        self.service.fenster_session_speichern([self.aktuelle_akte.az], notiz="")
        self.var_status.set(f"Aktenfenster {self.aktuelle_akte.az} gespeichert.")

    def dialog_fenster_laden(self) -> None:
        eintraege = self.service.fenster_session_liste()
        if eintraege:
            self.akte_laden_und_anzeigen(eintraege[0][2][0])


    def _finde_si_konfig_exe(self) -> Path | None:
        """Sucht si_konfig.exe bevorzugt im aktuellen --onedir-Ordner von aktes.exe, dann unter Prog."""
        kandidaten: list[Path] = []
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            kandidaten.append(exe_dir / "si_konfig.exe")
            kandidaten.append(exe_dir.parent / "si_konfig.exe")
        here = Path(__file__).resolve().parent
        kandidaten.extend([
            here / "si_konfig.exe",
            here / "dist" / "aktes" / "si_konfig.exe",
        ])
        prog_dir = getattr(self.cfg, "pfad_prog", None)
        if prog_dir and str(prog_dir) not in ("", "."):
            p = Path(prog_dir)
            if "program files (x86)\\sokoiur" not in str(p).lower():
                kandidaten.append(p / "si_konfig.exe")
        for cand in kandidaten:
            try:
                if cand.exists() and cand.is_file():
                    if getattr(sys, "frozen", False) and not (cand.parent / "_internal" / "python314.dll").exists():
                        continue
                    return cand
            except OSError:
                continue
        return None

    def _starte_si_konfig(self) -> None:
        ziel = self._finde_si_konfig_exe()
        if ziel is not None:
            subprocess.Popen([str(ziel)], cwd=str(ziel.parent))
            self.var_status.set(f"Konfiguration gestartet: {ziel}")
            return
        py_cand = Path(__file__).resolve().parent / "si_konfig.py"
        if py_cand.exists():
            subprocess.Popen([sys.executable, str(py_cand)], cwd=str(py_cand.parent))
            self.var_status.set(f"Konfiguration (Python) gestartet: {py_cand}")
            return
        messagebox.showwarning(
            "si_konfig nicht gefunden",
            "si_konfig.exe wurde im aktuellen Verzeichnis von aktes.exe nicht gefunden.",
            parent=self.root,
        )

    def einst_aktenzeichen(self) -> None:
        if self._pruefe_admin_passwort():
            messagebox.showinfo("Aktenzeichen", "Bitte über si_konfig bearbeiten.", parent=self.root)

    def einst_ablagenummer(self) -> None:
        if self._pruefe_admin_passwort():
            messagebox.showinfo("Ablagenummer", "Bitte über si_konfig bearbeiten.", parent=self.root)

    def einst_sachbearbeiter(self) -> None:
        if self._pruefe_admin_passwort():
            messagebox.showinfo("Sachbearbeiter", "Bitte über si_konfig bearbeiten.", parent=self.root)

    def einst_referate(self) -> None:
        if self._pruefe_admin_passwort():
            messagebox.showinfo("Referate", "Bitte über si_konfig bearbeiten.", parent=self.root)

    def einst_rechnungsnummer(self) -> None:
        if self._pruefe_admin_passwort():
            messagebox.showinfo("Rechnungsnummer", "Bitte über si_konfig bearbeiten.", parent=self.root)

    def einst_dateifilter(self, schluessel: str, titel: str) -> None:
        if not self._pruefe_admin_passwort():
            return
        cp = read_ini_safe(self.cfg.effektives_netz_verzeichnis / "netz.siu")
        val = self._frage_text(titel, "Ausgeblendete Muster:", initial=get_ini_ci(cp, "Dateifilter", schluessel, "*.wbk,*.tmp,~*"))
        if val is not None:
            if not cp.has_section("Dateifilter"):
                cp.add_section("Dateifilter")
            cp.set("Dateifilter", schluessel, val.strip())
            write_ini_cp1252(self.cfg.effektives_netz_verzeichnis / "netz.siu", cp)
            self.cfg, self.db_cfg = lade_akte_konfiguration(self.siu)

    def einst_cloud(self) -> None:
        if self._pruefe_admin_passwort():
            self.einst_dateifilter("Cloud", "Cloud-Dateifilter")

    def einst_pdf(self) -> None:
        if not self._pruefe_admin_passwort():
            return
        gewaehlt = filedialog.askopenfilename(title="PDF-Erstellungsprogramm wählen", filetypes=[("EXE", "*.exe")], parent=self.root)
        cp = read_ini_safe(self.siu.lokal_siu_path)
        if not cp.has_section("PDF7"):
            cp.add_section("PDF7")
        cp.set("PDF7", "Pfad", gewaehlt or "")
        write_ini_cp1252(self.siu.lokal_siu_path, cp)
        self.cfg.pdf_tool_pfad = gewaehlt or ""

    def einst_schrift(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Schriftarten & Schriftgrößen (lokaler Arbeitsplatz)")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 760, 440)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        ttk.Label(
            frm,
            text="Hinweis: Diese Einstellung gilt nur für den lokalen Arbeitsplatz (lokal.siu).",
            foreground="#475569",
        ).grid(row=0, column=0, sticky="w", pady=(0, 8))

        familien = sorted(set(tkfont.families(dlg)) | {"Segoe UI", "Consolas", "Arial", "Calibri", "Tahoma"})
        stile = ("normal", "bold", "italic", "bold italic")

        grid_frm = ttk.Frame(frm)
        grid_frm.grid(row=1, column=0, sticky="nsew")
        grid_frm.columnconfigure(1, weight=1)

        ttk.Label(grid_frm, text="Bereich", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Label(grid_frm, text="Schriftart", font=("Segoe UI", 9, "bold")).grid(row=0, column=1, sticky="ew", padx=4, pady=4)
        ttk.Label(grid_frm, text="Größe", font=("Segoe UI", 9, "bold")).grid(row=0, column=2, sticky="w", padx=4, pady=4)
        ttk.Label(grid_frm, text="Stil", font=("Segoe UI", 9, "bold")).grid(row=0, column=3, sticky="w", padx=4, pady=4)

        vars_map: dict[str, tuple[tk.StringVar, tk.StringVar, tk.StringVar]] = {}
        akt_schriften = getattr(self.cfg, "schriften", {}) or {}

        for row_i, (bereich, label, def_fam, def_sz, def_wt) in enumerate(AKTE_SCHRIFT_BEREICHE, start=1):
            fam_0, sz_0, wt_0 = akt_schriften.get(bereich, (def_fam, def_sz, def_wt))
            v_fam = tk.StringVar(value=fam_0)
            v_sz = tk.StringVar(value=str(sz_0))
            v_wt = tk.StringVar(value=wt_0 if wt_0 in stile else "normal")
            vars_map[bereich] = (v_fam, v_sz, v_wt)

            ttk.Label(grid_frm, text=label).grid(row=row_i, column=0, sticky="w", padx=(0, 8), pady=3)
            ttk.Combobox(grid_frm, textvariable=v_fam, values=familien, state="readonly").grid(row=row_i, column=1, sticky="ew", padx=4, pady=3)
            ttk.Spinbox(grid_frm, from_=7, to=28, textvariable=v_sz, width=6).grid(row=row_i, column=2, sticky="w", padx=4, pady=3)
            ttk.Combobox(grid_frm, textvariable=v_wt, values=stile, state="readonly", width=12).grid(row=row_i, column=3, sticky="w", padx=4, pady=3)

        def _sammle_werte() -> dict[str, tuple[str, int, str]] | None:
            neu: dict[str, tuple[str, int, str]] = {}
            for bereich, label, def_fam, def_sz, def_wt in AKTE_SCHRIFT_BEREICHE:
                v_fam, v_sz, v_wt = vars_map[bereich]
                try:
                    sz_val = int(float(v_sz.get().strip().replace(",", ".")))
                    if not (7 <= sz_val <= 28):
                        raise ValueError()
                except ValueError:
                    messagebox.showwarning("Ungültige Größe", f"Für '{label}' bitte eine Größe zwischen 7 und 28 angeben.", parent=dlg)
                    return None
                neu[bereich] = ((v_fam.get() or def_fam).strip(), sz_val, (v_wt.get() or def_wt).strip())
            return neu

        def _anwenden(speichern: bool) -> None:
            neu = _sammle_werte()
            if neu is None:
                return
            self.cfg.schriften = dict(neu)
            if speichern:
                self.cfg.schriften = speichere_akte_schriften_in_ini(self.siu, neu)
            if hasattr(self, "_wende_akte_schriften_an"):
                self._wende_akte_schriften_an()
            if speichern:
                self.var_status.set("Schrifteinstellungen für den lokalen Arbeitsplatz gespeichert.")
                dlg.destroy()

        def _zuruecksetzen() -> None:
            for bereich, _, def_fam, def_sz, def_wt in AKTE_SCHRIFT_BEREICHE:
                v_fam, v_sz, v_wt = vars_map[bereich]
                v_fam.set(def_fam)
                v_sz.set(str(def_sz))
                v_wt.set(def_wt)

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        ttk.Button(btn_bar, text="Speichern & Übernehmen", command=lambda: _anwenden(True)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Testen", command=lambda: _anwenden(False)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Standard", command=_zuruecksetzen).pack(side=tk.LEFT)
        ttk.Button(btn_bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def einst_schriftgroesse(self) -> None:
        self.einst_schrift()

    def einst_email_vorlagen(self) -> None:
        mail_siu = self.siu.pfad_lokal / "emailtexte.siu"
        if not mail_siu.exists():
            write_ini_cp1252(mail_siu, read_ini_safe(mail_siu))
        if platform.system() == "Windows":
            subprocess.Popen(["notepad.exe", str(mail_siu)])

    def einst_release_kanal(self, kanal: str) -> None:
        if not self._pruefe_admin_passwort():
            return
        cp = read_ini_safe(self.cfg.effektives_netz_verzeichnis / "netz.siu")
        if not cp.has_section("Update"):
            cp.add_section("Update")
        cp.set("Update", kanal, self.version)
        write_ini_cp1252(self.cfg.effektives_netz_verzeichnis / "netz.siu", cp)

    def _freefilesync_profil_und_status(self) -> tuple[dict[str, object], bool]:
        lokal_cp = read_ini_safe(self.siu.lokal_siu_path)
        netz_path = self.cfg.effektives_netz_verzeichnis / "netz.siu"
        netz_cp = read_ini_safe(netz_path) if netz_path.exists() else None
        profil = lese_sync_profil_fuer_arbeitsplatz(lokal_cp, netz_cp, arbeitsplatz_name="", default_spiegel_ordner=self.cfg.offline_netz_pfad)
        return profil, bool(profil.get("aktiv") and str(profil.get("batch_datei") or "").strip())

    def _starte_freefilesync_falls_aktiv(self) -> str:
        profil, aktiv = self._freefilesync_profil_und_status()
        if not aktiv:
            return ""
        ok, msg = starte_freefilesync_spiegelung(
            str(profil.get("ffs_exe") or r"C:\Program Files\FreeFileSync\FreeFileSync.exe"),
            str(profil.get("batch_datei") or ""),
            warten=False,
            global_settings_xml=str(profil.get("global_settings_xml") or ""),
        )
        return f"FreeFileSync: {msg}" if ok else f"FreeFileSync-Hinweis: {msg}"

    def _schliesse_andere_sokoiur_prozesse(self) -> list[str]:
        return []

    def _arbeitsplatz_update_starten(self) -> None:
        kandidaten: list[Path] = [
            Path(r"G:\sokoiur\si_update\sokoiur_akte_update.exe"),
            self.cfg.effektives_netz_verzeichnis / "si_update" / "sokoiur_akte_update.exe",
            self.cfg.effektives_netz_verzeichnis / "sokoiur_akte_update.exe",
            self.cfg.pfad_prog / "sokoiur_akte_update.exe",
        ]
        ziel = next((cand for cand in kandidaten if cand.exists() and cand.is_file()), None)
        if ziel is None:
            messagebox.showwarning(
                "Arbeitsplatz-Update",
                "Die Update-Datei 'sokoiur_akte_update.exe' wurde nicht gefunden.\n"
                "Geprüfte Pfade:\n" + "\n".join(f"- {cand}" for cand in kandidaten),
                parent=self.root,
            )
            return
        if not messagebox.askyesno(
            "Arbeitsplatz-Update starten",
            f"Soll das Update jetzt gestartet werden?\n\n{ziel}\n\n"
            "Hinweis: SokoIur Akte wird dazu beendet, damit Programmdateien aktualisiert werden können.",
            parent=self.root,
        ):
            return
        try:
            subprocess.Popen([str(ziel)], cwd=str(ziel.parent))
            self.var_status.set(f"Update gestartet: {ziel}")
            if hasattr(self, "_beenden"):
                self.root.after(200, self._beenden)
            else:
                self.root.after(200, self.root.destroy)
        except Exception as exc:
            messagebox.showerror("Fehler beim Starten des Updates", str(exc), parent=self.root)

    def einst_backup(self) -> None:
        messagebox.showinfo("Backup", "Bitte über si_konfig einrichten.", parent=self.root)

    def _backup_ausfuehren(self, ziel_typ: str) -> None:
        messagebox.showinfo("Backup", f"Backup ({ziel_typ}) über si_konfig ausführen.", parent=self.root)

    def dialog_tageszahl(self) -> None:
        eingabe = self._frage_text("Tageszahl anzeigen", "Datum (TT.MM.JJJJ):", initial=datetime.now().strftime("%d.%m.%Y"))
        if eingabe:
            dt = datetime.strptime(eingabe.strip(), "%d.%m.%Y").date()
            messagebox.showinfo("Tageszahl", f"{(dt - date(1899, 12, 30)).days}", parent=self.root)

    def dialog_shortcuts(self) -> None:
        kuerzel_gruppen: list[tuple[str, list[tuple[str, str]]]] = [
            (
                "Hauptfenster (Akte)",
                [
                    ("F1", "Hilfe im Browser öffnen"),
                    ("Strg+D", "Diktat / Express Dictate starten"),
                    ("Strg+F / Strg+H / Strg+J", "Fristen- & Wiedervorlagen-Programm starten"),
                    ("Strg+M", "Notizen-Übersicht & Volltextsuche öffnen"),
                    ("Strg+N", "Neues Aktenfenster starten"),
                    ("Strg+O", "Akte nach Aktenzeichen öffnen"),
                    ("Strg+P", "Posteingang für die aktuelle Akte erfassen"),
                    ("Strg+R", "Rechner starten"),
                    ("Strg+S", "Aktensuche nach Rubrum öffnen"),
                    ("Strg+T", "Aktenbuchhaltung (AktenBH) für die aktuelle Akte starten"),
                    ("Strg+W", "Wiedervorlagen & Fristen für die aktuelle Akte öffnen"),
                    ("Strg+X", "SokoIur Akte beenden"),
                ],
            ),
            (
                "Dateiliste (Dokumente / Cloud / beA)",
                [
                    ("Enter / Num-Enter", "Ausgewählte Datei oder Notiz öffnen"),
                    ("Doppelklick links", "Ausgewählte Datei/Notiz öffnen bzw. in Unterordner wechseln"),
                    ("Entf (Delete)", "Ausgewählte Datei in den Papierkorb verschieben"),
                    ("Rechtsklick", "Kontextmenü für ausgewählte Datei oder ausgewählten Ordner öffnen"),
                ],
            ),
            (
                "Fristen- & Wiedervorlagen-Dialog",
                [
                    ("Alt+A / Alt+P / Alt+N / Alt+S / Alt+V / Alt+W / Alt+Z", "Schnellauswahl des WV-/Fristtyps anhand des Anfangsbuchstabens"),
                    ("Enter", "Eintrag speichern"),
                    ("Esc", "Dialog abbrechen / schließen"),
                ],
            ),
            (
                "Notizen-Übersicht, Eingang & Markdown-Editor",
                [
                    ("Strg+E", "In Notizen-Übersicht: Notiz bearbeiten; im Markdown-Editor: Ansicht/Bearbeiten umschalten"),
                    ("Strg+F", "Suchdialog in Notiz, Vorschau oder Notiz-Eingang öffnen"),
                    ("Alt+S", "Notiz im Markdown-Editor speichern und weiterbearbeiten"),
                    ("Strg+S", "Notiz im Markdown-Editor speichern und schließen (OK)"),
                    ("Strg+P", "Notiz im Markdown-Editor drucken"),
                    ("Esc", "Dialog bzw. Markdown-Editor schließen"),
                ],
            ),
            (
                "Allgemeine Dialoge",
                [
                    ("Enter", "Dialog bestätigen / Aktion ausführen"),
                    ("Esc", "Dialog abbrechen / schließen"),
                ],
            ),
        ]

        dlg = tk.Toplevel(self.root)
        dlg.title("Tastaturkürzel – SokoIur Akte")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 780, 540)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(2, weight=1)

        ttk.Label(
            frm,
            text="Übersicht aller Tastenkürzel in SokoIur Akte und ihren Dialogen:",
            font=self._schrift_fuer_bereich("kopf", extra_weight="bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))

        filter_bar = ttk.Frame(frm)
        filter_bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        filter_bar.columnconfigure(1, weight=1)
        v_filter = tk.StringVar(value="")
        ttk.Label(filter_bar, text="Filter:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ent_filter = ttk.Entry(filter_bar, textvariable=v_filter)
        ent_filter.grid(row=0, column=1, sticky="ew", padx=(0, 6))
        ttk.Button(filter_bar, text="Leeren", command=lambda: v_filter.set("")).grid(row=0, column=2, sticky="e")

        cols = ("bereich", "kuerzel", "funktion")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="browse")
        tree.heading("bereich", text="Bereich")
        tree.heading("kuerzel", text="Tastenkürzel")
        tree.heading("funktion", text="Funktion")
        tree.column("bereich", width=215, anchor="w")
        tree.column("kuerzel", width=185, anchor="w")
        tree.column("funktion", width=340, anchor="w")

        sb_y = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb_y.set)
        tree.grid(row=2, column=0, sticky="nsew")
        sb_y.grid(row=2, column=1, sticky="ns")

        def _alle_zeilen() -> list[tuple[str, str, str]]:
            zeilen: list[tuple[str, str, str]] = []
            for bereich, eintraege in kuerzel_gruppen:
                for kuerzel, funktion in eintraege:
                    zeilen.append((bereich, kuerzel, funktion))
            return zeilen

        def _fuellen_tabelle(*_args) -> None:
            q = (v_filter.get() or "").strip().lower()
            for iid in tree.get_children():
                tree.delete(iid)
            for idx, (bereich, kuerzel, funktion) in enumerate(_alle_zeilen()):
                if q and q not in bereich.lower() and q not in kuerzel.lower() and q not in funktion.lower():
                    continue
                tree.insert("", tk.END, iid=str(idx), values=(bereich, kuerzel, funktion))
            children = tree.get_children()
            if children:
                tree.selection_set(children[0])
                tree.focus(children[0])

        def _text_formatieren() -> str:
            q = (v_filter.get() or "").strip().lower()
            bloecke: list[str] = ["SokoIur Akte – Tastaturkürzel", "=" * 30]
            for bereich, eintraege in kuerzel_gruppen:
                treffer = [
                    (k, f)
                    for k, f in eintraege
                    if not q or q in bereich.lower() or q in k.lower() or q in f.lower()
                ]
                if not treffer:
                    continue
                bloecke.append(f"\n[{bereich}]")
                for k, f in treffer:
                    bloecke.append(f"  {k:<46} -> {f}")
            return "\n".join(bloecke)

        def _in_zwischenablage() -> None:
            self._kopiere_in_zwischenablage(_text_formatieren(), "Tastaturkürzel in die Zwischenablage kopiert.")

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn_bar, text="In Zwischenablage kopieren", command=_in_zwischenablage).pack(side=tk.LEFT)
        ttk.Button(btn_bar, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)

        v_filter.trace_add("write", _fuellen_tabelle)
        _fuellen_tabelle()
        ent_filter.focus_set()
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_info(self) -> None:
        messagebox.showinfo("Info", f"SokoIur Akte V{self.version}", parent=self.root)

    def _aktiver_beteiligter_aus_baum(self) -> BeteiligterEintrag | None:
        if self.aktuelle_akte is None or not self.aktueller_knoten.startswith("BET_"):
            return None
        _, kat, slot_str = self.aktueller_knoten.split("_", 2)
        slot = int(slot_str)
        return next((b for b in self.aktuelle_akte.beteiligte.get(kat, []) if b.slot == slot), None)

    def _mailto_oder_client_oeffnen(self, empfaenger: str, betreff: str, body: str) -> None:
        empf_teile = [p.strip() for p in re.split(r"[;,]", empfaenger or "") if p.strip()]
        body_norm = (body or "").replace("\r\n", "\n")
        mailto_url = f"mailto:{urllib.parse.quote(','.join(empf_teile), safe='@,')}?subject={urllib.parse.quote(betreff or '', safe='')}&body={urllib.parse.quote(body_norm, safe='')}"
        webbrowser.open(mailto_url)

    def _waehle_email_adressen_dialog(
        self,
        eintraege: list[tuple[str, str, str]],
        titel_kontext: str = "",
    ) -> str | None:
        """Auswahldialog bei mehreren E-Mailadressen (Einzelauswahl oder mehrere mit ';' verbunden)."""
        if not eintraege:
            return ""
        if len(eintraege) == 1:
            return eintraege[0][1]

        dlg = tk.Toplevel(self.root)
        dlg.title(f"E-Mail-Adresse auswählen{f' – {titel_kontext}' if titel_kontext else ''}")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 620, 320)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        ttk.Label(
            frm,
            text="Mehrere E-Mailadressen gefunden. Nummer eingeben (z. B. 1 oder 1;2) oder Zeilen markieren:",
            font=self._schrift_fuer_bereich("ui", extra_weight="bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))

        cols = ("nr", "adresse", "art", "quelle")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="extended", height=6)
        tree.heading("nr", text="#")
        tree.heading("adresse", text="E-Mailadresse")
        tree.heading("art", text="Art")
        tree.heading("quelle", text="Beteiligter")
        tree.column("nr", width=42, anchor="e")
        tree.column("adresse", width=270, anchor="w")
        tree.column("art", width=110, anchor="w")
        tree.column("quelle", width=155, anchor="w")

        for idx, (art, addr, quelle) in enumerate(eintraege, start=1):
            tree.insert("", tk.END, iid=str(idx), values=(idx, addr, art, quelle))
        tree.selection_set("1")
        tree.focus("1")

        sb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.grid(row=1, column=0, sticky="nsew")
        sb.grid(row=1, column=1, sticky="ns")

        quick_frm = ttk.Frame(frm)
        quick_frm.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 4))
        quick_frm.columnconfigure(1, weight=1)
        ttk.Label(quick_frm, text="Nummer(n):").grid(row=0, column=0, sticky="w", padx=(0, 6))
        v_num = tk.StringVar(value="1")
        ent_num = ttk.Entry(quick_frm, textvariable=v_num, width=20)
        ent_num.grid(row=0, column=1, sticky="w")

        ergebnis: dict[str, str | None] = {"val": None}

        def _aus_nummern_parsen(raw: str) -> list[str]:
            from si_core.email_vorlagen import normalisiere_empfaenger_semikolon

            teile = [t.strip() for t in re.split(r"[;,\s]+", raw or "") if t.strip()]
            gew: list[str] = []
            for t in teile:
                if t.isdigit():
                    idx = int(t)
                    if 1 <= idx <= len(eintraege):
                        gew.append(eintraege[idx - 1][1])
            return [normalisiere_empfaenger_semikolon(gew)] if gew else []

        def _uebernehmen_auswahl(_e=None) -> None:
            from si_core.email_vorlagen import normalisiere_empfaenger_semikolon

            raw_num = (v_num.get() or "").strip()
            if raw_num and raw_num != "1":
                parsed = _aus_nummern_parsen(raw_num)
                if parsed and parsed[0]:
                    ergebnis["val"] = parsed[0]
                    dlg.destroy()
                    return
            sel = tree.selection()
            if sel:
                addrs = [str(tree.item(iid, "values")[1]).strip() for iid in sel]
                ergebnis["val"] = normalisiere_empfaenger_semikolon(addrs)
                dlg.destroy()
                return
            ergebnis["val"] = eintraege[0][1]
            dlg.destroy()

        def _alle_uebernehmen() -> None:
            from si_core.email_vorlagen import normalisiere_empfaenger_semikolon

            ergebnis["val"] = normalisiere_empfaenger_semikolon([addr for _, addr, _ in eintraege])
            dlg.destroy()

        def _abbrechen(_e=None) -> None:
            ergebnis["val"] = None
            dlg.destroy()

        btn_frm = ttk.Frame(frm)
        btn_frm.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn_frm, text="Auswahl übernehmen", command=_uebernehmen_auswahl).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_frm, text="Alle übernehmen (;)", command=_alle_uebernehmen).pack(side=tk.LEFT)
        ttk.Button(btn_frm, text="Abbrechen", command=_abbrechen).pack(side=tk.RIGHT)

        def _on_num_change(*_args) -> None:
            raw = (v_num.get() or "").strip()
            if not raw:
                return
            ids = [t.strip() for t in re.split(r"[;,\s]+", raw) if t.strip() in tree.get_children()]
            if ids:
                tree.selection_set(ids)

        v_num.trace_add("write", _on_num_change)
        tree.bind("<Double-1>", _uebernehmen_auswahl)
        dlg.bind("<Return>", _uebernehmen_auswahl)
        dlg.bind("<Escape>", _abbrechen)
        dlg.protocol("WM_DELETE_WINDOW", _abbrechen)
        ent_num.focus_set()
        ent_num.select_range(0, tk.END)
        self.root.wait_window(dlg)
        return ergebnis["val"]

    def dialog_email_vorlagen_editor(
        self,
        vorauswahl_titel: str | None = None,
        empfaenger_email: str = "",
        adresse_daten: dict[str, Any] | None = None,
    ) -> None:
        from tkinter import simpledialog
        from si_core.email_vorlagen import baue_mailto_url, bereite_email_text_auf, normalisiere_empfaenger_semikolon

        vorlagen = self.service.email_vorlagen_laden()
        dlg = tk.Toplevel(self.root)
        dlg.title("E-Mail-Textvorlagen verwalten")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 1120, 640)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(2, weight=1)

        namen_liste = list(vorlagen.keys())
        start_titel = vorauswahl_titel if vorauswahl_titel in vorlagen else (namen_liste[0] if namen_liste else "Standardanschreiben")
        v_vorlage = tk.StringVar(value=start_titel)
        v_betreff = tk.StringVar(value=vorlagen.get(start_titel, {}).get("betreff", ""))
        v_empf = tk.StringVar(value=normalisiere_empfaenger_semikolon(empfaenger_email or ""))
        aktueller_key = {"name": start_titel}

        akte = getattr(self, "aktuelle_akte", None)
        bet = self._aktiver_beteiligter_aus_baum() if hasattr(self, "_aktiver_beteiligter_aus_baum") else None
        adr = adresse_daten if adresse_daten is not None else (bet.adresse_daten if bet else {})

        def _cloud_werte() -> tuple[str, str]:
            if akte is None:
                return "", ""
            try:
                jahr, nr = split_aktenzeichen(akte.az)
                from si_core import lade_akten_cloud_zugang
                cz = lade_akten_cloud_zugang(self.cfg.effektives_netz_verzeichnis, jahr, nr)
                link = (cz.mandant_url or cz.nutzer_akte_url or cz.basis_url or "").strip()
                pw = (cz.mandant_passwort or "").strip()
                return link, pw
            except Exception:
                return "", ""

        def _apply_vars(raw_text: str) -> str:
            cloud_link, cloud_pw = _cloud_werte()
            return bereite_email_text_auf(
                raw_text,
                adr,
                az=akte.az if akte else "",
                rubrum=akte.rubrum if akte else "",
                referat=akte.referat if akte else "",
                sachbearbeiter=akte.sachbearbeiter if akte else "",
                sachbearbeiter_kuerzel=akte.sachbearbeiter_kuerzel if akte else "",
                rolle=bet.rolle if bet else "",
                zeichen=bet.zeichen if bet else "",
                fremdes_rubrum=bet.fremdes_rubrum if bet else "",
                kategorie=bet.kategorie if bet else "",
                cloud_link=cloud_link,
                cloud_passwort=cloud_pw,
            )

        top_bar = ttk.Frame(frm)
        top_bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        top_bar.columnconfigure(1, weight=1)
        ttk.Label(top_bar, text="Vorlage:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        cb_vorlage = ttk.Combobox(top_bar, textvariable=v_vorlage, values=namen_liste, state="readonly")
        cb_vorlage.grid(row=0, column=1, sticky="ew", padx=(0, 6))

        meta_bar = ttk.Frame(frm)
        meta_bar.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        meta_bar.columnconfigure(1, weight=1)
        meta_bar.columnconfigure(3, weight=1)
        ttk.Label(meta_bar, text="Betreff:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Entry(meta_bar, textvariable=v_betreff).grid(row=0, column=1, sticky="ew", padx=(0, 10))
        ttk.Label(meta_bar, text="Empfänger:").grid(row=0, column=2, sticky="w", padx=(0, 6))
        ttk.Entry(meta_bar, textvariable=v_empf).grid(row=0, column=3, sticky="ew")

        pane = ttk.PanedWindow(frm, orient=tk.HORIZONTAL)
        pane.grid(row=2, column=0, sticky="nsew")

        left_split = ttk.Frame(pane)
        left_split.columnconfigure(1, weight=1)
        left_split.rowconfigure(1, weight=1)

        quick_sel = ttk.Frame(left_split)
        quick_sel.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        quick_sel.columnconfigure(1, weight=1)
        ttk.Label(quick_sel, text="Nr. wählen:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        v_tpl_nr = tk.StringVar(value="")
        ent_tpl_nr = ttk.Entry(quick_sel, textvariable=v_tpl_nr, width=8)
        ent_tpl_nr.grid(row=0, column=1, sticky="w")
        ttk.Label(quick_sel, text="Vorlagenliste (Klick / Doppelklick / Enter bei Nr.):", foreground="#475569").grid(
            row=0, column=2, sticky="e"
        )

        tpl_tree = ttk.Treeview(left_split, columns=("nr", "titel"), show="headings", selectmode="browse", height=14)
        tpl_tree.heading("nr", text="#")
        tpl_tree.heading("titel", text="Vorlage")
        tpl_tree.column("nr", width=40, anchor="e", stretch=False)
        tpl_tree.column("titel", width=230, anchor="w")
        sb_tpl = ttk.Scrollbar(left_split, orient=tk.VERTICAL, command=tpl_tree.yview)
        tpl_tree.configure(yscrollcommand=sb_tpl.set)
        tpl_tree.grid(row=1, column=0, sticky="ns", padx=(0, 6))
        sb_tpl.grid(row=1, column=0, sticky="nse", padx=(0, 6))

        left_nb = ttk.Notebook(left_split)
        left_nb.grid(row=1, column=1, sticky="nsew")

        vorschau_tab = ttk.Frame(left_nb)
        vorschau_tab.columnconfigure(0, weight=1)
        vorschau_tab.rowconfigure(1, weight=1)
        v_vorschau_betreff = tk.StringVar(value="")
        ttk.Label(vorschau_tab, textvariable=v_vorschau_betreff, font=self._schrift_fuer_bereich("detail", extra_weight="bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(4, 6)
        )
        txt_vorschau = tk.Text(vorschau_tab, wrap="word", font=self._schrift_fuer_bereich("detail"), height=14, state="disabled", background="#f8fafc")
        sb_pr = ttk.Scrollbar(vorschau_tab, orient=tk.VERTICAL, command=txt_vorschau.yview)
        txt_vorschau.configure(yscrollcommand=sb_pr.set)
        txt_vorschau.grid(row=1, column=0, sticky="nsew")
        sb_pr.grid(row=1, column=1, sticky="ns")
        left_nb.add(vorschau_tab, text="Vorschau (aufgelöst)")

        editor_tab = ttk.Frame(left_nb)
        editor_tab.columnconfigure(0, weight=1)
        editor_tab.rowconfigure(0, weight=1)
        txt_editor = tk.Text(editor_tab, wrap="word", font=self._schrift_fuer_bereich("detail"), height=14, undo=True)
        sb_ed = ttk.Scrollbar(editor_tab, orient=tk.VERTICAL, command=txt_editor.yview)
        txt_editor.configure(yscrollcommand=sb_ed.set)
        txt_editor.grid(row=0, column=0, sticky="nsew")
        sb_ed.grid(row=0, column=1, sticky="ns")
        left_nb.add(editor_tab, text="Vorlage bearbeiten")

        pane.add(left_split, weight=4)

        var_lf = ttk.LabelFrame(pane, text="Variablen (Doppelklick zum Einfügen)", padding=6)
        var_lf.columnconfigure(0, weight=1)
        var_lf.rowconfigure(1, weight=1)
        v_var_filter = tk.StringVar(value="")
        ttk.Entry(var_lf, textvariable=v_var_filter).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))

        var_katalog = [
            ("{anrede}", "Briefanrede"),
            ("{name}", "Nachname"),
            ("{vorname}", "Vorname"),
            ("{titel}", "Titel"),
            ("{ganzer_name}", "Titel + Vorname + Name"),
            ("{rolle}", "Beteiligten-Rolle"),
            ("{zeichen}", "Fremdes Aktenzeichen"),
            ("{fremdes_rubrum}", "Fremdes Rubrum"),
            ("{kategorie}", "Beteiligten-Kategorie"),
            ("{az}", "Aktenzeichen"),
            ("{az_jahr}", "AZ-Jahr"),
            ("{az_nr}", "AZ-Nummer"),
            ("{rubrum}", "Rubrum"),
            ("{referat}", "Referat"),
            ("{sachbearbeiter}", "Sachbearbeiter"),
            ("{sachbearbeiter_kuerzel}", "SB-Kürzel"),
            ("{datum}", "Aktuelles Datum"),
            ("{cloudlink}", "Cloud-Link"),
            ("{cloudpasswort}", "Cloud-Passwort"),
        ]
        tree_var = ttk.Treeview(var_lf, columns=("var", "desc"), show="headings", selectmode="browse", height=16)
        tree_var.heading("var", text="Variable")
        tree_var.heading("desc", text="Bedeutung")
        tree_var.column("var", width=155, anchor="w")
        tree_var.column("desc", width=155, anchor="w")
        sb_var = ttk.Scrollbar(var_lf, orient=tk.VERTICAL, command=tree_var.yview)
        tree_var.configure(yscrollcommand=sb_var.set)
        tree_var.grid(row=1, column=0, sticky="nsew")
        sb_var.grid(row=1, column=1, sticky="ns")

        def _fuellen_variablen(*_args) -> None:
            q = (v_var_filter.get() or "").strip().lower()
            tree_var.delete(*tree_var.get_children())
            for idx_v, (ph, desc) in enumerate(var_katalog):
                if q and q not in ph.lower() and q not in desc.lower():
                    continue
                tree_var.insert("", tk.END, iid=f"v_{idx_v}", values=(ph, desc))

        def _aktualisiere_vorschau(*_args) -> None:
            subj_res = _apply_vars(v_betreff.get().strip())
            body_res = _apply_vars(txt_editor.get("1.0", tk.END).rstrip("\n"))
            v_vorschau_betreff.set(f"Betreff: {subj_res}")
            txt_vorschau.configure(state="normal")
            txt_vorschau.delete("1.0", tk.END)
            txt_vorschau.insert("1.0", body_res)
            txt_vorschau.configure(state="disabled")

        def _var_einfuegen(_e=None) -> None:
            sel = tree_var.selection()
            if not sel:
                return
            vals = tree_var.item(sel[0], "values")
            if not vals:
                return
            left_nb.select(editor_tab)
            txt_editor.insert(tk.INSERT, str(vals[0]))
            txt_editor.focus_set()
            _aktualisiere_vorschau()

        tree_var.bind("<Double-1>", _var_einfuegen)
        v_var_filter.trace_add("write", _fuellen_variablen)
        ttk.Button(var_lf, text="Variable einfügen", command=_var_einfuegen).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        _fuellen_variablen()
        pane.add(var_lf, weight=2)

        def _fuellen_vorlagen_liste(select_titel: str = "") -> None:
            tpl_tree.delete(*tpl_tree.get_children())
            keys = list(vorlagen.keys())
            cb_vorlage["values"] = keys
            target_iid = ""
            for idx, t in enumerate(keys, start=1):
                iid = str(idx)
                tpl_tree.insert("", tk.END, iid=iid, values=(idx, t))
                if select_titel and t == select_titel:
                    target_iid = iid
            if target_iid:
                tpl_tree.selection_set(target_iid)
                tpl_tree.focus(target_iid)
                tpl_tree.see(target_iid)

        def _lade_in_editor(titel_key: str) -> None:
            aktueller_key["name"] = titel_key
            v_vorlage.set(titel_key)
            eintrag = vorlagen.get(titel_key, {"betreff": "", "text": ""})
            v_betreff.set(eintrag.get("betreff", ""))
            txt_editor.delete("1.0", tk.END)
            txt_editor.insert("1.0", eintrag.get("text", ""))
            _fuellen_vorlagen_liste(select_titel=titel_key)
            _aktualisiere_vorschau()

        def _sichere_aktuellen_stand() -> None:
            akt_titel = (aktueller_key["name"] or v_vorlage.get() or "").strip()
            if akt_titel:
                vorlagen[akt_titel] = {
                    "betreff": v_betreff.get().strip(),
                    "text": txt_editor.get("1.0", tk.END).rstrip("\n"),
                }

        def _neue_vorlage() -> None:
            _sichere_aktuellen_stand()
            neu_name = simpledialog.askstring("Neue E-Mail-Vorlage", "Name der neuen Vorlage:", parent=dlg)
            if not neu_name:
                return
            clean = neu_name.strip()
            if not clean:
                return
            if clean not in vorlagen:
                vorlagen[clean] = {"betreff": "Akte {az} – {rubrum}", "text": "{anrede},\n\n"}
            _lade_in_editor(clean)

        def _umbenennen_vorlage() -> None:
            _sichere_aktuellen_stand()
            alt = aktueller_key["name"]
            if alt not in vorlagen:
                return
            neu_name = simpledialog.askstring("Vorlage umbenennen", "Neuer Name:", initialvalue=alt, parent=dlg)
            if not neu_name:
                return
            clean = neu_name.strip()
            if not clean or clean == alt:
                return
            vorlagen[clean] = vorlagen.pop(alt)
            _lade_in_editor(clean)

        def _loeschen_vorlage() -> None:
            alt = aktueller_key["name"]
            if len(vorlagen) <= 1:
                messagebox.showwarning("Hinweis", "Mindestens eine Vorlage muss erhalten bleiben.", parent=dlg)
                return
            if not messagebox.askyesno("Vorlage löschen", f"Vorlage '{alt}' wirklich löschen?", parent=dlg):
                return
            vorlagen.pop(alt, None)
            ziel = list(vorlagen.keys())[0]
            _lade_in_editor(ziel)

        def _on_tpl_tree_select(_e=None) -> None:
            sel = tpl_tree.selection()
            if not sel:
                return
            vals = tpl_tree.item(sel[0], "values")
            if len(vals) >= 2:
                titel_sel = str(vals[1])
                if titel_sel != aktueller_key["name"]:
                    _sichere_aktuellen_stand()
                    _lade_in_editor(titel_sel)

        def _on_tpl_nr_enter(_e=None) -> None:
            raw = (v_tpl_nr.get() or "").strip()
            if raw.isdigit():
                idx = int(raw)
                keys = list(vorlagen.keys())
                if 1 <= idx <= len(keys):
                    _sichere_aktuellen_stand()
                    _lade_in_editor(keys[idx - 1])
                    v_tpl_nr.set("")

        ttk.Button(top_bar, text="Neu", command=_neue_vorlage).grid(row=0, column=2, padx=(0, 4))
        ttk.Button(top_bar, text="Umbenennen", command=_umbenennen_vorlage).grid(row=0, column=3, padx=(0, 4))
        ttk.Button(top_bar, text="Löschen", command=_loeschen_vorlage).grid(row=0, column=4)

        _lade_in_editor(v_vorlage.get())
        left_nb.select(vorschau_tab)
        v_betreff.trace_add("write", _aktualisiere_vorschau)
        txt_editor.bind("<<Modified>>", lambda _e: (txt_editor.edit_modified(False), _aktualisiere_vorschau()), add="+")
        left_nb.bind("<<NotebookTabChanged>>", lambda _e: _aktualisiere_vorschau())
        tpl_tree.bind("<<TreeviewSelect>>", _on_tpl_tree_select)
        ent_tpl_nr.bind("<Return>", _on_tpl_nr_enter)

        def _speichern_nur() -> None:
            _sichere_aktuellen_stand()
            gespeichert = self.service.email_vorlagen_speichern(vorlagen)
            self.var_status.set(f"E-Mail-Vorlagen gespeichert in: {gespeichert}")

        def _speichern_und_schliessen() -> None:
            _speichern_nur()
            dlg.destroy()

        def _in_mail_client_uebernehmen() -> None:
            _speichern_nur()
            subj = _apply_vars(v_betreff.get().strip())
            body = _apply_vars(txt_editor.get("1.0", tk.END).rstrip("\n"))
            empf = normalisiere_empfaenger_semikolon(v_empf.get().strip())
            if empf:
                webbrowser.open(baue_mailto_url(empf, subj, body))
            else:
                self._kopiere_in_zwischenablage(f"Betreff: {subj}\n\n{body}", "E-Mail-Text in Zwischenablage kopiert.")
            dlg.destroy()

        cb_vorlage.bind("<<ComboboxSelected>>", lambda _e: (_sichere_aktuellen_stand(), _lade_in_editor(v_vorlage.get().strip())))
        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        def _waehle_vorlage_per_index(idx_1_based: int) -> str:
            keys = list(vorlagen.keys())
            if 1 <= idx_1_based <= len(keys):
                _sichere_aktuellen_stand()
                _lade_in_editor(keys[idx_1_based - 1])
                left_nb.select(vorschau_tab)
            return "break"

        def _on_dlg_alt_keypress(event: tk.Event) -> str | None:
            if event.widget.winfo_toplevel() is not dlg:
                return None
            # Windows/Tkinter Alt-Maske: Mod1 (0x20000) oder Alt-Bit (0x8)
            alt_aktiv = bool((event.state & 0x20000) or (event.state & 0x8))
            if not alt_aktiv:
                return None
            ks = (event.keysym or "").lower()
            ch = (event.char or "").strip()
            digit_map = {
                "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8, "9": 9,
                "kp_1": 1, "kp_2": 2, "kp_3": 3, "kp_4": 4, "kp_5": 5,
                "kp_6": 6, "kp_7": 7, "kp_8": 8, "kp_9": 9,
            }
            idx_val = digit_map.get(ks) or (int(ch) if (len(ch) == 1 and ch in "123456789") else 0)
            if 1 <= idx_val <= 9:
                return _waehle_vorlage_per_index(idx_val)
            return None

        for _d in range(1, 10):
            dlg.bind(f"<Alt-{_d}>", lambda _e, n=_d: _waehle_vorlage_per_index(n))
            dlg.bind(f"<Alt-Key-{_d}>", lambda _e, n=_d: _waehle_vorlage_per_index(n))
            dlg.bind(f"<Alt-KP_{_d}>", lambda _e, n=_d: _waehle_vorlage_per_index(n))
        dlg.bind("<KeyPress>", _on_dlg_alt_keypress, add="+")
        dlg.after(10, lambda: (dlg.focus_force(), tpl_tree.focus_set()))

        def _on_dlg_enter(event: tk.Event) -> str | None:
            w = event.widget
            if w is ent_tpl_nr:
                _on_tpl_nr_enter(event)
                return "break"
            if isinstance(w, tk.Text):
                return None
            _in_mail_client_uebernehmen()
            return "break"

        dlg.bind("<Return>", _on_dlg_enter)
        dlg.bind("<KP_Enter>", _on_dlg_enter)

        ttk.Button(btn_bar, text="Speichern", command=_speichern_nur).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Speichern & Schließen", command=_speichern_und_schliessen).pack(side=tk.LEFT, padx=(0, 6))
        btn_senden = tk.Button(
            btn_bar,
            text="E-Mail senden",
            bg="#dcfce7",
            activebackground="#bbf7d0",
            fg="#14532d",
            activeforeground="#14532d",
            relief=tk.RAISED,
            bd=1,
            padx=10,
            pady=2,
            command=_in_mail_client_uebernehmen,
        )
        btn_senden.pack(side=tk.LEFT)
        ttk.Button(btn_bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_email_an_beteiligten(self, beteiligter: BeteiligterEintrag | None = None) -> None:
        from si_core.email_vorlagen import normalisiere_empfaenger_semikolon

        if self.aktuelle_akte is None:
            return
        bet = beteiligter or self._aktiver_beteiligter_aus_baum()
        if bet is not None:
            emails = self.service.ermittle_beteiligten_emails(bet)
            eintraege = [(art, addr, f"{bet.kategorie} #{bet.slot}") for art, addr in emails]
            if len(eintraege) > 1:
                wahl = self._waehle_email_adressen_dialog(eintraege, titel_kontext=f"{bet.kategorie} #{bet.slot}")
                if wahl is None:
                    return
                addr = wahl
            else:
                addr = eintraege[0][1] if eintraege else ""
            self.dialog_email_vorlagen_editor(
                vorauswahl_titel="Standardanschreiben",
                empfaenger_email=normalisiere_empfaenger_semikolon(addr),
                adresse_daten=bet.adresse_daten,
            )
            return

        akte_emails = self.service.ermittle_akten_emails(self.aktuelle_akte)
        if len(akte_emails) > 1:
            wahl = self._waehle_email_adressen_dialog(akte_emails, titel_kontext=f"Akte {self.aktuelle_akte.az}")
            if wahl is None:
                return
            addr = wahl
        else:
            addr = akte_emails[0][1] if akte_emails else ""
        self.dialog_email_vorlagen_editor(
            vorauswahl_titel="Standardanschreiben",
            empfaenger_email=normalisiere_empfaenger_semikolon(addr),
            adresse_daten={},
        )

    def dialog_offline_postgres_umschalten(self) -> None:
        from si_core import lese_aktiven_db_modus
        aktuell = lese_aktiven_db_modus(self.siu)
        ziel_modus = "offline" if aktuell == "network" else "network"
        ok, msg, neu_cfg, neu_db_cfg = wechsle_offline_online_mit_retry(self.siu, ziel_modus, fallback_db_cfg=self.db_cfg)
        if ok and neu_cfg is not None and neu_db_cfg is not None:
            self.service.konfiguration_neu_anwenden(neu_cfg, neu_db_cfg)
            self.cfg = self.service.cfg
            self.db_cfg = self.service.db_cfg
            self.wv_repo = WiedervorlagenRepository(self.siu, self.db_cfg, self.fristen_cfg, nur_postgres=True)
            self._aktualisiere_status(force_check=True)
            self._ansicht_aktualisieren()

    def _frage_datenkonflikt_loesung(self, konflikt) -> str:
        return "remote"

    def dialog_postgres_sync(self) -> None:
        ergebnis = synchronisiere_beide_postgres_datenbanken(self.siu, self.db_cfg, conflict_resolver=self._frage_datenkonflikt_loesung)
        messagebox.showinfo("Postgres Sync", str(ergebnis), parent=self.root)
