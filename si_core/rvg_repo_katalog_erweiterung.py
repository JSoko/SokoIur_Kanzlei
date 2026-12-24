# -*- coding: utf-8 -*-
"""
Additiver Baustein für si_core/rvg_repo.py:
Schreibgeschützte Katalog-/Wertgebühren-Vorlagen (aus Update/Bundle) vs.
veränderliche Arbeitskopien im beschreibbaren RVG-Arbeitsverzeichnis inkl. Schema-Prüfung.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from si_core.siu_io import SiuManager, get_bundled_resource


def schreibe_json_atomar(ziel: Path, daten: dict[str, Any]) -> None:
    """Schreibt JSON-Daten atomar über eine Temporärdatei im Zielordner."""
    ziel.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = ziel.with_name(f"{ziel.name}.{os.getpid()}.tmp")
    inhalt = json.dumps(daten, indent=2, ensure_ascii=False) + "\n"
    tmp_path.write_text(inhalt, encoding="utf-8")
    os.replace(tmp_path, ziel)


def finde_gebuehren_schema_json(
    basis_dir: Path,
    netz_pfad: Path | None = None,
) -> Path | None:
    """Sucht gebuehrenkatalog.schema.json in Bundled-Ressourcen, Basis- und Netzordner."""
    bundled = get_bundled_resource("gebuehrenkatalog.schema.json", extra_dirs=[basis_dir])
    if bundled is not None and bundled.exists() and bundled.is_file():
        return bundled

    kandidaten: list[Path] = [basis_dir / "gebuehrenkatalog.schema.json"]
    if netz_pfad is not None and str(netz_pfad) not in ("", "."):
        kandidaten.extend([
            netz_pfad / "RVG" / "gebuehrenkatalog.schema.json",
            netz_pfad / "gebuehrenkatalog.schema.json",
        ])
    for p in kandidaten:
        try:
            if p.exists() and p.is_file():
                return p
        except OSError:
            continue
    return None


def validiere_katalog_gegen_schema(
    daten: dict[str, Any],
    schema_pfad: Path | None = None,
) -> tuple[bool, str]:
    """Prüft die Katalogstruktur leichtgewichtig gegen die Pflichtfelder aus gebuehrenkatalog.schema.json."""
    if not isinstance(daten, dict):
        return False, "Katalog-Wurzelobjekt ist kein JSON-Objekt."
    wurzeln = daten.get("wurzeln")
    if not isinstance(wurzeln, list):
        return False, "Feld 'wurzeln' fehlt oder ist keine Liste."

    erforderliche_knoten_felder: tuple[str, ...] = ("id", "titel")
    if schema_pfad is not None and schema_pfad.exists():
        try:
            schema_obj = json.loads(schema_pfad.read_text(encoding="utf-8"))
            if isinstance(schema_obj, dict):
                defs = schema_obj.get("$defs") or schema_obj.get("definitions") or {}
                if isinstance(defs, dict):
                    for def_key in ("knoten", "Knoten", "katalog_knoten", "KatalogKnoten"):
                        d_item = defs.get(def_key)
                        if isinstance(d_item, dict) and isinstance(d_item.get("required"), list):
                            req = [str(x) for x in d_item["required"] if str(x).strip()]
                            if req:
                                erforderliche_knoten_felder = tuple(req)
                                break
        except Exception:
            pass

    def _pruefe_knoten(knoten: Any, pfad: str) -> str | None:
        if not isinstance(knoten, dict):
            return f"{pfad}: Knoten ist kein Objekt."
        for feld in erforderliche_knoten_felder:
            if feld not in knoten or knoten.get(feld) in (None, ""):
                return f"{pfad}: Pflichtfeld '{feld}' fehlt oder ist leer."
        if "aktiv" in knoten and knoten.get("aktiv") is not None and not isinstance(knoten.get("aktiv"), bool):
            return f"{pfad}: 'aktiv' muss boolesch sein."
        if "gebuehr" in knoten and knoten.get("gebuehr") is not None and not isinstance(knoten.get("gebuehr"), dict):
            return f"{pfad}: 'gebuehr' muss ein Objekt sein."
        kinder = knoten.get("children")
        if kinder is not None:
            if not isinstance(kinder, list):
                return f"{pfad}: 'children' muss eine Liste sein."
            for idx, ch in enumerate(kinder):
                err = _pruefe_knoten(ch, f"{pfad}.children[{idx}]")
                if err:
                    return err
        return None

    for idx, w in enumerate(wurzeln):
        fehler = _pruefe_knoten(w, f"wurzeln[{idx}]")
        if fehler:
            return False, fehler

    return True, ""


def ermittle_rvg_arbeitsverzeichnis(
    siu: SiuManager,
    basis_dir: Path,
    netz_pfad: Path | None = None,
) -> Path:
    """Ermittelt ein beschreibbares Arbeitsverzeichnis für veränderliche RVG-Kataloge (außerhalb des EXE-Ordners)."""
    kandidaten: list[Path] = []
    if netz_pfad is not None and str(netz_pfad) not in ("", "."):
        kandidaten.append(netz_pfad / "RVG")
    if getattr(siu, "pfad_netz", None) and str(siu.pfad_netz) not in ("", "."):
        kandidaten.append(Path(siu.pfad_netz) / "RVG")

    lokal_app = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or ""
    if lokal_app:
        kandidaten.append(Path(lokal_app) / "SokoIur" / "RVG")
    kandidaten.append(Path.home() / ".sokoiur" / "rvg")

    for cand in kandidaten:
        try:
            if cand.resolve() == basis_dir.resolve():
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


def finde_vorlage_gebuehrenkatalog_json(
    basis_dir: Path,
    netz_pfad: Path | None = None,
) -> Path | None:
    """Findet die mitgelieferte/vorhandene gebuehrenkatalog.json als schreibgeschützte Vorlage."""
    bundled = get_bundled_resource("gebuehrenkatalog.json", extra_dirs=[basis_dir])
    if bundled is not None and bundled.exists() and bundled.is_file():
        return bundled

    kandidaten: list[Path] = [
        basis_dir / "gebuehrenkatalog.json",
        basis_dir.parent / "gebuehrenkatalog.json",
    ]
    if netz_pfad is not None and str(netz_pfad) not in ("", "."):
        kandidaten.extend([
            netz_pfad / "gebuehrenkatalog.json",
            netz_pfad / "Update" / "gebuehrenkatalog.json",
        ])
    for p in kandidaten:
        try:
            if p.exists() and p.is_file():
                return p
        except OSError:
            continue
    return None


def lade_oder_initialisiere_arbeitskatalog(
    siu: SiuManager,
    basis_dir: Path,
    netz_pfad: Path | None = None,
) -> tuple[Path, dict[str, Any], str]:
    """
    Lädt die veränderliche Arbeitskopie von gebuehrenkatalog.json aus dem RVG-Arbeitsverzeichnis.
    Falls noch nicht vorhanden, wird sie einmalig aus der Vorlage erzeugt (nicht im EXE-Bundle).
    """
    arbeits_dir = ermittle_rvg_arbeitsverzeichnis(siu, basis_dir, netz_pfad=netz_pfad)
    arbeits_pfad = arbeits_dir / "gebuehrenkatalog.json"
    schema_pfad = finde_gebuehren_schema_json(basis_dir, netz_pfad=netz_pfad)
    vorlage_pfad = finde_vorlage_gebuehrenkatalog_json(basis_dir, netz_pfad=netz_pfad)

    if arbeits_pfad.exists() and arbeits_pfad.is_file():
        daten = json.loads(arbeits_pfad.read_text(encoding="utf-8"))
        if not isinstance(daten, dict):
            raise ValueError(f"Ungültiges Format in '{arbeits_pfad}'.")
        ok, err = validiere_katalog_gegen_schema(daten, schema_pfad)
        warnung = f"Schema-Hinweis ({arbeits_pfad.name}): {err}" if not ok else ""
        return arbeits_pfad, daten, warnung

    if vorlage_pfad is None:
        raise FileNotFoundError(
            "Die Vorlage 'gebuehrenkatalog.json' wurde weder im Programmordner noch im Netzpfad gefunden."
        )

    daten = json.loads(vorlage_pfad.read_text(encoding="utf-8"))
    if not isinstance(daten, dict):
        raise ValueError(f"Ungültiges Format in Vorlage '{vorlage_pfad}'.")
    ok, err = validiere_katalog_gegen_schema(daten, schema_pfad)
    warnung = f"Schema-Hinweis ({vorlage_pfad.name}): {err}" if not ok else ""
    schreibe_json_atomar(arbeits_pfad, daten)
    return arbeits_pfad, daten, warnung


def speichere_arbeitskatalog(
    siu: SiuManager,
    basis_dir: Path,
    netz_pfad: Path | None,
    arbeits_pfad: Path | None,
    daten: dict[str, Any],
) -> Path:
    """
    Speichert Katalogänderungen ausschließlich in das RVG-Arbeitsverzeichnis (niemals direkt
    in das Programm-/Bundle-Verzeichnis, das bei Updates überschrieben wird).
    """
    geschuetzte_ordner = {basis_dir.resolve()}
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        geschuetzte_ordner.add(exe_dir)
        geschuetzte_ordner.add((exe_dir / "_internal").resolve())

    ziel = arbeits_pfad
    if ziel is None or ziel.resolve().parent in geschuetzte_ordner:
        ziel = ermittle_rvg_arbeitsverzeichnis(siu, basis_dir, netz_pfad=netz_pfad) / "gebuehrenkatalog.json"

    schema_pfad = finde_gebuehren_schema_json(basis_dir, netz_pfad=netz_pfad)
    ok, err = validiere_katalog_gegen_schema(daten, schema_pfad)
    if not ok:
        raise ValueError(f"Katalog entspricht nicht dem Schema: {err}")

    schreibe_json_atomar(ziel, daten)
    return ziel


def lade_oder_initialisiere_wertgebuehren(
    siu: SiuManager,
    basis_dir: Path,
    netz_pfad: Path | None,
    default_daten: dict[str, Any],
) -> tuple[Path, dict[str, Any]]:
    """
    Lädt wertgebuehren.json aus dem beschreibbaren RVG-Arbeitsverzeichnis und initialisiert
    sie dort bei Bedarf aus der mitgelieferten Vorlage oder den Standardtabellen.
    """
    arbeits_dir = ermittle_rvg_arbeitsverzeichnis(siu, basis_dir, netz_pfad=netz_pfad)
    ziel = arbeits_dir / "wertgebuehren.json"
    if ziel.exists() and ziel.is_file():
        return ziel, json.loads(ziel.read_text(encoding="utf-8"))

    bundled_wg = get_bundled_resource("wertgebuehren.json", extra_dirs=[basis_dir])
    vorlage_kandidaten: list[Path] = []
    if bundled_wg is not None and bundled_wg.exists() and bundled_wg.is_file():
        vorlage_kandidaten.append(bundled_wg)
    vorlage_kandidaten.append(basis_dir / "wertgebuehren.json")
    if netz_pfad is not None and str(netz_pfad) not in ("", "."):
        vorlage_kandidaten.extend([
            netz_pfad / "wertgebuehren.json",
            netz_pfad / "Update" / "wertgebuehren.json",
        ])

    for vp in vorlage_kandidaten:
        try:
            if vp.exists() and vp.is_file() and vp.resolve() != ziel.resolve():
                geladene = json.loads(vp.read_text(encoding="utf-8"))
                if isinstance(geladene, dict) and isinstance(geladene.get("fassungen"), dict):
                    schreibe_json_atomar(ziel, geladene)
                    return ziel, geladene
        except Exception:
            continue

    schreibe_json_atomar(ziel, default_daten)
    return ziel, default_daten
