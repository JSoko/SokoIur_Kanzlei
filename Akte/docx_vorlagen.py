# -*- coding: utf-8 -*-
"""
Gemeinsamer Kernbaustein fuer .docx-Textvorlagen, Katalog-Metadaten
(Kategorien, Schlagworte) und umfassende Variablenaufloesung (Akte,
ausgewaehlte Adresse/Beteiligter, Mandant 1/Gegner 1/Gericht 1, Cloud, Datum
sowie Cursor-Position {{Cursor}}) fuer SokoIur (si_core).
"""
from __future__ import annotations

import calendar
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from si_core.cloud_io import lade_akten_cloud_zugang
from si_core.siu_io import get_ini_ci, get_int_flexible, read_ini_safe, write_ini_cp1252


KATALOG_DATEINAME = "_vorlagen_katalog.json"
CURSOR_BOOKMARK_NAME = "SokoIur_Cursor"

WOCHENTAGE_DE = (
    "Montag",
    "Dienstag",
    "Mittwoch",
    "Donnerstag",
    "Freitag",
    "Samstag",
    "Sonntag",
)

MONATE_DE = (
    "",
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
)


@dataclass
class DocxVorlageMeta:
    dateiname: str
    titel: str
    kategorie: str = ""
    schlagwoerter: list[str] = field(default_factory=list)
    beschreibung: str = ""
    standard_dateiname: str = ""
    standard_bemerkung: str = ""
    briefkopf_dateiname: str = ""
    ist_standard_briefkopf: bool = False
    geaendert_am: str = ""
    pfad: Path | None = None

    @property
    def schlagwoerter_text(self) -> str:
        return ", ".join(s for s in self.schlagwoerter if s.strip())


def pruefe_python_docx_verfuegbar() -> tuple[bool, str]:
    try:
        import docx  # noqa: F401
        return True, ""
    except ImportError as exc:
        return (
            False,
            "Das Python-Paket 'python-docx' ist nicht installiert.\n"
            "Bitte installieren Sie es mit: pip install python-docx\n"
            f"(Details: {exc})",
        )


def ermittle_briefkopf_verzeichnis(netz_pfad: Path, erstellen: bool = True) -> Path:
    ziel = ermittle_docx_vorlagen_verzeichnis(netz_pfad, erstellen=erstellen) / "briefkopf"
    if erstellen:
        ziel.mkdir(parents=True, exist_ok=True)
    return ziel


def stelle_leer_briefkopf_sicher(netz_pfad: Path) -> Path:
    """Stellt sicher, dass im Ordner briefkopf mindestens leer.docx (nur Anschriftfeld) existiert."""
    bk_dir = ermittle_briefkopf_verzeichnis(netz_pfad, erstellen=True)
    leer_pfad = bk_dir / "leer.docx"
    vorhandene = [
        p for p in bk_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".docx" and not p.name.startswith("~$")
    ]
    if leer_pfad.exists():
        return leer_pfad
    if vorhandene:
        return leer_pfad
    ok, msg = pruefe_python_docx_verfuegbar()
    if not ok:
        raise RuntimeError(msg)
    from docx import Document
    doc = Document()
    doc.add_paragraph("{{Adresse.AnschriftBlock}}")
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_leer_", suffix=".docx", dir=str(bk_dir))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        doc.save(str(tmp_path))
        os.replace(tmp_path, leer_pfad)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return leer_pfad


def liste_briefkopf_vorlagen(netz_pfad: Path) -> list[DocxVorlageMeta]:
    stelle_leer_briefkopf_sicher(netz_pfad)
    bk_dir = ermittle_briefkopf_verzeichnis(netz_pfad, erstellen=True)
    vorlagen_dir = ermittle_docx_vorlagen_verzeichnis(netz_pfad, erstellen=True)
    katalog, std_bk = _lade_katalog_gesamt(vorlagen_dir)
    std_liste = [x.strip().lower() for x in re.split(r"[;,|]+", std_bk or "") if x.strip()]
    katalog_lower = {k.lower(): (k, v) for k, v in katalog.items()}

    gefunden: list[DocxVorlageMeta] = []
    for item in sorted(bk_dir.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_file() or item.name.startswith("~$") or item.name.startswith("."):
            continue
        if item.suffix.lower() != ".docx":
            continue
        if item.stem.lower().startswith(("_briefkopf", "_briefbogen")):
            continue
        low = item.name.lower()
        mtime_str = datetime.fromtimestamp(item.stat().st_mtime).strftime("%d.%m.%Y %H:%M")
        meta_dict = katalog_lower.get(low, (item.name, {}))[1]
        titel = str(meta_dict.get("titel") or item.stem.replace("_", " ")).strip() or item.stem
        kategorie = str(meta_dict.get("kategorie") or "Briefkopf").strip()
        schlagwoerter = parse_schlagwoerter(meta_dict.get("schlagwoerter"))
        beschreibung = str(meta_dict.get("beschreibung") or "").strip()
        gefunden.append(
            DocxVorlageMeta(
                dateiname=item.name,
                titel=titel,
                kategorie=kategorie,
                schlagwoerter=schlagwoerter,
                beschreibung=beschreibung,
                ist_standard_briefkopf=(low in std_liste),
                geaendert_am=mtime_str,
                pfad=item,
            )
        )
    gefunden.sort(key=lambda x: (not x.ist_standard_briefkopf, x.titel.lower(), x.dateiname.lower()))
    return gefunden


def ermittle_docx_vorlagen_verzeichnis(netz_pfad: Path, erstellen: bool = True) -> Path:
    ziel = Path(netz_pfad) / "Vorlagen" / "docx"
    if erstellen:
        ziel.mkdir(parents=True, exist_ok=True)
    return ziel


def bereinige_vorlagen_dateiname(raw_name: str) -> str:
    umlaute = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"}
    txt = "".join(umlaute.get(c, c) for c in (raw_name or "").strip())
    if txt.lower().endswith(".docx"):
        txt = txt[:-5]
    txt = re.sub(r'[\\/\\%$§"!*.\[\]\(\)\s\-]+', "_", txt)
    txt = re.sub(r"_+", "_", txt).strip("_")
    return f"{txt or 'Vorlage'}.docx"


def parse_schlagwoerter(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        teile = [str(x).strip() for x in raw]
    else:
        teile = [x.strip() for x in re.split(r"[,;]+", str(raw))]
    ergebnis: list[str] = []
    gesehen: set[str] = set()
    for t in teile:
        if t and t.lower() not in gesehen:
            gesehen.add(t.lower())
            ergebnis.append(t)
    return ergebnis


def _atomic_write_json(target: Path, data: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _lade_katalog_gesamt(vorlagen_dir: Path) -> tuple[dict[str, dict[str, Any]], str]:
    katalog_pfad = vorlagen_dir / KATALOG_DATEINAME
    if not katalog_pfad.exists() or not katalog_pfad.is_file():
        return {}, ""
    try:
        daten = json.loads(katalog_pfad.read_text(encoding="utf-8"))
        if isinstance(daten, dict):
            std_bk = str(daten.get("standard_briefkopf") or "").strip()
            eintraege = daten.get("vorlagen") if isinstance(daten.get("vorlagen"), dict) else daten
            if isinstance(eintraege, dict):
                return {str(k): v for k, v in eintraege.items() if isinstance(v, dict)}, std_bk
    except Exception:
        pass
    return {}, ""


def _lade_katalog_roh(vorlagen_dir: Path) -> dict[str, dict[str, Any]]:
    eintraege, _ = _lade_katalog_gesamt(vorlagen_dir)
    return eintraege


def _speichere_katalog_roh(
    vorlagen_dir: Path,
    eintraege: dict[str, dict[str, Any]],
    standard_briefkopf: str | None = None,
) -> Path:
    katalog_pfad = vorlagen_dir / KATALOG_DATEINAME
    if standard_briefkopf is None:
        _, std_bk = _lade_katalog_gesamt(vorlagen_dir)
    else:
        std_bk = str(standard_briefkopf or "").strip()
    payload = {
        "version": 1,
        "aktualisiert": datetime.now().isoformat(timespec="seconds"),
        "standard_briefkopf": std_bk,
        "vorlagen": eintraege,
    }
    _atomic_write_json(katalog_pfad, payload)
    return katalog_pfad


def ermittle_standard_briefkopf(netz_pfad: Path) -> str:
    vorlagen_dir = ermittle_docx_vorlagen_verzeichnis(netz_pfad, erstellen=True)
    _, std_bk = _lade_katalog_gesamt(vorlagen_dir)
    if std_bk and (vorlagen_dir / std_bk).exists():
        return std_bk
    kandidaten = [
        p.name
        for p in sorted(vorlagen_dir.iterdir(), key=lambda x: x.name.lower())
        if p.is_file() and p.suffix.lower() == ".docx" and not p.name.startswith("~$")
        and p.stem.lower().startswith("_briefkopf")
    ]
    return kandidaten[0] if kandidaten else ""


def setze_standard_briefkopf(netz_pfad: Path, dateiname: str) -> str:
    vorlagen_dir = ermittle_docx_vorlagen_verzeichnis(netz_pfad, erstellen=True)
    clean = str(dateiname or "").strip()
    if clean and not (vorlagen_dir / clean).exists():
        raise FileNotFoundError(f"Briefkopf-Vorlage nicht gefunden: {vorlagen_dir / clean}")
    eintraege, _ = _lade_katalog_gesamt(vorlagen_dir)
    _speichere_katalog_roh(vorlagen_dir, eintraege, standard_briefkopf=clean)
    return clean


def ermittle_briefkopf_vorlagen(vorlagen: list[DocxVorlageMeta]) -> list[DocxVorlageMeta]:
    treffer: list[DocxVorlageMeta] = []
    for v in vorlagen:
        name_low = v.dateiname.lower()
        titel_low = v.titel.lower()
        kat_low = v.kategorie.lower()
        tags_low = [t.lower() for t in v.schlagwoerter]
        if (
            v.ist_standard_briefkopf
            or name_low.startswith("_briefkopf")
            or name_low.startswith("_briefbogen")
            or "briefkopf" in kat_low
            or "briefbogen" in kat_low
            or "briefkopf" in tags_low
            or "briefbogen" in tags_low
            or "briefkopf" in titel_low
            or "briefbogen" in titel_low
        ):
            treffer.append(v)
    treffer.sort(key=lambda x: (not x.ist_standard_briefkopf, x.titel.lower(), x.dateiname.lower()))
    return treffer


def liste_docx_vorlagen(netz_pfad: Path) -> list[DocxVorlageMeta]:
    vorlagen_dir = ermittle_docx_vorlagen_verzeichnis(netz_pfad, erstellen=True)
    katalog, _ = _lade_katalog_gesamt(vorlagen_dir)
    std_bk_eff = ermittle_standard_briefkopf(netz_pfad)
    katalog_lower = {k.lower(): (k, v) for k, v in katalog.items()}

    gefunden: list[DocxVorlageMeta] = []
    vorhandene_namen_low: set[str] = set()
    geaendert = False

    for item in sorted(vorlagen_dir.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_file():
            continue
        if item.name.startswith("~$") or item.name.startswith("."):
            continue
        if item.suffix.lower() != ".docx":
            continue

        low = item.name.lower()
        vorhandene_namen_low.add(low)
        mtime_str = datetime.fromtimestamp(item.stat().st_mtime).strftime("%d.%m.%Y %H:%M")

        if low in katalog_lower:
            orig_key, meta_dict = katalog_lower[low]
            if orig_key != item.name:
                katalog[item.name] = meta_dict
                katalog.pop(orig_key, None)
                geaendert = True
            titel = str(meta_dict.get("titel") or item.stem).strip() or item.stem
            kategorie = str(meta_dict.get("kategorie") or "").strip()
            schlagwoerter = parse_schlagwoerter(meta_dict.get("schlagwoerter"))
            beschreibung = str(meta_dict.get("beschreibung") or "").strip()
            standard_dateiname = str(meta_dict.get("standard_dateiname") or "").strip()
            standard_bemerkung = str(meta_dict.get("standard_bemerkung") or "").strip()
            briefkopf_dateiname = str(meta_dict.get("briefkopf_dateiname") or "").strip()
            if meta_dict.get("geaendert_am") != mtime_str:
                meta_dict["geaendert_am"] = mtime_str
                geaendert = True
        else:
            titel = item.stem.replace("_", " ").strip() or item.stem
            kategorie = ""
            schlagwoerter = []
            beschreibung = ""
            standard_dateiname = ""
            standard_bemerkung = ""
            briefkopf_dateiname = ""
            katalog[item.name] = {
                "titel": titel,
                "kategorie": kategorie,
                "schlagwoerter": schlagwoerter,
                "beschreibung": beschreibung,
                "standard_dateiname": standard_dateiname,
                "standard_bemerkung": standard_bemerkung,
                "geaendert_am": mtime_str,
            }
            geaendert = True

        gefunden.append(
            DocxVorlageMeta(
                dateiname=item.name,
                titel=titel,
                kategorie=kategorie,
                schlagwoerter=schlagwoerter,
                beschreibung=beschreibung,
                standard_dateiname=standard_dateiname,
                standard_bemerkung=standard_bemerkung,
                briefkopf_dateiname=briefkopf_dateiname,
                ist_standard_briefkopf=(bool(std_bk_eff) and item.name.lower() == std_bk_eff.lower()),
                geaendert_am=mtime_str,
                pfad=item,
            )
        )

    for k in list(katalog.keys()):
        if k.lower() not in vorhandene_namen_low:
            katalog.pop(k, None)
            geaendert = True

    if geaendert:
        try:
            _speichere_katalog_roh(vorlagen_dir, katalog)
        except Exception:
            pass

    gefunden.sort(key=lambda v: (v.titel.lower(), v.dateiname.lower()))
    return gefunden


def ermittle_kategorien_und_schlagwoerter(vorlagen: list[DocxVorlageMeta]) -> tuple[list[str], list[str]]:
    kat_set: dict[str, str] = {}
    tag_set: dict[str, str] = {}
    for v in vorlagen:
        k = (v.kategorie or "").strip()
        if k and k.lower() not in kat_set:
            kat_set[k.lower()] = k
        for sw in v.schlagwoerter:
            s = sw.strip()
            if s and s.lower() not in tag_set:
                tag_set[s.lower()] = s
    return (
        sorted(kat_set.values(), key=str.lower),
        sorted(tag_set.values(), key=str.lower),
    )


def speichere_docx_vorlage_metadaten(
    netz_pfad: Path,
    dateiname: str,
    *,
    titel: str,
    kategorie: str = "",
    schlagwoerter: list[str] | str | None = None,
    beschreibung: str = "",
    standard_dateiname: str = "",
    standard_bemerkung: str = "",
    briefkopf_dateiname: str = "",
    als_standard_briefkopf: bool | None = None,
    alter_dateiname: str = "",
) -> DocxVorlageMeta:
    vorlagen_dir = ermittle_docx_vorlagen_verzeichnis(netz_pfad, erstellen=True)
    ziel_datei = vorlagen_dir / dateiname
    katalog, akt_std_bk = _lade_katalog_gesamt(vorlagen_dir)

    alt_clean = (alter_dateiname or "").strip()
    if alt_clean and alt_clean.lower() != dateiname.lower():
        for k in list(katalog.keys()):
            if k.lower() == alt_clean.lower():
                katalog.pop(k, None)
        if akt_std_bk.lower() == alt_clean.lower():
            akt_std_bk = dateiname

    for k in list(katalog.keys()):
        if k.lower() == dateiname.lower() and k != dateiname:
            katalog.pop(k, None)

    mtime_str = (
        datetime.fromtimestamp(ziel_datei.stat().st_mtime).strftime("%d.%m.%Y %H:%M")
        if ziel_datei.exists()
        else datetime.now().strftime("%d.%m.%Y %H:%M")
    )
    sw_list = parse_schlagwoerter(schlagwoerter)
    titel_clean = (titel or "").strip() or Path(dateiname).stem
    kat_clean = (kategorie or "").strip()
    beschr_clean = (beschreibung or "").strip()
    std_datei_clean = (standard_dateiname or "").strip()
    std_bem_clean = (standard_bemerkung or "").strip()

    katalog[dateiname] = {
        "titel": titel_clean,
        "kategorie": kat_clean,
        "schlagwoerter": sw_list,
        "beschreibung": beschr_clean,
        "standard_dateiname": std_datei_clean,
        "standard_bemerkung": std_bem_clean,
        "briefkopf_dateiname": (briefkopf_dateiname or "").strip(),
        "geaendert_am": mtime_str,
    }
    if als_standard_briefkopf is True:
        neu_std_bk = dateiname
    elif als_standard_briefkopf is False and akt_std_bk.lower() == dateiname.lower():
        neu_std_bk = ""
    else:
        neu_std_bk = akt_std_bk

    _speichere_katalog_roh(vorlagen_dir, katalog, standard_briefkopf=neu_std_bk)
    return DocxVorlageMeta(
        dateiname=dateiname,
        titel=titel_clean,
        kategorie=kat_clean,
        schlagwoerter=sw_list,
        beschreibung=beschr_clean,
        standard_dateiname=std_datei_clean,
        standard_bemerkung=std_bem_clean,
        briefkopf_dateiname=(briefkopf_dateiname or "").strip(),
        ist_standard_briefkopf=(bool(neu_std_bk) and dateiname.lower() == neu_std_bk.lower()),
        geaendert_am=mtime_str,
        pfad=ziel_datei,
    )


def _iter_txbx_paragraphs_from_xml(root_element: Any) -> list[Any]:
    """Findet alle <w:p>-Elemente innerhalb von Textboxen (<w:txbxContent>)."""
    from docx.text.paragraph import Paragraph

    ergebnis: list[Any] = []
    gesehen_ids: set[int] = set()
    for txbx in root_element.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}txbxContent"):
        for p_el in txbx.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"):
            el_id = id(p_el)
            if el_id not in gesehen_ids:
                gesehen_ids.add(el_id)
                ergebnis.append(Paragraph(p_el, None))
    return ergebnis



def ist_docx_vorlage_gesperrt(vorlage_pfad: Path | None) -> bool:
    """
    Prueft, ob eine existierende .docx-Vorlage aktuell geoeffnet oder anderweitig gesperrt ist.
    Gibt False zurueck, wenn kein Pfad angegeben ist oder die Datei noch nicht existiert.
    """
    if vorlage_pfad is None:
        return False
    pfad = Path(vorlage_pfad)
    if not pfad.exists() or not pfad.is_file():
        return False

    # 1. Word-Lockdatei (~$...) pruefen
    lock_name = f"~${pfad.name[2:]}" if len(pfad.name) > 8 and not pfad.name.startswith("~$") else f"~${pfad.name}"
    if (pfad.parent / f"~${pfad.name}").exists() or (pfad.parent / lock_name).exists():
        return True

    # 2. Exclusiver/schreibender Oeffnungsversuch ohne Inhalt zu veraendern
    try:
        with open(pfad, "r+b"):
            return False
    except PermissionError:
        return True
    except OSError:
        return False

def lese_docx_vorlage_text(vorlage_pfad: Path) -> dict[str, str]:
    ok, msg = pruefe_python_docx_verfuegbar()
    if not ok:
        raise RuntimeError(msg)
    from docx import Document

    def _paragraph_zu_editor_zeile(paragraph: Any) -> str:
        st_name = (paragraph.style.name if paragraph.style is not None else "") or ""
        st_low = st_name.lower()
        praefix = ""
        if "list bullet" in st_low or "aufzählung" in st_low:
            praefix = "- "
        elif "list number" in st_low or "nummerierung" in st_low:
            praefix = "1. "

        runs = list(paragraph.runs)
        if not runs:
            return f"{praefix}{paragraph.text}"

        teile: list[str] = []
        for r in runs:
            t = r.text or ""
            if not t:
                continue
            if r.bold:
                teile.append(f"**{t}**")
            elif r.italic:
                teile.append(f"*{t}*")
            else:
                teile.append(t)
        return f"{praefix}{''.join(teile)}"

    doc = Document(str(vorlage_pfad))
    body_lines = [_paragraph_zu_editor_zeile(p) for p in doc.paragraphs]
    header_lines: list[str] = []
    footer_lines: list[str] = []
    if doc.sections:
        sec0 = doc.sections[0]
        for hdr in (sec0.header, sec0.first_page_header, sec0.even_page_header):
            if hdr is None:
                continue
            for p in hdr.paragraphs:
                if p.text.strip() and p.text not in header_lines:
                    header_lines.append(p.text)
        for ftr in (sec0.footer, sec0.first_page_footer, sec0.even_page_footer):
            if ftr is None:
                continue
            for p in ftr.paragraphs:
                if p.text.strip() and p.text not in footer_lines:
                    footer_lines.append(p.text)
    return {
        "kopfzeile": "\n".join(header_lines),
        "text": "\n".join(body_lines),
        "fusszeile": "\n".join(footer_lines),
    }


def _hdr_ftr_hat_komplexen_inhalt(hdr_ftr: Any) -> bool:
    if hdr_ftr is None:
        return False
    el = hdr_ftr._element
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    if el.findall(f".//{{{ns}}}tbl") or el.findall(f".//{{{ns}}}drawing") or el.findall(f".//{{{ns}}}pict") or el.findall(f".//{{{ns}}}txbxContent"):
        return True
    return False


def _kopiere_xml_teile_aus_docx(quell_docx: Path, ziel_docx: Path, teil_praefixe: tuple[str, ...]) -> None:
    if not quell_docx.exists() or not ziel_docx.exists():
        return
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".docx", dir=str(ziel_docx.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(quell_docx, "r") as z_src:
            src_names = set(z_src.namelist())
            kopier_namen = {
                n for n in src_names
                if any(n.startswith(pref) for pref in teil_praefixe)
            }
            with zipfile.ZipFile(ziel_docx, "r") as z_dst, zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as z_out:
                geschrieben: set[str] = set()
                for item in z_dst.infolist():
                    if item.filename in kopier_namen and item.filename in src_names:
                        z_out.writestr(item, z_src.read(item.filename))
                    else:
                        z_out.writestr(item, z_dst.read(item.filename))
                    geschrieben.add(item.filename)
                for n in sorted(kopier_namen - geschrieben):
                    if n in src_names:
                        z_out.writestr(n, z_src.read(n))
        os.replace(tmp_path, ziel_docx)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise



def _ersetze_docx_atomar_oder_fallback(tmp_path: Path, ziel_pfad: Path) -> None:
    """
    Ersetzt ziel_pfad moeglichst atomar durch tmp_path.
    Auf SMB-/Netzwerkfreigaben (z. B. G:\\SokoIur\\...) kann os.replace() bei
    bestehender Datei oder Sperren mit WinError 5 (Zugriff verweigert) scheitern.
    In diesem Fall wird ein Backup angelegt, der Inhalt direkt in ziel_pfad
    geschrieben und tmp_path bereinigt.
    """
    import shutil

    try:
        os.replace(tmp_path, ziel_pfad)
        return
    except PermissionError:
        pass

    bak_path = ziel_pfad.with_suffix(ziel_pfad.suffix + ".bak_replace")
    try:
        if ziel_pfad.exists():
            try:
                if bak_path.exists():
                    bak_path.unlink()
                ziel_pfad.replace(bak_path)
                os.replace(tmp_path, ziel_pfad)
                try:
                    if bak_path.exists():
                        bak_path.unlink()
                except OSError:
                    pass
                return
            except PermissionError:
                if bak_path.exists() and not ziel_pfad.exists():
                    bak_path.replace(ziel_pfad)
    except OSError:
        pass

    shutil.copyfile(str(tmp_path), str(ziel_pfad))
    try:
        if tmp_path.exists():
            tmp_path.unlink()
    except OSError:
        pass

def schreibe_docx_vorlage_inhalt(
    vorlage_pfad: Path,
    *,
    text: str,
    kopfzeile: str | None = None,
    fusszeile: str | None = None,
    basis_briefkopf_pfad: Path | None = None,
) -> Path:
    ok, msg = pruefe_python_docx_verfuegbar()
    if not ok:
        raise RuntimeError(msg)
    from docx import Document

    vorlage_pfad.parent.mkdir(parents=True, exist_ok=True)

    if basis_briefkopf_pfad is not None and basis_briefkopf_pfad.exists() and basis_briefkopf_pfad.is_file():
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".docx", dir=str(vorlage_pfad.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            shutil.copy2(str(basis_briefkopf_pfad), str(tmp_path))
            zeilen = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
            ist_nur_cursor_rumpf = all(
                z.strip() in ("", "{{Cursor}}", "Mit freundlichen Grüßen", "{{Akte.Sachbearbeiter}}")
                for z in zeilen
            )
            if zeilen and any(z.strip() for z in zeilen) and not ist_nur_cursor_rumpf:
                doc_bk = Document(str(tmp_path))
                for zeile in zeilen:
                    p_new = doc_bk.add_paragraph("")
                    if _hat_formatierungs_marker(zeile):
                        _wende_markdown_formatierung_auf_paragraph_an(p_new, zeile)
                    else:
                        p_new.text = zeile
                doc_bk.save(str(tmp_path))
            _kopiere_xml_teile_aus_docx(basis_briefkopf_pfad, tmp_path, ("word/header", "word/footer"))
            _ersetze_docx_atomar_oder_fallback(tmp_path, vorlage_pfad)
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise
        return vorlage_pfad

    vorher_ist_bestehend = vorlage_pfad.exists() and vorlage_pfad.is_file()
    alter_inhalt = lese_docx_vorlage_text(vorlage_pfad) if vorher_ist_bestehend else {"kopfzeile": "", "text": "", "fusszeile": ""}

    if vorher_ist_bestehend:
        doc = Document(str(vorlage_pfad))
        for p in list(doc.paragraphs):
            p_el = p._element
            if p_el.getparent() is not None:
                p_el.getparent().remove(p_el)
    else:
        doc = Document()

    zeilen = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for zeile in zeilen:
        p_new = doc.add_paragraph("")
        if _hat_formatierungs_marker(zeile):
            _wende_markdown_formatierung_auf_paragraph_an(p_new, zeile)
        else:
            p_new.text = zeile

    kopf_geaendert = (
        kopfzeile is not None
        and kopfzeile.replace("\r\n", "\n").strip() != (alter_inhalt.get("kopfzeile") or "").strip()
    )
    fuss_geaendert = (
        fusszeile is not None
        and fusszeile.replace("\r\n", "\n").strip() != (alter_inhalt.get("fusszeile") or "").strip()
    )

    if doc.sections:
        sec0 = doc.sections[0]
        if kopf_geaendert and not _hdr_ftr_hat_komplexen_inhalt(sec0.header):
            for p in list(sec0.header.paragraphs):
                if p._element.getparent() is not None and len(sec0.header.paragraphs) > 1:
                    p._element.getparent().remove(p._element)
            k_zeilen = (kopfzeile or "").replace("\r\n", "\n").split("\n")
            if sec0.header.paragraphs:
                sec0.header.paragraphs[0].text = k_zeilen[0] if k_zeilen else ""
                for extra in k_zeilen[1:]:
                    sec0.header.add_paragraph(extra)
        if fuss_geaendert and not _hdr_ftr_hat_komplexen_inhalt(sec0.footer):
            for p in list(sec0.footer.paragraphs):
                if p._element.getparent() is not None and len(sec0.footer.paragraphs) > 1:
                    p._element.getparent().remove(p._element)
            f_zeilen = (fusszeile or "").replace("\r\n", "\n").split("\n")
            if sec0.footer.paragraphs:
                sec0.footer.paragraphs[0].text = f_zeilen[0] if f_zeilen else ""
                for extra in f_zeilen[1:]:
                    sec0.footer.add_paragraph(extra)

    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".docx", dir=str(vorlage_pfad.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        doc.save(str(tmp_path))
        if vorher_ist_bestehend:
            teile_zum_erhalten: list[str] = []
            if not kopf_geaendert:
                teile_zum_erhalten.append("word/header")
            if not fuss_geaendert:
                teile_zum_erhalten.append("word/footer")
            if teile_zum_erhalten:
                _kopiere_xml_teile_aus_docx(vorlage_pfad, tmp_path, tuple(teile_zum_erhalten))
        _ersetze_docx_atomar_oder_fallback(tmp_path, vorlage_pfad)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return vorlage_pfad


def _wert_ci(mapping: dict[str, Any] | None, *keys: str) -> str:
    if not mapping:
        return ""
    low = {str(k).lower(): v for k, v in mapping.items()}
    for k in keys:
        v = low.get(k.lower())
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return ""


def _bilde_briefanrede_lokal(adr: dict[str, Any] | None) -> str:
    data = adr or {}
    ba = _wert_ci(data, "Briefanrede", "brief_anrede", "anrede_brief")
    if ba:
        return ba
    anrede = _wert_ci(data, "Anrede", "anrede")
    titel = _wert_ci(data, "Titel", "titel")
    name = _wert_ci(data, "Name", "name", "Nachname")
    name_mit_titel = " ".join(x for x in (titel, name) if x).strip()
    a_low = anrede.lower()
    if a_low.startswith("herr"):
        return f"Sehr geehrter Herr {name_mit_titel}".strip()
    if a_low.startswith("frau"):
        return f"Sehr geehrte Frau {name_mit_titel}".strip()
    if a_low.startswith("eheleute"):
        return f"Sehr geehrte Eheleute {name_mit_titel}".strip()
    return "Sehr geehrte Damen und Herren"


def _addiere_monate(basis: date, monate: int) -> date:
    ziel_monat_idx = (basis.month - 1) + int(monate)
    ziel_jahr = basis.year + (ziel_monat_idx // 12)
    ziel_monat = (ziel_monat_idx % 12) + 1
    max_tag = calendar.monthrange(ziel_jahr, ziel_monat)[1]
    return date(ziel_jahr, ziel_monat, min(basis.day, max_tag))


def _adresse_variablen_dict(
    prefix: str,
    adr: dict[str, Any] | None,
    *,
    kategorie: str = "",
    slot: int | str = "",
    rolle: str = "",
    fremdes_az: str = "",
    fremdes_rubrum: str = "",
    adresse_id: int | str = "",
) -> dict[str, str]:
    d = adr or {}
    anrede = _wert_ci(d, "Anrede", "anrede")
    titel = _wert_ci(d, "Titel", "titel")
    vorname = _wert_ci(d, "Vorname", "vorname")
    name = _wert_ci(d, "Name", "name", "Nachname")
    ganzer_name = " ".join(x for x in (titel, vorname, name) if x).strip()
    strasse = _wert_ci(d, "Strasse", "Straße", "strasse")
    plz = _wert_ci(d, "PLZ", "plz")
    ort = _wert_ci(d, "Ort", "ort")
    plz_ort = " ".join(x for x in (plz, ort) if x).strip()

    block_zeilen = [z for z in (anrede, ganzer_name, strasse, plz_ort) if z]
    anschrift_block = "\n".join(block_zeilen)
    anschrift_einzeilig = ", ".join(x for x in (ganzer_name, strasse, plz_ort) if x)

    tel_g = _wert_ci(d, "TelGeschäftl", "Telgeschaeftl", "tel_geschaeftl")
    handy_g = _wert_ci(d, "HandyGeschäftl", "Handygeschaeftl", "handy_geschaeftl")
    fax_g = _wert_ci(d, "FaxGeschäftl", "Faxgeschaeftl", "fax_geschaeftl")
    tel_p = _wert_ci(d, "TelPrivat", "tel_privat")
    handy_p = _wert_ci(d, "HandyPrivat", "handy_privat")
    fax_p = _wert_ci(d, "FaxPrivat", "fax_privat")

    email_allg = _wert_ci(d, "EMail", "Email", "E-Mail", "email")
    email_g = _wert_ci(d, "EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl")
    email_p = _wert_ci(d, "EMailPrivat", "Emailprivat", "email_privat")
    email_bevorzugt = email_g or email_allg or email_p

    www = _wert_ci(d, "Homepage", "homepage", "WWW", "www")
    www_p = _wert_ci(d, "HomepagePrivat", "homepage_privat")

    iban = _wert_ci(d, "IBAN", "iban", "Kto", "kto")
    bic = _wert_ci(d, "BIC", "bic", "BLZ", "blz")
    bank = _wert_ci(d, "Bank", "bank")

    geb_dat = _wert_ci(d, "Geburtsdatum", "geburtsdatum")
    geb_name = _wert_ci(d, "Geburtsname", "geburtsname")
    geb_ort = _wert_ci(d, "Geburtsort", "geburtsort")
    nat = _wert_ci(d, "Nationalität", "nationalitaet", "Nat.", "nat")
    fam = _wert_ci(d, "Familienstand", "familienstand", "Famstand", "famstand")
    beruf = _wert_ci(d, "Beruf", "beruf")
    funktion = _wert_ci(d, "Funktion", "funktion")
    bem1 = _wert_ci(d, "Bemerkung1", "Bemerkungen1", "bemerkung1", "bemerkungen1")
    bem2 = _wert_ci(d, "Bemerkung2", "Bemerkungen2", "bemerkung2", "bemerkungen2")
    cloudlink = _wert_ci(d, "Cloudlink", "Cloudling", "cloudlink")
    cloudpw = _wert_ci(d, "Cloudpw", "Cloudpasswort", "cloudpw")

    return {
        f"{prefix}.ID": str(adresse_id or _wert_ci(d, "ID", "id")),
        f"{prefix}.Kategorie": str(kategorie or ""),
        f"{prefix}.Slot": str(slot or ""),
        f"{prefix}.Rolle": str(rolle or ""),
        f"{prefix}.FremdesAZ": str(fremdes_az or ""),
        f"{prefix}.FremdesRubrum": str(fremdes_rubrum or ""),
        f"{prefix}.Anrede": anrede,
        f"{prefix}.Briefanrede": _bilde_briefanrede_lokal(d),
        f"{prefix}.Titel": titel,
        f"{prefix}.Vorname": vorname,
        f"{prefix}.Name": name,
        f"{prefix}.GanzerName": ganzer_name,
        f"{prefix}.Strasse": strasse,
        f"{prefix}.PLZ": plz,
        f"{prefix}.Ort": ort,
        f"{prefix}.PLZOrt": plz_ort,
        f"{prefix}.AnschriftBlock": anschrift_block,
        f"{prefix}.AnschriftEinzeilig": anschrift_einzeilig,
        f"{prefix}.TelGeschaeftl": tel_g,
        f"{prefix}.HandyGeschaeftl": handy_g,
        f"{prefix}.FaxGeschaeftl": fax_g,
        f"{prefix}.TelPrivat": tel_p,
        f"{prefix}.HandyPrivat": handy_p,
        f"{prefix}.FaxPrivat": fax_p,
        f"{prefix}.EMail": email_bevorzugt,
        f"{prefix}.EMailAllgemein": email_allg,
        f"{prefix}.EMailGeschaeftl": email_g,
        f"{prefix}.EMailPrivat": email_p,
        f"{prefix}.WWW": www,
        f"{prefix}.WWWPrivat": www_p,
        f"{prefix}.IBAN": iban,
        f"{prefix}.BIC": bic,
        f"{prefix}.Bank": bank,
        f"{prefix}.Geburtsdatum": geb_dat,
        f"{prefix}.Geburtsname": geb_name,
        f"{prefix}.Geburtsort": geb_ort,
        f"{prefix}.Nationalitaet": nat,
        f"{prefix}.Familienstand": fam,
        f"{prefix}.Beruf": beruf,
        f"{prefix}.Funktion": funktion,
        f"{prefix}.Bemerkung1": bem1,
        f"{prefix}.Bemerkung2": bem2,
        f"{prefix}.Cloudlink": cloudlink,
        f"{prefix}.CloudPW": cloudpw,
    }


def baue_variablen_kontext(
    akte: Any | None,
    beteiligter: Any | None = None,
    *,
    netz_pfad: Path | None = None,
    schreiben_nr: int | None = None,
    jetzt: datetime | None = None,
) -> dict[str, str]:
    now = jetzt or datetime.now()
    heute = now.date()

    variablen: dict[str, str] = {}

    # 1. Datumsvariablen
    d_plus7 = heute + timedelta(days=7)
    d_plus10 = heute + timedelta(days=10)
    d_plus14 = heute + timedelta(days=14)
    d_plus21 = heute + timedelta(days=21)
    d_plus1m = _addiere_monate(heute, 1)
    d_plus3m = _addiere_monate(heute, 3)

    variablen.update(
        {
            "Datum.Heute": heute.strftime("%d.%m.%Y"),
            "Datum.HeuteKurz": heute.strftime("%d.%m.%y"),
            "Datum.HeuteLang": f"{heute.day}. {MONATE_DE[heute.month]} {heute.year}",
            "Datum.HeuteISO": heute.strftime("%Y-%m-%d"),
            "Datum.Tag": f"{heute.day:02d}",
            "Datum.Monat": f"{heute.month:02d}",
            "Datum.MonatName": MONATE_DE[heute.month],
            "Datum.Jahr": str(heute.year),
            "Datum.Wochentag": WOCHENTAGE_DE[heute.weekday()],
            "Datum.Uhrzeit": now.strftime("%H:%M"),
            "Datum.Plus7Tage": d_plus7.strftime("%d.%m.%Y"),
            "Datum.Plus10Tage": d_plus10.strftime("%d.%m.%Y"),
            "Datum.Plus14Tage": d_plus14.strftime("%d.%m.%Y"),
            "Datum.Plus21Tage": d_plus21.strftime("%d.%m.%Y"),
            "Datum.Plus1Monat": d_plus1m.strftime("%d.%m.%Y"),
            "Datum.Plus3Monate": d_plus3m.strftime("%d.%m.%Y"),
        }
    )

    # 2. Aktive Akte
    az = str(getattr(akte, "az", "") or "").strip() if akte is not None else ""
    if "/" in az:
        az_jahr, az_nr = [x.strip() for x in az.split("/", 1)]
    else:
        az_jahr, az_nr = az, ""

    snr_int = int(schreiben_nr) if schreiben_nr is not None else 0
    if snr_int <= 0 and netz_pfad is not None:
        netz_siu = Path(netz_pfad) / "netz.siu"
        if netz_siu.exists():
            cp = read_ini_safe(netz_siu)
            snr_int = get_int_flexible(cp, "Schreiben", "LetzteNr", 1) + 1
    snr_hex = f"{snr_int:X}" if snr_int > 0 else ""

    variablen.update(
        {
            "Akte.ID": str(getattr(akte, "id", "") or "") if akte is not None else "",
            "Akte.AZ": az,
            "Akte.AZJahr": az_jahr,
            "Akte.AZNummer": az_nr,
            "Akte.Form": str(getattr(akte, "form", "") or "") if akte is not None else "",
            "Akte.Rubrum": str(getattr(akte, "rubrum", "") or "") if akte is not None else "",
            "Akte.Bemerkung1": str(getattr(akte, "bemerkung1", "") or "") if akte is not None else "",
            "Akte.Bemerkung2": str(getattr(akte, "bemerkung2", "") or "") if akte is not None else "",
            "Akte.Referat": str(getattr(akte, "referat", "") or "") if akte is not None else "",
            "Akte.Sachbearbeiter": str(getattr(akte, "sachbearbeiter", "") or "") if akte is not None else "",
            "Akte.SachbearbeiterKuerzel": str(getattr(akte, "sachbearbeiter_kuerzel", "") or "") if akte is not None else "",
            "Akte.AnlageDatum": str(getattr(akte, "anlage_dat", "") or "") if akte is not None else "",
            "Akte.AenderungDatum": str(getattr(akte, "aenderung_dat", "") or "") if akte is not None else "",
            "Akte.Verjaehrung": str(getattr(akte, "verjaehrt", "") or "") if akte is not None else "",
            "Akte.AblageDatum": str(getattr(akte, "ablage_dat", "") or "") if akte is not None else "",
            "Akte.AblageNummer": str(getattr(akte, "ablage_nummer", "") or "") if akte is not None else "",
            "Akte.SchreibenNr": str(snr_int) if snr_int > 0 else "",
            "Akte.SchreibenNrHex": snr_hex,
            "Akte.SchreibenKennung": f"D:{snr_hex}" if snr_hex else "",
        }
    )

    # 3. Ausgewaehlte Adresse / Beteiligter
    if beteiligter is not None:
        variablen.update(
            _adresse_variablen_dict(
                "Adresse",
                getattr(beteiligter, "adresse_daten", None),
                kategorie=str(getattr(beteiligter, "kategorie", "") or ""),
                slot=getattr(beteiligter, "slot", ""),
                rolle=str(getattr(beteiligter, "rolle", "") or ""),
                fremdes_az=str(getattr(beteiligter, "zeichen", "") or ""),
                fremdes_rubrum=str(getattr(beteiligter, "fremdes_rubrum", "") or ""),
                adresse_id=getattr(beteiligter, "adresse_id", ""),
            )
        )
    else:
        variablen.update(_adresse_variablen_dict("Adresse", None))

    # 4. Primaere Beteiligte der Akte (Mandant1, Gegner1, Gericht1)
    bet_map = getattr(akte, "beteiligte", None) or {}
    for kat_key, pref in (("Mandant", "Mandant1"), ("Gegner", "Gegner1"), ("Gerichte", "Gericht1")):
        liste = bet_map.get(kat_key) or []
        erst = liste[0] if liste else None
        if erst is not None:
            variablen.update(
                _adresse_variablen_dict(
                    pref,
                    getattr(erst, "adresse_daten", None),
                    kategorie=str(getattr(erst, "kategorie", "") or ""),
                    slot=getattr(erst, "slot", ""),
                    rolle=str(getattr(erst, "rolle", "") or ""),
                    fremdes_az=str(getattr(erst, "zeichen", "") or ""),
                    fremdes_rubrum=str(getattr(erst, "fremdes_rubrum", "") or ""),
                    adresse_id=getattr(erst, "adresse_id", ""),
                )
            )
        else:
            variablen.update(_adresse_variablen_dict(pref, None))

    # 5. Cloud & Kanzlei
    cloud_mandant_url = ""
    cloud_mandant_pw = ""
    cloud_nutzer_url = ""
    cloud_basis_url = ""
    if netz_pfad is not None and az_jahr and az_nr:
        try:
            cz = lade_akten_cloud_zugang(Path(netz_pfad), az_jahr, az_nr)
            cloud_mandant_url = cz.mandant_url or ""
            cloud_mandant_pw = cz.mandant_passwort or ""
            cloud_nutzer_url = cz.nutzer_akte_url or ""
            cloud_basis_url = cz.basis_url or ""
        except Exception:
            pass

    variablen.update(
        {
            "Cloud.MandantURL": cloud_mandant_url,
            "Cloud.MandantPasswort": cloud_mandant_pw,
            "Cloud.NutzerAkteURL": cloud_nutzer_url,
            "Cloud.BasisURL": cloud_basis_url,
            "Kanzlei.BasisPfad": str(netz_pfad) if netz_pfad is not None else "",
        }
    )

    return variablen


def variablen_katalog_fuer_editor() -> list[tuple[str, str, str]]:
    """
    Liefert (Gruppe, Platzhalter, Beschreibung) fuer den Variablen-Picker im Editor.
    """
    eintraege: list[tuple[str, str, str]] = [
        # Editor / Cursor
        ("Editor & Steuerung", "{{Cursor}}", "Startposition des Cursors beim Öffnen des erzeugten Dokuments"),
        # Aktive Akte
        ("Aktive Akte", "{{Akte.AZ}}", "Aktenzeichen (z. B. 26/123)"),
        ("Aktive Akte", "{{Akte.AZJahr}}", "Jahrgang des Aktenzeichens"),
        ("Aktive Akte", "{{Akte.AZNummer}}", "Laufende Nummer des Aktenzeichens"),
        ("Aktive Akte", "{{Akte.Rubrum}}", "Rubrum / Kurzbezeichnung der Akte"),
        ("Aktive Akte", "{{Akte.Form}}", "Aktenform ('e' bei E-Akte)"),
        ("Aktive Akte", "{{Akte.Referat}}", "Referat / Rechtsgebiet"),
        ("Aktive Akte", "{{Akte.Sachbearbeiter}}", "Name des Sachbearbeiters"),
        ("Aktive Akte", "{{Akte.SachbearbeiterKuerzel}}", "Kürzel des Sachbearbeiters"),
        ("Aktive Akte", "{{Akte.Bemerkung1}}", "Aktenbemerkung 1"),
        ("Aktive Akte", "{{Akte.Bemerkung2}}", "Aktenbemerkung 2"),
        ("Aktive Akte", "{{Akte.AnlageDatum}}", "Anlagedatum der Akte"),
        ("Aktive Akte", "{{Akte.AenderungDatum}}", "Letztes Änderungsdatum"),
        ("Aktive Akte", "{{Akte.Verjaehrung}}", "Verjährungsdatum der Akte"),
        ("Aktive Akte", "{{Akte.AblageDatum}}", "Ablagedatum (falls abgelegt)"),
        ("Aktive Akte", "{{Akte.AblageNummer}}", "Ablagenummer (falls abgelegt)"),
        ("Aktive Akte", "{{Akte.SchreibenKennung}}", "Schreibenkennung (D:<HexNr>)"),
        ("Aktive Akte", "{{Akte.SchreibenNr}}", "Fortlaufende Schreibennummer (dezimal)"),
        ("Aktive Akte", "{{Akte.SchreibenNrHex}}", "Fortlaufende Schreibennummer (hex)"),
        # Ausgewaehlte Adresse / Beteiligter
        ("Ausgewählte Adresse", "{{Adresse.AnschriftBlock}}", "Mehrzeiliger Briefkopf-Adressblock (ohne Leerzeilen)"),
        ("Ausgewählte Adresse", "{{Adresse.AnschriftEinzeilig}}", "Kompakte Anschrift in einer Zeile"),
        ("Ausgewählte Adresse", "{{Adresse.Briefanrede}}", "Formelle Briefanrede (z. B. Sehr geehrte Frau ...)"),
        ("Ausgewählte Adresse", "{{Adresse.Anrede}}", "Anrede (Herr / Frau / Firma / ...)"),
        ("Ausgewählte Adresse", "{{Adresse.Titel}}", "Akademischer Titel"),
        ("Ausgewählte Adresse", "{{Adresse.Vorname}}", "Vorname"),
        ("Ausgewählte Adresse", "{{Adresse.Name}}", "Nachname / Firmenname"),
        ("Ausgewählte Adresse", "{{Adresse.GanzerName}}", "Titel + Vorname + Name"),
        ("Ausgewählte Adresse", "{{Adresse.Strasse}}", "Straße und Hausnummer"),
        ("Ausgewählte Adresse", "{{Adresse.PLZ}}", "Postleitzahl"),
        ("Ausgewählte Adresse", "{{Adresse.Ort}}", "Ort"),
        ("Ausgewählte Adresse", "{{Adresse.PLZOrt}}", "PLZ und Ort"),
        ("Ausgewählte Adresse", "{{Adresse.Rolle}}", "Rolle des Beteiligten in der Akte"),
        ("Ausgewählte Adresse", "{{Adresse.FremdesAZ}}", "Fremdes Aktenzeichen / Geschäftszeichen"),
        ("Ausgewählte Adresse", "{{Adresse.FremdesRubrum}}", "Fremdes Rubrum der Sache beim Beteiligten"),
        ("Ausgewählte Adresse", "{{Adresse.Kategorie}}", "Beteiligtenkategorie (Mandant/Gegner/Gerichte/Andere)"),
        ("Ausgewählte Adresse", "{{Adresse.Slot}}", "Slot-Nummer (1..9)"),
        ("Ausgewählte Adresse", "{{Adresse.ID}}", "Adress-ID in der Datenbank"),
        ("Ausgewählte Adresse", "{{Adresse.TelGeschaeftl}}", "Telefon geschäftlich"),
        ("Ausgewählte Adresse", "{{Adresse.HandyGeschaeftl}}", "Mobiltelefon geschäftlich"),
        ("Ausgewählte Adresse", "{{Adresse.FaxGeschaeftl}}", "Fax geschäftlich"),
        ("Ausgewählte Adresse", "{{Adresse.TelPrivat}}", "Telefon privat"),
        ("Ausgewählte Adresse", "{{Adresse.HandyPrivat}}", "Mobiltelefon privat"),
        ("Ausgewählte Adresse", "{{Adresse.FaxPrivat}}", "Fax privat"),
        ("Ausgewählte Adresse", "{{Adresse.EMail}}", "Bevorzugte E-Mail-Adresse"),
        ("Ausgewählte Adresse", "{{Adresse.EMailGeschaeftl}}", "E-Mail geschäftlich"),
        ("Ausgewählte Adresse", "{{Adresse.EMailPrivat}}", "E-Mail privat"),
        ("Ausgewählte Adresse", "{{Adresse.EMailAllgemein}}", "E-Mail allgemein"),
        ("Ausgewählte Adresse", "{{Adresse.WWW}}", "Webseite geschäftlich"),
        ("Ausgewählte Adresse", "{{Adresse.WWWPrivat}}", "Webseite privat"),
        ("Ausgewählte Adresse", "{{Adresse.IBAN}}", "IBAN / Kontonummer"),
        ("Ausgewählte Adresse", "{{Adresse.BIC}}", "BIC / Bankleitzahl"),
        ("Ausgewählte Adresse", "{{Adresse.Bank}}", "Bankname"),
        ("Ausgewählte Adresse", "{{Adresse.Geburtsdatum}}", "Geburtsdatum"),
        ("Ausgewählte Adresse", "{{Adresse.Geburtsname}}", "Geburtsname"),
        ("Ausgewählte Adresse", "{{Adresse.Geburtsort}}", "Geburtsort"),
        ("Ausgewählte Adresse", "{{Adresse.Nationalitaet}}", "Staatsangehörigkeit"),
        ("Ausgewählte Adresse", "{{Adresse.Familienstand}}", "Familienstand"),
        ("Ausgewählte Adresse", "{{Adresse.Beruf}}", "Beruf"),
        ("Ausgewählte Adresse", "{{Adresse.Funktion}}", "Funktion / Position"),
        ("Ausgewählte Adresse", "{{Adresse.Bemerkung1}}", "Adress-Bemerkung 1"),
        ("Ausgewählte Adresse", "{{Adresse.Bemerkung2}}", "Adress-Bemerkung 2"),
        ("Ausgewählte Adresse", "{{Adresse.Cloudlink}}", "Adress-Cloudlink"),
        ("Ausgewählte Adresse", "{{Adresse.CloudPW}}", "Adress-Cloudpasswort"),
        # Mandant 1 / Gegner 1 / Gericht 1
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Mandant1.GanzerName}}", "Name des 1. Mandanten"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Mandant1.AnschriftEinzeilig}}", "Einzeilige Anschrift des 1. Mandanten"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Mandant1.AnschriftBlock}}", "Adressblock des 1. Mandanten"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Mandant1.FremdesAZ}}", "Zeichen des 1. Mandanten"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Mandant1.FremdesRubrum}}", "Fremdes Rubrum des 1. Mandanten"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Gegner1.GanzerName}}", "Name des 1. Gegners"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Gegner1.AnschriftEinzeilig}}", "Einzeilige Anschrift des 1. Gegners"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Gegner1.AnschriftBlock}}", "Adressblock des 1. Gegners"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Gegner1.FremdesAZ}}", "Zeichen des 1. Gegners"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Gegner1.FremdesRubrum}}", "Fremdes Rubrum des 1. Gegners"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Gericht1.Name}}", "Name des 1. Gerichts / der Behörde"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Gericht1.AnschriftBlock}}", "Adressblock des 1. Gerichts"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Gericht1.FremdesAZ}}", "Aktenzeichen des 1. Gerichts"),
        ("Mandant 1 / Gegner 1 / Gericht 1", "{{Gericht1.FremdesRubrum}}", "Fremdes Rubrum des 1. Gerichts"),
        # Datumsvariablen
        ("Datumsvariablen", "{{Datum.Heute}}", "Aktuelles Datum (TT.MM.JJJJ)"),
        ("Datumsvariablen", "{{Datum.HeuteKurz}}", "Aktuelles Datum kurz (TT.MM.JJ)"),
        ("Datumsvariablen", "{{Datum.HeuteLang}}", "Aktuelles Datum ausgeschrieben (z. B. 13. Dezember 2026)"),
        ("Datumsvariablen", "{{Datum.HeuteISO}}", "Aktuelles Datum ISO (JJJJ-MM-TT)"),
        ("Datumsvariablen", "{{Datum.Wochentag}}", "Aktueller Wochentag (z. B. Montag)"),
        ("Datumsvariablen", "{{Datum.Tag}}", "Tag zweistellig (01..31)"),
        ("Datumsvariablen", "{{Datum.Monat}}", "Monat zweistellig (01..12)"),
        ("Datumsvariablen", "{{Datum.MonatName}}", "Monatsname (Januar..Dezember)"),
        ("Datumsvariablen", "{{Datum.Jahr}}", "Jahr vierstellig"),
        ("Datumsvariablen", "{{Datum.Uhrzeit}}", "Aktuelle Uhrzeit (HH:MM)"),
        ("Datumsvariablen", "{{Datum.Plus7Tage}}", "Datum in 7 Tagen (TT.MM.JJJJ)"),
        ("Datumsvariablen", "{{Datum.Plus10Tage}}", "Datum in 10 Tagen (TT.MM.JJJJ)"),
        ("Datumsvariablen", "{{Datum.Plus14Tage}}", "Datum in 14 Tagen (TT.MM.JJJJ)"),
        ("Datumsvariablen", "{{Datum.Plus21Tage}}", "Datum in 21 Tagen (TT.MM.JJJJ)"),
        ("Datumsvariablen", "{{Datum.Plus1Monat}}", "Datum in 1 Kalendermonat (TT.MM.JJJJ)"),
        ("Datumsvariablen", "{{Datum.Plus3Monate}}", "Datum in 3 Kalendermonaten (TT.MM.JJJJ)"),
        ("Datumsvariablen", "{{Datum.PlusTage:14}}", "Beliebiger Tages-Offset (Zahl anpassbar, auch negativ)"),
        ("Datumsvariablen", "{{Datum.PlusWochen:2}}", "Beliebiger Wochen-Offset (Zahl anpassbar)"),
        ("Datumsvariablen", "{{Datum.PlusMonate:6}}", "Beliebiger Monats-Offset (Zahl anpassbar)"),
        # Cloud & Kanzlei
        ("Cloud & Kanzlei", "{{Cloud.MandantURL}}", "Mandanten-Freigabelink der Akten-Cloud"),
        ("Cloud & Kanzlei", "{{Cloud.MandantPasswort}}", "Passwort für Mandanten-Cloudzugang"),
        ("Cloud & Kanzlei", "{{Cloud.NutzerAkteURL}}", "Kanzlei-Link zum Aktenordner in der Cloud"),
        ("Cloud & Kanzlei", "{{Cloud.BasisURL}}", "Basis-URL der Kanzlei-Cloud"),
        ("Cloud & Kanzlei", "{{Kanzlei.BasisPfad}}", "Effektives SokoIur-Netzverzeichnis"),
    ]
    return eintraege


_TOKEN_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.:+-]+)\s*\}\}")
_CURSOR_TOKEN_RE = re.compile(r"\{\{\s*(?:cursor|editor\.cursor)\s*\}\}", flags=re.IGNORECASE)
_CURSOR_SENTINEL = "[[SOKOIUR_CURSOR_TOKEN]]"



def formatierung_katalog_fuer_editor() -> list[tuple[str, str, str]]:
    """
    Liefert (Gruppe, Platzhalter, Beschreibung) fuer die Formatierungs-Syntax im Vorlagen-Editor.
    """
    return [
        ("Formatierung", "**Text**", "Fett formatieren"),
        ("Formatierung", "*Text*", "Kursiv formatieren"),
        ("Formatierung", "- Eintrag", "Ungeordnete Liste (Aufzählung)"),
        ("Formatierung", "1. Eintrag", "Geordnete Liste (Nummerierung)"),
    ]


_INLINE_MD_RE = re.compile(r"(\*\*[^*\n]+?\*\*|(?<!\*)\*[^*\n]+?\*(?!\*))")
_BULLET_LINE_RE = re.compile(r"^(?:[-*•])\s+(.*)$")
_ORDERED_LINE_RE = re.compile(r"^\d+[.)]\s+(.*)$")


def _hat_formatierungs_marker(text: str) -> bool:
    if not text:
        return False
    return bool(
        _INLINE_MD_RE.search(text)
        or _BULLET_LINE_RE.match(text)
        or _ORDERED_LINE_RE.match(text)
    )


def _fuege_formatierte_runs_ein(paragraph: Any, text: str, basis_run: Any | None = None) -> None:
    """
    Schreibt Text mit optionalen Inline-Markern (**fett**, *kursiv*) und \n-Umbruechen
    als echte Word-Runs in den Absatz.
    """
    segmente = _INLINE_MD_RE.split(text or "")
    for seg in segmente:
        if not seg:
            continue
        is_bold = False
        is_italic = False
        inhalt = seg
        if seg.startswith("**") and seg.endswith("**") and len(seg) > 4:
            is_bold = True
            inhalt = seg[2:-2]
        elif seg.startswith("*") and seg.endswith("*") and len(seg) > 2:
            is_italic = True
            inhalt = seg[1:-1]

        r = paragraph.add_run("")
        if basis_run is not None:
            _kopiere_run_formatierung(basis_run, r)
        if is_bold:
            r.bold = True
        if is_italic:
            r.italic = True
        if "\n" in inhalt:
            _setze_run_text_mit_umbruechen(r, inhalt)
        else:
            r.text = bereinige_xml_text(inhalt)


def _setze_listen_style_oder_xml(paragraph: Any, ordered: bool) -> bool:
    """
    Wendet echte Word-Listenformatierung (Aufzaehlung oder Nummerierung) auf einen Absatz an.
    Prueft zuerst vorhandene Dokument-Styles (inkl. deutscher Namen), und legt bei Bedarf
    echtes OOXML <w:numPr> in word/numbering.xml an, damit Word die Liste immer uebernimmt.
    """
    doc = getattr(paragraph, "part", None)
    doc = getattr(doc, "document", None) if doc is not None else None

    kandidaten = (
        ("List Number", "Nummerierte Liste", "Listennummerierung", "Numbered List")
        if ordered
        else ("List Bullet", "Listenpunkt", "Aufzählungszeichen", "Aufzaehlung", "Bulleted List")
    )

    if doc is not None:
        try:
            styles = doc.styles
            for name in kandidaten:
                if name in styles:
                    paragraph.style = styles[name]
                    # Sicherstellen, dass pPr numPr hat (falls Style im Template kein numPr enthaelt)
                    pPr = paragraph._p.get_or_add_pPr()
                    if pPr.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}numPr") is not None:
                        return True
                    break
        except Exception:
            pass

    # Fallback/Ergaenzung: echtes OOXML <w:numPr> ueber numbering.xml anlegen
    try:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        part = paragraph.part
        numbering_part = getattr(part, "numbering_part", None)
        if numbering_part is None:
            from docx.opc.constants import RELATIONSHIP_TYPE as RT
            from docx.oxml.parser import parse_xml
            from docx.parts.numbering import NumberingPart

            numbering_xml = (
                b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                b'<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                b'<w:abstractNum w:abstractNumId="0">'
                b'<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="\xef\x82\xb7"/><w:lvlJc w:val="left"/><w:rPr><w:rFonts w:ascii="Symbol" w:hAnsi="Symbol"/></w:rPr></w:lvl>'
                b'</w:abstractNum>'
                b'<w:abstractNum w:abstractNumId="1">'
                b'<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/><w:lvlJc w:val="left"/></w:lvl>'
                b'</w:abstractNum>'
                b'<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
                b'<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>'
                b'</w:numbering>'
            )
            numbering_part = NumberingPart.new()
            numbering_part._element = parse_xml(numbering_xml)
            part.relate_to(numbering_part, RT.NUMBERING)

        num_el = numbering_part.numbering_definitions._numbering
        abs_id = "1" if ordered else "0"
        num_id = "2" if ordered else "1"

        has_abs = any(
            el.get(qn("w:abstractNumId")) == abs_id
            for el in num_el.findall(qn("w:abstractNum"))
        )
        if not has_abs:
            abs_el = OxmlElement("w:abstractNum")
            abs_el.set(qn("w:abstractNumId"), abs_id)
            lvl_el = OxmlElement("w:lvl")
            lvl_el.set(qn("w:ilvl"), "0")
            start_el = OxmlElement("w:start")
            start_el.set(qn("w:val"), "1")
            fmt_el = OxmlElement("w:numFmt")
            fmt_el.set(qn("w:val"), "decimal" if ordered else "bullet")
            txt_el = OxmlElement("w:lvlText")
            txt_el.set(qn("w:val"), "%1." if ordered else "•")
            jc_el = OxmlElement("w:lvlJc")
            jc_el.set(qn("w:val"), "left")
            lvl_el.append(start_el)
            lvl_el.append(fmt_el)
            lvl_el.append(txt_el)
            lvl_el.append(jc_el)
            abs_el.append(lvl_el)
            num_el.insert(0, abs_el)

        has_num = any(
            el.get(qn("w:numId")) == num_id
            for el in num_el.findall(qn("w:num"))
        )
        if not has_num:
            num_def = OxmlElement("w:num")
            num_def.set(qn("w:numId"), num_id)
            abs_ref = OxmlElement("w:abstractNumId")
            abs_ref.set(qn("w:val"), abs_id)
            num_def.append(abs_ref)
            num_el.append(num_def)

        pPr = paragraph._p.get_or_add_pPr()
        for old_num in list(pPr.findall(qn("w:numPr"))):
            pPr.remove(old_num)
        numPr = OxmlElement("w:numPr")
        ilvl = OxmlElement("w:ilvl")
        ilvl.set(qn("w:val"), "0")
        numId_el = OxmlElement("w:numId")
        numId_el.set(qn("w:val"), num_id)
        numPr.append(ilvl)
        numPr.append(numId_el)
        pPr.append(numPr)
        return True
    except Exception:
        return False


def _wende_markdown_formatierung_auf_paragraph_an(paragraph: Any, text: str) -> bool:
    """
    Ueberfuehrt **fett**, *kursiv* sowie Listenpraefixe (- / * / • / 1. ) eines Absatzes
    in echte python-docx-Runs bzw. Word-Listenstile/OOXML-Nummerierung.
    """
    if not _hat_formatierungs_marker(text):
        return False

    basis_run = paragraph.runs[0] if paragraph.runs else None
    listen_text = text

    m_bullet = _BULLET_LINE_RE.match(text)
    m_ordered = _ORDERED_LINE_RE.match(text)
    if m_bullet:
        listen_text = m_bullet.group(1)
        if not _setze_listen_style_oder_xml(paragraph, ordered=False):
            listen_text = f"• {listen_text}"
    elif m_ordered:
        listen_text = m_ordered.group(1)
        if not _setze_listen_style_oder_xml(paragraph, ordered=True):
            listen_text = text

    p_el = paragraph._element
    for r in list(paragraph.runs):
        r_el = r._r
        if r_el.getparent() is p_el:
            p_el.remove(r_el)

    _fuege_formatierte_runs_ein(paragraph, listen_text, basis_run=basis_run)
    return True

def ersetze_variablen_im_text(
    text: str,
    variablen: dict[str, str],
    *,
    jetzt: datetime | None = None,
) -> str:
    if not text or ("{{" not in text and "###" not in text):
        return text

    heute = (jetzt or datetime.now()).date()
    lookup_ci = {k.lower(): v for k, v in variablen.items()}

    # Optionale Alt-Token-Kompatibilitaet (z. B. ###snr# aus RTF-Briefkoepfen)
    if "###" in text:
        snr_kennung = lookup_ci.get("akte.schreibenkennung", "")
        if snr_kennung:
            text = re.sub(r"###snr#", lambda _m, rep=snr_kennung: rep, text, flags=re.IGNORECASE)

    if "{{" not in text:
        return text

    def _repl(match: re.Match[str]) -> str:
        raw_key = match.group(1).strip()
        low_key = raw_key.lower()
        if low_key in ("cursor", "editor.cursor"):
            return ""
        if low_key in lookup_ci:
            return lookup_ci[low_key]

        # Dynamische Datums-Offsets: Datum.PlusTage:N, Datum.PlusWochen:N, Datum.PlusMonate:N
        m_tage = re.fullmatch(r"datum\.plustage:([+-]?\d+)", low_key)
        if m_tage:
            dt_res = heute + timedelta(days=int(m_tage.group(1)))
            return dt_res.strftime("%d.%m.%Y")

        m_wochen = re.fullmatch(r"datum\.pluswochen:([+-]?\d+)", low_key)
        if m_wochen:
            dt_res = heute + timedelta(weeks=int(m_wochen.group(1)))
            return dt_res.strftime("%d.%m.%Y")

        m_monate = re.fullmatch(r"datum\.plusmonate:([+-]?\d+)", low_key)
        if m_monate:
            dt_res = _addiere_monate(heute, int(m_monate.group(1)))
            return dt_res.strftime("%d.%m.%Y")

        return match.group(0)

    return _TOKEN_RE.sub(_repl, text)


def loese_vorlagen_vorgaben(
    vorlage: DocxVorlageMeta,
    variablen: dict[str, str],
    *,
    jetzt: datetime | None = None,
) -> tuple[str, str]:
    """
    Berechnet den aufgeloesten Ziel-Dateinamen (ohne .docx) sowie die Dateibemerkung
    aus den Vorlagen-Vorgaben (inkl. Variablenaufloesung).
    """
    ts = jetzt or datetime.now()
    roh_name = (vorlage.standard_dateiname or "").strip()
    if roh_name:
        aufgeloest_name = ersetze_variablen_im_text(roh_name, variablen, jetzt=ts).strip()
    else:
        aufgeloest_name = (vorlage.titel or Path(vorlage.dateiname).stem).strip()

    if aufgeloest_name.lower().endswith(".docx"):
        aufgeloest_name = aufgeloest_name[:-5].strip()
    if not aufgeloest_name:
        aufgeloest_name = (vorlage.titel or Path(vorlage.dateiname).stem or "Schreiben").strip()

    roh_bem = (vorlage.standard_bemerkung or "").strip()
    aufgeloest_bem = ersetze_variablen_im_text(roh_bem, variablen, jetzt=ts).strip() if roh_bem else ""
    return aufgeloest_name, aufgeloest_bem



_XML_UNGUELTIG_RE = re.compile(r"[^\x09\x0A\x0D\u0020-\uD7FF\uE000-\uFFFD]")


def bereinige_xml_text(text: str) -> str:
    """Entfernt NULL-Bytes und XML-1.0-unzulässige Steuerzeichen."""
    if not text:
        return ""
    return _XML_UNGUELTIG_RE.sub("", str(text))

def _setze_run_text_mit_umbruechen(run: Any, text: str) -> None:
    """Schreibt mehrzeiligen Text (mit \\n) als echte Word-Zeilenumbrueche (<w:br/>) in den Run."""
    zeilen = text.split("\n")
    run.text = bereinige_xml_text(zeilen[0])
    for extra_zeile in zeilen[1:]:
        run.add_break()
        if extra_zeile:
            run.add_text(bereinige_xml_text(extra_zeile))


def _entferne_bestehende_goback_bookmarks(doc_element: Any) -> None:
    """Entfernt vorhandene _GoBack-Textmarken im Dokument, damit Word beim Oeffnen nur die Cursor-Position nutzt."""
    from docx.oxml.ns import qn

    if doc_element is None:
        return
    ids_zum_entfernen: set[str] = set()
    for bm_start in list(doc_element.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}bookmarkStart")):
        if (bm_start.get(qn("w:name")) or "") == "_GoBack":
            bm_id = bm_start.get(qn("w:id"))
            if bm_id is not None:
                ids_zum_entfernen.add(str(bm_id))
            parent = bm_start.getparent()
            if parent is not None:
                parent.remove(bm_start)
    if ids_zum_entfernen:
        for bm_end in list(doc_element.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}bookmarkEnd")):
            if str(bm_end.get(qn("w:id")) or "") in ids_zum_entfernen:
                parent = bm_end.getparent()
                if parent is not None:
                    parent.remove(bm_end)


def _fuege_cursor_bookmark_in_paragraph_ein(paragraph: Any, bookmark_id: int) -> None:
    """
    Setzt an die Position des Cursor-Platzhalters:
    1. Die interne Word-Textmarke _GoBack (w:id="0"), damit Word beim Oeffnen direkt dort startet.
    2. Die SokoIur-Textmarke (SokoIur_Cursor) fuer den COM-Fallback.
    """
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    p_el = paragraph._element
    runs = list(paragraph.runs)
    for r in runs:
        t_val = r.text or ""
        if _CURSOR_SENTINEL in t_val:
            vorher, nachher = t_val.split(_CURSOR_SENTINEL, 1)
            nachher = nachher.replace(_CURSOR_SENTINEL, "")
            r_el = r._r

            # Vorher-Text in aktuellen Run
            if "\n" in vorher:
                r.text = ""
                _setze_run_text_mit_umbruechen(r, vorher)
            else:
                r.text = vorher

            # 1. Interne Word-Textmarke _GoBack (id=0, falls nicht durch anderes Bookmark belegt)
            goback_id = "0" if bookmark_id != 0 else str(bookmark_id + 1)
            goback_start = OxmlElement("w:bookmarkStart")
            goback_start.set(qn("w:id"), goback_id)
            goback_start.set(qn("w:name"), "_GoBack")

            goback_end = OxmlElement("w:bookmarkEnd")
            goback_end.set(qn("w:id"), goback_id)

            # 2. SokoIur_Cursor-Textmarke
            bm_start = OxmlElement("w:bookmarkStart")
            bm_start.set(qn("w:id"), str(bookmark_id))
            bm_start.set(qn("w:name"), CURSOR_BOOKMARK_NAME)

            bm_end = OxmlElement("w:bookmarkEnd")
            bm_end.set(qn("w:id"), str(bookmark_id))

            r_el.addnext(bm_end)
            r_el.addnext(bm_start)
            r_el.addnext(goback_end)
            r_el.addnext(goback_start)

            # Nachher-Text als eigener Run nach den Bookmarks
            if nachher:
                run_after = paragraph.add_run("")
                r_after_el = run_after._r
                bm_end.addnext(r_after_el)
                if "\n" in nachher:
                    _setze_run_text_mit_umbruechen(run_after, nachher)
                else:
                    run_after.text = nachher
            return

    # Fallback: Falls kein Run vorhanden war, Bookmarks an Absatz-Ende anhaengen
    goback_id = "0" if bookmark_id != 0 else str(bookmark_id + 1)
    goback_start = OxmlElement("w:bookmarkStart")
    goback_start.set(qn("w:id"), goback_id)
    goback_start.set(qn("w:name"), "_GoBack")
    goback_end = OxmlElement("w:bookmarkEnd")
    goback_end.set(qn("w:id"), goback_id)

    bm_start = OxmlElement("w:bookmarkStart")
    bm_start.set(qn("w:id"), str(bookmark_id))
    bm_start.set(qn("w:name"), CURSOR_BOOKMARK_NAME)
    bm_end = OxmlElement("w:bookmarkEnd")
    bm_end.set(qn("w:id"), str(bookmark_id))

    p_el.append(goback_start)
    p_el.append(goback_end)
    p_el.append(bm_start)
    p_el.append(bm_end)


def _ersetze_in_paragraph_runs(
    paragraph: Any,
    variablen: dict[str, str],
    jetzt: datetime,
    cursor_state: dict[str, Any] | None = None,
) -> None:
    runs = list(paragraph.runs)
    if not runs:
        raw_p = paragraph.text or ""
        if "{{" not in raw_p and "###" not in raw_p:
            return
        hat_cursor = bool(_CURSOR_TOKEN_RE.search(raw_p))
        tmp_txt = _CURSOR_TOKEN_RE.sub(_CURSOR_SENTINEL, raw_p) if hat_cursor else raw_p
        replaced = ersetze_variablen_im_text(tmp_txt, variablen, jetzt=jetzt)
        if hat_cursor:
            paragraph.text = ""
            r_new = paragraph.add_run(replaced)
            if cursor_state is not None and not cursor_state.get("gesetzt"):
                cursor_state["gesetzt"] = True
                _fuege_cursor_bookmark_in_paragraph_ein(paragraph, int(cursor_state.get("next_id", 9001)))
            else:
                r_new.text = replaced.replace(_CURSOR_SENTINEL, "")
        else:
            paragraph.text = bereinige_xml_text(replaced)
        return

    full_text = "".join(r.text for r in runs)
    if "{{" not in full_text and "###" not in full_text:
        if _hat_formatierungs_marker(full_text):
            _wende_markdown_formatierung_auf_paragraph_an(paragraph, full_text)
        return

    hat_cursor = bool(_CURSOR_TOKEN_RE.search(full_text))
    if hat_cursor:
        # Erstes {{Cursor}} mit Sentinel markieren, evtl. weitere entfernen
        def _mark_first_cursor(m: re.Match[str], seen: list[bool] = [False]) -> str:
            if not seen[0]:
                seen[0] = True
                return _CURSOR_SENTINEL
            return ""
        work_text = _CURSOR_TOKEN_RE.sub(_mark_first_cursor, full_text)
    else:
        work_text = full_text

    replaced_text = ersetze_variablen_im_text(work_text, variablen, jetzt=jetzt)
    if replaced_text == full_text and _CURSOR_SENTINEL not in replaced_text:
        return

    for r in runs[1:]:
        r.text = ""

    if _CURSOR_SENTINEL in replaced_text:
        if cursor_state is not None and not cursor_state.get("gesetzt"):
            cursor_state["gesetzt"] = True
            runs[0].text = bereinige_xml_text(replaced_text)
            _fuege_cursor_bookmark_in_paragraph_ein(paragraph, int(cursor_state.get("next_id", 9001)))
            return
        replaced_text = replaced_text.replace(_CURSOR_SENTINEL, "")

    if _hat_formatierungs_marker(replaced_text):
        _wende_markdown_formatierung_auf_paragraph_an(paragraph, replaced_text)
    elif "\n" in replaced_text:
        runs[0].text = ""
        _setze_run_text_mit_umbruechen(runs[0], replaced_text)
    else:
        runs[0].text = bereinige_xml_text(replaced_text)


def _ersetze_in_table(
    table: Any,
    variablen: dict[str, str],
    jetzt: datetime,
    cursor_state: dict[str, Any] | None = None,
) -> None:
    for row in table.rows:
        for cell in row.cells:
            for p in cell.paragraphs:
                _ersetze_in_paragraph_runs(p, variablen, jetzt, cursor_state=cursor_state)
            for sub_tbl in cell.tables:
                _ersetze_in_table(sub_tbl, variablen, jetzt, cursor_state=cursor_state)


def _naechste_bookmark_id(doc: Any) -> int:
    max_id = 9000
    for bm in doc.element.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}bookmarkStart"):
        raw_id = bm.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}id") or bm.get("id") or ""
        if str(raw_id).isdigit():
            max_id = max(max_id, int(raw_id))
    return max_id + 1


def erzeuge_docx_aus_vorlage(
    vorlage_pfad: Path,
    ziel_pfad: Path,
    variablen: dict[str, str],
    *,
    jetzt: datetime | None = None,
) -> Path:
    ok, msg = pruefe_python_docx_verfuegbar()
    if not ok:
        raise RuntimeError(msg)
    from docx import Document

    if not vorlage_pfad.exists() or not vorlage_pfad.is_file():
        raise FileNotFoundError(f"DOCX-Vorlage nicht gefunden: {vorlage_pfad}")

    ts = jetzt or datetime.now()
    doc = Document(str(vorlage_pfad))
    cursor_state: dict[str, Any] = {
        "gesetzt": False,
        "next_id": _naechste_bookmark_id(doc),
    }
    hat_cursor_im_doc = any(_CURSOR_TOKEN_RE.search(p.text or "") for p in doc.paragraphs) or any(
        _CURSOR_TOKEN_RE.search(p.text or "") for p in _iter_txbx_paragraphs_from_xml(doc.element.body)
    )
    if hat_cursor_im_doc:
        _entferne_bestehende_goback_bookmarks(doc.element)
        for sec in doc.sections:
            for hdr_ftr in (
                sec.header,
                sec.first_page_header,
                sec.even_page_header,
                sec.footer,
                sec.first_page_footer,
                sec.even_page_footer,
            ):
                if hdr_ftr is not None:
                    _entferne_bestehende_goback_bookmarks(hdr_ftr._element)

    # 1. Hauptdokument: Absaetze, Tabellen und Textboxen (<w:txbxContent>)
    for p in doc.paragraphs:
        _ersetze_in_paragraph_runs(p, variablen, ts, cursor_state=cursor_state)
    for tbl in doc.tables:
        _ersetze_in_table(tbl, variablen, ts, cursor_state=cursor_state)
    for txbx_p in _iter_txbx_paragraphs_from_xml(doc.element.body):
        _ersetze_in_paragraph_runs(txbx_p, variablen, ts, cursor_state=cursor_state)

    # 2. Kopf- und Fusszeilen: Absaetze, Tabellen und Textboxen (<w:txbxContent>)
    for sec in doc.sections:
        for hdr_ftr in (
            sec.header,
            sec.first_page_header,
            sec.even_page_header,
            sec.footer,
            sec.first_page_footer,
            sec.even_page_footer,
        ):
            if hdr_ftr is None:
                continue
            for p in hdr_ftr.paragraphs:
                _ersetze_in_paragraph_runs(p, variablen, ts, cursor_state=cursor_state)
            for tbl in hdr_ftr.tables:
                _ersetze_in_table(tbl, variablen, ts, cursor_state=cursor_state)
            for txbx_p in _iter_txbx_paragraphs_from_xml(hdr_ftr._element):
                _ersetze_in_paragraph_runs(txbx_p, variablen, ts, cursor_state=cursor_state)

    ziel_pfad.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".docx", dir=str(ziel_pfad.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        doc.save(str(tmp_path))
        os.replace(tmp_path, ziel_pfad)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return ziel_pfad


def _kopiere_run_formatierung(quell_run: Any, ziel_run: Any) -> None:
    """Uebertraegt Schriftart, Groesse, Farbe und Auszeichnungen eines Runs auf einen Ziel-Run."""
    try:
        ziel_run.bold = quell_run.bold
        ziel_run.italic = quell_run.italic
        ziel_run.underline = quell_run.underline
        if quell_run.font is not None and ziel_run.font is not None:
            if quell_run.font.name:
                ziel_run.font.name = quell_run.font.name
            if quell_run.font.size is not None:
                ziel_run.font.size = quell_run.font.size
            if quell_run.font.color is not None and quell_run.font.color.rgb is not None:
                ziel_run.font.color.rgb = quell_run.font.color.rgb
    except Exception:
        pass


def erzeuge_docx_mit_briefkopf(
    vorlage_pfad: Path,
    ziel_pfad: Path,
    variablen: dict[str, str],
    *,
    briefkopf_pfad: Path | None = None,
    jetzt: datetime | None = None,
) -> Path:
    """
    Erzeugt eine Zieldatei aus einer .docx-Vorlage:
    - Ist `briefkopf_pfad` None (kein Briefbogen/Briefkopf ausgewaehlt), wird die Vorlage
      unveraendert als Basis verwendet (inkl. aller Schriften, Formatierungen, Seitenraender,
      Kopf- und Fusszeilen) und es werden ausschliesslich die Variablen ersetzt.
    - Ist ein gueltiger `briefkopf_pfad` angegeben, wird dieser Briefkopf als Basis genutzt,
      der Inhalt der Vorlage angehaengt und alle Variablen ersetzt.
    """
    ok, msg = pruefe_python_docx_verfuegbar()
    if not ok:
        raise RuntimeError(msg)
    if not vorlage_pfad.exists() or not vorlage_pfad.is_file():
        raise FileNotFoundError(f"DOCX-Vorlage nicht gefunden: {vorlage_pfad}")

    # Kein Briefbogen ausgewaehlt -> Vorlage 1:1 uebernehmen (Schriften, Kopf- und Fusszeile bleiben exakt erhalten)
    if briefkopf_pfad is None or not briefkopf_pfad.exists() or not briefkopf_pfad.is_file():
        return erzeuge_docx_aus_vorlage(vorlage_pfad, ziel_pfad, variablen, jetzt=jetzt)

    from docx import Document

    ziel_pfad.parent.mkdir(parents=True, exist_ok=True)
    fd_b, tmp_b = tempfile.mkstemp(prefix=".tmp_bk_", suffix=".docx", dir=str(ziel_pfad.parent))
    os.close(fd_b)
    tmp_bk_path = Path(tmp_b)
    try:
        shutil.copy2(str(briefkopf_pfad), str(tmp_bk_path))
        doc_merged = Document(str(tmp_bk_path))
        doc_tpl = Document(str(vorlage_pfad))
        for p in doc_tpl.paragraphs:
            p_new = doc_merged.add_paragraph()
            p_new.paragraph_format.alignment = p.paragraph_format.alignment
            for r in p.runs:
                r_new = p_new.add_run(r.text)
                _kopiere_run_formatierung(r, r_new)
        doc_merged.save(str(tmp_bk_path))
        return erzeuge_docx_aus_vorlage(tmp_bk_path, ziel_pfad, variablen, jetzt=jetzt)
    finally:
        try:
            if tmp_bk_path.exists():
                tmp_bk_path.unlink()
        except OSError:
            pass


def oeffne_docx_und_springe_zu_cursor(ziel_pfad: Path) -> None:
    """
    Oeffnet die erzeugte .docx-Datei und setzt den Cursor in Microsoft Word (falls installiert)
    direkt auf die Textmarke 'SokoIur_Cursor' (erzeugt aus {{Cursor}}) im Haupttextbereich.
    Faellt auf os.startfile zurueck, wenn kein Word installiert ist.
    """
    pfad = Path(ziel_pfad).resolve()
    if platform.system() != "Windows":
        return

    # Immer zuerst regulaer ueber Windows oeffnen, damit jedes Standardprogramm startet
    os.startfile(str(pfad))  # type: ignore[attr-defined]

    # Falls Word aktiv/installiert ist, per asynchronem PowerShell-COM-Befehl in den Haupttext springen
    ps_script = (
        "$ErrorActionPreference = 'SilentlyContinue'; "
        f"$target = '{str(pfad).replace(chr(39), chr(39)*2)}'; "
        f"$bm = '{CURSOR_BOOKMARK_NAME}'; "
        "for ($i = 0; $i -lt 35; $i++) { "
        "  Start-Sleep -Milliseconds 200; "
        "  $word = [Runtime.InteropServices.Marshal]::GetActiveObject('Word.Application'); "
        "  if ($word -ne $null) { "
        "    foreach ($d in $word.Documents) { "
        "      if ($d.FullName -ieq $target) { "
        "        $d.Activate(); "
        "        if ($word.ActiveWindow.View.SeekView -ne 0) { $word.ActiveWindow.View.SeekView = 0; } "
        "        if ($d.Bookmarks.Exists($bm)) { "
        "          $rng = $d.Bookmarks.Item($bm).Range; "
        "          if ($rng.StoryType -eq 1) { "
        "            $rng.Select(); "
        "            $word.Selection.Collapse(1); "
        "          } "
        "        } elseif ($d.Bookmarks.Exists('_GoBack')) { "
        "          $rng = $d.Bookmarks.Item('_GoBack').Range; "
        "          if ($rng.StoryType -eq 1) { "
        "            $rng.Select(); "
        "            $word.Selection.Collapse(1); "
        "          } "
        "        } "
        "        $word.Activate(); "
        "        exit 0; "
        "      } "
        "    } "
        "  } "
        "}"
    )
    creationflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    try:
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
    except Exception:
        pass
