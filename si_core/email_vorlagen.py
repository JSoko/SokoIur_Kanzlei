# -*- coding: utf-8 -*-
"""Gemeinsamer Kernbaustein für E-Mail-Textvorlagen in SokoIur (si_core)."""
from __future__ import annotations

import re
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

from si_core.siu_io import get_ini_ci, read_ini_safe, write_ini_cp1252


def ermittle_email_vorlagen_pfad(pfad_lokal: Path) -> Path:
    return Path(pfad_lokal) / "emailtexte.siu"


def default_email_vorlagen() -> dict[str, dict[str, str]]:
    return {
        "Standardanschreiben": {
            "betreff": "Akte {az} – {rubrum}",
            "text": (
                "{anrede},\n\n"
                "in vorbezeichneter Angelegenheit (Aktenzeichen: {az}, {rubrum}) "
                "übersenden wir Ihnen anbei die gewünschten Unterlagen.\n\n"
                "Mit freundlichen Grüßen\n"
                "{sachbearbeiter} ({sachbearbeiter_kuerzel})"
            ),
        },
        "Sachstand / Rückfrage": {
            "betreff": "Sachstand Akte {az} ({rubrum}) – Ihr Zeichen: {zeichen}",
            "text": (
                "{anrede},\n\n"
                "in der Sache {rubrum} (unser AZ: {az}, Ihr AZ: {zeichen}) "
                "bitten wir um kurze Rückmeldung zum aktuellen Sachstand.\n\n"
                "Mit freundlichen Grüßen\n"
                "{sachbearbeiter}"
            ),
        },
        "Fristsetzung / Erinnerung": {
            "betreff": "Fristsetzung Akte {az} – {rubrum}",
            "text": (
                "{anrede},\n\n"
                "bezugnehmend auf die Akte {az} ({rubrum}) erinnern wir höflich "
                "an die ausstehende Bearbeitung und setzen hierfür eine Frist bis zum {datum}.\n\n"
                "Mit freundlichen Grüßen\n"
                "{sachbearbeiter}"
            ),
        },
    }


def unescape_vorlagen_text(roh_text: str) -> str:
    txt = str(roh_text or "")
    txt = txt.replace("\r\n", "\n").replace("\r", "\n")
    txt = txt.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n")
    return txt


def escape_vorlagen_text(text: str) -> str:
    norm = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    return norm.replace("\n", "\\n")


def lade_email_vorlagen(pfad: Path) -> dict[str, dict[str, str]]:
    ziel = Path(pfad)
    if not ziel.exists():
        defaults = default_email_vorlagen()
        speichere_email_vorlagen(ziel, defaults)
        return defaults

    cp = read_ini_safe(ziel)
    vorlagen: dict[str, dict[str, str]] = {}
    for sec in cp.sections():
        if sec.lower() in ("allgemein", "einstellungen"):
            continue
        titel = get_ini_ci(cp, sec, "Titel", sec).strip() or sec.strip()
        betreff = unescape_vorlagen_text(get_ini_ci(cp, sec, "Betreff", "Akte {az} – {rubrum}"))
        raw_text = get_ini_ci(cp, sec, "Text", "")
        text = unescape_vorlagen_text(raw_text)
        vorlagen[titel] = {
            "betreff": betreff,
            "text": text,
        }

    if not vorlagen:
        return default_email_vorlagen()
    return vorlagen


def speichere_email_vorlagen(pfad: Path, vorlagen: dict[str, dict[str, str]]) -> Path:
    ziel = Path(pfad)
    ziel.parent.mkdir(parents=True, exist_ok=True)
    cp = read_ini_safe(ziel)
    for sec in list(cp.sections()):
        cp.remove_section(sec)

    idx = 1
    for titel, daten in (vorlagen or {}).items():
        clean_titel = (titel or "").strip()
        if not clean_titel:
            continue
        sec = f"Vorlage{idx}"
        idx += 1
        cp.add_section(sec)
        cp.set(sec, "Titel", clean_titel)
        cp.set(sec, "Betreff", escape_vorlagen_text(str(daten.get("betreff") or "").strip()))
        cp.set(sec, "Text", escape_vorlagen_text(str(daten.get("text") or "")))

    write_ini_cp1252(ziel, cp)
    return ziel


def _wert_ci_dict(mapping: dict[str, Any] | None, *keys: str) -> str:
    if not mapping:
        return ""
    lower_map = {str(k).lower(): v for k, v in mapping.items()}
    for k in keys:
        val = lower_map.get(k.lower())
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    return ""


def ermittle_adress_emails(adr: dict[str, Any] | None) -> list[tuple[str, str]]:
    data = adr or {}
    gruppen = (
        ("Geschäftlich", ("EMailGeschäftl", "EMailGeschaeftlich", "EmailGeschaeftl", "email_geschaeftl")),
        ("Allgemein", ("Email", "E-Mail", "EMail", "email")),
        ("Privat", ("EMailPrivat", "EmailPrivat", "email_privat")),
    )
    ergebnis: list[tuple[str, str]] = []
    gesehen: set[str] = set()
    for label, keys in gruppen:
        raw_val = _wert_ci_dict(data, *keys)
        if not raw_val:
            continue
        for teil in re.split(r"[;,]", raw_val):
            addr = teil.strip()
            if not addr:
                continue
            low = addr.lower()
            if low not in gesehen:
                gesehen.add(low)
                ergebnis.append((label, addr))
    return ergebnis


def bilde_briefanrede_aus_adresse(adr: dict[str, Any] | None) -> str:
    data = adr or {}
    briefanrede = _wert_ci_dict(data, "Briefanrede", "brief_anrede", "anrede_brief")
    if briefanrede:
        return briefanrede
    anrede = _wert_ci_dict(data, "Anrede", "anrede")
    name = _wert_ci_dict(data, "Name", "name", "Nachname")
    anrede_low = anrede.lower()
    if anrede_low.startswith("herr"):
        return f"Sehr geehrter Herr {name}".strip()
    if anrede_low.startswith("frau"):
        return f"Sehr geehrte Frau {name}".strip()
    if anrede_low.startswith("eheleute"):
        return f"Sehr geehrte Eheleute {name}".strip()
    return "Sehr geehrte Damen und Herren"


def bereite_email_text_auf(
    vorlage_inhalt: str,
    adr: dict[str, Any] | None = None,
    *,
    az: str = "",
    rubrum: str = "",
    referat: str = "",
    sachbearbeiter: str = "",
    sachbearbeiter_kuerzel: str = "",
    rolle: str = "",
    zeichen: str = "",
    fremdes_rubrum: str = "",
    kategorie: str = "",
    cloud_link: str = "",
    cloud_passwort: str = "",
) -> str:
    data = adr or {}
    anrede = bilde_briefanrede_aus_adresse(data)
    name = _wert_ci_dict(data, "Name", "name", "Nachname")
    vorname = _wert_ci_dict(data, "Vorname", "vorname")
    titel = _wert_ci_dict(data, "Titel", "titel")
    ganzer_name = " ".join(x for x in (titel, vorname, name) if x).strip()

    az_clean = (az or "").strip()
    jahr, nr = ("", "")
    if "/" in az_clean:
        parts = az_clean.split("/", 1)
        jahr, nr = parts[0].strip(), parts[1].strip()

    ersetzungen = {
        "{anrede}": anrede,
        "{name}": name,
        "{vorname}": vorname,
        "{titel}": titel,
        "{ganzer_name}": ganzer_name,
        "{rolle}": (rolle or "").strip(),
        "{zeichen}": (zeichen or "").strip(),
        "{fremdes_rubrum}": (fremdes_rubrum or "").strip(),
        "{kategorie}": (kategorie or "").strip(),
        "{az}": az_clean,
        "{az_jahr}": jahr,
        "{az_nr}": nr,
        "{rubrum}": (rubrum or "").strip(),
        "{referat}": (referat or "").strip(),
        "{sachbearbeiter}": (sachbearbeiter or "").strip(),
        "{sachbearbeiter_kuerzel}": (sachbearbeiter_kuerzel or "").strip(),
        "{datum}": datetime.now().strftime("%d.%m.%Y"),
        "{cloudlink}": (cloud_link or "").strip(),
        "{cloudpasswort}": (cloud_passwort or "").strip(),
    }
    ergebnis = vorlage_inhalt or ""
    for platzhalter, wert in ersetzungen.items():
        ergebnis = re.sub(re.escape(platzhalter), lambda _m, rep=wert: rep, ergebnis, flags=re.IGNORECASE)
    return ergebnis


def baue_mailto_url(empfaenger: str, betreff: str, body: str) -> str:
    empf_teile = [p.strip() for p in re.split(r"[;,]", empfaenger or "") if p.strip()]
    body_norm = (body or "").replace("\r\n", "\n")
    return (
        f"mailto:{urllib.parse.quote(','.join(empf_teile), safe='@,')}"
        f"?subject={urllib.parse.quote(betreff or '', safe='')}"
        f"&body={urllib.parse.quote(body_norm, safe='')}"
    )


def normalisiere_empfaenger_semikolon(adressen: list[str] | tuple[str, ...] | str) -> str:
    """Normalisiert E-Mailadressen, entfernt Duplikate (case-insensitive) und verbindet mit ';'."""
    if isinstance(adressen, str):
        teile = re.split(r"[;,]", adressen)
    else:
        teile = []
        for item in adressen or ():
            teile.extend(re.split(r"[;,]", str(item or "")))
    ergebnis: list[str] = []
    gesehen: set[str] = set()
    for teil in teile:
        addr = str(teil or "").strip()
        if not addr:
            continue
        low = addr.lower()
        if low not in gesehen:
            gesehen.add(low)
            ergebnis.append(addr)
    return ";".join(ergebnis)
