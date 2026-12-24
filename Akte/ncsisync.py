# -*- coding: utf-8 -*-
r"""
SokoIur NcSiSync - Nextcloud-Synchronisation (ausschliesslich PostgreSQL, ohne .mdb).
Nutzt den gemeinsamen Kern (si_core), uebernimmt die Version von aktes, verwendet ncsisync.ico,
steuert den Verbindungsstatus ausschliesslich ueber systemstatus.json (4-Farben-Ampel),
funktioniert nur im vollen Online-Modus (PG online & Netz online) und
speichert lokale Konfigurationen unter [ncsisync] in lokal.siu.
"""
from __future__ import annotations

import base64
import configparser
import ctypes
import ctypes.wintypes
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from tkinter import messagebox, ttk

# Gemeinsamen Kern (si_core) auch bei direktem Skriptstart auffindbar machen
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
if str(_SI_CORE_DIR) in sys.path:
    sys.path.remove(str(_SI_CORE_DIR))
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from si_core import (
    AdressRepository,
    DbConfig,
    ProgramPasswordCrypto,
    SiuManager,
    WinCredentialStore,
    cx_datum_zeit,
    get_bundled_resource,
    get_ini_ci,
    get_int_flexible,
    get_special_folder_26,
    lade_db_config_aus_siu,
    lese_akte_version,
    pruefe_netz_und_postgres_status,
    read_ini_safe,
    write_ini_cp1252,
)

try:
    from si_core import AktenRepository, ermittle_akten_fuer_adresse
except ImportError:
    from si_core.akten_repo import AktenRepository, ermittle_akten_fuer_adresse

from si_ncsisync_carddav import (
    NextcloudCardDavClient,
    WorkstationPasswordCache,
    decrypt_with_program_password,
    erklaere_sync_fehler,
    record_to_vcard,
    vcard_to_record_dict,
)

try:
    from version import __version__ as _LOCAL_VERSION
    from version import __date__ as _LOCAL_DATE
except ImportError:
    _LOCAL_VERSION = ""
    _LOCAL_DATE = ""


def _ermittle_aktes_version() -> tuple[str, str]:
    """Uebernimmt die Versionsnummer von aktes."""
    ver_info = lese_akte_version(akte_pfad_hint=Path(__file__).resolve().parent)
    ver = str(ver_info.get("version") or _LOCAL_VERSION or "1.000001").strip().lstrip("Vv")
    stand = str(ver_info.get("date") or _LOCAL_DATE or datetime.now().strftime("%d.%m.%Y")).strip()
    return ver, stand


APP_VERSION, APP_DATE = _ermittle_aktes_version()


# ---------------------------------------------------------------------------
# Feld- und Spaltenhelfer (PascalCase <-> snake_case / case-insensitive)
# ---------------------------------------------------------------------------

def _normalisiere_feldname(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").strip().lower())


def _normalisiere_vergleichswert(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9äöüß]+", " ", (text or "").strip().lower())
    return " ".join(cleaned.split())


def _ist_vorname_namen_ohne_letztes_wort(name_val: str, vorname_val: str) -> bool:
    """
    Prüft, ob `vorname_val` aus allen Wörtern von `name_val` mit Ausnahme
    des letzten Wortes besteht (z. B. 'Amtsgericht Offenbach am Main' ->
    'Amtsgericht Offenbach am').
    """
    vorname_clean = " ".join((vorname_val or "").strip().split())
    if not vorname_clean:
        return False

    name_woerter = (name_val or "").strip().split()
    if len(name_woerter) < 2:
        return False

    name_ohne_letztes = " ".join(name_woerter[:-1])
    return vorname_clean.lower() == name_ohne_letztes.lower()


def _feld_wert(rec: dict[str, object], *kandidaten: str) -> object:
    """Liest einen Feldwert aus einem Datensatz unabhängig von Groß-/Kleinschreibung oder Unterstrichen."""
    if not rec:
        return None
    for cand in kandidaten:
        if cand in rec and rec[cand] is not None:
            return rec[cand]
    norm_map: dict[str, object] = {}
    for k, v in rec.items():
        if v is not None:
            nk = _normalisiere_feldname(str(k))
            if nk and nk not in norm_map:
                norm_map[nk] = v
    for cand in kandidaten:
        nk = _normalisiere_feldname(cand)
        if nk in norm_map:
            return norm_map[nk]
    return None


def _feld_text(rec: dict[str, object], *kandidaten: str) -> str:
    val = _feld_wert(rec, *kandidaten)
    return "" if val is None else str(val).strip()


def _setze_sync_metadaten(
    target: dict[str, object],
    uid_val: str = "",
    etag_val: str | None = None,
    sync_stand_val: str | None = None,
    stand_val: str | None = None,
) -> None:
    """Setzt Sync-Metadaten sowohl in PascalCase als auch in snake_case für PostgreSQL."""
    if uid_val:
        target["CardDavUid"] = uid_val
        target["carddav_uid"] = uid_val
        if not _feld_text(target, "SyncUuid", "sync_uuid"):
            target["SyncUuid"] = uid_val
            target["sync_uuid"] = uid_val
    if etag_val is not None:
        target["CardDavEtag"] = etag_val
        target["carddav_etag"] = etag_val
    if sync_stand_val is not None:
        target["CardDavSyncStand"] = sync_stand_val
        target["carddav_sync_stand"] = sync_stand_val
    if stand_val is not None:
        target["Stand"] = stand_val
        target["stand"] = stand_val


def erklaere_sync_fehler(exc: Exception) -> str:
    """Erzeugt einen verständlichen Praxis-Hinweis zur jeweiligen Fehlerursache."""
    msg = str(exc)
    low = msg.lower()
    if "http 412" in low and "if-none-match" in low:
        return (
            "Kontakt existiert unter dieser UID bereits in Nextcloud, konnte aber lokal "
            "nicht eindeutig zugeordnet werden (z. B. fehlende carddav_uid-Spalte oder doppelte UID)."
        )
    if "http 412" in low:
        return (
            "Versionskonflikt (ETag stimmt nicht überein): Der Kontakt wurde auf dem Server "
            "zwischenzeitlich geändert oder gelöscht."
        )
    if "http 401" in low or "http 403" in low:
        return "Zugriff verweigert: Benutzername, App-Passwort oder Adressbuch-Berechtigung in si_konfig prüfen."
    if "http 404" in low:
        return "Zielpfad oder vCard-Datei auf dem Nextcloud-Server nicht gefunden (CardDAV-URL in si_konfig prüfen)."
    if "http 415" in low or "http 400" in low or "vcard" in low:
        return (
            "Ungültige Daten/Sonderzeichen in der vCard: Feldinhalte (z. B. Geburtsdatum, E-Mail "
            "oder Steuerzeichen in Bemerkungen) prüfen."
        )
    if "http 500" in low or "http 502" in low or "http 503" in low:
        return "Vorübergehender Serverfehler auf der Nextcloud-Instanz."
    if "timed out" in low or "timeout" in low or "netzwerk" in low or "tls" in low:
        return "Zeitüberschreitung oder Netzwerk-/SSL-Unterbrechung während der Übertragung."
    if "postgres" in low or "syntax" in low or "data too long" in low or "zu lang" in low:
        return "Datenbankfehler beim Speichern: Feldlänge oder Datentyp in der PostgreSQL-Datenbank prüfen."
    return "Bitte Details im Synchronisationsprotokoll prüfen."


def decrypt_with_program_password(token: str, program_password: str) -> str:
    """Entschlüsselt einen ENC_PW-Token mit dem Sync-Programmpasswort."""
    import hashlib
    import hmac

    if not token.startswith("ENC_PW:"):
        return ""
    raw = base64.b64decode(token[7:])
    if len(raw) < 64:
        raise ValueError("Verschlüsselter Token ist unvollständig.")
    salt, nonce, tag, ct = raw[:16], raw[16:32], raw[32:64], raw[64:]
    master = hashlib.pbkdf2_hmac("sha256", program_password.encode("utf-8"), salt, ProgramPasswordCrypto.ITERATIONS)
    enc_key = hashlib.sha256(master + b"enc").digest()
    mac_key = hashlib.sha256(master + b"mac").digest()
    expected_tag = hmac.new(mac_key, salt + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Falsches Programmpasswort oder beschädigte Konfigurationsdaten.")
    ks = ProgramPasswordCrypto._keystream(enc_key, nonce, len(ct))
    pt = bytes(a ^ b for a, b in zip(ct, ks))
    return pt.decode("utf-8")


# ---------------------------------------------------------------------------
# vCard 3.0 Konvertierung & CardDAV-Client (Nextcloud)
# ---------------------------------------------------------------------------

def vcard_escape(value: str) -> str:
    text = str(value or "")
    text = text.replace("\\", "\\\\")
    text = text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")
    text = text.replace(";", "\\;").replace(",", "\\,")
    return text


def vcard_unescape(value: str) -> str:
    text = str(value or "")
    text = text.replace("\\n", "\n").replace("\\N", "\n")
    text = text.replace("\\;", ";").replace("\\,", ",")
    text = text.replace("\\\\", "\\")
    return text


def unfold_vcard_lines(raw_vcard: str) -> list[str]:
    unfolded = re.sub(r"\r?\n[ \t]", "", raw_vcard)
    return [line.rstrip("\r") for line in unfolded.splitlines() if line.strip()]


def record_to_vcard(rec: dict[str, object], uid_value: str) -> str:
    """Erzeugt eine standardkonforme vCard 3.0 aus einem SokoIur-Adressdatensatz."""
    nachname = _feld_text(rec, "Name", "name")
    vorname = _feld_text(rec, "Vorname", "vorname")
    titel = _feld_text(rec, "Titel", "titel")
    anrede = _feld_text(rec, "Anrede", "anrede")
    fn = " ".join(p for p in (titel, vorname, nachname) if p).strip() or nachname or vorname or f"SokoIur-{uid_value}"

    strasse = _feld_text(rec, "Strasse", "Straße", "strasse")
    plz = _feld_text(rec, "PLZ", "plz")
    ort = _feld_text(rec, "Ort", "ort")

    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        f"PRODID:-//SokoIur//NcSiSync {APP_VERSION}//DE",
        f"UID:{vcard_escape(uid_value)}",
        f"FN:{vcard_escape(fn)}",
        f"N:{vcard_escape(nachname)};{vcard_escape(vorname)};;{vcard_escape(titel)};",
    ]

    if anrede:
        lines.append(f"X-SOKOIUR-ANREDE:{vcard_escape(anrede)}")

    briefanrede = _feld_text(rec, "Briefanrede", "briefanrede")
    if briefanrede:
        lines.append(f"X-SOKOIUR-BRIEFANREDE:{vcard_escape(briefanrede)}")

    if any((strasse, ort, plz)):
        lines.append(f"ADR;TYPE=WORK:;;{vcard_escape(strasse)};{vcard_escape(ort)};;{vcard_escape(plz)};")

    tel_map = [
        (("TelGeschäftl", "Telgeschäftl", "tel_geschaeftl", "telgeschaeftl"), "TEL;TYPE=WORK,VOICE"),
        (("HandyGeschäftl", "Handygeschäftl", "handy_geschaeftl", "handygeschaeftl"), "TEL;TYPE=WORK,CELL"),
        (("FaxGeschäftl", "Faxgeschäftl", "fax_geschaeftl", "faxgeschaeftl"), "TEL;TYPE=WORK,FAX"),
        (("TelPrivat", "tel_privat", "telprivat"), "TEL;TYPE=HOME,VOICE"),
        (("HandyPrivat", "handy_privat", "handyprivat"), "TEL;TYPE=HOME,CELL"),
        (("FaxPrivat", "fax_privat", "faxprivat"), "TEL;TYPE=HOME,FAX"),
    ]
    for keys, prop in tel_map:
        val = _feld_text(rec, *keys)
        if val:
            lines.append(f"{prop}:{vcard_escape(val)}")

    mail_gesch = _feld_text(rec, "EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl", "emailgeschaeftl")
    if mail_gesch:
        lines.append(f"EMAIL;TYPE=WORK,INTERNET:{vcard_escape(mail_gesch)}")
    mail_priv = _feld_text(rec, "EMailPrivat", "Emailprivat", "email_privat", "emailprivat")
    if mail_priv:
        lines.append(f"EMAIL;TYPE=HOME,INTERNET:{vcard_escape(mail_priv)}")

    url_gesch = _feld_text(rec, "Homepage", "homepage")
    if url_gesch:
        lines.append(f"URL;TYPE=WORK:{vcard_escape(url_gesch)}")
    url_priv = _feld_text(rec, "HomepagePrivat", "homepage_privat", "homepageprivat")
    if url_priv:
        lines.append(f"URL;TYPE=HOME:{vcard_escape(url_priv)}")

    beruf = _feld_text(rec, "Beruf", "beruf")
    if beruf:
        lines.append(f"ROLE:{vcard_escape(beruf)}")
    funktion = _feld_text(rec, "Funktion", "funktion")
    if funktion:
        lines.append(f"TITLE:{vcard_escape(funktion)}")

    geb = _feld_text(rec, "Geburtsdatum", "geburtsdatum")
    if geb:
        m = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", geb)
        if m:
            lines.append(f"BDAY:{m.group(3)}-{m.group(2)}-{m.group(1)}")
        else:
            lines.append(f"BDAY:{vcard_escape(geb)}")

    notes = []
    b1 = _feld_text(rec, "Bemerkung1", "Bemerkungen1", "bemerkung1", "bemerkungen1")
    b2 = _feld_text(rec, "Bemerkung2", "Bemerkungen2", "bemerkung2", "bemerkungen2")
    if b1:
        notes.append(b1)
    if b2:
        notes.append(b2)
    if notes:
        lines.append(f"NOTE:{vcard_escape(chr(10).join(notes))}")

    rev = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines.append(f"REV:{rev}")
    lines.append("END:VCARD")
    return "\r\n".join(lines) + "\r\n"


def vcard_to_record_dict(raw_vcard: str) -> dict[str, str]:
    """Parst eine vCard 3.0/4.0 in SokoIur-Feldnamen (inkl. snake_case-Spalten)."""
    data: dict[str, str] = {}
    for line in unfold_vcard_lines(raw_vcard):
        if ":" not in line:
            continue
        prop_part, val_part = line.split(":", 1)
        prop_tokens = prop_part.upper().split(";")
        prop_name = prop_tokens[0].split(".")[-1]
        params = ";".join(prop_tokens[1:])
        val = vcard_unescape(val_part.strip())

        if prop_name == "UID":
            data["CardDavUid"] = val
            data["carddav_uid"] = val
            data["SyncUuid"] = val
            data["sync_uuid"] = val
        elif prop_name == "N":
            parts = [vcard_unescape(p) for p in val_part.split(";")]
            if len(parts) > 0 and parts[0].strip():
                data["Name"] = parts[0].strip()
                data["name"] = parts[0].strip()
            if len(parts) > 1 and parts[1].strip():
                data["Vorname"] = parts[1].strip()
                data["vorname"] = parts[1].strip()
            if len(parts) > 3 and parts[3].strip():
                data["Titel"] = parts[3].strip()
                data["titel"] = parts[3].strip()
        elif prop_name == "FN" and not data.get("Name"):
            pieces = val.rsplit(" ", 1)
            if len(pieces) == 2:
                data["Vorname"], data["Name"] = pieces[0].strip(), pieces[1].strip()
                data["vorname"], data["name"] = pieces[0].strip(), pieces[1].strip()
            else:
                data["Name"] = val
                data["name"] = val
        elif prop_name == "X-SOKOIUR-ANREDE":
            data["Anrede"] = val
            data["anrede"] = val
        elif prop_name == "X-SOKOIUR-BRIEFANREDE":
            data["Briefanrede"] = val
            data["briefanrede"] = val
        elif prop_name == "ADR":
            parts = [vcard_unescape(p) for p in val_part.split(";")]
            if len(parts) > 2 and parts[2].strip():
                data["Strasse"] = parts[2].strip()
                data["strasse"] = parts[2].strip()
            if len(parts) > 3 and parts[3].strip():
                data["Ort"] = parts[3].strip()
                data["ort"] = parts[3].strip()
            if len(parts) > 5 and parts[5].strip():
                data["PLZ"] = parts[5].strip()
                data["plz"] = parts[5].strip()
        elif prop_name == "TEL":
            is_home = "HOME" in params
            is_cell = "CELL" in params
            is_fax = "FAX" in params
            if is_fax:
                key_pc = "FaxPrivat" if is_home else "FaxGeschäftl"
                key_sc = "fax_privat" if is_home else "fax_geschaeftl"
            elif is_cell:
                key_pc = "HandyPrivat" if is_home else "HandyGeschäftl"
                key_sc = "handy_privat" if is_home else "handy_geschaeftl"
            else:
                key_pc = "TelPrivat" if is_home else "TelGeschäftl"
                key_sc = "tel_privat" if is_home else "tel_geschaeftl"
            if not data.get(key_pc):
                data[key_pc] = val
                data[key_sc] = val
        elif prop_name == "EMAIL":
            key_pc = "EMailPrivat" if "HOME" in params else "EMailGeschäftl"
            key_sc = "email_privat" if "HOME" in params else "email_geschaeftl"
            if not data.get(key_pc):
                data[key_pc] = val
                data[key_sc] = val
        elif prop_name == "URL":
            key_pc = "HomepagePrivat" if "HOME" in params else "Homepage"
            key_sc = "homepage_privat" if "HOME" in params else "homepage"
            if not data.get(key_pc):
                data[key_pc] = val
                data[key_sc] = val
        elif prop_name == "ROLE":
            data["Beruf"] = val
            data["beruf"] = val
        elif prop_name == "TITLE":
            data["Funktion"] = val
            data["funktion"] = val
        elif prop_name == "BDAY":
            m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", val)
            formatted = f"{m.group(3)}.{m.group(2)}.{m.group(1)}" if m else val
            data["Geburtsdatum"] = formatted
            data["geburtsdatum"] = formatted
        elif prop_name == "NOTE":
            note_lines = val.splitlines()
            if note_lines:
                data["Bemerkung1"] = note_lines[0]
                data["Bemerkungen1"] = note_lines[0]
                data["bemerkung1"] = note_lines[0]
                data["bemerkungen1"] = note_lines[0]
            if len(note_lines) > 1:
                b2 = " ".join(note_lines[1:])
                data["Bemerkung2"] = b2
                data["Bemerkungen2"] = b2
                data["bemerkung2"] = b2
                data["bemerkungen2"] = b2
        elif prop_name == "REV":
            data["RemoteRev"] = val

    name_parsed = data.get("Name", "")
    vorname_parsed = data.get("Vorname", "")
    if _ist_vorname_namen_ohne_letztes_wort(name_parsed, vorname_parsed):
        data["Vorname"] = ""
        data["vorname"] = ""
        data["_auto_filtered_vorname"] = vorname_parsed

    return data


class NextcloudCardDavClient:
    """Leichtgewichtiger CardDAV-Client über Python-Standardbibliothek (HTTPS + BasicAuth)."""

    def __init__(self, nextcloud_url: str, username: str, carddav_url: str, app_password: str, timeout: int = 20):
        self.nextcloud_url = nextcloud_url.strip().rstrip("/")
        self.username = username.strip()
        self.carddav_url = self._normalize_carddav_url(nextcloud_url, username, carddav_url)
        self.app_password = app_password
        self.timeout = timeout

        if not self.carddav_url.lower().startswith("https://"):
            raise ValueError("Aus Sicherheitsgründen sind nur HTTPS-Verbindungen zulässig.")

        token = base64.b64encode(f"{self.username}:{self.app_password}".encode("utf-8")).decode("ascii")
        self.auth_header = f"Basic {token}"
        self.ssl_ctx = ssl.create_default_context()

    @staticmethod
    def _normalize_carddav_url(nc_url: str, user: str, cdav_url: str) -> str:
        raw = cdav_url.strip()
        if raw.lower().startswith(("http://", "https://")):
            return raw if raw.endswith("/") else f"{raw}/"
        base = nc_url.strip().rstrip("/")
        if raw.startswith("/"):
            full = f"{base}{raw}"
        elif raw:
            full = f"{base}/remote.php/dav/addressbooks/users/{urllib.parse.quote(user)}/{urllib.parse.quote(raw)}/"
        else:
            full = f"{base}/remote.php/dav/addressbooks/users/{urllib.parse.quote(user)}/contacts/"
        return full if full.endswith("/") else f"{full}/"

    def _request(self, method: str, url: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        req_headers = {
            "Authorization": self.auth_header,
            "User-Agent": f"SokoIur-NcSiSync/{APP_VERSION}",
        }
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ssl_ctx) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, resp_headers, resp.read()
        except urllib.error.HTTPError as exc:
            err_body = exc.read() if exc.fp else b""
            err_txt = err_body[:1200].decode("utf-8", errors="ignore")
            m_sabre = re.search(r"<s:message>(.*?)</s:message>", err_txt, flags=re.DOTALL | re.IGNORECASE)
            if m_sabre:
                sabre_msg = re.sub(r"\s+", " ", m_sabre.group(1)).strip()
                raise RuntimeError(f"HTTP {exc.code} ({exc.reason}) bei {method} {url}: {sabre_msg} | {err_txt}") from exc
            raise RuntimeError(f"HTTP {exc.code} ({exc.reason}) bei {method} {url}: {err_txt}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Netzwerk-/TLS-Fehler bei {url}: {exc.reason}") from exc

    def test_connection(self) -> tuple[bool, str]:
        propfind_xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<d:propfind xmlns:d="DAV:" xmlns:cs="http://calendarserver.org/ns/">'
            b"<d:prop><d:displayname/><cs:getctag/></d:prop>"
            b"</d:propfind>"
        )
        status, _, raw = self._request(
            "PROPFIND",
            self.carddav_url,
            body=propfind_xml,
            headers={"Depth": "0", "Content-Type": "application/xml; charset=utf-8"},
        )
        if status not in (200, 207):
            return False, f"Unerwarteter Statuscode: {status}"
        root = ET.fromstring(raw)
        disp = ""
        ctag = ""
        for el in root.iter():
            tag = el.tag.split("}")[-1].lower()
            if tag == "displayname" and el.text:
                disp = el.text.strip()
            elif tag == "getctag" and el.text:
                ctag = el.text.strip()
        return True, f"Verbunden mit Adressbuch '{disp or self.carddav_url}' (CTag: {ctag or 'n/a'})"

    def count_vcards(self) -> int:
        report_xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<card:addressbook-query xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
            b"<d:prop><d:getetag/></d:prop>"
            b"</card:addressbook-query>"
        )
        _, _, raw = self._request(
            "REPORT",
            self.carddav_url,
            body=report_xml,
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
        )
        root = ET.fromstring(raw)
        count = 0
        for resp in root.iter():
            if resp.tag.split("}")[-1].lower() != "response":
                continue
            for child in resp.iter():
                if child.tag.split("}")[-1].lower() == "getetag" and (child.text or "").strip():
                    count += 1
                    break
        return count

    def fetch_all_vcards(self) -> list[dict[str, str]]:
        report_xml = (
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<card:addressbook-query xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">'
            b"<d:prop><d:getetag/><card:address-data/></d:prop>"
            b"</card:addressbook-query>"
        )
        _, _, raw = self._request(
            "REPORT",
            self.carddav_url,
            body=report_xml,
            headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
        )
        root = ET.fromstring(raw)
        items: list[dict[str, str]] = []
        for resp in root.iter():
            if resp.tag.split("}")[-1].lower() != "response":
                continue
            href = ""
            etag = ""
            vcard_raw = ""
            for child in resp.iter():
                t = child.tag.split("}")[-1].lower()
                if t == "href" and child.text:
                    href = child.text.strip()
                elif t == "getetag" and child.text:
                    etag = child.text.strip().strip('"')
                elif t == "address-data" and child.text:
                    vcard_raw = child.text
            if vcard_raw:
                items.append({"href": href, "etag": etag, "vcard": vcard_raw})
        return items

    def get_remote_etag(self, uid_value: str) -> str:
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", uid_value) + ".vcf"
        target_url = urllib.parse.urljoin(self.carddav_url, safe_name)
        try:
            _, resp_headers, _ = self._request("HEAD", target_url)
            return resp_headers.get("etag", "").strip('"')
        except Exception:
            return ""

    def put_vcard(self, uid_value: str, vcard_text: str, etag: str = "") -> str:
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", uid_value) + ".vcf"
        target_url = urllib.parse.urljoin(self.carddav_url, safe_name)
        headers = {"Content-Type": "text/vcard; charset=utf-8"}
        if etag:
            headers["If-Match"] = f'"{etag.strip(chr(34))}"'
        else:
            headers["If-None-Match"] = "*"
        _, resp_headers, _ = self._request("PUT", target_url, body=vcard_text.encode("utf-8"), headers=headers)
        return resp_headers.get("etag", "").strip('"')

    def delete_vcard(self, href: str = "", uid_value: str = "", etag: str = "") -> None:
        if href:
            target_url = urllib.parse.urljoin(self.carddav_url, href)
        else:
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", uid_value) + ".vcf"
            target_url = urllib.parse.urljoin(self.carddav_url, safe_name)
        headers: dict[str, str] = {}
        if etag:
            headers["If-Match"] = f'"{etag.strip(chr(34))}"'
        try:
            self._request("DELETE", target_url, headers=headers or None)
        except RuntimeError as exc:
            if "HTTP 412" in str(exc) and headers:
                self._request("DELETE", target_url)
            else:
                raise


# ---------------------------------------------------------------------------
# Headless Status-Box (--nogui --statusbox)
# ---------------------------------------------------------------------------

class HeadlessStatusBox:
    """Optionale Statusbox für --nogui-Läufe ('x von y Adressen bearbeitet'), die nach Beenden automatisch schließt."""

    def __init__(self, title: str = "SokoIur NcSiSync – Status"):
        self.title = title
        self._queue: list[tuple[str, object]] = []
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._root: tk.Tk | None = None
        self._status_var: tk.StringVar | None = None
        self._detail_var: tk.StringVar | None = None
        self._pbar: ttk.Progressbar | None = None
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def _run_loop(self) -> None:
        try:
            root = tk.Tk()
            root.title(self.title)
            root.attributes("-topmost", True)
            root.resizable(False, False)
            w, h = 480, 130
            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()
            x = max(0, (sw - w) // 2)
            y = max(0, (sh - h) // 2)
            root.geometry(f"{w}x{h}+{x}+{y}")

            frm = ttk.Frame(root, padding=14)
            frm.pack(fill=tk.BOTH, expand=True)

            self._status_var = tk.StringVar(value="0 von 0 Adressen bearbeitet")
            self._detail_var = tk.StringVar(value="Initialisiere...")

            ttk.Label(frm, textvariable=self._status_var, font=("Segoe UI", 10, "bold")).pack(anchor="w")
            self._pbar = ttk.Progressbar(frm, mode="determinate", maximum=100, value=0)
            self._pbar.pack(fill=tk.X, pady=(6, 6))
            ttk.Label(frm, textvariable=self._detail_var, font=("Segoe UI", 9), foreground="#334155").pack(anchor="w")

            self._root = root
            self._ready.set()

            def _poll() -> None:
                if self._closed.is_set():
                    try:
                        root.destroy()
                    except Exception:
                        pass
                    return
                with self._lock:
                    pending = list(self._queue)
                    self._queue.clear()
                for kind, payload in pending:
                    if kind == "update" and isinstance(payload, tuple):
                        done, total, detail = payload
                        if self._status_var is not None:
                            self._status_var.set(f"{done} von {total} Adressen bearbeitet")
                        if self._detail_var is not None:
                            self._detail_var.set(str(detail or ""))
                        if self._pbar is not None:
                            self._pbar.configure(maximum=max(1, int(total)), value=int(done))
                    elif kind == "close":
                        self._closed.set()
                        try:
                            root.destroy()
                        except Exception:
                            pass
                        return
                try:
                    root.after(50, _poll)
                except Exception:
                    pass

            root.after(50, _poll)
            root.mainloop()
        except Exception:
            self._ready.set()

    def update(self, done: int, total: int, detail: str = "") -> None:
        if self._closed.is_set():
            return
        with self._lock:
            self._queue.append(("update", (done, total, detail)))

    def close(self) -> None:
        if self._closed.is_set():
            return
        with self._lock:
            self._queue.append(("close", None))
        self._thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# Hauptanwendung: SokoIur NcSiSync (nur voller Online-Modus, reines PostgreSQL)
# ---------------------------------------------------------------------------

class SokoIurNcSiSyncApp:
    SEKTION_LOKAL = "ncsisync"
    HELP_REL_PATH = "html/SokoIur_Akte_Hilfe.html"
    HELP_FILENAME = "SokoIur_Akte_Hilfe.html"
    CHANGELOG_REL_PATH = "html/changelog.html"
    CHANGELOG_FILENAME = "changelog.html"

    DEFAULT_FONT_FAMILY = "Segoe UI"
    DEFAULT_FONT_SIZE = 10
    DEFAULT_FIELD_IPADY = 2

    CRED_TARGET_PREFIX = "SokoIur_NcAdressSync"
    DEFAULT_DIENST_NAME = "SokoIurNcSiSyncDienst"
    DEFAULT_DIENST_ANZEIGENAME = "SokoIur NcSiSync Dienst"
    DEFAULT_INTERVALL_MINUTEN = 15

    ABGLEICH_FELDER: list[tuple[str, tuple[str, ...], str]] = [
        ("Name", ("Name", "name"), "Name"),
        ("Vorname", ("Vorname", "vorname"), "Vorname"),
        ("Titel", ("Titel", "titel"), "Titel"),
        ("Anrede", ("Anrede", "anrede"), "Anrede"),
        ("Straße", ("Strasse", "Straße", "strasse"), "Strasse"),
        ("PLZ", ("PLZ", "plz"), "PLZ"),
        ("Ort", ("Ort", "ort"), "Ort"),
        ("Telefon geschäftl.", ("TelGeschäftl", "Telgeschäftl", "tel_geschaeftl"), "TelGeschäftl"),
        ("Handy geschäftl.", ("HandyGeschäftl", "Handygeschäftl", "handy_geschaeftl"), "HandyGeschäftl"),
        ("Telefon privat", ("TelPrivat", "tel_privat"), "TelPrivat"),
        ("Handy privat", ("HandyPrivat", "handy_privat"), "HandyPrivat"),
        ("E-Mail geschäftl.", ("EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl"), "EMailGeschäftl"),
        ("E-Mail privat", ("EMailPrivat", "Emailprivat", "email_privat"), "EMailPrivat"),
        ("Geburtsdatum", ("Geburtsdatum", "geburtsdatum"), "Geburtsdatum"),
        ("Bemerkung 1", ("Bemerkung1", "Bemerkungen1", "bemerkung1"), "Bemerkung1"),
        ("Bemerkung 2", ("Bemerkung2", "Bemerkungen2", "bemerkung2"), "Bemerkung2"),
    ]

    def __init__(self, root: tk.Tk | None, cli_args: list[str], version: str = APP_VERSION, stand_datum: str = APP_DATE):
        self.root = root
        self.cli_args = [a.strip() for a in cli_args]
        ver_akt, stand_akt = _ermittle_aktes_version()
        self.version = (version or ver_akt).lstrip("Vv")
        self.stand_datum = stand_datum or stand_akt
        self.version_text = f"{self.version} vom {self.stand_datum}"

        appdata_root = get_special_folder_26()
        self.pfad_ressourcen: Path = appdata_root / "si_ncsisync"
        self.pw_cache = WorkstationPasswordCache(self.pfad_ressourcen, ttl_seconds=8 * 3600)

        # Gemeinsamer Kern aus si_core (ausschließlich PostgreSQL, keine .mdb)
        self.siu = SiuManager()
        self.db_cfg = DbConfig(backend="postgres", mdb_spiegel_aktiv=False)
        self.repo = AdressRepository(self.siu, self.db_cfg)
        self.sync_siu_path: Path = self.siu.pfad_lokal / "NcAdressSync.siu"

        self.fenster_x: int | None = None
        self.fenster_y: int | None = None
        self.fenster_b: int = 980
        self.fenster_h: int = 640

        self.font_family: str = self.DEFAULT_FONT_FAMILY
        self.font_size: int = self.DEFAULT_FONT_SIZE
        self.field_ipady: int = self.DEFAULT_FIELD_IPADY

        # Verbindungs- und Sicherheitskonfiguration (aus si_konfig -> NcAdressSync.siu)
        self.nextcloud_url: str = ""
        self.nc_benutzer: str = ""
        self.carddav_url: str = ""
        self.letzte_vergleich_url: str = ""
        self.cred_target_saved: str = ""
        self.sync_richtung: str = "BIDIREKTIONAL"
        self.auto_sync_beim_start: bool = False
        self.programmpasswort_aktiv: bool = False
        self.programmpasswort_salt: str = ""
        self.programmpasswort_hash: str = ""
        self.encrypted_app_pw_token: str = ""
        self.unlocked_program_password: str = ""
        self.sync_progress_text: str = "Bereit (0 von 0 Adressen synchronisiert)"
        self.db_adress_anzahl: int | None = None
        self.carddav_adress_anzahl: int | None = None
        self.bestand_info_text: str = "PostgreSQL: ? Adressen | CardDAV: ? Adressen"
        self.differenz_info_text: str = "Differenzgründe: noch nicht geprüft"
        self._letzte_differenz_kandidaten: list[dict[str, object]] = []
        self._letzte_verwaiste_nc: list[dict[str, object]] = []
        self.uebersprungen_json_path: Path = self.pfad_ressourcen / "uebersprungen.json"
        self._uebersprungene_vergleich_uids: set[str] = set()
        self._uebersprungene_komische_ids: set[str] = set()
        self._uebersprungene_doppelte_ids: set[str] = set()
        self._uebersprungene_vergleich_meta: dict[str, str] = {}
        self._uebersprungene_komische_meta: dict[str, str] = {}
        self._uebersprungene_doppelte_meta: dict[str, str] = {}
        self._lade_uebersprungene()

        # Lokale Optionen aus [ncsisync] in lokal.siu
        self.interaktiv_korrigieren_pref: bool = False
        self.datum_auto_korrigieren_pref: bool = False
        self.aktenbezug_pruefen_pref: bool = True
        self.aktenbezug_alternativ_pruefen_pref: bool = True
        self._aktenbezug_vor_loeschen_aktiv: bool = True
        self._aktenbezug_alternativ_aktiv: bool = True

        # Passwortschutz für GUI-Aufruf aus si_konfig ([KonfigSicherheit] in netz.siu / lokal.siu)
        self.konfig_pw_aktiv: bool = False
        self.konfig_pw_salt: str = ""
        self.konfig_pw_hash: str = ""
        self._konfig_pw_geprueft: bool = False

        # Systemstatus (ausschließlich aus systemstatus.json, 4-Farben-Ampel)
        self.systemstatus: dict[str, object] = {}
        self.lbl_ampel_symbol: tk.Label | None = None
        self.footer_status_var: tk.StringVar | None = None
        self._sync_laeuft: bool = False
        self._status_poll_after_id: str | None = None

        self.cli_overrides = self._parse_cli_args(self.cli_args)
        self.no_gui: bool = bool(self.cli_overrides.get("no_gui"))
        self.cli_aufruf: bool = bool(
            self.no_gui
            or self.cli_overrides.get("dienst_run")
            or self.cli_overrides.get("auto_sync")
            or self.cli_overrides.get("silent")
        )
        self.status_box_enabled: bool = bool(self.cli_overrides.get("status_box"))
        self._headless_status_box: HeadlessStatusBox | None = None
        self.var_datum_auto_korrigieren: tk.BooleanVar | None = None
        self.var_interaktiv_korrigieren: tk.BooleanVar | None = None
        self.var_aktenbezug_pruefen: tk.BooleanVar | None = None
        self.var_aktenbezug_alternativ_pruefen: tk.BooleanVar | None = None

        self.lokal_siu_einlesen_schnell()
        self.sync_konfiguration_laden()
        self.systemstatus = self._aktualisiere_systemstatus()

        if self.no_gui:
            return

        self.fenster_aufbauen()
        self._fenster_sichtbar_machen()
        self._aktualisiere_systemstatus()
        self.root.after(20, self._startup_checks_async)

    # -----------------------------------------------------------------------
    # Systemstatus (4-Farben-Ampel, ausschließlich systemstatus.json, voller Online-Modus)
    # -----------------------------------------------------------------------

    def _aktualisiere_systemstatus(self) -> dict[str, object]:
        status = pruefe_netz_und_postgres_status(
            self.siu,
            pg_host=self.db_cfg.pg_host,
            pg_port=self.db_cfg.pg_port,
        )
        self.systemstatus = status
        voller_online = bool(status.get("pg_online")) and bool(status.get("netz_online"))

        if self.lbl_ampel_symbol is not None and self.lbl_ampel_symbol.winfo_exists():
            self.lbl_ampel_symbol.configure(fg=str(status.get("ampel_farbe") or "#dc2626"))

        if self.footer_status_var is not None:
            ampel_txt = str(status.get("ampel_text") or "")
            if voller_online:
                self.footer_status_var.set(f"{ampel_txt}  |  Voller Online-Modus aktiv (PostgreSQL)")
            else:
                self.footer_status_var.set(
                    f"{ampel_txt}  |  GESPERRT: NcSiSync erfordert vollen Online-Modus (PG online & Netz online)!"
                )

        if self.root is not None and self.root.winfo_exists():
            titel_tag = "PG-ONLINE" if voller_online else "GESPERRT (NICHT VOLL ONLINE)"
            self.root.title(f"SokoIur NcSiSync V{self.version} [{titel_tag}]")

        self._aktualisiere_aktions_buttons_status()
        return status

    def _ist_voller_online_modus(self, aktualisieren: bool = True) -> tuple[bool, str]:
        status = self._aktualisiere_systemstatus() if aktualisieren else (self.systemstatus or self._aktualisiere_systemstatus())
        pg_ok = bool(status.get("pg_online"))
        netz_ok = bool(status.get("netz_online"))
        if pg_ok and netz_ok:
            return True, str(status.get("ampel_text") or "PG online | Netz online")
        ampel_txt = str(status.get("ampel_text") or "PG offline | Netz offline")
        return False, (
            f"NcSiSync funktioniert ausschließlich im vollen Online-Modus (PG online & Netz online). "
            f"Aktueller Systemstatus: {ampel_txt}."
        )

    def _aktualisiere_aktions_buttons_status(self) -> None:
        if self.no_gui or self.root is None or not self.root.winfo_exists():
            return
        pg_ok = bool(self.systemstatus.get("pg_online"))
        netz_ok = bool(self.systemstatus.get("netz_online"))
        freigegeben = pg_ok and netz_ok and (not self._sync_laeuft)
        state = "normal" if freigegeben else "disabled"
        for attr in (
            "btn_sync",
            "btn_test",
            "btn_dienst",
            "btn_vergleich_sync",
            "btn_nv_uebernehmen",
            "btn_schnellabgleich",
            "btn_diff_beheben",
            "btn_verwaiste_nc",
            "btn_komische_adressen",
            "btn_doppelte",
        ):
            w = getattr(self, attr, None)
            if w is not None and w.winfo_exists():
                w.configure(state=state)

    def _starte_status_ueberwachung(self) -> None:
        if self.no_gui or self.root is None or not self.root.winfo_exists():
            return
        self._aktualisiere_systemstatus()
        self._status_poll_after_id = self.root.after(4000, self._starte_status_ueberwachung)

    # -----------------------------------------------------------------------
    # Fenster & UI-Hilfen
    # -----------------------------------------------------------------------

    def _fenster_sichtbar_machen(self) -> None:
        if self.root is None:
            return
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass

    def _zentriere_dialog_auf_hauptfenster(self, dlg: tk.Toplevel, breite: int, hoehe: int) -> None:
        """Platziert einen Dialog zentriert im Bereich des Hauptfensters (inkl. Bildschirmgrenzen)."""
        if self.root is None:
            return
        try:
            self.root.update_idletasks()
            dlg.update_idletasks()

            rx = int(self.root.winfo_x())
            ry = int(self.root.winfo_y())
            rw = int(self.root.winfo_width())
            rh = int(self.root.winfo_height())

            if rw < 100:
                rw = self.fenster_b
            if rh < 100:
                rh = self.fenster_h

            x = rx + (rw - breite) // 2
            y = ry + (rh - hoehe) // 2

            sw = int(self.root.winfo_screenwidth())
            sh = int(self.root.winfo_screenheight())
            x = max(0, min(x, max(0, sw - breite)))
            y = max(0, min(y, max(0, sh - hoehe)))

            dlg.geometry(f"{breite}x{hoehe}+{x}+{y}")
        except Exception:
            pass

    def _startup_checks_async(self) -> None:
        if self.root is None:
            return
        threading.Thread(target=self.ressourcen_bereitstellen, daemon=True).start()
        if self.konfig_pw_aktiv and not self._konfig_pw_geprueft:
            if not self._konfig_passwort_fuer_gui_pruefen():
                self._beenden_sofort(exit_code=0)
                return
        self._aktualisiere_systemstatus()
        self.root.after(30, self._aktualisiere_konfig_anzeige_async)
        self.root.after(4000, self._starte_status_ueberwachung)
        if self.cli_overrides.get("auto_sync") or self.auto_sync_beim_start:
            self.root.after(150, lambda: self.sync_starten(silent=bool(self.cli_overrides.get("silent"))))

    def _beenden_sofort(self, exit_code: int = 0) -> None:
        try:
            if self.root is not None:
                self.root.destroy()
        except Exception:
            pass
        sys.exit(exit_code)

    def _ui_schedule(self, callback) -> None:
        if self.no_gui or self.root is None:
            callback()
        else:
            self.root.after(0, callback)

    def _info_meldung(self, titel: str, text: str) -> None:
        if self.no_gui or self.root is None:
            print(f"[{titel}] {text}")
        else:
            messagebox.showinfo(titel, text, parent=self.root)

    def _warn_meldung(self, titel: str, text: str) -> None:
        if self.no_gui or self.root is None:
            print(f"[WARNUNG – {titel}] {text}")
        else:
            messagebox.showwarning(titel, text, parent=self.root)

    def _fehler_meldung(self, titel: str, text: str) -> None:
        if self.no_gui or self.root is None:
            print(f"[FEHLER – {titel}] {text}", file=sys.stderr)
        else:
            messagebox.showerror(titel, text, parent=self.root)

    # -----------------------------------------------------------------------
    # CLI-Parameter, Starter-Befehle (si_konfig / CLI) & Ressourcen
    # -----------------------------------------------------------------------

    def _parse_cli_args(self, args: list[str]) -> dict[str, object]:
        parsed: dict[str, object] = {
            "auto_sync": False,
            "silent": False,
            "no_gui": False,
            "status_box": False,
            "dienst_run": False,
            "dienst_install": False,
            "dienst_update": False,
            "dienst_uninstall": False,
            "intervall_minuten": None,
            "nextcloud_url": "",
            "benutzer": "",
            "carddav_url": "",
            "app_password": "",
            "program_password": "",
        }
        positional: list[str] = []
        for arg in args:
            low = arg.lower()
            if low in ("sync", "--sync", "/sync", "auto", "--auto"):
                parsed["auto_sync"] = True
            elif low in ("--silent", "/silent"):
                parsed["silent"] = True
                parsed["auto_sync"] = True
            elif low in ("--nogui", "/nogui", "--no-gui", "/no-gui", "--headless", "/headless"):
                parsed["no_gui"] = True
                parsed["auto_sync"] = True
                parsed["silent"] = True
            elif low in ("--statusbox", "/statusbox", "--show-status", "/show-status"):
                parsed["status_box"] = True
            elif low in ("--dienst-run", "/dienst-run"):
                parsed["dienst_run"] = True
            elif low in ("--dienst-install", "/dienst-install"):
                parsed["dienst_install"] = True
            elif low in ("--dienst-update", "/dienst-update"):
                parsed["dienst_update"] = True
            elif low in ("--dienst-uninstall", "/dienst-uninstall"):
                parsed["dienst_uninstall"] = True
            elif low.startswith("--intervall="):
                try:
                    parsed["intervall_minuten"] = max(1, int(arg.split("=", 1)[1].strip()))
                except ValueError:
                    pass
            elif low.startswith("--url="):
                parsed["nextcloud_url"] = arg.split("=", 1)[1].strip()
            elif low.startswith("--user="):
                parsed["benutzer"] = arg.split("=", 1)[1].strip()
            elif low.startswith("--carddav="):
                parsed["carddav_url"] = arg.split("=", 1)[1].strip()
            elif low.startswith("--pw="):
                parsed["app_password"] = arg.split("=", 1)[1]
            elif low.startswith("--progpw="):
                parsed["program_password"] = arg.split("=", 1)[1]
            elif low.startswith("progpw="):
                parsed["program_password"] = arg.split("=", 1)[1]
            elif not arg.startswith("-"):
                positional.append(arg)

        if len(positional) >= 1 and positional[0].lower() not in ("sync", "auto") and not positional[0].lower().startswith("progpw="):
            parsed["nextcloud_url"] = positional[0]
        if len(positional) >= 2:
            parsed["benutzer"] = positional[1]
        if len(positional) >= 3:
            parsed["carddav_url"] = positional[2]
        if len(positional) >= 4:
            parsed["program_password"] = positional[3]

        return parsed

    def get_cli_sync_command(self) -> str:
        """Ermittelt den vollständigen Kommandozeilen-Befehl inkl. Pfad für Sync ohne GUI."""
        kandidaten = [
            Path(__file__).resolve().parent / "NcSiSync.exe",
            self.siu.pfad_prog / "NcSiSync.exe",
        ]
        exe_pfad = ""
        for cand in kandidaten:
            if cand.exists():
                exe_pfad = str(cand)
                break
        if not exe_pfad:
            if getattr(sys, "frozen", False):
                exe_pfad = str(Path(sys.executable).resolve())
            else:
                exe_pfad = f'"{Path(__file__).resolve()}"'
        if " " in exe_pfad and not exe_pfad.startswith('"'):
            exe_pfad = f'"{exe_pfad}"'
        return f"{exe_pfad} --sync --nogui --statusbox --progpw=DEIN_PASSWORT"

    def kopiere_cli_befehl_in_zwischenablage(self) -> None:
        if self.root is None:
            return
        cmd = self.get_cli_sync_command()
        self.root.clipboard_clear()
        self.root.clipboard_append(cmd)
        self._log(f"Kommandozeilen-Befehl in Zwischenablage kopiert: {cmd}")
        messagebox.showinfo("Befehl kopiert", f"Der Aufrufbefehl wurde kopiert:\n\n{cmd}", parent=self.root)

    def _ermittle_aktes_verzeichnis(self) -> Path | None:
        """Sucht das Verzeichnis von aktes.exe anhand laufender EXE, SiuManager und lokal.siu."""
        kandidaten: list[Path] = []

        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            kandidaten.append(exe_dir / "aktes.exe")

        script_dir = Path(__file__).resolve().parent
        kandidaten.extend([
            script_dir / "aktes.exe",
            self.siu.pfad_prog / "aktes.exe",
            self.siu.pfad_lokal / "aktes.exe",
            self.siu.pfad_netz / "aktes.exe",
        ])

        lokal_siu = self._find_lokal_siu()
        if lokal_siu is not None and lokal_siu.exists():
            cp = read_ini_safe(lokal_siu)
            for sec, key in (
                ("Pfade", "ProgrammPfad"),
                ("Pfade", "ProgPfad"),
                ("Pfade", "AktePfad"),
                (self.SEKTION_LOKAL, "AktePfad"),
            ):
                raw = get_ini_ci(cp, sec, key, "").strip().strip('"')
                if not raw:
                    continue
                p = Path(raw)
                kandidaten.append(p if p.name.lower() == "aktes.exe" else p / "aktes.exe")

        for cand in kandidaten:
            try:
                if cand.exists() and cand.is_file():
                    return cand.parent
            except OSError:
                continue
        return None

    def si_konfig_oeffnen(self) -> None:
        """Startet si_konfig bevorzugt aus dem tatsächlichen aktes.exe-Verzeichnis."""
        akte_dir = self._ermittle_aktes_verzeichnis()
        script_dir = Path(__file__).resolve().parent

        clean_env = dict(os.environ)
        for key in ("_MEIPASS", "_PYI_ARCHIVE_FILE", "_PYI_SPLASH_IPC", "_PYI_APPLICATION_HOME_DIR"):
            clean_env.pop(key, None)

        exe_candidates: list[Path] = []
        if akte_dir is not None:
            exe_candidates.append(akte_dir / "si_konfig.exe")
        exe_candidates.extend([
            script_dir / "si_konfig.exe",
            self.siu.pfad_prog / "si_konfig.exe",
        ])

        for exe_cand in exe_candidates:
            if not exe_cand.exists():
                continue
            internal_dir = exe_cand.parent / "_internal"
            if getattr(sys, "frozen", False) and not internal_dir.exists():
                self._log(f"Überspringe unvollständige si_konfig.exe (kein _internal): {exe_cand}")
                continue
            subprocess.Popen([str(exe_cand)], cwd=str(exe_cand.parent), env=clean_env)
            self._log(f"si_konfig gestartet: {exe_cand}")
            return

        py_candidates = [
            *([akte_dir / "si_konfig.py"] if akte_dir is not None else []),
            script_dir / "si_konfig.py",
            _PROJECT_ROOT / "si_konfig" / "si_konfig.py",
            self.siu.pfad_prog / "si_konfig.py",
        ]
        for py_cand in py_candidates:
            if py_cand.exists():
                subprocess.Popen([sys.executable, str(py_cand)], cwd=str(py_cand.parent), env=clean_env)
                self._log(f"si_konfig gestartet: {py_cand}")
                return

        messagebox.showinfo(
            "Konfiguration in si_konfig",
            "Die Nextcloud- und PostgreSQL-Einstellungen werden zentral im Programm 'si_konfig' verwaltet.\n\n"
            "Bitte starten Sie 'si_konfig' über das Startmenü oder Ihr SokoIur-Programmverzeichnis "
            "und klicken Sie hier anschließend auf 'Konfiguration neu laden'.",
            parent=self.root,
        )

    def konfiguration_neu_laden(self) -> None:
        self.lokal_siu_einlesen_schnell()
        self.sync_konfiguration_laden()
        self._aktualisiere_systemstatus()
        self._aktualisiere_konfig_anzeige_async()
        self._log("Konfiguration aus si_konfig / NcAdressSync.siu / [ncsisync] neu geladen.")

    def _finde_ncsisync_icon(self) -> Path | None:
        kandidaten = [
            self.pfad_ressourcen / "ncsisync.ico",
            get_bundled_resource("ncsisync.ico"),
            Path(__file__).resolve().parent / "ncsisync.ico",
            self.siu.pfad_prog / "ncsisync.ico",
            self.siu.pfad_netz / "ncsisync.ico",
        ]
        for ic in kandidaten:
            if ic is not None and ic.exists() and ic.is_file():
                return ic
        return None

    def ressourcen_bereitstellen(self) -> None:
        r"""Stellt Hilfe, Changelog und ncsisync.ico unter %APPDATA%\si_ncsisync bereit."""
        try:
            self.pfad_ressourcen.mkdir(parents=True, exist_ok=True)
            html_dir = self.pfad_ressourcen / "html"
            html_dir.mkdir(parents=True, exist_ok=True)

            for rel_path, fname in (
                (self.HELP_REL_PATH, self.HELP_FILENAME),
                (self.CHANGELOG_REL_PATH, self.CHANGELOG_FILENAME),
            ):
                src = get_bundled_resource(rel_path)
                if src is not None:
                    dst = html_dir / fname
                    if not dst.exists() or src.stat().st_size != dst.stat().st_size:
                        shutil.copy2(src, dst)

            src_ico = self._finde_ncsisync_icon()
            if src_ico is not None:
                dst_ico = self.pfad_ressourcen / "ncsisync.ico"
                if not dst_ico.exists():
                    shutil.copy2(src_ico, dst_ico)
        except OSError:
            pass

    def _hilfe_kapitel_oeffnen(self, anker: str = "") -> None:
        kandidaten = [
            self.pfad_ressourcen / "html" / self.HELP_FILENAME,
            get_bundled_resource(self.HELP_REL_PATH),
            Path(__file__).resolve().parent / "html" / self.HELP_FILENAME,
            self.siu.pfad_prog / "html" / self.HELP_FILENAME,
            self.siu.pfad_netz / "html" / self.HELP_FILENAME,
            self.siu.pfad_lokal / "html" / self.HELP_FILENAME,
        ]
        for kand in kandidaten:
            if kand is not None and kand.exists() and kand.is_file():
                uri = kand.resolve().as_uri()
                if anker:
                    uri = f"{uri}{anker}"
                webbrowser.open(uri)
                return
        self._warn_meldung(
            "Hilfe nicht gefunden",
            f"Die Hilfedatei '{self.HELP_REL_PATH}' wurde nicht gefunden.",
        )

    def hilfe_oeffnen(self, _event=None) -> None:
        self._hilfe_kapitel_oeffnen("#kap10")

    def changelog_oeffnen(self, _event=None) -> None:
        kandidaten = [
            self.pfad_ressourcen / "html" / self.CHANGELOG_FILENAME,
            get_bundled_resource(self.CHANGELOG_REL_PATH),
            Path(__file__).resolve().parent / "html" / self.CHANGELOG_FILENAME,
            self.siu.pfad_prog / "html" / self.CHANGELOG_FILENAME,
            self.siu.pfad_netz / "html" / self.CHANGELOG_FILENAME,
        ]
        for kand in kandidaten:
            if kand is not None and kand.exists() and kand.is_file():
                webbrowser.open(kand.resolve().as_uri())
                return
        self._info_meldung("Changelog", f"SokoIur NcSiSync Version V{self.version_text}")

    # -----------------------------------------------------------------------
    # Konfiguration über si_core lesen (lokal.siu [ncsisync] + netz.siu + NcAdressSync.siu)
    # -----------------------------------------------------------------------

    def _find_lokal_siu(self) -> Path | None:
        for name in ("lokal.siu", "Lokal.siu"):
            p = self.siu.pfad_lokal / name
            if p.exists():
                return p
        return None

    def _target_lokal_siu(self) -> Path:
        return self._find_lokal_siu() or self.siu.lokal_siu_path

    def _lese_konfig_sicherheit(self, lokal_cp, netz_cp) -> tuple[bool, str, str]:
        netz_aktiv = get_ini_ci(netz_cp, "KonfigSicherheit", "PasswortAktiv", "").strip()
        netz_salt = get_ini_ci(netz_cp, "KonfigSicherheit", "Salt", "").strip()
        netz_hash = get_ini_ci(netz_cp, "KonfigSicherheit", "Hash", "").strip()

        if netz_aktiv != "" or netz_salt or netz_hash:
            aktiv = netz_aktiv == "1"
            return aktiv and bool(netz_salt) and bool(netz_hash), netz_salt, netz_hash

        lokal_aktiv = get_ini_ci(lokal_cp, "KonfigSicherheit", "PasswortAktiv", "0").strip() == "1"
        lokal_salt = get_ini_ci(lokal_cp, "KonfigSicherheit", "Salt", "").strip()
        lokal_hash = get_ini_ci(lokal_cp, "KonfigSicherheit", "Hash", "").strip()
        return lokal_aktiv and bool(lokal_salt) and bool(lokal_hash), lokal_salt, lokal_hash

    def _konfig_passwort_fuer_gui_pruefen(self) -> bool:
        """Prüft beim GUI-Start das in si_konfig ([KonfigSicherheit]) hinterlegte Passwort."""
        if not self.konfig_pw_aktiv:
            self._konfig_pw_geprueft = True
            return True
        if self.root is None:
            return False

        for versuch in range(1, 4):
            dlg = tk.Toplevel(self.root)
            dlg.title("SokoIur NcSiSync – Konfigurationspasswort")
            dlg.transient(self.root)
            dlg.grab_set()
            dlg.resizable(False, False)

            result: dict[str, str | None] = {"pw": None}
            frm = ttk.Frame(dlg, padding=14)
            frm.pack(fill=tk.BOTH, expand=True)
            ttk.Label(
                frm,
                text=f"GUI-Aufruf durch si_konfig geschützt. Passwort eingeben (Versuch {versuch} von 3):",
            ).pack(anchor="w", pady=(0, 8))

            pw_var = tk.StringVar()
            ent = ttk.Entry(frm, textvariable=pw_var, show="*", width=36)
            ent.pack(fill=tk.X, pady=(0, 12))
            ent.focus_set()

            def on_ok(_e=None):
                result["pw"] = pw_var.get()
                dlg.destroy()

            def on_cancel(_e=None):
                result["pw"] = None
                dlg.destroy()

            btns = ttk.Frame(frm)
            btns.pack(fill=tk.X)
            ttk.Button(btns, text="OK", command=on_ok).pack(side=tk.RIGHT, padx=(6, 0))
            ttk.Button(btns, text="Abbrechen", command=on_cancel).pack(side=tk.RIGHT)
            dlg.protocol("WM_DELETE_WINDOW", on_cancel)
            dlg.bind("<Return>", on_ok)
            dlg.bind("<Escape>", on_cancel)
            self._zentriere_dialog_auf_hauptfenster(dlg, 440, 150)
            self.root.wait_window(dlg)

            if result["pw"] is None:
                return False
            if ProgramPasswordCrypto.verify_program_password(result["pw"], self.konfig_pw_salt, self.konfig_pw_hash):
                self._konfig_pw_geprueft = True
                self._fenster_sichtbar_machen()
                return True
            messagebox.showwarning(
                "Falsches Passwort",
                "Das eingegebene Konfigurationspasswort ist nicht korrekt.",
                parent=self.root,
            )

        messagebox.showerror(
            "Zugriff verweigert",
            "Zu viele fehlerhafte Passwortversuche. NcSiSync wird beendet.",
            parent=self.root,
        )
        return False

    def _stelle_ncsisync_schluessel_sicher(self, cp, siu_path: Path) -> None:
        """Stellt den lokalen Konfigurationsabschnitt [ncsisync] in lokal.siu sicher (inkl. Migration)."""
        geaendert = False
        if not cp.has_section(self.SEKTION_LOKAL):
            cp.add_section(self.SEKTION_LOKAL)
            geaendert = True

        # Einmalige Übernahme der Vergleichs-URL aus NcAdressSync.siu falls unter [ncsisync] noch leer
        if not self.letzte_vergleich_url and self.sync_siu_path.exists():
            sync_cp = read_ini_safe(self.sync_siu_path)
            migr_url = get_ini_ci(sync_cp, "Vergleichsadressbuch", "LetzteUrl", "").strip()
            if migr_url:
                self.letzte_vergleich_url = migr_url

        defaults: dict[str, str] = {
            "X": str(self.fenster_x if self.fenster_x is not None else 40),
            "Y": str(self.fenster_y if self.fenster_y is not None else 40),
            "Breite": str(self.fenster_b),
            "Hoehe": str(self.fenster_h),
            "Schriftart": self.font_family,
            "Schriftgroesse": str(self.font_size),
            "LetzteVergleichUrl": self.letzte_vergleich_url,
            "DatumAutoKorrigieren": "1" if self.datum_auto_korrigieren_pref else "0",
            "InteraktivKorrigieren": "1" if self.interaktiv_korrigieren_pref else "0",
            "AktenbezugVorLoeschenPruefen": "1" if self.aktenbezug_pruefen_pref else "0",
            "AktenbezugAlternativPruefen": "1" if self.aktenbezug_alternativ_pruefen_pref else "0",
            "Version": self.version_text,
        }

        vorhandene_keys = {k.lower() for k in cp.options(self.SEKTION_LOKAL)}
        for k, v in defaults.items():
            if k.lower() not in vorhandene_keys:
                cp.set(self.SEKTION_LOKAL, k, v)
                geaendert = True

        if not cp.has_section("Versionen"):
            cp.add_section("Versionen")
            geaendert = True
        if get_ini_ci(cp, "Versionen", "NcSiSync.exe", "") != self.version_text:
            cp.set("Versionen", "NcSiSync.exe", self.version_text)
            geaendert = True

        if geaendert:
            try:
                write_ini_cp1252(siu_path, cp)
            except Exception:
                pass

    def _speichere_ncsisync_optionen(self) -> None:
        try:
            target = self._target_lokal_siu()
            cp = read_ini_safe(target)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            if self.var_datum_auto_korrigieren is not None:
                self.datum_auto_korrigieren_pref = bool(self.var_datum_auto_korrigieren.get())
            if self.var_interaktiv_korrigieren is not None:
                self.interaktiv_korrigieren_pref = bool(self.var_interaktiv_korrigieren.get())
            if self.var_aktenbezug_pruefen is not None:
                self.aktenbezug_pruefen_pref = bool(self.var_aktenbezug_pruefen.get())
            if self.var_aktenbezug_alternativ_pruefen is not None:
                self.aktenbezug_alternativ_pruefen_pref = bool(self.var_aktenbezug_alternativ_pruefen.get())
            self._aktenbezug_vor_loeschen_aktiv = bool(self.aktenbezug_pruefen_pref)
            self._aktenbezug_alternativ_aktiv = bool(self.aktenbezug_alternativ_pruefen_pref)
            cp.set(self.SEKTION_LOKAL, "DatumAutoKorrigieren", "1" if self.datum_auto_korrigieren_pref else "0")
            cp.set(self.SEKTION_LOKAL, "InteraktivKorrigieren", "1" if self.interaktiv_korrigieren_pref else "0")
            cp.set(self.SEKTION_LOKAL, "AktenbezugVorLoeschenPruefen", "1" if self.aktenbezug_pruefen_pref else "0")
            cp.set(self.SEKTION_LOKAL, "AktenbezugAlternativPruefen", "1" if self.aktenbezug_alternativ_pruefen_pref else "0")
            write_ini_cp1252(target, cp)
        except Exception:
            pass

    def lokal_siu_einlesen_schnell(self) -> None:
        try:
            self.siu.reload()
        except Exception:
            pass
        self.sync_siu_path = self.siu.pfad_lokal / "NcAdressSync.siu"

        siu_path = self._find_lokal_siu()
        if siu_path is None:
            missing_path = self.siu.pfad_lokal / "lokal.siu"
            self._fehler_meldung(
                "Achtung!",
                f"Die Konfigurationsdatei {missing_path} fehlt!\nDas Programm wird nun abgebrochen!",
            )
            self._beenden_sofort(exit_code=1)

        cp = read_ini_safe(siu_path)

        # Fenstergeometrie & lokale Schlüssel primär aus [ncsisync], Fallback auf [NcAdressSyncFenster]
        x_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "X", "") or get_ini_ci(cp, "NcAdressSyncFenster", "X", "")
        y_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "Y", "") or get_ini_ci(cp, "NcAdressSyncFenster", "Y", "")
        b_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "Breite", "") or get_ini_ci(cp, "NcAdressSyncFenster", "Breite", "")
        h_raw = (
            get_ini_ci(cp, self.SEKTION_LOKAL, "Hoehe", "")
            or get_ini_ci(cp, self.SEKTION_LOKAL, "Höhe", "")
            or get_ini_ci(cp, "NcAdressSyncFenster", "Höhe", "")
            or get_ini_ci(cp, "NcAdressSyncFenster", "Hoehe", "")
        )

        if x_raw != "":
            try:
                self.fenster_x = int(round(float(x_raw.replace(",", "."))))
            except ValueError:
                pass
        if y_raw != "":
            try:
                self.fenster_y = int(round(float(y_raw.replace(",", "."))))
            except ValueError:
                pass
        if b_raw != "":
            try:
                b_val = int(round(float(b_raw.replace(",", "."))))
                if b_val >= 400:
                    self.fenster_b = b_val
            except ValueError:
                pass
        if h_raw != "":
            try:
                h_val = int(round(float(h_raw.replace(",", "."))))
                if h_val >= 300:
                    self.fenster_h = h_val
            except ValueError:
                pass

        saved_family = (
            get_ini_ci(cp, self.SEKTION_LOKAL, "Schriftart", "")
            or get_ini_ci(cp, "AdressDarstellung", "Schriftart", self.DEFAULT_FONT_FAMILY)
        )
        if saved_family:
            self.font_family = saved_family

        sz_raw = (
            get_ini_ci(cp, self.SEKTION_LOKAL, "Schriftgroesse", "")
            or get_ini_ci(cp, "AdressDarstellung", "Schriftgroesse", "")
        )
        if sz_raw:
            try:
                sz_val = int(round(float(sz_raw.replace(",", "."))))
                if 7 <= sz_val <= 24:
                    self.font_size = sz_val
            except ValueError:
                pass

        saved_ipady = get_int_flexible(cp, "AdressDarstellung", "FeldHoehe", self.DEFAULT_FIELD_IPADY)
        if 0 <= saved_ipady <= 14:
            self.field_ipady = saved_ipady

        self.letzte_vergleich_url = get_ini_ci(cp, self.SEKTION_LOKAL, "LetzteVergleichUrl", "").strip()
        self.datum_auto_korrigieren_pref = get_ini_ci(cp, self.SEKTION_LOKAL, "DatumAutoKorrigieren", "0").strip() == "1"
        self.interaktiv_korrigieren_pref = get_ini_ci(cp, self.SEKTION_LOKAL, "InteraktivKorrigieren", "0").strip() == "1"
        aktenbezug_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "AktenbezugVorLoeschenPruefen", "1").strip()
        self.aktenbezug_pruefen_pref = aktenbezug_raw != "0"
        alt_raw = get_ini_ci(cp, self.SEKTION_LOKAL, "AktenbezugAlternativPruefen", "1").strip()
        self.aktenbezug_alternativ_pruefen_pref = alt_raw != "0"
        self._aktenbezug_vor_loeschen_aktiv = bool(self.aktenbezug_pruefen_pref)
        self._aktenbezug_alternativ_aktiv = bool(self.aktenbezug_alternativ_pruefen_pref)

        self._stelle_ncsisync_schluessel_sicher(cp, siu_path)

        netz_cp = (
            self.siu.read_netz_config()
            if hasattr(self.siu, "read_netz_config")
            else configparser.ConfigParser(strict=False, interpolation=None)
        )

        aktiv_ks, salt_ks, hash_ks = self._lese_konfig_sicherheit(cp, netz_cp)
        self.konfig_pw_aktiv = aktiv_ks
        self.konfig_pw_salt = salt_ks
        self.konfig_pw_hash = hash_ks

        # Ausschließlich PostgreSQL, keine .mdb-Spiegelung
        basis_cfg = lade_db_config_aus_siu(self.siu)
        self.db_cfg = DbConfig(
            backend="postgres",
            mdb_spiegel_aktiv=False,
            pg_host=basis_cfg.pg_host,
            pg_port=basis_cfg.pg_port,
            pg_dbname=basis_cfg.pg_dbname or "sokoiur_adressen",
            pg_user=basis_cfg.pg_user,
            pg_password=basis_cfg.pg_password,
            pg_sslmode=basis_cfg.pg_sslmode or "prefer",
        )
        self.repo = AdressRepository(self.siu, self.db_cfg)

    def speichere_fenster_geometrie(self) -> None:
        if self.root is None:
            return
        try:
            if not self.root.winfo_exists() or self.root.state() == "iconic":
                return
            self.root.update_idletasks()
            x = int(self.root.winfo_x())
            y = int(self.root.winfo_y())
            w = int(self.root.winfo_width())
            h = int(self.root.winfo_height())
            if w < 300 or h < 200 or x < -3000 or y < -3000:
                return
            target_ini = self._target_lokal_siu()
            cp = read_ini_safe(target_ini)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "X", str(x))
            cp.set(self.SEKTION_LOKAL, "Y", str(y))
            cp.set(self.SEKTION_LOKAL, "Breite", str(w))
            cp.set(self.SEKTION_LOKAL, "Hoehe", str(h))
            write_ini_cp1252(target_ini, cp)
        except Exception:
            pass

    def _cred_target(self) -> str:
        if self.cred_target_saved:
            return self.cred_target_saved
        user_part = re.sub(r"[^A-Za-z0-9_.-]", "_", self.nc_benutzer or "default")
        return f"{self.CRED_TARGET_PREFIX}:{user_part}"

    def sync_konfiguration_laden(self) -> None:
        cp = read_ini_safe(self.sync_siu_path)
        self.nextcloud_url = get_ini_ci(cp, "Nextcloud", "NextcloudUrl", "")
        self.nc_benutzer = get_ini_ci(cp, "Nextcloud", "Benutzer", "")
        self.carddav_url = get_ini_ci(cp, "Nextcloud", "CardDavUrl", "")
        if not self.letzte_vergleich_url:
            self.letzte_vergleich_url = get_ini_ci(cp, "Vergleichsadressbuch", "LetzteUrl", "")
        self.cred_target_saved = get_ini_ci(cp, "Nextcloud", "CredTarget", "")
        self.sync_richtung = get_ini_ci(cp, "Sync", "Richtung", "BIDIREKTIONAL") or "BIDIREKTIONAL"
        self.auto_sync_beim_start = get_ini_ci(cp, "Sync", "AutoSyncStart", "0") == "1"

        self.programmpasswort_aktiv = get_ini_ci(cp, "Sicherheit", "ProgrammpasswortAktiv", "0") == "1"
        self.programmpasswort_salt = get_ini_ci(cp, "Sicherheit", "Salt", "")
        self.programmpasswort_hash = get_ini_ci(cp, "Sicherheit", "Hash", "")
        self.encrypted_app_pw_token = get_ini_ci(cp, "Sicherheit", "AppPasswortEnc", "")

        if self.cli_overrides.get("nextcloud_url"):
            self.nextcloud_url = str(self.cli_overrides["nextcloud_url"])
        if self.cli_overrides.get("benutzer"):
            self.nc_benutzer = str(self.cli_overrides["benutzer"])
            self.cred_target_saved = ""
        if self.cli_overrides.get("carddav_url"):
            self.carddav_url = str(self.cli_overrides["carddav_url"])
        if self.cli_overrides.get("program_password"):
            self.unlocked_program_password = str(self.cli_overrides["program_password"])

    def _get_effective_app_password(self) -> str:
        if self.cli_overrides.get("app_password"):
            return str(self.cli_overrides["app_password"]).strip()

        if self.programmpasswort_aktiv and self.encrypted_app_pw_token:
            pw = self.unlocked_program_password or self.pw_cache.load("program_pw")
            if not pw and not self.no_gui:
                pw = self._frage_programmpasswort()
            if not pw:
                raise ValueError("Sync-Programmpasswort wurde nicht eingegeben (im --nogui-Modus per --progpw=... übergeben).")
            if not ProgramPasswordCrypto.verify_program_password(pw, self.programmpasswort_salt, self.programmpasswort_hash):
                self.pw_cache.clear("program_pw")
                raise ValueError("Das eingegebene Sync-Programmpasswort ist nicht korrekt.")
            self.unlocked_program_password = pw
            return decrypt_with_program_password(self.encrypted_app_pw_token, pw)

        targets_to_try: list[str] = []
        if self.cred_target_saved:
            targets_to_try.append(self.cred_target_saved)
        calc_target = f"{self.CRED_TARGET_PREFIX}:{re.sub(r'[^A-Za-z0-9_.-]', '_', self.nc_benutzer or 'default')}"
        if calc_target not in targets_to_try:
            targets_to_try.append(calc_target)

        for tgt in targets_to_try:
            secret = WinCredentialStore.read_secret(tgt, timeout_sek=1.5)
            if secret:
                return secret

        raise ValueError(
            "Kein Nextcloud App-Passwort hinterlegt. Bitte öffnen Sie 'si_konfig' (Reiter 'Nextcloud, Schutz & Module'), "
            "tragen Sie das Nextcloud App-Passwort ein und klicken Sie dort auf 'Speichern'."
        )

    def _frage_programmpasswort(self) -> str:
        if self.root is None:
            return ""
        dlg = tk.Toplevel(self.root)
        dlg.title("Sync-Programmpasswort erforderlich")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        result = {"pw": ""}
        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frm, text="Bitte geben Sie das in si_konfig festgelegte Sync-Programmpasswort ein:").pack(
            anchor="w", pady=(0, 8)
        )
        initial_pw = self.unlocked_program_password or self.pw_cache.load("program_pw")
        pw_var = tk.StringVar(value=initial_pw)
        ent = ttk.Entry(frm, textvariable=pw_var, show="*", width=36)
        ent.pack(fill=tk.X, pady=(0, 8))
        ent.focus_set()

        merk_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            frm,
            text="Passwort lokal am Arbeitsplatz merken (DPAPI, 8 Std.)",
            variable=merk_var,
        ).pack(anchor="w", pady=(0, 10))

        def ok(_e=None):
            pw_val = pw_var.get()
            result["pw"] = pw_val
            if merk_var.get() and pw_val:
                self.pw_cache.save("program_pw", pw_val)
            else:
                self.pw_cache.clear("program_pw")
            dlg.destroy()

        def cancel(_e=None):
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.pack(fill=tk.X)
        ttk.Button(btns, text="OK", command=ok).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btns, text="Abbrechen", command=cancel).pack(side=tk.RIGHT)
        dlg.bind("<Return>", ok)
        dlg.bind("<Escape>", cancel)
        self._zentriere_dialog_auf_hauptfenster(dlg, 460, 185)
        self.root.wait_window(dlg)
        return result["pw"]

    # -----------------------------------------------------------------------
    # Vergleichsadressbuch (gleicher Benutzer & App-Passwort) abgleichen
    # -----------------------------------------------------------------------

    @staticmethod
    def _kontakt_anzeige_name(rec: dict[str, object]) -> str:
        name = _feld_text(rec, "Name", "name")
        vorname = _feld_text(rec, "Vorname", "vorname")
        if name or vorname:
            return f"{name}, {vorname}".strip(", ")
        return _feld_text(rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid") or "(ohne Name)"

    def _finde_aehnliche_adressen(
        self,
        vergleich_rec: dict[str, object],
        si_rows: list[dict[str, object]],
    ) -> list[tuple[dict[str, object], str]]:
        """Sucht im zentralen SI-Adressbuch nach ähnlichen Adressen zu einem Vergleichseintrag."""
        v_name = _normalisiere_vergleichswert(_feld_text(vergleich_rec, "Name", "name"))
        v_vorname = _normalisiere_vergleichswert(_feld_text(vergleich_rec, "Vorname", "vorname"))
        v_email = _normalisiere_vergleichswert(
            _feld_text(
                vergleich_rec,
                "EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl",
                "EMailPrivat", "Emailprivat", "email_privat",
            )
        )
        v_tel = _normalisiere_vergleichswert(
            _feld_text(
                vergleich_rec,
                "TelGeschäftl", "Telgeschäftl", "tel_geschaeftl",
                "TelPrivat", "tel_privat",
                "HandyGeschäftl", "Handygeschäftl", "handy_geschaeftl",
                "HandyPrivat", "handy_privat",
            )
        )
        v_plz = _normalisiere_vergleichswert(_feld_text(vergleich_rec, "PLZ", "plz"))
        v_ort = _normalisiere_vergleichswert(_feld_text(vergleich_rec, "Ort", "ort"))

        treffer: list[tuple[dict[str, object], str]] = []
        for srec in si_rows:
            s_name = _normalisiere_vergleichswert(_feld_text(srec, "Name", "name"))
            s_vorname = _normalisiere_vergleichswert(_feld_text(srec, "Vorname", "vorname"))
            s_email = _normalisiere_vergleichswert(
                _feld_text(
                    srec,
                    "EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl",
                    "EMailPrivat", "Emailprivat", "email_privat",
                )
            )
            s_tel = _normalisiere_vergleichswert(
                _feld_text(
                    srec,
                    "TelGeschäftl", "Telgeschäftl", "tel_geschaeftl",
                    "TelPrivat", "tel_privat",
                    "HandyGeschäftl", "Handygeschäftl", "handy_geschaeftl",
                    "HandyPrivat", "handy_privat",
                )
            )
            s_plz = _normalisiere_vergleichswert(_feld_text(srec, "PLZ", "plz"))
            s_ort = _normalisiere_vergleichswert(_feld_text(srec, "Ort", "ort"))

            gruende: list[str] = []
            if v_name and s_name:
                if v_name == s_name and v_vorname == s_vorname:
                    gruende.append("Name + Vorname identisch")
                elif v_name == s_name and (not v_vorname or not s_vorname or v_vorname[:3] == s_vorname[:3]):
                    gruende.append("Nachname identisch / Vorname ähnlich")
                elif (v_name in s_name or s_name in v_name) and v_vorname == s_vorname and v_vorname:
                    gruende.append("Name teilidentisch + Vorname gleich")
            if v_email and s_email and v_email == s_email:
                gruende.append("E-Mail identisch")
            if v_tel and s_tel and v_tel == s_tel:
                gruende.append("Telefonnummer identisch")
            if v_name and s_name and v_name == s_name and ((v_plz and v_plz == s_plz) or (v_ort and v_ort == s_ort)):
                gruende.append("Nachname + PLZ/Ort gleich")

            if gruende:
                treffer.append((srec, ", ".join(dict.fromkeys(gruende))))
        return treffer

    def _lade_uebersprungene(self) -> None:
        """Lädt gemerkte Überspringen-Listen dauerhaft aus uebersprungen.json."""
        try:
            if not self.uebersprungen_json_path.exists():
                return
            raw = json.loads(self.uebersprungen_json_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            for key, meta_attr, set_attr in (
                ("vergleich_uids", "_uebersprungene_vergleich_meta", "_uebersprungene_vergleich_uids"),
                ("komische_ids", "_uebersprungene_komische_meta", "_uebersprungene_komische_ids"),
                ("doppelte_gruppen", "_uebersprungene_doppelte_meta", "_uebersprungene_doppelte_ids"),
            ):
                data = raw.get(key)
                if isinstance(data, dict):
                    meta = {str(k): str(v) for k, v in data.items() if str(k).strip()}
                elif isinstance(data, list):
                    meta = {str(k): "" for k in data if str(k).strip()}
                else:
                    meta = {}
                setattr(self, meta_attr, meta)
                setattr(self, set_attr, set(meta.keys()))
        except Exception:
            pass

    def _speichere_uebersprungene(self) -> None:
        """Speichert gemerkte Überspringen-Listen dauerhaft in uebersprungen.json."""
        try:
            self.pfad_ressourcen.mkdir(parents=True, exist_ok=True)
            payload = {
                "vergleich_uids": self._uebersprungene_vergleich_meta,
                "komische_ids": self._uebersprungene_komische_meta,
                "doppelte_gruppen": self._uebersprungene_doppelte_meta,
            }
            tmp_path = self.uebersprungen_json_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(self.uebersprungen_json_path)
        except Exception:
            pass

    def _merke_uebersprungen(self, bereich: str, schluessel: str, stand: str = "") -> None:
        key = str(schluessel or "").strip()
        if not key:
            return
        stamp = (stand or cx_datum_zeit()).strip()
        if bereich == "vergleich":
            self._uebersprungene_vergleich_meta[key] = stamp
            self._uebersprungene_vergleich_uids.add(key)
        elif bereich == "komische":
            self._uebersprungene_komische_meta[key] = stamp
            self._uebersprungene_komische_ids.add(key)
        elif bereich == "doppelte":
            self._uebersprungene_doppelte_meta[key] = stamp
            self._uebersprungene_doppelte_ids.add(key)
        self._speichere_uebersprungene()

    def _entferne_uebersprungen(self, bereich: str, schluessel: str) -> None:
        key = str(schluessel or "").strip()
        if not key:
            return
        if bereich == "vergleich":
            self._uebersprungene_vergleich_meta.pop(key, None)
            self._uebersprungene_vergleich_uids.discard(key)
        elif bereich == "komische":
            self._uebersprungene_komische_meta.pop(key, None)
            self._uebersprungene_komische_ids.discard(key)
        elif bereich == "doppelte":
            self._uebersprungene_doppelte_meta.pop(key, None)
            self._uebersprungene_doppelte_ids.discard(key)
        self._speichere_uebersprungene()

    def _reset_uebersprungene(self, bereich: str) -> None:
        if bereich == "vergleich":
            self._uebersprungene_vergleich_meta.clear()
            self._uebersprungene_vergleich_uids.clear()
        elif bereich == "komische":
            self._uebersprungene_komische_meta.clear()
            self._uebersprungene_komische_ids.clear()
        elif bereich == "doppelte":
            self._uebersprungene_doppelte_meta.clear()
            self._uebersprungene_doppelte_ids.clear()
        self._speichere_uebersprungene()

    def speichere_letzte_vergleich_url(self, url: str) -> None:
        """Speichert die zuletzt verwendete Vergleichsadressbuch-URL unter [ncsisync] in lokal.siu."""
        clean_url = (url or "").strip()
        self.letzte_vergleich_url = clean_url
        if not clean_url:
            return
        try:
            target = self._target_lokal_siu()
            cp = read_ini_safe(target)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "LetzteVergleichUrl", clean_url)
            write_ini_cp1252(target, cp)
        except Exception:
            pass

    def _frage_vergleich_url_dialog(self, titel: str, aktion_label: str) -> str | None:
        if self.root is None:
            return None
        url_dlg = tk.Toplevel(self.root)
        url_dlg.title(titel)
        url_dlg.transient(self.root)
        url_dlg.grab_set()
        self._zentriere_dialog_auf_hauptfenster(url_dlg, 620, 210)

        frm = ttk.Frame(url_dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(
            frm,
            text=f"Benutzer: {self.nc_benutzer}  |  App-Passwort wird aus der bestehenden Konfiguration verwendet.",
            foreground="#1e3a8a",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ttk.Label(frm, text="Vergleichs-URL / Slug:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
        default_cmp_url = self.letzte_vergleich_url if self.letzte_vergleich_url != "" else ""
        url_var = tk.StringVar(value=default_cmp_url)
        url_ent = ttk.Entry(frm, textvariable=url_var)
        url_ent.grid(row=1, column=1, sticky="ew", pady=4)
        url_ent.focus_set()

        ttk.Label(
            frm,
            text="Hinweis: Sie können eine vollständige CardDAV-Adressbuch-URL oder eine Nextcloud-Basis-URL / Adressbuch-Slug angeben.",
            wraplength=580,
            foreground="#475569",
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 10))

        gestartet = {"ok": False, "url": ""}

        def on_starten(_e=None):
            eingabe = url_var.get().strip()
            if not eingabe:
                messagebox.showwarning("URL fehlt", "Bitte eine Nextcloud- oder CardDAV-URL eingeben.", parent=url_dlg)
                return
            gestartet["ok"] = True
            gestartet["url"] = eingabe
            url_dlg.destroy()

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=3, column=0, columnspan=2, sticky="e")
        ttk.Button(btn_row, text=aktion_label, command=on_starten).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(btn_row, text="Abbrechen", command=url_dlg.destroy).pack(side=tk.RIGHT)
        url_dlg.bind("<Return>", on_starten)
        url_dlg.bind("<Escape>", lambda _e: url_dlg.destroy())

        self.root.wait_window(url_dlg)
        if gestartet["ok"]:
            gewaehlte_url = str(gestartet["url"])
            self.speichere_letzte_vergleich_url(gewaehlte_url)
            return gewaehlte_url
        return None

    def _setze_vergleich_buttons_busy(self, busy: bool) -> None:
        self._sync_laeuft = busy
        self._aktualisiere_aktions_buttons_status()

    def _pruefe_schnellabgleich_kandidat(
        self,
        vergleich_rec: dict[str, object],
        si_rows: list[dict[str, object]],
    ) -> tuple[dict[str, object] | None, dict[str, str], str]:
        """
        Prüft, ob zu `vergleich_rec` genau ein SI-Datensatz mit identischem Vor- und Nachnamen
        existiert und im Vergleichsadressfeld nur Felder belegt sind, die im SI-Datensatz leer sind.
        """
        v_vorname = _normalisiere_vergleichswert(_feld_text(vergleich_rec, "Vorname", "vorname"))
        v_name = _normalisiere_vergleichswert(_feld_text(vergleich_rec, "Name", "name"))
        if not v_vorname or not v_name:
            return None, {}, "Vorname oder Nachname im Vergleichsadressbuch fehlt"

        identische_treffer: list[dict[str, object]] = []
        for srec in si_rows:
            s_vorname = _normalisiere_vergleichswert(_feld_text(srec, "Vorname", "vorname"))
            s_name = _normalisiere_vergleichswert(_feld_text(srec, "Name", "name"))
            if s_vorname == v_vorname and s_name == v_name:
                identische_treffer.append(srec)

        if not identische_treffer:
            return None, {}, "Kein Eintrag mit identischem Vor- und Nachnamen in SI-Adressen"
        if len(identische_treffer) > 1:
            return None, {}, f"Mehrdeutig ({len(identische_treffer)} Treffer mit identischem Vor- und Nachnamen in SI)"

        si_rec = identische_treffer[0]
        uebernahmen: dict[str, str] = {}

        for _label, keys, target_key in self.ABGLEICH_FELDER:
            vgb_val = _feld_text(vergleich_rec, *keys)
            si_val = _feld_text(si_rec, *keys)
            if not vgb_val:
                continue
            if si_val:
                return None, {}, f"Feld '{_label}' in SI bereits belegt"
            uebernahmen[target_key] = vgb_val

        if not uebernahmen:
            return None, {}, "Keine neuen/leeren SI-Felder im Vergleichsadressfeld belegt"

        return si_rec, uebernahmen, "Bereit für Schnellabgleich"

    def schnellabgleich_vergleichsadressbuch_dialog(self) -> None:
        if self.root is None:
            return
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._warn_meldung("Voller Online-Modus erforderlich", msg_online)
            return

        self.sync_konfiguration_laden()
        self._aktualisiere_konfig_anzeige_async()

        try:
            app_pw = self._get_effective_app_password()
        except Exception as exc:
            self._fehler_meldung("Zugangsdaten fehlen (si_konfig prüfen)", str(exc))
            return

        if not self.nc_benutzer:
            self._warn_meldung("Benutzer fehlt", "Bitte zuerst einen Nextcloud-Benutzer in 'si_konfig' konfigurieren.")
            return

        eingabe_url = self._frage_vergleich_url_dialog(
            "Schnellabgleich – Vergleichsadressbuch-URL eingeben",
            "Schnellabgleich starten",
        )
        if not eingabe_url:
            return

        self._setze_vergleich_buttons_busy(True)
        self._melde_fortschritt(0, 0, "Schnellabgleich: Verbinde mit Vergleichsadressbuch...")
        self._log(f"[Schnellabgleich] Starte mit Vergleichsadressbuch ({eingabe_url}) ...")

        def worker():
            try:
                cmp_client = NextcloudCardDavClient(
                    nextcloud_url=self.nextcloud_url or eingabe_url,
                    username=self.nc_benutzer,
                    carddav_url=eingabe_url,
                    app_password=app_pw,
                )

                self._melde_fortschritt(0, 0, "Schnellabgleich: Lade SokoIur-Adressen aus PostgreSQL...")
                si_rows = self.repo.lade_alle(order_by="ID")

                self._melde_fortschritt(0, 0, f"Schnellabgleich: Lade Einträge von {cmp_client.carddav_url}...")
                remote_items = cmp_client.fetch_all_vcards()

                total = len(remote_items)
                uebernommen_anz = 0
                geloescht_anz = 0
                uebersprungen_anz = 0
                fehler_anz = 0

                self._melde_fortschritt(0, total, f"Schnellabgleich: {total} Einträge geladen, prüfe...")

                for idx, item in enumerate(remote_items, start=1):
                    parsed = vcard_to_record_dict(item["vcard"])
                    uid_val = _feld_text(parsed, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                    if not uid_val:
                        uid_val = Path(item["href"]).stem
                        _setze_sync_metadaten(parsed, uid_val=uid_val)

                    anzeige = self._kontakt_anzeige_name(parsed)
                    self._melde_fortschritt(idx, total, f"Schnellabgleich: Prüfe '{anzeige}'...")

                    si_rec, uebernahmen, grund = self._pruefe_schnellabgleich_kandidat(parsed, si_rows)
                    if si_rec is None or not uebernahmen:
                        uebersprungen_anz += 1
                        self._ui_schedule(
                            lambda a=anzeige, g=grund: self._log(
                                f"[Schnellabgleich – übersprungen] '{a}': {g}"
                            )
                        )
                        continue

                    try:
                        self._melde_fortschritt(
                            idx, total, f"Schnellabgleich: Übernehme Felder für '{anzeige}'..."
                        )
                        now_stand = cx_datum_zeit()
                        upd_rec = dict(si_rec)
                        for target_key, val_clean in uebernahmen.items():
                            upd_rec[target_key] = val_clean
                            upd_rec[target_key.lower()] = val_clean
                        _setze_sync_metadaten(upd_rec, stand_val=now_stand)

                        self.repo.speichere_adresse(upd_rec, is_new=False)
                        uebernommen_anz += 1

                        for r_i, existing_row in enumerate(si_rows):
                            if existing_row is si_rec:
                                si_rows[r_i] = upd_rec
                                break

                        self._melde_fortschritt(
                            idx, total, f"Schnellabgleich: Lösche '{anzeige}' im Vergleichsadressbuch..."
                        )
                        cmp_client.delete_vcard(
                            href=str(item.get("href") or ""),
                            uid_value=uid_val,
                            etag=str(item.get("etag") or ""),
                        )
                        geloescht_anz += 1

                        felder_txt = ", ".join(uebernahmen.keys())
                        si_id_txt = _feld_text(upd_rec, "ID", "id")
                        self._ui_schedule(
                            lambda a=anzeige, sid=si_id_txt, ft=felder_txt: self._log(
                                f"[Schnellabgleich – OK] '{a}' -> SI-ID={sid} ergänzt ({ft}) und im Vergleichsadressbuch gelöscht."
                            )
                        )
                    except Exception as exc:
                        fehler_anz += 1
                        self._ui_schedule(
                            lambda a=anzeige, err=exc: self._log(
                                f"[Schnellabgleich – Fehler] '{a}': {err}"
                            )
                        )

                ergebnis = {
                    "total": total,
                    "uebernommen": uebernommen_anz,
                    "geloescht": geloescht_anz,
                    "uebersprungen": uebersprungen_anz,
                    "fehler": fehler_anz,
                    "url": cmp_client.carddav_url,
                }
                self._ui_schedule(lambda erg=ergebnis: self._schnellabgleich_fertig(erg))
            except Exception as exc:
                self._ui_schedule(lambda err=exc: self._schnellabgleich_fehler(err))

        threading.Thread(target=worker, daemon=True).start()

    def _schnellabgleich_fertig(self, erg: dict[str, object]) -> None:
        self._setze_vergleich_buttons_busy(False)
        total = int(erg.get("total", 0))
        ueb = int(erg.get("uebernommen", 0))
        gel = int(erg.get("geloescht", 0))
        ueb_skip = int(erg.get("uebersprungen", 0))
        feh = int(erg.get("fehler", 0))
        url = str(erg.get("url", ""))

        status_txt = (
            f"Schnellabgleich fertig: {ueb} übernommen, {gel} gelöscht, "
            f"{ueb_skip} übersprungen, {feh} Fehler"
        )
        self._melde_fortschritt(total if total > 0 else 1, total if total > 0 else 1, status_txt)

        summary = (
            f"Schnellabgleich abgeschlossen ({url}):\n\n"
            f"• Geprüfte Einträge im Vergleichsadressbuch: {total}\n"
            f"• In SokoIur-Adressen ergänzte Datensätze: {ueb}\n"
            f"• Im Vergleichsadressbuch gelöschte Datensätze: {gel}\n"
            f"• Übersprungene Datensätze (nicht identisch / Konfliktfelder): {ueb_skip}\n"
            f"• Fehler: {feh}"
        )
        self._log(
            f"[Schnellabgleich beendet] Geprüft={total}, Übernommen={ueb}, "
            f"Gelöscht={gel}, Übersprungen={ueb_skip}, Fehler={feh}"
        )
        if feh > 0:
            self._warn_meldung("Schnellabgleich mit Fehlern beendet", summary)
        else:
            self._info_meldung("Schnellabgleich abgeschlossen", summary)

    def _schnellabgleich_fehler(self, exc: Exception) -> None:
        self._setze_vergleich_buttons_busy(False)
        err_msg = f"{type(exc).__name__}: {exc}"
        if hasattr(self, "sync_progress_var"):
            self.sync_progress_var.set(f"Schnellabgleich Fehler – {err_msg}")
        self._log(f"[Fehler] Schnellabgleich fehlgeschlagen: {exc}")
        self._fehler_meldung("Schnellabgleich fehlgeschlagen", str(exc))

    def vergleichsadressbuch_abgleichen_dialog(self) -> None:
        """Fragt die Vergleichs-Nextcloud-URL ab (gleicher Benutzer & App-Passwort) und zeigt ähnliche Adressen."""
        if self.root is None:
            return
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._warn_meldung("Voller Online-Modus erforderlich", msg_online)
            return

        self.sync_konfiguration_laden()

        try:
            app_pw = self._get_effective_app_password()
        except Exception as exc:
            self._fehler_meldung("Zugangsdaten fehlen (si_konfig prüfen)", str(exc))
            return

        if not self.nc_benutzer:
            self._warn_meldung("Benutzer fehlt", "Bitte zuerst einen Nextcloud-Benutzer in 'si_konfig' konfigurieren.")
            return

        url_dlg = tk.Toplevel(self.root)
        url_dlg.title("Vergleichsadressbuch – Nextcloud-URL eingeben")
        url_dlg.transient(self.root)
        url_dlg.grab_set()
        self._zentriere_dialog_auf_hauptfenster(url_dlg, 620, 210)

        frm = ttk.Frame(url_dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(
            frm,
            text=f"Benutzer: {self.nc_benutzer}  |  App-Passwort wird aus der bestehenden Konfiguration verwendet.",
            foreground="#1e3a8a",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ttk.Label(frm, text="Vergleichs-URL / Slug:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
        default_cmp_url = self.letzte_vergleich_url or self.nextcloud_url or "https://"
        url_var = tk.StringVar(value=default_cmp_url)
        url_ent = ttk.Entry(frm, textvariable=url_var)
        url_ent.grid(row=1, column=1, sticky="ew", pady=4)
        url_ent.focus_set()

        ttk.Label(
            frm,
            text="Hinweis: Sie können eine vollständige CardDAV-Adressbuch-URL oder eine Nextcloud-Basis-URL / Adressbuch-Slug angeben.",
            wraplength=580,
            foreground="#475569",
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 10))

        gestartet = {"ok": False, "url": ""}

        def on_starten(_e=None):
            eingabe = url_var.get().strip()
            if not eingabe:
                messagebox.showwarning("URL fehlt", "Bitte eine Nextcloud- oder CardDAV-URL eingeben.", parent=url_dlg)
                return
            gestartet["ok"] = True
            gestartet["url"] = eingabe
            url_dlg.destroy()

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=3, column=0, columnspan=2, sticky="e")
        ttk.Button(btn_row, text="Abgleichen", command=on_starten).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(btn_row, text="Abbrechen", command=url_dlg.destroy).pack(side=tk.RIGHT)
        url_dlg.bind("<Return>", on_starten)
        url_dlg.bind("<Escape>", lambda _e: url_dlg.destroy())

        self.root.wait_window(url_dlg)
        if not gestartet["ok"]:
            return

        eingabe_url = str(gestartet["url"])
        self.speichere_letzte_vergleich_url(eingabe_url)
        self._setze_vergleich_buttons_busy(True)

        self._melde_fortschritt(0, 0, "Verbinde mit Vergleichsadressbuch...")
        self._log(f"Starte Einlesen des Vergleichsadressbuchs ({eingabe_url}) ...")

        def worker():
            try:
                cmp_client = NextcloudCardDavClient(
                    nextcloud_url=self.nextcloud_url or eingabe_url,
                    username=self.nc_benutzer,
                    carddav_url=eingabe_url,
                    app_password=app_pw,
                )
                self._melde_fortschritt(0, 0, "Lade zentrales SI-Adressbuch (PostgreSQL)...")
                si_rows = self.repo.lade_alle(order_by="ID")

                self._melde_fortschritt(0, 0, f"Lade vCards von {cmp_client.carddav_url}...")
                remote_items = cmp_client.fetch_all_vcards()

                total = len(remote_items)
                aehnliche_liste: list[dict[str, object]] = []
                self._melde_fortschritt(0, total, f"{total} Einträge eingelesen, prüfe Ähnlichkeiten...")

                for idx, item in enumerate(remote_items, start=1):
                    parsed = vcard_to_record_dict(item["vcard"])
                    uid_val = _feld_text(parsed, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                    if not uid_val:
                        uid_val = Path(item["href"]).stem
                        _setze_sync_metadaten(parsed, uid_val=uid_val)
                    anzeige = self._kontakt_anzeige_name(parsed)
                    self._melde_fortschritt(idx, total, f"Prüfe: {anzeige}")

                    treffer = self._finde_aehnliche_adressen(parsed, si_rows)
                    if treffer:
                        aehnliche_liste.append({
                            "href": item["href"],
                            "etag": item["etag"],
                            "uid": uid_val,
                            "parsed": parsed,
                            "treffer": treffer,
                        })

                self._ui_schedule(
                    lambda cc=cmp_client, sr=si_rows, ri=remote_items, al=aehnliche_liste: self._vergleich_einlesen_fertig(
                        cc, len(sr), len(ri), al
                    )
                )
            except Exception as exc:
                self._ui_schedule(lambda err=exc: self._vergleich_einlesen_fehler(err))

        threading.Thread(target=worker, daemon=True).start()

    def _vergleich_einlesen_fertig(
        self,
        cmp_client: NextcloudCardDavClient,
        si_count: int,
        remote_count: int,
        aehnliche_liste: list[dict[str, object]],
    ) -> None:
        self._setze_vergleich_buttons_busy(False)
        if hasattr(self, "sync_progressbar"):
            max_val = int(self.sync_progressbar["maximum"]) or 1
            self._melde_fortschritt(max_val, max_val, f"Fertig ({len(aehnliche_liste)} ähnliche gefunden)")

        self._log(
            f"[Vergleichsadressbuch] Geprüft: {remote_count} Einträge in '{cmp_client.carddav_url}' "
            f"gegen {si_count} SI-Adressen -> {len(aehnliche_liste)} ähnliche gefunden."
        )

        if not aehnliche_liste:
            self._info_meldung(
                "Vergleichsadressbuch",
                f"Es wurden keine ähnlichen Adressen zwischen '{cmp_client.carddav_url}' und dem zentralen SI-Adressbuch gefunden.",
            )
            return

        self._zeige_vergleichsadressbuch_dialog(cmp_client, aehnliche_liste)

    def _vergleich_einlesen_fehler(self, exc: Exception) -> None:
        self._setze_vergleich_buttons_busy(False)
        err_msg = f"{type(exc).__name__}: {exc}"
        if hasattr(self, "sync_progress_var"):
            self.sync_progress_var.set(f"Fehler beim Einlesen – {err_msg}")
        self._log(f"[Fehler] Vergleichsadressbuch-Abgleich fehlgeschlagen: {exc}")
        self._fehler_meldung("Abgleich fehlgeschlagen", str(exc))

    def nv_uebernehmen_und_loeschen_dialog(self) -> None:
        """
        Vergleicht ein Vergleichsadressbuch wie 'Card-DAV abgleichen' gegen PostgreSQL,
        übernimmt nur Adressen ohne Übereinstimmung/Ähnlichkeit neu in SokoIur und löscht sie dort.
        """
        if self.root is None:
            return
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._warn_meldung("Voller Online-Modus erforderlich", msg_online)
            return

        self.sync_konfiguration_laden()
        self._aktualisiere_konfig_anzeige_async()

        try:
            app_pw = self._get_effective_app_password()
        except Exception as exc:
            self._fehler_meldung("Zugangsdaten fehlen (si_konfig prüfen)", str(exc))
            return

        if not self.nc_benutzer:
            self._warn_meldung("Benutzer fehlt", "Bitte zuerst einen Nextcloud-Benutzer in 'si_konfig' konfigurieren.")
            return

        eingabe_url = self._frage_vergleich_url_dialog(
            "NV übernehmen & löschen – Vergleichsadressbuch-URL eingeben",
            "NV prüfen & übernehmen",
        )
        if not eingabe_url:
            return

        self._setze_vergleich_buttons_busy(True)
        self._melde_fortschritt(0, 0, "NV: Verbinde mit Vergleichsadressbuch...")
        self._log(f"[NV übernehmen & löschen] Starte mit Vergleichsadressbuch ({eingabe_url}) ...")

        def worker():
            try:
                cmp_client = NextcloudCardDavClient(
                    nextcloud_url=self.nextcloud_url or eingabe_url,
                    username=self.nc_benutzer,
                    carddav_url=eingabe_url,
                    app_password=app_pw,
                )

                self._melde_fortschritt(0, 0, "NV: Lade zentrales SI-Adressbuch (PostgreSQL)...")
                si_rows = self.repo.lade_alle(order_by="ID")

                self._melde_fortschritt(0, 0, f"NV: Lade vCards von {cmp_client.carddav_url}...")
                remote_items = cmp_client.fetch_all_vcards()

                total = len(remote_items)
                uebernommen_anz = 0
                geloescht_anz = 0
                uebersprungen_treffer_anz = 0
                fehler_anz = 0

                self._melde_fortschritt(0, total, f"NV: {total} Einträge geladen, prüfe...")

                for idx, item in enumerate(remote_items, start=1):
                    parsed = vcard_to_record_dict(item["vcard"])
                    uid_val = _feld_text(parsed, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                    if not uid_val:
                        uid_val = Path(item["href"]).stem
                        _setze_sync_metadaten(parsed, uid_val=uid_val)

                    anzeige = self._kontakt_anzeige_name(parsed)
                    self._melde_fortschritt(idx, total, f"NV: Prüfe '{anzeige}'...")

                    treffer = self._finde_aehnliche_adressen(parsed, si_rows)
                    if treffer:
                        uebersprungen_treffer_anz += 1
                        continue

                    if not _feld_text(parsed, "Name", "name") and not _feld_text(parsed, "Vorname", "vorname"):
                        fehler_anz += 1
                        self._ui_schedule(
                            lambda a=anzeige: self._log(
                                f"[NV – übersprungen/unvollständig] '{a}': Name und Vorname fehlen."
                            )
                        )
                        continue

                    try:
                        now_stand = cx_datum_zeit()
                        naechste_id = self.siu.naechste_id_holen_und_erhoehen(fallback_start=5)
                        new_uid = uid_val or f"sokoiur-nv-{naechste_id}-{uuid.uuid4().hex[:8]}"
                        new_rec: dict[str, object] = {"ID": naechste_id, "id": naechste_id}
                        _setze_sync_metadaten(new_rec, uid_val=new_uid, stand_val=now_stand)

                        for _label, keys, target_key in self.ABGLEICH_FELDER:
                            val_clean = _feld_text(parsed, *keys)
                            if val_clean:
                                new_rec[target_key] = val_clean
                                new_rec[target_key.lower()] = val_clean

                        self.repo.speichere_adresse(new_rec, is_new=True)
                        uebernommen_anz += 1
                        si_rows.append(new_rec)

                        cmp_client.delete_vcard(
                            href=str(item.get("href") or ""),
                            uid_value=uid_val,
                            etag=str(item.get("etag") or ""),
                        )
                        geloescht_anz += 1

                        self._ui_schedule(
                            lambda a=anzeige, nid=naechste_id: self._log(
                                f"[NV – OK] '{a}' als neue SI-Adresse (ID={nid}) angelegt und im Vergleichsadressbuch gelöscht."
                            )
                        )
                    except Exception as exc:
                        fehler_anz += 1
                        self._ui_schedule(
                            lambda a=anzeige, err=exc: self._log(
                                f"[NV – Fehler] '{a}': {err}"
                            )
                        )

                ergebnis = {
                    "total": total,
                    "uebernommen": uebernommen_anz,
                    "geloescht": geloescht_anz,
                    "uebersprungen_treffer": uebersprungen_treffer_anz,
                    "fehler": fehler_anz,
                    "url": cmp_client.carddav_url,
                }
                self._ui_schedule(lambda erg=ergebnis: self._nv_uebernehmen_fertig(erg))
            except Exception as exc:
                self._ui_schedule(lambda err=exc: self._nv_uebernehmen_fehler(err))

        threading.Thread(target=worker, daemon=True).start()

    def _nv_uebernehmen_fertig(self, erg: dict[str, object]) -> None:
        self._setze_vergleich_buttons_busy(False)
        total = int(erg.get("total", 0))
        ueb = int(erg.get("uebernommen", 0))
        gel = int(erg.get("geloescht", 0))
        skip_match = int(erg.get("uebersprungen_treffer", 0))
        feh = int(erg.get("fehler", 0))
        url = str(erg.get("url", ""))

        status_txt = (
            f"NV fertig: {ueb} neu angelegt, {gel} gelöscht, "
            f"{skip_match} mit Treffer/Ähnlichkeit übersprungen, {feh} Fehler"
        )
        self._melde_fortschritt(total if total > 0 else 1, total if total > 0 else 1, status_txt)

        summary = (
            f"NV übernehmen & löschen abgeschlossen ({url}):\n\n"
            f"• Geprüfte Einträge im Vergleichsadressbuch: {total}\n"
            f"• Neu in SokoIur-Adressen übernommene Einträge: {ueb}\n"
            f"• Im Vergleichsadressbuch gelöschte Einträge: {gel}\n"
            f"• Übersprungene Einträge (Treffer/Ähnlichkeit vorhanden): {skip_match}\n"
            f"• Fehler: {feh}"
        )
        self._log(
            f"[NV beendet] Geprüft={total}, Neu={ueb}, Gelöscht={gel}, "
            f"Treffer/Ähnlich={skip_match}, Fehler={feh}"
        )
        if feh > 0:
            self._warn_meldung("NV übernehmen & löschen mit Fehlern beendet", summary)
        else:
            self._info_meldung("NV übernehmen & löschen abgeschlossen", summary)

    def _nv_uebernehmen_fehler(self, exc: Exception) -> None:
        self._setze_vergleich_buttons_busy(False)
        err_msg = f"{type(exc).__name__}: {exc}"
        if hasattr(self, "sync_progress_var"):
            self.sync_progress_var.set(f"NV Fehler – {err_msg}")
        self._log(f"[Fehler] NV übernehmen & löschen fehlgeschlagen: {exc}")
        self._fehler_meldung("NV übernehmen & löschen fehlgeschlagen", str(exc))

    def _zeige_vergleichsadressbuch_dialog(
        self,
        cmp_client: NextcloudCardDavClient,
        eintraege: list[dict[str, object]],
    ) -> None:
        if self.root is None:
            return

        felder_definition = self.ABGLEICH_FELDER

        def _eintrag_uid(item: dict[str, object], fallback_idx: int) -> str:
            uid_v = str(item.get("uid") or "").strip()
            if uid_v:
                return uid_v
            p_rec = item.get("parsed")
            if isinstance(p_rec, dict):
                uid_p = _feld_text(p_rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                if uid_p:
                    return uid_p
            href_v = str(item.get("href") or "").strip()
            if href_v:
                return Path(href_v).stem
            return f"idx:{fallback_idx}"

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Vergleichsadressbuch – {len(eintraege)} ähnliche Adressen")
        dlg.transient(self.root)
        dlg.grab_set()
        self._zentriere_dialog_auf_hauptfenster(dlg, 1060, 680)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)

        top_info = ttk.Frame(frm)
        top_info.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(
            top_info,
            text=f"Vergleichsadressbuch: {cmp_client.carddav_url}  |  Benutzer: {self.nc_benutzer}",
            font=("Segoe UI", 10, "bold"),
        ).pack(side=tk.LEFT)

        show_skipped_var = tk.BooleanVar(value=False)
        chk_show_skipped = ttk.Checkbutton(
            top_info,
            text="Übersprungene Einträge erneut anzeigen",
            variable=show_skipped_var,
        )
        chk_show_skipped.pack(side=tk.RIGHT)

        cols = ("vergleich", "si_treffer", "grund")
        tree = ttk.Treeview(frm, columns=cols, show="headings", height=6)
        tree.heading("vergleich", text="Adresse im Vergleichsadressbuch")
        tree.heading("si_treffer", text="Ähnliche Adresse im SI-Adressbuch")
        tree.heading("grund", text="Ähnlichkeitsgrund")
        tree.column("vergleich", width=280, anchor="w")
        tree.column("si_treffer", width=330, anchor="w")
        tree.column("grund", width=410, anchor="w")

        vergleich_box = ttk.LabelFrame(
            frm,
            text="Direkter Feldvergleich: Vergleichsadressbuch vs. PostgreSQL (SI-Adressbuch)",
            padding=8,
        )
        vergleich_box.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(vergleich_box, highlightthickness=0)
        sb = ttk.Scrollbar(vergleich_box, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        grid_frm = ttk.Frame(canvas)
        win_id = canvas.create_window((0, 0), window=grid_frm, anchor="nw")
        grid_frm.columnconfigure(2, weight=1)
        grid_frm.columnconfigure(3, weight=1)

        def _resize_scroll(_e=None):
            if canvas.winfo_exists():
                canvas.configure(scrollregion=canvas.bbox("all"))

        def _resize_win(e):
            if canvas.winfo_exists() and e.width > 0:
                canvas.itemconfigure(win_id, width=e.width)

        grid_frm.bind("<Configure>", _resize_scroll)
        canvas.bind("<Configure>", _resize_win)

        ttk.Label(grid_frm, text="Übernehmen", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, padx=4, pady=3, sticky="w")
        ttk.Label(grid_frm, text="Feld", font=("Segoe UI", 9, "bold")).grid(row=0, column=1, padx=4, pady=3, sticky="w")
        ttk.Label(grid_frm, text="Vergleichsadressbuch", font=("Segoe UI", 9, "bold")).grid(row=0, column=2, padx=4, pady=3, sticky="ew")
        ttk.Label(grid_frm, text="PostgreSQL (SI)", font=("Segoe UI", 9, "bold")).grid(row=0, column=3, padx=4, pady=3, sticky="ew")

        zeilen_widgets: list[tuple[tk.BooleanVar, tk.StringVar, tk.StringVar, str]] = []
        for row_idx, (label_txt, _keys, target_key) in enumerate(felder_definition, start=1):
            use_var = tk.BooleanVar(value=False)
            vgb_var = tk.StringVar(value="")
            db_var = tk.StringVar(value="")

            ttk.Checkbutton(grid_frm, variable=use_var).grid(row=row_idx, column=0, padx=4, pady=2, sticky="w")
            ttk.Label(grid_frm, text=label_txt).grid(row=row_idx, column=1, padx=4, pady=2, sticky="e")
            ttk.Entry(grid_frm, textvariable=vgb_var).grid(row=row_idx, column=2, padx=4, pady=2, sticky="ew")
            ttk.Entry(grid_frm, textvariable=db_var, state="readonly").grid(row=row_idx, column=3, padx=4, pady=2, sticky="ew")
            zeilen_widgets.append((use_var, vgb_var, db_var, target_key))

        def lade_vergleich(_evt=None):
            row_id = ""
            if _evt is not None and hasattr(_evt, "y"):
                row_id = tree.identify_row(_evt.y)
                if row_id:
                    tree.selection_set(row_id)
                    tree.focus(row_id)

            sel = tree.selection()
            ziel_id = row_id or (sel[0] if sel else "")
            if not ziel_id or not tree.exists(ziel_id):
                for use_var, vgb_var, db_var, _tkey in zeilen_widgets:
                    use_var.set(False)
                    vgb_var.set("")
                    db_var.set("")
                return

            idx = int(ziel_id)
            item = eintraege[idx]
            p_rec: dict[str, object] = item["parsed"]  # type: ignore[assignment]
            treffer_liste: list[tuple[dict[str, object], str]] = item["treffer"]  # type: ignore[assignment]
            erst_si: dict[str, object] = treffer_liste[0][0] if treffer_liste else {}

            for (_label_txt, keys, target_key), (use_var, vgb_var, db_var, _tk) in zip(felder_definition, zeilen_widgets):
                val_vgb = _feld_text(p_rec, *keys)
                val_db = _feld_text(erst_si, *keys) if erst_si else ""
                vgb_var.set(val_vgb)
                db_var.set(val_db if val_db else "(in DB nicht belegt)")

                ist_name_oder_vorname = target_key in ("Name", "Vorname")
                sind_gleich = (
                    bool(val_vgb)
                    and bool(val_db)
                    and _normalisiere_vergleichswert(val_vgb) == _normalisiere_vergleichswert(val_db)
                )
                in_si_leer_und_in_vgb_belegt = bool(val_vgb) and not bool(val_db)

                use_var.set(
                    in_si_leer_und_in_vgb_belegt or (ist_name_oder_vorname and sind_gleich)
                )

            uid_curr = _eintrag_uid(item, idx)
            skip_tag = " [ÜBERSPRUNGEN]" if uid_curr in self._uebersprungene_vergleich_uids else ""
            vergleich_box.configure(
                text=f"Direkter Feldvergleich: {self._kontakt_anzeige_name(p_rec)}{skip_tag} vs. PostgreSQL (SI-Adressbuch)"
            )

        def _befuelle_liste(bevorzug_iid: str = "") -> None:
            include_skipped = bool(show_skipped_var.get())
            for iid in tree.get_children():
                tree.delete(iid)

            visible_count = 0
            for idx, item in enumerate(eintraege):
                uid_curr = _eintrag_uid(item, idx)
                is_skipped = uid_curr in self._uebersprungene_vergleich_uids
                if is_skipped and not include_skipped:
                    continue

                p_rec: dict[str, object] = item["parsed"]  # type: ignore[assignment]
                treffer_liste: list[tuple[dict[str, object], str]] = item["treffer"]  # type: ignore[assignment]
                erst_si, grund_txt = treffer_liste[0]
                si_label = f"{self._kontakt_anzeige_name(erst_si)} (ID {_feld_text(erst_si, 'ID', 'id')})"
                if len(treffer_liste) > 1:
                    si_label += f" [+{len(treffer_liste) - 1} weitere]"
                v_name = self._kontakt_anzeige_name(p_rec)
                if is_skipped:
                    v_name = f"{v_name} (übersprungen)"
                tree.insert("", tk.END, iid=str(idx), values=(v_name, si_label, grund_txt))
                visible_count += 1

            skipped_total = sum(
                1 for i, it in enumerate(eintraege) if _eintrag_uid(it, i) in self._uebersprungene_vergleich_uids
            )
            dlg.title(
                f"Vergleichsadressbuch – {visible_count} angezeigt ({skipped_total} übersprungen)"
            )

            children = tree.get_children()
            if bevorzug_iid and tree.exists(bevorzug_iid):
                tree.selection_set(bevorzug_iid)
                tree.focus(bevorzug_iid)
                tree.see(bevorzug_iid)
            elif children:
                tree.selection_set(children[0])
                tree.focus(children[0])
                tree.see(children[0])
            lade_vergleich()

        chk_show_skipped.configure(command=lambda: _befuelle_liste())

        tree.bind("<<TreeviewSelect>>", lade_vergleich)
        tree.bind("<ButtonRelease-1>", lade_vergleich)

        def _naechsten_iid_nach_entfernen(idx: int) -> str:
            children_now = list(tree.get_children())
            iid_str = str(idx)
            if iid_str in children_now:
                pos = children_now.index(iid_str)
                if pos + 1 < len(children_now):
                    return children_now[pos + 1]
                if pos - 1 >= 0:
                    return children_now[pos - 1]
            return ""

        def _loesche_aus_vergleichsadressbuch(idx: int, zeige_bestaetigung: bool = True) -> bool:
            item = eintraege[idx]
            p_rec: dict[str, object] = item["parsed"]  # type: ignore[assignment]
            anzeige = self._kontakt_anzeige_name(p_rec)
            if zeige_bestaetigung:
                ja = messagebox.askyesno(
                    "Im Vergleichsadressbuch löschen",
                    f"Soll die Adresse '{anzeige}' wirklich im Vergleichsadressbuch gelöscht werden?",
                    parent=dlg,
                )
                if not ja:
                    return False
            try:
                cmp_client.delete_vcard(
                    href=str(item.get("href") or ""),
                    uid_value=str(item.get("uid") or ""),
                    etag=str(item.get("etag") or ""),
                )
                self._entferne_uebersprungen("vergleich", _eintrag_uid(item, idx))
                self._log(f"[Vergleichsadressbuch] '{anzeige}' im Vergleichsadressbuch gelöscht.")
                next_iid = _naechsten_iid_nach_entfernen(idx)
                if tree.exists(str(idx)):
                    tree.delete(str(idx))
                if next_iid and tree.exists(next_iid):
                    tree.selection_set(next_iid)
                    tree.focus(next_iid)
                    tree.see(next_iid)
                else:
                    remaining = tree.get_children()
                    if remaining:
                        first_iid = remaining[0]
                        tree.selection_set(first_iid)
                        tree.focus(first_iid)
                        tree.see(first_iid)
                lade_vergleich()
                return True
            except Exception as exc:
                messagebox.showerror(
                    "Löschen fehlgeschlagen",
                    f"Die Adresse '{anzeige}' konnte nicht im Vergleichsadressbuch gelöscht werden:\n\n{exc}",
                    parent=dlg,
                )
                return False

        def _uebernehme_angehakte_werte(idx: int, als_neu: bool = False) -> bool:
            item = eintraege[idx]
            p_rec: dict[str, object] = item["parsed"]  # type: ignore[assignment]
            treffer_liste: list[tuple[dict[str, object], str]] = item["treffer"]  # type: ignore[assignment]
            erst_si: dict[str, object] = treffer_liste[0][0] if treffer_liste else {}

            now_stand = cx_datum_zeit()
            uid_val = _feld_text(p_rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")

            if als_neu or not erst_si:
                naechste_id = self.siu.naechste_id_holen_und_erhoehen(fallback_start=5)
                if not uid_val:
                    uid_val = f"sokoiur-vgb-{naechste_id}-{uuid.uuid4().hex[:8]}"
                rec_to_save: dict[str, object] = {"ID": naechste_id, "id": naechste_id}
                _setze_sync_metadaten(rec_to_save, uid_val=uid_val, stand_val=now_stand)
                for use_var, vgb_var, _db_var, target_key in zeilen_widgets:
                    if als_neu or use_var.get():
                        val_clean = vgb_var.get().strip()
                        rec_to_save[target_key] = val_clean
                        rec_to_save[target_key.lower()] = val_clean
                is_new_rec = True
                log_id = str(naechste_id)
            else:
                rec_to_save = dict(erst_si)
                existing_uid = _feld_text(rec_to_save, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                if not uid_val:
                    uid_val = existing_uid or f"sokoiur-vgb-{uuid.uuid4().hex[:8]}"
                _setze_sync_metadaten(rec_to_save, uid_val=uid_val, stand_val=now_stand)
                for use_var, vgb_var, _db_var, target_key in zeilen_widgets:
                    if use_var.get():
                        val_clean = vgb_var.get().strip()
                        rec_to_save[target_key] = val_clean
                        rec_to_save[target_key.lower()] = val_clean
                is_new_rec = False
                log_id = _feld_text(rec_to_save, "ID", "id") or "?"

            if not _feld_text(rec_to_save, "Name", "name") and not _feld_text(rec_to_save, "Vorname", "vorname"):
                messagebox.showwarning(
                    "Unvollständige Adresse",
                    "Bitte mindestens 'Name' oder 'Vorname' anhaken bzw. ausfüllen.",
                    parent=dlg,
                )
                return False

            try:
                self.repo.speichere_adresse(rec_to_save, is_new=is_new_rec)
                self._entferne_uebersprungen("vergleich", _eintrag_uid(item, idx))
                modus_txt = "neu angelegt" if is_new_rec else "aktualisiert"
                self._log(
                    f"[Vergleichsadressbuch -> PostgreSQL ({modus_txt})] ID={log_id} "
                    f"({_feld_text(rec_to_save, 'Name', 'name')}, {_feld_text(rec_to_save, 'Vorname', 'vorname')}) übernommen."
                )
                return True
            except Exception as exc:
                messagebox.showerror(
                    "Fehler beim Übernehmen",
                    f"Die Werte konnten nicht in PostgreSQL übernommen werden:\n\n{exc}",
                    parent=dlg,
                )
                return False

        def on_ueberspringen():
            sel = tree.selection()
            if not sel:
                messagebox.showwarning("Kein Eintrag gewählt", "Bitte zuerst einen Eintrag aus der Liste auswählen.", parent=dlg)
                return
            idx = int(sel[0])
            item = eintraege[idx]
            uid_curr = _eintrag_uid(item, idx)
            self._merke_uebersprungen("vergleich", uid_curr)
            anzeige = self._kontakt_anzeige_name(item["parsed"])  # type: ignore[arg-type]
            self._log(f"[Vergleichsadressbuch] '{anzeige}' übersprungen (UID={uid_curr}).")
            next_iid = _naechsten_iid_nach_entfernen(idx)
            if not show_skipped_var.get():
                if tree.exists(str(idx)):
                    tree.delete(str(idx))
                if next_iid and tree.exists(next_iid):
                    tree.selection_set(next_iid)
                    tree.focus(next_iid)
                    tree.see(next_iid)
                else:
                    remaining = tree.get_children()
                    if remaining:
                        tree.selection_set(remaining[0])
                        tree.focus(remaining[0])
                        tree.see(remaining[0])
                lade_vergleich()
            else:
                _befuelle_liste(bevorzug_iid=next_iid)

        def on_ohne_uebernahme_loeschen():
            sel = tree.selection()
            if not sel:
                messagebox.showwarning("Kein Eintrag gewählt", "Bitte zuerst einen Eintrag aus der Liste auswählen.", parent=dlg)
                return
            idx = int(sel[0])
            _loesche_aus_vergleichsadressbuch(idx, zeige_bestaetigung=False)

        def on_angehakte_uebernehmen_und_loeschen():
            sel = tree.selection()
            if not sel:
                messagebox.showwarning("Kein Eintrag gewählt", "Bitte zuerst einen Eintrag aus der Liste auswählen.", parent=dlg)
                return
            idx = int(sel[0])
            if _uebernehme_angehakte_werte(idx, als_neu=False):
                _loesche_aus_vergleichsadressbuch(idx, zeige_bestaetigung=False)

        def on_angehakte_uebernehmen():
            sel = tree.selection()
            if not sel:
                messagebox.showwarning("Kein Eintrag gewählt", "Bitte zuerst einen Eintrag aus der Liste auswählen.", parent=dlg)
                return
            _uebernehme_angehakte_werte(int(sel[0]), als_neu=False)

        def on_als_neu_anlegen_und_loeschen():
            sel = tree.selection()
            if not sel:
                messagebox.showwarning("Kein Eintrag gewählt", "Bitte zuerst einen Eintrag aus der Liste auswählen.", parent=dlg)
                return
            idx = int(sel[0])
            if _uebernehme_angehakte_werte(idx, als_neu=True):
                _loesche_aus_vergleichsadressbuch(idx, zeige_bestaetigung=False)

        btn_bar = ttk.Frame(frm)
        btn_bar.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(
            btn_bar,
            text="Ohne Übernahme aus Vergleichsadressbuch löschen",
            command=on_ohne_uebernahme_loeschen,
        ).pack(side=tk.LEFT, padx=(0, 4))
        # Vertauscht wie gewünscht: zuerst "und löschen", dann "übernehmen"
        ttk.Button(
            btn_bar,
            text="Angehakte Werte übernehmen und löschen",
            command=on_angehakte_uebernehmen_und_loeschen,
        ).pack(side=tk.LEFT, padx=4)
        ttk.Button(
            btn_bar,
            text="Angehakte Werte übernehmen",
            command=on_angehakte_uebernehmen,
        ).pack(side=tk.LEFT, padx=4)
        ttk.Button(
            btn_bar,
            text="Als neu anlegen und löschen",
            command=on_als_neu_anlegen_und_loeschen,
        ).pack(side=tk.LEFT, padx=4)
        ttk.Button(
            btn_bar,
            text="Überspringen",
            command=on_ueberspringen,
        ).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_bar, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

        _befuelle_liste()
        self.root.wait_window(dlg)

    # -----------------------------------------------------------------------
    # Interaktive Fehlerkorrektur während der Synchronisation
    # -----------------------------------------------------------------------

    @staticmethod
    def _bereinige_steuerzeichen(text: str) -> str:
        return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text or "").strip()

    def _schlage_korrektur_vor(self, rec: dict[str, object], exc: Exception) -> tuple[dict[str, object], str]:
        """Erstellt einen Korrekturvorschlag für einen fehlgeschlagenen Datensatz."""
        vorschlag = dict(rec)
        hinweise: list[str] = []

        for feld in (
            "Name", "name", "Vorname", "vorname", "Strasse", "Straße", "strasse",
            "PLZ", "plz", "Ort", "ort", "Geburtsdatum", "geburtsdatum",
            "Bemerkung1", "Bemerkungen1", "bemerkung1", "bemerkungen1",
            "Bemerkung2", "Bemerkungen2", "bemerkung2", "bemerkungen2",
        ):
            if feld in vorschlag and isinstance(vorschlag[feld], str):
                orig = vorschlag[feld]
                clean = self._bereinige_steuerzeichen(orig)
                if clean != orig:
                    vorschlag[feld] = clean
                    hinweise.append(f"Steuerzeichen in '{feld}' entfernt")

        name_val = _feld_text(vorschlag, "Name", "name")
        if "POST WIRD ABGEHOLT" in name_val.upper():
            bereinigt_name = re.sub(r"\s*POST WIRD ABGEHOLT\s*", " ", name_val, flags=re.IGNORECASE).strip()
            vorschlag["Name"] = bereinigt_name
            vorschlag["name"] = bereinigt_name
            hinweise.append("Zusatz 'POST WIRD ABGEHOLT' aus Name entfernt")

        geb_val = _feld_text(vorschlag, "Geburtsdatum", "geburtsdatum")
        if geb_val:
            m_dmy = re.match(r"^(\d{1,2})\.(\d{1,2})\.(\d{2,4})$", geb_val)
            if m_dmy:
                tag = m_dmy.group(1).zfill(2)
                monat = m_dmy.group(2).zfill(2)
                jahr = m_dmy.group(3)
                if len(jahr) == 2:
                    jahr = f"19{jahr}" if int(jahr) > 30 else f"20{jahr}"
                norm_geb = f"{tag}.{monat}.{jahr}"
                if norm_geb != geb_val:
                    vorschlag["Geburtsdatum"] = norm_geb
                    vorschlag["geburtsdatum"] = norm_geb
                    hinweise.append(f"Geburtsdatum auf '{norm_geb}' normalisiert")
            elif not re.match(r"^\d{4}-\d{2}-\d{2}$", geb_val):
                vorschlag["Geburtsdatum"] = ""
                vorschlag["geburtsdatum"] = ""
                hinweise.append(f"Ungültiges Geburtsdatum '{geb_val}' geleert")

        if not _feld_text(vorschlag, "Name", "name") and not _feld_text(vorschlag, "Vorname", "vorname"):
            rid = _feld_text(vorschlag, "ID", "id") or "Unbekannt"
            vorschlag["Name"] = f"Adresse-{rid}"
            vorschlag["name"] = f"Adresse-{rid}"
            hinweise.append(f"Fehlender Name durch Platzhalter 'Adresse-{rid}' ergänzt")

        if not hinweise:
            hinweise.append(f"Prüfung nach Fehler ({type(exc).__name__}): Werte ggf. manuell anpassen")

        return vorschlag, "; ".join(hinweise)

    def _frage_fehlerkorrektur_im_ui(
        self,
        fehler_eintrag: dict[str, str],
        vorschlag_rec: dict[str, object],
        vorschlag_text: str,
    ) -> tuple[bool, dict[str, object], bool]:
        """Zeigt Problem und Korrekturvorschlag an und fragt, ob die Korrektur übernommen werden soll."""
        if self.no_gui or self.root is None:
            return False, vorschlag_rec, False

        entscheidung: dict[str, object] = {
            "uebernehmen": False,
            "stop_interaktiv": False,
            "rec": dict(vorschlag_rec),
        }

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Sync-Fehler korrigieren – ID {fehler_eintrag['id']}")
        dlg.transient(self.root)
        dlg.grab_set()
        self._zentriere_dialog_auf_hauptfenster(dlg, 760, 445)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(
            frm,
            text=f"Problem bei [{fehler_eintrag['richtung']}] ID={fehler_eintrag['id']} | {fehler_eintrag['name']}",
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))

        ttk.Label(
            frm,
            text=f"Ursache: {fehler_eintrag['hinweis']}\nDetail: {fehler_eintrag['fehler']}",
            wraplength=720,
            foreground="#991b1b",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ttk.Label(frm, text="Korrekturvorschlag:", font=("Segoe UI", 9, "bold")).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(0, 2)
        )
        ttk.Label(frm, text=vorschlag_text, wraplength=720, foreground="#1e3a8a").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(0, 8)
        )

        v_name = tk.StringVar(value=_feld_text(vorschlag_rec, "Name", "name"))
        v_vorname = tk.StringVar(value=_feld_text(vorschlag_rec, "Vorname", "vorname"))
        v_geb = tk.StringVar(value=_feld_text(vorschlag_rec, "Geburtsdatum", "geburtsdatum"))
        v_bem1 = tk.StringVar(value=_feld_text(vorschlag_rec, "Bemerkung1", "Bemerkungen1", "bemerkung1"))

        felder = [
            ("Name:", v_name),
            ("Vorname:", v_vorname),
            ("Geburtsdatum:", v_geb),
            ("Bemerkung 1:", v_bem1),
        ]
        for idx, (lbl, var) in enumerate(felder, start=4):
            ttk.Label(frm, text=lbl).grid(row=idx, column=0, sticky="e", padx=(0, 8), pady=3)
            ttk.Entry(frm, textvariable=var).grid(row=idx, column=1, sticky="ew", pady=3)

        ttk.Label(
            frm,
            text="Soll diese Korrektur übernommen und der Datensatz erneut verarbeitet werden?",
            font=("Segoe UI", 9, "bold"),
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(10, 8))

        def on_uebernehmen():
            aktualisiert = dict(vorschlag_rec)
            aktualisiert["Name"] = v_name.get().strip()
            aktualisiert["name"] = aktualisiert["Name"]
            aktualisiert["Vorname"] = v_vorname.get().strip()
            aktualisiert["vorname"] = aktualisiert["Vorname"]
            aktualisiert["Geburtsdatum"] = v_geb.get().strip()
            aktualisiert["geburtsdatum"] = aktualisiert["Geburtsdatum"]
            aktualisiert["Bemerkung1"] = v_bem1.get().strip()
            aktualisiert["bemerkung1"] = aktualisiert["Bemerkung1"]
            entscheidung["rec"] = aktualisiert
            entscheidung["uebernehmen"] = True
            dlg.destroy()

        def on_ueberspringen():
            entscheidung["uebernehmen"] = False
            dlg.destroy()

        def on_ab_jetzt_keine_korrektur():
            entscheidung["uebernehmen"] = False
            entscheidung["stop_interaktiv"] = True
            dlg.destroy()

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Button(
            btn_row,
            text="Ab jetzt keine Fehler mehr korrigieren",
            command=on_ab_jetzt_keine_korrektur,
        ).pack(side=tk.LEFT)
        ttk.Button(btn_row, text="Überspringen", command=on_ueberspringen).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(btn_row, text="Korrektur übernehmen", command=on_uebernehmen).pack(side=tk.RIGHT)

        dlg.protocol("WM_DELETE_WINDOW", on_ueberspringen)
        dlg.bind("<Escape>", lambda _e: on_ueberspringen())
        self.root.wait_window(dlg)
        return (
            bool(entscheidung["uebernehmen"]),
            entscheidung["rec"],  # type: ignore[return-value]
            bool(entscheidung["stop_interaktiv"]),
        )

    @classmethod
    def _bereinige_vcard_validierungsfehler(cls, rec: dict[str, object], fehler_text: str = "") -> tuple[dict[str, object], bool, str]:
        """Bereinigt typische SabreDAV-vCard-Validierungsfehler (HTTP 415)."""
        neu, datum_geaendert, datum_info = cls._normalisiere_datumsformat_nur(rec)
        aenderungen: list[str] = []
        if datum_geaendert and datum_info:
            aenderungen.append(datum_info)

        low_err = (fehler_text or "").lower()

        for k, v in list(neu.items()):
            if isinstance(v, str):
                clean_v = cls._bereinige_steuerzeichen(v)
                if clean_v != v:
                    neu[k] = clean_v
                    aenderungen.append(f"Steuerzeichen in '{k}' entfernt")

        for url_keys in (
            ("Homepage", "homepage"),
            ("HomepagePrivat", "homepage_privat", "homepageprivat"),
        ):
            raw_url = _feld_text(neu, *url_keys)
            if not raw_url:
                continue
            fixed_url = raw_url.strip()
            if " " in fixed_url or not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", fixed_url):
                if re.match(r"^(www\.|[a-zA-Z0-9-]+\.[a-zA-Z]{2,})", fixed_url) and " " not in fixed_url:
                    fixed_url = f"https://{fixed_url}"
                else:
                    fixed_url = ""
            if fixed_url != raw_url:
                for uk in url_keys:
                    if uk in neu:
                        neu[uk] = fixed_url
                neu[url_keys[0]] = fixed_url
                aenderungen.append(
                    f"{url_keys[0]} '{raw_url}' -> '{fixed_url}'" if fixed_url else f"Ungültige URL '{raw_url}' geleert"
                )

        for mail_keys in (
            ("EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl", "emailgeschaeftl"),
            ("EMailPrivat", "Emailprivat", "email_privat", "emailprivat"),
        ):
            raw_mail = _feld_text(neu, *mail_keys)
            if not raw_mail:
                continue
            cand_mail = re.split(r"[;,\s]+", raw_mail.strip())[0]
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", cand_mail):
                cand_mail = ""
            if cand_mail != raw_mail:
                for mk in mail_keys:
                    if mk in neu:
                        neu[mk] = cand_mail
                neu[mail_keys[0]] = cand_mail
                aenderungen.append(
                    f"{mail_keys[0]} '{raw_mail}' -> '{cand_mail}'" if cand_mail else f"Ungültige E-Mail '{raw_mail}' geleert"
                )

        if "bday" in low_err:
            geb_now = _feld_text(neu, "Geburtsdatum", "geburtsdatum")
            if geb_now:
                neu["Geburtsdatum"] = ""
                neu["geburtsdatum"] = ""
                aenderungen.append(f"BDAY '{geb_now}' wegen Server-Ablehnung geleert")

        return neu, bool(aenderungen), "; ".join(aenderungen)

    @staticmethod
    def _normalisiere_datumsformat_nur(rec: dict[str, object]) -> tuple[dict[str, object], bool, str]:
        """Korrigiert ausschließlich Fehler im Datumsformat (Geburtsdatum) eines Datensatzes."""
        neu = dict(rec)
        geb_alt = _feld_text(neu, "Geburtsdatum", "geburtsdatum")
        if not geb_alt:
            return neu, False, ""

        m_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", geb_alt)
        if m_iso:
            jahr, monat, tag = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
            if 1 <= monat <= 12 and 1 <= tag <= 31:
                return neu, False, ""

        m_de = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", geb_alt)
        if m_de:
            tag, monat, jahr = int(m_de.group(1)), int(m_de.group(2)), int(m_de.group(3))
            if 1 <= monat <= 12 and 1 <= tag <= 31:
                return neu, False, ""

        cleaned = re.sub(r"[\s]+", "", geb_alt)

        m_compact_iso = re.match(r"^(\d{4})(\d{2})(\d{2})$", cleaned)
        if m_compact_iso:
            j, m, t = int(m_compact_iso.group(1)), int(m_compact_iso.group(2)), int(m_compact_iso.group(3))
            if 1 <= m <= 12 and 1 <= t <= 31:
                norm = f"{t:02d}.{m:02d}.{j:04d}"
                neu["Geburtsdatum"] = norm
                neu["geburtsdatum"] = norm
                return neu, True, f"Geburtsdatum '{geb_alt}' -> '{norm}'"

        m_compact_dmy = re.match(r"^(\d{2})(\d{2})(\d{4})$", cleaned)
        if m_compact_dmy:
            t, m, j = int(m_compact_dmy.group(1)), int(m_compact_dmy.group(2)), int(m_compact_dmy.group(3))
            if 1 <= m <= 12 and 1 <= t <= 31:
                norm = f"{t:02d}.{m:02d}.{j:04d}"
                neu["Geburtsdatum"] = norm
                neu["geburtsdatum"] = norm
                return neu, True, f"Geburtsdatum '{geb_alt}' -> '{norm}'"

        m_parts = re.match(r"^(\d{1,4})[./-](\d{1,2})[./-](\d{1,4})$", cleaned)
        if m_parts:
            p1, p2, p3 = m_parts.group(1), m_parts.group(2), m_parts.group(3)
            if len(p1) == 4:
                j, m, t = int(p1), int(p2), int(p3)
            else:
                t, m, j = int(p1), int(p2), int(p3)
                if len(p3) == 2:
                    j = (1900 + j) if j > 30 else (2000 + j)
            if 1 <= m <= 12 and 1 <= t <= 31 and 1000 <= j <= 2999:
                norm = f"{t:02d}.{m:02d}.{j:04d}"
                neu["Geburtsdatum"] = norm
                neu["geburtsdatum"] = norm
                return neu, True, f"Geburtsdatum '{geb_alt}' -> '{norm}'"

        neu["Geburtsdatum"] = ""
        neu["geburtsdatum"] = ""
        return neu, True, f"Ungültiges Datumsformat '{geb_alt}' geleert"

    def _korrektur_abfragen_und_anwenden(
        self,
        rec: dict[str, object],
        fehler_eintrag: dict[str, str],
        exc: Exception,
    ) -> tuple[bool, dict[str, object]]:
        """Pausiert den Sync-Worker bis zur Benutzerentscheidung im UI-Thread."""
        if self.no_gui or self.root is None:
            return False, rec
        if self.var_interaktiv_korrigieren is None or not self.var_interaktiv_korrigieren.get():
            return False, rec

        vorschlag_rec, vorschlag_text = self._schlage_korrektur_vor(rec, exc)
        fertig = threading.Event()
        ergebnis: dict[str, object] = {"ok": False, "rec": vorschlag_rec}

        def _ui_ask():
            try:
                ok, korr_rec, stop_interaktiv = self._frage_fehlerkorrektur_im_ui(
                    fehler_eintrag, vorschlag_rec, vorschlag_text
                )
                if stop_interaktiv and self.var_interaktiv_korrigieren is not None:
                    self.var_interaktiv_korrigieren.set(False)
                    self._speichere_ncsisync_optionen()
                    self._log("[Hinweis] Interaktive Fehlerkorrektur für den restlichen Lauf deaktiviert.")
                ergebnis["ok"] = ok
                ergebnis["rec"] = korr_rec
            finally:
                fertig.set()

        self._ui_schedule(_ui_ask)
        fertig.wait()
        return bool(ergebnis["ok"]), ergebnis["rec"]  # type: ignore[return-value]

    # -----------------------------------------------------------------------
    # Sync-Engine über si_core (AdressRepository & SiuManager, ausschließlich PostgreSQL)
    # -----------------------------------------------------------------------

    def _melde_fortschritt(self, aktuell: int, gesamt: int, detail: str = "") -> None:
        total = max(0, int(gesamt))
        done = max(0, min(int(aktuell), total)) if total > 0 else 0
        text = f"{done} von {total} Adressen synchronisiert"
        if detail:
            text = f"{text} – {detail}"
        if self._headless_status_box is not None:
            self._headless_status_box.update(done, total, detail or f"{done} von {total} Adressen bearbeitet")

        def _apply() -> None:
            if not self.no_gui and self.root is not None:
                if hasattr(self, "sync_progress_var"):
                    self.sync_progress_var.set(text)
                if hasattr(self, "sync_progressbar"):
                    self.sync_progressbar.configure(maximum=total if total > 0 else 1, value=done)
            self._log(text)

        self._ui_schedule(_apply)

    def _zaehle_db_adressen(self) -> int:
        rows = self.repo.lade_alle(order_by="ID")
        return len(rows)

    def _aktualisiere_bestandsanzeige(self, db_count: int | None, nc_count: int | None) -> None:
        self.db_adress_anzahl = db_count
        self.carddav_adress_anzahl = nc_count
        db_txt = f"{db_count} Adressen" if db_count is not None else "? Adressen"
        nc_txt = f"{nc_count} Adressen" if nc_count is not None else "? Adressen"
        self.bestand_info_text = f"PostgreSQL: {db_txt} | CardDAV: {nc_txt}"
        if not self.no_gui and hasattr(self, "bestand_var"):
            self.bestand_var.set(self.bestand_info_text)

    def verbindung_testen(self) -> None:
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._warn_meldung("Voller Online-Modus erforderlich", msg_online)
            return

        self.sync_konfiguration_laden()
        self._aktualisiere_konfig_anzeige_async()
        try:
            db_count: int | None = None
            db_err = ""
            try:
                db_count = self._zaehle_db_adressen()
            except Exception as exc:
                db_err = str(exc)

            app_pw = self._get_effective_app_password()
            client = NextcloudCardDavClient(
                self.nextcloud_url,
                self.nc_benutzer,
                self.carddav_url,
                app_pw,
            )
            ok, msg = client.test_connection()
            nc_count: int | None = client.count_vcards() if ok else None
            self._aktualisiere_bestandsanzeige(db_count, nc_count)

            db_part = f"{db_count} Adressen" if db_count is not None else f"Fehler ({db_err})"
            nc_part = f"{nc_count} Adressen" if nc_count is not None else "n/a"
            detail_msg = f"{msg}\nAnzahl Adressen – PostgreSQL: {db_part} | CardDAV: {nc_part}"

            self._log(f"[Verbindungstest] {detail_msg.replace(chr(10), ' | ')}")
            if ok:
                self._info_meldung("Verbindung erfolgreich", detail_msg)
            else:
                self._warn_meldung("Verbindungstest", detail_msg)
        except Exception as exc:
            self._log(f"[Fehler] Verbindungstest fehlgeschlagen: {exc}")
            self._fehler_meldung("Verbindungsfehler", str(exc))

    def _kandidaten_sync_siu_pfade(self) -> list[Path]:
        pfade: list[Path] = []
        for p in (
            self.sync_siu_path,
            self.siu.pfad_lokal / "NcAdressSync.siu",
            self.siu.pfad_netz / "NcAdressSync.siu",
            self.pfad_ressourcen / "NcAdressSync.siu",
        ):
            if p and p not in pfade:
                pfade.append(p)
        return pfade

    def _speichere_letztes_nogui_ergebnis(self, summary_text: str) -> None:
        """Speichert das Ergebnis eines --nogui-Synchronisationslaufs in NcAdressSync.siu."""
        ts_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        bg_msg = summary_text.replace(
            "Synchronisation abgeschlossen:",
            "Hintergrund-Synchronisation abgeschlossen:",
            1,
        )
        for ziel_pfad in self._kandidaten_sync_siu_pfade():
            try:
                ziel_pfad.parent.mkdir(parents=True, exist_ok=True)
                cp = read_ini_safe(ziel_pfad)
                if not cp.has_section("LetzterHintergrundSync"):
                    cp.add_section("LetzterHintergrundSync")
                cp.set("LetzterHintergrundSync", "Timestamp", ts_str)
                cp.set("LetzterHintergrundSync", "Message", bg_msg)
                write_ini_cp1252(ziel_pfad, cp)
            except Exception:
                pass

    def _hole_letztes_nogui_ergebnis_zeile(self) -> str:
        """Liest das gespeicherte letzte --nogui-Ergebnis und formatiert es für das Protokoll."""
        for quell_pfad in self._kandidaten_sync_siu_pfade():
            try:
                if not quell_pfad.exists():
                    continue
                cp = read_ini_safe(quell_pfad)
                ts_str = get_ini_ci(cp, "LetzterHintergrundSync", "Timestamp", "").strip()
                msg_str = get_ini_ci(cp, "LetzterHintergrundSync", "Message", "").strip()
                if msg_str:
                    if not ts_str:
                        ts_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
                    return f"[{ts_str}] {msg_str}"
            except Exception:
                continue
        return ""

    @staticmethod
    def _lokaler_rechnername() -> str:
        return (platform.node() or os.environ.get("COMPUTERNAME") or "").strip()

    def _netz_siu_pfad(self) -> Path:
        for name in ("netz.siu", "Netz.siu"):
            p = self.siu.pfad_netz / name
            if p.exists():
                return p
        return self.siu.pfad_netz / "netz.siu"

    def _lese_sync_dienst_konfig(self) -> dict[str, object]:
        netz_path = self._netz_siu_pfad()
        cp = read_ini_safe(netz_path)
        aktiv = get_ini_ci(cp, "SyncDienst", "Aktiv", "0").strip() == "1"
        dienst_name = get_ini_ci(cp, "SyncDienst", "DienstName", self.DEFAULT_DIENST_NAME).strip() or self.DEFAULT_DIENST_NAME
        anzeigename = get_ini_ci(cp, "SyncDienst", "Anzeigename", self.DEFAULT_DIENST_ANZEIGENAME).strip() or self.DEFAULT_DIENST_ANZEIGENAME
        rechnername = get_ini_ci(cp, "SyncDienst", "Rechnername", "").strip()
        intervall_raw = get_ini_ci(cp, "SyncDienst", "IntervallMinuten", str(self.DEFAULT_INTERVALL_MINUTEN)).strip()
        statusbox = get_ini_ci(cp, "SyncDienst", "Statusbox", "0").strip() == "1"
        aktualisiert = get_ini_ci(cp, "SyncDienst", "AktualisiertAm", "").strip()
        try:
            intervall = max(1, int(round(float(intervall_raw.replace(",", ".")))))
        except ValueError:
            intervall = self.DEFAULT_INTERVALL_MINUTEN
        return {
            "pfad": netz_path,
            "aktiv": aktiv,
            "dienst_name": dienst_name,
            "anzeigename": anzeigename,
            "rechnername": rechnername,
            "intervall_minuten": intervall,
            "statusbox": statusbox,
            "aktualisiert_am": aktualisiert,
        }

    def _schreibe_sync_dienst_konfig(
        self,
        aktiv: bool,
        rechnername: str,
        intervall_minuten: int,
        statusbox: bool = False,
        dienst_name: str | None = None,
        anzeigename: str | None = None,
    ) -> Path:
        netz_path = self._netz_siu_pfad()
        netz_path.parent.mkdir(parents=True, exist_ok=True)
        cp = read_ini_safe(netz_path)
        if not cp.has_section("SyncDienst"):
            cp.add_section("SyncDienst")
        cp.set("SyncDienst", "Aktiv", "1" if aktiv else "0")
        cp.set("SyncDienst", "DienstName", (dienst_name or self.DEFAULT_DIENST_NAME).strip())
        cp.set("SyncDienst", "Anzeigename", (anzeigename or self.DEFAULT_DIENST_ANZEIGENAME).strip())
        cp.set("SyncDienst", "Rechnername", (rechnername or "").strip())
        cp.set("SyncDienst", "IntervallMinuten", str(max(1, int(intervall_minuten))))
        cp.set("SyncDienst", "Statusbox", "1" if statusbox else "0")
        cp.set("SyncDienst", "AktualisiertAm", cx_datum_zeit())
        write_ini_cp1252(netz_path, cp)
        return netz_path

    def _pruefe_fremdrechner_dienst_sperre(self, cfg: dict[str, object] | None = None) -> tuple[bool, str]:
        data = cfg if cfg is not None else self._lese_sync_dienst_konfig()
        aktiv = bool(data.get("aktiv"))
        fremd_host = str(data.get("rechnername") or "").strip()
        lokal_host = self._lokaler_rechnername()
        if aktiv and fremd_host and fremd_host.lower() != lokal_host.lower():
            hinweis = (
                f"Ein entsprechender Syncdienst wird bereits auf dem Rechner '{fremd_host}' ausgeführt. "
                f"Bitte stellen Sie den Dienst erst dort ab, um konkurrierende Syncs und eine zu häufige "
                f"Abfrage des CardDAV-Servers zu verhindern."
            )
            return True, hinweis
        return False, ""

    def _dienst_befehl_zeile(
        self,
        intervall_minuten: int,
        statusbox: bool = False,
        prog_pw: str = "",
    ) -> str:
        if getattr(sys, "frozen", False):
            ziel = str(Path(sys.executable).resolve())
            cmd_parts = [f'"{ziel}"']
        else:
            ziel = str(Path(__file__).resolve())
            cmd_parts = [f'"{sys.executable}"', f'"{ziel}"']
        cmd_parts.extend(["--dienst-run", f"--intervall={max(1, int(intervall_minuten))}"])
        if statusbox:
            cmd_parts.append("--statusbox")
        eff_pw = (prog_pw or self.unlocked_program_password or str(self.cli_overrides.get("program_password") or "")).strip()
        if eff_pw:
            cmd_parts.append(f'"--progpw={eff_pw}"')
        return " ".join(cmd_parts)

    def _sc_mit_admin_ausfuehren(self, sc_args: list[str]) -> tuple[bool, str]:
        if platform.system() != "Windows":
            return False, "Windows-Dienstesteuerung (sc.exe) ist nur unter Windows verfügbar."

        def _run_direct(args: list[str]) -> tuple[int, str]:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="cp850",
                errors="replace",
                timeout=25,
            )
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            return proc.returncode, " | ".join(x for x in (out, err) if x) or f"Exit-Code {proc.returncode}"

        try:
            rc, msg = _run_direct(["sc.exe"] + sc_args)
            low = msg.lower()
            zugriff_verweigert = (
                rc != 0
                and ("fehler 5" in low or "access is denied" in low or "zugriff verweigert" in low or "openscmanager" in low)
            )
            if not zugriff_verweigert:
                return rc == 0, msg

            res_file = Path(os.environ.get("TEMP", ".")) / f"si_sc_res_{os.getpid()}_{threading.get_ident()}.txt"
            if res_file.exists():
                try:
                    res_file.unlink()
                except Exception:
                    pass

            joined_sc = " ".join(
                f'"{a}"' if (" " in a and not a.startswith('"')) else a
                for a in sc_args
            )
            inner_cmd = f'/c sc.exe {joined_sc} > "{res_file}" 2>&1 & echo %ERRORLEVEL%>>"{res_file}"'

            class SHELLEXECUTEINFOW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", ctypes.wintypes.DWORD),
                    ("fMask", ctypes.wintypes.ULONG),
                    ("hwnd", ctypes.wintypes.HWND),
                    ("lpVerb", ctypes.wintypes.LPCWSTR),
                    ("lpFile", ctypes.wintypes.LPCWSTR),
                    ("lpParameters", ctypes.wintypes.LPCWSTR),
                    ("lpDirectory", ctypes.wintypes.LPCWSTR),
                    ("nShow", ctypes.wintypes.INT),
                    ("hInstApp", ctypes.wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p),
                    ("lpClass", ctypes.wintypes.LPCWSTR),
                    ("hkeyClass", ctypes.wintypes.HKEY),
                    ("dwHotKey", ctypes.wintypes.DWORD),
                    ("hIcon", ctypes.wintypes.HANDLE),
                    ("hProcess", ctypes.wintypes.HANDLE),
                ]

            SEE_MASK_NOCLOSEPROCESS = 0x00000040
            shell32 = ctypes.windll.shell32
            kernel32 = ctypes.windll.kernel32

            sei = SHELLEXECUTEINFOW()
            sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
            sei.fMask = SEE_MASK_NOCLOSEPROCESS
            sei.hwnd = None
            sei.lpVerb = "runas"
            sei.lpFile = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
            sei.lpParameters = inner_cmd
            sei.lpDirectory = None
            sei.nShow = 0

            if not shell32.ShellExecuteExW(ctypes.byref(sei)):
                err_code = ctypes.GetLastError()
                return False, f"Admin-Anforderung abgebrochen oder fehlgeschlagen (Fehlercode {err_code})."

            if sei.hProcess:
                kernel32.WaitForSingleObject(sei.hProcess, 30000)
                exit_code = ctypes.wintypes.DWORD()
                kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(exit_code))
                kernel32.CloseHandle(sei.hProcess)

            out_lines: list[str] = []
            if res_file.exists():
                try:
                    raw_out = res_file.read_text(encoding="cp850", errors="replace").splitlines()
                    if raw_out and raw_out[-1].strip().isdigit():
                        adm_rc = int(raw_out[-1].strip())
                        out_lines = [ln.strip() for ln in raw_out[:-1] if ln.strip()]
                    else:
                        adm_rc = 0
                        out_lines = [ln.strip() for ln in raw_out if ln.strip()]
                finally:
                    try:
                        res_file.unlink()
                    except Exception:
                        pass
            else:
                adm_rc = int(getattr(exit_code, "value", 1))

            adm_msg = " | ".join(out_lines) if out_lines else f"Exit-Code {adm_rc}"
            return adm_rc == 0, adm_msg
        except Exception as exc:
            return False, str(exc)

    def dienst_einrichten(
        self,
        intervall_minuten: int,
        statusbox: bool = False,
        prog_pw: str = "",
    ) -> tuple[bool, str]:
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            return False, msg_online

        cfg = self._lese_sync_dienst_konfig()
        gesperrt, hinweis = self._pruefe_fremdrechner_dienst_sperre(cfg)
        if gesperrt:
            self._log(f"[SyncDienst – blockiert] {hinweis}")
            return False, hinweis

        eff_pw = (prog_pw or self.unlocked_program_password or str(self.cli_overrides.get("program_password") or "")).strip()
        if self.programmpasswort_aktiv and self.encrypted_app_pw_token and not eff_pw:
            return False, (
                "Ein Sync-Programmpasswort ist aktiv, wurde aber nicht angegeben. "
                "Bitte geben Sie das Programmpasswort ein, damit es automatisch an den Dienst übergeben werden kann."
            )
        if eff_pw:
            self.unlocked_program_password = eff_pw

        lokal_host = self._lokaler_rechnername() or "LOKAL"
        dienst_name = str(cfg.get("dienst_name") or self.DEFAULT_DIENST_NAME)
        anzeigename = str(cfg.get("anzeigename") or self.DEFAULT_DIENST_ANZEIGENAME)
        bin_path = self._dienst_befehl_zeile(intervall_minuten, statusbox=statusbox, prog_pw=eff_pw)

        sc_ok, sc_msg = self._sc_mit_admin_ausfuehren(
            ["create", dienst_name, f"binPath={bin_path}", f"DisplayName={anzeigename}", "start=auto"]
        )
        if not sc_ok and "1073" not in sc_msg and "already exists" not in sc_msg.lower():
            return False, f"Dienst konnte nicht angelegt werden ({sc_msg})."

        self._sc_mit_admin_ausfuehren(["config", dienst_name, f"binPath={bin_path}", "start=auto"])
        self._sc_mit_admin_ausfuehren(["start", dienst_name])

        netz_pfad = self._schreibe_sync_dienst_konfig(
            aktiv=True,
            rechnername=lokal_host,
            intervall_minuten=intervall_minuten,
            statusbox=statusbox,
            dienst_name=dienst_name,
            anzeigename=anzeigename,
        )
        info = f"Sync-Dienst '{dienst_name}' auf Rechner '{lokal_host}' eingerichtet (Intervall: {intervall_minuten} Min., {netz_pfad})."
        self._log(f"[SyncDienst] {info}")
        return True, info

    def dienst_aendern(
        self,
        intervall_minuten: int,
        statusbox: bool = False,
        prog_pw: str = "",
    ) -> tuple[bool, str]:
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            return False, msg_online

        cfg = self._lese_sync_dienst_konfig()
        gesperrt, hinweis = self._pruefe_fremdrechner_dienst_sperre(cfg)
        if gesperrt:
            self._log(f"[SyncDienst – blockiert] {hinweis}")
            return False, hinweis

        eff_pw = (prog_pw or self.unlocked_program_password or str(self.cli_overrides.get("program_password") or "")).strip()
        if self.programmpasswort_aktiv and self.encrypted_app_pw_token and not eff_pw:
            return False, (
                "Ein Sync-Programmpasswort ist aktiv, wurde aber nicht angegeben. "
                "Bitte geben Sie das Programmpasswort ein, damit es automatisch an den Dienst übergeben werden kann."
            )
        if eff_pw:
            self.unlocked_program_password = eff_pw

        lokal_host = self._lokaler_rechnername() or "LOKAL"
        dienst_name = str(cfg.get("dienst_name") or self.DEFAULT_DIENST_NAME)
        anzeigename = str(cfg.get("anzeigename") or self.DEFAULT_DIENST_ANZEIGENAME)
        bin_path = self._dienst_befehl_zeile(intervall_minuten, statusbox=statusbox, prog_pw=eff_pw)

        self._sc_mit_admin_ausfuehren(["stop", dienst_name])
        sc_ok, sc_msg = self._sc_mit_admin_ausfuehren(
            ["config", dienst_name, f"binPath={bin_path}", f"DisplayName={anzeigename}", "start=auto"]
        )
        if not sc_ok and "1060" not in sc_msg and "does not exist" not in sc_msg.lower():
            return False, f"Dienstkonfiguration konnte nicht geändert werden ({sc_msg})."

        self._sc_mit_admin_ausfuehren(["start", dienst_name])
        netz_pfad = self._schreibe_sync_dienst_konfig(
            aktiv=True,
            rechnername=lokal_host,
            intervall_minuten=intervall_minuten,
            statusbox=statusbox,
            dienst_name=dienst_name,
            anzeigename=anzeigename,
        )
        info = f"Sync-Dienst '{dienst_name}' auf Rechner '{lokal_host}' geändert (Intervall: {intervall_minuten} Min., {netz_pfad})."
        self._log(f"[SyncDienst] {info}")
        return True, info

    def dienst_deinstallieren(self) -> tuple[bool, str]:
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            return False, msg_online

        cfg = self._lese_sync_dienst_konfig()
        gesperrt, hinweis = self._pruefe_fremdrechner_dienst_sperre(cfg)
        if gesperrt:
            self._log(f"[SyncDienst – blockiert] {hinweis}")
            return False, hinweis

        dienst_name = str(cfg.get("dienst_name") or self.DEFAULT_DIENST_NAME)
        anzeigename = str(cfg.get("anzeigename") or self.DEFAULT_DIENST_ANZEIGENAME)
        intervall = int(cfg.get("intervall_minuten") or self.DEFAULT_INTERVALL_MINUTEN)
        statusbox = bool(cfg.get("statusbox"))

        self._sc_mit_admin_ausfuehren(["stop", dienst_name])
        sc_ok, sc_msg = self._sc_mit_admin_ausfuehren(["delete", dienst_name])
        if not sc_ok and "1060" not in sc_msg and "does not exist" not in sc_msg.lower():
            return False, f"Dienst konnte nicht deinstalliert werden ({sc_msg})."

        netz_pfad = self._schreibe_sync_dienst_konfig(
            aktiv=False,
            rechnername="",
            intervall_minuten=intervall,
            statusbox=statusbox,
            dienst_name=dienst_name,
            anzeigename=anzeigename,
        )
        info = f"Sync-Dienst '{dienst_name}' deinstalliert und in {netz_pfad} deaktiviert."
        self._log(f"[SyncDienst] {info}")
        return True, info

    def run_dienst_schleife(self) -> int:
        """Führt die Synchronisation im eingestellten Zeitintervall automatisch im Hintergrund aus."""
        cfg = self._lese_sync_dienst_konfig()
        intervall_min = int(self.cli_overrides.get("intervall_minuten") or cfg.get("intervall_minuten") or self.DEFAULT_INTERVALL_MINUTEN)
        intervall_min = max(1, intervall_min)
        if self.cli_overrides.get("status_box"):
            self.status_box_enabled = True
        elif not self.status_box_enabled:
            self.status_box_enabled = bool(cfg.get("statusbox"))

        self._log(f"[SyncDienst] Intervalldienst gestartet (Intervall: {intervall_min} Minute(n)).")
        while True:
            ok_online, msg_online = self._ist_voller_online_modus()
            if not ok_online:
                self._log(f"[SyncDienst – pausiert] {msg_online}")
                time.sleep(60)
                continue

            aktuell_cfg = self._lese_sync_dienst_konfig()
            gesperrt, hinweis = self._pruefe_fremdrechner_dienst_sperre(aktuell_cfg)
            if gesperrt:
                self._log(f"[SyncDienst – gestoppt] {hinweis}")
                return 1
            if not bool(aktuell_cfg.get("aktiv")):
                self._log("[SyncDienst] Dienst in netz.siu deaktiviert – Schleife wird beendet.")
                return 0

            self.sync_konfiguration_laden()
            self.run_nogui_sync()
            intervall_sek = max(1, int(aktuell_cfg.get("intervall_minuten") or intervall_min)) * 60
            time.sleep(intervall_sek)

    def sync_dienst_dialog(self) -> None:
        """Öffnet den Dialog zum Einrichten, Ändern und Deinstallieren des lokalen Sync-Dienstes."""
        if self.root is None:
            return
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._warn_meldung("Voller Online-Modus erforderlich", msg_online)
            return

        self.sync_konfiguration_laden()
        cfg = self._lese_sync_dienst_konfig()
        lokal_host = self._lokaler_rechnername() or "LOKAL"
        gesperrt, hinweis = self._pruefe_fremdrechner_dienst_sperre(cfg)
        if gesperrt:
            self._warn_meldung("Sync-Dienst bereits auf anderem Rechner aktiv", hinweis)

        dlg = tk.Toplevel(self.root)
        dlg.title("Lokalen Sync-Dienst verwalten (netz.siu)")
        dlg.transient(self.root)
        dlg.grab_set()
        self._zentriere_dialog_auf_hauptfenster(dlg, 620, 360)

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        aktiv_txt = "JA" if cfg.get("aktiv") else "NEIN"
        fremd_host = str(cfg.get("rechnername") or "-")
        status_zeile = (
            f"Lokaler Rechner: {lokal_host}  |  Dienst aktiv in netz.siu: {aktiv_txt}  |  "
            f"Eingetragener Rechner: {fremd_host}"
        )
        ttk.Label(frm, text=status_zeile, font=("Segoe UI", 9, "bold"), foreground="#1e3a8a").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8)
        )

        if gesperrt:
            ttk.Label(
                frm,
                text=hinweis,
                wraplength=580,
                foreground="#991b1b",
                font=("Segoe UI", 9, "bold"),
            ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ttk.Label(frm, text="Intervall (Minuten):").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=4)
        iv_var = tk.StringVar(value=str(cfg.get("intervall_minuten") or self.DEFAULT_INTERVALL_MINUTEN))
        ttk.Entry(frm, textvariable=iv_var, width=12).grid(row=2, column=1, sticky="w", pady=4)

        pw_var = tk.StringVar(value=self.unlocked_program_password or str(self.cli_overrides.get("program_password") or ""))
        ttk.Label(frm, text="Sync-Programmpasswort:").grid(row=3, column=0, sticky="e", padx=(0, 8), pady=4)
        ttk.Entry(frm, textvariable=pw_var, show="*", width=28).grid(row=3, column=1, sticky="w", pady=4)

        pw_hint = (
            "Wird bei aktivem Sync-Programmpasswort automatisch an den Dienst übergeben."
            if self.programmpasswort_aktiv
            else "Kein Sync-Programmpasswort aktiv (Windows Credential Manager wird genutzt)."
        )
        ttk.Label(frm, text=pw_hint, wraplength=580, foreground="#475569").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(0, 4)
        )

        sb_var = tk.BooleanVar(value=bool(cfg.get("statusbox")))
        ttk.Checkbutton(frm, text="Statusbox bei automatischen Läufen anzeigen (--statusbox)", variable=sb_var).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(4, 8)
        )

        ttk.Label(
            frm,
            text=f"Konfigurationsdatei: {self._netz_siu_pfad()}  |  Adminrechte werden bei Bedarf automatisch per UAC angefordert.",
            wraplength=580,
            foreground="#475569",
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(0, 10))

        def _parse_iv() -> int | None:
            try:
                val = int(round(float(iv_var.get().replace(",", ".").strip())))
                if val < 1:
                    raise ValueError()
                return val
            except Exception:
                messagebox.showwarning("Ungültiges Intervall", "Bitte ein Intervall von mindestens 1 Minute eingeben.", parent=dlg)
                return None

        def on_einrichten():
            iv = _parse_iv()
            if iv is None:
                return
            ok, msg = self.dienst_einrichten(iv, statusbox=sb_var.get(), prog_pw=pw_var.get())
            if ok:
                messagebox.showinfo("Dienst eingerichtet", msg, parent=dlg)
                dlg.destroy()
            else:
                messagebox.showwarning("Einrichtung nicht möglich", msg, parent=dlg)

        def on_aendern():
            iv = _parse_iv()
            if iv is None:
                return
            ok, msg = self.dienst_aendern(iv, statusbox=sb_var.get(), prog_pw=pw_var.get())
            if ok:
                messagebox.showinfo("Dienst geändert", msg, parent=dlg)
                dlg.destroy()
            else:
                messagebox.showwarning("Änderung nicht möglich", msg, parent=dlg)

        def on_deinstallieren():
            ok, msg = self.dienst_deinstallieren()
            if ok:
                messagebox.showinfo("Dienst deinstalliert", msg, parent=dlg)
                dlg.destroy()
            else:
                messagebox.showwarning("Deinstallation nicht möglich", msg, parent=dlg)

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn_row, text="Dienst einrichten", command=on_einrichten).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="Dienst ändern", command=on_aendern).pack(side=tk.LEFT, padx=6)
        ttk.Button(btn_row, text="Dienst deinstallieren", command=on_deinstallieren).pack(side=tk.LEFT, padx=6)
        ttk.Button(btn_row, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

        self.root.wait_window(dlg)

    def run_nogui_sync(self) -> int:
        """Führt den CardDAV-Sync komplett ohne GUI aus (nur bei vollem Online-Status laut systemstatus.json)."""
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._log(f"[Abbruch] {msg_online}")
            return 1

        if self.status_box_enabled and self._headless_status_box is None:
            self._headless_status_box = HeadlessStatusBox(f"SokoIur NcSiSync V{self.version} – Status")
            self._headless_status_box.update(0, 0, "Prüfe Zugangsdaten und Verbindung...")

        try:
            app_pw = self._get_effective_app_password()
            client = NextcloudCardDavClient(
                self.nextcloud_url,
                self.nc_benutzer,
                self.carddav_url,
                app_pw,
            )
        except Exception as exc:
            self._log(f"[Fehler] Konfiguration unvollständig (bitte in si_konfig prüfen): {exc}")
            if self._headless_status_box is not None:
                self._headless_status_box.close()
                self._headless_status_box = None
            return 1

        richtung = self.sync_richtung or "BIDIREKTIONAL"
        self._log(f"Starte Headless-Sync ({richtung}) mit {client.carddav_url} [Aktenbezug vor PG-Löschung: AN, Alternativprüfung: AUS] ...")
        try:
            stats, fehler_liste = self._run_sync_engine(client, richtung, is_cli_sync=True)
            summary = (
                f"Synchronisation abgeschlossen: "
                f"{stats['exported']} neu exportiert, "
                f"{stats['updated_remote']} in Nextcloud aktualisiert, "
                f"{stats['imported']} neu importiert, "
                f"{stats['updated_local']} lokal aktualisiert, "
                f"{stats['deleted_local']} lokal gelöscht, "
                f"{stats['skipped_aktenbezug']} geschützt (Aktenbezug), "
                f"{stats['replaced_by_alt']} durch Alternative ersetzt, "
                f"{stats['auto_filtered']} Vorname auto-gefiltert, "
                f"{stats['unchanged']} unverändert, "
                f"{stats['errors']} übersprungen (Fehler). "
                f"[{self.bestand_info_text}]"
            )
            self._speichere_letztes_nogui_ergebnis(summary)
            self._log(summary)
            for idx, fe in enumerate(fehler_liste, start=1):
                self._log(f"  {idx}. ID={fe['id']} | {fe['name']} -> {fe['hinweis']} ({fe['fehler']})")
            if self._headless_status_box is not None:
                self._headless_status_box.close()
                self._headless_status_box = None
            return 0
        except Exception as exc:
            self._log(f"[Fehler] {type(exc).__name__}: {exc}")
            if self._headless_status_box is not None:
                self._headless_status_box.close()
                self._headless_status_box = None
            return 1

    def sync_starten(self, silent: bool = False) -> None:
        self.sync_konfiguration_laden()
        self._aktualisiere_konfig_anzeige_async()

        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._log(f"[Gesperrt] {msg_online}")
            if not silent:
                self._warn_meldung("Voller Online-Modus erforderlich", msg_online)
            return

        try:
            app_pw = self._get_effective_app_password()
            client = NextcloudCardDavClient(self.nextcloud_url, self.nc_benutzer, self.carddav_url, app_pw)
        except Exception as exc:
            self._log(f"[Abbruch] {exc}")
            if not silent:
                self._fehler_meldung("Konfiguration unvollständig (si_konfig prüfen)", str(exc))
            return

        richtung = self.sync_richtung or "BIDIREKTIONAL"
        self._aktenbezug_vor_loeschen_aktiv = (
            bool(self.var_aktenbezug_pruefen.get())
            if self.var_aktenbezug_pruefen is not None
            else bool(self.aktenbezug_pruefen_pref)
        )
        self._aktenbezug_alternativ_aktiv = (
            bool(self.var_aktenbezug_alternativ_pruefen.get())
            if self.var_aktenbezug_alternativ_pruefen is not None
            else bool(self.aktenbezug_alternativ_pruefen_pref)
        )
        self._sync_laeuft = True
        self._aktualisiere_aktions_buttons_status()
        self._melde_fortschritt(0, 0, f"Verbinde ({richtung})...")
        self._log(f"Starte Synchronisation ({richtung}) mit {client.carddav_url} ...")

        def worker():
            try:
                stats, fehler_liste = self._run_sync_engine(client, richtung, is_cli_sync=bool(self.no_gui))
                self._ui_schedule(lambda s=stats, fl=fehler_liste: self._sync_fertig(s, fl, silent))
            except Exception as exc:
                self._ui_schedule(lambda err=exc: self._sync_fehler(err, silent))

        threading.Thread(target=worker, daemon=True).start()

    def bestandsdifferenz_beheben(self) -> None:
        if self.root is None:
            return
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._warn_meldung("Voller Online-Modus erforderlich", msg_online)
            return

        self.sync_konfiguration_laden()
        self._aktualisiere_konfig_anzeige_async()

        try:
            app_pw = self._get_effective_app_password()
            client = NextcloudCardDavClient(self.nextcloud_url, self.nc_benutzer, self.carddav_url, app_pw)
        except Exception as exc:
            self._fehler_meldung("Konfiguration unvollständig (si_konfig prüfen)", str(exc))
            return

        self._sync_laeuft = True
        self._aktualisiere_aktions_buttons_status()
        self._melde_fortschritt(0, 0, "Prüfe Bestandsdifferenzen...")
        self._log("[Differenz-Behebung] Ermittle fehlende/nicht exportierte Adressen...")

        def worker():
            try:
                local_rows = self.repo.lade_alle(order_by="ID")
                remote_items = client.fetch_all_vcards()

                remote_by_uid: dict[str, dict[str, object]] = {}
                for item in remote_items:
                    parsed = vcard_to_record_dict(item["vcard"])
                    uid_val = _feld_text(parsed, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                    if not uid_val:
                        uid_val = Path(item["href"]).stem
                        _setze_sync_metadaten(parsed, uid_val=uid_val)
                    remote_by_uid[uid_val] = {
                        "href": item["href"],
                        "etag": item["etag"],
                        "parsed": parsed,
                    }

                kandidaten: list[dict[str, object]] = []
                for rec in local_rows:
                    if not (_feld_text(rec, "Name", "name") or _feld_text(rec, "Vorname", "vorname")):
                        continue
                    uid_val = _feld_text(rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                    if not uid_val or uid_val not in remote_by_uid:
                        kandidaten.append(dict(rec))

                total = len(kandidaten)
                if total == 0:
                    self._ui_schedule(
                        lambda: self._differenz_behebung_fertig(0, [], 0, len(local_rows), len(remote_by_uid))
                    )
                    return

                self._melde_fortschritt(0, total, f"Behebe {total} Bestandsdifferenzen...")
                behoben = 0
                fehler_liste: list[dict[str, str]] = []

                for idx, rec in enumerate(kandidaten, start=1):
                    rec_id = _feld_wert(rec, "ID", "id")
                    anzeige = (
                        f"{_feld_text(rec, 'Name', 'name')}, {_feld_text(rec, 'Vorname', 'vorname')}".strip(", ")
                        or f"ID {rec_id}"
                    )
                    self._melde_fortschritt(idx, total, f"Exportiere '{anzeige}' nach Nextcloud...")

                    uid_val = _feld_text(rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                    if not uid_val:
                        uid_val = f"sokoiur-{rec_id}-{uuid.uuid4().hex[:8]}"

                    aktiv_rec = dict(rec)
                    while True:
                        try:
                            vcard_txt = record_to_vcard(aktiv_rec, uid_val)
                            remote_entry = remote_by_uid.get(uid_val)
                            target_etag = str(remote_entry["etag"]) if remote_entry else ""
                            new_etag = self._put_vcard_mit_412_recovery(client, uid_val, vcard_txt, target_etag)
                            now_stand = _feld_text(aktiv_rec, "Stand", "stand") or cx_datum_zeit()
                            upd_rec = dict(aktiv_rec)
                            _setze_sync_metadaten(
                                upd_rec,
                                uid_val=uid_val,
                                etag_val=new_etag or target_etag,
                                sync_stand_val=now_stand,
                                stand_val=now_stand,
                            )
                            self.repo.speichere_adresse(upd_rec, is_new=False)
                            remote_by_uid[uid_val] = {"href": "", "etag": new_etag or target_etag, "parsed": upd_rec}
                            behoben += 1
                            akt_anzeige = (
                                f"{_feld_text(upd_rec, 'Name', 'name')}, {_feld_text(upd_rec, 'Vorname', 'vorname')}".strip(", ")
                                or anzeige
                            )
                            self._ui_schedule(
                                lambda a=akt_anzeige, u=uid_val: self._log(
                                    f"[Differenz behoben] '{a}' (UID={u}) auf Nextcloud angelegt/aktualisiert."
                                )
                            )
                            break
                        except Exception as exc:
                            if (
                                self.var_datum_auto_korrigieren is not None
                                and self.var_datum_auto_korrigieren.get()
                            ):
                                datum_rec, datum_geaendert, datum_info = self._normalisiere_datumsformat_nur(aktiv_rec)
                                if datum_geaendert:
                                    aktiv_rec = datum_rec
                                    self._ui_schedule(
                                        lambda rid=rec_id, info=datum_info: self._log(
                                            f"[Datumsformat automatisch korrigiert – Differenz-Behebung] ID={rid}: {info}"
                                        )
                                    )
                                    continue

                            if "http 415" in str(exc).lower() or "validation error" in str(exc).lower():
                                vcard_rec, vcard_geaendert, vcard_info = self._bereinige_vcard_validierungsfehler(
                                    aktiv_rec, str(exc)
                                )
                                if vcard_geaendert:
                                    aktiv_rec = vcard_rec
                                    self._ui_schedule(
                                        lambda rid=rec_id, info=vcard_info: self._log(
                                            f"[vCard-Validierung bereinigt – Differenz-Behebung] ID={rid}: {info}"
                                        )
                                    )
                                    continue

                            hinweis = erklaere_sync_fehler(exc)
                            korr_name = (
                                f"{_feld_text(aktiv_rec, 'Name', 'name')}, {_feld_text(aktiv_rec, 'Vorname', 'vorname')}".strip(", ")
                                or f"ID {rec_id}"
                            )
                            fehler_eintrag = {
                                "richtung": "Differenz-Behebung",
                                "id": str(rec_id),
                                "name": korr_name,
                                "uid": uid_val,
                                "fehler": str(exc),
                                "hinweis": hinweis,
                            }
                            uebernehmen, korr_rec = self._korrektur_abfragen_und_anwenden(aktiv_rec, fehler_eintrag, exc)
                            if uebernehmen:
                                aktiv_rec = korr_rec
                                self._ui_schedule(
                                    lambda rid=rec_id, kn=korr_name: self._log(
                                        f"[Korrektur übernommen – Differenz-Behebung] ID={rid}, Name='{kn}' -> erneuter Versuch"
                                    )
                                )
                                continue

                            fehler_liste.append(fehler_eintrag)
                            self._ui_schedule(
                                lambda fe=fehler_eintrag: self._log(
                                    f"[Differenz-Fehler] ID={fe['id']}, Name='{fe['name']}' -> {fe['hinweis']} ({fe['fehler']})"
                                )
                            )
                            break

                self._ui_schedule(
                    lambda b=behoben, fl=fehler_liste, lcnt=len(local_rows), rcnt=len(remote_by_uid): self._differenz_behebung_fertig(
                        b, fl, total, lcnt, rcnt
                    )
                )
            except Exception as exc:
                self._ui_schedule(lambda err=exc: self._differenz_behebung_fehler(err))

        threading.Thread(target=worker, daemon=True).start()

    def _differenz_behebung_fertig(
        self,
        behoben: int,
        fehler_liste: list[dict[str, str]],
        geprueft: int,
        db_cnt: int,
        nc_cnt: int,
    ) -> None:
        self._sync_laeuft = False
        self._aktualisiere_aktions_buttons_status()
        fehler = len(fehler_liste)
        self._aktualisiere_bestandsanzeige(db_cnt, nc_cnt)
        rest_diff = max(0, geprueft - behoben)
        msg_diff = (
            f"Differenzgründe (PG={db_cnt} / NC-UIDs={nc_cnt}): "
            f"In diesem Lauf behoben={behoben}, verbleibende fehlende NC-Einträge={rest_diff}, Fehler={fehler}"
        )
        self.differenz_info_text = msg_diff
        if not self.no_gui and hasattr(self, "differenz_var"):
            self.differenz_var.set(msg_diff)
        self._melde_fortschritt(1, 1, f"Differenz-Behebung fertig ({behoben} behoben, {fehler} Fehler)")
        self._log(f"[Differenz-Behebung abgeschlossen] {msg_diff}")
        if fehler_liste:
            self._zeige_fehlerreport_dialog(msg_diff, fehler_liste)
        else:
            self._info_meldung("Differenz-Behebung abgeschlossen", msg_diff)

    def _differenz_behebung_fehler(self, exc: Exception) -> None:
        self._sync_laeuft = False
        self._aktualisiere_aktions_buttons_status()
        err_msg = f"{type(exc).__name__}: {exc}"
        if hasattr(self, "sync_progress_var"):
            self.sync_progress_var.set(f"Differenz-Behebung Fehler – {err_msg}")
        self._log(f"[Fehler] Differenz-Behebung fehlgeschlagen: {exc}")
        self._fehler_meldung("Differenz-Behebung fehlgeschlagen", str(exc))

    def verwaiste_nc_eintraege_dialog(self) -> None:
        if self.root is None:
            return
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._warn_meldung("Voller Online-Modus erforderlich", msg_online)
            return

        self.sync_konfiguration_laden()
        self._aktualisiere_konfig_anzeige_async()

        try:
            app_pw = self._get_effective_app_password()
            client = NextcloudCardDavClient(self.nextcloud_url, self.nc_benutzer, self.carddav_url, app_pw)
        except Exception as exc:
            self._fehler_meldung("Konfiguration unvollständig (si_konfig prüfen)", str(exc))
            return

        self._sync_laeuft = True
        self._aktualisiere_aktions_buttons_status()

        self._melde_fortschritt(0, 0, "Suche verwaiste Nextcloud-UIDs...")
        self._log("[Verwaiste NC-UIDs] Lade PostgreSQL-Datenbank und CardDAV-Einträge...")

        def worker():
            try:
                local_rows = self.repo.lade_alle(order_by="ID")
                local_uids: set[str] = set()
                for rec in local_rows:
                    u = _feld_text(rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                    if u:
                        local_uids.add(u)

                remote_items = client.fetch_all_vcards()
                total = len(remote_items)
                verwaiste: list[dict[str, object]] = []

                for idx, item in enumerate(remote_items, start=1):
                    parsed = vcard_to_record_dict(item["vcard"])
                    uid_val = _feld_text(parsed, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                    if not uid_val:
                        uid_val = Path(item["href"]).stem
                        _setze_sync_metadaten(parsed, uid_val=uid_val)
                    if idx % 200 == 0 or idx == total:
                        self._melde_fortschritt(idx, total, "Prüfe CardDAV-UIDs gegen PostgreSQL...")
                    if uid_val not in local_uids:
                        verwaiste.append({
                            "uid": uid_val,
                            "href": item.get("href", ""),
                            "etag": item.get("etag", ""),
                            "parsed": parsed,
                        })

                self._letzte_verwaiste_nc = verwaiste
                self._ui_schedule(
                    lambda c=client, v=verwaiste, lcnt=len(local_rows), rcnt=total: self._verwaiste_nc_geladen(
                        c, v, lcnt, rcnt
                    )
                )
            except Exception as exc:
                self._ui_schedule(lambda err=exc: self._verwaiste_nc_fehler(err))

        threading.Thread(target=worker, daemon=True).start()

    def _verwaiste_nc_geladen(
        self,
        client: NextcloudCardDavClient,
        verwaiste: list[dict[str, object]],
        db_cnt: int,
        nc_cnt: int,
    ) -> None:
        self._sync_laeuft = False
        self._aktualisiere_aktions_buttons_status()

        self._aktualisiere_bestandsanzeige(db_cnt, nc_cnt)
        msg = f"Differenzgründe (PG={db_cnt} / NC-vCards={nc_cnt}): Verwaiste NC-UIDs (nicht in PG)={len(verwaiste)}"
        self.differenz_info_text = msg
        if not self.no_gui and hasattr(self, "differenz_var"):
            self.differenz_var.set(msg)
        self._melde_fortschritt(1, 1, f"Prüfung fertig ({len(verwaiste)} verwaiste NC-UIDs)")
        self._log(f"[Verwaiste NC-UIDs] Gefunden: {len(verwaiste)} Einträge auf CardDAV ohne Entsprechung in PostgreSQL.")

        if not verwaiste:
            self._info_meldung(
                "Keine verwaisten Nextcloud-UIDs",
                "Alle auf CardDAV vorhandenen UIDs sind auch in PostgreSQL vorhanden.",
            )
            return

        self._zeige_verwaiste_nc_dialog(client, verwaiste)

    def _verwaiste_nc_fehler(self, exc: Exception) -> None:
        self._sync_laeuft = False
        self._aktualisiere_aktions_buttons_status()
        err_msg = f"{type(exc).__name__}: {exc}"
        if hasattr(self, "sync_progress_var"):
            self.sync_progress_var.set(f"Fehler beim Prüfen verwaister NC-UIDs – {err_msg}")
        self._log(f"[Fehler] Prüfung verwaister NC-UIDs fehlgeschlagen: {exc}")
        self._fehler_meldung("Prüfung fehlgeschlagen", str(exc))

    @classmethod
    def _bewerte_komische_adresse(cls, rec: dict[str, object]) -> list[str]:
        """Prüft einen PostgreSQL-Adressdatensatz auf typische Auffälligkeiten ('komische Adressen')."""
        gruende: list[str] = []

        name = _feld_text(rec, "Name", "name")
        vorname = _feld_text(rec, "Vorname", "vorname")
        strasse = _feld_text(rec, "Strasse", "Straße", "strasse")
        plz = _feld_text(rec, "PLZ", "plz")
        ort = _feld_text(rec, "Ort", "ort")
        geb = _feld_text(rec, "Geburtsdatum", "geburtsdatum")
        mail_g = _feld_text(rec, "EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl")
        mail_p = _feld_text(rec, "EMailPrivat", "Emailprivat", "email_privat")
        bem1 = _feld_text(rec, "Bemerkung1", "Bemerkungen1", "bemerkung1")
        bem2 = _feld_text(rec, "Bemerkung2", "Bemerkungen2", "bemerkung2")

        if not name and not vorname:
            gruende.append("Name und Vorname fehlen")

        if name and vorname and _ist_vorname_namen_ohne_letztes_wort(name, vorname):
            gruende.append("Vorname entspricht Name ohne letztes Wort")

        if name and vorname and _normalisiere_vergleichswert(name) == _normalisiere_vergleichswert(vorname):
            gruende.append("Name und Vorname identisch")

        for lbl, val in (("Name", name), ("Vorname", vorname), ("Straße", strasse), ("Ort", ort), ("Bemerkung 1", bem1), ("Bemerkung 2", bem2)):
            if not val:
                continue
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", val):
                gruende.append(f"Steuerzeichen in {lbl}")
            if re.search(r"(?:\?\?\?+|\+\+\+|test|dummy|entwurf|platzhalter|post wird abgeholt)", val, flags=re.IGNORECASE):
                gruende.append(f"Verdächtiger Text/Platzhalter in {lbl}")
            if len(val) >= 4 and len(set(val.lower())) == 1:
                gruende.append(f"Wiederholte Zeichen in {lbl}")

        if plz and not re.match(r"^\d{4,5}$", plz.strip()):
            gruende.append(f"Ungewöhnliche PLZ '{plz}'")

        if geb:
            m_de = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", geb)
            m_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", geb)
            if m_de:
                t, m, j = int(m_de.group(1)), int(m_de.group(2)), int(m_de.group(3))
                if not (1 <= m <= 12 and 1 <= t <= 31 and 1900 <= j <= 2026):
                    gruende.append(f"Unplausibles Geburtsdatum '{geb}'")
            elif m_iso:
                j, m, t = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
                if not (1 <= m <= 12 and 1 <= t <= 31 and 1900 <= j <= 2026):
                    gruende.append(f"Unplausibles Geburtsdatum '{geb}'")
            else:
                gruende.append(f"Ungewöhnliches Datumsformat '{geb}'")

        for lbl, mail_val in (("E-Mail geschäftl.", mail_g), ("E-Mail privat", mail_p)):
            if mail_val and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", mail_val):
                gruende.append(f"Ungültige {lbl} '{mail_val}'")

        if (strasse or plz) and not ort:
            gruende.append("Straße/PLZ vorhanden, Ort fehlt")

        return gruende

    def komische_adressen_dialog(self) -> None:
        """Durchsucht das Kanzleiadressbuch (PostgreSQL) nach komischen Adressen und bietet sie nacheinander an."""
        if self.root is None:
            return
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._warn_meldung("Voller Online-Modus erforderlich", msg_online)
            return

        self._sync_laeuft = True
        self._aktualisiere_aktions_buttons_status()
        self._melde_fortschritt(0, 0, "Suche komische Adressen in PostgreSQL...")
        self._log("[Komische Adressen] Lade Kanzleiadressbuch aus PostgreSQL...")

        def worker():
            try:
                rows = self.repo.lade_alle(order_by="ID")
                treffer: list[tuple[dict[str, object], list[str]]] = []
                total = len(rows)
                for idx, rec in enumerate(rows, start=1):
                    if idx % 250 == 0 or idx == total:
                        self._melde_fortschritt(idx, total, "Prüfe Adressen auf Auffälligkeiten...")
                    gruende = self._bewerte_komische_adresse(rec)
                    if gruende:
                        treffer.append((dict(rec), gruende))
                self._ui_schedule(lambda t=treffer, tot=total: self._zeige_komische_adressen_dialog(t, tot))
            except Exception as exc:
                self._ui_schedule(lambda err=exc: self._komische_adressen_fehler(err))

        threading.Thread(target=worker, daemon=True).start()

    def _komische_adressen_fehler(self, exc: Exception) -> None:
        self._sync_laeuft = False
        self._aktualisiere_aktions_buttons_status()
        self._log(f"[Fehler] Suche nach komischen Adressen fehlgeschlagen: {exc}")
        self._fehler_meldung("Komische Adressen", str(exc))

    def _zeige_komische_adressen_dialog(
        self,
        treffer: list[tuple[dict[str, object], list[str]]],
        gesamt_geprueft: int,
    ) -> None:
        self._sync_laeuft = False
        self._aktualisiere_aktions_buttons_status()
        if self.root is None:
            return

        self._log(f"[Komische Adressen] {len(treffer)} von {gesamt_geprueft} Adressen auffällig.")
        if not treffer:
            self._info_meldung(
                "Komische Adressen",
                f"Es wurden keine auffälligen Adressen unter {gesamt_geprueft} Einträgen gefunden.",
            )
            return

        dlg = tk.Toplevel(self.root)
        dlg.title("Komische Adressen – Einzelprüfung")
        dlg.transient(self.root)
        dlg.grab_set()
        self._zentriere_dialog_auf_hauptfenster(dlg, 780, 560)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        top_row = ttk.Frame(frm)
        top_row.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        lbl_pos = ttk.Label(top_row, text="", font=("Segoe UI", 10, "bold"))
        lbl_pos.pack(side=tk.LEFT)

        show_skipped_var = tk.BooleanVar(value=False)
        chk_skipped = ttk.Checkbutton(top_row, text="Übersprungene erneut anzeigen", variable=show_skipped_var)
        chk_skipped.pack(side=tk.RIGHT)

        lbl_gruende = ttk.Label(frm, text="", wraplength=740, foreground="#991b1b", font=("Segoe UI", 9, "bold"))
        lbl_gruende.grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))

        felder = [
            ("Name", ("Name", "name"), "Name"),
            ("Vorname", ("Vorname", "vorname"), "Vorname"),
            ("Titel", ("Titel", "titel"), "Titel"),
            ("Straße", ("Strasse", "Straße", "strasse"), "Strasse"),
            ("PLZ", ("PLZ", "plz"), "PLZ"),
            ("Ort", ("Ort", "ort"), "Ort"),
            ("Geburtsdatum", ("Geburtsdatum", "geburtsdatum"), "Geburtsdatum"),
            ("E-Mail geschäftl.", ("EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl"), "EMailGeschäftl"),
            ("E-Mail privat", ("EMailPrivat", "Emailprivat", "email_privat"), "EMailPrivat"),
            ("Bemerkung 1", ("Bemerkung1", "Bemerkungen1", "bemerkung1"), "Bemerkung1"),
            ("Bemerkung 2", ("Bemerkung2", "Bemerkungen2", "bemerkung2"), "Bemerkung2"),
        ]
        vars_map: dict[str, tk.StringVar] = {}
        for r_idx, (lbl_txt, keys, target_key) in enumerate(felder, start=2):
            ttk.Label(frm, text=f"{lbl_txt}:").grid(row=r_idx, column=0, sticky="e", padx=(0, 8), pady=3)
            sv = tk.StringVar()
            ttk.Entry(frm, textvariable=sv).grid(row=r_idx, column=1, sticky="ew", pady=3)
            vars_map[target_key] = sv

        kandidaten = list(treffer)
        cursor = {"pos": 0}

        def _rec_id_key(rec: dict[str, object]) -> str:
            return _feld_text(rec, "ID", "id") or str(id(rec))

        def _sichtbare_indices() -> list[int]:
            if show_skipped_var.get():
                return list(range(len(kandidaten)))
            return [
                i for i, (rec, _g) in enumerate(kandidaten)
                if _rec_id_key(rec) not in self._uebersprungene_komische_ids
            ]

        def _lade_aktuellen(step: int = 0) -> None:
            vis = _sichtbare_indices()
            if not vis:
                lbl_pos.configure(text="Keine weiteren auffälligen Adressen mehr angezeigt.")
                lbl_gruende.configure(text="")
                for sv in vars_map.values():
                    sv.set("")
                return
            pos = max(0, min(step, len(vis) - 1))
            cursor["pos"] = pos
            real_idx = vis[pos]
            rec, gruende = kandidaten[real_idx]
            rid = _rec_id_key(rec)
            skip_tag = " [ÜBERSPRUNGEN]" if rid in self._uebersprungene_komische_ids else ""
            lbl_pos.configure(text=f"Eintrag {pos + 1} von {len(vis)}  |  ID={rid}{skip_tag}")
            lbl_gruende.configure(text="Auffälligkeiten: " + ", ".join(gruende))
            for _lbl_txt, keys, target_key in felder:
                vars_map[target_key].set(_feld_text(rec, *keys))

        chk_skipped.configure(command=lambda: _lade_aktuellen(0))

        def _aktuelle_real_idx() -> int | None:
            vis = _sichtbare_indices()
            if not vis:
                return None
            pos = max(0, min(cursor["pos"], len(vis) - 1))
            return vis[pos]

        def on_speichern():
            real_idx = _aktuelle_real_idx()
            if real_idx is None:
                return
            rec, _g = kandidaten[real_idx]
            upd = dict(rec)
            for _lbl_txt, _keys, target_key in felder:
                val = vars_map[target_key].get().strip()
                upd[target_key] = val
                upd[target_key.lower()] = val
            _setze_sync_metadaten(upd, stand_val=cx_datum_zeit())
            try:
                self.repo.speichere_adresse(upd, is_new=False)
                rid = _rec_id_key(upd)
                self._entferne_uebersprungen("komische", rid)
                neue_gruende = self._bewerte_komische_adresse(upd)
                if neue_gruende:
                    kandidaten[real_idx] = (upd, neue_gruende)
                else:
                    kandidaten.pop(real_idx)
                self._log(f"[Komische Adressen] ID={rid} gespeichert.")
                _lade_aktuellen(cursor["pos"])
            except Exception as exc:
                messagebox.showerror("Speichern fehlgeschlagen", str(exc), parent=dlg)

        def on_loeschen():
            real_idx = _aktuelle_real_idx()
            if real_idx is None:
                return
            rec, _g = kandidaten[real_idx]
            rid = _rec_id_key(rec)
            anzeige = self._kontakt_anzeige_name(rec)
            if not messagebox.askyesno(
                "Adresse löschen",
                f"Soll die Adresse '{anzeige}' (ID={rid}) wirklich aus dem Kanzleiadressbuch gelöscht werden?",
                parent=dlg,
            ):
                return
            try:
                self._loesche_adresse_repo_oder_pg(rid)
                self._entferne_uebersprungen("komische", rid)
                kandidaten.pop(real_idx)
                self._log(f"[Komische Adressen] ID={rid} ('{anzeige}') gelöscht.")
                _lade_aktuellen(cursor["pos"])
            except Exception as exc:
                messagebox.showerror("Löschen fehlgeschlagen", str(exc), parent=dlg)

        def on_ueberspringen():
            real_idx = _aktuelle_real_idx()
            if real_idx is None:
                return
            rec, _g = kandidaten[real_idx]
            rid = _rec_id_key(rec)
            self._merke_uebersprungen("komische", rid, _feld_text(rec, "Stand", "stand"))
            self._log(f"[Komische Adressen] ID={rid} übersprungen (gemerkt).")
            if show_skipped_var.get():
                _lade_aktuellen(cursor["pos"] + 1)
            else:
                _lade_aktuellen(cursor["pos"])

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=len(felder) + 2, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        ttk.Button(btn_row, text="Speichern", command=on_speichern).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_row, text="Löschen", command=on_loeschen).pack(side=tk.LEFT, padx=6)
        ttk.Button(btn_row, text="Überspringen", command=on_ueberspringen).pack(side=tk.LEFT, padx=6)
        ttk.Button(btn_row, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

        _lade_aktuellen(0)
        self.root.wait_window(dlg)

    @classmethod
    def _finde_doppelte_gruppen(cls, rows: list[dict[str, object]]) -> list[tuple[list[dict[str, object]], str]]:
        """Gruppiert Datensätze mit wahrscheinlichen Dubletten (Name+Vorname, E-Mail oder Telefon)."""
        gruppen_map: dict[str, list[dict[str, object]]] = {}
        gruende_map: dict[str, set[str]] = {}

        def _add_key(key: str, grund: str, rec: dict[str, object]) -> None:
            if not key:
                return
            gruppen_map.setdefault(key, [])
            if not any(existing is rec for existing in gruppen_map[key]):
                gruppen_map[key].append(rec)
            gruende_map.setdefault(key, set()).add(grund)

        for rec in rows:
            name = _normalisiere_vergleichswert(_feld_text(rec, "Name", "name"))
            vorname = _normalisiere_vergleichswert(_feld_text(rec, "Vorname", "vorname"))
            if name and vorname:
                _add_key(f"nv:{name}|{vorname}", "Name + Vorname identisch", rec)

            mail_g = _normalisiere_vergleichswert(_feld_text(rec, "EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl"))
            mail_p = _normalisiere_vergleichswert(_feld_text(rec, "EMailPrivat", "Emailprivat", "email_privat"))
            for m_val in (mail_g, mail_p):
                if m_val and "@" in m_val:
                    _add_key(f"mail:{m_val}", "E-Mail identisch", rec)

            tel_keys = [
                re.sub(r"[^0-9]+", "", _feld_text(rec, k))
                for k in (
                    "TelGeschäftl", "Telgeschäftl", "tel_geschaeftl",
                    "HandyGeschäftl", "Handygeschäftl", "handy_geschaeftl",
                    "TelPrivat", "tel_privat", "HandyPrivat", "handy_privat",
                )
            ]
            for t_val in tel_keys:
                if len(t_val) >= 6:
                    _add_key(f"tel:{t_val}", "Telefonnummer identisch", rec)

        ergebnis: list[tuple[list[dict[str, object]], str]] = []
        gesehene_sets: set[tuple[str, ...]] = set()
        for key, recs in gruppen_map.items():
            if len(recs) < 2:
                continue
            ids_tuple = tuple(sorted(_feld_text(r, "ID", "id") or str(id(r)) for r in recs))
            if ids_tuple in gesehene_sets:
                continue
            gesehene_sets.add(ids_tuple)
            grund_txt = ", ".join(sorted(gruende_map.get(key, {"Dublettenverdacht"})))
            ergebnis.append((list(recs), grund_txt))
        return ergebnis

    def doppelte_adressen_dialog(self) -> None:
        """Sucht im Kanzleiadressbuch (PostgreSQL) nach doppelten Adressen und bietet sie analog zum CardDAV-Abgleich an."""
        if self.root is None:
            return
        ok_online, msg_online = self._ist_voller_online_modus()
        if not ok_online:
            self._warn_meldung("Voller Online-Modus erforderlich", msg_online)
            return

        self._sync_laeuft = True
        self._aktualisiere_aktions_buttons_status()
        self._melde_fortschritt(0, 0, "Suche doppelte Adressen in PostgreSQL...")
        self._log("[Doppelte] Lade Kanzleiadressbuch aus PostgreSQL...")

        def worker():
            try:
                rows = self.repo.lade_alle(order_by="ID")
                gruppen = self._finde_doppelte_gruppen(rows)
                self._ui_schedule(lambda g=gruppen, tot=len(rows): self._zeige_doppelte_adressen_dialog(g, tot))
            except Exception as exc:
                self._ui_schedule(lambda err=exc: self._doppelte_adressen_fehler(err))

        threading.Thread(target=worker, daemon=True).start()

    def _doppelte_adressen_fehler(self, exc: Exception) -> None:
        self._sync_laeuft = False
        self._aktualisiere_aktions_buttons_status()
        self._log(f"[Fehler] Suche nach doppelten Adressen fehlgeschlagen: {exc}")
        self._fehler_meldung("Doppelte Adressen", str(exc))

    def _zeige_doppelte_adressen_dialog(
        self,
        gruppen: list[tuple[list[dict[str, object]], str]],
        gesamt_geprueft: int,
    ) -> None:
        self._sync_laeuft = False
        self._aktualisiere_aktions_buttons_status()
        if self.root is None:
            return

        self._log(f"[Doppelte] {len(gruppen)} Dublettengruppen unter {gesamt_geprueft} Adressen gefunden.")
        if not gruppen:
            self._info_meldung(
                "Doppelte Adressen",
                f"Es wurden keine doppelten Adressen unter {gesamt_geprueft} Einträgen gefunden.",
            )
            return

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Doppelte Adressen – {len(gruppen)} Gruppen")
        dlg.transient(self.root)
        dlg.grab_set()
        self._zentriere_dialog_auf_hauptfenster(dlg, 1060, 680)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)

        top_info = ttk.Frame(frm)
        top_info.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(
            top_info,
            text="Dublettenprüfung im Kanzleiadressbuch (PostgreSQL) – Gruppe wählen, bearbeiten, überspringen oder löschen",
            font=("Segoe UI", 10, "bold"),
        ).pack(side=tk.LEFT)

        show_skipped_var = tk.BooleanVar(value=False)
        chk_skipped = ttk.Checkbutton(
            top_info,
            text="Übersprungene Einträge erneut anzeigen",
            variable=show_skipped_var,
        )
        chk_skipped.pack(side=tk.RIGHT)

        cols = ("gruppe", "treffer", "grund")
        tree = ttk.Treeview(frm, columns=cols, show="headings", height=6)
        tree.heading("gruppe", text="Eintrag A")
        tree.heading("treffer", text="Dubletten-Treffer (Anzahl)")
        tree.heading("grund", text="Kriterium")
        tree.column("gruppe", width=320, anchor="w")
        tree.column("treffer", width=260, anchor="w")
        tree.column("grund", width=440, anchor="w")
        tree.pack(fill=tk.X, pady=(0, 6))

        vergleich_box = ttk.LabelFrame(
            frm,
            text="Direkter Feldvergleich: Eintrag A (bearbeitbar) vs. Eintrag B (Referenz)",
            padding=8,
        )
        vergleich_box.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(vergleich_box, highlightthickness=0)
        sb = ttk.Scrollbar(vergleich_box, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        grid_frm = ttk.Frame(canvas)
        win_id = canvas.create_window((0, 0), window=grid_frm, anchor="nw")
        grid_frm.columnconfigure(1, weight=1)
        grid_frm.columnconfigure(2, weight=1)

        def _resize_scroll(_e=None):
            if canvas.winfo_exists():
                canvas.configure(scrollregion=canvas.bbox("all"))

        def _resize_win(e):
            if canvas.winfo_exists() and e.width > 0:
                canvas.itemconfigure(win_id, width=e.width)

        grid_frm.bind("<Configure>", _resize_scroll)
        canvas.bind("<Configure>", _resize_win)

        ttk.Label(grid_frm, text="Feld", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, padx=4, pady=3, sticky="w")
        ttk.Label(grid_frm, text="Eintrag A (bearbeitbar)", font=("Segoe UI", 9, "bold")).grid(row=0, column=1, padx=4, pady=3, sticky="ew")
        ttk.Label(grid_frm, text="Eintrag B (Referenz)", font=("Segoe UI", 9, "bold")).grid(row=0, column=2, padx=4, pady=3, sticky="ew")

        zeilen_widgets: list[tuple[tk.StringVar, tk.StringVar, str, tuple[str, ...]]] = []
        for row_idx, (label_txt, keys, target_key) in enumerate(self.ABGLEICH_FELDER, start=1):
            a_var = tk.StringVar()
            b_var = tk.StringVar()
            ttk.Label(grid_frm, text=label_txt).grid(row=row_idx, column=0, padx=4, pady=2, sticky="e")
            ttk.Entry(grid_frm, textvariable=a_var).grid(row=row_idx, column=1, padx=4, pady=2, sticky="ew")
            ttk.Entry(grid_frm, textvariable=b_var, state="readonly").grid(row=row_idx, column=2, padx=4, pady=2, sticky="ew")
            zeilen_widgets.append((a_var, b_var, target_key, keys))

        akt_gruppen = [list(recs) for recs, _g in gruppen]
        akt_gruende = [grund for _recs, grund in gruppen]

        def _gruppe_key(recs: list[dict[str, object]]) -> str:
            ids = sorted(_feld_text(r, "ID", "id") or str(id(r)) for r in recs)
            return "|".join(ids)

        def _lade_gruppe(_evt=None):
            sel = tree.selection()
            if not sel or not tree.exists(sel[0]):
                for a_var, b_var, _tk, _ks in zeilen_widgets:
                    a_var.set("")
                    b_var.set("")
                return
            idx = int(sel[0])
            recs = akt_gruppen[idx]
            rec_a = recs[0]
            rec_b = recs[1] if len(recs) > 1 else {}
            for a_var, b_var, _tk, keys in zeilen_widgets:
                a_var.set(_feld_text(rec_a, *keys))
                b_var.set(_feld_text(rec_b, *keys) if rec_b else "")
            vergleich_box.configure(
                text=(
                    f"Direkter Feldvergleich: ID {_feld_text(rec_a, 'ID', 'id')} "
                    f"vs. ID {_feld_text(rec_b, 'ID', 'id') or '-'}"
                )
            )

        def _befuelle_liste(bevorzug_iid: str = "") -> None:
            for iid in tree.get_children():
                tree.delete(iid)
            include_skipped = bool(show_skipped_var.get())
            sichtbar = 0
            uebersprungen = 0
            for idx, recs in enumerate(akt_gruppen):
                if len(recs) < 2:
                    continue
                gkey = _gruppe_key(recs)
                is_skip = gkey in self._uebersprungene_doppelte_ids
                if is_skip:
                    uebersprungen += 1
                    if not include_skipped:
                        continue
                rec_a = recs[0]
                name_a = f"{self._kontakt_anzeige_name(rec_a)} (ID {_feld_text(rec_a, 'ID', 'id')})"
                if is_skip:
                    name_a = f"{name_a} [übersprungen]"
                tree.insert("", tk.END, iid=str(idx), values=(name_a, f"{len(recs)} Einträge", akt_gruende[idx]))
                sichtbar += 1
            dlg.title(f"Doppelte Adressen – {sichtbar} angezeigt ({uebersprungen} übersprungen)")
            children = tree.get_children()
            if bevorzug_iid and tree.exists(bevorzug_iid):
                tree.selection_set(bevorzug_iid)
            elif children:
                tree.selection_set(children[0])
            _lade_gruppe()

        chk_skipped.configure(command=lambda: _befuelle_liste())
        tree.bind("<<TreeviewSelect>>", _lade_gruppe)

        def _get_sel_idx() -> int | None:
            sel = tree.selection()
            if not sel:
                messagebox.showwarning("Keine Auswahl", "Bitte zuerst eine Gruppe auswählen.", parent=dlg)
                return None
            return int(sel[0])

        def on_speichern():
            idx = _get_sel_idx()
            if idx is None:
                return
            recs = akt_gruppen[idx]
            rec_a = dict(recs[0])
            for a_var, _b_var, target_key, _ks in zeilen_widgets:
                val = a_var.get().strip()
                rec_a[target_key] = val
                rec_a[target_key.lower()] = val
            _setze_sync_metadaten(rec_a, stand_val=cx_datum_zeit())
            try:
                self.repo.speichere_adresse(rec_a, is_new=False)
                recs[0] = rec_a
                self._entferne_uebersprungen("doppelte", _gruppe_key(recs))
                self._log(f"[Doppelte] Eintrag A (ID={_feld_text(rec_a, 'ID', 'id')}) gespeichert.")
                _befuelle_liste(bevorzug_iid=str(idx))
            except Exception as exc:
                messagebox.showerror("Speichern fehlgeschlagen", str(exc), parent=dlg)

        def on_ueberspringen():
            idx = _get_sel_idx()
            if idx is None:
                return
            gkey = _gruppe_key(akt_gruppen[idx])
            self._merke_uebersprungen("doppelte", gkey)
            self._log(f"[Doppelte] Gruppe {gkey} übersprungen (gemerkt).")
            _befuelle_liste()

        def _loesche_eintrag_in_gruppe(pos_in_gruppe: int, label: str) -> None:
            idx = _get_sel_idx()
            if idx is None:
                return
            recs = akt_gruppen[idx]
            if len(recs) <= pos_in_gruppe:
                messagebox.showwarning("Nicht vorhanden", f"{label} ist in dieser Gruppe nicht vorhanden.", parent=dlg)
                return
            target = recs[pos_in_gruppe]
            rid = _feld_text(target, "ID", "id")
            if not messagebox.askyesno(
                f"{label} löschen",
                f"Soll {label} ('{self._kontakt_anzeige_name(target)}', ID={rid}) wirklich gelöscht werden?",
                parent=dlg,
            ):
                return
            try:
                self._loesche_adresse_repo_oder_pg(rid)
                self._entferne_uebersprungen("doppelte", _gruppe_key(recs))
                recs.pop(pos_in_gruppe)
                if len(recs) < 2:
                    akt_gruppen.pop(idx)
                self._log(f"[Doppelte] {label} (ID={rid}) gelöscht.")
                _befuelle_liste()
            except Exception as exc:
                messagebox.showerror("Löschen fehlgeschlagen", str(exc), parent=dlg)

        def on_loeschen_a():
            _loesche_eintrag_in_gruppe(0, "Eintrag A")

        def on_loeschen_b():
            _loesche_eintrag_in_gruppe(1, "Eintrag B")

        btn_bar = ttk.Frame(frm)
        btn_bar.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(btn_bar, text="Eintrag A speichern", command=on_speichern).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(btn_bar, text="Überspringen", command=on_ueberspringen).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_bar, text="Eintrag A löschen", command=on_loeschen_a).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_bar, text="Eintrag B löschen", command=on_loeschen_b).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_bar, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

        _befuelle_liste()
        self.root.wait_window(dlg)

    def _finde_alternative_adresse_nach_bereinigung(
        self,
        alt_rec: dict[str, object],
        local_rows: list[dict[str, object]],
    ) -> tuple[dict[str, object] | None, str]:
        """Sucht nach einer alternativ angelegten Adresse (andere ID) nach Adressbereinigung."""
        alt_id = _feld_text(alt_rec, "ID", "id")
        a_name = _normalisiere_vergleichswert(_feld_text(alt_rec, "Name", "name"))
        a_vorname = _normalisiere_vergleichswert(_feld_text(alt_rec, "Vorname", "vorname"))
        a_mail_g = _normalisiere_vergleichswert(_feld_text(alt_rec, "EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl"))
        a_mail_p = _normalisiere_vergleichswert(_feld_text(alt_rec, "EMailPrivat", "Emailprivat", "email_privat"))
        a_tel = re.sub(
            r"[^0-9]+",
            "",
            _feld_text(
                alt_rec,
                "TelGeschäftl", "tel_geschaeftl", "HandyGeschäftl", "handy_geschaeftl",
                "TelPrivat", "tel_privat", "HandyPrivat", "handy_privat",
            ),
        )
        a_plz = _normalisiere_vergleichswert(_feld_text(alt_rec, "PLZ", "plz"))
        a_ort = _normalisiere_vergleichswert(_feld_text(alt_rec, "Ort", "ort"))

        best_rec: dict[str, object] | None = None
        best_score = 0
        best_grund = ""

        for cand in local_rows:
            cid = _feld_text(cand, "ID", "id")
            if not cid or cid == alt_id:
                continue
            c_name = _normalisiere_vergleichswert(_feld_text(cand, "Name", "name"))
            c_vorname = _normalisiere_vergleichswert(_feld_text(cand, "Vorname", "vorname"))
            c_mail_g = _normalisiere_vergleichswert(_feld_text(cand, "EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl"))
            c_mail_p = _normalisiere_vergleichswert(_feld_text(cand, "EMailPrivat", "Emailprivat", "email_privat"))
            c_tel = re.sub(
                r"[^0-9]+",
                "",
                _feld_text(
                    cand,
                    "TelGeschäftl", "tel_geschaeftl", "HandyGeschäftl", "handy_geschaeftl",
                    "TelPrivat", "tel_privat", "HandyPrivat", "handy_privat",
                ),
            )
            c_plz = _normalisiere_vergleichswert(_feld_text(cand, "PLZ", "plz"))
            c_ort = _normalisiere_vergleichswert(_feld_text(cand, "Ort", "ort"))

            score = 0
            gruende: list[str] = []
            if a_name and c_name:
                if a_name == c_name:
                    if a_vorname and c_vorname and a_vorname == c_vorname:
                        score += 60
                        gruende.append("Name + Vorname identisch")
                    else:
                        score += 45
                        gruende.append("Name identisch")
                elif len(a_name) >= 4 and len(c_name) >= 4 and (a_name in c_name or c_name in a_name):
                    score += 35
                    gruende.append("Name teilidentisch")
            if ((a_mail_g and a_mail_g in (c_mail_g, c_mail_p)) or (a_mail_p and a_mail_p in (c_mail_g, c_mail_p))):
                score += 45
                gruende.append("E-Mail identisch")
            if a_tel and len(a_tel) >= 6 and c_tel and a_tel == c_tel:
                score += 40
                gruende.append("Telefon identisch")
            if a_plz and c_plz and a_plz == c_plz and a_ort and c_ort and a_ort == c_ort:
                score += 15
                gruende.append("PLZ + Ort identisch")

            if score >= 45 and score > best_score:
                best_score = score
                best_rec = cand
                best_grund = ", ".join(dict.fromkeys(gruende))

        return best_rec, best_grund

    @staticmethod
    def _ermittle_merged_ersatz_daten(
        alt_rec: dict[str, object],
        neu_rec: dict[str, object],
    ) -> tuple[dict[str, object], list[str]]:
        """
        Erstellt den zusammengeführten Zieldatensatz für den Ersatz:
        - Alle CardDAV-Felder kommen primär aus `neu_rec` (mit Fallback auf `alt_rec`, falls in `neu_rec` leer).
        - Alle nicht mit CardDAV synchronisierten PG-Felder (Bank, Finanzen, RSV, Versicherung,
          Nationalität, Familienstand, Religion, Geburtsname/-ort, Cloudlink/-pw) werden aus `alt_rec`
          übernommen, sofern sie in `neu_rec` leer sind.
        """
        nicht_carddav_felder: list[tuple[str, tuple[str, ...]]] = [
            ("kto", ("kto", "Kto")),
            ("blz", ("blz", "BLZ")),
            ("bank", ("bank", "Bank")),
            ("honorar", ("honorar", "Honorar")),
            ("fremdgeld", ("fremdgeld", "Fremdgeld")),
            ("auslagen", ("auslagen", "Auslagen")),
            ("auslagen_b", ("auslagen_b", "AuslagenB")),
            ("rsv", ("rsv", "RSV")),
            ("rsv_vers_nr", ("rsv_vers_nr", "RsvVersNr")),
            ("rsv_vn_name", ("rsv_vn_name", "RsvVnName")),
            ("rsv_sb", ("rsv_sb", "RsvSb")),
            ("versicherung", ("versicherung", "Versicherung")),
            ("versicherungsart", ("versicherungsart", "Versicherungsart")),
            ("vers_nr", ("vers_nr", "VersNr")),
            ("vers_name_vn", ("vers_name_vn", "VersNameVn")),
            ("nationalitaet", ("nationalitaet", "Nationalität")),
            ("familienstand", ("familienstand", "Familienstand")),
            ("religion", ("religion", "Religion")),
            ("geburtsname", ("geburtsname", "Geburtsname")),
            ("geburtsort", ("geburtsort", "Geburtsort")),
            ("cloudlink", ("cloudlink", "Cloudlink")),
            ("cloudpw", ("cloudpw", "Cloudpw")),
            ("bemerkung1", ("bemerkung1", "Bemerkung1")),
            ("bemerkungen1", ("bemerkungen1", "Bemerkungen1")),
            ("bemerkung2", ("bemerkung2", "Bemerkung2")),
            ("bemerkungen2", ("bemerkungen2", "Bemerkungen2")),
        ]

        merged = dict(neu_rec)
        merged["ID"] = _feld_wert(alt_rec, "ID", "id")
        merged["id"] = _feld_wert(alt_rec, "ID", "id")

        uebernommene_felder: list[str] = []
        for col_name, keys in nicht_carddav_felder:
            alt_val = _feld_text(alt_rec, *keys)
            neu_val = _feld_text(neu_rec, *keys)
            if alt_val and not neu_val:
                merged[col_name] = alt_val
                uebernommene_felder.append(col_name)
            elif neu_val:
                merged[col_name] = neu_val

        return merged, uebernommene_felder

    def _frage_ersetzung_durch_alternative_im_ui(
        self,
        alt_rec: dict[str, object],
        neu_rec: dict[str, object],
        az_liste: str,
        grund: str,
    ) -> str:
        """Zeigt die zu löschende Adresse, die Alternative und das zusammengeführte Ergebnis (inkl. Bankdaten usw.) an.
        Rückgabe: 'replace' (Ersetzen), 'keep' (Behalten) oder 'cancel' (Abbrechen für restlichen Lauf)."""
        if self.no_gui or self.root is None:
            return "keep"

        entscheidung = {"aktion": "keep"}
        fertig = threading.Event()
        merged_rec, uebernommene = self._ermittle_merged_ersatz_daten(alt_rec, neu_rec)

        def _ui_show():
            try:
                assert self.root is not None
                dlg = tk.Toplevel(self.root)
                dlg.title("Aktenbezug – Alternative Adresse übernehmen?")
                dlg.transient(self.root)
                dlg.grab_set()
                self.root.update_idletasks()
                rw = int(self.root.winfo_width())
                rh = int(self.root.winfo_height())
                rx = int(self.root.winfo_x())
                ry = int(self.root.winfo_y())
                if rw < 400:
                    rw = self.fenster_b
                if rh < 300:
                    rh = self.fenster_h
                dlg.geometry(f"{rw}x{rh}+{rx}+{ry}")

                frm = ttk.Frame(dlg, padding=14)
                frm.pack(fill=tk.BOTH, expand=True)
                frm.columnconfigure(0, weight=1)
                frm.columnconfigure(1, weight=1)
                frm.columnconfigure(2, weight=1)

                ttk.Label(
                    frm,
                    text="Adresse konnte wegen Aktenbezug nicht gelöscht werden – mögliche Bereinigungs-Alternative gefunden:",
                    font=("Segoe UI", 10, "bold"),
                    foreground="#991b1b",
                ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))

                ueb_txt = ", ".join(uebernommene) if uebernommene else "keine zusätzlichen Felder leer"
                ttk.Label(
                    frm,
                    text=f"Verknüpfte Akten: {az_liste or '-'}  |  Übereinstimmung: {grund or '-'}  |  Aus alter Adresse übernommene Nicht-CardDAV-Felder: {ueb_txt}",
                    foreground="#1e3a8a",
                    wraplength=1090,
                ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, 8))

                def _fmt_adr(rec: dict[str, object]) -> str:
                    lines = [
                        f"ID: {_feld_text(rec, 'ID', 'id') or '-'}",
                        f"Name: {_feld_text(rec, 'Name', 'name') or '-'}",
                        f"Vorname: {_feld_text(rec, 'Vorname', 'vorname') or '-'}",
                        f"Straße: {_feld_text(rec, 'Strasse', 'Straße', 'strasse') or '-'}",
                        f"PLZ / Ort: {(_feld_text(rec, 'PLZ', 'plz') + ' ' + _feld_text(rec, 'Ort', 'ort')).strip() or '-'}",
                        f"E-Mail: {(_feld_text(rec, 'EMailGeschäftl', 'email_geschaeftl') or _feld_text(rec, 'EMailPrivat', 'email_privat')) or '-'}",
                        f"Telefon: {(_feld_text(rec, 'TelGeschäftl', 'tel_geschaeftl') or _feld_text(rec, 'TelPrivat', 'tel_privat')) or '-'}",
                        f"CardDAV-UID: {_feld_text(rec, 'CardDavUid', 'carddav_uid', 'SyncUuid', 'sync_uuid') or '-'}",
                        "",
                        "--- Bank & Finanzen ---",
                        f"Bank: {_feld_text(rec, 'bank', 'Bank') or '-'}",
                        f"Kto / IBAN: {_feld_text(rec, 'kto', 'Kto') or '-'}",
                        f"BLZ / BIC: {_feld_text(rec, 'blz', 'BLZ') or '-'}",
                        f"Honorar: {_feld_text(rec, 'honorar', 'Honorar') or '-'}",
                        f"Fremdgeld: {_feld_text(rec, 'fremdgeld', 'Fremdgeld') or '-'}",
                        f"Auslagen: {_feld_text(rec, 'auslagen', 'Auslagen') or '-'}",
                        f"Auslagen B: {_feld_text(rec, 'auslagen_b', 'AuslagenB') or '-'}",
                        "",
                        "--- RSV & Versicherung ---",
                        f"RSV: {_feld_text(rec, 'rsv', 'RSV') or '-'}",
                        f"RSV-Nr.: {_feld_text(rec, 'rsv_vers_nr', 'RsvVersNr') or '-'}",
                        f"RSV-VN: {_feld_text(rec, 'rsv_vn_name', 'RsvVnName') or '-'}",
                        f"RSV-SB: {_feld_text(rec, 'rsv_sb', 'RsvSb') or '-'}",
                        f"Versicherung: {_feld_text(rec, 'versicherung', 'Versicherung') or '-'}",
                        f"Vers.-Art: {_feld_text(rec, 'versicherungsart', 'Versicherungsart') or '-'}",
                        f"Vers.-Nr.: {_feld_text(rec, 'vers_nr', 'VersNr') or '-'}",
                        f"Vers.-VN: {_feld_text(rec, 'vers_name_vn', 'VersNameVn') or '-'}",
                        "",
                        "--- Weitere Daten ---",
                        f"Nationalität: {_feld_text(rec, 'nationalitaet', 'Nationalität') or '-'}",
                        f"Familienstand: {_feld_text(rec, 'familienstand', 'Familienstand') or '-'}",
                        f"Religion: {_feld_text(rec, 'religion', 'Religion') or '-'}",
                        f"Geburtsname: {_feld_text(rec, 'geburtsname', 'Geburtsname') or '-'}",
                        f"Geburtsort: {_feld_text(rec, 'geburtsort', 'Geburtsort') or '-'}",
                        f"Cloudlink: {_feld_text(rec, 'cloudlink', 'Cloudlink') or '-'}",
                        f"Cloudpw: {'(vorhanden)' if _feld_text(rec, 'cloudpw', 'Cloudpw') else '-'}",
                        "",
                        "--- Bemerkungen ---",
                        f"Bemerkung 1: {_feld_text(rec, 'bemerkung1', 'Bemerkung1') or '-'}",
                        f"Bemerkungen 1: {_feld_text(rec, 'bemerkungen1', 'Bemerkungen1') or '-'}",
                        f"Bemerkung 2: {_feld_text(rec, 'bemerkung2', 'Bemerkung2') or '-'}",
                        f"Bemerkungen 2: {_feld_text(rec, 'bemerkungen2', 'Bemerkungen2') or '-'}",
                    ]
                    return "\n".join(lines)

                box_alt = ttk.LabelFrame(frm, text="1. Zu löschende Adresse (mit Aktenbezug)", padding=8)
                box_alt.grid(row=2, column=0, sticky="nsew", padx=(0, 6), pady=4)
                txt_alt = tk.Text(box_alt, height=18, wrap="word", font=("Consolas", 9))
                txt_alt.insert("1.0", _fmt_adr(alt_rec))
                txt_alt.configure(state="disabled")
                txt_alt.pack(fill=tk.BOTH, expand=True)

                box_neu = ttk.LabelFrame(frm, text="2. Alternative Adresse (neue ID)", padding=8)
                box_neu.grid(row=2, column=1, sticky="nsew", padx=3, pady=4)
                txt_neu = tk.Text(box_neu, height=18, wrap="word", font=("Consolas", 9))
                txt_neu.insert("1.0", _fmt_adr(neu_rec))
                txt_neu.configure(state="disabled")
                txt_neu.pack(fill=tk.BOTH, expand=True)

                box_res = ttk.LabelFrame(frm, text="3. Ergebnis nach Ersetzung (inkl. Bank-/Zusatzdaten)", padding=8)
                box_res.grid(row=2, column=2, sticky="nsew", padx=(6, 0), pady=4)
                txt_res = tk.Text(box_res, height=18, wrap="word", font=("Consolas", 9), background="#f0fdf4")
                txt_res.insert("1.0", _fmt_adr(merged_rec))
                txt_res.configure(state="disabled")
                txt_res.pack(fill=tk.BOTH, expand=True)
                frm.rowconfigure(2, weight=1)

                ttk.Label(
                    frm,
                    text="Soll die zu löschende Adresse durch die 2. Adresse ersetzt werden (ID der alten Adresse "
                         "sowie alle nicht mit CardDAV synchronisierten Felder übernehmen und die alte Adresse aus PostgreSQL löschen)?",
                    wraplength=1090,
                    font=("Segoe UI", 9, "bold"),
                ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(8, 8))

                def on_ja():
                    entscheidung["aktion"] = "replace"
                    dlg.destroy()

                def on_nein():
                    entscheidung["aktion"] = "keep"
                    dlg.destroy()

                def on_abbrechen():
                    entscheidung["aktion"] = "cancel"
                    dlg.destroy()

                btn_row = ttk.Frame(frm)
                btn_row.grid(row=4, column=0, columnspan=3, sticky="ew")
                btn_cancel = ttk.Button(btn_row, text="Abbrechen", command=on_abbrechen)
                btn_cancel.pack(side=tk.LEFT)
                self._set_tooltip(
                    btn_cancel,
                    "Bricht die weitere Prüfung auf alternative Adressen für den restlichen Synchronisationslauf ab "
                    "und behält die betroffene Adresse in PostgreSQL.",
                )
                ttk.Button(btn_row, text="Nein, behalten", command=on_nein).pack(side=tk.RIGHT, padx=(8, 0))
                ttk.Button(btn_row, text="Ja, durch 2. Adresse ersetzen", command=on_ja).pack(side=tk.RIGHT)

                dlg.protocol("WM_DELETE_WINDOW", on_abbrechen)
                dlg.bind("<Escape>", lambda _e: on_abbrechen())
                self.root.wait_window(dlg)
            finally:
                fertig.set()

        self._ui_schedule(_ui_show)
        fertig.wait()
        return str(entscheidung["aktion"])

    def _ersetze_adresse_durch_alternative_pg(self, alt_id_str: str, neu_id_str: str) -> None:
        """
        Weist der alternativen Adresse die ID der zu löschenden Adresse zu,
        übernimmt alle nicht mit CardDAV synchronisierten Felder (sofern in der neuen Adresse leer)
        und löscht die alte Adresse aus public.adressen.
        """
        alt_id = int(str(alt_id_str).strip())
        neu_id = int(str(neu_id_str).strip())
        if alt_id == neu_id:
            return

        nicht_carddav_spalten = (
            "kto", "blz", "bank",
            "honorar", "fremdgeld", "auslagen", "auslagen_b",
            "rsv", "rsv_vers_nr", "rsv_vn_name", "rsv_sb",
            "versicherung", "versicherungsart", "vers_nr", "vers_name_vn",
            "nationalitaet", "familienstand", "religion",
            "geburtsname", "geburtsort",
            "cloudlink", "cloudpw",
            "bemerkung1", "bemerkungen1", "bemerkung2", "bemerkungen2",
        )

        try:
            import psycopg
            conn = psycopg.connect(
                host=self.db_cfg.pg_host,
                port=int(self.db_cfg.pg_port or 5432),
                dbname=self.db_cfg.pg_dbname,
                user=self.db_cfg.pg_user,
                password=self.db_cfg.pg_password,
                sslmode=self.db_cfg.pg_sslmode or "prefer",
            )
        except ImportError:
            import psycopg2
            conn = psycopg2.connect(
                host=self.db_cfg.pg_host,
                port=int(self.db_cfg.pg_port or 5432),
                dbname=self.db_cfg.pg_dbname,
                user=self.db_cfg.pg_user,
                password=self.db_cfg.pg_password,
                sslmode=self.db_cfg.pg_sslmode or "prefer",
            )

        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'adressen'
                    """
                )
                cols = {str(r[0]).lower() for r in cur.fetchall()}
                has_sync_uuid = "sync_uuid" in cols
                has_carddav_uid = "carddav_uid" in cols
                has_carddav_etag = "carddav_etag" in cols
                has_carddav_sync_stand = "carddav_sync_stand" in cols

                cur.execute("SELECT * FROM public.adressen WHERE id = %s FOR UPDATE;", (alt_id,))
                alt_row = cur.fetchone()
                if alt_row is None:
                    raise RuntimeError(f"Zu löschende Adresse ID={alt_id} nicht gefunden.")
                alt_cols = [str(d.name).lower() for d in (cur.description or [])]
                alt_map = dict(zip(alt_cols, alt_row))

                cur.execute("SELECT * FROM public.adressen WHERE id = %s FOR UPDATE;", (neu_id,))
                neu_row = cur.fetchone()
                if neu_row is None:
                    raise RuntimeError(f"Alternative Adresse ID={neu_id} nicht gefunden.")
                neu_cols = [str(d.name).lower() for d in (cur.description or [])]
                neu_map = dict(zip(neu_cols, neu_row))

                # Alte Adresse entfernen, damit Primärschlüssel id=alt_id und Unique-Index sync_uuid frei werden
                cur.execute("DELETE FROM public.adressen WHERE id = %s;", (alt_id,))

                set_parts = ["id = %s", "updated_at = CURRENT_TIMESTAMP"]
                params: list[object] = [alt_id]

                for spalte in nicht_carddav_spalten:
                    if spalte not in cols:
                        continue
                    alt_val = str(alt_map.get(spalte) or "").strip()
                    neu_val = str(neu_map.get(spalte) or "").strip()
                    if alt_val and not neu_val:
                        set_parts.append(f'"{spalte}" = %s')
                        params.append(alt_val)

                if has_sync_uuid and alt_map.get("sync_uuid"):
                    set_parts.append("sync_uuid = %s")
                    params.append(alt_map["sync_uuid"])
                if has_carddav_uid and alt_map.get("carddav_uid"):
                    set_parts.append("carddav_uid = %s")
                    params.append(alt_map["carddav_uid"])
                if has_carddav_etag:
                    set_parts.append("carddav_etag = %s")
                    params.append("")
                if has_carddav_sync_stand:
                    set_parts.append("carddav_sync_stand = %s")
                    params.append("")

                params.append(neu_id)
                cur.execute(f"UPDATE public.adressen SET {', '.join(set_parts)} WHERE id = %s;", params)
        conn.close()

    def _loesche_adresse_repo_oder_pg(self, addr_id: str) -> None:
        """Löscht eine Adresse über AdressRepository oder – falls nicht vorhanden – direkt per PostgreSQL."""
        clean_id = str(addr_id or "").strip()
        if not clean_id:
            raise ValueError("Keine gültige Adress-ID zum Löschen angegeben.")

        for meth_name in ("loesche_adresse", "loesche", "delete", "delete_adresse", "entferne_adresse"):
            fn = getattr(self.repo, meth_name, None)
            if callable(fn):
                fn(clean_id)
                return

        # Fallback: direkte PostgreSQL-Verbindung über self.db_cfg / self.siu
        conn = None
        try:
            import psycopg
            conn = psycopg.connect(
                host=self.db_cfg.pg_host,
                port=int(self.db_cfg.pg_port or 5432),
                dbname=self.db_cfg.pg_dbname,
                user=self.db_cfg.pg_user,
                password=self.db_cfg.pg_password,
                sslmode=self.db_cfg.pg_sslmode or "prefer",
            )
        except ImportError:
            import psycopg2
            conn = psycopg2.connect(
                host=self.db_cfg.pg_host,
                port=int(self.db_cfg.pg_port or 5432),
                dbname=self.db_cfg.pg_dbname,
                user=self.db_cfg.pg_user,
                password=self.db_cfg.pg_password,
                sslmode=self.db_cfg.pg_sslmode or "prefer",
            )

        with conn:
            with conn.cursor() as cur:
                # Tabellennamen ermitteln (Standard: adressen / adresse)
                tbl = "adressen"
                cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_name IN ('adressen', 'adresse', 'si_adressen')
                    ORDER BY CASE table_name
                        WHEN 'adressen' THEN 1
                        WHEN 'adresse' THEN 2
                        ELSE 3
                    END
                    LIMIT 1
                    """
                )
                row = cur.fetchone()
                if row and row[0]:
                    tbl = str(row[0])

                # ID-Spalte ermitteln (id oder ID)
                id_col = "id"
                cur.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = %s
                      AND lower(column_name) = 'id'
                    LIMIT 1
                    """,
                    (tbl,),
                )
                col_row = cur.fetchone()
                if col_row and col_row[0]:
                    id_col = str(col_row[0])

                try:
                    id_param: object = int(clean_id)
                except ValueError:
                    id_param = clean_id

                cur.execute(f'DELETE FROM "{tbl}" WHERE "{id_col}" = %s', (id_param,))
                if cur.rowcount == 0:
                    raise RuntimeError(f"Kein Datensatz mit ID={clean_id} in Tabelle '{tbl}' gefunden.")
        conn.close()

    def _zeige_verwaiste_nc_dialog(
        self,
        client: NextcloudCardDavClient,
        verwaiste: list[dict[str, object]],
    ) -> None:
        if self.root is None:
            return

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Verwaiste Nextcloud-UIDs – {len(verwaiste)} Einträge (nicht in PostgreSQL)")
        dlg.transient(self.root)
        dlg.grab_set()
        self._zentriere_dialog_auf_hauptfenster(dlg, 960, 560)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)

        info_lbl_var = tk.StringVar(
            value=f"CardDAV-Ziel: {client.carddav_url}  |  Verwaiste Einträge: {len(verwaiste)}"
        )
        ttk.Label(frm, textvariable=info_lbl_var, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(0, 6))

        cols = ("name", "vorname", "email", "telefon", "ort", "uid")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="extended", height=16)
        tree.heading("name", text="Name")
        tree.heading("vorname", text="Vorname")
        tree.heading("email", text="E-Mail")
        tree.heading("telefon", text="Telefon / Handy")
        tree.heading("ort", text="PLZ / Ort")
        tree.heading("uid", text="CardDAV-UID")

        tree.column("name", width=150, anchor="w")
        tree.column("vorname", width=130, anchor="w")
        tree.column("email", width=190, anchor="w")
        tree.column("telefon", width=140, anchor="w")
        tree.column("ort", width=140, anchor="w")
        tree.column("uid", width=180, anchor="w")

        for idx, item in enumerate(verwaiste):
            p_rec: dict[str, object] = item.get("parsed") if isinstance(item.get("parsed"), dict) else {}
            mail_txt = _feld_text(p_rec, "EMailGeschäftl", "email_geschaeftl", "EMailPrivat", "email_privat")
            tel_txt = _feld_text(
                p_rec,
                "TelGeschäftl", "tel_geschaeftl", "HandyGeschäftl", "handy_geschaeftl",
                "TelPrivat", "tel_privat", "HandyPrivat", "handy_privat",
            )
            plz_txt = _feld_text(p_rec, "PLZ", "plz")
            ort_txt = _feld_text(p_rec, "Ort", "ort")
            plz_ort = f"{plz_txt} {ort_txt}".strip()
            tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(
                    _feld_text(p_rec, "Name", "name"),
                    _feld_text(p_rec, "Vorname", "vorname"),
                    mail_txt,
                    tel_txt,
                    plz_ort,
                    str(item.get("uid") or ""),
                ),
            )

        scr = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scr.set)
        tree_wrap = ttk.Frame(frm)
        tree_wrap.pack(fill=tk.BOTH, expand=True)
        tree.pack(in_=tree_wrap, side=tk.LEFT, fill=tk.BOTH, expand=True)
        scr.pack(in_=tree_wrap, side=tk.RIGHT, fill=tk.Y)

        status_var_dlg = tk.StringVar(value="Tipp: Mit Strg/Umschalt mehrere Zeilen markieren oder 'Alle markieren' nutzen.")
        ttk.Label(frm, textvariable=status_var_dlg, foreground="#334155").pack(anchor="w", pady=(6, 4))

        def _alle_markieren():
            tree.selection_set(tree.get_children())

        def _loesche_auswahl(iids: list[str]):
            if not iids:
                messagebox.showwarning("Keine Auswahl", "Bitte mindestens einen Eintrag markieren.", parent=dlg)
                return

            ja = messagebox.askyesno(
                "Aus Nextcloud löschen",
                f"Sollen {len(iids)} markierte verwaiste Einträge endgültig auf dem Nextcloud-CardDAV-Server gelöscht werden?",
                parent=dlg,
            )
            if not ja:
                return

            for b in (btn_del_sel, btn_del_all, btn_sel_all, btn_close):
                b.configure(state="disabled")

            def del_worker():
                geloescht = 0
                fehler = 0
                total_del = len(iids)
                for step, iid in enumerate(iids, start=1):
                    idx = int(iid)
                    item = verwaiste[idx]
                    uid_v = str(item.get("uid") or "")
                    p_rec: dict[str, object] = item.get("parsed") if isinstance(item.get("parsed"), dict) else {}
                    anzeige = self._kontakt_anzeige_name(p_rec)

                    self._ui_schedule(
                        lambda s=step, t=total_del, a=anzeige: status_var_dlg.set(
                            f"Lösche {s} von {t}: {a}..."
                        )
                    )
                    try:
                        client.delete_vcard(
                            href=str(item.get("href") or ""),
                            uid_value=uid_v,
                            etag=str(item.get("etag") or ""),
                        )
                        geloescht += 1
                        self._ui_schedule(
                            lambda i=iid, a=anzeige, u=uid_v: (
                                tree.delete(i) if tree.exists(i) else None,
                                self._log(f"[Verwaiste NC-UID gelöscht] '{a}' (UID={u}) auf Nextcloud entfernt."),
                            )
                        )
                    except Exception as exc:
                        fehler += 1
                        self._ui_schedule(
                            lambda a=anzeige, u=uid_v, err=exc: self._log(
                                f"[Fehler beim Löschen verwaister NC-UID] '{a}' (UID={u}): {err}"
                            )
                        )

                def _done():
                    for b in (btn_del_sel, btn_del_all, btn_sel_all, btn_close):
                        if b.winfo_exists():
                            b.configure(state="normal")
                    rest = len(tree.get_children()) if tree.winfo_exists() else 0
                    info_lbl_var.set(f"CardDAV-Ziel: {client.carddav_url}  |  Verwaiste Einträge: {rest}")
                    status_var_dlg.set(f"Fertig: {geloescht} gelöscht, {fehler} Fehler, {rest} verbleibend.")
                    if self.carddav_adress_anzahl is not None:
                        self._aktualisiere_bestandsanzeige(
                            self.db_adress_anzahl,
                            max(0, self.carddav_adress_anzahl - geloescht),
                        )
                    if fehler > 0:
                        messagebox.showwarning(
                            "Löschen mit Fehlern",
                            f"{geloescht} Einträge wurden gelöscht, {fehler} konnten nicht gelöscht werden.",
                            parent=dlg,
                        )
                    else:
                        messagebox.showinfo(
                            "Löschen abgeschlossen",
                            f"{geloescht} verwaiste Einträge wurden auf Nextcloud gelöscht.",
                            parent=dlg,
                        )

                self._ui_schedule(_done)

            threading.Thread(target=del_worker, daemon=True).start()

        btn_bar = ttk.Frame(frm)
        btn_bar.pack(fill=tk.X, pady=(6, 0))

        btn_sel_all = ttk.Button(btn_bar, text="Alle markieren", command=_alle_markieren)
        btn_sel_all.pack(side=tk.LEFT, padx=(0, 6))

        btn_del_sel = ttk.Button(
            btn_bar,
            text="Markierte in Nextcloud löschen",
            command=lambda: _loesche_auswahl(list(tree.selection())),
        )
        btn_del_sel.pack(side=tk.LEFT, padx=6)

        btn_del_all = ttk.Button(
            btn_bar,
            text="Alle verwaisten in Nextcloud löschen",
            command=lambda: _loesche_auswahl(list(tree.get_children())),
        )
        btn_del_all.pack(side=tk.LEFT, padx=6)

        btn_close = ttk.Button(btn_bar, text="Schließen", command=dlg.destroy)
        btn_close.pack(side=tk.RIGHT)

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        children = tree.get_children()
        if children:
            tree.selection_set(children[0])

        self.root.wait_window(dlg)

    def _put_vcard_mit_412_recovery(
        self,
        client: NextcloudCardDavClient,
        uid_val: str,
        vcard_txt: str,
        etag: str,
    ) -> str:
        """Sendet eine vCard und lädt bei HTTP 412 (Precondition Failed) einmalig das Server-ETag nach."""
        try:
            return client.put_vcard(uid_val, vcard_txt, etag=etag)
        except RuntimeError as put_exc:
            if "HTTP 412" in str(put_exc):
                fresh_etag = client.get_remote_etag(uid_val)
                if fresh_etag:
                    return client.put_vcard(uid_val, vcard_txt, etag=fresh_etag)
            raise

    def _ist_kommandozeilen_sync(self, is_cli_sync: bool | None = None) -> bool:
        """Trennt sauber zwischen Kommandozeilen-/Headless-Sync (--nogui / Dienst) und Dialog-/GUI-Aufruf."""
        if is_cli_sync is not None:
            return bool(is_cli_sync)
        return bool(self.no_gui)

    def _run_sync_engine(
        self,
        client: NextcloudCardDavClient,
        richtung: str,
        *,
        is_cli_sync: bool | None = None,
    ) -> tuple[dict[str, int], list[dict[str, str]]]:
        cli_mode = self._ist_kommandozeilen_sync(is_cli_sync)
        stats = {
            "exported": 0,
            "updated_remote": 0,
            "imported": 0,
            "updated_local": 0,
            "deleted_local": 0,
            "skipped_aktenbezug": 0,
            "replaced_by_alt": 0,
            "auto_filtered": 0,
            "unchanged": 0,
            "errors": 0,
        }
        fehler_liste: list[dict[str, str]] = []

        local_rows = self.repo.lade_alle(order_by="ID")
        remote_items = client.fetch_all_vcards()

        remote_by_uid: dict[str, dict[str, object]] = {}
        for item in remote_items:
            parsed = vcard_to_record_dict(item["vcard"])
            uid_val = _feld_text(parsed, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
            if not uid_val:
                uid_val = Path(item["href"]).stem
                _setze_sync_metadaten(parsed, uid_val=uid_val)
            remote_by_uid[uid_val] = {
                "href": item["href"],
                "etag": item["etag"],
                "parsed": parsed,
            }

        local_by_uid: dict[str, dict[str, object]] = {}
        for rec in local_rows:
            uid_val = _feld_text(rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
            if uid_val:
                local_by_uid[uid_val] = rec

        export_candidates = []
        skipped_no_name = 0
        skipped_unchanged_uid = 0
        local_uids_ohne_remote = 0
        local_ohne_uid = 0

        for rec in local_rows:
            uid_val = _feld_text(rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
            if not uid_val:
                local_ohne_uid += 1
            elif uid_val not in remote_by_uid:
                local_uids_ohne_remote += 1

        remote_deleted_candidates: list[dict[str, object]] = []
        if richtung in ("BIDIREKTIONAL", "NUR_EXPORT"):
            for rec in local_rows:
                if not (_feld_text(rec, "Name", "name") or _feld_text(rec, "Vorname", "vorname")):
                    skipped_no_name += 1
                    continue
                uid_val = _feld_text(rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                local_stand = _feld_text(rec, "Stand", "stand")
                last_sync_stand = _feld_text(rec, "CardDavSyncStand", "carddav_sync_stand")
                local_etag = _feld_text(rec, "CardDavEtag", "carddav_etag")
                war_bereits_synced = bool(uid_val) and bool(last_sync_stand or local_etag)
                if richtung == "BIDIREKTIONAL" and war_bereits_synced and uid_val not in remote_by_uid:
                    remote_deleted_candidates.append(rec)
                    continue
                is_new_export = not uid_val
                should_export = is_new_export or (bool(local_stand) and local_stand != last_sync_stand)
                if not should_export:
                    skipped_unchanged_uid += 1
                export_candidates.append(rec)

        verwaiste_nc_liste: list[dict[str, object]] = []
        for uid_k, rem_info in remote_by_uid.items():
            if uid_k not in local_by_uid:
                p_rec = rem_info.get("parsed") if isinstance(rem_info, dict) else {}
                verwaiste_nc_liste.append({
                    "uid": uid_k,
                    "href": str(rem_info.get("href") or "") if isinstance(rem_info, dict) else "",
                    "etag": str(rem_info.get("etag") or "") if isinstance(rem_info, dict) else "",
                    "parsed": p_rec if isinstance(p_rec, dict) else {},
                })
        remote_ohne_lokal = len(verwaiste_nc_liste)

        fehlende_auf_nc: list[dict[str, object]] = []
        fehlende_uid_auf_nc_beispiele: list[str] = []
        for rec in local_rows:
            if not (_feld_text(rec, "Name", "name") or _feld_text(rec, "Vorname", "vorname")):
                continue
            uid_v = _feld_text(rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
            if not uid_v or uid_v not in remote_by_uid:
                fehlende_auf_nc.append(dict(rec))
                if uid_v and uid_v not in remote_by_uid and len(fehlende_uid_auf_nc_beispiele) < 25:
                    rid_txt = _feld_text(rec, "ID", "id") or "?"
                    nm_txt = self._kontakt_anzeige_name(rec)
                    fehlende_uid_auf_nc_beispiele.append(f"ID={rid_txt} ({nm_txt}, UID={uid_v})")

        self._letzte_differenz_kandidaten = fehlende_auf_nc
        self._letzte_verwaiste_nc = verwaiste_nc_liste

        vcards_roh_anz = len(remote_items)
        doppelte_remote_uids = max(0, vcards_roh_anz - len(remote_by_uid))

        import_candidates = list(remote_by_uid.items()) if richtung in ("BIDIREKTIONAL", "NUR_IMPORT") else []
        total_steps = len(export_candidates) + len(import_candidates) + len(remote_deleted_candidates)
        processed = 0

        diff_detail = (
            f"Differenzgründe (PG={len(local_rows)} / NC-UIDs={len(remote_by_uid)}, vCards={vcards_roh_anz}): "
            f"Ohne Name/Vorname={skipped_no_name} | Unverändert={skipped_unchanged_uid} | "
            f"PG ohne UID={local_ohne_uid} | PG-UID fehlt NC={local_uids_ohne_remote} | "
            f"Verwaiste NC-UIDs (nicht in PG)={remote_ohne_lokal} | Doppelte NC-UIDs={doppelte_remote_uids}"
        )

        def _apply_check_and_diff() -> None:
            self.differenz_info_text = diff_detail
            if not self.no_gui and self.root is not None and hasattr(self, "differenz_var"):
                self.differenz_var.set(self.differenz_info_text)
            self._log(
                f"[Bestands-Check] PG={len(local_rows)}, CardDAV(UIDs)={len(remote_by_uid)} (vCards gesamt={vcards_roh_anz}) | "
                f"Ohne Name/Vorname={skipped_no_name}, Unverändert (Stand gleich/leer)={skipped_unchanged_uid}, "
                f"PG ohne UID={local_ohne_uid}, PG-UID fehlt auf NC={local_uids_ohne_remote}, "
                f"NC-UID fehlt in PG={remote_ohne_lokal}, Doppelte NC-UIDs={doppelte_remote_uids}"
            )
            if fehlende_uid_auf_nc_beispiele:
                zusatz = (
                    f" (+{local_uids_ohne_remote - len(fehlende_uid_auf_nc_beispiele)} weitere)"
                    if local_uids_ohne_remote > len(fehlende_uid_auf_nc_beispiele)
                    else ""
                )
                self._log(
                    f"[PG-UID fehlt NC] {', '.join(fehlende_uid_auf_nc_beispiele)}{zusatz}"
                )

        self._ui_schedule(_apply_check_and_diff)

        self._melde_fortschritt(0, total_steps, "Starte Abgleich...")

        # 1. Lokal (PostgreSQL) -> Nextcloud (Export / Update)
        for _idx_exp, rec in enumerate(export_candidates, start=1):
            rec_id = _feld_wert(rec, "ID", "id")
            nachname = _feld_text(rec, "Name", "name")
            vorname = _feld_text(rec, "Vorname", "vorname")
            name_anzeige = f"{nachname}, {vorname}".strip(", ") or f"ID {rec_id}"
            uid_val = _feld_text(rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
            local_stand = _feld_text(rec, "Stand", "stand")
            last_sync_stand = _feld_text(rec, "CardDavSyncStand", "carddav_sync_stand")
            local_etag = _feld_text(rec, "CardDavEtag", "carddav_etag")

            is_new_export = not uid_val
            if is_new_export:
                uid_val = f"sokoiur-{rec_id}-{uuid.uuid4().hex[:8]}"

            should_export = is_new_export or (bool(local_stand) and local_stand != last_sync_stand)
            if not should_export:
                stats["unchanged"] += 1
                processed += 1
                self._melde_fortschritt(processed, total_steps, name_anzeige)
                continue

            aktiv_rec = dict(rec)
            while True:
                try:
                    vcard_txt = record_to_vcard(aktiv_rec, uid_val)
                    remote_entry = remote_by_uid.get(uid_val)
                    target_etag = str(remote_entry["etag"]) if remote_entry else local_etag
                    new_etag = self._put_vcard_mit_412_recovery(client, uid_val, vcard_txt, target_etag)
                    now_stand = _feld_text(aktiv_rec, "Stand", "stand") or cx_datum_zeit()
                    upd_rec = dict(aktiv_rec)
                    _setze_sync_metadaten(
                        upd_rec,
                        uid_val=uid_val,
                        etag_val=new_etag or target_etag,
                        sync_stand_val=now_stand,
                        stand_val=now_stand,
                    )
                    self.repo.speichere_adresse(upd_rec, is_new=False)
                    local_by_uid[uid_val] = upd_rec
                    if is_new_export:
                        stats["exported"] += 1
                    else:
                        stats["updated_remote"] += 1
                    break
                except Exception as exc:
                    if (
                        self.var_datum_auto_korrigieren is not None
                        and self.var_datum_auto_korrigieren.get()
                    ):
                        datum_rec, datum_geaendert, datum_info = self._normalisiere_datumsformat_nur(aktiv_rec)
                        if datum_geaendert:
                            aktiv_rec = datum_rec
                            self._ui_schedule(
                                lambda rid=rec_id, info=datum_info: self._log(
                                    f"[Datumsformat automatisch korrigiert – Export/Update] ID={rid}: {info}"
                                )
                            )
                            continue
                    hinweis = erklaere_sync_fehler(exc)
                    korr_name = (
                        f"{_feld_text(aktiv_rec, 'Name', 'name')}, {_feld_text(aktiv_rec, 'Vorname', 'vorname')}".strip(", ")
                        or f"ID {rec_id}"
                    )
                    fehler_eintrag = {
                        "richtung": "Export/Update",
                        "id": str(rec_id),
                        "name": korr_name,
                        "uid": uid_val,
                        "fehler": str(exc),
                        "hinweis": hinweis,
                    }
                    uebernehmen, korr_rec = self._korrektur_abfragen_und_anwenden(aktiv_rec, fehler_eintrag, exc)
                    if uebernehmen:
                        aktiv_rec = korr_rec
                        self._ui_schedule(
                            lambda rid=rec_id, kn=korr_name: self._log(
                                f"[Korrektur übernommen – Export/Update] ID={rid}, Name='{kn}' -> erneuter Versuch"
                            )
                        )
                        continue

                    stats["errors"] += 1
                    fehler_liste.append(fehler_eintrag)
                    self._ui_schedule(
                        lambda fe=fehler_eintrag: self._log(
                            f"[Übersprungen – {fe['richtung']}] ID={fe['id']}, Name='{fe['name']}' -> {fe['hinweis']} ({fe['fehler']})"
                        )
                    )
                    break

            processed += 1
            self._melde_fortschritt(processed, total_steps, name_anzeige)

        # 2. Nextcloud -> Lokal (PostgreSQL, Import neuer / geänderter vCards)
        for _idx_imp, (uid_val, rem) in enumerate(import_candidates, start=1):
            rem_etag = str(rem["etag"] or "")
            parsed: dict[str, object] = dict(rem["parsed"])  # type: ignore[arg-type]
            existing_rec = local_by_uid.get(uid_val)

            auto_filtered_vorname = str(parsed.pop("_auto_filtered_vorname", "") or "").strip()
            eff_name = _feld_text(parsed, "Name", "name") or (
                _feld_text(existing_rec, "Name", "name") if existing_rec else ""
            )
            eff_vorname = _feld_text(parsed, "Vorname", "vorname")
            if not auto_filtered_vorname and _ist_vorname_namen_ohne_letztes_wort(eff_name, eff_vorname):
                auto_filtered_vorname = eff_vorname
                parsed["Vorname"] = ""
                parsed["vorname"] = ""

            imp_name = eff_name or uid_val

            if auto_filtered_vorname:
                stats["auto_filtered"] += 1
                id_info = (
                    f"ID={_feld_text(existing_rec, 'ID', 'id')}"
                    if existing_rec is not None
                    else "Neuer Import"
                )
                self._ui_schedule(
                    lambda iid_txt=id_info, nm=eff_name, vf=auto_filtered_vorname, u=uid_val: self._log(
                        f"[Auto-Filter Vorname] {iid_txt}, Name='{nm}', abgeschnittenen Vorname '{vf}' verworfen (UID={u})."
                    )
                )

            is_new_import = existing_rec is None
            if not is_new_import:
                local_etag = _feld_text(existing_rec, "CardDavEtag", "carddav_etag")
                if not (rem_etag and rem_etag != local_etag):
                    processed += 1
                    self._melde_fortschritt(processed, total_steps, imp_name)
                    continue

            if is_new_import:
                now_stand = cx_datum_zeit()
                naechste_id = self.siu.naechste_id_holen_und_erhoehen(fallback_start=5)
                aktiv_rec = {
                    "ID": naechste_id,
                    "id": naechste_id,
                }
                _setze_sync_metadaten(
                    aktiv_rec,
                    uid_val=uid_val,
                    etag_val=rem_etag,
                    sync_stand_val=now_stand,
                    stand_val=now_stand,
                )
                for k, v in parsed.items():
                    if str(k).lower() != "id" and k not in aktiv_rec:
                        aktiv_rec[k] = v
            else:
                now_stand = cx_datum_zeit()
                aktiv_rec = dict(existing_rec)
                _setze_sync_metadaten(
                    aktiv_rec,
                    uid_val=uid_val,
                    etag_val=rem_etag,
                    sync_stand_val=now_stand,
                    stand_val=now_stand,
                )
                for k, v in parsed.items():
                    if str(k).lower() != "id":
                        aktiv_rec[k] = v

            while True:
                try:
                    saved_rec = self.repo.speichere_adresse(aktiv_rec, is_new=is_new_import)
                    merged_rec = dict(aktiv_rec)
                    if isinstance(saved_rec, dict):
                        merged_rec.update(saved_rec)
                    local_by_uid[uid_val] = merged_rec
                    if is_new_import:
                        stats["imported"] += 1
                    else:
                        stats["updated_local"] += 1
                    break
                except Exception as exc:
                    if (
                        self.var_datum_auto_korrigieren is not None
                        and self.var_datum_auto_korrigieren.get()
                    ):
                        datum_rec, datum_geaendert, datum_info = self._normalisiere_datumsformat_nur(aktiv_rec)
                        if datum_geaendert:
                            aktiv_rec = datum_rec
                            ex_id_log = _feld_wert(aktiv_rec, "ID", "id") or "neu"
                            self._ui_schedule(
                                lambda eid=ex_id_log, info=datum_info: self._log(
                                    f"[Datumsformat automatisch korrigiert – Import/Update] ID={eid}: {info}"
                                )
                            )
                            continue
                    hinweis = erklaere_sync_fehler(exc)
                    ex_id = _feld_wert(aktiv_rec, "ID", "id") or "neu"
                    akt_name = (
                        f"{_feld_text(aktiv_rec, 'Name', 'name')}, {_feld_text(aktiv_rec, 'Vorname', 'vorname')}".strip(", ")
                        or uid_val
                    )
                    fehler_eintrag = {
                        "richtung": "Import/Update",
                        "id": str(ex_id),
                        "name": akt_name,
                        "uid": uid_val,
                        "fehler": str(exc),
                        "hinweis": hinweis,
                    }
                    uebernehmen, korr_rec = self._korrektur_abfragen_und_anwenden(aktiv_rec, fehler_eintrag, exc)
                    if uebernehmen:
                        aktiv_rec = korr_rec
                        self._ui_schedule(
                            lambda eid=ex_id, an=akt_name: self._log(
                                f"[Korrektur übernommen – Import/Update] ID={eid}, Name='{an}' -> erneuter Versuch"
                            )
                        )
                        continue

                    stats["errors"] += 1
                    fehler_liste.append(fehler_eintrag)
                    self._ui_schedule(
                        lambda fe=fehler_eintrag: self._log(
                            f"[Übersprungen – {fe['richtung']}] ID={fe['id']}, Name='{fe['name']}' -> {fe['hinweis']} ({fe['fehler']})"
                        )
                    )
                    break

            processed += 1
            self._melde_fortschritt(processed, total_steps, imp_name)

        # 3. In CardDAV gelöschte Kontakte auch aus PostgreSQL löschen (nur bei BIDIREKTIONAL)
        if richtung == "BIDIREKTIONAL" and remote_deleted_candidates:
            if cli_mode:
                # Bei Kommandozeilenaufruf (--nogui / Dienst / CLI-Sync) grundsätzlich:
                # Aktenbezug vor PG-Löschung aktiv, interaktive Alternativprüfung deaktiv
                pruefe_aktenbezug = True
            else:
                pruefe_aktenbezug = bool(self._aktenbezug_vor_loeschen_aktiv)
            akten_repo = AktenRepository(self.siu, self.db_cfg) if pruefe_aktenbezug else None
            alt_pruefung_abgebrochen = False
            for rec in remote_deleted_candidates:
                rec_id_raw = _feld_text(rec, "ID", "id")
                uid_val = _feld_text(rec, "CardDavUid", "carddav_uid", "SyncUuid", "sync_uuid")
                anzeige = self._kontakt_anzeige_name(rec)
                try:
                    addr_id_int = int(rec_id_raw) if rec_id_raw.isdigit() else 0
                except ValueError:
                    addr_id_int = 0

                if pruefe_aktenbezug and addr_id_int > 0:
                    try:
                        akten_treffer = ermittle_akten_fuer_adresse(
                            addr_id_int,
                            akten_repo=akten_repo,
                            pg_erlaubt=True,
                        )
                    except Exception as check_exc:
                        stats["errors"] += 1
                        fehler_eintrag = {
                            "richtung": "Löschprüfung (Aktenbezug)",
                            "id": rec_id_raw,
                            "name": anzeige,
                            "uid": uid_val,
                            "fehler": str(check_exc),
                            "hinweis": "Aktenbezug konnte nicht geprüft werden – aus Sicherheitsgründen nicht gelöscht.",
                        }
                        fehler_liste.append(fehler_eintrag)
                        self._ui_schedule(
                            lambda fe=fehler_eintrag: self._log(
                                f"[Nicht gelöscht – Prüffehler] ID={fe['id']}, Name='{fe['name']}' -> {fe['hinweis']} ({fe['fehler']})"
                            )
                        )
                        processed += 1
                        self._melde_fortschritt(processed, total_steps, f"Übersprungen (Prüffehler): {anzeige}")
                        continue

                    if akten_treffer:
                        az_liste = ", ".join(str(a.get("az") or "") for a in akten_treffer[:5] if a.get("az"))
                        if len(akten_treffer) > 5:
                            az_liste += f" (+{len(akten_treffer) - 5} weitere)"
                        stats["skipped_aktenbezug"] += 1

                        if cli_mode or alt_pruefung_abgebrochen:
                            pruefe_alt = False
                        else:
                            pruefe_alt = bool(self._aktenbezug_alternativ_aktiv)
                        alt_kandidat, alt_grund = (
                            self._finde_alternative_adresse_nach_bereinigung(rec, local_rows)
                            if pruefe_alt
                            else (None, "")
                        )
                        ersetzt = False
                        if alt_kandidat is not None and (not cli_mode) and (not self.no_gui) and self.root is not None:
                            alt_id_new = _feld_text(alt_kandidat, "ID", "id")
                            entscheidung_alt = self._frage_ersetzung_durch_alternative_im_ui(
                                rec, alt_kandidat, az_liste, alt_grund
                            )
                            if entscheidung_alt == "cancel":
                                alt_pruefung_abgebrochen = True
                                self._ui_schedule(
                                    lambda: self._log(
                                        "[Hinweis] Prüfung auf alternative Adressen bei Aktenbezug für den restlichen Lauf abgebrochen."
                                    )
                                )
                            elif entscheidung_alt == "replace":
                                try:
                                    self._ersetze_adresse_durch_alternative_pg(rec_id_raw, alt_id_new)
                                    local_by_uid.pop(uid_val, None)
                                    stats["replaced_by_alt"] += 1
                                    stats["deleted_local"] += 1
                                    ersetzt = True
                                    self._ui_schedule(
                                        lambda rid=rec_id_raw, nid=alt_id_new, nm=anzeige: self._log(
                                            f"[Ersetzt durch Alternative] ID={nid} übernimmt ID={rid} ('{nm}'), alte Adresse aus PG gelöscht."
                                        )
                                    )
                                except Exception as rep_exc:
                                    stats["errors"] += 1
                                    fehler_liste.append({
                                        "richtung": "Ersetzung (Aktenbezug)",
                                        "id": rec_id_raw,
                                        "name": anzeige,
                                        "uid": uid_val,
                                        "fehler": str(rep_exc),
                                        "hinweis": "Ersetzung durch alternative Adresse fehlgeschlagen.",
                                    })
                                    self._ui_schedule(
                                        lambda rid=rec_id_raw, err=rep_exc: self._log(
                                            f"[Ersetzungsfehler] ID={rid}: {err}"
                                        )
                                    )

                        if not ersetzt:
                            fehler_eintrag = {
                                "richtung": "Löschschutz (Aktenbezug)",
                                "id": rec_id_raw,
                                "name": anzeige,
                                "uid": uid_val,
                                "fehler": f"Aktenbezug vorhanden: {az_liste}",
                                "hinweis": "Auf CardDAV gelöscht, aber wegen Aktenbezug in PostgreSQL behalten.",
                            }
                            fehler_liste.append(fehler_eintrag)
                            alt_hinweis = (
                                " (keine alternative Adresse gefunden)"
                                if (pruefe_alt and alt_kandidat is None)
                                else ""
                            )
                            self._ui_schedule(
                                lambda rid=rec_id_raw, nm=anzeige, azs=az_liste, ah=alt_hinweis: self._log(
                                    f"[Löschschutz – Aktenbezug] ID={rid}, Name='{nm}' nicht gelöscht (Akten: {azs}){ah}."
                                )
                            )
                        processed += 1
                        self._melde_fortschritt(processed, total_steps, f"Geschützt (Aktenbezug): {anzeige}")
                        continue

                try:
                    self._loesche_adresse_repo_oder_pg(rec_id_raw)
                    local_by_uid.pop(uid_val, None)
                    stats["deleted_local"] += 1
                    self._ui_schedule(
                        lambda rid=rec_id_raw, nm=anzeige, u=uid_val: self._log(
                            f"[Gelöscht aus PG] ID={rid}, Name='{nm}' (UID={u}) wurde auf CardDAV gelöscht."
                        )
                    )
                except Exception as del_exc:
                    stats["errors"] += 1
                    fehler_eintrag = {
                        "richtung": "Löschen (PG)",
                        "id": rec_id_raw,
                        "name": anzeige,
                        "uid": uid_val,
                        "fehler": str(del_exc),
                        "hinweis": erklaere_sync_fehler(del_exc),
                    }
                    fehler_liste.append(fehler_eintrag)
                    self._ui_schedule(
                        lambda fe=fehler_eintrag: self._log(
                            f"[Löschfehler – PG] ID={fe['id']}, Name='{fe['name']}' -> {fe['hinweis']} ({fe['fehler']})"
                        )
                    )

                processed += 1
                self._melde_fortschritt(processed, total_steps, f"Gelöscht aus PG: {anzeige}")

        final_db_count = max(0, len(local_rows) + stats["imported"] - stats["deleted_local"])
        final_nc_count = len(remote_by_uid) + stats["exported"]
        final_diff_text = (
            f"Differenzgründe (PG={final_db_count} / NC-UIDs={final_nc_count}, vCards={vcards_roh_anz + stats['exported']}): "
            f"Ohne Name/Vorname={skipped_no_name} | PG ohne UID={max(0, local_ohne_uid - stats['exported'])} | "
            f"PG-UID fehlt NC={local_uids_ohne_remote} | Verwaiste NC-UIDs (nicht in PG)={max(0, remote_ohne_lokal - stats['imported'])} | "
            f"Doppelte NC-UIDs={doppelte_remote_uids}"
        )

        def _update_final_counts() -> None:
            self._aktualisiere_bestandsanzeige(final_db_count, final_nc_count)
            self.differenz_info_text = final_diff_text
            if not self.no_gui and hasattr(self, "differenz_var"):
                self.differenz_var.set(final_diff_text)

        self._ui_schedule(_update_final_counts)

        return stats, fehler_liste

    def _zeige_fehlerreport_dialog(self, summary: str, fehler_liste: list[dict[str, str]]) -> None:
        if self.root is None:
            return
        dlg = tk.Toplevel(self.root)
        dlg.title(f"Synchronisation mit {len(fehler_liste)} übersprungenen Einträgen")
        dlg.transient(self.root)
        dlg.grab_set()
        self._zentriere_dialog_auf_hauptfenster(dlg, 760, 460)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frm, text=summary, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(0, 6))
        ttk.Label(
            frm,
            text="Folgende Adressen konnten nicht synchronisiert werden und wurden übersprungen:",
        ).pack(anchor="w", pady=(0, 6))

        txt = tk.Text(frm, wrap="word", font=("Consolas", 9))
        scr = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=txt.yview)
        txt.configure(yscrollcommand=scr.set)
        txt.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scr.pack(side=tk.RIGHT, fill=tk.Y)

        for idx, fe in enumerate(fehler_liste, start=1):
            txt.insert(
                tk.END,
                f"{idx}. [{fe['richtung']}] ID={fe['id']} | {fe['name']} (UID: {fe['uid']})\n"
                f"   Hinweis: {fe['hinweis']}\n"
                f"   Detail:  {fe['fehler']}\n\n",
            )
        txt.configure(state="disabled")

        btn_frm = ttk.Frame(dlg, padding=(12, 6, 12, 12))
        btn_frm.pack(fill=tk.X)
        ttk.Button(btn_frm, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self.root.wait_window(dlg)

    def _sync_fertig(self, stats: dict[str, int], fehler_liste: list[dict[str, str]], silent: bool) -> None:
        self._sync_laeuft = False
        self._aktualisiere_aktions_buttons_status()
        if hasattr(self, "sync_progressbar"):
            status_suffix = f"Fertig ({len(fehler_liste)} übersprungen)" if fehler_liste else "Fertig"
            self._melde_fortschritt(
                int(self.sync_progressbar["value"]),
                int(self.sync_progressbar["maximum"]),
                status_suffix,
            )
        summary = (
            f"Synchronisation abgeschlossen: "
            f"{stats['exported']} neu exportiert, "
            f"{stats['updated_remote']} in Nextcloud aktualisiert, "
            f"{stats['imported']} neu importiert, "
            f"{stats['updated_local']} lokal aktualisiert, "
                f"{stats['deleted_local']} lokal gelöscht, "
                f"{stats['skipped_aktenbezug']} geschützt (Aktenbezug), "
                f"{stats['replaced_by_alt']} durch Alternative ersetzt, "
            f"{stats['auto_filtered']} Vorname auto-gefiltert, "
            f"{stats['unchanged']} unverändert, "
            f"{stats['errors']} übersprungen (Fehler). "
            f"[{self.bestand_info_text}]"
        )
        self._log(summary)
        if fehler_liste:
            self._log("=== Übersicht der übersprungenen Adressen ===")
            for idx, fe in enumerate(fehler_liste, start=1):
                self._log(f"  {idx}. ID={fe['id']} | {fe['name']} -> {fe['hinweis']}")

        if silent:
            self._beenden_mit_geometrie()
        elif fehler_liste:
            self._zeige_fehlerreport_dialog(summary, fehler_liste)

    def _sync_fehler(self, exc: Exception, silent: bool) -> None:
        self._sync_laeuft = False
        self._aktualisiere_aktions_buttons_status()
        err_msg = f"{type(exc).__name__}: {exc}"
        if hasattr(self, "sync_progress_var"):
            self.sync_progress_var.set(f"Fehler – {err_msg}")
        self._log(f"[Fehler] {err_msg}")
        if silent:
            self._beenden_mit_geometrie()
        else:
            messagebox.showerror("Synchronisationsfehler", f"Fehler bei der CardDAV-Synchronisation:\n\n{err_msg}", parent=self.root)

    # -----------------------------------------------------------------------
    # UI-Aufbau (4-Farben-Online/Offline-Ampel unten + geschützte Button-Leiste)
    # -----------------------------------------------------------------------

    def _log(self, text: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        if self.no_gui or not hasattr(self, "log_text"):
            print(f"[{ts}] {text}")
            return
        self.log_text.configure(state="normal")
        self.log_text.insert(tk.END, f"[{ts}] {text}\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state="disabled")

    def _aktualisiere_status_anzeige(self) -> None:
        if not hasattr(self, "status_var"):
            return
        pw_mode = "Programmpasswort + Credential Manager" if self.programmpasswort_aktiv else "Windows Credential Manager"
        ks_mode = "GUI-Passwort: AN" if self.konfig_pw_aktiv else "GUI-Passwort: AUS"
        self.status_var.set(f"Schutz: {pw_mode} | {ks_mode} | Ziel: {self.nc_benutzer or '(kein Benutzer)'}")

    def _aktualisiere_konfig_anzeige_async(self) -> None:
        self._aktualisiere_status_anzeige()
        if hasattr(self, "var_info_nc_url"):
            self.var_info_nc_url.set(self.nextcloud_url or "(nicht konfiguriert – bitte in si_konfig eintragen)")
        if hasattr(self, "var_info_benutzer"):
            self.var_info_benutzer.set(self.nc_benutzer or "(nicht konfiguriert)")
        if hasattr(self, "var_info_carddav"):
            self.var_info_carddav.set(self.carddav_url or "(Standard: contacts)")
        if hasattr(self, "var_info_richtung"):
            auto_txt = "Ja" if self.auto_sync_beim_start else "Nein"
            self.var_info_richtung.set(f"{self.sync_richtung} | Auto-Sync beim Start: {auto_txt}")
        if hasattr(self, "var_info_pw_status"):
            self.var_info_pw_status.set("Wird geprüft...")

        has_enc = bool(self.encrypted_app_pw_token)
        target_name = self._cred_target()

        def _check():
            in_cred = bool(WinCredentialStore.read_secret(target_name, timeout_sek=1.5))
            if has_enc and in_cred:
                status_txt = "Hinterlegt (Credential Manager + verschlüsselt)"
            elif in_cred:
                status_txt = "Hinterlegt (Windows Credential Manager)"
            elif has_enc:
                status_txt = "Hinterlegt (verschlüsselt mit Sync-Passwort)"
            else:
                status_txt = "Fehlt – bitte in si_konfig hinterlegen!"

            if self.root is not None and self.root.winfo_exists():
                self.root.after(0, lambda t=status_txt: self.var_info_pw_status.set(t))

        threading.Thread(target=_check, daemon=True).start()

    def _apply_initial_geometry(self) -> None:
        if self.root is None:
            return
        w = max(460, self.fenster_b)
        h = max(360, self.fenster_h)
        if self.fenster_x is not None and self.fenster_y is not None:
            self.root.geometry(f"{w}x{h}+{self.fenster_x}+{self.fenster_y}")
        else:
            self.root.update_idletasks()
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            cx = max(0, (sw - w) // 2)
            cy = max(0, (sh - h) // 2)
            self.root.geometry(f"{w}x{h}+{cx}+{cy}")

    @staticmethod
    def _set_tooltip(widget: tk.Misc, text: str) -> None:
        """Zeigt einen einfachen Hovertext (Tooltip) am Widget an."""
        tip: dict[str, tk.Toplevel | None] = {"win": None}

        def _show(_e=None) -> None:
            if tip["win"] is not None or not widget.winfo_exists():
                return
            win = tk.Toplevel(widget)
            win.wm_overrideredirect(True)
            x = widget.winfo_rootx() + 12
            y = widget.winfo_rooty() + widget.winfo_height() + 6
            win.wm_geometry(f"+{x}+{y}")
            lbl = tk.Label(
                win,
                text=text,
                justify=tk.LEFT,
                wraplength=360,
                background="#fef9c3",
                foreground="#1e293b",
                relief=tk.SOLID,
                borderwidth=1,
                padx=8,
                pady=5,
                font=("Segoe UI", 9),
            )
            lbl.pack()
            tip["win"] = win

        def _hide(_e=None) -> None:
            win = tip["win"]
            tip["win"] = None
            if win is not None and win.winfo_exists():
                win.destroy()

        widget.bind("<Enter>", _show, add="+")
        widget.bind("<Leave>", _hide, add="+")
        widget.bind("<ButtonPress>", _hide, add="+")

    def fenster_aufbauen(self) -> None:
        if self.root is None:
            return
        self.root.title(f"SokoIur NcSiSync V{self.version}")
        self._apply_initial_geometry()

        entry_font = tkfont.Font(family=self.font_family, size=self.font_size)
        label_font = tkfont.Font(family=self.font_family, size=self.font_size)

        icon_candidates = [
            self._finde_ncsisync_icon(),
            self.siu.pfad_lokal / "Icons" / "ncsisync.ico",
        ]
        if platform.system() == "Windows":
            for ic in icon_candidates:
                if ic is not None and ic.exists():
                    try:
                        self.root.iconbitmap(default=str(ic))
                        break
                    except tk.TclError:
                        pass

        # Ganz unten: Online-/Offline-Statusleiste mit 4-Farben-Ampel wie in aktes und FibuEA
        self.root.minsize(820, 480)
        status_bar = tk.Frame(self.root, bg="#e2e8f0", padx=10, pady=4)
        status_bar.pack(fill=tk.X, side=tk.BOTTOM)
        self.lbl_ampel_symbol = tk.Label(
            status_bar,
            text="●",
            bg="#e2e8f0",
            fg=str(self.systemstatus.get("ampel_farbe") or "#dc2626"),
            font=("Segoe UI", 12, "bold"),
        )
        self.lbl_ampel_symbol.pack(side=tk.LEFT, padx=(0, 6))
        self.footer_status_var = tk.StringVar(value=str(self.systemstatus.get("ampel_text") or "Prüfe Systemstatus..."))
        tk.Label(
            status_bar,
            textvariable=self.footer_status_var,
            anchor="w",
            bg="#e2e8f0",
            fg="#1e293b",
            font=(self.font_family, max(8, self.font_size)),
        ).pack(side=tk.LEFT)

        # Geschützter unterer Bereich: klar gegliedert in Checkbox-Optionen & Aktions-Buttons
        btn_bar = ttk.Frame(self.root, padding=(10, 6))
        btn_bar.pack(fill=tk.X, side=tk.BOTTOM)
        ttk.Separator(btn_bar, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 6))

        # Zeile 1: Korrektur-Checkboxen sauber gebündelt (persistiert unter [ncsisync] in lokal.siu)
        opt_row = ttk.Frame(btn_bar)
        opt_row.pack(fill=tk.X, pady=(0, 4))

        ttk.Label(
            opt_row,
            text="Korrekturoptionen:",
            font=("Segoe UI", 9, "bold"),
            foreground="#334155",
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.var_interaktiv_korrigieren = tk.BooleanVar(value=self.interaktiv_korrigieren_pref)
        chk_interaktiv = ttk.Checkbutton(
            opt_row,
            text="Fehler interaktiv korrigieren",
            variable=self.var_interaktiv_korrigieren,
            command=self._speichere_ncsisync_optionen,
        )
        chk_interaktiv.pack(side=tk.LEFT, padx=(0, 14))
        self._set_tooltip(
            chk_interaktiv,
            "Pausiert bei Synchronisationsfehlern (z. B. ungültige Felder oder Sonderzeichen) und zeigt einen "
            "Dialog mit Korrekturvorschlag an, damit der Datensatz sofort bereinigt und erneut übertragen werden kann.",
        )

        self.var_datum_auto_korrigieren = tk.BooleanVar(value=self.datum_auto_korrigieren_pref)
        chk_datum = ttk.Checkbutton(
            opt_row,
            text="Datumsfehler automatisch korrigieren",
            variable=self.var_datum_auto_korrigieren,
            command=self._speichere_ncsisync_optionen,
        )
        chk_datum.pack(side=tk.LEFT, padx=(0, 14))
        self._set_tooltip(
            chk_datum,
            "Normalisiert fehlerhafte Geburtsdatums-Formate (z. B. 19800512 oder 12.5.80) während des Syncs "
            "automatisch auf TT.MM.JJJJ bzw. leert unlesbare Werte, damit der CardDAV-Server die vCard akzeptiert.",
        )

        self.var_aktenbezug_pruefen = tk.BooleanVar(value=self.aktenbezug_pruefen_pref)
        chk_aktenbezug = ttk.Checkbutton(
            opt_row,
            text="Aktenbezug vor PG-Löschung prüfen",
            variable=self.var_aktenbezug_pruefen,
            command=self._speichere_ncsisync_optionen,
        )
        chk_aktenbezug.pack(side=tk.LEFT)
        self._set_tooltip(
            chk_aktenbezug,
            "Gilt im bidirektionalen Modus für Kontakte, die bereits synchronisiert waren und auf CardDAV gelöscht wurden: "
            "Vor dem Löschen aus PostgreSQL wird live in public.akten geprüft, ob die Adresse als Mandant, Gegner, "
            "Gericht oder sonstiger Beteiligter verknüpft ist. Bei Aktenbezug wird die Löschung blockiert und protokolliert.",
        )

        self.var_aktenbezug_alternativ_pruefen = tk.BooleanVar(value=self.aktenbezug_alternativ_pruefen_pref)
        chk_akten_alt = ttk.Checkbutton(
            opt_row,
            text="Aktenbezug prüfen",
            variable=self.var_aktenbezug_alternativ_pruefen,
            command=self._speichere_ncsisync_optionen,
        )
        chk_akten_alt.pack(side=tk.LEFT, padx=(14, 0))
        self._set_tooltip(
            chk_akten_alt,
            "Wenn eine Adresse wegen Aktenbezug nicht aus PostgreSQL gelöscht wird, wird nach einer alternativen "
            "Adresse (z. B. nach Bereinigung mit neuer ID) gesucht. Beide Adressen werden angezeigt und abgefragt, "
            "ob die alte Adresse durch die alternative ersetzt (ID übernehmen & alte löschen) werden soll.",
        )

        # Zeile 2: Funktionsgruppen (Sync & Abgleich links, Konfig & Info Mitte, Schließen rechts)
        actions_row = ttk.Frame(btn_bar)
        actions_row.pack(fill=tk.X)
        actions_row.columnconfigure(0, weight=1)

        groups_wrap = ttk.Frame(actions_row)
        groups_wrap.grid(row=0, column=0, sticky="ew")

        sync_grp = ttk.LabelFrame(groups_wrap, text="Synchronisation, Vergleich & Bereinigung", padding=(6, 3))
        sync_grp.pack(side=tk.LEFT, padx=(0, 8), pady=(0, 2))

        sync_r1 = ttk.Frame(sync_grp)
        sync_r1.pack(fill=tk.X, pady=(0, 3))
        sync_r2 = ttk.Frame(sync_grp)
        sync_r2.pack(fill=tk.X)

        self.btn_sync = tk.Button(
            sync_r1,
            text="Jetzt synchronisieren",
            bg="#2e9e44",
            fg="white",
            activebackground="#237d34",
            activeforeground="white",
            relief=tk.RAISED,
            padx=10,
            pady=2,
            command=lambda: self.sync_starten(silent=False),
        )
        self.btn_sync.pack(side=tk.LEFT, padx=(0, 4))

        self.btn_test = ttk.Button(sync_r1, text="Verbindung testen", command=self.verbindung_testen)
        self.btn_test.pack(side=tk.LEFT, padx=3)

        self.btn_dienst = ttk.Button(sync_r1, text="Sync-Dienst…", command=self.sync_dienst_dialog)
        self.btn_dienst.pack(side=tk.LEFT, padx=(3, 0))

        self.btn_vergleich_sync = ttk.Button(
            sync_r2,
            text="Card-DAV abgleichen",
            command=self.vergleichsadressbuch_abgleichen_dialog,
        )
        self.btn_vergleich_sync.pack(side=tk.LEFT, padx=(0, 3))

        self.btn_nv_uebernehmen = ttk.Button(
            sync_r2,
            text="NV übernehmen & löschen",
            command=self.nv_uebernehmen_und_loeschen_dialog,
        )
        self.btn_nv_uebernehmen.pack(side=tk.LEFT, padx=3)

        self.btn_schnellabgleich = ttk.Button(
            sync_r2,
            text="Schnellabgleich",
            command=self.schnellabgleich_vergleichsadressbuch_dialog,
        )
        self.btn_schnellabgleich.pack(side=tk.LEFT, padx=3)

        self.btn_diff_beheben = ttk.Button(
            sync_r2,
            text="Differenz beheben",
            command=self.bestandsdifferenz_beheben,
        )
        self.btn_diff_beheben.pack(side=tk.LEFT, padx=3)

        self.btn_verwaiste_nc = ttk.Button(
            sync_r2,
            text="Verwaiste NC-UIDs…",
            command=self.verwaiste_nc_eintraege_dialog,
        )
        self.btn_verwaiste_nc.pack(side=tk.LEFT, padx=(3, 0))

        self.btn_komische_adressen = ttk.Button(
            sync_r2,
            text="Komische Adressen",
            command=self.komische_adressen_dialog,
        )
        self.btn_komische_adressen.pack(side=tk.LEFT, padx=(3, 0))

        self.btn_doppelte = ttk.Button(
            sync_r2,
            text="Doppelte",
            command=self.doppelte_adressen_dialog,
        )
        self.btn_doppelte.pack(side=tk.LEFT, padx=(3, 0))

        self._set_tooltip(
            self.btn_sync,
            "Startet den CardDAV-Abgleich zwischen PostgreSQL und Nextcloud entsprechend dem konfigurierten Sync-Modus.",
        )
        self._set_tooltip(
            self.btn_test,
            "Prüft PostgreSQL- und Nextcloud-CardDAV-Verbindung, Zugangsdaten und den aktuellen Adressbestand.",
        )
        self._set_tooltip(
            self.btn_dienst,
            "Richtet den automatischen Intervall-Syncdienst ein, ändert ihn oder deinstalliert ihn (Steuerung über netz.siu).",
        )
        self._set_tooltip(
            self.btn_vergleich_sync,
            "Öffnet den Feldvergleich gegen ein Vergleichsadressbuch (Übernehmen, Neu anlegen, Löschen, Überspringen).",
        )
        self._set_tooltip(
            self.btn_nv_uebernehmen,
            "Übernimmt im Zieladressbuch nicht vorhandene Adressen und löscht sie im Ausgangsadressbuch.",
        )
        self._set_tooltip(
            self.btn_schnellabgleich,
            "Übernimmt nur leere Felder eindeutig passender SI-Adressen aus dem Vergleichsadressbuch und löscht diese dort.",
        )
        self._set_tooltip(
            self.btn_diff_beheben,
            "Exportiert PostgreSQL-Adressen nach Nextcloud, die dort noch fehlen oder keine CardDAV-UID besitzen.",
        )
        self._set_tooltip(
            self.btn_verwaiste_nc,
            "Zeigt CardDAV-Einträge ohne Gegenstück in PostgreSQL zum gezielten Löschen auf Nextcloud.",
        )
        self._set_tooltip(
            self.btn_komische_adressen,
            "Durchsucht das Kanzleiadressbuch nach auffälligen Adressen und bietet sie nacheinander zum Bearbeiten, Löschen oder Überspringen an.",
        )
        self._set_tooltip(
            self.btn_doppelte,
            "Sucht im Kanzleiadressbuch nach doppelten Adressen (Name+Vorname, E-Mail, Telefon) und ermöglicht Bearbeiten, Überspringen und Löschen.",
        )

        cfg_grp = ttk.LabelFrame(groups_wrap, text="Konfiguration & Hilfe", padding=(6, 3))
        cfg_grp.pack(side=tk.LEFT, padx=(0, 8), pady=(0, 2))

        btn_konfig = ttk.Button(cfg_grp, text="Konfig.", command=self.si_konfig_oeffnen)
        btn_konfig.pack(side=tk.LEFT, padx=(0, 4))
        self._set_tooltip(
            btn_konfig,
            "Öffnet das zentrale Konfigurationsprogramm 'si_konfig' zum Bearbeiten von Nextcloud-URL, "
            "Benutzer, App-Passwort, Sync-Richtung und PostgreSQL-Einstellungen.",
        )

        btn_reload_cfg = ttk.Button(cfg_grp, text="Konfig. neu laden", command=self.konfiguration_neu_laden)
        btn_reload_cfg.pack(side=tk.LEFT, padx=3)
        self._set_tooltip(
            btn_reload_cfg,
            "Liest alle Einstellungen aus lokal.siu, netz.siu und NcAdressSync.siu neu ein "
            "und aktualisiert Systemstatus sowie Anzeige, ohne NcSiSync neu zu starten.",
        )

        btn_changelog = ttk.Button(cfg_grp, text="≡", width=3, command=self.changelog_oeffnen)
        btn_changelog.pack(side=tk.LEFT, padx=3)
        self._set_tooltip(
            btn_changelog,
            "Öffnet das Änderungsprotokoll (changelog.html) von SokoIur NcSiSync im Standardbrowser.",
        )

        btn_hilfe = ttk.Button(cfg_grp, text="?", width=3, command=self.hilfe_oeffnen)
        btn_hilfe.pack(side=tk.LEFT, padx=(3, 0))
        self._set_tooltip(
            btn_hilfe,
            "Öffnet die HTML-Hilfe zu NcSiSync (Kapitel 10, Taste F1) im Standardbrowser.",
        )

        btn_right = ttk.Frame(actions_row)
        btn_right.grid(row=0, column=1, sticky="se", pady=(4, 0))
        btn_close = ttk.Button(btn_right, text="Schließen", command=self._beenden_mit_geometrie)
        btn_close.pack(side=tk.RIGHT)
        self._set_tooltip(
            btn_close,
            "Speichert Fensterposition, Fenstergröße und die gewählten Korrekturoptionen in lokal.siu "
            "und beendet SokoIur NcSiSync.",
        )

        # Scrollbarer Hauptbereich für den gesamten Inhalt bei zu kleinem Fenster
        scroll_host = ttk.Frame(self.root)
        scroll_host.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(scroll_host, highlightthickness=0)
        v_scroll = ttk.Scrollbar(scroll_host, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=v_scroll.set)

        v_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        content_frm = ttk.Frame(canvas)
        content_win_id = canvas.create_window((0, 0), window=content_frm, anchor="nw")

        def _on_content_configure(_event=None) -> None:
            if canvas.winfo_exists():
                canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_canvas_configure(event) -> None:
            if canvas.winfo_exists() and event.width > 0:
                canvas.itemconfigure(content_win_id, width=event.width)

        def _on_mousewheel(event) -> None:
            if canvas.winfo_exists() and getattr(event, "delta", 0):
                canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        content_frm.bind("<Configure>", _on_content_configure)
        canvas.bind("<Configure>", _on_canvas_configure)
        canvas.bind_all("<MouseWheel>", _on_mousewheel)

        # Kopfzeile
        top_bar = ttk.Frame(content_frm, padding=(10, 6, 10, 4))
        top_bar.pack(fill=tk.X)
        self.status_var = tk.StringVar()
        ttk.Label(top_bar, textvariable=self.status_var, font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT)
        ttk.Label(top_bar, text=f"Netz: {self.siu.pfad_netz} | PostgreSQL (ohne .mdb)").pack(side=tk.RIGHT)

        # Hinweis- und Statuskasten (Konfiguration erfolgt ausschließlich in si_konfig)
        cfg_frame = ttk.LabelFrame(
            content_frm,
            text="Aktive Nextcloud-Konfiguration (Verwaltung zentral über si_konfig)",
            padding=10,
        )
        cfg_frame.pack(fill=tk.X, padx=10, pady=(4, 6))
        cfg_frame.columnconfigure(1, weight=1)

        hinweis_lbl = ttk.Label(
            cfg_frame,
            text="Hinweis: Alle Verbindungsdaten, Zugangsdaten und Sync-Optionen werden ausschließlich in 'si_konfig' "
                 "(Reiter 'Nextcloud, Schutz & Module') eingerichtet und geändert. NcSiSync arbeitet ausschließlich mit PostgreSQL im vollen Online-Modus.",
            foreground="#1e3a8a",
            wraplength=880,
        )
        hinweis_lbl.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))

        self.var_info_nc_url = tk.StringVar()
        self.var_info_benutzer = tk.StringVar()
        self.var_info_carddav = tk.StringVar()
        self.var_info_pw_status = tk.StringVar()
        self.var_info_richtung = tk.StringVar()

        info_rows = [
            ("Nextcloud-URL:", self.var_info_nc_url),
            ("Benutzer:", self.var_info_benutzer),
            ("CardDAV-URL / Slug:", self.var_info_carddav),
            ("Nextcloud App-Passwort:", self.var_info_pw_status),
            ("Sync-Modus:", self.var_info_richtung),
        ]
        for idx, (lbl_txt, var) in enumerate(info_rows, start=1):
            ttk.Label(cfg_frame, text=lbl_txt, font=label_font).grid(row=idx, column=0, sticky="e", padx=(0, 8), pady=2)
            ent = ttk.Entry(cfg_frame, textvariable=var, font=entry_font, state="readonly")
            ent.grid(row=idx, column=1, columnspan=2, sticky="ew", pady=2)

        # Kommandozeilen-Aufruf (ohne GUI) inkl. Pfad anzeigen
        cli_row = ttk.Frame(cfg_frame)
        cli_row.grid(row=len(info_rows) + 1, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        cli_row.columnconfigure(1, weight=1)
        ttk.Label(cli_row, text="CLI ohne GUI:", font=label_font).grid(row=0, column=0, sticky="e", padx=(0, 6))
        self.var_cli_cmd = tk.StringVar(value=self.get_cli_sync_command())
        cli_ent = ttk.Entry(cli_row, textvariable=self.var_cli_cmd, state="readonly", font=("Consolas", 9))
        cli_ent.grid(row=0, column=1, sticky="ew")
        btn_cli_copy = ttk.Button(cli_row, text="Kopieren", command=self.kopiere_cli_befehl_in_zwischenablage)
        btn_cli_copy.grid(row=0, column=2, padx=(6, 0))
        self._set_tooltip(
            btn_cli_copy,
            "Kopiert den vollständigen Kommandozeilen-Aufruf für die automatische Synchronisation ohne GUI "
            "(z. B. für Windows-Aufgabenplanung) in die Zwischenablage.",
        )

        self._aktualisiere_status_anzeige()

        # Fortschrittsanzeige für Synchronisation
        prog_frame = ttk.Frame(content_frm, padding=(10, 2, 10, 2))
        prog_frame.pack(fill=tk.X)
        self.sync_progress_var = tk.StringVar(value=self.sync_progress_text)
        ttk.Label(prog_frame, textvariable=self.sync_progress_var, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.sync_progressbar = ttk.Progressbar(prog_frame, mode="determinate", maximum=100, value=0)
        self.sync_progressbar.pack(fill=tk.X, pady=(2, 2))

        # Bestandsanzeige & Differenzanalyse PostgreSQL vs. CardDAV
        bestand_frame = ttk.LabelFrame(content_frm, text="Bestand & Differenzanalyse (PostgreSQL vs. Nextcloud)", padding=(8, 4))
        bestand_frame.pack(fill=tk.X, padx=10, pady=(2, 4))
        self.bestand_var = tk.StringVar(value=self.bestand_info_text)
        ttk.Label(bestand_frame, textvariable=self.bestand_var, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.differenz_var = tk.StringVar(value=self.differenz_info_text)
        ttk.Label(
            bestand_frame,
            textvariable=self.differenz_var,
            font=("Segoe UI", 9),
            foreground="#1e3a8a",
            wraplength=920,
        ).pack(anchor="w", pady=(2, 0))

        # Protokollbereich
        log_frame = ttk.LabelFrame(content_frm, text="Synchronisationsprotokoll", padding=8)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(2, 6))

        init_log_rows = max(8, min(36, int((self.fenster_h - 360) / 18)))
        self.log_text = tk.Text(log_frame, height=init_log_rows, state="disabled", wrap="word", font=("Consolas", 9))
        scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self._log(
            f"SokoIur NcSiSync V{self.version_text} bereit. "
            f"Datenbank: PostgreSQL ({self.db_cfg.pg_host}:{self.db_cfg.pg_port}/{self.db_cfg.pg_dbname}) | Konfiguration in si_konfig."
        )
        letzter_bg = self._hole_letztes_nogui_ergebnis_zeile()
        if letzter_bg and hasattr(self, "log_text"):
            self.log_text.configure(state="normal")
            self.log_text.insert(tk.END, f"{letzter_bg}\n")
            self.log_text.see(tk.END)
            self.log_text.configure(state="disabled")

        def _passe_protokoll_hoehe_an(event=None) -> None:
            if self.root is None or not self.root.winfo_exists():
                return
            if not hasattr(self, "log_text") or not self.log_text.winfo_exists():
                return
            try:
                hoehe_px = int(event.height) if event is not None and getattr(event, "widget", None) is self.root else int(self.root.winfo_height())
                if hoehe_px < 300:
                    return
                zeilen = max(8, min(48, int((hoehe_px - 360) / 18)))
                if int(self.log_text.cget("height")) != zeilen:
                    self.log_text.configure(height=zeilen)
            except Exception:
                pass

        self.root.bind("<Configure>", _passe_protokoll_hoehe_an, add="+")
        self.root.after(50, _passe_protokoll_hoehe_an)
        self.root.bind("<F1>", self.hilfe_oeffnen)
        self.root.protocol("WM_DELETE_WINDOW", self._beenden_mit_geometrie)
        self.root.bind("<Destroy>", self._on_root_destroy)

    def _beenden_mit_geometrie(self) -> None:
        if self._status_poll_after_id is not None and self.root is not None:
            try:
                self.root.after_cancel(self._status_poll_after_id)
            except Exception:
                pass
        self._speichere_ncsisync_optionen()
        self.speichere_fenster_geometrie()
        if self.root is not None:
            self.root.destroy()

    def _on_root_destroy(self, event) -> None:
        if self.root is not None and event.widget is self.root:
            self._speichere_ncsisync_optionen()
            self.speichere_fenster_geometrie()


def _ist_nogui_aufruf(args: list[str]) -> bool:
    return any(a.strip().lower() in ("--nogui", "/nogui", "--no-gui", "/no-gui", "--headless", "/headless") for a in args)


def main() -> None:
    cli_args = sys.argv[1:]
    if _ist_nogui_aufruf(cli_args):
        app = SokoIurNcSiSyncApp(None, cli_args=cli_args, version=APP_VERSION, stand_datum=APP_DATE)
        sys.exit(app.run_nogui_sync())

    if any(a.strip().lower() in ("--dienst-run", "/dienst-run", "--dienst-install", "/dienst-install", "--dienst-update", "/dienst-update", "--dienst-uninstall", "/dienst-uninstall") for a in cli_args):
        app = SokoIurNcSiSyncApp(None, cli_args=cli_args, version=APP_VERSION, stand_datum=APP_DATE)
        ov = app.cli_overrides
        iv = int(ov.get("intervall_minuten") or app.DEFAULT_INTERVALL_MINUTEN)
        sb = bool(ov.get("status_box"))
        pw = str(ov.get("program_password") or "")
        if ov.get("dienst_install"):
            ok, msg = app.dienst_einrichten(iv, statusbox=sb, prog_pw=pw)
            print(msg)
            sys.exit(0 if ok else 1)
        if ov.get("dienst_update"):
            ok, msg = app.dienst_aendern(iv, statusbox=sb, prog_pw=pw)
            print(msg)
            sys.exit(0 if ok else 1)
        if ov.get("dienst_uninstall"):
            ok, msg = app.dienst_deinstallieren()
            print(msg)
            sys.exit(0 if ok else 1)
        sys.exit(app.run_dienst_schleife())

    root = tk.Tk()
    SokoIurNcSiSyncApp(root, cli_args=cli_args, version=APP_VERSION, stand_datum=APP_DATE)
    root.mainloop()


if __name__ == "__main__":
    main()
