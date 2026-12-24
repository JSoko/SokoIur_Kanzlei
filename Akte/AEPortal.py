import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from collections import deque
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from urllib.parse import parse_qs, unquote, urlparse

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

_SI_ROOT = Path(__file__).resolve().parent.parent
if _SI_ROOT.exists() and str(_SI_ROOT) not in sys.path:
    sys.path.insert(0, str(_SI_ROOT))

from si_core import (
    GERICHT_ERSETZUNGEN,
    SiuManager,
    WINDOWS_RESERVIERTE_NAMEN,
    WINDOWS_VERBOTENE_ZEICHEN,
    berechne_verzeichnis_groesse_mb,
    bereinige_download_dateinamen,
    bilde_stabilen_akten_schluessel,
    ermittle_siu_datei_pfad,
    extrahiere_dateinamen_aus_header,
    formatiere_download_datum,
    kuerze_gericht_bezeichnung,
    lese_akte_version,
    lese_rubrum_aus_siu,
    naechster_freier_dateiname_nummer,
    naechster_freier_dateiname_zeitstempel,
    normalisiere_bekannte_akten,
    parse_und_normalisiere_az,
    sanitize_filename,
    teile_az_in_felder,
)
from si_core.portal_io import klemme_geometrie_in_arbeitsbereich

PORTAL_URL = "https://www.akteneinsichtsportal.de/web/guest/aktenuebersicht"
PROGRAMMTITEL = "SokoIur AEPortal"
ICON_DATEINAME = "AEPortal.ico"
AKTE_EXE_NAME = "Aktes.exe"

SPALTEN_CONFIG = (
    ("erledigt", "✓", 45),
    ("stand", "Stand", 95),
    ("downloaddatum", "Download", 95),
    ("aktenzeichen", "Aktenzeichen", 175),
    ("gericht", "Behörde", 220),
    ("dateien", "Dateien", 85),
    ("mb", "MB", 75),
    ("az", "AZ", 135),
    ("rubrum", "Rubrum", 200),
    ("bemerkung", "Bemerkung", 200),
)


def finde_icon_pfad() -> Path | None:
    kandidaten: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        kandidaten.append(Path(meipass) / ICON_DATEINAME)
    if getattr(sys, "frozen", False):
        kandidaten.append(Path(sys.executable).resolve().parent / ICON_DATEINAME)
    kandidaten.extend([
        Path(__file__).resolve().parent / ICON_DATEINAME,
        Path.cwd() / ICON_DATEINAME,
    ])
    for p in kandidaten:
        if p.exists() and p.is_file():
            return p
    return None


def finde_hilfe_html_pfad() -> Path | None:
    rel_pfad = Path("html") / "SokoIur_Akte_Hilfe.html"
    kandidaten: list[Path] = []

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        kandidaten.extend([
            Path(meipass) / rel_pfad,
            Path(meipass) / "SokoIur_Akte_Hilfe.html",
        ])

    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        kandidaten.extend([
            exe_dir / "_internal" / rel_pfad,
            exe_dir / "_internal" / "SokoIur_Akte_Hilfe.html",
            exe_dir / rel_pfad,
            exe_dir.parent / rel_pfad,
            exe_dir.parent / "_internal" / rel_pfad,
        ])

    script_dir = Path(__file__).resolve().parent
    kandidaten.extend([
        script_dir / rel_pfad,
        script_dir / "SokoIur_Akte_Hilfe.html",
        Path.cwd() / rel_pfad,
    ])

    for p in kandidaten:
        try:
            if p.exists() and p.is_file():
                return p.resolve()
        except OSError:
            continue
    return None


class Tooltip:
    """Zuverlässiger Hover-Tooltip für Tkinter-Widgets."""

    def __init__(self, widget: tk.Misc, text: str, delay_ms: int = 300):
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip_win: tk.Toplevel | None = None

        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        try:
            self._after_id = self.widget.after(self.delay_ms, self._show)
        except tk.TclError:
            self._after_id = None

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _show(self, _event=None) -> None:
        if self._tip_win is not None:
            return
        try:
            if not self.widget.winfo_exists():
                return
            x = self.widget.winfo_rootx() + 8
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        except tk.TclError:
            return

        try:
            tip = tk.Toplevel(self.widget)
            self._tip_win = tip
            tip.wm_overrideredirect(True)
            try:
                tip.wm_attributes("-topmost", True)
            except tk.TclError:
                pass

            label = tk.Label(
                tip,
                text=self.text,
                justify=tk.LEFT,
                background="#ffffe0",
                foreground="#111111",
                relief=tk.SOLID,
                borderwidth=1,
                padx=6,
                pady=3,
            )
            label.pack()
            tip.update_idletasks()
            tip.wm_geometry(f"+{x}+{y}")
        except tk.TclError:
            self._hide()

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except tk.TclError:
                pass
            self._tip_win = None


def get_lokaler_app_ordner() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return (Path(appdata) / "AEPortal").resolve()
    return (Path.home() / "AppData" / "Roaming" / "AEPortal").resolve()


LOKAL_APP_DIR = get_lokaler_app_ordner()
LOKAL_KONFIG_FILE = LOKAL_APP_DIR / "konfiguration.json"
LOKAL_LOG_FILE = LOKAL_APP_DIR / "letzte_aktionen.log"
LOKAL_BROWSER_PROFIL = LOKAL_APP_DIR / "browser_profil"
DEFAULT_FREIGABE_DIR = LOKAL_APP_DIR / "freigabe_daten"


def _konfiguriere_playwright_browser_pfad(aktionen_log: "AktionenLog") -> None:
    """
    Setzt PLAYWRIGHT_BROWSERS_PATH deterministisch, falls noch nicht gesetzt,
    damit Chromium über den Installer (ProgramData) oder AppData/LocalAppData gefunden wird.
    """
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        aktionen_log.hinzufuegen(
            f"Verwende PLAYWRIGHT_BROWSERS_PATH={os.environ['PLAYWRIGHT_BROWSERS_PATH']}"
        )
        return

    kandidaten_browser_dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        kandidaten_browser_dirs.extend([
            exe_dir / "_internal" / "playwright" / "driver" / "package" / ".local-browsers",
            exe_dir / "ms-playwright",
        ])

    programdata = os.environ.get("PROGRAMDATA")
    if programdata:
        kandidaten_browser_dirs.append(Path(programdata) / "AEPortal" / "ms-playwright")

    kandidaten_browser_dirs.append(LOKAL_APP_DIR / "ms-playwright")

    localappdata = os.environ.get("LOCALAPPDATA")
    if localappdata:
        kandidaten_browser_dirs.append(Path(localappdata) / "ms-playwright")
    else:
        kandidaten_browser_dirs.append(Path.home() / "AppData" / "Local" / "ms-playwright")

    for cand in kandidaten_browser_dirs:
        try:
            if cand.exists() and any(cand.glob("chromium-*")):
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(cand)
                aktionen_log.hinzufuegen(f"Playwright-Browserordner gefunden: {cand}")
                return
        except OSError:
            continue

    ziel_dir = LOKAL_APP_DIR / "ms-playwright"
    try:
        ziel_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(ziel_dir)
    aktionen_log.hinzufuegen(f"Playwright-Browserordner gesetzt auf: {ziel_dir}")


def ermittle_aktes_exe_pfad(
    programm_pfad_str: str | None,
    siu: SiuManager | None = None,
) -> Path | None:
    """Prüft expliziten Pfad aus AEPortal-Konfig und fällt sonst auf SiuManager zurück."""
    roh = (programm_pfad_str or "").strip()
    if roh:
        pfad = Path(roh).expanduser()
        if pfad.is_file() and pfad.name.lower() == AKTE_EXE_NAME.lower():
            exe = pfad
        else:
            exe = pfad / AKTE_EXE_NAME
        try:
            if exe.exists() and exe.is_file():
                return exe.resolve()
        except OSError:
            pass

    mgr = siu if siu is not None else SiuManager()
    for name in ("aktes.exe", "Aktes.exe"):
        for basis in (mgr.pfad_prog, mgr.pfad_netz, mgr.pfad_lokal):
            if not basis or str(basis) == ".":
                continue
            cand = basis / name
            try:
                if cand.exists() and cand.is_file():
                    return cand.resolve()
            except OSError:
                continue

    if getattr(sys, "frozen", False):
        parent_cand = Path(sys.executable).resolve().parent / "aktes.exe"
        try:
            if parent_cand.exists() and parent_cand.is_file():
                return parent_cand.resolve()
        except OSError:
            pass

    return None


class AktionenLog:
    """Merkt sich die letzten Aktionen, schreibt ins Log und aktualisiert die Fußzeile."""

    def __init__(self, log_datei: Path, max_eintraege: int = 200):
        self.eintraege: deque[str] = deque(maxlen=max_eintraege)
        self.log_datei = log_datei
        self.fuesszeile_callback = None

    def set_fuesszeile_callback(self, callback) -> None:
        self.fuesszeile_callback = callback

    def hinzufuegen(self, text: str) -> None:
        zeitstempel = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        zeile = f"[{zeitstempel}] {text}"
        self.eintraege.append(zeile)
        print(text)
        if self.fuesszeile_callback:
            try:
                self.fuesszeile_callback(text)
            except Exception:
                pass
        try:
            self.log_datei.parent.mkdir(parents=True, exist_ok=True)
            with self.log_datei.open("a", encoding="utf-8") as f:
                f.write(zeile + "\n")
        except OSError:
            pass

    def alle_zeilen(self) -> str:
        return "\n".join(self.eintraege) if self.eintraege else "Noch keine Aktionen protokolliert."


def baue_freigabe_pfade(freigabe_pfad: Path) -> dict[str, Path]:
    freigabe = freigabe_pfad.expanduser()
    return {
        "freigabe": freigabe,
        "downloads": freigabe / "downloads_akten",
        "bekannte_akten": freigabe / "bekannte_akten.json",
    }


def standard_spaltenbreiten() -> dict[str, int]:
    return {col_id: breite for col_id, _, breite in SPALTEN_CONFIG}


def standard_konfiguration(freigabe_pfad: Path) -> dict:
    return {
        "freigabe_pfad": str(freigabe_pfad),
        "aktengrundpfad": "",
        "sokolur_akte_pfad": "",
        "letzter_kopierpfad": "",
        "auto_download": True,
        "download_pdf": True,
        "download_zip": True,
        "schrift": {
            "familie": "TkDefaultFont",
            "groesse": 9,
        },
        "spaltenbreiten": standard_spaltenbreiten(),
        "fenster": {
            "hauptfenster": {"x": None, "y": None, "breite": 1340, "hoehe": 480},
            "infobox": {"x": None, "y": None, "breite": 680, "hoehe": 360},
            "browser": {"x": None, "y": None, "breite": 1280, "hoehe": 860},
        },
    }


def lade_lokale_konfiguration(aktionen_log: AktionenLog) -> dict:
    konfig = standard_konfiguration(DEFAULT_FREIGABE_DIR)
    if LOKAL_KONFIG_FILE.exists():
        try:
            geladen = json.loads(LOKAL_KONFIG_FILE.read_text(encoding="utf-8"))
            if geladen.get("freigabe_pfad"):
                konfig["freigabe_pfad"] = str(geladen["freigabe_pfad"])
            if "aktengrundpfad" in geladen and geladen["aktengrundpfad"] is not None:
                konfig["aktengrundpfad"] = str(geladen["aktengrundpfad"])
            if "sokolur_akte_pfad" in geladen and geladen["sokolur_akte_pfad"] is not None:
                konfig["sokolur_akte_pfad"] = str(geladen["sokolur_akte_pfad"])
            if "letzter_kopierpfad" in geladen and geladen["letzter_kopierpfad"] is not None:
                konfig["letzter_kopierpfad"] = str(geladen["letzter_kopierpfad"])
            for k in ("auto_download", "download_pdf", "download_zip"):
                if k in geladen:
                    konfig[k] = bool(geladen[k])
            if isinstance(geladen.get("schrift"), dict):
                if geladen["schrift"].get("familie"):
                    konfig["schrift"]["familie"] = str(geladen["schrift"]["familie"])
                if isinstance(geladen["schrift"].get("groesse"), (int, float)):
                    konfig["schrift"]["groesse"] = max(7, min(24, int(geladen["schrift"]["groesse"])))
            if isinstance(geladen.get("spaltenbreiten"), dict):
                for col_id, wert in geladen["spaltenbreiten"].items():
                    if col_id in konfig["spaltenbreiten"] and isinstance(wert, (int, float)):
                        konfig["spaltenbreiten"][col_id] = max(35, int(wert))
            if isinstance(geladen.get("fenster"), dict):
                for fenster_key in ("hauptfenster", "infobox", "browser"):
                    if isinstance(geladen["fenster"].get(fenster_key), dict):
                        konfig["fenster"][fenster_key].update(geladen["fenster"][fenster_key])
        except Exception as exc:
            aktionen_log.hinzufuegen(f"Warnung: Lokale Konfigurationsdatei konnte nicht gelesen werden ({exc}).")
    return konfig


def speichere_lokale_konfiguration(konfig: dict, aktionen_log: AktionenLog | None = None) -> None:
    LOKAL_APP_DIR.mkdir(parents=True, exist_ok=True)
    LOKAL_KONFIG_FILE.write_text(
        json.dumps(konfig, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    if aktionen_log:
        aktionen_log.hinzufuegen(f"Lokale Konfiguration gespeichert unter: {LOKAL_KONFIG_FILE}")


def _entferne_schreibschutz_und_loesche(func, pfad, exc_info):
    try:
        os.chmod(pfad, stat.S_IWRITE)
        func(pfad)
    except Exception:
        pass


def lade_bekannte_akten(pfad: Path, aktionen_log: AktionenLog) -> dict:
    if pfad.exists():
        try:
            rohdaten = json.loads(pfad.read_text(encoding="utf-8"))
            normalisiert, geaendert = normalisiere_bekannte_akten(rohdaten)
            if geaendert:
                speichere_bekannte_akten(pfad, normalisiert, aktionen_log)
            return normalisiert
        except Exception as exc:
            aktionen_log.hinzufuegen(f"Warnung: '{pfad}' konnte nicht gelesen werden ({exc}).")
            return {}
    return {}


def speichere_bekannte_akten(pfad: Path, daten: dict, aktionen_log: AktionenLog) -> None:
    try:
        pfad.parent.mkdir(parents=True, exist_ok=True)
        pfad.write_text(
            json.dumps(daten, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError as exc:
        aktionen_log.hinzufuegen(f"Fehler beim Speichern von '{pfad}': {exc}")


def ermittle_zielordner(downloads_root: Path, aktenzeichen: str, stand_der_akte: str) -> Path:
    ordner_name = sanitize_filename(f"{aktenzeichen}_Stand_{stand_der_akte}")
    return downloads_root / ordner_name


def pruefe_ob_akte_download_braucht(
    akte: dict,
    vorhandener_eintrag: dict | None,
    downloads_root: Path,
    konfig: dict,
) -> tuple[bool, str]:
    if not vorhandener_eintrag:
        return True, "neu"

    if not konfig.get("auto_download", True):
        return False, "bekannt"

    erwartete_ordner = ermittle_zielordner(
        downloads_root,
        akte["aktenzeichen"],
        akte["stand_der_akte"],
    )

    gespeicherte_dateien = vorhandener_eintrag.get("dateien") or {}
    soll_pdf = bool(konfig.get("download_pdf", True) and akte.get("pdf_url"))
    soll_zip = bool(konfig.get("download_zip", True) and akte.get("zip_url"))

    if not soll_pdf and not soll_zip:
        return False, "bekannt"

    if not erwartete_ordner.exists() or not erwartete_ordner.is_dir():
        return True, "ordner_fehlt"

    if soll_pdf:
        pdf_pfad = gespeicherte_dateien.get("pdf")
        if not pdf_pfad or not Path(pdf_pfad).exists():
            return True, "pdf_fehlt"

    if soll_zip:
        zip_pfad = gespeicherte_dateien.get("zip")
        if not zip_pfad or not Path(zip_pfad).exists():
            return True, "zip_fehlt"

    try:
        hat_datei = any(p.is_file() for p in erwartete_ordner.iterdir())
    except OSError:
        hat_datei = False

    if not hat_datei:
        return True, "dateien_fehlen"

    return False, "bekannt"


def oeffne_datei_mit_standardprogramm(datei_pfad: Path, aktionen_log: AktionenLog) -> None:
    ziel = datei_pfad.expanduser()
    try:
        system = platform.system()
        if system == "Windows":
            os.startfile(str(ziel))  # type: ignore[attr-defined]
        elif system == "Darwin":
            subprocess.Popen(["open", str(ziel)])
        else:
            subprocess.Popen(["xdg-open", str(ziel)])
        aktionen_log.hinzufuegen(f"Datei geöffnet: {ziel}")
    except Exception as exc:
        aktionen_log.hinzufuegen(f"Fehler beim Öffnen der Datei '{ziel}': {exc}")


def oeffne_ordner_im_explorer(ordner_pfad: Path, aktionen_log: AktionenLog) -> None:
    ziel = ordner_pfad.expanduser()
    try:
        ziel.mkdir(parents=True, exist_ok=True)
        system = platform.system()
        if system == "Windows":
            os.startfile(str(ziel))  # type: ignore[attr-defined]
        elif system == "Darwin":
            subprocess.Popen(["open", str(ziel)])
        else:
            subprocess.Popen(["xdg-open", str(ziel)])
        aktionen_log.hinzufuegen(f"Ordner im Explorer geöffnet: {ziel}")
    except Exception as exc:
        aktionen_log.hinzufuegen(f"Fehler beim Öffnen des Ordners '{ziel}': {exc}")


def parse_akten_tabelle(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    container = soup.find(
        id="_akteneinsicht_WAR_akteneinsichtportlet_excerptMetaContainersSearchContainerSearchContainer"
    )
    if not container:
        return []

    akten = []
    for tr in container.select("tbody.table-data > tr"):
        if "lfr-template" in (tr.get("class") or []):
            continue

        tds = tr.find_all("td", recursive=False)
        if len(tds) < 8:
            continue

        detail_link_el = tds[0].find("a", href=True)
        aktenzeichen = (
            detail_link_el.get_text(" ", strip=True)
            if detail_link_el
            else tds[0].get_text(" ", strip=True)
        )
        detail_url = detail_link_el["href"] if detail_link_el else ""

        xjusticedetail_id = ""
        if detail_url:
            qs = parse_qs(urlparse(detail_url).query)
            xjusticedetail_id = qs.get(
                "_akteneinsicht_WAR_akteneinsichtportlet_xjusticedetailId", [""]
            )[0]

        hauptakte = tds[1].get_text(" ", strip=True)
        gericht = kuerze_gericht_bezeichnung(tds[2].get_text(" ", strip=True))
        kurzrubrum = tds[3].get_text(" ", strip=True)
        stand_der_akte = tds[4].get_text(" ", strip=True)
        abrufbar_bis = tds[5].get_text(" ", strip=True)

        pdf_link_el = tds[6].find("a", href=True)
        zip_link_el = tds[7].find("a", href=True)

        akte_key = bilde_stabilen_akten_schluessel(aktenzeichen, stand_der_akte, gericht)

        akten.append({
            "key": akte_key,
            "xjusticedetail_id": xjusticedetail_id,
            "aktenzeichen": aktenzeichen,
            "hauptakte": hauptakte,
            "gericht": gericht,
            "kurzrubrum": kurzrubrum,
            "stand_der_akte": stand_der_akte,
            "abrufbar_bis": abrufbar_bis,
            "pdf_url": pdf_link_el["href"] if pdf_link_el else None,
            "zip_url": zip_link_el["href"] if zip_link_el else None,
        })

    return akten


def lade_datei_ueber_browser_klick(
    page,
    link_selector: str,
    fallback_url: str | None,
    zielordner: Path,
    basisname: str,
    erwartete_endung: str,
    aktionen_log: AktionenLog,
) -> Path | None:
    """Klickt den Download-Link im Browser und speichert den Download über expect_download."""
    zielordner.mkdir(parents=True, exist_ok=True)
    locator = page.locator(link_selector).first

    if locator.count() > 0:
        try:
            aktionen_log.hinzufuegen(f"[{erwartete_endung.upper()}] Lade Datei herunter: {basisname}...")
            with page.expect_download(timeout=20000) as download_info:
                locator.click(force=True)
            download = download_info.value
            dateiname = bereinige_download_dateinamen(
                download.suggested_filename,
                fallback_basis=basisname,
                erwartete_endung=erwartete_endung,
            )
            zielpfad = zielordner / dateiname
            download.save_as(str(zielpfad))
            groesse = zielpfad.stat().st_size if zielpfad.exists() else 0

            if groesse > 0 and zielpfad.read_bytes()[:32].lstrip().startswith((b"<!DOCTYPE", b"<html")):
                aktionen_log.hinzufuegen(
                    f"[{erwartete_endung.upper()}] HTML statt Datei erhalten ({basisname}) – Datei verworfen."
                )
                zielpfad.unlink(missing_ok=True)
                return None

            aktionen_log.hinzufuegen(
                f"[{erwartete_endung.upper()}] Gespeichert: {zielpfad} ({groesse:,} Bytes)"
            )
            return zielpfad
        except Exception as exc:
            aktionen_log.hinzufuegen(
                f"[{erwartete_endung.upper()}] Browser-Download fehlgeschlagen ({exc}) – teste direkten Request..."
            )

    if not fallback_url:
        aktionen_log.hinzufuegen(
            f"[{erwartete_endung.upper()}] Kein Link vorhanden/klickbar für {basisname}."
        )
        return None

    response = page.request.get(fallback_url)
    if not response.ok:
        aktionen_log.hinzufuegen(
            f"[{erwartete_endung.upper()}] Request fehlgeschlagen (HTTP {response.status}) für {basisname}"
        )
        return None

    headers = {k.lower(): v for k, v in response.headers.items()}
    content_type = headers.get("content-type", "").lower()
    disposition_name = extrahiere_dateinamen_aus_header(headers.get("content-disposition"))
    body = response.body()

    if "text/html" in content_type and body.lstrip().startswith((b"<!DOCTYPE", b"<html")):
        aktionen_log.hinzufuegen(
            f"[{erwartete_endung.upper()}] Server lieferte HTML statt Datei für {basisname}."
        )
        return None

    dateiname = bereinige_download_dateinamen(
        disposition_name,
        fallback_basis=basisname,
        erwartete_endung=erwartete_endung,
    )
    zielpfad = zielordner / dateiname
    zielpfad.write_bytes(body)
    aktionen_log.hinzufuegen(
        f"[{erwartete_endung.upper()}] Gespeichert (Request): {zielpfad} ({len(body):,} Bytes)"
    )
    return zielpfad


def oeffne_portal_mit_retry(page, url: str, aktionen_log: AktionenLog, versuche: int = 3) -> bool:
    for nr in range(1, versuche + 1):
        try:
            aktionen_log.hinzufuegen(f"Lade Portalseite (Versuch {nr}/{versuche}): {url}")
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            return True
        except Exception as exc:
            aktionen_log.hinzufuegen(
                f"Verbindungsversuch {nr}/{versuche} zu '{url}' fehlgeschlagen: {exc}"
            )
            if nr < versuche:
                page.wait_for_timeout(1500)
    return False


def platziere_fenster_im_hauptfenster(
    parent: tk.Misc,
    win: tk.Toplevel,
    spec: dict,
    default_w: int,
    default_h: int,
) -> None:
    parent.update_idletasks()
    win.update_idletasks()

    pw = max(400, parent.winfo_width())
    ph = max(250, parent.winfo_height())
    px = parent.winfo_x()
    py = parent.winfo_y()

    w = max(320, min(int(spec.get("breite") or default_w), max(320, pw - 40)))
    h = max(180, min(int(spec.get("hoehe") or default_h), max(180, ph - 40)))

    x = spec.get("x")
    y = spec.get("y")

    if isinstance(x, int) and isinstance(y, int):
        max_x = px + max(0, pw - w)
        max_y = py + max(0, ph - h)
        clamped_x = max(px, min(x, max_x))
        clamped_y = max(py, min(y, max_y))
        win.geometry(f"{w}x{h}+{clamped_x}+{clamped_y}")
    else:
        cx = px + max(0, (pw - w) // 2)
        cy = py + max(0, (ph - h) // 2)
        win.geometry(f"{w}x{h}+{cx}+{cy}")


def wende_hauptfenster_geometrie_an(
    win: tk.Tk,
    spec: dict,
    default_w: int,
    default_h: int,
    min_w: int = 960,
    min_h: int = 420,
) -> None:
    win.update_idletasks()
    geom = klemme_geometrie_in_arbeitsbereich(
        x=spec.get("x") if isinstance(spec.get("x"), int) else None,
        y=spec.get("y") if isinstance(spec.get("y"), int) else None,
        breite=spec.get("breite") if isinstance(spec.get("breite"), (int, float)) else default_w,
        hoehe=spec.get("hoehe") if isinstance(spec.get("hoehe"), (int, float)) else default_h,
        min_breite=min_w,
        min_hoehe=min_h,
        default_w=default_w,
        default_h=default_h,
        fallback_w=win.winfo_screenwidth(),
        fallback_h=win.winfo_screenheight(),
    )
    win.minsize(min(min_w, geom["breite"]), min(min_h, geom["hoehe"]))
    win.geometry(f"{geom['breite']}x{geom['hoehe']}+{geom['x']}+{geom['y']}")


def berechne_browser_geometrie(
    spec: dict,
    fallback_w: int = 1920,
    fallback_h: int = 1080,
    min_w: int = 1024,
    min_h: int = 720,
) -> dict[str, int]:
    return klemme_geometrie_in_arbeitsbereich(
        x=spec.get("x") if isinstance(spec.get("x"), int) else None,
        y=spec.get("y") if isinstance(spec.get("y"), int) else None,
        breite=spec.get("breite") if isinstance(spec.get("breite"), (int, float)) else 1280,
        hoehe=spec.get("hoehe") if isinstance(spec.get("hoehe"), (int, float)) else 860,
        min_breite=min_w,
        min_hoehe=min_h,
        default_w=1280,
        default_h=860,
        fallback_w=fallback_w,
        fallback_h=fallback_h,
    )


def lese_browser_geometrie(context, page) -> dict[str, int]:
    """Liest Position und Größe des Chromium-Fensters über CDP aus (nur bei windowState='normal')."""
    try:
        if page is None or page.is_closed():
            return {}
        cdp = context.new_cdp_session(page)
        try:
            win_info = cdp.send("Browser.getWindowForTarget")
            win_id = win_info.get("windowId")
            if win_id is None:
                return {}
            bounds = (cdp.send("Browser.getWindowBounds", {"windowId": win_id}) or {}).get("bounds") or {}
            if bounds.get("windowState", "normal") != "normal":
                return {}
            left = int(bounds["left"])
            top = int(bounds["top"])
            width = int(bounds["width"])
            height = int(bounds["height"])
            if width > 0 and height > 0:
                return {"x": left, "y": top, "breite": width, "hoehe": height}
        finally:
            try:
                cdp.detach()
            except Exception:
                pass
    except Exception:
        pass
    return {}


def _lese_win32_fenster_rect(win: tk.Misc) -> dict | None:
    if os.name != "nt":
        return None
    try:
        import ctypes
        import ctypes.wintypes

        hwnd = int(win.winfo_id())
        if not hwnd:
            return None
        top_hwnd = ctypes.windll.user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT = 2
        rect = ctypes.wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(top_hwnd, ctypes.byref(rect)):
            return None
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        if w <= 0 or h <= 0:
            return None
        return {"x": int(rect.left), "y": int(rect.top), "breite": w, "hoehe": h}
    except Exception:
        return None


def lese_fenster_geometrie(win: tk.Misc) -> dict:
    try:
        win.update_idletasks()
        if win.state() == "normal":
            rect = _lese_win32_fenster_rect(win)
            if rect is not None:
                return rect
            return {
                "x": int(win.winfo_x()),
                "y": int(win.winfo_y()),
                "breite": int(win.winfo_width()),
                "hoehe": int(win.winfo_height()),
            }
    except tk.TclError:
        pass
    return {}


class PortalSteuerungApp:
    """Steuerungsfenster 'SokoIur AEPortal' mit Menüleiste, Buttons, Aktenliste und Fußzeile."""

    def __init__(self, aktionen_log: AktionenLog):
        self.aktionen_log = aktionen_log
        LOKAL_APP_DIR.mkdir(parents=True, exist_ok=True)
        LOKAL_BROWSER_PROFIL.mkdir(parents=True, exist_ok=True)

        self.siu_manager = SiuManager()
        self.konfig = lade_lokale_konfiguration(self.aktionen_log)
        self.akte_version_info = lese_akte_version(
            akte_pfad_hint=self.konfig.get("sokolur_akte_pfad"),
            siu=self.siu_manager,
        )
        self.freigabe_pfad = Path(self.konfig["freigabe_pfad"]).expanduser()
        self.freigabe_pfade = baue_freigabe_pfade(self.freigabe_pfad)
        self._sichere_freigabe_ordner()
        speichere_lokale_konfiguration(self.konfig)

        self.anmelden_ausloesen = False
        self.pruefung_ausloesen = False
        self.neu_laden_ausloesen = False
        self.browser_geoeffnet = False
        self.beenden_angefordert = False
        self._eintrag_nach_iid: dict[str, dict] = {}
        self._info_win: tk.Toplevel | None = None
        self._save_geom_job: str | None = None
        self._save_cols_job: str | None = None
        self._pdf_btn: tk.Button | None = None
        self._zip_btn: tk.Button | None = None
        self._plus_btn: tk.Button | None = None
        self._plus_tooltip: Tooltip | None = None
        self._s_btn: tk.Button | None = None
        self._s_tooltip: Tooltip | None = None
        self._ordner_btn: tk.Button | None = None
        self._loeschen_btn: tk.Button | None = None
        self._beenden_btn: tk.Button | None = None
        self._session_btn: tk.Button | None = None
        self._session_tooltip: Tooltip | None = None

        self.root = tk.Tk()
        self.root.title(self._baue_fenstertitel())
        self._setze_programm_icon()
        self._hauptfenster_spec = dict(self.konfig["fenster"].get("hauptfenster") or {})
        self._geom_restore_done = False
        wende_hauptfenster_geometrie_an(
            self.root,
            self._hauptfenster_spec,
            default_w=1340,
            default_h=480,
            min_w=960,
            min_h=420,
        )
        self.root.protocol("WM_DELETE_WINDOW", self.beenden)
        self.root.bind("<Configure>", self._bei_hauptfenster_configure)

        self._baue_menueleiste()
        self._baue_hauptansicht()
        self._baue_kontextmenue()
        self._wende_schrift_an()
        self.root.after_idle(self._wende_gespeicherte_hauptfenster_geometrie_nach_aufbau)
        self.aktionen_log.set_fuesszeile_callback(self.set_fuesszeile)
        self.aktualisiere_akten_liste()

    def speichere_browser_geometrie(self, geom: dict) -> None:
        if not geom:
            return
        self.konfig["fenster"].setdefault("browser", {"x": None, "y": None, "breite": 1280, "hoehe": 860})
        self.konfig["fenster"]["browser"].update(geom)
        try:
            speichere_lokale_konfiguration(self.konfig)
        except OSError:
            pass

    def _formatiere_akte_version_text(self) -> str:
        ver = (self.akte_version_info.get("version") or "").strip()
        datum = (self.akte_version_info.get("date") or "").strip()
        if not ver:
            return "Akte-Version: unbekannt"
        return f"Akte-Version: V{ver} (Stand {datum})" if datum else f"Akte-Version: V{ver}"

    def _baue_fenstertitel(self) -> str:
        ver = (self.akte_version_info.get("version") or "").strip()
        return f"{PROGRAMMTITEL} (Akte V{ver})" if ver else PROGRAMMTITEL

    def _aktualisiere_akte_version_anzeige(self) -> None:
        self.siu_manager.reload()
        self.akte_version_info = lese_akte_version(
            akte_pfad_hint=self.konfig.get("sokolur_akte_pfad"),
            siu=self.siu_manager,
        )
        self.root.title(self._baue_fenstertitel())
        if hasattr(self, "pfad_label_var"):
            self.pfad_label_var.set(
                f"{self._formatiere_akte_version_text()}  |  "
                f"Downloads & Verlauf: {self.freigabe_pfade['freigabe']}  |  Lokal: {LOKAL_APP_DIR}"
            )

    def _get_schrift_tuple(self, bold: bool = False) -> tuple:
        schrift = self.konfig.get("schrift") or {}
        familie = str(schrift.get("familie") or "TkDefaultFont")
        groesse = max(7, min(24, int(schrift.get("groesse") or 9)))
        if bold:
            return (familie, groesse, "bold")
        return (familie, groesse)

    def _wende_schrift_an(self) -> None:
        schrift_norm = self._get_schrift_tuple(bold=False)
        schrift_bold = self._get_schrift_tuple(bold=True)
        groesse = int((self.konfig.get("schrift") or {}).get("groesse") or 9)

        try:
            for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
                try:
                    f = tkfont.nametofont(name)
                    f.configure(family=schrift_norm[0], size=groesse)
                except tk.TclError:
                    pass
        except Exception:
            pass

        style = ttk.Style(self.root)
        style.configure("Treeview", font=schrift_norm, rowheight=max(20, groesse * 2 + 4))
        style.configure("Treeview.Heading", font=schrift_bold)

        for lbl in getattr(self, "_ui_labels", ()):
            try:
                lbl.configure(font=schrift_norm)
            except tk.TclError:
                pass

        for btn in (
            self._session_btn,
            self._pdf_btn,
            self._zip_btn,
            self.az_btn,
            self._plus_btn,
            self._s_btn,
            self._ordner_btn,
            self._loeschen_btn,
            self._beenden_btn,
        ):
            if btn is not None and btn.winfo_exists():
                try:
                    btn.configure(font=schrift_bold if btn in (self._plus_btn, self._s_btn) else schrift_norm)
                except tk.TclError:
                    pass

    def _setze_programm_icon(self) -> None:
        icon_pfad = finde_icon_pfad()
        if icon_pfad is None:
            return
        try:
            self.root.iconbitmap(str(icon_pfad))
        except Exception as exc:
            self.aktionen_log.hinzufuegen(f"Hinweis: Icon '{icon_pfad}' konnte nicht geladen werden ({exc}).")

    def set_fuesszeile(self, text: str) -> None:
        if not hasattr(self, "fuesszeile_var"):
            return
        try:
            self.fuesszeile_var.set(f"Aktuell: {text}")
            self.root.update_idletasks()
        except tk.TclError:
            pass

    def _sichere_freigabe_ordner(self) -> None:
        try:
            self.freigabe_pfade["freigabe"].mkdir(parents=True, exist_ok=True)
            self.freigabe_pfade["downloads"].mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.aktionen_log.hinzufuegen(
                f"Warnung: Zielpfad '{self.freigabe_pfade['freigabe']}' nicht erreichbar ({exc})."
            )

    def _wende_gespeicherte_hauptfenster_geometrie_nach_aufbau(self) -> None:
        if self._geom_restore_done or self.beenden_angefordert:
            return
        self._geom_restore_done = True
        spec = self.konfig["fenster"].get("hauptfenster") or self._hauptfenster_spec
        if isinstance(spec.get("x"), int) and isinstance(spec.get("y"), int):
            wende_hauptfenster_geometrie_an(
                self.root,
                spec,
                default_w=1340,
                default_h=480,
                min_w=960,
                min_h=420,
            )

    def _bei_hauptfenster_configure(self, event) -> None:
        if event.widget is not self.root:
            return
        if not self._geom_restore_done:
            return
        if self._save_geom_job is not None:
            try:
                self.root.after_cancel(self._save_geom_job)
            except tk.TclError:
                pass
        self._save_geom_job = self.root.after(250, self._speichere_ui_zustand)

    def _lese_aktuelle_spaltenbreiten(self) -> dict[str, int]:
        breiten = dict(self.konfig.get("spaltenbreiten") or standard_spaltenbreiten())
        if hasattr(self, "tree"):
            for col_id, _, _ in SPALTEN_CONFIG:
                try:
                    w = int(self.tree.column(col_id, "width"))
                    if w >= 35:
                        breiten[col_id] = w
                except tk.TclError:
                    pass
        return breiten

    def _bei_spalten_resize(self, event) -> None:
        if event.widget is not self.tree:
            return
        if self._save_cols_job is not None:
            try:
                self.root.after_cancel(self._save_cols_job)
            except tk.TclError:
                pass
        self._save_cols_job = self.root.after(250, self._speichere_spaltenbreiten)

    def _speichere_spaltenbreiten(self) -> None:
        self._save_cols_job = None
        if self.beenden_angefordert:
            return
        self.konfig["spaltenbreiten"] = self._lese_aktuelle_spaltenbreiten()
        try:
            speichere_lokale_konfiguration(self.konfig)
        except OSError:
            pass

    def _speichere_ui_zustand(self) -> None:
        self._save_geom_job = None
        try:
            if not self.root.winfo_exists():
                return
        except tk.TclError:
            return

        hf = lese_fenster_geometrie(self.root)
        if hf:
            self.konfig["fenster"]["hauptfenster"].update(hf)

        if self._info_win is not None and self._info_win.winfo_exists():
            ib = lese_fenster_geometrie(self._info_win)
            if ib:
                self.konfig["fenster"]["infobox"].update(ib)

        self.konfig["spaltenbreiten"] = self._lese_aktuelle_spaltenbreiten()

        try:
            speichere_lokale_konfiguration(self.konfig)
        except OSError:
            pass

    def _baue_menueleiste(self) -> None:
        menubar = tk.Menu(self.root)

        datei_menu = tk.Menu(menubar, tearoff=0)
        datei_menu.add_command(label="Anmelden", command=self.anmelden_starten)
        datei_menu.add_command(label="Prüfen", command=self.pruefung_starten)
        datei_menu.add_command(label="Portal-Seite neu laden", command=self.portal_neu_laden)
        datei_menu.add_separator()
        datei_menu.add_command(label="Beenden", command=self.beenden)
        menubar.add_cascade(label="Datei", menu=datei_menu)

        konfig_menu = tk.Menu(menubar, tearoff=0)
        konfig_menu.add_command(label="Einstellungen öffnen...", command=self.oeffne_konfig_dialog)
        menubar.add_cascade(label="Konfig", menu=konfig_menu)

        info_menu = tk.Menu(menubar, tearoff=0)
        info_menu.add_command(label="Hilfe", command=self.oeffne_hilfe_im_browser)
        info_menu.add_command(label="Letzte Aktionen anzeigen...", command=self.oeffne_info_box)
        menubar.add_cascade(label="Info", menu=info_menu)

        self.root.config(menu=menubar)

    def oeffne_hilfe_im_browser(self) -> None:
        hilfe_pfad = finde_hilfe_html_pfad()
        if hilfe_pfad is None:
            msg = "Die Hilfedatei 'SokoIur_Akte_Hilfe.html' konnte nicht gefunden werden."
            self.aktionen_log.hinzufuegen(msg)
            messagebox.showwarning("Hilfe nicht gefunden", msg, parent=self.root)
            return

        try:
            webbrowser.open(hilfe_pfad.as_uri(), new=2)
            self.aktionen_log.hinzufuegen(f"Hilfe im Browser geöffnet: {hilfe_pfad}")
            self.set_fuesszeile("Hilfe im Browser geöffnet.")
        except Exception as exc:
            msg = f"Hilfe konnte nicht im Browser geöffnet werden: {exc}"
            self.aktionen_log.hinzufuegen(msg)
            messagebox.showerror("Fehler beim Öffnen der Hilfe", msg, parent=self.root)

    def _sammle_dateien_nach_endung(self, eintrag: dict, endung: str) -> list[Path]:
        erw = endung.lower()
        if not erw.startswith("."):
            erw = f".{erw}"

        gefundene: list[Path] = []
        gesehen: set[Path] = set()

        for _, pfad_str in (eintrag.get("dateien") or {}).items():
            if not pfad_str:
                continue
            p = Path(pfad_str)
            if p.exists() and p.is_file() and p.suffix.lower() == erw and p not in gesehen:
                gefundene.append(p)
                gesehen.add(p)

        ordner = self._ermittle_ordner_fuer_eintrag(eintrag)
        if ordner.exists() and ordner.is_dir():
            for p in sorted(ordner.iterdir()):
                if p.is_file() and p.suffix.lower() == erw and p not in gesehen:
                    gefundene.append(p)
                    gesehen.add(p)

        return gefundene

    def _waehle_und_oeffne_datei(self, eintrag: dict, endung: str, bezeichnung: str) -> None:
        treffer = self._sammle_dateien_nach_endung(eintrag, endung)
        if not treffer:
            messagebox.showinfo(
                f"Keine {bezeichnung}-Datei",
                f"Für diese Akte ist keine {bezeichnung}-Datei vorhanden.",
                parent=self.root,
            )
            return

        if len(treffer) == 1:
            oeffne_datei_mit_standardprogramm(treffer[0], self.aktionen_log)
            return

        dialog = tk.Toplevel(self.root)
        dialog.title(f"{PROGRAMMTITEL} – {bezeichnung}-Datei auswählen")
        platziere_fenster_im_hauptfenster(
            self.root,
            dialog,
            spec={"breite": 520, "hoehe": 240},
            default_w=520,
            default_h=240,
        )
        dialog.transient(self.root)
        dialog.grab_set()

        innen = tk.Frame(dialog, padx=14, pady=14)
        innen.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            innen,
            text=f"Es wurden {len(treffer)} {bezeichnung}-Dateien gefunden. Bitte wählen Sie, welche geöffnet werden soll:",
            wraplength=480,
            justify=tk.LEFT,
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 8))

        listbox = tk.Listbox(innen, height=6, selectmode=tk.BROWSE)
        listbox.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        for p in treffer:
            listbox.insert(tk.END, p.name)
        listbox.selection_set(0)
        listbox.activate(0)

        gewaehlter_pfad: Path | None = None

        def bestaetigen(event=None) -> None:
            nonlocal gewaehlter_pfad
            sel = listbox.curselection()
            idx = sel[0] if sel else 0
            if 0 <= idx < len(treffer):
                gewaehlter_pfad = treffer[idx]
            dialog.destroy()

        def abbrechen(event=None) -> None:
            dialog.destroy()

        btn_box = tk.Frame(innen)
        btn_box.pack(fill=tk.X)
        tk.Button(btn_box, text="Öffnen", command=bestaetigen, width=12).pack(side=tk.RIGHT)
        tk.Button(btn_box, text="Abbrechen", command=abbrechen, width=12).pack(side=tk.RIGHT, padx=(0, 8))

        listbox.bind("<Double-1>", bestaetigen)
        listbox.bind("<Return>", bestaetigen)
        dialog.bind("<Escape>", abbrechen)
        dialog.protocol("WM_DELETE_WINDOW", abbrechen)

        listbox.focus_set()
        self.root.wait_window(dialog)

        if gewaehlter_pfad is not None:
            oeffne_datei_mit_standardprogramm(gewaehlter_pfad, self.aktionen_log)

    def oeffne_pdf_fuer_ausgewaehlte_akte(self) -> None:
        key, info = self._hole_ausgewaehlten_eintrag()
        if not key or not info:
            return
        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        eintrag = bekannte.get(key) or info
        self._waehle_und_oeffne_datei(eintrag, ".pdf", "PDF")

    def oeffne_zip_fuer_ausgewaehlte_akte(self) -> None:
        key, info = self._hole_ausgewaehlten_eintrag()
        if not key or not info:
            return
        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        eintrag = bekannte.get(key) or info
        self._waehle_und_oeffne_datei(eintrag, ".zip", "ZIP")

    def _baue_kontextmenue(self) -> None:
        self.kontext_menu = tk.Menu(self.root, tearoff=0)
        self.kontext_menu.add_command(label="In die Akte kopieren", command=self.kopiere_in_aktengrundpfad)
        self.kontext_menu.add_command(label="Akte in SokoIur öffnen", command=self.oeffne_akte_in_soko_iur)
        self.kontext_menu.add_command(label="AZ & Bemerkung eingeben", command=self.bearbeite_az_und_bemerkung)
        self.kontext_menu.add_command(label="PDF öffnen", command=self.oeffne_pdf_fuer_ausgewaehlte_akte)
        self.kontext_menu.add_command(label="Zip öffnen", command=self.oeffne_zip_fuer_ausgewaehlte_akte)
        self.kontext_menu.add_command(label="Zielpfad auswählen", command=self.kopiere_in_gewaehlten_pfad)
        self.kontext_menu.add_command(label="Pfad in Zwischenablage", command=self.kopiere_pfad_in_clipboard)
        self.kontext_menu.add_separator()
        self.kontext_menu.add_command(label="Löschen", command=self.loesche_ausgewaehlte_akte)

    def _bei_rechtsklick_in_tabelle(self, event) -> None:
        zeile_id = self.tree.identify_row(event.y)
        if not zeile_id:
            return
        self.tree.selection_set(zeile_id)
        self.tree.focus(zeile_id)

        info = self._eintrag_nach_iid.get(zeile_id) or {}
        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        eintrag = bekannte.get(info.get("key", "")) or info
        hat_pdf = len(self._sammle_dateien_nach_endung(eintrag, ".pdf")) > 0
        hat_zip = len(self._sammle_dateien_nach_endung(eintrag, ".zip")) > 0
        self.kontext_menu.entryconfig("PDF öffnen", state=tk.NORMAL if hat_pdf else tk.DISABLED)
        self.kontext_menu.entryconfig("Zip öffnen", state=tk.NORMAL if hat_zip else tk.DISABLED)

        try:
            self.kontext_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.kontext_menu.grab_release()

    def _aktualisiere_session_button(self) -> None:
        if self._session_btn is None or not self._session_btn.winfo_exists():
            return

        if not self.browser_geoeffnet:
            self._session_btn.config(
                text="Anmelden",
                command=self.anmelden_starten,
                background="#f7e645",
                activebackground="#e8d425",
                foreground="#111111",
            )
            if self._session_tooltip is not None:
                self._session_tooltip.text = (
                    "beim Aktenportal anmelden und nach erfolgreicher Anmeldung auf Prüfen klicken"
                )
        else:
            self._session_btn.config(
                text="Prüfen",
                command=self.pruefung_starten,
                background="#43a047",
                activebackground="#388e3c",
                foreground="#ffffff",
            )
            if self._session_tooltip is not None:
                self._session_tooltip.text = "Prüfe nach Anmeldung ob neue AKten vorhanden  sind"

    def _ordne_button_leiste_an(self) -> None:
        """Reihenfolge: [Anmelden/Prüfen], PDF, Zip, AZ, +, S, Ordner, Papierkorb, ganz rechts X (rot)."""
        widgets = [
            self._session_btn,
            self._pdf_btn,
            self._zip_btn,
            self.az_btn,
            self._plus_btn,
            self._s_btn,
            self._ordner_btn,
            self._loeschen_btn,
            self._beenden_btn,
        ]
        for w in widgets:
            if w is not None and w.winfo_exists():
                w.pack_forget()

        if self._session_btn is not None and self._session_btn.winfo_exists():
            self._session_btn.pack(side=tk.LEFT, padx=(0, 8))

        if self._pdf_btn is not None and self._pdf_btn.winfo_exists():
            self._pdf_btn.pack(side=tk.LEFT, padx=(0, 8))

        if self._zip_btn is not None and self._zip_btn.winfo_exists():
            self._zip_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.az_btn.pack(side=tk.LEFT, padx=(0, 8))

        grundpfad = (self.konfig.get("aktengrundpfad") or "").strip()
        if grundpfad:
            if self._plus_btn is None or not self._plus_btn.winfo_exists():
                self._plus_btn = tk.Button(
                    self.button_leiste,
                    text="+",
                    command=self.kopiere_in_aktengrundpfad,
                    fg="#0b8729",
                    activeforeground="#0b8729",
                    font=self._get_schrift_tuple(bold=True),
                    width=3,
                )
                self._plus_tooltip = Tooltip(self._plus_btn, "Speichert die Dateien in das Aktenverzeichnis")
            self._plus_btn.pack(side=tk.LEFT, padx=(0, 8))

        if self._s_btn is None or not self._s_btn.winfo_exists():
            self._s_btn = tk.Button(
                self.button_leiste,
                text="S",
                command=self.oeffne_akte_in_soko_iur,
                font=self._get_schrift_tuple(bold=True),
                width=3,
            )
            self._s_tooltip = Tooltip(self._s_btn, "Ausgewählte Akte in SokoIur öffnen")
        self._s_btn.pack(side=tk.LEFT, padx=(0, 8))

        if self._ordner_btn is not None and self._ordner_btn.winfo_exists():
            self._ordner_btn.pack(side=tk.LEFT, padx=(0, 8))

        if self._loeschen_btn is not None and self._loeschen_btn.winfo_exists():
            self._loeschen_btn.pack(side=tk.LEFT, padx=(0, 8))

        if self._beenden_btn is not None and self._beenden_btn.winfo_exists():
            self._beenden_btn.pack(side=tk.RIGHT)

        self._aktualisiere_session_button()

    def _baue_hauptansicht(self) -> None:
        rahmen = tk.Frame(self.root, padx=14, pady=10)
        rahmen.pack(fill=tk.BOTH, expand=True)
        self._ui_labels: list[tk.Label] = []

        self.pfad_label_var = tk.StringVar(
            value=(
                f"{self._formatiere_akte_version_text()}  |  "
                f"Downloads & Verlauf: {self.freigabe_pfade['freigabe']}  |  Lokal: {LOKAL_APP_DIR}"
            )
        )
        pfad_lbl = tk.Label(
            rahmen,
            textvariable=self.pfad_label_var,
            wraplength=1300,
            justify=tk.LEFT,
            anchor="w",
        )
        pfad_lbl.pack(fill=tk.X, pady=(0, 4))
        self._ui_labels.append(pfad_lbl)

        self.status_var = tk.StringVar(
            value="Bereit. Bitte 'Anmelden' klicken, um den Browser zu öffnen."
        )
        status_lbl = tk.Label(
            rahmen,
            textvariable=self.status_var,
            wraplength=1300,
            justify=tk.LEFT,
            anchor="w",
            fg="#1f4e79",
        )
        status_lbl.pack(fill=tk.X, pady=(0, 8))
        self._ui_labels.append(status_lbl)

        self.button_leiste = tk.Frame(rahmen)
        self.button_leiste.pack(fill=tk.X, pady=(0, 10))

        self._session_btn = tk.Button(
            self.button_leiste,
            text="Anmelden",
            command=self.anmelden_starten,
            width=14,
        )
        self._session_tooltip = Tooltip(
            self._session_btn,
            "beim Aktenportal anmelden und nach erfolgreicher Anmeldung auf Prüfen klicken",
        )

        self._pdf_btn = tk.Button(
            self.button_leiste,
            text="PDF",
            command=self.oeffne_pdf_fuer_ausgewaehlte_akte,
            width=6,
        )
        Tooltip(self._pdf_btn, "Öffnet die PDF-Datei der ausgewählten Akte")

        self._zip_btn = tk.Button(
            self.button_leiste,
            text="Zip",
            command=self.oeffne_zip_fuer_ausgewaehlte_akte,
            width=6,
        )
        Tooltip(self._zip_btn, "Öffnet die ZIP-Datei der ausgewählten Akte")

        self.az_btn = tk.Button(
            self.button_leiste,
            text="AZ",
            command=self.bearbeite_az_und_bemerkung,
            width=10,
        )
        Tooltip(self.az_btn, "Aktenzeichen und Bemerkung eingeben oder ändern")

        self._ordner_btn = tk.Button(
            self.button_leiste,
            text="📁",
            command=self.kopiere_in_gewaehlten_pfad,
            width=4,
        )
        Tooltip(self._ordner_btn, "In das Aktenverzeichnis kopieren")

        self._loeschen_btn = tk.Button(
            self.button_leiste,
            text="🗑️",
            command=self.loesche_ausgewaehlte_akte,
            width=4,
        )
        Tooltip(
            self._loeschen_btn,
            "Löscht die ausgewählte akte. Sollte sie noch im Akteneinsichtsportal vorhanden sein, "
            "wird sie bei der nächsten Prüfung erneut heruntergeladen",
        )

        self._beenden_btn = tk.Button(
            self.button_leiste,
            text="X",
            command=self.beenden,
            background="#d32f2f",
            activebackground="#b71c1c",
            foreground="#ffffff",
            activeforeground="#ffffff",
            width=4,
        )
        Tooltip(self._beenden_btn, "Beendet das Programm")

        self._ordne_button_leiste_an()

        self.listen_ueberschrift_var = tk.StringVar(
            value="0 Heruntergeladene Akten (neueste zuerst – Klick auf Checkbox setzt Haken, Doppelklick öffnet den Ordner):"
        )
        hinweis_lbl = tk.Label(
            rahmen,
            textvariable=self.listen_ueberschrift_var,
            anchor="w",
        )
        hinweis_lbl.pack(fill=tk.X, pady=(0, 4))
        self._ui_labels.append(hinweis_lbl)

        tabelle_rahmen = tk.Frame(rahmen)
        tabelle_rahmen.pack(fill=tk.BOTH, expand=True)

        spalten = tuple(col_id for col_id, _, _ in SPALTEN_CONFIG)
        gespeicherte_breiten = self.konfig.get("spaltenbreiten") or {}

        self.tree = ttk.Treeview(tabelle_rahmen, columns=spalten, show="headings", selectmode="browse")
        for col_id, titel, default_w in SPALTEN_CONFIG:
            anker = "center" if col_id in ("erledigt", "mb", "stand", "downloaddatum") else "w"
            self.tree.heading(col_id, text=titel, anchor=anker)
            breite = int(gespeicherte_breiten.get(col_id) or default_w)
            self.tree.column(col_id, width=max(35, breite), anchor=anker)

        scrollbar = ttk.Scrollbar(tabelle_rahmen, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.bind("<ButtonRelease-1>", self._bei_klick_in_tabelle)
        self.tree.bind("<Double-1>", self._bei_doppelklick_auf_akte)
        self.tree.bind("<B1-Motion>", self._bei_spalten_resize)
        self.tree.bind("<Button-3>", self._bei_rechtsklick_in_tabelle)

        fuesszeile_rahmen = tk.Frame(self.root, relief=tk.SUNKEN, borderwidth=1, padx=8, pady=3)
        fuesszeile_rahmen.pack(side=tk.BOTTOM, fill=tk.X)

        self.fuesszeile_var = tk.StringVar(value="Aktuell: Bereit")
        fuss_lbl = tk.Label(
            fuesszeile_rahmen,
            textvariable=self.fuesszeile_var,
            anchor="w",
            justify=tk.LEFT,
        )
        fuss_lbl.pack(fill=tk.X)
        self._ui_labels.append(fuss_lbl)

    @staticmethod
    def _nur_ziffern_validieren(neuer_wert: str) -> bool:
        return neuer_wert.isdigit() or neuer_wert == ""

    def _oeffne_az_dialog(
        self,
        titel: str,
        kopfzeile: str,
        initial_az: str = "",
        initial_bemerkung: str = "",
        mit_bemerkung: bool = True,
        pflicht_zwei_teile: bool = False,
    ) -> dict[str, str] | None:
        dialog = tk.Toplevel(self.root)
        dialog.title(titel)
        platziere_fenster_im_hauptfenster(
            self.root,
            dialog,
            spec={"breite": 500, "hoehe": 195 if mit_bemerkung else 155},
            default_w=500,
            default_h=195 if mit_bemerkung else 155,
        )
        dialog.transient(self.root)
        dialog.grab_set()

        innen = tk.Frame(dialog, padx=14, pady=14)
        innen.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            innen,
            text=kopfzeile,
            anchor="w",
            fg="#1f4e79",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))

        vcmd = (dialog.register(self._nur_ziffern_validieren), "%P")

        tk.Label(innen, text="AZ:", anchor="w", width=12).grid(row=1, column=0, sticky="w", pady=(0, 8))
        az_teil1, az_teil2 = teile_az_in_felder(initial_az)

        az_zeile = tk.Frame(innen)
        az_zeile.grid(row=1, column=1, sticky="ew", pady=(0, 8))

        az1_var = tk.StringVar(value=az_teil1)
        az2_var = tk.StringVar(value=az_teil2)

        az1_entry = tk.Entry(
            az_zeile,
            textvariable=az1_var,
            width=10,
            validate="key",
            validatecommand=vcmd,
        )
        az1_entry.pack(side=tk.LEFT)

        tk.Label(az_zeile, text=" / ", font=("TkDefaultFont", 10, "bold")).pack(side=tk.LEFT, padx=2)

        az2_entry = tk.Entry(
            az_zeile,
            textvariable=az2_var,
            width=14,
            validate="key",
            validatecommand=vcmd,
        )
        az2_entry.pack(side=tk.LEFT)

        bemerkung_var = tk.StringVar(value=initial_bemerkung)
        bemerkung_entry: tk.Entry | None = None
        next_row = 2

        if mit_bemerkung:
            tk.Label(innen, text="Bemerkung:", anchor="w", width=12).grid(
                row=next_row, column=0, sticky="w", pady=(0, 14)
            )
            bemerkung_entry = tk.Entry(innen, textvariable=bemerkung_var)
            bemerkung_entry.grid(row=next_row, column=1, sticky="ew", pady=(0, 14))
            next_row += 1

        innen.columnconfigure(1, weight=1)

        ergebnis: dict[str, str] | None = None

        def speichern(event=None) -> None:
            nonlocal ergebnis
            t1 = az1_var.get().strip()
            t2 = az2_var.get().strip()

            if pflicht_zwei_teile and (not t1.isdigit() or not t2.isdigit()):
                msg = (
                    "Ungültiges Aktenzeichen. Erwartet werden zwei Zahlen getrennt durch '/', "
                    "zum Beispiel 26/280."
                )
                self.aktionen_log.hinzufuegen(msg)
                messagebox.showwarning("Ungültiges Aktenzeichen", msg, parent=dialog)
                return

            if t1 and t2:
                kombiniertes_az = f"{t1}/{t2}"
            elif t1 or t2:
                kombiniertes_az = f"{t1}/{t2}" if t1 else t2
            else:
                kombiniertes_az = ""

            ergebnis = {
                "az": kombiniertes_az,
                "bemerkung": bemerkung_var.get().strip() if mit_bemerkung else initial_bemerkung,
            }
            dialog.destroy()

        def abbrechen(event=None) -> None:
            dialog.destroy()

        btn_box = tk.Frame(innen)
        btn_box.grid(row=next_row, column=0, columnspan=2, sticky="e")
        tk.Button(btn_box, text="Speichern", command=speichern, width=12).pack(side=tk.RIGHT)
        tk.Button(btn_box, text="Abbrechen", command=abbrechen, width=12).pack(side=tk.RIGHT, padx=(0, 8))

        az1_entry.bind("<Return>", speichern)
        az2_entry.bind("<Return>", speichern)
        if bemerkung_entry is not None:
            bemerkung_entry.bind("<Return>", speichern)
        dialog.bind("<Escape>", abbrechen)
        dialog.protocol("WM_DELETE_WINDOW", abbrechen)

        az1_entry.focus_set()
        self.root.wait_window(dialog)
        return ergebnis

    def _aktualisiere_rubrum_aus_siu_fuer_eintrag(
        self,
        bekannte: dict,
        eintrag: dict,
        jahr: str,
        nr: str,
    ) -> bool:
        """Liest Rubrum= aus <Aktengrundpfad ohne Akte>/Daten/<jahr>/<nr>/<jahr>_<nr>.siu."""
        siu_pfad = ermittle_siu_datei_pfad(self.konfig.get("aktengrundpfad"), jahr, nr)
        rubrum_wert = lese_rubrum_aus_siu(siu_pfad, self.aktionen_log.hinzufuegen)
        if rubrum_wert is not None:
            eintrag["rubrum"] = rubrum_wert
            speichere_bekannte_akten(self.freigabe_pfade["bekannte_akten"], bekannte, self.aktionen_log)
            return True
        return False

    def _bei_klick_in_tabelle(self, event) -> None:
        self._bei_spalten_resize(event)
        zeile_id = self.tree.identify_row(event.y)
        spalte_id = self.tree.identify_column(event.x)
        if not zeile_id or spalte_id != "#1":
            return

        self.tree.selection_set(zeile_id)
        info = self._eintrag_nach_iid.get(zeile_id)
        if not info:
            return

        key = info["key"]
        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        eintrag = bekannte.get(key)
        if not eintrag:
            return

        neuer_status = not bool(eintrag.get("bearbeitet", False))
        eintrag["bearbeitet"] = neuer_status
        speichere_bekannte_akten(self.freigabe_pfade["bekannte_akten"], bekannte, self.aktionen_log)
        status_text = "als bearbeitet markiert" if neuer_status else "Markierung entfernt"
        self.aktionen_log.hinzufuegen(
            f"Akte '{eintrag.get('aktenzeichen', '')}' {status_text}."
        )
        self.aktualisiere_akten_liste()

    def _hole_ausgewaehlten_eintrag(self) -> tuple[str, dict] | tuple[None, None]:
        auswahl = self.tree.selection()
        if not auswahl:
            messagebox.showwarning("Keine Auswahl", "Bitte zuerst eine Akte in der Tabelle auswählen.", parent=self.root)
            return None, None
        iid = auswahl[0]
        info = self._eintrag_nach_iid.get(iid)
        if not info:
            return None, None
        return info["key"], info

    def _ermittle_ordner_fuer_eintrag(self, eintrag: dict) -> Path:
        dateien = eintrag.get("dateien") or {}
        erste_datei = next(iter(dateien.values()), None)
        if erste_datei:
            return Path(erste_datei).parent
        return ermittle_zielordner(
            self.freigabe_pfade["downloads"],
            eintrag.get("aktenzeichen", ""),
            eintrag.get("stand_der_akte", ""),
        )

    def _sammle_quelldateien_fuer_eintrag(self, eintrag: dict) -> list[Path]:
        gefundene: list[Path] = []
        gesehen: set[Path] = set()

        for _, pfad_str in (eintrag.get("dateien") or {}).items():
            if not pfad_str:
                continue
            p = Path(pfad_str)
            if p.exists() and p.is_file() and p.suffix.lower() != "" and p not in gesehen:
                gefundene.append(p)
                gesehen.add(p)

        ordner = self._ermittle_ordner_fuer_eintrag(eintrag)
        if ordner.exists() and ordner.is_dir():
            for p in sorted(ordner.iterdir()):
                if p.is_file() and p not in gesehen:
                    gefundene.append(p)
                    gesehen.add(p)

        return gefundene

    def kopiere_pfad_in_clipboard(self) -> None:
        key, info = self._hole_ausgewaehlten_eintrag()
        if not key or not info:
            return

        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        eintrag = bekannte.get(key) or info
        dateien = self._sammle_quelldateien_fuer_eintrag(eintrag)
        if dateien:
            ziel_text = "\n".join(str(p) for p in dateien)
        else:
            ziel_text = str(self._ermittle_ordner_fuer_eintrag(eintrag))

        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(ziel_text)
            self.root.update()
            self.aktionen_log.hinzufuegen(f"In Clipboard kopiert: {ziel_text.replace(chr(10), ' | ')}")
        except tk.TclError as exc:
            self.aktionen_log.hinzufuegen(f"Fehler beim Kopieren in das Clipboard: {exc}")

    def kopiere_in_gewaehlten_pfad(self) -> None:
        key, info = self._hole_ausgewaehlten_eintrag()
        if not key or not info:
            return

        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        eintrag = bekannte.get(key)
        if not eintrag:
            return

        quelldateien = self._sammle_quelldateien_fuer_eintrag(eintrag)
        if not quelldateien:
            messagebox.showwarning(
                "Keine Dateien",
                "Für diese Akte sind keine heruntergeladenen Dateien vorhanden.",
                parent=self.root,
            )
            return

        start_dir = (self.konfig.get("letzter_kopierpfad") or "").strip() or str(Path.home())
        self.set_fuesszeile("Wähle Zielpfad für Kopieren...")
        gewaehlt = filedialog.askdirectory(
            parent=self.root,
            initialdir=start_dir,
            title="Zielordner für Akten-Dateien auswählen",
        )
        if not gewaehlt:
            self.set_fuesszeile("Kopieren abgebrochen.")
            return

        zielordner = Path(gewaehlt).expanduser()
        try:
            zielordner.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.aktionen_log.hinzufuegen(f"Fehler beim Anlegen von '{zielordner}': {exc}")
            messagebox.showerror("Fehler", f"Zielordner konnte nicht erstellt werden:\n{exc}", parent=self.root)
            return

        self.konfig["letzter_kopierpfad"] = str(zielordner)
        speichere_lokale_konfiguration(self.konfig)

        kopiert_anzahl = 0
        for quelle in quelldateien:
            ziel = naechster_freier_dateiname_nummer(zielordner, quelle.name)
            try:
                shutil.copy2(quelle, ziel)
                kopiert_anzahl += 1
                self.aktionen_log.hinzufuegen(f"Kopiert: {quelle.name} -> {ziel}")
            except OSError as exc:
                self.aktionen_log.hinzufuegen(f"Fehler beim Kopieren von '{quelle.name}': {exc}")

        self.set_fuesszeile(f"{kopiert_anzahl} Datei(en) nach '{zielordner}' kopiert.")

    def kopiere_in_aktengrundpfad(self) -> None:
        grundpfad_str = (self.konfig.get("aktengrundpfad") or "").strip()
        if not grundpfad_str:
            messagebox.showwarning(
                "Aktengrundpfad fehlt",
                "In der Konfiguration ist kein Aktengrundpfad hinterlegt.",
                parent=self.root,
            )
            return

        key, info = self._hole_ausgewaehlten_eintrag()
        if not key or not info:
            return

        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        eintrag = bekannte.get(key)
        if not eintrag:
            return

        quelldateien = self._sammle_quelldateien_fuer_eintrag(eintrag)
        if not quelldateien:
            messagebox.showwarning(
                "Keine Dateien",
                "Für diese Akte sind keine heruntergeladenen Dateien vorhanden.",
                parent=self.root,
            )
            return

        az_roh = (eintrag.get("eigenes_az") or "").strip()
        parsed_az = parse_und_normalisiere_az(az_roh)
        az_geaendert = False

        if parsed_az is None:
            self.set_fuesszeile("Aktenzeichen angeben (nn/nnn)...")
            ergebnis = self._oeffne_az_dialog(
                titel=f"{PROGRAMMTITEL} – Aktenzeichen angeben",
                kopfzeile=f"Aktenzeichen angeben für '{eintrag.get('aktenzeichen', '')}' (nur Zahlen):",
                initial_az=az_roh,
                initial_bemerkung=eintrag.get("bemerkung", ""),
                mit_bemerkung=False,
                pflicht_zwei_teile=True,
            )
            if ergebnis is None:
                self.set_fuesszeile("Vorgang abgebrochen – kein gültiges Aktenzeichen.")
                return

            parsed_az = parse_und_normalisiere_az(ergebnis["az"])
            if parsed_az is None:
                msg = (
                    "Ungültiges Aktenzeichen. Erwartet werden zwei Zahlen getrennt durch '/', "
                    "zum Beispiel 26/280."
                )
                self.aktionen_log.hinzufuegen(msg)
                messagebox.showwarning("Ungültiges Aktenzeichen", msg, parent=self.root)
                return

            eintrag["eigenes_az"] = f"{parsed_az[0]}/{parsed_az[1]}"
            az_geaendert = True

        nn, nnn = parsed_az
        rubrum_geaendert = self._aktualisiere_rubrum_aus_siu_fuer_eintrag(bekannte, eintrag, nn, nnn)

        zielordner = Path(grundpfad_str).expanduser() / nn / nnn
        try:
            zielordner.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.aktionen_log.hinzufuegen(f"Fehler beim Erstellen von '{zielordner}': {exc}")
            messagebox.showerror("Fehler", f"Zielverzeichnis konnte nicht erstellt werden:\n{exc}", parent=self.root)
            return

        kopiert_anzahl = 0
        for quelle in quelldateien:
            ziel = naechster_freier_dateiname_zeitstempel(zielordner, quelle.name)
            try:
                shutil.copy2(quelle, ziel)
                kopiert_anzahl += 1
                self.aktionen_log.hinzufuegen(f"Aktenablage: {quelle.name} -> {ziel}")
            except OSError as exc:
                self.aktionen_log.hinzufuegen(f"Fehler beim Kopieren von '{quelle.name}': {exc}")

        if kopiert_anzahl > 0:
            eintrag["bearbeitet"] = True
            speichere_bekannte_akten(self.freigabe_pfade["bekannte_akten"], bekannte, self.aktionen_log)
            self.aktionen_log.hinzufuegen(
                f"Akte '{eintrag.get('aktenzeichen', '')}' nach Speichern automatisch als bearbeitet markiert."
            )
            self.aktualisiere_akten_liste()
        elif az_geaendert or rubrum_geaendert:
            speichere_bekannte_akten(self.freigabe_pfade["bekannte_akten"], bekannte, self.aktionen_log)
            self.aktualisiere_akten_liste()

        self.set_fuesszeile(f"{kopiert_anzahl} Datei(en) nach '{zielordner}' kopiert.")

    def oeffne_akte_in_soko_iur(self) -> None:
        fehlermeldung_pfad = (
            "Die SokoIur Aktenverwaltung konnte nicht gefunden werden. "
            "Bitte wenden Sie sich an die Administration"
        )
        exe_pfad = ermittle_aktes_exe_pfad(self.konfig.get("sokolur_akte_pfad"), siu=self.siu_manager)
        if exe_pfad is None:
            self.aktionen_log.hinzufuegen(fehlermeldung_pfad)
            messagebox.showerror("SokoIur Aktenverwaltung", fehlermeldung_pfad, parent=self.root)
            return

        key, info = self._hole_ausgewaehlten_eintrag()
        if not key or not info:
            return

        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        eintrag = bekannte.get(key)
        if not eintrag:
            return

        az_roh = (eintrag.get("eigenes_az") or "").strip()
        parsed_az = parse_und_normalisiere_az(az_roh)

        if parsed_az is None:
            self.set_fuesszeile("Aktenzeichen angeben (nn/nnn)...")
            ergebnis = self._oeffne_az_dialog(
                titel=f"{PROGRAMMTITEL} – Aktenzeichen angeben",
                kopfzeile=f"Aktenzeichen angeben für '{eintrag.get('aktenzeichen', '')}' (nur Zahlen):",
                initial_az=az_roh,
                initial_bemerkung=eintrag.get("bemerkung", ""),
                mit_bemerkung=False,
                pflicht_zwei_teile=True,
            )
            if ergebnis is None:
                self.set_fuesszeile("Vorgang abgebrochen – kein gültiges Aktenzeichen.")
                return

            parsed_az = parse_und_normalisiere_az(ergebnis["az"])
            if parsed_az is None:
                msg = (
                    "Ungültiges Aktenzeichen. Erwartet werden zwei Zahlen getrennt durch '/', "
                    "zum Beispiel 26/280."
                )
                self.aktionen_log.hinzufuegen(msg)
                messagebox.showwarning("Ungültiges Aktenzeichen", msg, parent=self.root)
                return

            eintrag["eigenes_az"] = f"{parsed_az[0]}/{parsed_az[1]}"
            self._aktualisiere_rubrum_aus_siu_fuer_eintrag(bekannte, eintrag, parsed_az[0], parsed_az[1])
            speichere_bekannte_akten(self.freigabe_pfade["bekannte_akten"], bekannte, self.aktionen_log)
            self.aktualisiere_akten_liste()

        az_wert = f"{parsed_az[0]}/{parsed_az[1]}"
        arg_az = f"-az{az_wert}"
        try:
            subprocess.Popen([str(exe_pfad), arg_az], cwd=str(exe_pfad.parent))
            self.aktionen_log.hinzufuegen(f"Gestartet: {exe_pfad} {arg_az}")
            self.set_fuesszeile(f"SokoIur Akte geöffnet mit {arg_az}")
        except Exception as exc:
            self.aktionen_log.hinzufuegen(f"Fehler beim Starten von '{exe_pfad}': {exc}")
            messagebox.showerror("Fehler", fehlermeldung_pfad, parent=self.root)

    def bearbeite_az_und_bemerkung(self) -> None:
        key, info = self._hole_ausgewaehlten_eintrag()
        if not key or not info:
            return

        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        eintrag = bekannte.get(key)
        if not eintrag:
            return

        akte_bez = eintrag.get("aktenzeichen", "")
        self.set_fuesszeile(f"Bearbeite AZ und Bemerkung für '{akte_bez}'...")

        ergebnis = self._oeffne_az_dialog(
            titel=f"{PROGRAMMTITEL} – AZ & Bemerkung",
            kopfzeile=f"Akte: {akte_bez} (Stand {eintrag.get('stand_der_akte', '')}) – AZ nur Zahlen",
            initial_az=eintrag.get("eigenes_az", ""),
            initial_bemerkung=eintrag.get("bemerkung", ""),
            mit_bemerkung=True,
            pflicht_zwei_teile=False,
        )

        if ergebnis is None:
            self.set_fuesszeile("Bearbeitung von AZ & Bemerkung abgebrochen.")
            return

        eintrag["eigenes_az"] = ergebnis["az"]
        eintrag["bemerkung"] = ergebnis["bemerkung"]
        parsed_az = parse_und_normalisiere_az(eintrag["eigenes_az"])
        if parsed_az is not None:
            self._aktualisiere_rubrum_aus_siu_fuer_eintrag(bekannte, eintrag, parsed_az[0], parsed_az[1])

        speichere_bekannte_akten(self.freigabe_pfade["bekannte_akten"], bekannte, self.aktionen_log)
        self.aktionen_log.hinzufuegen(
            f"Gespeichert für '{akte_bez}': AZ='{eintrag['eigenes_az']}', Bemerkung='{eintrag['bemerkung']}'"
        )
        self.aktualisiere_akten_liste()

    def loesche_ausgewaehlte_akte(self) -> None:
        key, info = self._hole_ausgewaehlten_eintrag()
        if not key or not info:
            return

        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        eintrag = bekannte.get(key)
        if not eintrag:
            self.aktionen_log.hinzufuegen("Eintrag nicht in bekannte_akten.json gefunden.")
            return

        az_anzeige = eintrag.get("aktenzeichen", "")
        stand_anzeige = eintrag.get("stand_der_akte", "")
        ordner = self._ermittle_ordner_fuer_eintrag(eintrag)

        self.set_fuesszeile(f"Lösche Eintrag '{az_anzeige}'...")
        bestaetigt = messagebox.askyesno(
            "Eintrag und Dateien löschen",
            f"Soll der Eintrag '{az_anzeige}' (Stand {stand_anzeige}) inklusive aller "
            f"zugehörigen Dateien im Ordner\n\n{ordner}\n\nendgültig gelöscht werden?",
            parent=self.root,
        )
        if not bestaetigt:
            self.set_fuesszeile("Löschen abgebrochen.")
            return

        for _, dateipfad_str in (eintrag.get("dateien") or {}).items():
            try:
                p = Path(dateipfad_str)
                if p.exists() and p.is_file():
                    os.chmod(p, stat.S_IWRITE)
                    p.unlink()
            except OSError as exc:
                self.aktionen_log.hinzufuegen(f"Warnung beim Löschen von Datei '{dateipfad_str}': {exc}")

        try:
            downloads_root = self.freigabe_pfade["downloads"].resolve()
            ziel_resolved = ordner.resolve()
            if (
                ziel_resolved.exists()
                and ziel_resolved != downloads_root
                and downloads_root in ziel_resolved.parents
            ):
                shutil.rmtree(ziel_resolved, onerror=_entferne_schreibschutz_und_loesche)
                if ziel_resolved.exists():
                    self.aktionen_log.hinzufuegen(
                        f"Warnung: Ordner '{ziel_resolved}' konnte nicht vollständig gelöscht werden (ggf. Datei geöffnet)."
                    )
                else:
                    self.aktionen_log.hinzufuegen(f"Aktenordner gelöscht: {ziel_resolved}")
        except Exception as exc:
            self.aktionen_log.hinzufuegen(f"Warnung beim Löschen des Ordners '{ordner}': {exc}")

        bekannte.pop(key, None)
        speichere_bekannte_akten(self.freigabe_pfade["bekannte_akten"], bekannte, self.aktionen_log)
        self.aktionen_log.hinzufuegen(f"Eintrag gelöscht: {az_anzeige} (Stand {stand_anzeige})")
        self.aktualisiere_akten_liste()

    def _bei_doppelklick_auf_akte(self, event) -> None:
        zeile_id = self.tree.identify_row(event.y)
        spalte_id = self.tree.identify_column(event.x)
        if not zeile_id or spalte_id == "#1":
            return
        self.tree.selection_set(zeile_id)
        info = self._eintrag_nach_iid.get(zeile_id)
        if info:
            oeffne_ordner_im_explorer(info["ordner"], self.aktionen_log)

    def aktualisiere_akten_liste(self) -> None:
        self.set_fuesszeile("Aktualisiere Aktenliste...")
        aktuelle_breiten = self._lese_aktuelle_spaltenbreiten()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._eintrag_nach_iid.clear()

        for col_id, breite in aktuelle_breiten.items():
            if col_id in self.tree["columns"]:
                self.tree.column(col_id, width=max(35, int(breite)))

        bekannte = lade_bekannte_akten(self.freigabe_pfade["bekannte_akten"], self.aktionen_log)
        heruntergeladene = []

        for key, eintrag in bekannte.items():
            dateien = eintrag.get("dateien") or {}
            if not dateien:
                continue

            dl_zeit = eintrag.get("heruntergeladen_am") or eintrag.get("zuerst_gesehen") or ""
            ordner_pfad = self._ermittle_ordner_fuer_eintrag(eintrag)
            datei_arten = ", ".join(sorted(k.upper() for k in dateien.keys()))
            groesse_mb = berechne_verzeichnis_groesse_mb(ordner_pfad)
            checkbox_zeichen = "☑" if bool(eintrag.get("bearbeitet", False)) else "☐"
            gericht_anzeige = kuerze_gericht_bezeichnung(eintrag.get("gericht", ""))

            heruntergeladene.append({
                "key": key,
                "sort_key": dl_zeit,
                "erledigt": checkbox_zeichen,
                "stand": eintrag.get("stand_der_akte", ""),
                "downloaddatum": formatiere_download_datum(dl_zeit),
                "aktenzeichen": eintrag.get("aktenzeichen", ""),
                "gericht": gericht_anzeige,
                "dateien": datei_arten,
                "mb": groesse_mb,
                "az": eintrag.get("eigenes_az", ""),
                "rubrum": eintrag.get("rubrum", ""),
                "bemerkung": eintrag.get("bemerkung", ""),
                "ordner": ordner_pfad,
            })

        heruntergeladene.sort(key=lambda x: x["sort_key"], reverse=True)

        for idx, row in enumerate(heruntergeladene):
            iid = f"akte_{idx}"
            self.tree.insert(
                "",
                tk.END,
                iid=iid,
                values=(
                    row["erledigt"],
                    row["stand"],
                    row["downloaddatum"],
                    row["aktenzeichen"],
                    row["gericht"],
                    row["dateien"],
                    row["mb"],
                    row["az"],
                    row["rubrum"],
                    row["bemerkung"],
                ),
            )
            self._eintrag_nach_iid[iid] = row

        if hasattr(self, "listen_ueberschrift_var"):
            self.listen_ueberschrift_var.set(
                f"{len(heruntergeladene)} Heruntergeladene Akten "
                "(neueste zuerst – Klick auf Checkbox setzt Haken, Doppelklick öffnet den Ordner):"
            )

        self.set_fuesszeile(f"Aktenliste aktuell ({len(heruntergeladene)} Einträge).")
        self.root.update_idletasks()

    def set_status(self, text: str) -> None:
        self.status_var.set(text)
        self.root.update_idletasks()

    def anmelden_starten(self) -> None:
        self.anmelden_ausloesen = True
        self.aktionen_log.hinzufuegen("Anmeldung / Browserstart angefordert.")

    def pruefung_starten(self) -> None:
        if not self.browser_geoeffnet:
            self.anmelden_starten()
            return
        self.pruefung_ausloesen = True
        self.aktionen_log.hinzufuegen("Prüfung der Aktenübersicht angefordert.")

    def portal_neu_laden(self) -> None:
        if not self.browser_geoeffnet:
            self.anmelden_starten()
            return
        self.neu_laden_ausloesen = True
        self.aktionen_log.hinzufuegen("Neuaufruf der Portalseite angefordert.")

    def beenden(self) -> None:
        if self._save_geom_job is not None:
            try:
                self.root.after_cancel(self._save_geom_job)
            except tk.TclError:
                pass
            self._save_geom_job = None
        if self._save_cols_job is not None:
            try:
                self.root.after_cancel(self._save_cols_job)
            except tk.TclError:
                pass
            self._save_cols_job = None
        self._speichere_ui_zustand()
        self.beenden_angefordert = True
        self.aktionen_log.hinzufuegen("Programmende angefordert.")
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def oeffne_konfig_dialog(self) -> None:
        self.set_fuesszeile("Konfiguration geöffnet.")
        dialog = tk.Toplevel(self.root)
        dialog.title(f"{PROGRAMMTITEL} – Konfiguration")
        platziere_fenster_im_hauptfenster(
            self.root,
            dialog,
            spec={"breite": 620, "hoehe": 430},
            default_w=620,
            default_h=430,
        )
        dialog.transient(self.root)
        dialog.grab_set()

        innen = tk.Frame(dialog, padx=14, pady=14)
        innen.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            innen,
            text="Speicherpfad für Downloads & Aktenverlauf (lokale Daten bleiben in %APPDATA%\\AEPortal):",
            anchor="w",
        ).pack(fill=tk.X)

        pfad_zeile = tk.Frame(innen)
        pfad_zeile.pack(fill=tk.X, pady=(4, 8))

        pfad_var = tk.StringVar(value=str(self.freigabe_pfade["freigabe"]))
        tk.Entry(pfad_zeile, textvariable=pfad_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))

        def ordner_waehlen() -> None:
            gewaehlt = filedialog.askdirectory(
                parent=dialog,
                initialdir=pfad_var.get() or str(Path.home()),
                title="Speicherpfad für Downloads und Verlauf auswählen",
            )
            if gewaehlt:
                pfad_var.set(gewaehlt)

        tk.Button(pfad_zeile, text="Durchsuchen...", command=ordner_waehlen).pack(side=tk.RIGHT)

        tk.Label(
            innen,
            text="Aktengrundpfad (für Ablage unter <Grundverzeichnis>/<nn>/<nnn> per '+'-Button):",
            anchor="w",
        ).pack(fill=tk.X)

        grundpfad_zeile = tk.Frame(innen)
        grundpfad_zeile.pack(fill=tk.X, pady=(4, 8))

        grundpfad_var = tk.StringVar(value=str(self.konfig.get("aktengrundpfad") or ""))
        tk.Entry(grundpfad_zeile, textvariable=grundpfad_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8)
        )

        def grundpfad_waehlen() -> None:
            gewaehlt = filedialog.askdirectory(
                parent=dialog,
                initialdir=grundpfad_var.get() or str(Path.home()),
                title="Aktengrundpfad auswählen",
            )
            if gewaehlt:
                grundpfad_var.set(gewaehlt)

        tk.Button(grundpfad_zeile, text="Durchsuchen...", command=grundpfad_waehlen).pack(side=tk.RIGHT)

        tk.Label(
            innen,
            text="Programmpfad SokoIur Akte (Verzeichnis mit Aktes.exe):",
            anchor="w",
        ).pack(fill=tk.X)

        akte_prog_zeile = tk.Frame(innen)
        akte_prog_zeile.pack(fill=tk.X, pady=(4, 10))

        akte_prog_var = tk.StringVar(value=str(self.konfig.get("sokolur_akte_pfad") or ""))
        tk.Entry(akte_prog_zeile, textvariable=akte_prog_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8)
        )

        def akte_prog_waehlen() -> None:
            gewaehlt = filedialog.askdirectory(
                parent=dialog,
                initialdir=akte_prog_var.get() or str(Path.home()),
                title="Programmpfad SokoIur Akte auswählen",
            )
            if gewaehlt:
                akte_prog_var.set(gewaehlt)

        tk.Button(akte_prog_zeile, text="Durchsuchen...", command=akte_prog_waehlen).pack(side=tk.RIGHT)

        schrift_zeile = tk.Frame(innen)
        schrift_zeile.pack(fill=tk.X, pady=(2, 10))

        tk.Label(schrift_zeile, text="Schriftart:", anchor="w").pack(side=tk.LEFT, padx=(0, 6))
        aktuelle_schrift = self.konfig.get("schrift") or {}
        verfuegbare_schriften = sorted(
            {
                "TkDefaultFont",
                "Arial",
                "Calibri",
                "Consolas",
                "Segoe UI",
                "Tahoma",
                "Verdana",
                *tkfont.families(dialog),
            }
        )
        schrift_fam_var = tk.StringVar(value=str(aktuelle_schrift.get("familie") or "TkDefaultFont"))
        schrift_combo = ttk.Combobox(
            schrift_zeile,
            textvariable=schrift_fam_var,
            values=verfuegbare_schriften,
            width=26,
        )
        schrift_combo.pack(side=tk.LEFT, padx=(0, 14))

        tk.Label(schrift_zeile, text="Größe:", anchor="w").pack(side=tk.LEFT, padx=(0, 6))
        schrift_groesse_var = tk.IntVar(value=int(aktuelle_schrift.get("groesse") or 9))
        schrift_spin = tk.Spinbox(
            schrift_zeile,
            from_=7,
            to=24,
            textvariable=schrift_groesse_var,
            width=5,
        )
        schrift_spin.pack(side=tk.LEFT)

        auto_dl_var = tk.BooleanVar(value=bool(self.konfig.get("auto_download", True)))
        pdf_var = tk.BooleanVar(value=bool(self.konfig.get("download_pdf", True)))
        zip_var = tk.BooleanVar(value=bool(self.konfig.get("download_zip", True)))

        tk.Checkbutton(
            innen,
            text="Neue Akten automatisch herunterladen",
            variable=auto_dl_var,
        ).pack(anchor="w")
        tk.Checkbutton(
            innen,
            text="Gesamt-PDF herunterladen (falls vorhanden)",
            variable=pdf_var,
        ).pack(anchor="w")
        tk.Checkbutton(
            innen,
            text="ZIP-Container herunterladen (falls vorhanden)",
            variable=zip_var,
        ).pack(anchor="w", pady=(0, 10))

        def speichern() -> None:
            eingabe = pfad_var.get().strip()
            if not eingabe:
                messagebox.showerror("Fehler", "Bitte einen gültigen Speicherpfad angeben.", parent=dialog)
                return

            try:
                groesse_wert = max(7, min(24, int(schrift_groesse_var.get())))
            except (tk.TclError, ValueError):
                groesse_wert = 9

            familie_wert = schrift_fam_var.get().strip() or "TkDefaultFont"

            neuer_freigabe_pfad = Path(eingabe).expanduser()
            self.freigabe_pfad = neuer_freigabe_pfad
            self.freigabe_pfade = baue_freigabe_pfade(self.freigabe_pfad)
            self._sichere_freigabe_ordner()

            self.konfig["freigabe_pfad"] = str(self.freigabe_pfad)
            self.konfig["aktengrundpfad"] = grundpfad_var.get().strip()
            self.konfig["sokolur_akte_pfad"] = akte_prog_var.get().strip()
            self.konfig["schrift"] = {
                "familie": familie_wert,
                "groesse": groesse_wert,
            }
            self.konfig["auto_download"] = auto_dl_var.get()
            self.konfig["download_pdf"] = pdf_var.get()
            self.konfig["download_zip"] = zip_var.get()
            self.konfig["spaltenbreiten"] = self._lese_aktuelle_spaltenbreiten()

            speichere_lokale_konfiguration(self.konfig, self.aktionen_log)
            self._ordne_button_leiste_an()
            self._wende_schrift_an()
            self.aktionen_log.hinzufuegen(f"Download-/Verlaufspfad geändert auf: {self.freigabe_pfade['freigabe']}")
            self._aktualisiere_akte_version_anzeige()
            self.aktualisiere_akten_liste()
            dialog.destroy()

        btn_box = tk.Frame(innen)
        btn_box.pack(fill=tk.X)
        tk.Button(btn_box, text="Speichern", command=speichern, width=12).pack(side=tk.RIGHT)
        tk.Button(btn_box, text="Abbrechen", command=dialog.destroy, width=12).pack(
            side=tk.RIGHT, padx=(0, 8)
        )

    def oeffne_info_box(self) -> None:
        self.set_fuesszeile("Info-Box geöffnet.")
        if self._info_win is not None and self._info_win.winfo_exists():
            platziere_fenster_im_hauptfenster(
                self.root,
                self._info_win,
                self.konfig["fenster"]["infobox"],
                default_w=680,
                default_h=360,
            )
            self._info_win.lift()
            self._info_win.focus_force()
            return

        info_win = tk.Toplevel(self.root)
        self._info_win = info_win
        info_win.title(f"{PROGRAMMTITEL} – Letzte Aktionen")
        platziere_fenster_im_hauptfenster(
            self.root,
            info_win,
            self.konfig["fenster"]["infobox"],
            default_w=680,
            default_h=360,
        )
        info_win.transient(self.root)

        innen = tk.Frame(info_win, padx=12, pady=12)
        innen.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            innen,
            text=f"Letzte Aktionen (Lokales Log: {LOKAL_LOG_FILE})",
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 6))

        text_feld = scrolledtext.ScrolledText(innen, wrap=tk.WORD, height=15, state=tk.NORMAL)
        text_feld.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        text_feld.insert(tk.END, self.aktionen_log.alle_zeilen())
        text_feld.see(tk.END)
        text_feld.config(state=tk.DISABLED)

        def aktualisieren() -> None:
            text_feld.config(state=tk.NORMAL)
            text_feld.delete("1.0", tk.END)
            text_feld.insert(tk.END, self.aktionen_log.alle_zeilen())
            text_feld.see(tk.END)
            text_feld.config(state=tk.DISABLED)

        def schliessen() -> None:
            ib = lese_fenster_geometrie(info_win)
            if ib:
                self.konfig["fenster"]["infobox"].update(ib)
                try:
                    speichere_lokale_konfiguration(self.konfig)
                except OSError:
                    pass
            if self._info_win is info_win:
                self._info_win = None
            info_win.destroy()

        def bei_configure(event) -> None:
            if event.widget is not info_win:
                return
            ib = lese_fenster_geometrie(info_win)
            if ib:
                self.konfig["fenster"]["infobox"].update(ib)

        info_win.protocol("WM_DELETE_WINDOW", schliessen)
        info_win.bind("<Configure>", bei_configure)

        btn_leiste = tk.Frame(innen)
        btn_leiste.pack(fill=tk.X)
        tk.Button(btn_leiste, text="Aktualisieren", command=aktualisieren, width=14).pack(side=tk.LEFT)
        tk.Button(btn_leiste, text="Schließen", command=schliessen, width=12).pack(side=tk.RIGHT)

    def warte_auf_ui_ereignis(self, page=None) -> str:
        self.anmelden_ausloesen = False
        self.pruefung_ausloesen = False
        self.neu_laden_ausloesen = False

        while (
            not self.anmelden_ausloesen
            and not self.pruefung_ausloesen
            and not self.neu_laden_ausloesen
            and not self.beenden_angefordert
        ):
            try:
                self.root.update()
            except tk.TclError:
                self.beenden_angefordert = True
                return "ende"

            if page is not None:
                try:
                    if page.is_closed():
                        self.aktionen_log.hinzufuegen("Browserfenster wurde geschlossen.")
                        return "browser_geschlossen"
                    page.wait_for_timeout(100)
                except Exception as exc:
                    msg = str(exc).lower()
                    if "target page, context or browser has been closed" in msg or "closed" in msg:
                        self.aktionen_log.hinzufuegen("Browserfenster oder Sitzung wurde geschlossen.")
                        return "browser_geschlossen"
                    self.root.after(100)
            else:
                self.root.after(100)

        if self.beenden_angefordert:
            return "ende"
        if self.anmelden_ausloesen:
            return "anmelden"
        if self.neu_laden_ausloesen:
            return "neu_laden"
        return "pruefen"


def main() -> None:
    aktionen_log = AktionenLog(LOKAL_LOG_FILE)
    app = PortalSteuerungApp(aktionen_log)

    aktionen_log.hinzufuegen(
        f"Gestartet ({app._baue_fenstertitel()}). Lokal: {LOKAL_APP_DIR} | Freigabe: {app.freigabe_pfade['freigabe']}"
    )

    while not app.beenden_angefordert:
        while not app.beenden_angefordert and not app.browser_geoeffnet:
            ereignis = app.warte_auf_ui_ereignis(page=None)
            if ereignis == "ende":
                break
            if ereignis == "anmelden":
                app.browser_geoeffnet = True
                app._aktualisiere_session_button()
                break

        if app.beenden_angefordert or not app.browser_geoeffnet:
            break

        _konfiguriere_playwright_browser_pfad(aktionen_log)
        browser_wurde_geschlossen = False

        try:
            browser_geom = berechne_browser_geometrie(
                app.konfig["fenster"].get("browser") or {},
                fallback_w=app.root.winfo_screenwidth(),
                fallback_h=app.root.winfo_screenheight(),
            )
            with sync_playwright() as p:
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(LOKAL_BROWSER_PROFIL),
                    headless=False,
                    accept_downloads=True,
                    no_viewport=True,
                    args=[
                        f"--window-position={browser_geom['x']},{browser_geom['y']}",
                        f"--window-size={browser_geom['breite']},{browser_geom['hoehe']}",
                    ],
                )
                page = context.pages[0] if context.pages else context.new_page()

                aktionen_log.hinzufuegen(f"Öffne Portal: {PORTAL_URL}")
                if oeffne_portal_mit_retry(page, PORTAL_URL, aktionen_log):
                    app.set_status("Bitte im Browser einloggen und dann 'Prüfen' klicken.")
                    app.set_fuesszeile("Warte auf Login im Browser...")
                else:
                    app.set_status(
                        "Verbindung zum Portal fehlgeschlagen (ERR_CONNECTION_RESET). "
                        "Prüfen Sie Netzwerk/Proxy/Firewall oder klicken Sie 'Portal-Seite neu laden'."
                    )

                while not app.beenden_angefordert:
                    ereignis = app.warte_auf_ui_ereignis(page=page)
                    if ereignis == "ende":
                        bg = lese_browser_geometrie(context, page)
                        if bg:
                            app.speichere_browser_geometrie(bg)
                        break
                    if ereignis == "browser_geschlossen":
                        browser_wurde_geschlossen = True
                        break

                    if ereignis == "neu_laden":
                        app.set_status("Lade Portalseite neu...")
                        if oeffne_portal_mit_retry(page, PORTAL_URL, aktionen_log):
                            app.set_status("Seite geladen. Bitte einloggen und 'Prüfen' klicken.")
                        else:
                            app.set_status("Neuaufruf fehlgeschlagen – Details unter 'Info -> Letzte Aktionen'.")
                        continue

                    try:
                        bg = lese_browser_geometrie(context, page)
                        if bg:
                            app.speichere_browser_geometrie(bg)

                        app.set_status("Prüfe Aktenübersicht...")
                        aktionen_log.hinzufuegen("Prüfe, ob Aktenübersicht-Tabelle vorhanden ist...")
                        tabelle_count = page.locator("table.table tbody.table-data tr:not(.lfr-template)").count()
                        if tabelle_count == 0:
                            hinweis = "Bitte erst beim Akteneinsichtsportal anmelden, dann noch einmal Prüfen klicken"
                            aktionen_log.hinzufuegen(hinweis)
                            app.set_status(hinweis)
                            messagebox.showinfo("Anmeldung erforderlich", hinweis, parent=app.root)
                            continue

                        aktionen_log.hinzufuegen("Analysiere Aktenübersicht...")
                        html = page.content()
                        aktuelle_akten = parse_akten_tabelle(html)

                        bekannte = lade_bekannte_akten(app.freigabe_pfade["bekannte_akten"], aktionen_log)
                        zu_ladende_akten: list[tuple[dict, str]] = []
                        for akte in aktuelle_akten:
                            vorhanden = bekannte.get(akte["key"])
                            braucht_dl, grund = pruefe_ob_akte_download_braucht(
                                akte,
                                vorhanden,
                                app.freigabe_pfade["downloads"],
                                app.konfig,
                            )
                            if braucht_dl:
                                zu_ladende_akten.append((akte, grund))

                        neu_anzahl = sum(1 for _, g in zu_ladende_akten if g == "neu")
                        nachlade_anzahl = len(zu_ladende_akten) - neu_anzahl

                        aktionen_log.hinzufuegen(
                            f"Geprüft: {len(aktuelle_akten)} Akten gesamt, "
                            f"davon {neu_anzahl} neu und {nachlade_anzahl} mit fehlenden Dateien."
                        )

                        for akte, grund in zu_ladende_akten:
                            vorhanden = bekannte.get(akte["key"]) or {}
                            if grund == "neu":
                                aktionen_log.hinzufuegen(
                                    f"Neue Akte: {akte['aktenzeichen']} | Stand {akte['stand_der_akte']} | {akte['gericht']}"
                                )
                            else:
                                aktionen_log.hinzufuegen(
                                    f"Fehlende Dateien erkannt ({grund}): {akte['aktenzeichen']} | Stand {akte['stand_der_akte']}"
                                )

                            gespeicherte_dateien = dict(vorhanden.get("dateien") or {})
                            gespeicherte_dateien = {
                                k: v for k, v in gespeicherte_dateien.items() if v and Path(v).exists()
                            }
                            jetzt_iso = datetime.now().isoformat(timespec="seconds")

                            if app.konfig.get("auto_download", True):
                                zielordner = ermittle_zielordner(
                                    app.freigabe_pfade["downloads"],
                                    akte["aktenzeichen"],
                                    akte["stand_der_akte"],
                                )
                                basisname = sanitize_filename(
                                    f"{akte['aktenzeichen']}_{akte['stand_der_akte']}"
                                )

                                ex_id = akte.get("xjusticedetail_id", "")
                                row_selector = (
                                    f"table.table tbody.table-data tr:not(.lfr-template)"
                                    f":has(a[href*='{ex_id}'])"
                                    if ex_id
                                    else "table.table tbody.table-data tr:not(.lfr-template)"
                                )

                                if app.konfig.get("download_pdf", True) and akte["pdf_url"]:
                                    pdf_vorhanden = (
                                        gespeicherte_dateien.get("pdf")
                                        and Path(gespeicherte_dateien["pdf"]).exists()
                                    )
                                    if not pdf_vorhanden:
                                        pdf_selector = f"{row_selector} a[title*='Gesamt-PDF']"
                                        pfad = lade_datei_ueber_browser_klick(
                                            page,
                                            pdf_selector,
                                            akte["pdf_url"],
                                            zielordner,
                                            f"{basisname}_gesamt",
                                            "pdf",
                                            aktionen_log,
                                        )
                                        if pfad:
                                            gespeicherte_dateien["pdf"] = str(pfad)

                                if app.konfig.get("download_zip", True) and akte["zip_url"]:
                                    zip_vorhanden = (
                                        gespeicherte_dateien.get("zip")
                                        and Path(gespeicherte_dateien["zip"]).exists()
                                    )
                                    if not zip_vorhanden:
                                        zip_selector = f"{row_selector} a[title*='ZIP-Container']"
                                        pfad = lade_datei_ueber_browser_klick(
                                            page,
                                            zip_selector,
                                            akte["zip_url"],
                                            zielordner,
                                            basisname,
                                            "zip",
                                            aktionen_log,
                                        )
                                        if pfad:
                                            gespeicherte_dateien["zip"] = str(pfad)

                            bekannte[akte["key"]] = {
                                "aktenzeichen": akte["aktenzeichen"],
                                "gericht": akte["gericht"],
                                "kurzrubrum": akte["kurzrubrum"],
                                "stand_der_akte": akte["stand_der_akte"],
                                "abrufbar_bis": akte["abrufbar_bis"],
                                "zuerst_gesehen": vorhanden.get("zuerst_gesehen") or jetzt_iso,
                                "heruntergeladen_am": (
                                    jetzt_iso if gespeicherte_dateien else vorhanden.get("heruntergeladen_am", "")
                                ),
                                "dateien": gespeicherte_dateien,
                                "eigenes_az": vorhanden.get("eigenes_az", ""),
                                "rubrum": vorhanden.get("rubrum", ""),
                                "bemerkung": vorhanden.get("bemerkung", ""),
                                "bearbeitet": bool(vorhanden.get("bearbeitet", False)),
                            }

                        speichere_bekannte_akten(app.freigabe_pfade["bekannte_akten"], bekannte, aktionen_log)
                        app.aktualisiere_akten_liste()
                        app.set_status(
                            f"Fertig ({neu_anzahl} neu, {nachlade_anzahl} nachgeladen). Für erneute Prüfung 'Prüfen' klicken."
                        )

                    except Exception as exc:
                        msg = str(exc).lower()
                        if "target page, context or browser has been closed" in msg or "closed" in msg:
                            aktionen_log.hinzufuegen("Browserfenster wurde während der Prüfung geschlossen.")
                            browser_wurde_geschlossen = True
                            break
                        aktionen_log.hinzufuegen(f"Fehler bei der Prüfung: {exc}")
                        app.set_status("Fehler bei der Prüfung – Details unter 'Info -> Letzte Aktionen'.")

                try:
                    bg = lese_browser_geometrie(context, page)
                    if bg:
                        app.speichere_browser_geometrie(bg)
                except Exception:
                    pass
                try:
                    context.close()
                except Exception:
                    pass
        except Exception as exc:
            msg = str(exc).lower()
            if "target page, context or browser has been closed" in msg or "closed" in msg:
                browser_wurde_geschlossen = True
            else:
                aktionen_log.hinzufuegen(f"Fehler in der Browser-Sitzung: {exc}")
                app.set_status("Browserfehler – Details unter 'Info -> Letzte Aktionen'.")

        if browser_wurde_geschlossen and not app.beenden_angefordert:
            app.browser_geoeffnet = False
            app._aktualisiere_session_button()
            app.set_status("Browser geschlossen. Bitte 'Anmelden' klicken, um ihn erneut zu öffnen.")
            app.set_fuesszeile("Browser geschlossen.")
            app._speichere_ui_zustand()

    app._speichere_ui_zustand()
    try:
        app.root.destroy()
    except tk.TclError:
        pass


if __name__ == "__main__":
    main()
