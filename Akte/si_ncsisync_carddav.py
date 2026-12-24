# -*- coding: utf-8 -*-
"""
SokoIur NcSiSync - CardDAV-Client, vCard-Helfer, Fehlerhinweise
und DPAPI-Arbeitsplatz-Cache (ohne .siu-Ablage).
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import hashlib
import hmac
import json
import os
import platform
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from si_core import ProgramPasswordCrypto


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


class WorkstationPasswordCache:
    """DPAPI-geschützter Arbeitsplatz-Cache für Passwörter (ohne .siu-Eintrag)."""

    def __init__(self, cache_dir: Path, ttl_seconds: int = 8 * 3600):
        self.cache_path = cache_dir / "pw_cache.bin"
        self.ttl_seconds = max(60, int(ttl_seconds))

    @staticmethod
    def _dpapi_protect(raw: bytes) -> bytes:
        if platform.system() != "Windows":
            raise RuntimeError("DPAPI ist nur unter Windows verfügbar.")
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        src = (ctypes.c_byte * len(raw)).from_buffer_copy(raw)
        in_blob = _DATA_BLOB(len(raw), src)
        out_blob = _DATA_BLOB()
        if not crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            "SokoIur NcSiSync Cache",
            None,
            None,
            None,
            0x01,
            ctypes.byref(out_blob),
        ):
            raise OSError("CryptProtectData fehlgeschlagen.")
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)

    @staticmethod
    def _dpapi_unprotect(enc: bytes) -> bytes:
        if platform.system() != "Windows":
            raise RuntimeError("DPAPI ist nur unter Windows verfügbar.")
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        src = (ctypes.c_byte * len(enc)).from_buffer_copy(enc)
        in_blob = _DATA_BLOB(len(enc), src)
        out_blob = _DATA_BLOB()
        if not crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x01,
            ctypes.byref(out_blob),
        ):
            raise OSError("CryptUnprotectData fehlgeschlagen.")
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)

    def _read_payload(self) -> dict[str, dict[str, object]]:
        if not self.cache_path.exists():
            return {}
        try:
            raw_enc = self.cache_path.read_bytes()
            raw_json = self._dpapi_unprotect(raw_enc).decode("utf-8")
            data = json.loads(raw_json)
            if not isinstance(data, dict):
                return {}
            now = time.time()
            cleaned: dict[str, dict[str, object]] = {}
            for key, entry in data.items():
                if isinstance(entry, dict) and float(entry.get("expires_at", 0)) > now:
                    cleaned[str(key)] = entry
            return cleaned
        except Exception:
            return {}

    def _write_payload(self, data: dict[str, dict[str, object]]) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        raw_json = json.dumps(data, ensure_ascii=False).encode("utf-8")
        enc = self._dpapi_protect(raw_json)
        tmp = self.cache_path.with_suffix(".tmp")
        tmp.write_bytes(enc)
        os.replace(tmp, self.cache_path)

    def save(self, scope: str, secret: str, ttl_seconds: int | None = None) -> None:
        if not secret:
            return
        data = self._read_payload()
        ttl = self.ttl_seconds if ttl_seconds is None else max(60, int(ttl_seconds))
        data[scope] = {"secret": secret, "expires_at": time.time() + ttl}
        self._write_payload(data)

    def load(self, scope: str) -> str:
        data = self._read_payload()
        entry = data.get(scope)
        if not isinstance(entry, dict):
            return ""
        return str(entry.get("secret") or "")

    def clear(self, scope: str | None = None) -> None:
        if scope is None:
            try:
                if self.cache_path.exists():
                    self.cache_path.unlink()
            except OSError:
                pass
            return
        data = self._read_payload()
        if scope in data:
            del data[scope]
            self._write_payload(data)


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


def _normalisiere_feldname(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").strip().lower())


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
        "PRODID:-//SokoIur//NcSiSync 1.0//DE",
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

    def __init__(self, nextcloud_url: str, username: str, carddav_url: str, app_password: str, timeout: int = 20, app_version: str = "1.0"):
        self.nextcloud_url = nextcloud_url.strip().rstrip("/")
        self.username = username.strip()
        self.carddav_url = self._normalize_carddav_url(nextcloud_url, username, carddav_url)
        self.app_password = app_password
        self.timeout = timeout
        self.app_version = app_version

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
            "User-Agent": f"SokoIur-NcSiSync/{self.app_version}",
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