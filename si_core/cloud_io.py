# -*- coding: utf-8 -*-
"""si_core:"""

# Datei: si_core/cloud_io.py
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .siu_io import get_ini_ci, read_ini_safe, write_ini_cp1252

_CLOUD_ALT_DATEIEN = ("zzzHEADER.md", "zzzFOOTER.md", ".zzzFOOTER.md")
_CLOUD_README_STATE_DATEI = ".readme_state.json"


@dataclass
class AktenCloudZugang:
    basis_url: str = "https://cloud.sokoiur.de"
    mandant_url: str = ""
    mandant_passwort: str = ""
    nutzer_akte_url: str = ""
    nutzer_jahr_url: str = ""


def lade_akten_cloud_zugang(netz_pfad: Path, jahr: str, nr: str) -> AktenCloudZugang:
    netz_ini = read_ini_safe(netz_pfad / "netz.siu")
    basis = (
        get_ini_ci(netz_ini, "URL", "Cloud", "https://cloud.sokoiur.de")
        or "https://cloud.sokoiur.de"
    ).strip().rstrip("/")

    jahr_clean = (jahr or "").strip()
    nr_clean = (nr or "").strip()

    ordner_siu = netz_pfad / "Akten" / "Daten" / jahr_clean / nr_clean / "Ordner.siu"
    ordner_ini = read_ini_safe(ordner_siu)
    m_url = (get_ini_ci(ordner_ini, "Cloud", "Url", "") or "").strip()
    m_pw = (get_ini_ci(ordner_ini, "Cloud", "Passwort", "") or "").strip()

    nutzer_akte_url = (
        f"{basis}/apps/files/?dir=/SCloud/{jahr_clean}/{nr_clean}"
        if jahr_clean and nr_clean
        else basis
    )
    nutzer_jahr_url = (
        f"{basis}/apps/files/?dir=/SCloud/{jahr_clean}"
        if jahr_clean
        else basis
    )

    return AktenCloudZugang(
        basis_url=basis,
        mandant_url=m_url,
        mandant_passwort=m_pw,
        nutzer_akte_url=nutzer_akte_url,
        nutzer_jahr_url=nutzer_jahr_url,
    )


def speichere_akten_cloud_zugang(
    netz_pfad: Path,
    jahr: str,
    nr: str,
    mandant_url: str | None = None,
    mandant_passwort: str | None = None,
) -> Path:
    jahr_clean = (jahr or "").strip()
    nr_clean = (nr or "").strip()
    ordner_siu = netz_pfad / "Akten" / "Daten" / jahr_clean / nr_clean / "Ordner.siu"
    ordner_siu.parent.mkdir(parents=True, exist_ok=True)

    ini = read_ini_safe(ordner_siu)
    if not ini.has_section("Cloud"):
        ini.add_section("Cloud")
    if mandant_url is not None:
        ini.set("Cloud", "Url", mandant_url.strip())
    if mandant_passwort is not None:
        ini.set("Cloud", "Passwort", mandant_passwort.strip())
    write_ini_cp1252(ordner_siu, ini)
    return ordner_siu


def baue_cloud_readme_inhalt(
    jahr: str,
    nr: str,
    rubrum: str,
    ist_abgelegt: bool,
    stand_datum: str | None = None,
) -> str:
    jahr_clean = (jahr or "").strip()
    nr_clean = (nr or "").strip()
    rubrum_clean = (rubrum or "").strip()
    heute_str = (stand_datum or "").strip() or datetime.now().strftime("%d.%m.%Y")

    if ist_abgelegt:
        return (
            f"- {jahr_clean}/{nr_clean}\n"
            f"**{rubrum_clean}**\n"
            f"**Die Akte ist abgelegt.\n"
            f"_Stand: {heute_str}_**\n"
            f"- Sollten Sie die Dateien noch benötigen, rufen Sie uns unter 06102 884780 an "
            f"oder schreiben Sie uns eine [E-Mail](mailto:sCloud{jahr_clean}-{nr_clean}@of99.de)\n"
        )
    return (
        f">{jahr_clean}/{nr_clean}  **{rubrum_clean}** &bull; _Stand: {heute_str}_ &bull; "
        f"[RA Sokolowski](https://of99.de)<br>[Impressum](https://of99.de/impressum/) &bull; "
        f"[Datenschutz](https://of99.de/ds-mandat/) &bull; "
        f"_Veröffentlichung sowie unautorisierte Weitergabe oder Verwendung untersagt!_ "
        f"&bull; Wenn Sie neue Dateien hochladen, [informieren Sie uns bitte]"
        f"(https://sokolowski.org/rechtsgebiete-pp/kontakt/), z.B. per E-Mail an "
        f"[{jahr_clean}-{nr_clean}@of99.de](mailto:{jahr_clean}-{nr_clean}@of99.de)\n"
    )


def berechne_cloud_ordner_signatur(cloud_dir: Path) -> list[list[object]]:
    """Erzeugt eine stabile Signatur über alle Nutzdateien im Cloud-Verzeichnis."""
    if not cloud_dir.exists() or not cloud_dir.is_dir():
        return []

    ignoriert_low = {n.lower() for n in _CLOUD_ALT_DATEIEN}
    ignoriert_low.add("readme.md")
    ignoriert_low.add(_CLOUD_README_STATE_DATEI.lower())

    eintraege: list[list[object]] = []
    for item in cloud_dir.iterdir():
        name_low = item.name.lower()
        if name_low in ignoriert_low:
            continue
        try:
            st = item.stat()
            mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000)))
            size_b = 0 if item.is_dir() else int(st.st_size)
            eintraege.append([item.name, "D" if item.is_dir() else "F", size_b, mtime_ns])
        except OSError:
            continue

    eintraege.sort(key=lambda e: str(e[0]).lower())
    return eintraege


def aktualisiere_cloud_readme(
    cloud_dir: Path,
    jahr: str,
    nr: str,
    rubrum: str,
    ist_abgelegt: bool,
    *,
    erzwingen: bool = False,
    stand_datum: str | None = None,
) -> bool:
    """Aktualisiert Readme.md im Cloud-Verzeichnis, wenn nötig oder erzwungen.

    Gibt True zurück, wenn Readme.md neu geschrieben wurde.
    """
    if not cloud_dir.exists() or not cloud_dir.is_dir():
        if not erzwingen:
            return False
        cloud_dir.mkdir(parents=True, exist_ok=True)

    for alt_name in _CLOUD_ALT_DATEIEN:
        alt_file = cloud_dir / alt_name
        if alt_file.exists():
            try:
                alt_file.unlink()
            except OSError:
                pass

    readme_path = cloud_dir / "Readme.md"
    state_path = cloud_dir / _CLOUD_README_STATE_DATEI

    akt_signatur = berechne_cloud_ordner_signatur(cloud_dir)
    akt_state = {
        "jahr": (jahr or "").strip(),
        "nr": (nr or "").strip(),
        "rubrum": (rubrum or "").strip(),
        "ist_abgelegt": bool(ist_abgelegt),
        "dateien": akt_signatur,
    }

    if not erzwingen and readme_path.exists() and state_path.exists():
        try:
            alter_state = json.loads(state_path.read_text(encoding="utf-8"))
            if alter_state == akt_state:
                return False
        except Exception:
            pass

    inhalt = baue_cloud_readme_inhalt(
        jahr=jahr,
        nr=nr,
        rubrum=rubrum,
        ist_abgelegt=ist_abgelegt,
        stand_datum=stand_datum,
    )
    readme_path.write_text(inhalt, encoding="utf-8")
    try:
        state_path.write_text(json.dumps(akt_state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return True
