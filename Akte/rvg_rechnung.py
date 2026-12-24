# -*- coding: utf-8 -*-
"""Entwurfs-, RTF- und eRech-Uebergabe-/Buchungslogik fuer SI RVG."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import tkinter as tk
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tkinter import filedialog, ttk
from typing import TYPE_CHECKING, Any

from si_core import (
    buche_erstellte_erechnung_postgres,
    buche_rechnung_ohne_nr_postgres,
    detect_and_decode,
    ermittle_erech_profile,
    format_leistungszeitraum_pipe,
    lese_erech_rueckgabe_json,
    parse_datum_flexibel,
    parse_leistungszeitraum_datum,
    pruefe_zugferd_erstellt,
    read_ini_safe,
    reserviere_naechste_rechnungsnummer,
    schreibe_erech_transfer_csv,
    sync_pending_aktenkonto_to_postgres,
    write_ini_cp1252,
    write_text_cp1252,
)
from rvg_dialoge import frage_leistungszeitraum_zentriert
from rvg_katalog import finde_erech_exe, fmt2, r2

if TYPE_CHECKING:
    from rvg import SiRvgApp


def entwurf_speichern(app: SiRvgApp) -> None:
    az = app.akte_daten.get("az", "")
    if "/" not in az:
        return
    vorgabe = f"RE{datetime.now().strftime('%Y%m%d')}"
    bez = app._frage_text_zentriert(
        "Rechnungsentwurf speichern",
        "Bitte geben Sie eine Rechnungsbezeichnung ein.\nExistiert diese schon, wird eine bestehende Zwischenspeicherung ueberschrieben!",
        initial=vorgabe,
    )
    if not bez:
        return
    sauber = "".join(c for c in bez.strip() if c not in r'\/%$§"!*').strip() or vorgabe
    ziel_dir = app._akten_daten_ordner(az)
    ziel_dir.mkdir(parents=True, exist_ok=True)
    sur_path = ziel_dir / f"{sauber}.sur"
    lines = [";".join(r[:7]) for r in app.positionen]
    write_text_cp1252(sur_path, "\n".join(lines))
    app._msg_info("Gespeichert", f"Entwurf gespeichert:\n{sur_path}", kind="info")


def entwurf_laden(app: SiRvgApp) -> None:
    az = app.akte_daten.get("az", "")
    if "/" not in az:
        return
    start_dir = app._akten_daten_ordner(az)
    wahl = filedialog.askopenfilename(
        title="Bitte eine Rechnungsdatei waehlen",
        initialdir=str(start_dir) if start_dir.exists() else None,
        filetypes=[("SokoIur Rechnung (*.sur)", "*.sur")],
        parent=app.root,
    )
    if not wahl:
        return
    txt, _ = detect_and_decode(Path(wahl).read_bytes())
    geladene: list[list[str]] = []
    for line in txt.splitlines():
        if not line.strip():
            continue
        parts = line.split(";")
        if len(parts) > 7:
            extra = len(parts) - 7
            bez_merged = ";".join(parts[: extra + 1])
            parts = [bez_merged] + parts[extra + 1 :]
        while len(parts) < 7:
            parts.append("")
        geladene.append(parts[:7])
    app.positionen = geladene
    app._summen_neu_berechnen()
    app._liste_rendern()


def in_zwischenablage_kopieren(app: SiRvgApp) -> None:
    html_rows = [
        "<tr><td align='left'><i>...</i></td><td align='right'><i>Wert</i></td><td align='right'><i>Anz.</i></td>"
        "<td align='right'><i>Gebuehren</i></td><td align='right'><i>Auslagen</i></td><td align='right'><i>USt %</i></td>"
        "<td align='right'><i>USt</i></td></tr>"
    ]
    for r in app.positionen:
        vals = (r + [""] * 7)[:7]
        html_rows.append(
            f"<tr><td align='left'>{vals[0]}</td><td align='right'>{vals[1]}</td><td align='right'>{vals[2]}</td>"
            f"<td align='right'>{vals[3]}</td><td align='right'>{vals[4]}</td><td align='right'>{vals[5]}</td>"
            f"<td align='right'>{vals[6]}</td></tr>"
        )
    html_doc = (
        "<html><head><meta charset='utf-8'></head><body>"
        f"<table cellpadding='3' border='0' id='thisTable'>{''.join(html_rows)}</table><hr>"
        f"<p><b>Zwischensumme:</b> Gebuehren {fmt2(app.summe_gebuehren).replace('.', ',')} € | "
        f"Auslagen {fmt2(app.summe_auslagen).replace('.', ',')} € | "
        f"USt {fmt2(app.summe_ust).replace('.', ',')} €</p>"
        f"<p><u><b>Rechnungsbetrag: {fmt2(app.summe_gesamt).replace('.', ',')} €</b></u></p>"
        "</body></html>"
    )
    app.root.clipboard_clear()
    app.root.clipboard_append(html_doc)
    app.root.update()
    app._msg_info("Rechnung in Zwischenablage kopiert", "Die Rechnung wurde in die Zwischenablage kopiert.", kind="info")


def rechnung_ohne_nr_erstellen(app: SiRvgApp) -> None:
    if not app.positionen:
        app._msg_info("Keine Positionen", "Bitte erfassen Sie zuerst Gebuehren-/Auslagenpositionen.", kind="warn")
        return

    az = app.akte_daten.get("az", "")
    if "/" not in az:
        return
    j, n = az.split("/", 1)
    j_s, n_s = j.strip(), n.strip()

    raw_name = app._frage_text_zentriert(
        "Name fuer Rechnung",
        "Bitte geben Sie einen Namen fuer die zu erstellende Rechnung ein, z.B. KFA oder Mdt.",
        initial="KFA",
    )
    if not raw_name:
        return
    clean_name = "".join(c for c in raw_name.strip() if c not in r'\/%$§"!*').strip() or "KFA"

    netz = app._effektiver_netzpfad()
    netz_siu = netz / "netz.siu"
    cp_netz = read_ini_safe(netz_siu)
    nr_int = (
        int(cp_netz["Schreiben"]["LetzteNr"]) + 1
        if cp_netz.has_section("Schreiben") and str(cp_netz["Schreiben"].get("LetzteNr", "")).isdigit()
        else 2
    )
    if not cp_netz.has_section("Schreiben"):
        cp_netz.add_section("Schreiben")
    cp_netz.set("Schreiben", "LetzteNr", str(nr_int))
    if app._ist_netz_online():
        write_ini_cp1252(netz_siu, cp_netz)

    hex_nr = f"{nr_int:X}"
    dateiname = f"Rechnung-{clean_name}-o{hex_nr}.rtf"
    bemerkung = (
        app._frage_text_zentriert(
            "Bemerkung",
            "Hier koennen Sie eine Bemerkung zu der zu erstellenden Rechnung eingeben",
        )
        or ""
    )

    vorlagen_dir = netz / "Vorlagen" / "rechnung"
    vorlage = filedialog.askopenfilename(
        title="Bitte eine Rechnungsvorlage auswaehlen",
        initialdir=str(vorlagen_dir) if vorlagen_dir.exists() else None,
        filetypes=[("RTF-Dateien (*.rtf)", "*.rtf")],
        parent=app.root,
    )
    if not vorlage:
        return

    inhalt, _ = detect_and_decode(Path(vorlage).read_bytes())

    tab_zeilen = [
        r"\par \trowd\cellx4250\cellx5250\cellx6250\cellx7250\cellx8250\cellx9000\cellx10000\pard",
        r"\intbl\b\qr \cell Wert \cell  Anzahl \cell Gebuehr \cell  Ausl. \cell USt.% \cell USt. \cell\b0 \row",
    ]
    for r in app.positionen:
        v = (r + [""] * 7)[:7]
        tab_zeilen.append(
            rf"\intbl\ql {v[0]} \cell \qr {v[1]} \cell {v[2]} \cell {v[3]} \cell {v[4]} \cell {v[5]} \cell {v[6]} \cell\row"
        )
    tab_zeilen.append(r"\intbl\cell\cell\cell\cell\cell\cell\cell\row")
    tab_zeilen.append(
        rf"\intbl\ql\b Zwischensumme:\cell \qr \cell \qr {fmt2(app.summe_gebuehren).replace('.', ',')} \cell "
        rf"\qr {fmt2(app.summe_auslagen).replace('.', ',')} \cell \qr {fmt2(app.summe_ust).replace('.', ',')}\b0\cell \row\pard"
    )
    tab_zeilen.append(rf"\par\b\qr\ul\fs28 Rechnungsbetrag: {fmt2(app.summe_gesamt).replace('.', ',')} €\b0\ulnone\fs22\par\ql")
    textbereich1 = "".join(tab_zeilen)

    anlage_raw = app.akte_daten.get("anlage_dat", "")
    anlage_dt = parse_datum_flexibel(anlage_raw, fallback=datetime.now().date())
    lz_default = f"{anlage_dt.strftime('%d.%m.%y')} bis {datetime.now().strftime('%d.%m.%y')}"
    lz_eingabe = (
        app._frage_text_zentriert(
            "Leistungszeitraum",
            "Bitte den Leistungszeitraum pruefen und ggf. korrigieren",
            initial=lz_default,
        )
        or lz_default
    )
    textbereich2 = f"Leistungszeitraum: {lz_eingabe}"

    adr = app.adresse_daten
    anrede = str(adr.get("Anrede") or "").strip()
    titel = str(adr.get("Titel") or "").strip()
    vorname = str(adr.get("Vorname") or "").strip()
    name = str(adr.get("Name") or "").strip()
    strasse = str(adr.get("Strasse") or adr.get("Straße") or "").strip()
    plz = str(adr.get("PLZ") or "").strip()
    ort = str(adr.get("Ort") or "").strip()

    adr_zeilen = [
        z
        for z in (
            anrede,
            " ".join(x for x in (titel, vorname, name) if x).strip(),
            strasse,
            " ".join(x for x in (plz, ort) if x).strip(),
        )
        if z
    ]
    while len(adr_zeilen) < 5:
        adr_zeilen.append(" ")

    ersetzungen = {
        "###Textbereich1#": textbereich1,
        "###Textbereich2#": textbereich2,
        "###Adr01#": adr_zeilen[0],
        "###Adr02#": adr_zeilen[1],
        "###Adr03#": adr_zeilen[2],
        "###Adr04#": adr_zeilen[3],
        "###Adr05#": adr_zeilen[4],
        "###Datum#": f"\xb7{datetime.now().strftime('%d.%m.%Y')}",
        "###snr#": f"D:{hex_nr}",
        "###Name#": name,
        "###Vorname#": vorname,
        "###Strasse#": strasse,
        "###PLZ#": plz,
        "###Ort#": ort,
        "###z#": az,
        "###r#": str(app.akte_daten.get("rubrum") or ""),
    }
    for tok, rep in ersetzungen.items():
        inhalt = inhalt.replace(tok, rep)

    ziel_ordner = netz / "Akten" / "Akte" / j_s / n_s
    ziel_ordner.mkdir(parents=True, exist_ok=True)
    ziel_rtf = ziel_ordner / dateiname
    write_text_cp1252(ziel_rtf, inhalt)

    if bemerkung:
        akten_siu = app._akten_daten_ordner(az) / f"{j_s}_{n_s}.siu"
        cp_ak = read_ini_safe(akten_siu)
        if not cp_ak.has_section("DateiBemerkung"):
            cp_ak.add_section("DateiBemerkung")
        cp_ak.set("DateiBemerkung", dateiname, bemerkung)
        write_ini_cp1252(akten_siu, cp_ak)

    buchungs_info = ""
    if app._ist_pg_online() and app._msg_ja_nein(
        "Buchung in Aktenkonto / Fibu?",
        "Soll diese Rechnung ohne Nummer in die Aktenbuchhaltung / Fibu (PostgreSQL) gebucht werden?\n\n"
        "Hinweis: Bei gemischten Steuersaetzen ggf. die Buchung anschliessend pruefen/korrigieren.",
    ):
        ust_wahl = app._frage_text_zentriert(
            "Umsatzsteuersatz",
            "Umsatzsteuer in % eingeben (z. B. 19, 16 oder 0):",
            initial="19",
        )
        ust_dec = r2(ust_wahl if ust_wahl is not None else "19")
        bid = buche_rechnung_ohne_nr_postgres(
            siu=app.siu,
            db_cfg=app.db_cfg,
            az=az,
            sachbearbeiter=str(app.akte_daten.get("sachbearbeiter") or ""),
            betrag_brutto_eur=app.summe_gesamt,
            ust_satz=ust_dec,
            buchungs_datum=datetime.now().date(),
        )
        buchungs_info = f"\nBuchung #{bid} mit {ust_dec}% USt. in public.aktenkonto gespeichert."

    if app._msg_ja_nein(
        "Entwurf speichern?",
        "Soll zusaetzlich ein Rechnungsentwurf (*.sur) zur Akte gespeichert werden?",
    ):
        sur_path = app._akten_daten_ordner(az) / f"RE{datetime.now().strftime('%Y%m%d%H%M')}.sur"
        sur_path.parent.mkdir(parents=True, exist_ok=True)
        write_text_cp1252(sur_path, "\n".join(";".join(r[:7]) for r in app.positionen))

    if os.name == "nt":
        os.startfile(str(ziel_rtf))  # type: ignore[attr-defined]
    app._msg_info("RTF erstellt", f"Rechnung ohne Nummer erstellt:\n{ziel_rtf}{buchungs_info}", kind="info")


def erechnung_lock_pruefen(app: SiRvgApp, lock_file: Path) -> bool:
    while lock_file.exists():
        dlg = tk.Toplevel(app.root)
        dlg.title("Meldung")
        dlg.transient(app.root)
        dlg.grab_set()
        app._positioniere_im_hauptfenster(dlg, 520, 215)

        msg = (
            "Die E-Rechnungserstellung ist blockiert.\n"
            "Entweder wird gerade eine andere Rechnung bearbeitet, dann warten Sie bitte etwas und druecken dann auf Wiederholen. "
            "Bei Ignorieren wird die eRechnung dennoch erstellt, bei Lock loeschen wird die Datei geloescht.\n\n"
            "ACHTUNG: Wenn Sie nicht warten waehlen droht Datenverlust!"
        )
        ttk.Label(dlg, text=msg, wraplength=480, justify=tk.LEFT).pack(padx=12, pady=12, fill=tk.BOTH, expand=True)

        wahl: dict[str, str] = {"res": "wiederholen"}

        def _set(val: str) -> None:
            wahl["res"] = val
            dlg.destroy()

        bar = ttk.Frame(dlg, padding=(12, 0, 12, 12))
        bar.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Button(bar, text="Wiederholen", command=lambda: _set("wiederholen")).pack(side=tk.LEFT, padx=3)
        ttk.Button(bar, text="Ignorieren", command=lambda: _set("ignorieren")).pack(side=tk.LEFT, padx=3)
        ttk.Button(bar, text="Lock loeschen", command=lambda: _set("loeschen")).pack(side=tk.LEFT, padx=3)
        ttk.Button(bar, text="Abbrechen", command=lambda: _set("abbrechen")).pack(side=tk.RIGHT, padx=3)
        dlg.bind("<Escape>", lambda _e: _set("abbrechen"))
        app.root.wait_window(dlg)

        if wahl["res"] == "abbrechen":
            return False
        if wahl["res"] == "ignorieren":
            return True
        if wahl["res"] == "loeschen":
            try:
                lock_file.unlink()
            except OSError:
                pass
            return True
    return True


def adr_feld(adr: dict[str, Any], *keys: str) -> str:
    if not isinstance(adr, dict) or not adr:
        return ""
    merged: dict[str, Any] = {}
    for k, v in adr.items():
        kl = str(k).strip().lower()
        merged[kl] = v
        if isinstance(v, str) and v.strip().startswith("{"):
            try:
                sub = json.loads(v)
                if isinstance(sub, dict):
                    for sk, sv in sub.items():
                        skl = str(sk).strip().lower()
                        if skl not in merged or merged[skl] in (None, ""):
                            merged[skl] = sv
            except Exception:
                pass
        elif isinstance(v, dict):
            for sk, sv in v.items():
                skl = str(sk).strip().lower()
                if skl not in merged or merged[skl] in (None, ""):
                    merged[skl] = sv

    for k in keys:
        val = merged.get(str(k).strip().lower())
        if val is not None and str(val).strip() != "" and str(val).strip().lower() != "none":
            return str(val).strip()
    return ""


def baue_rechnungsempfaenger_daten(app: SiRvgApp) -> tuple[dict[str, str], str]:
    adr = app.adresse_daten or {}
    anrede = adr_feld(adr, "Anrede", "anrede")
    titel = adr_feld(adr, "Titel", "titel")
    vorname = adr_feld(adr, "Vorname", "vorname", "first_name", "firstname")
    nachname = adr_feld(adr, "Name", "Nachname", "name", "nachname", "last_name", "lastname")

    kunde_name = " ".join(p for p in (vorname, nachname) if p).strip() or nachname or vorname

    funktion = adr_feld(adr, "Funktion", "funktion")
    beruf = adr_feld(adr, "Beruf", "beruf")
    briefanrede = adr_feld(adr, "Briefanrede", "briefanrede")
    zusatz_teile = [p for p in (titel, funktion, beruf, briefanrede) if p]
    kunde_zusatz = " / ".join(dict.fromkeys(zusatz_teile))

    kunde_strasse = adr_feld(adr, "Strasse", "Straße", "Str.", "strasse", "straße", "str", "street", "anschrift")
    kunde_plz = adr_feld(adr, "PLZ", "Plz", "plz", "Postleitzahl", "postleitzahl", "zip", "postal_code")
    kunde_ort = adr_feld(adr, "Ort", "ort", "Stadt", "stadt", "Wohnort", "wohnort", "city")
    kunde_plz_ort = " ".join(p for p in (kunde_plz, kunde_ort) if p).strip()
    kunde_nr = adr_feld(adr, "ID", "id") or str(app.cli.get("adresse_id") or "0").strip() or "0"

    tel_ges = adr_feld(adr, "TelGeschäftl", "TelGeschaeftlich", "Telgeschaeftl", "tel_geschaeftl", "telefon_geschaeftl", "telefon")
    tel_priv = adr_feld(adr, "TelPrivat", "tel_privat", "telefon_privat")
    kunde_tel = tel_ges or tel_priv

    kunde_ustid = adr_feld(adr, "UStId", "UStIdNr", "UST_ID", "ust_id", "ustid")
    kto = adr_feld(adr, "Kto", "IBAN", "kto", "iban")
    blz = adr_feld(adr, "BLZ", "BIC", "blz", "bic")
    bank = adr_feld(adr, "Bank", "bank")
    bank_teile = [p for p in (bank, f"Kto/IBAN: {kto}" if kto else "", f"BLZ/BIC: {blz}" if blz else "") if p]
    kunde_bank = " | ".join(bank_teile)

    mail_ges = adr_feld(
        adr,
        "EMailGeschäftl",
        "EMailGeschaeftlich",
        "Emailgeschäftl",
        "EmailGeschaeftlich",
        "E-MailGeschäftl",
        "E-Mail",
        "Email",
        "EMail",
        "email_geschaeftl",
        "email_geschaeftlich",
        "e_mail_geschaeftl",
        "email",
        "e_mail",
        "mail",
    )
    mail_priv = adr_feld(adr, "EMailPrivat", "Emailprivat", "E-MailPrivat", "email_privat", "e_mail_privat", "privat_email")
    if not mail_ges and not mail_priv:
        kd_email = ""
    elif not mail_ges:
        kd_email = mail_priv
    elif not mail_priv:
        kd_email = mail_ges
    else:
        waehle_ges = app._msg_ja_nein(
            "Welche E-Mailadresse",
            "2 E-Mailadressen sind bekannt:\n\n"
            "Welche E-Mailadresse soll fuer die Rechnung verwandt werden?\n\n"
            f"Geschaeftlich: {mail_ges}\n"
            f"Privat: {mail_priv}",
        )
        kd_email = mail_ges if waehle_ges else mail_priv

    zeichen_adr = adr_feld(
        adr,
        "IhrZeichen",
        "Ihr Zeichen",
        "Zeichen",
        "Fremdzeichen",
        "Aktenzeichen",
        "KundeAktenzeichen",
        "ihr_zeichen",
        "zeichen",
        "fremdzeichen",
    )
    if not zeichen_adr or zeichen_adr == "-":
        ermittelt = (app._ermittle_aktenzeichen_fuer_empfaenger() or "").strip()
        zeichen_adr = ermittelt if (ermittelt and ermittelt != "-") else "-"

    empfaenger = {
        "anrede": anrede,
        "name": kunde_name,
        "vorname": vorname,
        "nachname": nachname,
        "zusatz": kunde_zusatz,
        "strasse": kunde_strasse,
        "plz": kunde_plz,
        "ort": kunde_ort,
        "plz_ort": kunde_plz_ort,
        "land": "DE",
        "email": kd_email,
        "telefon": kunde_tel,
        "ust_id": kunde_ustid,
        "bankverbindung": kunde_bank,
        "endpoint": kd_email,
        "endpoint_scheme": "EM",
        "kunde_nr": kunde_nr,
        "ihr_zeichen": zeichen_adr,
    }
    return empfaenger, zeichen_adr


def lese_naechste_rechnungsnummer_vorschau(netz_pfad: Path) -> str:
    from si_core.siu_io import get_int_flexible

    fibu_siu = netz_pfad / "Fibu" / "fibu.siu"
    if not fibu_siu.exists() and (netz_pfad / "fibu" / "fibu.siu").exists():
        fibu_siu = netz_pfad / "fibu" / "fibu.siu"
    cp_fibu = read_ini_safe(fibu_siu)
    letzte_nr = get_int_flexible(cp_fibu, "LetzteRechnung", "Nr", 0)
    return str(letzte_nr + 1)


def rechnung_mit_nr_an_erech(app: SiRvgApp, here: Path, parent: Path) -> None:
    if getattr(app, "_erech_laufend", False):
        app._msg_info(
            "SI RVG - eRechnung laeuft bereits",
            "SokoIur_eRechnung.exe ist bereits geoeffnet.\n"
            "Solange die E-Rechnungserstellung laeuft, wird keine neue Rechnungsnummer vergeben.",
            kind="warn",
        )
        return

    app._pruefe_und_aktualisiere_systemstatus()
    if not app._ist_online_voll():
        app._msg_info(
            "Offline - Uebergabe an eRech nicht moeglich",
            "Die Uebergabe an SokoIur_eRechnung.exe ist nur moeglich, wenn Datenbank und Netz online sind.\n"
            "Im Offline-Status koennen Sie die Rechnung als Entwurf zwischenspeichern.",
            kind="warn",
        )
        return

    if not app.positionen:
        app._msg_info("Keine Positionen", "Bitte erfassen Sie zuerst Gebuehren-/Auslagenpositionen.", kind="warn")
        return

    az = app.akte_daten.get("az", "")
    if "/" not in az:
        return
    j, n = az.split("/", 1)
    j_s, n_s = j.strip(), n.strip()

    netz = app._effektiver_netzpfad()
    erech_exe = finde_erech_exe(app.siu.pfad_prog, netz, parent)
    if erech_exe is None:
        app._msg_info(
            "Programmfehler",
            "Das Programm erwartet das eRechnungsprogramm in\n"
            "G:\\SokoIur\\eRechApp\\SokoIur_eRechnung.exe\n"
            "oder C:\\Program Files\\SokoIur eRechnung\\SokoIur_eRechnung.exe.\n"
            "Bitte kontaktieren Sie den Support.",
            kind="error",
        )
        return

    verfuegbare_profile = ermittle_erech_profile(here)
    profil_clean = (app.erech_profil or "").strip()
    if verfuegbare_profile and profil_clean not in verfuegbare_profile:
        gewaehlt = app._waehle_erech_profil_dialog(verfuegbare_profile, titel="SI RVG - eRech-Profil bestaetigen")
        if not gewaehlt:
            return
        app.erech_profil = gewaehlt
        app._erech_profil_explizit_gespeichert = True
        app._speichere_sirvg_lokal_konfig()
        profil_clean = gewaehlt
    elif not profil_clean:
        profil_clean = "RA_Sokolowski"

    lock_file = netz / "eRech" / profil_clean.replace(" ", "_") / "erechnung.lock"
    if not erechnung_lock_pruefen(app, lock_file):
        return

    empfaenger_daten, kunde_az = baue_rechnungsempfaenger_daten(app)

    rech_datum = datetime.now().strftime("%Y-%m-%d")
    rech_faellig = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")

    heute_dt = datetime.now().date()
    anlage_raw = app.akte_daten.get("anlage_dat", "")
    anlage_dt = parse_datum_flexibel(anlage_raw, fallback=heute_dt)
    von_init = anlage_dt.strftime("%d.%m.%y")
    bis_init = heute_dt.strftime("%d.%m.%y")

    while True:
        auswahl = frage_leistungszeitraum_zentriert(app, von_initial=von_init, bis_initial=bis_init)
        if auswahl is None:
            return
        von_raw, bis_raw = auswahl
        try:
            von_dt = parse_leistungszeitraum_datum(von_raw)
            bis_dt = parse_leistungszeitraum_datum(bis_raw)
            leistungszeitraum = format_leistungszeitraum_pipe(von_dt, bis_dt)
            break
        except ValueError as err:
            app._msg_info(
                "Ungueltiger Leistungszeitraum",
                f"{err}\n\nErlaubte Formate: dd.mm.yy, ddmmyy, dd.yy.mm, dd.mm.yyyy, dd,mm,yy, dd,mm,yyyy (Von <= Bis).",
                kind="warn",
            )
            von_init = von_raw
            bis_init = bis_raw

    vorschau_nr = lese_naechste_rechnungsnummer_vorschau(netz)

    stamp = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{time.monotonic_ns() % 100000}"
    tmp_csv = Path(tempfile.gettempdir()) / f"sirvg_{stamp}.csv"
    tmp_json = Path(tempfile.gettempdir()) / f"sirvg_ret_{stamp}.json"

    kd_name_cli = str(empfaenger_daten.get("name") or "").strip()
    kd_str_cli = str(empfaenger_daten.get("strasse") or "").strip()
    kd_plz_ort_cli = str(empfaenger_daten.get("plz_ort") or "").strip() or " ".join(
        p for p in (empfaenger_daten.get("plz"), empfaenger_daten.get("ort")) if str(p or "").strip()
    ).strip()
    kd_email_cli = str(empfaenger_daten.get("email") or "").strip()

    schreibe_erech_transfer_csv(
        tmp_csv,
        rechnungsnummer=f"RE{vorschau_nr}",
        rechnungsdatum=rech_datum,
        faelligkeitsdatum=rech_faellig,
        empfaenger=empfaenger_daten,
        aktenzeichen=az,
        kunde_aktenzeichen=kunde_az,
        leistungszeitraum_kopf=leistungszeitraum,
        positionen=app.positionen,
        ratenzahlung=False,
    )

    akte_ausgabe_ordner = netz / "Akten" / "Akte" / j_s / n_s
    kopie_ordner = str(akte_ausgabe_ordner) + os.sep
    aufruf_start_ts = time.time()
    exit_code = -1
    rueckgabe_daten: dict[str, Any] | None = None

    app._erech_laufend = True
    if hasattr(app, "btn_erech_mit_nr") and app.btn_erech_mit_nr.winfo_exists():
        app.btn_erech_mit_nr.configure(state="disabled")

    try:
        cmd = [
            str(erech_exe),
            "--edit",
            "--no-open",
            "--profil",
            profil_clean,
            "--rechnung",
            str(tmp_csv),
            "--kopie",
            kopie_ordner,
            "--KDName",
            kd_name_cli,
            "--KDStr",
            kd_str_cli,
            "--KDPOrt",
            kd_plz_ort_cli,
            "--KDE-Mail",
            kd_email_cli,
        ]
        if kunde_az and kunde_az != "-":
            cmd.extend(["--kunde-az", kunde_az])

        proc = subprocess.Popen(cmd, cwd=str(erech_exe.parent))
        while proc.poll() is None:
            try:
                app.root.update()
            except Exception:
                pass
            time.sleep(0.05)

        exit_code = int(proc.returncode if proc.returncode is not None else -1)
        rueckgabe_daten = lese_erech_rueckgabe_json(tmp_json)
    finally:
        app._erech_laufend = False
        if hasattr(app, "btn_erech_mit_nr") and app.btn_erech_mit_nr.winfo_exists():
            app.btn_erech_mit_nr.configure(state="normal")
        for tmp_f in (tmp_csv, tmp_json):
            try:
                if tmp_f.exists():
                    tmp_f.unlink()
            except OSError:
                pass

    zugferd_pdf = pruefe_zugferd_erstellt(
        such_ordner=[akte_ausgabe_ordner, netz / "eRech" / profil_clean.replace(" ", "_")],
        start_ts=aufruf_start_ts,
        rechnungsnummer=f"RE{vorschau_nr}",
    )

    json_erstellt = bool(rueckgabe_daten and rueckgabe_daten.get("erstellt") is True)
    if not json_erstellt and (exit_code != 0 or zugferd_pdf is None):
        app._msg_info(
            "Keine ZUGFeRD-Rechnung erstellt - nicht gebucht",
            "In SokoIur_eRechnung.exe wurde keine ZUGFeRD-Rechnung erstellt (oder der Vorgang wurde abgebrochen).\n"
            "Die Rechnungsnummer wurde nicht erhoeht und es wurde nichts gebucht.",
            kind="warn",
        )
        return

    rech_nr = reserviere_naechste_rechnungsnummer(
        netz_pfad=netz,
        az=az,
        rubrum=str(app.akte_daten.get("rubrum") or ""),
    )

    buchungs_brutto = app.summe_gesamt
    buchungs_rnr = rech_nr
    if rueckgabe_daten:
        ret_rnr = str(rueckgabe_daten.get("rechnungsnummer") or "").strip()
        if ret_rnr.upper().startswith("RE"):
            ret_rnr = ret_rnr[2:].strip()
        if ret_rnr:
            buchungs_rnr = ret_rnr
        summen_obj = rueckgabe_daten.get("summen")
        if isinstance(summen_obj, dict) and summen_obj.get("brutto") is not None:
            ret_brutto = r2(summen_obj.get("brutto"))
            if ret_brutto > Decimal("0.00"):
                buchungs_brutto = ret_brutto

    try:
        buchungs_id = buche_erstellte_erechnung_postgres(
            siu=app.siu,
            db_cfg=app.db_cfg,
            rechnungsnr=buchungs_rnr,
            az=az,
            sachbearbeiter=str(app.akte_daten.get("sachbearbeiter") or ""),
            betrag_brutto_eur=buchungs_brutto,
            ust_satz=Decimal("19"),
            buchungs_datum=datetime.now().date(),
        )
    except Exception as exc:
        app._msg_info(
            "ZUGFeRD erstellt - Buchungsfehler",
            f"Die ZUGFeRD-Rechnung wurde erstellt:\n{zugferd_pdf or (rueckgabe_daten or {}).get('pdf_pfad') or ''}\n\n"
            f"Die Buchung fuer Rechnungsnummer RE{buchungs_rnr} in public.aktenkonto konnte nicht ausgefuehrt werden:\n{exc}",
            kind="error",
        )
        return

    sur_path = app._akten_daten_ordner(az) / f"RE{datetime.now().strftime('%Y%m%d%H%M')}.sur"
    write_text_cp1252(sur_path, "\n".join(";".join(r[:7]) for r in app.positionen))

    try:
        sync_pending_aktenkonto_to_postgres(app.siu, app.db_cfg)
    except Exception:
        pass

    pdf_hinweis = str(zugferd_pdf) if zugferd_pdf else str((rueckgabe_daten or {}).get("pdf_pfad") or "")
    app._msg_info(
        "ZUGFeRD erstellt & gebucht",
        f"ZUGFeRD-Rechnung erstellt:\n{pdf_hinweis}\n\n"
        f"Rechnungsnummer RE{buchungs_rnr} ({fmt2(buchungs_brutto).replace('.', ',')} €) wurde mit Buchung #{buchungs_id} in public.aktenkonto gebucht.",
        kind="info",
    )