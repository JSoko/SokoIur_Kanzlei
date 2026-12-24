# -*- coding: utf-8 -*-
"""Katalog-, Wertgebuehren- und Pfad-/Decimal-Helfer fuer SI RVG."""
from __future__ import annotations

import json
import os
import sys
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from si_core import SiuManager, ermittle_erech_profile, get_bundled_resource

GUELTIGE_KATALOG_ARTEN: tuple[str, ...] = (
    "",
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
)

ART_ZU_FASSUNG: dict[str, str] = {
    "w25": "R25",
    "w21": "R21",
    "w13": "R13",
    "w": "R04",
}


def geschuetzte_programm_ordner(here: Path, parent: Path) -> set[Path]:
    """Ordner, die bei Programm-Updates ueberschrieben werden und niemals direkt beschrieben werden duerfen."""
    geschuetzt: set[Path] = set()
    for p in (here, parent):
        try:
            geschuetzt.add(p.resolve())
        except OSError:
            pass
    if getattr(sys, "frozen", False):
        try:
            exe_dir = Path(sys.executable).resolve().parent
            geschuetzt.add(exe_dir)
            geschuetzt.add((exe_dir / "_internal").resolve())
        except OSError:
            pass
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        try:
            geschuetzt.add(Path(meipass).resolve())
        except OSError:
            pass
    return geschuetzt


def ist_in_geschuetztem_ordner(pfad: Path, here: Path, parent: Path) -> bool:
    try:
        ziel_parent = pfad.resolve().parent
    except OSError:
        ziel_parent = pfad.parent
    for g in geschuetzte_programm_ordner(here, parent):
        if ziel_parent == g or g in ziel_parent.parents:
            return True
    return False


def ermittle_rvg_arbeitsverzeichnis(siu: SiuManager, netz_pfad: Path, here: Path, parent: Path) -> Path:
    """Ermittelt das beschreibbare RVG-Arbeitsverzeichnis (ausserhalb des Update-/Programmordners)."""
    kandidaten: list[Path] = []
    if netz_pfad and str(netz_pfad) not in ("", "."):
        kandidaten.append(netz_pfad / "RVG")
    if getattr(siu, "pfad_netz", None) and str(siu.pfad_netz) not in ("", "."):
        kandidaten.append(Path(siu.pfad_netz) / "RVG")

    lokal_app = (os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or "").strip()
    if lokal_app:
        kandidaten.append(Path(lokal_app) / "SokoIur" / "RVG")
    kandidaten.append(Path.home() / ".sokoiur" / "rvg")

    for cand in kandidaten:
        try:
            if ist_in_geschuetztem_ordner(cand / "probe.json", here, parent):
                continue
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / f".write_probe_{os.getpid()}.tmp"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return cand
        except OSError:
            continue

    fallback = (Path(lokal_app) if lokal_app else Path.home()) / "SokoIur" / "RVG"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def finde_gebuehren_schema_json(netz_pfad: Path, here: Path, parent: Path) -> Path | None:
    bundled = get_bundled_resource("gebuehrenkatalog.schema.json", extra_dirs=[here])
    if bundled is not None and bundled.exists() and bundled.is_file():
        return bundled
    for cand in (
        here / "gebuehrenkatalog.schema.json",
        netz_pfad / "RVG" / "gebuehrenkatalog.schema.json",
        netz_pfad / "gebuehrenkatalog.schema.json",
        parent / "gebuehrenkatalog.schema.json",
    ):
        try:
            if cand.exists() and cand.is_file():
                return cand
        except OSError:
            continue
    return None


def validiere_katalog_gegen_schema(daten: dict[str, Any], schema_pfad: Path | None) -> tuple[bool, str]:
    if not isinstance(daten, dict):
        return False, "Katalog-Wurzelobjekt ist kein JSON-Objekt."
    wurzeln = daten.get("wurzeln")
    if not isinstance(wurzeln, list):
        return False, "Feld 'wurzeln' fehlt oder ist keine Liste."

    erforderliche_felder: tuple[str, ...] = ("id", "titel")
    if schema_pfad is not None and schema_pfad.exists():
        try:
            schema_obj = json.loads(schema_pfad.read_text(encoding="utf-8"))
            if isinstance(schema_obj, dict):
                defs = schema_obj.get("$defs") or schema_obj.get("definitions") or {}
                if isinstance(defs, dict):
                    for key in ("knoten", "Knoten", "katalog_knoten", "KatalogKnoten"):
                        d_item = defs.get(key)
                        if isinstance(d_item, dict) and isinstance(d_item.get("required"), list):
                            req = [str(x) for x in d_item["required"] if str(x).strip()]
                            if req:
                                erforderliche_felder = tuple(req)
                                break
        except Exception:
            pass

    def _pruefe(node: Any, pfad: str) -> str | None:
        if not isinstance(node, dict):
            return f"{pfad}: Knoten ist kein JSON-Objekt."
        for feld in erforderliche_felder:
            if feld not in node or node.get(feld) in (None, ""):
                return f"{pfad}: Pflichtfeld '{feld}' fehlt oder ist leer."
        if "aktiv" in node and node.get("aktiv") is not None and not isinstance(node.get("aktiv"), bool):
            return f"{pfad}: 'aktiv' muss boolesch sein."
        if "gebuehr" in node and node.get("gebuehr") is not None and not isinstance(node.get("gebuehr"), dict):
            return f"{pfad}: 'gebuehr' muss ein Objekt sein."
        kinder = node.get("children")
        if kinder is not None:
            if not isinstance(kinder, list):
                return f"{pfad}: 'children' muss eine Liste sein."
            for i, ch in enumerate(kinder):
                err = _pruefe(ch, f"{pfad}.children[{i}]")
                if err:
                    return err
        return None

    for idx, w in enumerate(wurzeln):
        err = _pruefe(w, f"wurzeln[{idx}]")
        if err:
            return False, err
    return True, ""


def finde_vorlage_gebuehrenkatalog_json(netz_pfad: Path, basis_dir: Path, parent: Path) -> Path | None:
    bundled = get_bundled_resource("gebuehrenkatalog.json", extra_dirs=[basis_dir])
    if bundled is not None and bundled.exists() and bundled.is_file():
        return bundled
    kandidaten = [
        basis_dir / "gebuehrenkatalog.json",
        netz_pfad / "gebuehrenkatalog.json",
        netz_pfad / "Update" / "gebuehrenkatalog.json",
        parent / "gebuehrenkatalog.json",
    ]
    for p in kandidaten:
        try:
            if p.exists() and p.is_file():
                return p
        except OSError:
            continue
    return None


def schreibe_json_atomar(ziel: Path, daten: dict[str, Any], here: Path, parent: Path) -> None:
    if ist_in_geschuetztem_ordner(ziel, here, parent):
        raise PermissionError(
            f"Schreibschutz aktiv: '{ziel}' liegt im geschuetzten Programm-/Update-Verzeichnis und darf nicht ueberschrieben werden."
        )
    ziel.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = ziel.with_name(f"{ziel.name}.{os.getpid()}.tmp")
    inhalt = json.dumps(daten, indent=2, ensure_ascii=False) + "\n"
    tmp_path.write_text(inhalt, encoding="utf-8")
    os.replace(tmp_path, ziel)


def dec(val: Any, default: str = "0") -> Decimal:
    if val is None or isinstance(val, bool):
        return Decimal(default)
    if isinstance(val, Decimal):
        return val if val.is_finite() else Decimal(default)
    if isinstance(val, (int, float)):
        d = Decimal(str(val))
        return d if d.is_finite() else Decimal(default)
    s = str(val).strip().replace("€", "").replace("EUR", "").strip()
    if not s:
        return Decimal(default)
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        d = Decimal(s)
        return d if d.is_finite() else Decimal(default)
    except Exception:
        return Decimal(default)


def r2(val: Decimal | float | int | str) -> Decimal:
    return dec(val).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def fmt2(val: Decimal | float | int | str) -> str:
    return f"{r2(val):.2f}"


def default_wertgebuehren_tabellen() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "fassungen": {
            "R25": {
                "bezeichnung": "RVG ab 01.06.2025",
                "stufen": [
                    {"bis": "500.00", "gebuehr": "51.50"},
                    {"bis": "1000.00", "gebuehr": "93.00"},
                    {"bis": "1500.00", "gebuehr": "134.50"},
                    {"bis": "2000.00", "gebuehr": "176.00"},
                    {"bis": "3000.00", "gebuehr": "235.50"},
                    {"bis": "4000.00", "gebuehr": "295.00"},
                    {"bis": "5000.00", "gebuehr": "354.50"},
                    {"bis": "6000.00", "gebuehr": "414.00"},
                    {"bis": "7000.00", "gebuehr": "473.50"},
                    {"bis": "8000.00", "gebuehr": "533.00"},
                    {"bis": "9000.00", "gebuehr": "592.50"},
                    {"bis": "10000.00", "gebuehr": "652.00"},
                    {"bis": "13000.00", "gebuehr": "707.00"},
                    {"bis": "16000.00", "gebuehr": "762.00"},
                    {"bis": "19000.00", "gebuehr": "817.00"},
                    {"bis": "22000.00", "gebuehr": "872.00"},
                    {"bis": "25000.00", "gebuehr": "927.00"},
                    {"bis": "30000.00", "gebuehr": "1013.00"},
                    {"bis": "35000.00", "gebuehr": "1099.00"},
                    {"bis": "40000.00", "gebuehr": "1185.00"},
                    {"bis": "45000.00", "gebuehr": "1271.00"},
                    {"bis": "50000.00", "gebuehr": "1357.00"},
                    {"bis": "65000.00", "gebuehr": "1456.50"},
                    {"bis": "80000.00", "gebuehr": "1556.00"},
                    {"bis": "95000.00", "gebuehr": "1655.50"},
                    {"bis": "110000.00", "gebuehr": "1755.00"},
                    {"bis": "125000.00", "gebuehr": "1854.50"},
                    {"bis": "140000.00", "gebuehr": "1954.00"},
                    {"bis": "155000.00", "gebuehr": "2053.50"},
                    {"bis": "170000.00", "gebuehr": "2153.00"},
                    {"bis": "185000.00", "gebuehr": "2252.50"},
                    {"bis": "200000.00", "gebuehr": "2352.00"},
                    {"bis": "230000.00", "gebuehr": "2492.00"},
                    {"bis": "260000.00", "gebuehr": "2632.00"},
                    {"bis": "290000.00", "gebuehr": "2772.00"},
                    {"bis": "320000.00", "gebuehr": "2912.00"},
                    {"bis": "350000.00", "gebuehr": "3052.00"},
                    {"bis": "380000.00", "gebuehr": "3192.00"},
                    {"bis": "410000.00", "gebuehr": "3332.00"},
                    {"bis": "440000.00", "gebuehr": "3472.00"},
                    {"bis": "470000.00", "gebuehr": "3612.00"},
                    {"bis": "500000.00", "gebuehr": "3752.00"},
                ],
                "pkh_stufen": [
                    {"bis": "500.00", "gebuehr": "51.50"},
                    {"bis": "1000.00", "gebuehr": "93.00"},
                    {"bis": "1500.00", "gebuehr": "134.50"},
                    {"bis": "2000.00", "gebuehr": "176.00"},
                    {"bis": "3000.00", "gebuehr": "235.50"},
                    {"bis": "4000.00", "gebuehr": "295.00"},
                    {"bis": "5000.00", "gebuehr": "301.00"},
                    {"bis": "6000.00", "gebuehr": "312.00"},
                    {"bis": "7000.00", "gebuehr": "323.00"},
                    {"bis": "8000.00", "gebuehr": "334.00"},
                    {"bis": "9000.00", "gebuehr": "345.00"},
                    {"bis": "10000.00", "gebuehr": "356.00"},
                    {"bis": "13000.00", "gebuehr": "371.00"},
                    {"bis": "16000.00", "gebuehr": "386.00"},
                    {"bis": "19000.00", "gebuehr": "401.00"},
                    {"bis": "22000.00", "gebuehr": "416.00"},
                    {"bis": "25000.00", "gebuehr": "431.00"},
                    {"bis": "30000.00", "gebuehr": "470.00"},
                    {"bis": "35000.00", "gebuehr": "509.00"},
                    {"bis": "40000.00", "gebuehr": "548.00"},
                    {"bis": "45000.00", "gebuehr": "587.00"},
                    {"bis": "50000.00", "gebuehr": "626.00"},
                ],
                "ueber_maximum": {
                    "ab_wert": "500000.00",
                    "basis_gebuehr": "3752.00",
                    "schritt_wert": "50000.00",
                    "schritt_gebuehr": "175.00",
                },
            },
            "R21": {
                "bezeichnung": "RVG 2021 (01.01.2021 - 31.05.2025)",
                "stufen": [
                    {"bis": "500.00", "gebuehr": "49.00"},
                    {"bis": "1000.00", "gebuehr": "88.00"},
                    {"bis": "1500.00", "gebuehr": "127.00"},
                    {"bis": "2000.00", "gebuehr": "166.00"},
                    {"bis": "3000.00", "gebuehr": "222.00"},
                    {"bis": "4000.00", "gebuehr": "278.00"},
                    {"bis": "5000.00", "gebuehr": "334.00"},
                    {"bis": "6000.00", "gebuehr": "390.00"},
                    {"bis": "7000.00", "gebuehr": "446.00"},
                    {"bis": "8000.00", "gebuehr": "502.00"},
                    {"bis": "9000.00", "gebuehr": "558.00"},
                    {"bis": "10000.00", "gebuehr": "614.00"},
                    {"bis": "13000.00", "gebuehr": "666.00"},
                    {"bis": "16000.00", "gebuehr": "718.00"},
                    {"bis": "19000.00", "gebuehr": "770.00"},
                    {"bis": "22000.00", "gebuehr": "822.00"},
                    {"bis": "25000.00", "gebuehr": "874.00"},
                    {"bis": "30000.00", "gebuehr": "956.00"},
                    {"bis": "35000.00", "gebuehr": "1038.00"},
                    {"bis": "40000.00", "gebuehr": "1120.00"},
                    {"bis": "45000.00", "gebuehr": "1202.00"},
                    {"bis": "50000.00", "gebuehr": "1284.00"},
                    {"bis": "65000.00", "gebuehr": "1379.00"},
                    {"bis": "80000.00", "gebuehr": "1474.00"},
                    {"bis": "95000.00", "gebuehr": "1569.00"},
                    {"bis": "110000.00", "gebuehr": "1664.00"},
                    {"bis": "125000.00", "gebuehr": "1759.00"},
                    {"bis": "140000.00", "gebuehr": "1854.00"},
                    {"bis": "155000.00", "gebuehr": "1949.00"},
                    {"bis": "170000.00", "gebuehr": "2044.00"},
                    {"bis": "185000.00", "gebuehr": "2139.00"},
                    {"bis": "200000.00", "gebuehr": "2234.00"},
                    {"bis": "230000.00", "gebuehr": "2367.00"},
                    {"bis": "260000.00", "gebuehr": "2500.00"},
                    {"bis": "290000.00", "gebuehr": "2633.00"},
                    {"bis": "320000.00", "gebuehr": "2766.00"},
                    {"bis": "350000.00", "gebuehr": "2899.00"},
                    {"bis": "380000.00", "gebuehr": "3032.00"},
                    {"bis": "410000.00", "gebuehr": "3165.00"},
                    {"bis": "440000.00", "gebuehr": "3298.00"},
                    {"bis": "470000.00", "gebuehr": "3431.00"},
                    {"bis": "500000.00", "gebuehr": "3564.00"},
                ],
                "pkh_stufen": [
                    {"bis": "500.00", "gebuehr": "49.00"},
                    {"bis": "1000.00", "gebuehr": "88.00"},
                    {"bis": "1500.00", "gebuehr": "127.00"},
                    {"bis": "2000.00", "gebuehr": "166.00"},
                    {"bis": "3000.00", "gebuehr": "222.00"},
                    {"bis": "4000.00", "gebuehr": "278.00"},
                    {"bis": "5000.00", "gebuehr": "284.00"},
                    {"bis": "6000.00", "gebuehr": "295.00"},
                    {"bis": "7000.00", "gebuehr": "306.00"},
                    {"bis": "8000.00", "gebuehr": "317.00"},
                    {"bis": "9000.00", "gebuehr": "328.00"},
                    {"bis": "10000.00", "gebuehr": "339.00"},
                    {"bis": "13000.00", "gebuehr": "354.00"},
                    {"bis": "16000.00", "gebuehr": "369.00"},
                    {"bis": "19000.00", "gebuehr": "384.00"},
                    {"bis": "22000.00", "gebuehr": "399.00"},
                    {"bis": "25000.00", "gebuehr": "414.00"},
                    {"bis": "30000.00", "gebuehr": "453.00"},
                    {"bis": "35000.00", "gebuehr": "492.00"},
                    {"bis": "40000.00", "gebuehr": "531.00"},
                    {"bis": "45000.00", "gebuehr": "570.00"},
                    {"bis": "50000.00", "gebuehr": "609.00"},
                ],
                "ueber_maximum": {
                    "ab_wert": "500000.00",
                    "basis_gebuehr": "3564.00",
                    "schritt_wert": "50000.00",
                    "schritt_gebuehr": "166.00",
                },
            },
            "R13": {
                "bezeichnung": "RVG 2013 (01.08.2013 - 31.12.2020)",
                "stufen": [
                    {"bis": "500.00", "gebuehr": "45.00"},
                    {"bis": "1000.00", "gebuehr": "80.00"},
                    {"bis": "1500.00", "gebuehr": "115.00"},
                    {"bis": "2000.00", "gebuehr": "150.00"},
                    {"bis": "3000.00", "gebuehr": "201.00"},
                    {"bis": "4000.00", "gebuehr": "252.00"},
                    {"bis": "5000.00", "gebuehr": "303.00"},
                    {"bis": "6000.00", "gebuehr": "354.00"},
                    {"bis": "7000.00", "gebuehr": "405.00"},
                    {"bis": "8000.00", "gebuehr": "456.00"},
                    {"bis": "9000.00", "gebuehr": "507.00"},
                    {"bis": "10000.00", "gebuehr": "558.00"},
                    {"bis": "13000.00", "gebuehr": "604.00"},
                    {"bis": "16000.00", "gebuehr": "650.00"},
                    {"bis": "19000.00", "gebuehr": "696.00"},
                    {"bis": "22000.00", "gebuehr": "742.00"},
                    {"bis": "25000.00", "gebuehr": "788.00"},
                    {"bis": "30000.00", "gebuehr": "863.00"},
                    {"bis": "35000.00", "gebuehr": "938.00"},
                    {"bis": "40000.00", "gebuehr": "1013.00"},
                    {"bis": "45000.00", "gebuehr": "1088.00"},
                    {"bis": "50000.00", "gebuehr": "1163.00"},
                    {"bis": "65000.00", "gebuehr": "1248.00"},
                    {"bis": "80000.00", "gebuehr": "1333.00"},
                    {"bis": "95000.00", "gebuehr": "1418.00"},
                    {"bis": "110000.00", "gebuehr": "1503.00"},
                    {"bis": "125000.00", "gebuehr": "1588.00"},
                    {"bis": "140000.00", "gebuehr": "1673.00"},
                    {"bis": "155000.00", "gebuehr": "1758.00"},
                    {"bis": "170000.00", "gebuehr": "1843.00"},
                    {"bis": "185000.00", "gebuehr": "1928.00"},
                    {"bis": "200000.00", "gebuehr": "2013.00"},
                    {"bis": "230000.00", "gebuehr": "2133.00"},
                    {"bis": "260000.00", "gebuehr": "2253.00"},
                    {"bis": "290000.00", "gebuehr": "2373.00"},
                    {"bis": "320000.00", "gebuehr": "2493.00"},
                    {"bis": "350000.00", "gebuehr": "2613.00"},
                    {"bis": "380000.00", "gebuehr": "2733.00"},
                    {"bis": "410000.00", "gebuehr": "2853.00"},
                    {"bis": "440000.00", "gebuehr": "2973.00"},
                    {"bis": "470000.00", "gebuehr": "3093.00"},
                    {"bis": "500000.00", "gebuehr": "3213.00"},
                ],
                "pkh_stufen": [
                    {"bis": "500.00", "gebuehr": "45.00"},
                    {"bis": "1000.00", "gebuehr": "80.00"},
                    {"bis": "1500.00", "gebuehr": "150.00"},
                    {"bis": "2000.00", "gebuehr": "201.00"},
                    {"bis": "3000.00", "gebuehr": "252.00"},
                    {"bis": "4000.00", "gebuehr": "257.00"},
                    {"bis": "5000.00", "gebuehr": "267.00"},
                    {"bis": "6000.00", "gebuehr": "277.00"},
                    {"bis": "7000.00", "gebuehr": "287.00"},
                    {"bis": "8000.00", "gebuehr": "297.00"},
                    {"bis": "9000.00", "gebuehr": "307.00"},
                    {"bis": "10000.00", "gebuehr": "321.00"},
                    {"bis": "13000.00", "gebuehr": "335.00"},
                    {"bis": "16000.00", "gebuehr": "349.00"},
                    {"bis": "19000.00", "gebuehr": "363.00"},
                    {"bis": "22000.00", "gebuehr": "377.00"},
                    {"bis": "25000.00", "gebuehr": "412.00"},
                    {"bis": "30000.00", "gebuehr": "447.00"},
                ],
                "ueber_maximum": {
                    "ab_wert": "500000.00",
                    "basis_gebuehr": "3213.00",
                    "schritt_wert": "50000.00",
                    "schritt_gebuehr": "150.00",
                },
            },
            "R04": {
                "bezeichnung": "RVG 2004 (bis 31.07.2013)",
                "stufen": [
                    {"bis": "300.00", "gebuehr": "25.00"},
                    {"bis": "600.00", "gebuehr": "45.00"},
                    {"bis": "900.00", "gebuehr": "65.00"},
                    {"bis": "1200.00", "gebuehr": "85.00"},
                    {"bis": "1500.00", "gebuehr": "105.00"},
                    {"bis": "2000.00", "gebuehr": "133.00"},
                    {"bis": "2500.00", "gebuehr": "161.00"},
                    {"bis": "3000.00", "gebuehr": "189.00"},
                    {"bis": "3500.00", "gebuehr": "217.00"},
                    {"bis": "4000.00", "gebuehr": "245.00"},
                    {"bis": "4500.00", "gebuehr": "273.00"},
                    {"bis": "5000.00", "gebuehr": "301.00"},
                    {"bis": "6000.00", "gebuehr": "338.00"},
                    {"bis": "7000.00", "gebuehr": "375.00"},
                    {"bis": "8000.00", "gebuehr": "412.00"},
                    {"bis": "9000.00", "gebuehr": "449.00"},
                    {"bis": "10000.00", "gebuehr": "486.00"},
                    {"bis": "13000.00", "gebuehr": "526.00"},
                    {"bis": "16000.00", "gebuehr": "566.00"},
                    {"bis": "19000.00", "gebuehr": "606.00"},
                    {"bis": "22000.00", "gebuehr": "646.00"},
                    {"bis": "25000.00", "gebuehr": "686.00"},
                    {"bis": "30000.00", "gebuehr": "758.00"},
                    {"bis": "35000.00", "gebuehr": "830.00"},
                    {"bis": "40000.00", "gebuehr": "902.00"},
                    {"bis": "45000.00", "gebuehr": "974.00"},
                    {"bis": "50000.00", "gebuehr": "1046.00"},
                    {"bis": "65000.00", "gebuehr": "1123.00"},
                    {"bis": "80000.00", "gebuehr": "1200.00"},
                    {"bis": "95000.00", "gebuehr": "1277.00"},
                    {"bis": "110000.00", "gebuehr": "1354.00"},
                    {"bis": "125000.00", "gebuehr": "1431.00"},
                    {"bis": "140000.00", "gebuehr": "1508.00"},
                    {"bis": "155000.00", "gebuehr": "1585.00"},
                    {"bis": "170000.00", "gebuehr": "1662.00"},
                    {"bis": "185000.00", "gebuehr": "1739.00"},
                    {"bis": "200000.00", "gebuehr": "1816.00"},
                    {"bis": "230000.00", "gebuehr": "1934.00"},
                    {"bis": "260000.00", "gebuehr": "2052.00"},
                    {"bis": "290000.00", "gebuehr": "2170.00"},
                    {"bis": "320000.00", "gebuehr": "2288.00"},
                    {"bis": "350000.00", "gebuehr": "2406.00"},
                    {"bis": "380000.00", "gebuehr": "2524.00"},
                    {"bis": "410000.00", "gebuehr": "2642.00"},
                    {"bis": "440000.00", "gebuehr": "2760.00"},
                    {"bis": "470000.00", "gebuehr": "2878.00"},
                    {"bis": "500000.00", "gebuehr": "2996.00"},
                ],
                "pkh_stufen": [
                    {"bis": "300.00", "gebuehr": "25.00"},
                    {"bis": "600.00", "gebuehr": "45.00"},
                    {"bis": "900.00", "gebuehr": "65.00"},
                    {"bis": "1200.00", "gebuehr": "85.00"},
                    {"bis": "1500.00", "gebuehr": "105.00"},
                    {"bis": "2000.00", "gebuehr": "133.00"},
                    {"bis": "2500.00", "gebuehr": "161.00"},
                    {"bis": "3000.00", "gebuehr": "189.00"},
                    {"bis": "3500.00", "gebuehr": "195.00"},
                    {"bis": "4000.00", "gebuehr": "204.00"},
                    {"bis": "4500.00", "gebuehr": "212.00"},
                    {"bis": "5000.00", "gebuehr": "219.00"},
                    {"bis": "6000.00", "gebuehr": "225.00"},
                    {"bis": "7000.00", "gebuehr": "230.00"},
                    {"bis": "8000.00", "gebuehr": "234.00"},
                    {"bis": "9000.00", "gebuehr": "238.00"},
                    {"bis": "10000.00", "gebuehr": "242.00"},
                    {"bis": "13000.00", "gebuehr": "246.00"},
                    {"bis": "16000.00", "gebuehr": "257.00"},
                    {"bis": "19000.00", "gebuehr": "272.00"},
                    {"bis": "22000.00", "gebuehr": "293.00"},
                    {"bis": "25000.00", "gebuehr": "318.00"},
                    {"bis": "30000.00", "gebuehr": "354.00"},
                ],
                "ueber_maximum": {
                    "ab_wert": "500000.00",
                    "basis_gebuehr": "2996.00",
                    "schritt_wert": "50000.00",
                    "schritt_gebuehr": "150.00",
                },
            },
        },
    }


def finde_oder_initialisiere_wertgebuehren_json(
    siu: SiuManager,
    netz_pfad: Path,
    basis_dir: Path,
    parent: Path,
) -> Path:
    arbeits_dir = ermittle_rvg_arbeitsverzeichnis(siu, netz_pfad, basis_dir, parent)
    ziel = arbeits_dir / "wertgebuehren.json"
    if ziel.exists() and ziel.is_file():
        return ziel

    bundled_wg = get_bundled_resource("wertgebuehren.json", extra_dirs=[basis_dir])
    vorlage_kandidaten: list[Path] = []
    if bundled_wg is not None and bundled_wg.exists() and bundled_wg.is_file():
        vorlage_kandidaten.append(bundled_wg)
    vorlage_kandidaten.extend([
        basis_dir / "wertgebuehren.json",
        netz_pfad / "wertgebuehren.json",
        netz_pfad / "Update" / "wertgebuehren.json",
    ])
    for p in vorlage_kandidaten:
        try:
            if p.exists() and p.is_file() and p.resolve() != ziel.resolve():
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("fassungen"), dict):
                    schreibe_json_atomar(ziel, raw, basis_dir, parent)
                    return ziel
        except Exception:
            continue

    schreibe_json_atomar(ziel, default_wertgebuehren_tabellen(), basis_dir, parent)
    return ziel


def berechne_wertgebuehr_aus_json(
    tabellen_daten: dict[str, Any],
    fassung_code: str,
    streitwert: Decimal,
    pkh: bool = False,
) -> Decimal:
    gw = dec(streitwert, "0")
    if gw < Decimal("0"):
        return Decimal("0.00")

    fassungen = tabellen_daten.get("fassungen") if isinstance(tabellen_daten, dict) else {}
    cfg = fassungen.get(fassung_code) if isinstance(fassungen, dict) else None
    if not isinstance(cfg, dict):
        return Decimal("0.00")

    stufen_liste = cfg.get("pkh_stufen") if (pkh and cfg.get("pkh_stufen")) else cfg.get("stufen")
    if isinstance(stufen_liste, list):
        sortierte: list[tuple[Decimal, Decimal]] = []
        for item in stufen_liste:
            if not isinstance(item, dict):
                continue
            bis_d = dec(item.get("bis"), "-1")
            geb_d = dec(item.get("gebuehr"), "-1")
            if bis_d > Decimal("0") and geb_d >= Decimal("0"):
                sortierte.append((bis_d, geb_d))
        sortierte.sort(key=lambda pair: pair[0])
        for bis_grenze, geb_betrag in sortierte:
            if gw <= bis_grenze:
                return r2(geb_betrag)

    ueber_max = cfg.get("ueber_maximum")
    if isinstance(ueber_max, dict):
        ab_wert = dec(ueber_max.get("ab_wert"), "0")
        basis_geb = dec(ueber_max.get("basis_gebuehr"), "0")
        schritt_wert = dec(ueber_max.get("schritt_wert"), "0")
        schritt_geb = dec(ueber_max.get("schritt_gebuehr"), "0")
        if ab_wert > Decimal("0") and gw > ab_wert and schritt_wert > Decimal("0"):
            schritte = ((gw - ab_wert) / schritt_wert).to_integral_value(rounding=ROUND_CEILING)
            return r2(basis_geb + schritte * schritt_geb)
        if basis_geb > Decimal("0"):
            return r2(basis_geb)

    return Decimal("0.00")


def parse_cli_cmdline(raw_args: list[str]) -> dict[str, str]:
    joined = " ".join(raw_args).strip()
    if not joined:
        return {}
    if joined.startswith('"') and joined.endswith('"') and len(joined) > 1:
        joined = joined[1:-1]
    teile = joined.split(";")
    if not teile or teile[0].strip().upper() != "R":
        return {}

    def _part(idx: int) -> str:
        return teile[idx].strip() if idx < len(teile) else ""

    az_jahr = _part(1)
    az_nr = _part(2)
    return {
        "az_jahr": az_jahr,
        "az_nr": az_nr,
        "az": f"{az_jahr}/{az_nr}" if az_jahr and az_nr else "",
        "sachbearbeiter": _part(3),
        "adresse_id": _part(4),
        "rubrum": _part(5),
        "aktuell_art": _part(6),
        "aktuell_nr": _part(7),
        "kunde_az": _part(8),
    }


def finde_erech_profile(here: Path) -> list[str]:
    return ermittle_erech_profile(here)


def finde_erech_exe(pfad_prog: Path, pfad_netz: Path, parent: Path) -> Path | None:
    kandidaten = [
        Path(r"C:\Program Files\eRechApp\SokoIur_eRechnung.exe"),
        Path(r"C:\Program Files\SokoIur eRechnung\SokoIur_eRechnung.exe"),
        pfad_netz / "eRechApp" / "SokoIur_eRechnung.exe",
        pfad_prog / "SokoIur_eRechnung.exe",
        parent / "eRech" / "dist" / "SokoIur_eRechnung" / "SokoIur_eRechnung.exe",
    ]
    for p in kandidaten:
        if p.exists() and p.is_file():
            return p
    return None