# -*- coding: utf-8 -*-
"""
Gemeinsame Portal-, Dateinamen-, Gerichts-, Fenstergeometrie- und SQL-Hilfsfunktionen fuer SokoIur (si_core).
Additiv und ohne Tkinter-Abhaengigkeit (wiederverwendbar in AEPortal, si_konfig, Akte usw.).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import re
from datetime import date, datetime, time as dt_time
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import unquote

GERICHT_ERSETZUNGEN: tuple[tuple[str, str], ...] = (
    ("Oberlandesgericht", "OLG"),
    ("Landessozialgericht", "LSG"),
    ("Staatsanwaltschaft", "StA"),
    ("Verwaltungsgericht", "VG"),
    ("Amtsgericht", "AG"),
    ("Landgericht", "LG"),
    ("Sozialgericht", "SG"),
    ("Deutsche Rentenversicherung", "DRV"),
    ("Regierungspräsidium", "RP"),
)

WINDOWS_VERBOTENE_ZEICHEN = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
WINDOWS_RESERVIERTE_NAMEN: set[str] = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def ermittle_arbeitsbereiche_windows() -> list[tuple[int, int, int, int]]:
    """Ermittelt die sichtbaren Arbeitsbereiche (rcWork: left, top, right, bottom) aller Monitore unter Windows."""
    if os.name != "nt":
        return []
    try:
        user32 = ctypes.windll.user32

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", ctypes.wintypes.DWORD),
            ]

        areas: list[tuple[int, int, int, int]] = []
        monitor_enum_proc = ctypes.WINFUNCTYPE(
            ctypes.c_int,
            ctypes.wintypes.HMONITOR,
            ctypes.wintypes.HDC,
            ctypes.POINTER(RECT),
            ctypes.wintypes.LPARAM,
        )

        def _cb(hmonitor, _hdc, _lprect, _lparam):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmonitor, ctypes.byref(mi)):
                w = int(mi.rcWork.right - mi.rcWork.left)
                h = int(mi.rcWork.bottom - mi.rcWork.top)
                if w > 0 and h > 0:
                    areas.append((int(mi.rcWork.left), int(mi.rcWork.top), int(mi.rcWork.right), int(mi.rcWork.bottom)))
            return 1

        user32.EnumDisplayMonitors(None, None, monitor_enum_proc(_cb), 0)
        return areas
    except Exception:
        return []


def klemme_geometrie_in_arbeitsbereich(
    x: int | None,
    y: int | None,
    breite: int | None,
    hoehe: int | None,
    *,
    min_breite: int = 640,
    min_hoehe: int = 400,
    default_w: int = 1280,
    default_h: int = 800,
    arbeitsbereiche: list[tuple[int, int, int, int]] | None = None,
    fallback_w: int = 1920,
    fallback_h: int = 1080,
) -> dict[str, int]:
    """
    Prueft und klemmt eine Fenstergeometrie (x, y, breite, hoehe) in einen sichtbaren
    Multi-Monitor-Arbeitsbereich unter Einhaltung der Mindestgroesse.
    """
    areas = list(arbeitsbereiche) if arbeitsbereiche is not None else ermittle_arbeitsbereiche_windows()
    if not areas:
        areas = [(0, 0, max(min_breite, int(fallback_w)), max(min_hoehe, int(fallback_h)))]

    try:
        w = int(breite) if breite is not None else int(default_w)
    except (TypeError, ValueError):
        w = int(default_w)
    try:
        h = int(hoehe) if hoehe is not None else int(default_h)
    except (TypeError, ValueError):
        h = int(default_h)

    w = max(int(min_breite), w)
    h = max(int(min_hoehe), h)

    if isinstance(x, int) and isinstance(y, int):
        wx1, wy1 = x, y
        wx2, wy2 = x + w, y + h
        cx, cy = (wx1 + wx2) / 2.0, (wy1 + wy2) / 2.0

        def _score(area: tuple[int, int, int, int]) -> tuple[int, float]:
            l, t, r, b = area
            ix = max(0, min(wx2, r) - max(wx1, l))
            iy = max(0, min(wy2, b) - max(wy1, t))
            inter = ix * iy
            acx, acy = (l + r) / 2.0, (t + b) / 2.0
            dist2 = (cx - acx) ** 2 + (cy - acy) ** 2
            return (inter, -dist2)

        left, top, right, bottom = max(areas, key=_score)
        wa_w = max(1, right - left)
        wa_h = max(1, bottom - top)
        w = min(w, wa_w)
        h = min(h, wa_h)
        clamped_x = max(left, min(x, right - w))
        clamped_y = max(top, min(y, bottom - h))
        return {"x": int(clamped_x), "y": int(clamped_y), "breite": int(w), "hoehe": int(h)}

    left, top, right, bottom = areas[0]
    wa_w = max(1, right - left)
    wa_h = max(1, bottom - top)
    w = min(w, wa_w)
    h = min(h, wa_h)
    cx = left + max(0, (wa_w - w) // 2)
    cy = top + max(0, (wa_h - h) // 2)
    return {"x": int(cx), "y": int(cy), "breite": int(w), "hoehe": int(h)}


def kuerze_gericht_bezeichnung(gericht: str | None) -> str:
    """Kuerzt Behoerden-/Gerichtsnamen und entfernt bei StA den Zusatz 'beim LG'."""
    text = (gericht or "").strip()
    if not text:
        return ""
    for langform, kurzform in GERICHT_ERSETZUNGEN:
        text = re.sub(rf"\b{re.escape(langform)}\b", kurzform, text)

    text = re.sub(
        r"\bStA\s+beim\s+(?:LG|Landgericht|OLG|Oberlandesgericht)\b",
        "StA",
        text,
    )
    text = re.sub(
        r"\bStA\s+bei\s+(?:dem\s+)?(?:LG|Landgericht|OLG|Oberlandesgericht)\b",
        "StA",
        text,
    )
    return re.sub(r"\s{2,}", " ", text).strip()


def sanitize_filename(name: str) -> str:
    """Ersetzt fuer Windows unzulaessige Dateinamen-Zeichen durch Unterstriche."""
    return re.sub(r'[\\/*?:"<>|]+', "_", (name or "")).strip()


def bereinige_download_dateinamen(
    rohname: str | None,
    fallback_basis: str,
    erwartete_endung: str,
) -> str:
    """Bereinigt einen heruntergeladenen Dateinamen (UUID-Praefix, URL-Encoding, Windows-Regeln)."""
    name = (rohname or "").strip()
    if name:
        name = unquote(name)
        if "utf-8''" in name.lower():
            idx = name.lower().rfind("utf-8''")
            name = name[idx + len("utf-8''") :]
        name = re.sub(
            r"^[0-9a-fA-F]{6,8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{8,12}[_-]+",
            "",
            name,
        )

    if not name:
        name = f"{fallback_basis}.{erwartete_endung.lstrip('.')}"

    name = name.replace("\\", "/").split("/")[-1]
    name = WINDOWS_VERBOTENE_ZEICHEN.sub("_", name)
    name = re.sub(r"_+", "_", name)
    name = re.sub(r"\s{2,}", " ", name).strip(" .")

    erw = erwartete_endung.lstrip(".").lower()
    if erw and not name.lower().endswith(f".{erw}"):
        name = f"{name}.{erw}"

    if "." in name:
        stamm, endung = name.rsplit(".", 1)
        endung_teil = f".{endung}"
    else:
        stamm, endung_teil = name, ""

    stamm = stamm.strip(" .")
    if not stamm or stamm.upper() in WINDOWS_RESERVIERTE_NAMEN:
        stamm = f"{fallback_basis}_{stamm or 'datei'}"

    max_stamm_len = max(10, 200 - len(endung_teil))
    stamm = stamm[:max_stamm_len].rstrip(" .")

    return f"{stamm}{endung_teil}"


def extrahiere_dateinamen_aus_header(content_disposition: str | None) -> str | None:
    """Liest den Dateinamen aus einem HTTP Content-Disposition-Header."""
    if not content_disposition:
        return None
    match_utf8 = re.search(r"filename\*=UTF-8''([^;]+)", content_disposition, re.IGNORECASE)
    if match_utf8:
        return unquote(match_utf8.group(1))
    match = re.search(r'filename="?([^";]+)"?', content_disposition, re.IGNORECASE)
    if match:
        return match.group(1)
    return None


def berechne_verzeichnis_groesse_mb(ordner_pfad: Path) -> str:
    """Ermittelt die Groesse aller Dateien im Verzeichnis in MB ohne Dezimalstellen."""
    try:
        if not ordner_pfad.exists() or not ordner_pfad.is_dir():
            return "–"
        gesamt_bytes = 0
        for root_dir, _, files in os.walk(ordner_pfad):
            for dateiname in files:
                dateipfad = Path(root_dir) / dateiname
                try:
                    gesamt_bytes += dateipfad.stat().st_size
                except OSError:
                    pass
        groesse_mb = int(round(gesamt_bytes / (1024 * 1024)))
        return str(groesse_mb)
    except OSError:
        return "–"


def naechster_freier_dateiname_nummer(zielordner: Path, dateiname: str) -> Path:
    """Liefert einen kollisionsfreien Zielpfad mit angehaengter laufender Nummer (_1, _2, ...)."""
    kandidat = zielordner / dateiname
    if not kandidat.exists():
        return kandidat

    if "." in dateiname:
        stamm, endung = dateiname.rsplit(".", 1)
        suffix = f".{endung}"
    else:
        stamm, suffix = dateiname, ""

    zaehler = 1
    while True:
        neu = zielordner / f"{stamm}_{zaehler}{suffix}"
        if not neu.exists():
            return neu
        zaehler += 1


def naechster_freier_dateiname_zeitstempel(zielordner: Path, dateiname: str) -> Path:
    """Liefert einen kollisionsfreien Zielpfad mit Zeitstempel (-JJMMTTHHMM)."""
    kandidat = zielordner / dateiname
    if not kandidat.exists():
        return kandidat

    zeitstempel = datetime.now().strftime("%y%m%d%H%M")
    if "." in dateiname:
        stamm, endung = dateiname.rsplit(".", 1)
        suffix = f".{endung}"
    else:
        stamm, suffix = dateiname, ""

    basis_neu = zielordner / f"{stamm}-{zeitstempel}{suffix}"
    if not basis_neu.exists():
        return basis_neu

    zaehler = 1
    while True:
        neu = zielordner / f"{stamm}-{zeitstempel}_{zaehler}{suffix}"
        if not neu.exists():
            return neu
        zaehler += 1


def formatiere_download_datum(roh_zeit: str | None) -> str:
    """Formatiert einen ISO- oder deutschen Datumsstring kompakt als TT.MM.JJ."""
    if not roh_zeit:
        return ""
    text = roh_zeit.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"):
        try:
            dt = datetime.strptime(text[:19], fmt)
            return dt.strftime("%d.%m.%y")
        except ValueError:
            continue
    return text[:8]


def bilde_stabilen_akten_schluessel(aktenzeichen: str, stand_der_akte: str, gericht: str) -> str:
    """Bildet einen stabilen Schluessel fuer bekannte Portal-Akten."""
    az = re.sub(r"\s+", " ", (aktenzeichen or "").strip())
    stand = re.sub(r"\s+", " ", (stand_der_akte or "").strip())
    ger = kuerze_gericht_bezeichnung(gericht)
    return f"{az}||{stand}||{ger}"


def normalisiere_bekannte_akten(rohdaten: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], bool]:
    """Normalisiert und dedupliziert einen Dictionary-Bestand bekannter Akten."""
    if not isinstance(rohdaten, dict):
        return {}, False

    bereinigt: dict[str, dict[str, Any]] = {}
    geaendert = False

    for alter_key, eintrag in rohdaten.items():
        if not isinstance(eintrag, dict):
            geaendert = True
            continue

        az = eintrag.get("aktenzeichen", "")
        stand = eintrag.get("stand_der_akte", "")
        gericht = kuerze_gericht_bezeichnung(eintrag.get("gericht", ""))
        neuer_key = bilde_stabilen_akten_schluessel(az, stand, gericht)

        if neuer_key != alter_key or eintrag.get("gericht") != gericht:
            geaendert = True

        vorhanden = bereinigt.get(neuer_key)
        if vorhanden is None:
            kopie = dict(eintrag)
            kopie["gericht"] = gericht
            kopie.setdefault("eigenes_az", "")
            kopie.setdefault("rubrum", "")
            kopie.setdefault("bemerkung", "")
            kopie.setdefault("bearbeitet", False)
            kopie.setdefault("dateien", {})
            bereinigt[neuer_key] = kopie
        else:
            if not vorhanden.get("eigenes_az") and eintrag.get("eigenes_az"):
                vorhanden["eigenes_az"] = eintrag["eigenes_az"]
            if not vorhanden.get("rubrum") and eintrag.get("rubrum"):
                vorhanden["rubrum"] = eintrag["rubrum"]
            if not vorhanden.get("bemerkung") and eintrag.get("bemerkung"):
                vorhanden["bemerkung"] = eintrag["bemerkung"]
            if eintrag.get("bearbeitet"):
                vorhanden["bearbeitet"] = True
            merged_files = dict(vorhanden.get("dateien") or {})
            for k, v in (eintrag.get("dateien") or {}).items():
                merged_files.setdefault(k, v)
            vorhanden["dateien"] = merged_files
            if not vorhanden.get("heruntergeladen_am") and eintrag.get("heruntergeladen_am"):
                vorhanden["heruntergeladen_am"] = eintrag["heruntergeladen_am"]

    return bereinigt, geaendert


def sanitize_pg_identifier(raw: str, fallback: str = "tabelle") -> str:
    """Wandelt beliebige Access-Tabellen-/Spaltennamen in gueltige PostgreSQL-Bezeichner um."""
    umlaut_map = {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
        "Ä": "ae",
        "Ö": "oe",
        "Ü": "ue",
    }
    txt = "".join(umlaut_map.get(ch, ch) for ch in (raw or "").strip())
    txt = re.sub(r"[^A-Za-z0-9_]+", "_", txt).strip("_").lower()
    if not txt:
        txt = fallback
    if txt[0].isdigit():
        txt = f"t_{txt}"
    return txt[:60]


def map_python_type_to_pg(py_type: object) -> str:
    """Ordnet einen Python-Datentyp einem passenden PostgreSQL-Spaltentyp zu."""
    if py_type is bool:
        return "BOOLEAN"
    if py_type is int:
        return "BIGINT"
    if py_type is float:
        return "DOUBLE PRECISION"
    if py_type is Decimal:
        return "NUMERIC"
    if py_type is datetime:
        return "TIMESTAMP"
    if py_type is date:
        return "DATE"
    if py_type is dt_time:
        return "TIME"
    if py_type in (bytes, bytearray, memoryview):
        return "BYTEA"
    return "TEXT"


def normalize_odbc_value(val: object) -> object:
    """Normalisiert Binaerwerte aus pyodbc fuer die Weiterverarbeitung in PostgreSQL."""
    if val is None:
        return None
    if isinstance(val, (memoryview, bytearray)):
        return bytes(val)
    return val
