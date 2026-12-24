"""Zentrale Adressverwaltung für SokoIur"""

import platform
import re
import shutil
import struct
import sys
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import messagebox, ttk

# Gemeinsamen Kern (si_core) und Akte-Konfiguration auch bei direktem Skriptstart auffindbar machen
_CURRENT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _CURRENT_DIR.parent
_SI_CORE_DIR = _PROJECT_ROOT / "si_core"
for _p in (_CURRENT_DIR, _PROJECT_ROOT, _SI_CORE_DIR):
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from si_core import (
    AdressRepository,
    DbConfig,
    OfflineStore,
    SiuManager,
    baue_offline_pg_db_config,
    cx_datum_zeit,
    detect_and_decode,
    get_ini_ci,
    get_int_flexible,
    get_special_folder_26,
    lese_aktiven_db_modus,
    pruefe_offline_pg_verfuegbar,
    read_ini_safe,
    write_ini_cp1252,
    write_text_cp1252,
)

from adresse_dialoge import AdresseDialogeMixin
from adresse_suche_vkorr import AdresseSucheVkorrMixin

try:
    from si_core.siu_io import lese_aktiven_basis_pfad
except ImportError:
    lese_aktiven_basis_pfad = None  # type: ignore[assignment]

try:
    from si_core.db_repo import ermittle_wirksame_pg_und_pfad_konfiguration
except ImportError:
    ermittle_wirksame_pg_und_pfad_konfiguration = None  # type: ignore[assignment]

try:
    from akte_config import lade_akte_konfiguration
except ImportError:
    lade_akte_konfiguration = None  # type: ignore[assignment]

try:
    from akte_pg_umschalter import baue_netz_pg_db_config_aus_siu
except ImportError:
    baue_netz_pg_db_config_aus_siu = None  # type: ignore[assignment]

try:
    import pyodbc
except ImportError:
    pyodbc = None

try:
    from version import __version__ as APP_VERSION
except ImportError:
    APP_VERSION = "1.000001"


def get_process_architecture_bits() -> int:
    """Liefert die Architektur des laufenden Prozesses (32 oder 64 Bit)."""
    return struct.calcsize("P") * 8


def check_access_odbc_driver() -> tuple[bool, str]:
    """
    Prüft, ob pyodbc verfügbar ist und ein Microsoft Access ODBC-Treiber
    (*.mdb, *.accdb) passend zur Architektur des Prozesses installiert ist.
    """
    if pyodbc is None:
        return False, "Das Python-Datenbankmodul 'pyodbc' ist nicht verfügbar."

    try:
        drivers = [d.strip() for d in pyodbc.drivers()]
    except Exception as exc:
        return False, f"ODBC-Treiber konnten nicht abgefragt werden ({exc})."

    access_drivers = [
        d for d in drivers
        if "microsoft access driver" in d.lower() and (".mdb" in d.lower() or ".accdb" in d.lower())
    ]
    if not access_drivers:
        return False, "Kein 'Microsoft Access Driver (*.mdb, *.accdb)' gefunden."

    return True, access_drivers[0]


def get_bundled_resource(relative_path: str) -> Path | None:
    """
    Sucht eine eingebettete oder im Programmverzeichnis liegende Ressource
    (z. B. 'SokoIur.ico').
    """
    rel = Path(relative_path)
    candidates: list[Path] = []

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / rel)
        candidates.append(Path(meipass) / rel.name)

    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / rel)
        candidates.append(exe_dir / "_internal" / rel)
        candidates.append(exe_dir / rel.name)
        candidates.append(exe_dir / "_internal" / rel.name)

    script_dir = Path(__file__).resolve().parent
    candidates.append(script_dir / rel)
    candidates.append(script_dir / rel.name)

    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            return candidate
    return None


class SokoIurAdressApp(AdresseSucheVkorrMixin, AdresseDialogeMixin):
    ZEILEN_DEFINITION: list[list[tuple[str, list[str]]]] = [
        [("ID", ["ID"]), ("Stand", ["Stand"])],
        [("Anrede", ["Anrede"]), ("Titel", ["Titel"]), ("Briefanrede", ["Briefanrede"])],
        [("Name", ["Name"])],
        [("Vorname", ["Vorname"])],
        [("Strasse", ["Strasse", "Straße"])],
        [("PLZ", ["PLZ"]), ("Ort", ["Ort"])],
        [
            ("Tel.gesch.", ["TelGeschäftl", "Telgeschäftl", "tel_geschaeftl"]),
            ("Handy gesch.", ["HandyGeschäftl", "Handygeschäftl", "handy_geschaeftl"]),
            ("Fax gesch.", ["FaxGeschäftl", "Faxgeschäftl", "fax_geschaeftl"]),
            ("E-Mail gesch.", ["EMailGeschäftl", "Emailgeschäftl", "email_geschaeftl"]),
            ("WWW", ["Homepage", "homepage"]),
        ],
        [
            ("Tel.priv.", ["TelPrivat", "tel_privat"]),
            ("Handy priv.", ["HandyPrivat", "handy_privat"]),
            ("Fax priv.", ["FaxPrivat", "fax_privat"]),
            ("E-Mail priv.", ["EMailPrivat", "Emailprivat", "email_privat"]),
            ("WWW priv.", ["HomepagePrivat", "homepage_privat"]),
        ],
        [("Kto", ["Kto"]), ("BLZ", ["BLZ"]), ("Bank", ["Bank"])],
        [
            ("Nat.", ["Nationalität", "nationalitaet"]),
            ("Fam.stand", ["Familienstand", "familienstand"]),
            ("Beruf", ["Beruf", "beruf"]),
            ("Funktion", ["Funktion", "funktion"]),
        ],
        [
            ("Geb.datum", ["Geburtsdatum", "geburtsdatum"]),
            ("Geb.name", ["Geburtsname", "geburtsname"]),
            ("Geb.ort", ["Geburtsort", "geburtsort"]),
        ],
        [("Bemerkung 1", ["Bemerkung1", "Bemerkungen1", "bemerkung1", "bemerkungen1"])],
        [("Bemerkung 2", ["Bemerkung2", "Bemerkungen2", "bemerkung2", "bemerkungen2"])],
        [
            ("Cloudlink", ["Cloudlink", "Cloudling", "cloudlink"]),
            ("Cloud-PW", ["Cloudpw", "Cloudpasswort", "cloudpw"]),
        ],
    ]

    NUMERIC_FIELDS = {"Honorar", "Fremdgeld", "Auslagen", "AuslagenB"}
    READONLY_FIELDS = {"ID", "Stand"}

    DEFAULT_FONT_FAMILY = "Segoe UI"
    DEFAULT_FONT_SIZE = 10
    DEFAULT_FIELD_IPADY = 2

    def __init__(self, root: tk.Tk, cmd_param_1: str = "", version: str = APP_VERSION):
        self.root = root
        self.cmd_param_1 = cmd_param_1.strip()
        self.version = version.lstrip("Vv")
        self.auto_offline_fallback: bool = False
        self.offline_hinweis: str = ""
        self.letzter_db_fehler: str = ""

        appdata_root = get_special_folder_26()
        self.pfad_ressourcen: Path = appdata_root / "si_adresse"

        self.siu = SiuManager()
        self.akte_cfg = None
        self.db_cfg = DbConfig(backend="postgres", mdb_spiegel_aktiv=False, akten_mdb_spiegel_aktiv=False)
        self.repo = AdressRepository(self.siu, self.db_cfg)
        self.offline_store = OfflineStore(self.siu)
        self.aktiv_basis_pfad: Path = self.siu.pfad_netz

        self.akte_fenster_x: int = 10
        self.akte_fenster_y: int = 10
        self.adr_fenster_x: int | None = None
        self.adr_fenster_y: int | None = None
        self.adr_fenster_b: int = 920
        self.adr_fenster_h: int = 620

        self.font_family: str = self.DEFAULT_FONT_FAMILY
        self.font_size: int = self.DEFAULT_FONT_SIZE
        self.field_ipady: int = self.DEFAULT_FIELD_IPADY
        self.akte_exe_modus: str = "cx"
        self.entry_font: tkfont.Font | None = None
        self.label_font: tkfont.Font | None = None

        self.adresse_aktiv: str = ""
        self.suchverknuepfung: str = "AND"
        self.suche_where: str = ""

        self.records: list[dict[str, object]] = []
        self.current_idx: int = -1
        self.field_vars: dict[str, tk.StringVar] = {}
        self.field_widgets: dict[str, ttk.Entry] = {}
        self.label_widgets: list[ttk.Label] = []
        self.field_to_canonical: dict[str, str] = {}
        self.canonical_aliases: dict[str, list[str]] = {}

        self.lokal_siu_einlesen()
        self.ressourcen_bereitstellen()
        self.felder_konfiguration_laden()
        self._pruefe_und_setze_betriebsmodus()
        self.odbc_treiber_pruefen_wenn_noetig()
        self.adressen_laden(order_by="Name", where_sql="", params=())

        if self.cmd_param_1.lower() == "suche":
            self.fenster_aufbauen()
            self.adresse_anzeigen(0 if self.records else -1)
            self.root.after(50, self.suche_dialog_oeffnen)
        else:
            self.adresse_aktiv = self.cmd_param_1
            self.fenster_aufbauen()
            start_idx = self._finde_index_fuer_id(self.adresse_aktiv)
            self.adresse_anzeigen(start_idx)

        self._aktualisiere_fenstertitel_und_leiste()

        if not self.ist_offline_aktiv and self.siu.offline_sync_ausstehend:
            self.root.after(150, self.offline_aenderungen_abgleichen)

    # -----------------------------------------------------------------------
    # Dialog-Helfer
    # -----------------------------------------------------------------------

    def _dialog_parent(self, parent: tk.Misc | None = None) -> tk.Misc | None:
        target = parent if parent is not None else self.root
        try:
            if target is not None and target.winfo_exists():
                return target
        except tk.TclError:
            pass
        return None

    def _msg_info(self, title: str, message: str, parent: tk.Misc | None = None) -> None:
        p = self._dialog_parent(parent)
        if p is not None:
            messagebox.showinfo(title, message, parent=p)
        else:
            messagebox.showinfo(title, message)

    def _msg_warn(self, title: str, message: str, parent: tk.Misc | None = None) -> None:
        p = self._dialog_parent(parent)
        if p is not None:
            messagebox.showwarning(title, message, parent=p)
        else:
            messagebox.showwarning(title, message)

    def _msg_error(self, title: str, message: str, parent: tk.Misc | None = None) -> None:
        p = self._dialog_parent(parent)
        if p is not None:
            messagebox.showerror(title, message, parent=p)
        else:
            messagebox.showerror(title, message)

    def _msg_ask_yes_no(
        self,
        title: str,
        message: str,
        icon: str = messagebox.QUESTION,
        parent: tk.Misc | None = None,
    ) -> bool:
        p = self._dialog_parent(parent)
        if p is not None:
            return bool(messagebox.askyesno(title, message, icon=icon, parent=p))
        return bool(messagebox.askyesno(title, message, icon=icon))

    def _positioniere_im_hauptfenster(self, win: tk.Toplevel, width: int, height: int) -> None:
        self.root.update_idletasks()
        rx = int(self.root.winfo_rootx())
        ry = int(self.root.winfo_rooty())
        rw = int(self.root.winfo_width())
        rh = int(self.root.winfo_height())

        if rw <= 1:
            rw = int(self.adr_fenster_b)
        if rh <= 1:
            rh = int(self.adr_fenster_h)

        eff_w = min(width, max(240, rw))
        eff_h = min(height, max(180, rh))

        pos_x = max(rx, min(rx + (rw - eff_w) // 2, rx + max(0, rw - eff_w)))
        pos_y = max(ry, min(ry + (rh - eff_h) // 2, ry + max(0, rh - eff_h)))
        win.geometry(f"{eff_w}x{eff_h}+{pos_x}+{pos_y}")

    # -----------------------------------------------------------------------
    # Programmressourcen, Betriebsmodus & Konfiguration
    # -----------------------------------------------------------------------

    def ressourcen_bereitstellen(self) -> None:
        try:
            self.pfad_ressourcen.mkdir(parents=True, exist_ok=True)
            bundled_ico = get_bundled_resource("SokoIur.ico")
            if bundled_ico is not None:
                ziel_ico = self.pfad_ressourcen / "SokoIur.ico"
                if not ziel_ico.exists():
                    shutil.copy2(bundled_ico, ziel_ico)
        except OSError:
            pass

    @property
    def ist_offline_aktiv(self) -> bool:
        return bool(self.siu.offline_aktiv or self.auto_offline_fallback)

    def _pruefe_und_setze_betriebsmodus(self) -> None:
        self.auto_offline_fallback = False
        self.offline_hinweis = ""
        self.siu.reload()

        modus_aktes = lese_aktiven_db_modus(self.siu)
        if lese_aktiven_basis_pfad is not None:
            self.aktiv_basis_pfad = lese_aktiven_basis_pfad(self.siu)
        else:
            self.aktiv_basis_pfad = self.siu.pfad_netz

        if lade_akte_konfiguration is not None:
            try:
                akte_cfg, akte_db_cfg = lade_akte_konfiguration(
                    self.siu,
                    force_offline=(modus_aktes == "offline"),
                    pruefe_verfuegbarkeit=False,
                )
                self.akte_cfg = akte_cfg
                self.aktiv_basis_pfad = akte_cfg.effektives_netz_verzeichnis
                self.db_cfg = DbConfig(
                    backend="postgres",
                    mdb_spiegel_aktiv=False,
                    akten_mdb_spiegel_aktiv=False,
                    pg_host=akte_db_cfg.pg_host,
                    pg_port=int(akte_db_cfg.pg_port or 5432),
                    pg_dbname=akte_db_cfg.pg_dbname or "sokoiur_adressen",
                    pg_user=akte_db_cfg.pg_user,
                    pg_password=akte_db_cfg.pg_password,
                    pg_sslmode=akte_db_cfg.pg_sslmode or "prefer",
                )
                self.repo = AdressRepository(self.siu, self.db_cfg)
                if modus_aktes == "offline":
                    self.offline_hinweis = "Offline-Postgres (wie in Aktes eingestellt)"
                return
            except Exception as exc:
                self.letzter_db_fehler = str(exc)

        if modus_aktes == "offline":
            off_pg = baue_offline_pg_db_config(self.siu, mdb_spiegel_aktiv=False)
            self.db_cfg = DbConfig(
                backend="postgres",
                mdb_spiegel_aktiv=False,
                akten_mdb_spiegel_aktiv=False,
                pg_host=off_pg.pg_host,
                pg_port=off_pg.pg_port,
                pg_dbname=off_pg.pg_dbname,
                pg_user=off_pg.pg_user,
                pg_password=off_pg.pg_password,
                pg_sslmode=off_pg.pg_sslmode,
            )
            self.repo = AdressRepository(self.siu, self.db_cfg)
            self.offline_hinweis = "Offline-Postgres (wie in Aktes eingestellt)"
            off_ok, off_grund, _ = pruefe_offline_pg_verfuegbar(self.siu, timeout_sek=1.5)
            if not off_ok:
                self.offline_hinweis = f"Offline-Postgres prüfen ({off_grund})"
            return

        if baue_netz_pg_db_config_aus_siu is not None:
            netz_pg = baue_netz_pg_db_config_aus_siu(self.siu, fallback_cfg=self.db_cfg)
            self.db_cfg = DbConfig(
                backend="postgres",
                mdb_spiegel_aktiv=False,
                akten_mdb_spiegel_aktiv=False,
                pg_host=netz_pg.pg_host,
                pg_port=int(netz_pg.pg_port or 5432),
                pg_dbname=netz_pg.pg_dbname or "sokoiur_adressen",
                pg_user=netz_pg.pg_user,
                pg_password=netz_pg.pg_password,
                pg_sslmode=netz_pg.pg_sslmode or "prefer",
            )
            self.repo = AdressRepository(self.siu, self.db_cfg)

        if ermittle_wirksame_pg_und_pfad_konfiguration is not None:
            info = ermittle_wirksame_pg_und_pfad_konfiguration(
                self.siu,
                self.db_cfg,
                gewuenschter_modus="network",
                timeout_sek=1.5,
            )
            if not info.get("ok"):
                self.letzter_db_fehler = str(info.get("grund") or "")

    def _braucht_access_odbc(self) -> bool:
        if self.ist_offline_aktiv:
            return False
        return self.db_cfg.backend == "mdb"

    def odbc_treiber_pruefen_wenn_noetig(self) -> None:
        if not self._braucht_access_odbc():
            return
        ok, detail = check_access_odbc_driver()
        if ok:
            return
        bits = get_process_architecture_bits()
        meldung = (
            f"Der erforderliche Datenbanktreiber für Microsoft Access (*.mdb, *.accdb) "
            f"wurde für die {bits}-Bit-Architektur nicht gefunden.\n\n"
            f"Ursache: {detail}\n\n"
            f"Bitte installieren Sie die Microsoft Access Database Engine ({bits}-Bit)."
        )
        self._msg_error("Fehlender Datenbanktreiber – Programmabbruch", meldung)
        try:
            self.root.destroy()
        except Exception:
            pass
        sys.exit(1)

    def _find_lokal_siu(self) -> Path | None:
        for name in ("lokal.siu", "Lokal.siu"):
            p = self.siu.pfad_lokal / name
            if p.exists():
                return p
        return None

    def lokal_siu_einlesen(self) -> None:
        self.siu.reload()
        siu_path = self._find_lokal_siu()
        if siu_path is None:
            missing_path = self.siu.pfad_lokal / "lokal.siu"
            self._msg_error(
                "Achtung!",
                f"Die Konfigurationsdatei {missing_path} fehlt!\nDas Programm wird nun abgebrochen!",
            )
            self.root.destroy()
            sys.exit(1)

        cp = read_ini_safe(siu_path)
        self.akte_fenster_x = get_int_flexible(cp, "AkteFenster", "X", 10)
        self.akte_fenster_y = get_int_flexible(cp, "AkteFenster", "Y", 10)

        x_raw = get_ini_ci(cp, "AdresseFenster", "X", "")
        y_raw = get_ini_ci(cp, "AdresseFenster", "Y", "")
        b_raw = get_ini_ci(cp, "AdresseFenster", "Breite", "")
        h_raw = get_ini_ci(cp, "AdresseFenster", "Höhe", "")

        if x_raw:
            self.adr_fenster_x = get_int_flexible(cp, "AdresseFenster", "X", self.akte_fenster_x)
        if y_raw:
            self.adr_fenster_y = get_int_flexible(cp, "AdresseFenster", "Y", self.akte_fenster_y)
        if b_raw:
            b_val = get_int_flexible(cp, "AdresseFenster", "Breite", 920)
            if b_val >= 360:
                self.adr_fenster_b = b_val
        if h_raw:
            h_val = get_int_flexible(cp, "AdresseFenster", "Höhe", 620)
            if h_val >= 240:
                self.adr_fenster_h = h_val

        saved_family = get_ini_ci(cp, "AdressDarstellung", "Schriftart", self.DEFAULT_FONT_FAMILY)
        if saved_family:
            self.font_family = saved_family
        saved_size = get_int_flexible(cp, "AdressDarstellung", "Schriftgroesse", self.DEFAULT_FONT_SIZE)
        if 7 <= saved_size <= 24:
            self.font_size = saved_size
        saved_ipady = get_int_flexible(cp, "AdressDarstellung", "FeldHoehe", self.DEFAULT_FIELD_IPADY)
        if 0 <= saved_ipady <= 14:
            self.field_ipady = saved_ipady

        self.akte_exe_modus = self.siu.akte_exe_modus
        self.offline_store = OfflineStore(self.siu)
        self._pruefe_und_setze_betriebsmodus()

    def speichere_darstellung_einstellungen(self) -> None:
        try:
            target_ini = self._find_lokal_siu() or self.siu.lokal_siu_path
            cp = read_ini_safe(target_ini)
            if not cp.has_section("AdressDarstellung"):
                cp.add_section("AdressDarstellung")
            cp.set("AdressDarstellung", "Schriftart", self.font_family)
            cp.set("AdressDarstellung", "Schriftgroesse", str(self.font_size))
            cp.set("AdressDarstellung", "FeldHoehe", str(self.field_ipady))
            write_ini_cp1252(target_ini, cp)

            self.siu.set_akte_exe_modus(self.akte_exe_modus)
        except Exception as exc:
            self._msg_warn("Hinweis", f"Einstellungen konnten nicht gespeichert werden:\n{exc}")

    def speichere_fenster_geometrie(self) -> None:
        try:
            if not self.root.winfo_exists() or self.root.state() == "iconic":
                return

            self.root.update_idletasks()
            x = int(self.root.winfo_x())
            y = int(self.root.winfo_y())
            w = int(self.root.winfo_width())
            h = int(self.root.winfo_height())

            if w < 300 or h < 200 or x < -3000 or y < -3000:
                return

            target_ini = self._find_lokal_siu() or self.siu.lokal_siu_path
            cp = read_ini_safe(target_ini)
            if not cp.has_section("AdresseFenster"):
                cp.add_section("AdresseFenster")
            cp.set("AdresseFenster", "X", str(x))
            cp.set("AdresseFenster", "Y", str(y))
            cp.set("AdresseFenster", "Breite", str(w))
            cp.set("AdresseFenster", "Höhe", str(h))
            write_ini_cp1252(target_ini, cp)
        except Exception:
            pass

    def _netz_file(self, filename: str) -> Path:
        return getattr(self, "aktiv_basis_pfad", self.siu.pfad_netz) / filename

    def _lokal_file(self, filename: str) -> Path:
        return self.siu.pfad_lokal / filename

    def aktualisiere_datenstand(self, mit_ticks: bool = False) -> None:
        try:
            self.siu.aktualisiere_datenstand("adressen.mdb", mit_ticks=mit_ticks)
        except Exception:
            pass

    def schreibe_adresswahl_siu(self, wert: str) -> None:
        wahl_file = self._lokal_file("Adresswahl.siu")
        try:
            write_text_cp1252(wahl_file, str(wert))
        except OSError as exc:
            self._msg_error("Fehler", f"Adresswahl.siu konnte nicht geschrieben werden:\n{exc}")

    # -----------------------------------------------------------------------
    # Offline-Sync & Konfliktlösung
    # -----------------------------------------------------------------------

    def _nahtlos_in_offline_wechseln(self, ursache: str) -> bool:
        self.auto_offline_fallback = True
        self.offline_hinweis = f"Automatischer Offline-Modus ({ursache})"
        try:
            if self.siu.pfad_offline.exists():
                self.siu.set_offline_sync_ausstehend(True)
        except Exception:
            pass
        self._aktualisiere_fenstertitel_und_leiste()
        try:
            return bool(self.offline_store.lade_offline_alle(order_by="Name"))
        except Exception:
            return False

    def _konflikt_dialog_anzeigen(self, off_rec: dict[str, object], on_rec: dict[str, object]) -> str:
        dlg = tk.Toplevel(self.root)
        dlg.title("Konflikt beim Offline-Abgleich")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, 520, 230)

        choice = {"val": "remote"}
        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill=tk.BOTH, expand=True)

        name_txt = f"{off_rec.get('Name', '')}, {off_rec.get('Vorname', '')}".strip(", ")
        ttk.Label(
            frm,
            text=f"Der Eintrag '{name_txt}' wurde sowohl unterwegs als auch im Netz geändert.\n\n"
                 f"Unterwegs-Stand: {off_rec.get('Stand', '')}\n"
                 f"Netz-/DB-Stand:  {on_rec.get('Stand', '')}",
            justify=tk.LEFT,
        ).pack(anchor="w", pady=(0, 14))

        def set_and_close(val: str):
            choice["val"] = val
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.pack(fill=tk.X)
        ttk.Button(btns, text="Netz-Version behalten", command=lambda: set_and_close("remote")).pack(side=tk.LEFT, padx=3)
        ttk.Button(btns, text="Unterwegs-Version übernehmen", command=lambda: set_and_close("local")).pack(side=tk.LEFT, padx=3)
        ttk.Button(btns, text="Als Kopie anlegen", command=lambda: set_and_close("copy")).pack(side=tk.LEFT, padx=3)

        self.root.wait_window(dlg)
        return choice["val"]

    def offline_aenderungen_abgleichen(self) -> None:
        try:
            res = self.offline_store.reconcile_with_repo(
                self.repo,
                conflict_resolver=self._konflikt_dialog_anzeigen,
            )
            self._msg_info(
                "Offline-Abgleich abgeschlossen",
                f"Neu übernommen: {res.pushed_new}\n"
                f"Aktualisiert: {res.pushed_modified}\n"
                f"Konflikte: {res.conflicts}\n"
                f"Aktueller Bestand lokal: {res.pulled_total}",
            )
            self.adressen_laden(order_by="Name", where_sql="", params=())
            self.adresse_anzeigen(0 if self.records else -1)
        except Exception as exc:
            self._nahtlos_in_offline_wechseln(str(exc))
            self._msg_warn(
                "Abgleich später fortsetzen",
                f"Der Abgleich mit dem Netzbestand konnte aktuell nicht abgeschlossen werden:\n{exc}\n\n"
                f"Ihre lokalen Änderungen bleiben gespeichert.",
            )

    # -----------------------------------------------------------------------
    # Datenbankzugriffe (CRUD)
    # -----------------------------------------------------------------------

    def felder_konfiguration_laden(self) -> None:
        self.field_to_canonical.clear()
        self.canonical_aliases.clear()

        for row in self.ZEILEN_DEFINITION:
            for label, aliases in row:
                canon = aliases[0]
                self.canonical_aliases[canon] = list(aliases)
                for al in aliases:
                    self.field_to_canonical[al.lower()] = canon
                self.field_to_canonical[label.lower()] = canon

        felder_file = self._netz_file("AdressenFelder.siu")
        if felder_file.exists():
            text, _ = detect_and_decode(felder_file.read_bytes())
            lines = [ln.rstrip("\n") for ln in text.splitlines()]
            if len(lines) >= 2:
                try:
                    anzahl = int(lines[1].strip())
                except ValueError:
                    anzahl = max(0, len(lines) - 2)
                ende = min(len(lines), 2 + anzahl)
                for idx in range(2, ende):
                    raw = lines[idx].strip()
                    if not raw:
                        continue
                    clean = raw[1:].strip() if raw[0] in ("#", "!") else raw
                    canon = self.field_to_canonical.get(clean.lower())
                    if canon and clean not in self.canonical_aliases[canon]:
                        self.canonical_aliases[canon].append(clean)
                        self.field_to_canonical[clean.lower()] = canon

    def _get_record_value(self, rec: dict[str, object], canon_name: str) -> object:
        aliases = self.canonical_aliases.get(canon_name, [canon_name])
        lower_map = {k.lower(): v for k, v in rec.items()}
        for al in aliases:
            if al.lower() in lower_map:
                return lower_map[al.lower()]
        return ""

    def _matches_like_clause(self, text: str, pattern: str) -> bool:
        regex_parts = ["^"]
        for ch in pattern:
            if ch == "%":
                regex_parts.append(".*")
            else:
                regex_parts.append(re.escape(ch))
        regex_parts.append("$")
        return re.match("".join(regex_parts), text, flags=re.IGNORECASE | re.DOTALL) is not None

    def adressen_laden(self, order_by: str = "Name", where_sql: str = "", params: tuple = ()) -> None:
        self._pruefe_und_setze_betriebsmodus()
        try:
            all_recs = self.repo.lade_alle(order_by=order_by)
            self.records = list(all_recs)
            self.current_idx = 0 if self.records else -1
            self.letzter_db_fehler = ""
        except Exception as exc:
            self.letzter_db_fehler = str(exc)
            ziel_info = (
                f"{self.db_cfg.pg_host or '(kein Host)'}:{self.db_cfg.pg_port}/{self.db_cfg.pg_dbname}"
                if self.db_cfg.backend == "postgres"
                else str(self._netz_file("adressen.mdb"))
            )
            self._msg_error(
                "Datenbankfehler",
                f"Fehler beim Laden der Adressen aus '{ziel_info}' "
                f"(Modus: {lese_aktiven_db_modus(self.siu)}):\n{exc}",
            )
            self.records = []
            self.current_idx = -1
        finally:
            self._aktualisiere_fenstertitel_und_leiste()

    def _finde_index_fuer_id(self, target_id: str) -> int:
        if not self.records or not target_id:
            return 0 if self.records else -1
        target_clean = target_id.strip()
        for idx, rec in enumerate(self.records):
            if str(rec.get("ID", "")).strip() == target_clean:
                return idx
        return 0

    def _build_record_from_ui(self, base_rec: dict[str, object], stand_wert: str) -> dict[str, object]:
        updated = dict(base_rec)
        updated["Stand"] = stand_wert

        for canon_name, var in self.field_vars.items():
            if canon_name.upper() == "ID":
                continue
            aliases = self.canonical_aliases.get(canon_name, [canon_name])
            target_col = aliases[0]
            raw_val = stand_wert if canon_name == "Stand" else var.get()

            if canon_name in self.NUMERIC_FIELDS:
                cleaned = raw_val.strip().replace(",", ".")
                if cleaned == "":
                    updated[target_col] = None
                else:
                    try:
                        updated[target_col] = float(cleaned) if "." in cleaned else int(cleaned)
                    except ValueError:
                        updated[target_col] = raw_val
            else:
                updated[target_col] = raw_val

        return updated

    def speichern_klick(self, silent: bool = False) -> bool:
        if not self.records or self.current_idx < 0 or self.current_idx >= len(self.records):
            return False

        rec = self.records[self.current_idx]
        rec_id = rec.get("ID")
        if rec_id is None or str(rec_id).strip() == "":
            if not silent:
                self._msg_warn("Hinweis", "Datensatz hat keine gültige ID.")
            return False

        stand_wert = cx_datum_zeit()
        if "Stand" in self.field_vars:
            self.field_vars["Stand"].set(stand_wert)

        record_to_save = self._build_record_from_ui(rec, stand_wert)

        try:
            saved = self.repo.speichere_adresse(record_to_save, is_new=False)
            self.records[self.current_idx] = saved
            self._aktualisiere_ds_nummer()
            return True
        except Exception as exc:
            if not silent:
                self._msg_error("Speicherfehler", f"Datensatz konnte nicht gespeichert werden:\n{exc}")
            return False

    def neu_klick(self) -> None:
        try:
            stand_wert = cx_datum_zeit()
            naechste_id = self.siu.naechste_id_holen_und_erhoehen(fallback_start=5)
            new_rec = self.repo.speichere_adresse(
                {"ID": naechste_id, "Stand": stand_wert, "Name": ""},
                is_new=True,
            )

            self.adressen_laden(order_by="Name", where_sql="", params=())
            neu_idx = self._finde_index_fuer_id(str(new_rec.get("ID", "")))
            self.adresse_anzeigen(neu_idx)
        except Exception as exc:
            self._msg_error("Fehler", f"Neuer Datensatz konnte nicht angelegt werden:\n{exc}")

    def loeschen_klick(self) -> None:
        if not self.records or self.current_idx < 0 or self.current_idx >= len(self.records):
            return

        frage = "Möchten Sie den aktuellen Datensatz wirklich löschen? Dies kann nicht rückgängig gemacht werden!"
        if not self._msg_ask_yes_no("Löschen bestätigen", frage):
            return

        rec = self.records[self.current_idx]
        rec_id = rec.get("ID")

        if rec_id is None or str(rec_id).strip() == "":
            self._msg_warn("Hinweis", "Datensatz hat keine gültige ID.")
            return

        mdb_path = self._netz_file("adressen.mdb")
        mdb_conn = None
        try:
            if self.db_cfg.backend == "postgres" and hasattr(self.repo, "_connect_pg"):
                with self.repo._connect_pg() as pconn:
                    with pconn.cursor() as pcur:
                        pcur.execute("DELETE FROM public.adressen WHERE id = %s;", (int(str(rec_id).strip()),))
                    pconn.commit()

            if mdb_path.exists() and self.db_cfg.backend == "mdb":
                if pyodbc is None:
                    raise RuntimeError("pyodbc steht für die MDB-Verbindung nicht zur Verfügung.")
                conn_str = r"DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};" f"DBQ={mdb_path};"
                mdb_conn = pyodbc.connect(conn_str, autocommit=False)
                cur = mdb_conn.cursor()
                cur.execute("DELETE FROM Adressen WHERE [ID] = ?", (int(str(rec_id).strip()),))
                mdb_conn.commit()
                self.aktualisiere_datenstand(mit_ticks=True)

            del self.records[self.current_idx]
            if not self.records:
                self.current_idx = -1
            else:
                self.current_idx = max(0, min(self.current_idx - 1, len(self.records) - 1))
            self.adresse_anzeigen(self.current_idx)
        except Exception as exc:
            if mdb_conn is not None:
                try:
                    mdb_conn.rollback()
                except Exception:
                    pass
            self._msg_error("Fehler", f"Datensatz konnte nicht gelöscht werden:\n{exc}")
        finally:
            if mdb_conn is not None:
                try:
                    mdb_conn.close()
                except Exception:
                    pass

    # -----------------------------------------------------------------------
    # Navigation, Auswahl, Abbruch & Hauptfenster
    # -----------------------------------------------------------------------

    def zurueck_klick(self) -> None:
        if self.current_idx > 0:
            self.adresse_anzeigen(self.current_idx - 1)
        else:
            self.root.bell()

    def vor_klick(self) -> None:
        if 0 <= self.current_idx < len(self.records) - 1:
            self.adresse_anzeigen(self.current_idx + 1)
        else:
            self.root.bell()

    def _beenden_mit_geometrie(self) -> None:
        self.speichere_fenster_geometrie()
        self.root.destroy()

    def waehlen_klick(self) -> None:
        self.speichern_klick(silent=False)
        akt_id = ""
        if "ID" in self.field_vars:
            akt_id = self.field_vars["ID"].get().strip()
        elif self.records and 0 <= self.current_idx < len(self.records):
            akt_id = str(self.records[self.current_idx].get("ID", "")).strip()

        self.adresse_aktiv = akt_id
        self.schreibe_adresswahl_siu(self.adresse_aktiv)
        if not self.ist_offline_aktiv:
            self.aktualisiere_datenstand(mit_ticks=False)
        self._beenden_mit_geometrie()

    def abbruch_klick(self) -> None:
        self.adresse_aktiv = "0"
        self.schreibe_adresswahl_siu("0")
        if not self.ist_offline_aktiv:
            self.aktualisiere_datenstand(mit_ticks=False)
        self._beenden_mit_geometrie()

    def _aktualisiere_ds_nummer(self) -> None:
        if not hasattr(self, "ds_nummer_var"):
            return
        total = len(self.records)
        pos = (self.current_idx + 1) if (total > 0 and self.current_idx >= 0) else 0
        self.ds_nummer_var.set(f"Datensatz {pos} von {total}")

    def _aktualisiere_fenstertitel_und_leiste(self) -> None:
        modus = lese_aktiven_db_modus(self.siu)
        title = f"SokoIur Adressauswahl V{self.version}"
        if self.auto_offline_fallback:
            title += " [OFFLINE (AUTO)]"
        elif modus == "offline" or self.siu.offline_aktiv:
            title += " [OFFLINE-PG]"
        elif self.db_cfg.backend == "postgres":
            title += " [PG]"
        self.root.title(title)

        if hasattr(self, "info_leiste_var"):
            basis = getattr(self, "aktiv_basis_pfad", self.siu.pfad_netz)
            quelle = f"Offline: {basis}" if self.ist_offline_aktiv else f"Netz: {basis}"
            db_ziel = (
                f"{self.db_cfg.pg_host}:{self.db_cfg.pg_port}/{self.db_cfg.pg_dbname}"
                if self.db_cfg.backend == "postgres"
                else str(basis / "adressen.mdb")
            )
            if self.offline_hinweis:
                self.info_leiste_var.set(f"{quelle} | {db_ziel} | {self.offline_hinweis}")
            else:
                self.info_leiste_var.set(f"{quelle} | {db_ziel}")

    def adresse_anzeigen(self, idx: int) -> None:
        if not self.records or idx < 0 or idx >= len(self.records):
            self.current_idx = -1
            for canon_name, var in self.field_vars.items():
                var.set("")
            self._aktualisiere_andere_akten_anzeige(None)
            self._aktualisiere_ds_nummer()
            return

        self.current_idx = idx
        rec = self.records[self.current_idx]

        for canon_name, var in self.field_vars.items():
            val = self._get_record_value(rec, canon_name)
            text_val = "" if val is None else str(val)
            if canon_name in self.NUMERIC_FIELDS and text_val.strip() == "":
                text_val = " "
            var.set(text_val)

        self._aktualisiere_andere_akten_anzeige(rec)
        self._aktualisiere_ds_nummer()

    def _apply_initial_geometry(self) -> None:
        w = max(400, self.adr_fenster_b)
        h = max(300, self.adr_fenster_h)
        if self.adr_fenster_x is not None and self.adr_fenster_y is not None:
            self.root.geometry(f"{w}x{h}+{self.adr_fenster_x}+{self.adr_fenster_y}")
        else:
            self.root.update_idletasks()
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            cx = max(0, (sw - w) // 2)
            cy = max(0, (sh - h) // 2)
            self.root.geometry(f"{w}x{h}+{cx}+{cy}")

    def fenster_aufbauen(self) -> None:
        self._apply_initial_geometry()

        self.entry_font = tkfont.Font(family=self.font_family, size=self.font_size)
        self.label_font = tkfont.Font(family=self.font_family, size=self.font_size)

        icon_candidates = [
            self.pfad_ressourcen / "SokoIur.ico",
            get_bundled_resource("SokoIur.ico"),
            self._lokal_file("Icons/SokoIur.ico"),
        ]
        if platform.system() == "Windows":
            for ic in icon_candidates:
                if ic is not None and ic.exists():
                    try:
                        self.root.iconbitmap(default=str(ic))
                        break
                    except tk.TclError:
                        pass

        top_bar = ttk.Frame(self.root, padding=(10, 6, 10, 4))
        top_bar.pack(fill=tk.X)
        self.ds_nummer_var = tk.StringVar(value="Datensatz 0 von 0")
        ttk.Label(top_bar, textvariable=self.ds_nummer_var, font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT)
        self.info_leiste_var = tk.StringVar()
        ttk.Label(top_bar, textvariable=self.info_leiste_var).pack(side=tk.RIGHT)
        self._aktualisiere_fenstertitel_und_leiste()

        outer_frame = ttk.Frame(self.root, padding=(10, 2, 10, 2))
        outer_frame.pack(fill=tk.BOTH, expand=True)

        canvas = tk.Canvas(outer_frame, highlightthickness=0)
        scrollbar = ttk.Scrollbar(outer_frame, orient=tk.VERTICAL, command=canvas.yview)
        form_frame = ttk.Frame(canvas)

        form_window_id = canvas.create_window((0, 0), window=form_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        def _on_canvas_configure(event):
            canvas.itemconfigure(form_window_id, width=event.width)
            canvas.configure(scrollregion=canvas.bbox("all"))

        form_frame.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind("<Configure>", _on_canvas_configure)

        self.label_widgets.clear()

        for row_idx, row_items in enumerate(self.ZEILEN_DEFINITION):
            row_frame = ttk.Frame(form_frame)
            row_frame.grid(row=row_idx, column=0, sticky="ew", pady=2)
            form_frame.columnconfigure(0, weight=1)

            col_cursor = 0
            for label_text, aliases in row_items:
                canon_name = aliases[0]
                is_readonly = canon_name in self.READONLY_FIELDS
                is_numeric = canon_name in self.NUMERIC_FIELDS

                lbl = ttk.Label(row_frame, text=f"{label_text}:", anchor="e", font=self.label_font)
                lbl.grid(row=0, column=col_cursor, padx=(6, 4), pady=1, sticky="e")
                row_frame.columnconfigure(col_cursor, weight=0)
                self.label_widgets.append(lbl)
                col_cursor += 1

                var = tk.StringVar(value="")
                self.field_vars[canon_name] = var

                justify = tk.RIGHT if is_numeric else tk.LEFT
                state = "readonly" if is_readonly else "normal"
                width_hint = 10 if canon_name in ("ID", "PLZ", "BLZ", "Kto") else 18

                entry = ttk.Entry(
                    row_frame,
                    textvariable=var,
                    width=width_hint,
                    justify=justify,
                    state=state,
                    font=self.entry_font,
                )
                entry.grid(
                    row=0,
                    column=col_cursor,
                    padx=(0, 4 if canon_name == "Cloudpw" else 8),
                    pady=1,
                    ipady=self.field_ipady,
                    sticky="ew",
                )
                row_frame.columnconfigure(col_cursor, weight=1)
                self.field_widgets[canon_name] = entry
                col_cursor += 1

                if canon_name == "Cloudpw":
                    btn_pw = ttk.Button(
                        row_frame,
                        text="🔑",
                        width=3,
                        command=self.cloud_passwort_dialog_oeffnen,
                    )
                    btn_pw.grid(row=0, column=col_cursor, padx=(0, 8), pady=1, sticky="w")
                    row_frame.columnconfigure(col_cursor, weight=0)
                    col_cursor += 1

                if canon_name == "Kto":
                    entry.bind("<FocusOut>", self._on_kto_blur)
                elif canon_name == "BLZ":
                    entry.bind("<FocusOut>", self._on_blz_blur)
                elif canon_name == "PLZ":
                    entry.bind("<FocusOut>", self._on_plz_blur)

            if row_idx == len(self.ZEILEN_DEFINITION) - 1:
                ak_row_frame = ttk.Frame(form_frame)
                ak_row_frame.grid(row=row_idx + 1, column=0, sticky="ew", pady=(4, 2))
                ak_row_frame.columnconfigure(1, weight=1)

                ak_lbl = ttk.Label(ak_row_frame, text="Akten:", anchor="e", font=self.label_font)
                ak_lbl.grid(row=0, column=0, padx=(6, 4), pady=1, sticky="ne")
                self.label_widgets.append(ak_lbl)

                self.andere_akten_text = tk.Text(
                    ak_row_frame,
                    height=2,
                    wrap="word",
                    font=(self.font_family, self.font_size),
                    background="#f8fafc",
                    relief=tk.FLAT,
                    borderwidth=0,
                    padx=2,
                    pady=2,
                    state="disabled",
                )
                self.andere_akten_text.grid(row=0, column=1, padx=(0, 8), pady=1, sticky="ew")

        btn_bar = ttk.Frame(self.root, padding=(10, 8))
        btn_bar.pack(fill=tk.X, side=tk.BOTTOM)

        ttk.Button(btn_bar, text="< Zurück", command=self.zurueck_klick).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Vor >", command=self.vor_klick).pack(side=tk.LEFT, padx=2)

        btn_speichern = tk.Button(
            btn_bar,
            text="Speichern",
            bg="#2e9e44",
            fg="white",
            activebackground="#237d34",
            activeforeground="white",
            relief=tk.RAISED,
            padx=8,
            pady=2,
            command=lambda: self.speichern_klick(False),
        )
        btn_speichern.pack(side=tk.LEFT, padx=(10, 2))

        btn_ok = tk.Button(
            btn_bar,
            text="OK",
            bg="#2e9e44",
            fg="white",
            activebackground="#237d34",
            activeforeground="white",
            relief=tk.RAISED,
            padx=10,
            pady=2,
            command=self.waehlen_klick,
        )
        btn_ok.pack(side=tk.LEFT, padx=2)

        btn_neu = tk.Button(
            btn_bar,
            text="Neu",
            bg="#f2c900",
            fg="black",
            activebackground="#d4b000",
            activeforeground="black",
            relief=tk.RAISED,
            padx=10,
            pady=2,
            command=self.neu_klick,
        )
        btn_neu.pack(side=tk.LEFT, padx=2)

        btn_loeschen = tk.Button(
            btn_bar,
            text="Löschen",
            bg="#d93829",
            fg="white",
            activebackground="#b0281b",
            activeforeground="white",
            relief=tk.RAISED,
            padx=8,
            pady=2,
            command=self.loeschen_klick,
        )
        btn_loeschen.pack(side=tk.LEFT, padx=2)

        ttk.Button(btn_bar, text="Suchen...", command=self.suche_dialog_oeffnen).pack(side=tk.LEFT, padx=(10, 2))
        ttk.Button(btn_bar, text="⚙", width=3, command=self.darstellung_dialog_oeffnen).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_bar, text="Abbrechen", command=self.abbruch_klick).pack(side=tk.RIGHT, padx=2)

        self.root.protocol("WM_DELETE_WINDOW", self.abbruch_klick)
        self.root.bind("<Destroy>", self._on_root_destroy)

    def email_vorlagen_verwaltung_oeffnen(self, feld_canon: str = "EMailGeschäftl") -> None:
        """Öffnet die E-Mail-Vorlagenverwaltung für die aktuell markierte Adresse."""
        import webbrowser
        from tkinter import simpledialog
        from si_core.email_vorlagen import (
            baue_mailto_url,
            bereite_email_text_auf,
            ermittle_adress_emails,
            ermittle_email_vorlagen_pfad,
            lade_email_vorlagen,
            speichere_email_vorlagen,
        )

        rec = self.records[self.current_idx] if (self.records and 0 <= self.current_idx < len(self.records)) else {}
        adr_daten: dict[str, object] = dict(rec) if isinstance(rec, dict) else {}
        for canon_name, var in self.field_vars.items():
            adr_daten[canon_name] = var.get()

        emails = ermittle_adress_emails(adr_daten)
        feld_val = self.field_vars.get(feld_canon).get().strip() if feld_canon in self.field_vars else ""
        empf_default = feld_val or (emails[0][1] if emails else "")

        vorlagen_pfad = ermittle_email_vorlagen_pfad(self.siu.pfad_lokal)
        vorlagen = lade_email_vorlagen(vorlagen_pfad)

        dlg = tk.Toplevel(self.root)
        dlg.title("E-Mail-Vorlagenverwaltung")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 860, 560)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)
        frm.rowconfigure(2, weight=1)

        namen_liste = list(vorlagen.keys())
        start_titel = namen_liste[0] if namen_liste else "Standardanschreiben"
        v_vorlage = tk.StringVar(value=start_titel)
        v_betreff = tk.StringVar(value=vorlagen.get(start_titel, {}).get("betreff", ""))
        v_empf = tk.StringVar(value=empf_default)
        aktueller_key = {"name": start_titel}

        top_bar = ttk.Frame(frm)
        top_bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        top_bar.columnconfigure(1, weight=1)
        ttk.Label(top_bar, text="Vorlage:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        cb_vorlage = ttk.Combobox(top_bar, textvariable=v_vorlage, values=namen_liste, state="readonly")
        cb_vorlage.grid(row=0, column=1, sticky="ew", padx=(0, 6))

        txt_editor = tk.Text(frm, wrap="word", font=self.entry_font or ("Segoe UI", self.font_size), height=14)

        def _lade_in_editor(titel_key: str) -> None:
            aktueller_key["name"] = titel_key
            eintrag = vorlagen.get(titel_key, {"betreff": "", "text": ""})
            v_betreff.set(eintrag.get("betreff", ""))
            txt_editor.delete("1.0", tk.END)
            txt_editor.insert("1.0", eintrag.get("text", ""))

        def _sichere_aktuellen_stand() -> None:
            akt_titel = (aktueller_key["name"] or v_vorlage.get() or "").strip()
            if akt_titel:
                vorlagen[akt_titel] = {
                    "betreff": v_betreff.get().strip(),
                    "text": txt_editor.get("1.0", tk.END).rstrip("\n"),
                }

        def _neue_vorlage() -> None:
            _sichere_aktuellen_stand()
            neu_name = simpledialog.askstring("Neue E-Mail-Vorlage", "Name der neuen Vorlage:", parent=dlg)
            if not neu_name:
                return
            clean = neu_name.strip()
            if not clean:
                return
            if clean not in vorlagen:
                vorlagen[clean] = {"betreff": "Nachricht an {ganzer_name}", "text": "{anrede},\n\n"}
            cb_vorlage["values"] = list(vorlagen.keys())
            v_vorlage.set(clean)
            _lade_in_editor(clean)

        def _umbenennen_vorlage() -> None:
            _sichere_aktuellen_stand()
            alt = aktueller_key["name"]
            if alt not in vorlagen:
                return
            neu_name = simpledialog.askstring("Vorlage umbenennen", "Neuer Name:", initialvalue=alt, parent=dlg)
            if not neu_name:
                return
            clean = neu_name.strip()
            if not clean or clean == alt:
                return
            vorlagen[clean] = vorlagen.pop(alt)
            cb_vorlage["values"] = list(vorlagen.keys())
            v_vorlage.set(clean)
            _lade_in_editor(clean)

        def _loeschen_vorlage() -> None:
            alt = aktueller_key["name"]
            if len(vorlagen) <= 1:
                self._msg_warn("Hinweis", "Mindestens eine Vorlage muss erhalten bleiben.", parent=dlg)
                return
            if not self._msg_ask_yes_no("Vorlage löschen", f"Vorlage '{alt}' wirklich löschen?", parent=dlg):
                return
            vorlagen.pop(alt, None)
            neue_liste = list(vorlagen.keys())
            cb_vorlage["values"] = neue_liste
            ziel = neue_liste[0]
            v_vorlage.set(ziel)
            _lade_in_editor(ziel)

        ttk.Button(top_bar, text="Neu", command=_neue_vorlage).grid(row=0, column=2, padx=(0, 4))
        ttk.Button(top_bar, text="Umbenennen", command=_umbenennen_vorlage).grid(row=0, column=3, padx=(0, 4))
        ttk.Button(top_bar, text="Löschen", command=_loeschen_vorlage).grid(row=0, column=4)

        meta_bar = ttk.Frame(frm)
        meta_bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        meta_bar.columnconfigure(1, weight=1)
        meta_bar.columnconfigure(3, weight=1)
        ttk.Label(meta_bar, text="Betreff:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Entry(meta_bar, textvariable=v_betreff).grid(row=0, column=1, sticky="ew", padx=(0, 10))
        ttk.Label(meta_bar, text="Empfänger:").grid(row=0, column=2, sticky="w", padx=(0, 6))
        ttk.Entry(meta_bar, textvariable=v_empf).grid(row=0, column=3, sticky="ew")

        txt_editor.grid(row=2, column=0, columnspan=2, sticky="nsew")
        _lade_in_editor(v_vorlage.get())

        def _speichern_nur() -> None:
            _sichere_aktuellen_stand()
            speichere_email_vorlagen(vorlagen_pfad, vorlagen)

        def _speichern_und_schliessen() -> None:
            _speichern_nur()
            dlg.destroy()

        def _mail_oeffnen() -> None:
            _speichern_nur()
            subj = bereite_email_text_auf(v_betreff.get().strip(), adr_daten)
            body = bereite_email_text_auf(txt_editor.get("1.0", tk.END).rstrip("\n"), adr_daten)
            empf = v_empf.get().strip()
            if empf:
                webbrowser.open(baue_mailto_url(empf, subj, body))
            else:
                self.root.clipboard_clear()
                self.root.clipboard_append(f"Betreff: {subj}\n\n{body}")
                self.root.update()
                self._msg_info("Zwischenablage", "E-Mail-Text wurde in die Zwischenablage kopiert.", parent=dlg)
            dlg.destroy()

        cb_vorlage.bind("<<ComboboxSelected>>", lambda _e: (_sichere_aktuellen_stand(), _lade_in_editor(v_vorlage.get().strip())))
        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btn_bar, text="Speichern", command=_speichern_nur).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Speichern & Schließen", command=_speichern_und_schliessen).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="E-Mail öffnen", command=_mail_oeffnen).pack(side=tk.LEFT)
        ttk.Button(btn_bar, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _on_root_destroy(self, event) -> None:
        if event.widget is self.root:
            self.speichere_fenster_geometrie()


def main() -> None:
    cmd_1 = sys.argv[1] if len(sys.argv) > 1 else ""
    root = tk.Tk()
    SokoIurAdressApp(root, cmd_param_1=cmd_1, version=APP_VERSION)
    root.mainloop()


if __name__ == "__main__":
    main()