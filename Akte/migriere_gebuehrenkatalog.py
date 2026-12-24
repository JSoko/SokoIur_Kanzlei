# -*- coding: utf-8 -*-
"""
Migriert gebührenbaum.siu, gebühren.siu und GebührenInfo.siu in eine
strukturierte gebuehrenkatalog.json (mit RVG 2013 und RVG 2004 unter dem
Hauptknoten "Sehr alt") samt JSON-Schema.

Aufruf:
    python migriere_gebuehrenkatalog.py --dir C:/pysrc/si/Akte/ --out C:/pysrc/si/Akte/
"""
from __future__ import annotations

import argparse
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


GUELTIGE_ARTEN: list[str] = [
    "W25",
    "W21",
    "W13",
    "W",
    "R",
    "F",
    "P",
    "U",
    "Frei",
    "FreiFrei",
    "FreiFreiAus",
    "PTP",
    "kmgeld",
    "kmgeld21",
    "kmgeld25",
    "Kopien",
    "Farbkopien",
    "Dateien",
    "Dateien13",
    "Dateien21",
    "Dateien25",
]


def _finde_datei(ordner: Path, kandidaten: list[str]) -> Path | None:
    for name in kandidaten:
        p = ordner / name
        if p.exists() and p.is_file():
            return p
    if ordner.exists() and ordner.is_dir():
        gesucht = {k.lower() for k in kandidaten}
        for entry in ordner.iterdir():
            if entry.is_file() and entry.name.lower() in gesucht:
                return entry
    return None


def _lies_text_mit_fallback(pfad: Path) -> str:
    raw = pfad.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("cp1252", errors="replace")


def _normalisiere_text(wert: str | None) -> str:
    if not wert:
        return ""
    text = wert.replace("~cr", "\n").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(?m)^(?:Gesetzestext=)+", "", text)
    return text.strip()


def _parse_dezimal_string(roh: str | None) -> str | None:
    if roh is None:
        return None
    s = str(roh).strip()
    if not s:
        return None
    s = s.replace("€", "").replace("EUR", "").replace("Eur", "").replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return format(d.normalize(), "f")


def parse_gebuehren_siu(pfad: Path) -> dict[str, dict[str, Any]]:
    inhalt = _lies_text_mit_fallback(pfad)
    eintraege: dict[str, dict[str, Any]] = {}
    aktuelle_id: str | None = None
    aktuelle_daten: dict[str, str] = {}

    def _speichere_aktuellen() -> None:
        nonlocal aktuelle_id, aktuelle_daten
        if not aktuelle_id:
            aktuelle_id = None
            aktuelle_daten = {}
            return

        felder = {k.lower(): v for k, v in aktuelle_daten.items()}
        gesetzestext = _normalisiere_text(felder.get("gesetzestext", ""))

        art_roh = (felder.get("art") or "").strip()
        art_map_ci = {a.lower(): a for a in GUELTIGE_ARTEN}
        art: str | None = art_map_ci.get(art_roh.lower()) if art_roh else None

        min_val = _parse_dezimal_string(felder.get("min"))
        mit_val = _parse_dezimal_string(felder.get("mit"))
        max_roh = felder.get("max") if felder.get("max") is not None else felder.get("mat")
        max_val = _parse_dezimal_string(max_roh)
        pv_val = _parse_dezimal_string(felder.get("pv"))
        fst_val = _parse_dezimal_string(felder.get("fst"))

        # Bekannten Tippfehler in gebühren.siu korrigieren ([VV3204R13]: Min=600 statt 60)
        if aktuelle_id.upper() == "VV3204R13" and min_val == "600":
            min_val = "60"

        eintraege[aktuelle_id] = {
            "art": art,
            "min": min_val,
            "mit": mit_val,
            "max": max_val,
            "pv": pv_val,
            "fst": fst_val,
            "gesetzestext": gesetzestext,
        }
        aktuelle_id = None
        aktuelle_daten = {}

    for zeile in inhalt.splitlines():
        stripped = zeile.strip()
        if not stripped or stripped.startswith(";") or stripped.startswith("-->>"):
            continue

        m_sec = re.match(r"^\[([^\]]+)\]\s*$", stripped)
        if m_sec:
            _speichere_aktuellen()
            sec_name = m_sec.group(1).strip()
            if sec_name.upper() == "VV":
                aktuelle_id = None
            else:
                aktuelle_id = sec_name
                aktuelle_daten = {}
            continue

        if aktuelle_id is not None and "=" in zeile:
            key, val = zeile.split("=", 1)
            aktuelle_daten[key.strip()] = val

    _speichere_aktuellen()
    return eintraege


def parse_info_siu(pfad: Path | None) -> dict[str, str]:
    if pfad is None or not pfad.exists():
        return {}
    inhalt = _lies_text_mit_fallback(pfad)
    infos: dict[str, str] = {}
    aktuelle_id: str | None = None
    puffer: list[str] = []

    def _flush() -> None:
        nonlocal aktuelle_id, puffer
        if aktuelle_id:
            text = _normalisiere_text("\n".join(puffer))
            if text:
                infos[aktuelle_id] = text
        aktuelle_id = None
        puffer = []

    for zeile in inhalt.splitlines():
        s = zeile.strip()
        m_sec = re.match(r"^\[([^\]]+)\]\s*$", s)
        if m_sec:
            _flush()
            aktuelle_id = m_sec.group(1).strip()
            continue
        if aktuelle_id is not None:
            if zeile.lower().startswith("info="):
                puffer.append(zeile.split("=", 1)[1])
            else:
                puffer.append(zeile)

    _flush()
    return infos


def baue_katalog(
    baum_pfad: Path,
    gebuehren_pfad: Path,
    info_pfad: Path | None,
) -> dict[str, Any]:
    gebuehren_map = parse_gebuehren_siu(gebuehren_pfad)
    info_map = parse_info_siu(info_pfad)

    geb_ci = {k.lower(): v for k, v in gebuehren_map.items()}
    info_ci = {k.lower(): v for k, v in info_map.items()}

    inhalt = _lies_text_mit_fallback(baum_pfad)
    knoten_nach_id: dict[str, dict[str, Any]] = {}
    knoten_ci: dict[str, str] = {}
    eltern_zuordnung: dict[str, str] = {}
    reihenfolge: list[str] = []

    for zeile in inhalt.splitlines():
        if not zeile.strip():
            continue

        ist_kommentar = zeile.lstrip().startswith(":")
        bereinigt = zeile.lstrip(":").strip()

        if ";" not in bereinigt:
            continue

        teile = bereinigt.split(";")
        titel = (teile[0] if len(teile) > 0 else "").strip()
        knoten_id = (teile[1] if len(teile) > 1 else "").strip()
        parent_id = (teile[4] if len(teile) > 4 else "").strip()

        if not knoten_id:
            continue

        geb_roh = gebuehren_map.get(knoten_id) or geb_ci.get(knoten_id.lower()) or {}
        info_txt = info_map.get(knoten_id) or info_ci.get(knoten_id.lower()) or ""

        knoten_obj: dict[str, Any] = {
            "id": knoten_id,
            "titel": titel,
            "aktiv": not ist_kommentar,
            "gebuehr": {
                "art": geb_roh.get("art"),
                "min": geb_roh.get("min"),
                "mit": geb_roh.get("mit"),
                "max": geb_roh.get("max"),
                "pv": geb_roh.get("pv"),
                "fst": geb_roh.get("fst"),
                "gesetzestext": geb_roh.get("gesetzestext", ""),
            },
            "info": info_txt,
            "children": [],
        }

        if knoten_id not in knoten_nach_id:
            knoten_nach_id[knoten_id] = knoten_obj
            knoten_ci[knoten_id.lower()] = knoten_id
            reihenfolge.append(knoten_id)
        if parent_id:
            eltern_zuordnung[knoten_id] = parent_id

    # Hauptknoten "Sehr alt" anlegen, unter dem R13 und R04 eingeordnet werden
    alte_info = info_map.get("ALTE") or info_ci.get("alte") or ""
    alte_gesetz = (gebuehren_map.get("Alte") or geb_ci.get("alte") or {}).get(
        "gesetzestext",
        "Alte, zwischenzeitlich außer Kraft getretene Gebührentatbestände (RVG 2013 und RVG 2004).",
    )
    sehr_alt_knoten: dict[str, Any] = {
        "id": "SehrAlt",
        "titel": "Sehr alt",
        "aktiv": True,
        "gebuehr": {
            "art": None,
            "min": None,
            "mit": None,
            "max": None,
            "pv": None,
            "fst": None,
            "gesetzestext": alte_gesetz,
        },
        "info": alte_info,
        "children": [],
    }

    wurzeln: list[dict[str, Any]] = []
    for kid in reihenfolge:
        knoten = knoten_nach_id[kid]
        pid_raw = eltern_zuordnung.get(kid, "")
        pid_exact = knoten_ci.get(pid_raw.lower(), pid_raw) if pid_raw else ""

        if kid.upper() in ("R13", "R04"):
            sehr_alt_knoten["children"].append(knoten)
        elif pid_exact and pid_exact in knoten_nach_id:
            knoten_nach_id[pid_exact]["children"].append(knoten)
        else:
            wurzeln.append(knoten)

    if sehr_alt_knoten["children"]:
        wurzeln.append(sehr_alt_knoten)

    return {
        "schema_version": 1,
        "gueltige_arten": GUELTIGE_ARTEN,
        "wurzeln": wurzeln,
    }


def erstelle_json_schema() -> dict[str, Any]:
    dezimal_pattern = r"^-?\d+(\.\d+)?$"
    knoten_ref = {"$ref": "#/$defs/knoten"}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "SI RVG Gebuehrenkatalog",
        "type": "object",
        "required": ["schema_version", "gueltige_arten", "wurzeln"],
        "properties": {
            "schema_version": {"type": "integer", "minimum": 1},
            "gueltige_arten": {
                "type": "array",
                "items": {"type": "string"},
            },
            "wurzeln": {
                "type": "array",
                "items": knoten_ref,
            },
        },
        "$defs": {
            "dezimal_oder_null": {
                "type": ["string", "null"],
                "pattern": dezimal_pattern,
            },
            "gebuehr": {
                "type": "object",
                "required": ["art", "gesetzestext"],
                "properties": {
                    "art": {
                        "type": ["string", "null"],
                        "enum": GUELTIGE_ARTEN + [None],
                    },
                    "min": {"$ref": "#/$defs/dezimal_oder_null"},
                    "mit": {"$ref": "#/$defs/dezimal_oder_null"},
                    "max": {"$ref": "#/$defs/dezimal_oder_null"},
                    "pv": {"$ref": "#/$defs/dezimal_oder_null"},
                    "fst": {"$ref": "#/$defs/dezimal_oder_null"},
                    "gesetzestext": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "knoten": {
                "type": "object",
                "required": ["id", "titel", "aktiv", "gebuehr", "children"],
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "titel": {"type": "string"},
                    "aktiv": {"type": "boolean"},
                    "gebuehr": {"$ref": "#/$defs/gebuehr"},
                    "info": {"type": "string"},
                    "children": {
                        "type": "array",
                        "items": knoten_ref,
                    },
                },
                "additionalProperties": False,
            },
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Migriert RVG-.siu-Dateien nach JSON (mit RVG 2013 & 2004 unter 'Sehr alt').")
    parser.add_argument("--dir", type=Path, default=Path("."), help="Eingabeordner mit den .siu-Dateien")
    parser.add_argument("--out", type=Path, default=Path("."), help="Ausgabeordner für JSON und Schema")
    args = parser.parse_args()

    eingabe_dir = args.dir.resolve()
    ausgabe_dir = args.out.resolve()

    print(f"Eingabeordner: {eingabe_dir}")
    print(f"Ausgabeordner: {ausgabe_dir}")

    baum_pfad = _finde_datei(eingabe_dir, ["gebührenbaum.siu", "gebuehrenbaum.siu", "Gebührenbaum.siu", "Gebuehrenbaum.siu"])
    geb_pfad = _finde_datei(eingabe_dir, ["gebühren.siu", "gebuehren.siu", "Gebühren.siu", "Gebuehren.siu"])
    info_pfad = _finde_datei(eingabe_dir, ["GebührenInfo.siu", "GebuehrenInfo.siu", "gebühreninfo.siu", "gebuehreninfo.siu"])

    if baum_pfad is None or geb_pfad is None:
        print("FEHLER: Benötigte Eingabedateien nicht gefunden:")
        print(f"  Baum-Datei:     {baum_pfad or 'NICHT GEFUNDEN'}")
        print(f"  Gebühren-Datei: {geb_pfad or 'NICHT GEFUNDEN'}")
        print(f"  Info-Datei:     {info_pfad or 'optional / nicht gefunden'}")
        return

    print(f"  Verwende Baum:     {baum_pfad.name}")
    print(f"  Verwende Gebühren: {geb_pfad.name}")
    print(f"  Verwende Info:     {info_pfad.name if info_pfad else 'keine'}")

    ausgabe_dir.mkdir(parents=True, exist_ok=True)
    katalog = baue_katalog(baum_pfad, geb_pfad, info_pfad)

    katalog_out = ausgabe_dir / "gebuehrenkatalog.json"
    schema_out = ausgabe_dir / "gebuehrenkatalog.schema.json"

    katalog_out.write_text(json.dumps(katalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    schema_out.write_text(json.dumps(erstelle_json_schema(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"Erstellt: {katalog_out} ({len(katalog['wurzeln'])} Wurzelknoten)")
    print(f"Erstellt: {schema_out}")


if __name__ == "__main__":
    main()
