# -*- coding: utf-8 -*-
"""Datenmodelle, Konstanten und Titel-/Filter-Helfer für die SokoIur Fensterübersicht."""
from __future__ import annotations

import fnmatch
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

SEKTION_FENSTER = "SiFenster"
FENSTER_TITEL = "SokoIur – Fensterübersicht"
ICON_FILENAME = "si_fenster.ico"
FENSTERLISTEN_DATEINAME = "si_fensterlisten.json"
MAX_FENSTERLISTEN = 20
MAX_SCHNELLSTART = 10
ALPHA_VOLL = 1.0
ALPHA_OHNE_FOKUS_OHNE_MAUS = 0.5

DEFAULT_FONT_FAMILY = "Segoe UI"
DEFAULT_FONT_SIZE = 9
MIN_FONT_SIZE = 7
MAX_FONT_SIZE = 24

DEFAULT_X = 80
DEFAULT_Y = 80
DEFAULT_WIDTH = 620
DEFAULT_HEIGHT = 380
DEFAULT_SPALTE_AZ_BREITE = 140
DEFAULT_SPALTE_RUBRUM_BREITE = 420
REFRESH_INTERVAL_MS = 1500
SW_RESTORE = 9
SW_SHOW = 5

AZ_FORMAT_RE = re.compile(r"^\d{2}/\d{1,6}$")
_TITEL_PIPE_RE = re.compile(
    r"^\s*SokoIurAkte:\s*(?P<az>[^|]+?)\s*\|\s*(?P<rest>.*?)\s+V\d",
    re.IGNORECASE,
)
_TITEL_LEGACY_RE = re.compile(
    r"^\s*SokoIurAkte:\s*(?P<az>\S+)\s+(?P<rest>.*?)\s+V\d",
    re.IGNORECASE,
)


@dataclass
class FensterEintrag:
    hwnd: int
    titel: str
    az: str
    rubrum: str
    kategorie: str
    filter_treffer: str = ""


@dataclass
class GespeicherteFensterListe:
    id: str
    arbeitsplatz: str
    zeit: str
    aktenzeichen: list[str]
    kommentar: str = ""
    erstellt_ts: float = 0.0

    @property
    def anzahl_akten(self) -> int:
        return len(self.aktenzeichen)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "arbeitsplatz": self.arbeitsplatz,
            "zeit": self.zeit,
            "aktenzeichen": list(self.aktenzeichen),
            "kommentar": self.kommentar,
            "erstellt_ts": float(self.erstellt_ts),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GespeicherteFensterListe:
        raw_az = data.get("aktenzeichen") or []
        bereinigt_az: list[str] = []
        gesehen: set[str] = set()
        for item in raw_az:
            az_str = str(item).strip()
            if AZ_FORMAT_RE.match(az_str) and az_str not in gesehen:
                gesehen.add(az_str)
                bereinigt_az.append(az_str)

        zeit_str = str(data.get("zeit") or "").strip()
        ts_val = float(data.get("erstellt_ts") or 0.0)
        if ts_val <= 0.0 and zeit_str:
            try:
                dt = datetime.strptime(zeit_str, "%d.%m.%y %H:%M")
                ts_val = dt.timestamp()
            except ValueError:
                ts_val = 0.0

        return cls(
            id=str(data.get("id") or uuid.uuid4().hex),
            arbeitsplatz=str(data.get("arbeitsplatz") or "Unbekannt").strip(),
            zeit=zeit_str,
            aktenzeichen=bereinigt_az,
            kommentar=str(data.get("kommentar") or "").strip(),
            erstellt_ts=ts_val,
        )


@dataclass
class SchnellstartProgramm:
    buchstabe: str
    pfad: str
    parameter: str = ""

    @property
    def kommandozeile_anzeige(self) -> str:
        param = (self.parameter or "").strip()
        return f"{self.pfad} {param}".strip() if param else self.pfad

    def to_dict(self) -> dict[str, str]:
        return {
            "buchstabe": self.buchstabe,
            "pfad": self.pfad,
            "parameter": self.parameter,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SchnellstartProgramm | None:
        raw_b = str(data.get("buchstabe") or "").strip()
        pfad = str(data.get("pfad") or "").strip()
        param = str(data.get("parameter") or "").strip()
        if len(raw_b) != 1 or not raw_b.isalpha() or not pfad:
            return None
        return cls(buchstabe=raw_b.upper(), pfad=pfad, parameter=param)


def _bereinige_titel_rest(rest: str) -> str:
    txt = rest.strip()
    txt = re.sub(r"\s+PYTHON\s*$", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(r"\s*\[[^\]]+\]\s*$", "", txt).strip()
    return txt


def parse_aktes_titel(titel: str) -> tuple[str, str] | None:
    if "sokoiurakte:" not in titel.lower():
        return None
    m = _TITEL_PIPE_RE.match(titel) or _TITEL_LEGACY_RE.match(titel)
    if not m:
        return ("", titel.strip())
    az = m.group("az").strip()
    rubrum = _bereinige_titel_rest(m.group("rest"))
    if az.lower() in ("keine", "keine akte"):
        az = ""
        if rubrum.lower().startswith("akte"):
            rubrum = rubrum[4:].strip()
    return (az, rubrum)


def ist_gueltiges_az(az: str) -> bool:
    return bool(AZ_FORMAT_RE.match((az or "").strip()))


def titel_passt_auf_filter(titel: str, filter_muster: str) -> bool:
    muster = (filter_muster or "").strip().lower()
    if not muster:
        return False
    titel_low = (titel or "").lower()
    if "*" in muster or "?" in muster:
        return fnmatch.fnmatchcase(titel_low, muster)
    return muster in titel_low