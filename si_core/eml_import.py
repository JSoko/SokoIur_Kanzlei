# -*- coding: utf-8 -*-
"""Gemeinsamer EML-/MIME-Parser, Duplikat-Index und AZ-Erkennung für SokoIur (si_core)."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any


_AZ_REGEX = re.compile(r"\b(\d{2,4})\s*/\s*0*(\d{1,6})\b")
_MSG_ID_CLEAN_RE = re.compile(r"\s+")


@dataclass
class EmlAnhang:
    dateiname: str
    content_type: str
    daten: bytes
    sha256: str
    ist_inline: bool = False


@dataclass
class GeparsteEml:
    quell_pfad: Path
    message_id: str
    sha256: str
    betreff: str
    absender: str
    empfaenger: str
    datum_iso: str
    datum_anzeige: str
    text_body: str
    html_body: str
    erkanntes_az: str = ""
    anhaenge: list[EmlAnhang] = field(default_factory=list)


def berechne_sha256_bytes(daten: bytes) -> str:
    return hashlib.sha256(daten).hexdigest()


def normalisiere_message_id(raw_msg_id: str) -> str:
    return _MSG_ID_CLEAN_RE.sub("", (raw_msg_id or "").strip()).lower()


def bereinige_eml_dateiname(raw_name: str, max_len: int = 120) -> str:
    umlaute = {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
        "Ä": "Ae",
        "Ö": "Oe",
        "Ü": "Ue",
    }
    txt = "".join(umlaute.get(ch, ch) for ch in (raw_name or "").strip())
    txt = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", txt)
    txt = re.sub(r"\s+", "_", txt)
    txt = re.sub(r"_+", "_", txt).strip("._ ")
    if not txt:
        txt = "Mail"
    if len(txt) > max_len:
        txt = txt[:max_len].rstrip("._ ")
    return txt or "Mail"


def erkenne_aktenzeichen_aus_text(*texte: str) -> str:
    for txt in texte:
        if not txt:
            continue
        m = _AZ_REGEX.search(txt)
        if m:
            jahr = m.group(1).strip()
            nr = m.group(2).lstrip("0") or "0"
            if int(nr) > 0:
                return f"{jahr}/{nr}"
    return ""


def parse_eml_datei(eml_pfad: Path) -> GeparsteEml:
    pfad = Path(eml_pfad)
    roh_bytes = pfad.read_bytes()
    sha256 = berechne_sha256_bytes(roh_bytes)

    msg = BytesParser(policy=policy.default).parsebytes(roh_bytes)
    message_id = normalisiere_message_id(str(msg.get("Message-ID") or ""))
    betreff = str(msg.get("Subject") or "").strip()
    absender = str(msg.get("From") or "").strip()
    empfaenger = str(msg.get("To") or "").strip()

    datum_iso = ""
    datum_anzeige = ""
    raw_date = str(msg.get("Date") or "").strip()
    if raw_date:
        try:
            dt = parsedate_to_datetime(raw_date)
            if dt.tzinfo is not None:
                dt = dt.astimezone()
            datum_iso = dt.isoformat(timespec="seconds")
            datum_anzeige = dt.strftime("%d.%m.%Y %H:%M")
        except Exception:
            datum_anzeige = raw_date

    text_teile: list[str] = []
    html_teile: list[str] = []
    anhaenge: list[EmlAnhang] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            ctype = (part.get_content_type() or "application/octet-stream").lower()
            disp = (part.get_content_disposition() or "").lower()
            filename = (part.get_filename() or "").strip()
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            if not isinstance(payload, bytes):
                payload = str(payload).encode("utf-8", errors="replace")

            if disp == "attachment" or filename:
                safe_name = bereinige_eml_dateiname(Path(filename or "Anhang").stem)
                ext = Path(filename).suffix.lower() if filename else ""
                if not ext:
                    if ctype == "application/pdf":
                        ext = ".pdf"
                    elif ctype == "text/plain":
                        ext = ".txt"
                    elif ctype == "text/html":
                        ext = ".html"
                anhaenge.append(
                    EmlAnhang(
                        dateiname=f"{safe_name}{ext}",
                        content_type=ctype,
                        daten=payload,
                        sha256=berechne_sha256_bytes(payload),
                        ist_inline=(disp == "inline"),
                    )
                )
            elif ctype == "text/plain":
                charset = part.get_content_charset() or "utf-8"
                text_teile.append(payload.decode(charset, errors="replace"))
            elif ctype == "text/html":
                charset = part.get_content_charset() or "utf-8"
                html_teile.append(payload.decode(charset, errors="replace"))
    else:
        ctype = (msg.get_content_type() or "text/plain").lower()
        payload = msg.get_payload(decode=True)
        if isinstance(payload, bytes):
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/html":
                html_teile.append(decoded)
            else:
                text_teile.append(decoded)

    text_body = "\n\n".join(t.strip() for t in text_teile if t.strip())
    html_body = "\n\n".join(h.strip() for h in html_teile if h.strip())
    erkanntes_az = erkenne_aktenzeichen_aus_text(betreff, absender, text_body[:4000])

    return GeparsteEml(
        quell_pfad=pfad,
        message_id=message_id,
        sha256=sha256,
        betreff=betreff,
        absender=absender,
        empfaenger=empfaenger,
        datum_iso=datum_iso,
        datum_anzeige=datum_anzeige,
        text_body=text_body,
        html_body=html_body,
        erkanntes_az=erkanntes_az,
        anhaenge=anhaenge,
    )


class EmlImportIndex:
    """Persistenter JSON-Index für bereits importierte E-Mails (Message-ID & SHA-256)."""

    def __init__(self, index_pfad: Path) -> None:
        self.index_pfad = Path(index_pfad)

    def lade(self) -> dict[str, Any]:
        if not self.index_pfad.exists():
            return {"version": 1, "eintraege": []}
        try:
            data = json.loads(self.index_pfad.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("eintraege"), list):
                return data
        except Exception:
            pass
        return {"version": 1, "eintraege": []}

    def finde_konflikte(self, sha256: str, message_id: str) -> list[dict[str, Any]]:
        sha_low = (sha256 or "").strip().lower()
        mid_norm = normalisiere_message_id(message_id)
        treffer: list[dict[str, Any]] = []
        for item in self.lade().get("eintraege", []):
            if not isinstance(item, dict):
                continue
            grund: list[str] = []
            if sha_low and str(item.get("sha256") or "").lower() == sha_low:
                grund.append("SHA-256")
            if mid_norm and normalisiere_message_id(str(item.get("message_id") or "")) == mid_norm:
                grund.append("Message-ID")
            if grund:
                kopie = dict(item)
                kopie["konflikt_grund"] = " + ".join(grund)
                treffer.append(kopie)
        return treffer

    def registriere(
        self,
        az: str,
        eml: GeparsteEml,
        gespeicherte_dateien: list[str],
    ) -> None:
        data = self.lade()
        eintraege: list[dict[str, Any]] = list(data.get("eintraege") or [])
        eintraege.append(
            {
                "az": (az or "").strip(),
                "message_id": eml.message_id,
                "sha256": eml.sha256,
                "betreff": eml.betreff,
                "absender": eml.absender,
                "datum_iso": eml.datum_iso,
                "importiert_am": datetime.now().isoformat(timespec="seconds"),
                "dateien": list(gespeicherte_dateien),
            }
        )
        self.index_pfad.parent.mkdir(parents=True, exist_ok=True)
        tmp_pfad = self.index_pfad.with_suffix(".json.tmp")
        tmp_pfad.write_text(
            json.dumps({"version": 1, "eintraege": eintraege}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_pfad.replace(self.index_pfad)
