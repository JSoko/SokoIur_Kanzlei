# -*- coding: utf-8 -*-
"""Oeffentliche Einstiegsschnittstelle des gemeinsamen Kerns si_core fuer SokoIur."""
from __future__ import annotations

import atexit
import importlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

_CORE_DIR = Path(__file__).resolve().parent
_AKTE_DIR = _CORE_DIR.parent / "Akte"
_PKG_NAME = (__package__ or "si_core").strip() or "si_core"
_ALIASES_INITIALIZED = False

if str(_AKTE_DIR) not in sys.path:
    sys.path.insert(0, str(_AKTE_DIR))


def _ensure_akte_module_alias(mod_name: str) -> ModuleType | None:
    fq_name = f"{_PKG_NAME}.{mod_name}"
    if fq_name in sys.modules:
        return sys.modules[fq_name]

    mod = sys.modules.get(mod_name)
    if mod is None:
        file_path = _AKTE_DIR / f"{mod_name}.py"
        if not file_path.is_file():
            return None
        spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)

    sys.modules[fq_name] = mod
    return mod


def _init_deferred_akte_aliases() -> None:
    global _ALIASES_INITIALIZED
    if _ALIASES_INITIALIZED:
        return
    _ALIASES_INITIALIZED = True
    for akte_mod in ("fristen", "akte_notizen_ui", "akte_fristen_ui"):
        try:
            _ensure_akte_module_alias(akte_mod)
        except Exception:
            pass


def _load_core_submodule(mod_name: str) -> ModuleType:
    fq_name = f"{_PKG_NAME}.{mod_name}"
    if fq_name in sys.modules:
        return sys.modules[fq_name]

    try:
        mod = importlib.import_module(fq_name)
        if not getattr(mod, "__package__", None):
            mod.__package__ = _PKG_NAME
        return mod
    except ImportError as exc:
        if fq_name in sys.modules:
            del sys.modules[fq_name]
        file_path = _CORE_DIR / f"{mod_name}.py"
        if not file_path.is_file():
            raise ImportError(
                f"Fehler beim Laden von Core-Modul {fq_name}: {exc}"
            ) from exc

    file_path = _CORE_DIR / f"{mod_name}.py"
    spec = importlib.util.spec_from_file_location(fq_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Konnte Core-Modul {fq_name} aus {file_path} nicht laden.")
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = _PKG_NAME
    sys.modules[fq_name] = mod
    spec.loader.exec_module(mod)
    return mod


_ensure_akte_module_alias("siu_io")

_db_repo = _load_core_submodule("db_repo")
_siu_io = _load_core_submodule("siu_io")
_fibu_repo = _load_core_submodule("fibu_repo")
_rvg_repo = _load_core_submodule("rvg_repo")
_wiedervorlagen_repo = _load_core_submodule("wiedervorlagen_repo")
_akten_meta_abgleich = _load_core_submodule("akten_meta_abgleich")
_akten_repo = _load_core_submodule("akten_repo")
_cloud_io = _load_core_submodule("cloud_io")
_offline_store = _load_core_submodule("offline_store")
_rtf_text = _load_core_submodule("rtf_text")
_notizen_repo = _load_core_submodule("notizen_repo")
_passwort_generator = _load_core_submodule("passwort_generator")
_docx_vorlagen = _load_core_submodule("docx_vorlagen")
_portal_io = _load_core_submodule("portal_io")

AbgleichEintrag = _akten_meta_abgleich.AbgleichEintrag
AbgleichErgebnis = _akten_meta_abgleich.AbgleichErgebnis
AktenMetadatenAbgleich = _akten_meta_abgleich.AktenMetadatenAbgleich

AktenRepository = _akten_repo.AktenRepository

AktenCloudZugang = _cloud_io.AktenCloudZugang
lade_akten_cloud_zugang = _cloud_io.lade_akten_cloud_zugang
speichere_akten_cloud_zugang = _cloud_io.speichere_akten_cloud_zugang

DocxVorlageMeta = _docx_vorlagen.DocxVorlageMeta
baue_variablen_kontext = _docx_vorlagen.baue_variablen_kontext
bereinige_vorlagen_dateiname = _docx_vorlagen.bereinige_vorlagen_dateiname
ermittle_briefkopf_vorlagen = _docx_vorlagen.ermittle_briefkopf_vorlagen
ermittle_docx_vorlagen_verzeichnis = _docx_vorlagen.ermittle_docx_vorlagen_verzeichnis
ermittle_standard_briefkopf = _docx_vorlagen.ermittle_standard_briefkopf
ermittle_kategorien_und_schlagwoerter = _docx_vorlagen.ermittle_kategorien_und_schlagwoerter
ersetze_variablen_im_text = _docx_vorlagen.ersetze_variablen_im_text
erzeuge_docx_aus_vorlage = _docx_vorlagen.erzeuge_docx_aus_vorlage
lese_docx_vorlage_text = _docx_vorlagen.lese_docx_vorlage_text
CURSOR_BOOKMARK_NAME = _docx_vorlagen.CURSOR_BOOKMARK_NAME
liste_docx_vorlagen = _docx_vorlagen.liste_docx_vorlagen
loese_vorlagen_vorgaben = _docx_vorlagen.loese_vorlagen_vorgaben
oeffne_docx_und_springe_zu_cursor = _docx_vorlagen.oeffne_docx_und_springe_zu_cursor
parse_schlagwoerter = _docx_vorlagen.parse_schlagwoerter
pruefe_python_docx_verfuegbar = _docx_vorlagen.pruefe_python_docx_verfuegbar
schreibe_docx_vorlage_inhalt = _docx_vorlagen.schreibe_docx_vorlage_inhalt
setze_standard_briefkopf = _docx_vorlagen.setze_standard_briefkopf
speichere_docx_vorlage_metadaten = _docx_vorlagen.speichere_docx_vorlage_metadaten
variablen_katalog_fuer_editor = _docx_vorlagen.variablen_katalog_fuer_editor

ADRESSEN_CREATE_SQL = _db_repo.ADRESSEN_CREATE_SQL
ADRESSEN_SPALTEN = _db_repo.ADRESSEN_SPALTEN
AdressRepository = _db_repo.AdressRepository
DbConfig = _db_repo.DbConfig
OfflinePgJournal = _db_repo.OfflinePgJournal
PostgresKonfliktEintrag = _db_repo.PostgresKonfliktEintrag
PostgresSyncErgebnis = _db_repo.PostgresSyncErgebnis
baue_offline_pg_db_config = _db_repo.baue_offline_pg_db_config
ermittle_ampel_und_db_status = _db_repo.ermittle_ampel_und_db_status
ermittle_wirksame_pg_und_pfad_konfiguration = _db_repo.ermittle_wirksame_pg_und_pfad_konfiguration
offline_pg_schreiben_und_stagen = _db_repo.offline_pg_schreiben_und_stagen
pg_repariere_adressen_schema = _db_repo.pg_repariere_adressen_schema
pruefe_netz_pg_verfuegbar = _db_repo.pruefe_netz_pg_verfuegbar
pruefe_offline_pg_verfuegbar = _db_repo.pruefe_offline_pg_verfuegbar
resolve_active_pg_config = _db_repo.resolve_active_pg_config
spiegle_postgres_nach_offline_pg = _db_repo.spiegle_postgres_nach_offline_pg
synchronisiere_journal_nach_netz_pg = _db_repo.synchronisiere_journal_nach_netz_pg

AKTENKONTO_CREATE_SQL = _fibu_repo.AKTENKONTO_CREATE_SQL
AKTENKONTO_PG_SPALTEN = _fibu_repo.AKTENKONTO_PG_SPALTEN
AKTENKONTO_SPALTEN = _fibu_repo.AKTENKONTO_SPALTEN
AUSGESCHLOSSENE_GEGENKONTEN = _fibu_repo.AUSGESCHLOSSENE_GEGENKONTEN
FibuBuchung = _fibu_repo.FibuBuchung
FibuRepository = _fibu_repo.FibuRepository
FibuSummen = _fibu_repo.FibuSummen
cx_serial_zu_datum = _fibu_repo.cx_serial_zu_datum
datum_zu_cx_serial = _fibu_repo.datum_zu_cx_serial
format_de_betrag = _fibu_repo.format_de_betrag
formatiere_summen_zeile = _fibu_repo.formatiere_summen_zeile
lade_db_config_aus_siu = _fibu_repo.lade_db_config_aus_siu
parse_datum_flexibel = _fibu_repo.parse_datum_flexibel
pg_repariere_aktenkonto_schema = _fibu_repo.pg_repariere_aktenkonto_schema
sync_pending_aktenkonto_to_postgres = _fibu_repo.sync_pending_aktenkonto_to_postgres
werte_buchungen_aus = _fibu_repo.werte_buchungen_aus

AktenNotiz = _notizen_repo.AktenNotiz
NotizFristEintrag = _notizen_repo.NotizFristEintrag
NotizenRepository = _notizen_repo.NotizenRepository
bereinige_notiz_slug = _notizen_repo.bereinige_notiz_slug
extrahiere_titel_aus_markdown = _notizen_repo.extrahiere_titel_aus_markdown
formattiere_markdown_notiz = _notizen_repo.formattiere_markdown_notiz

DEUTSCHE_WOERTER = _passwort_generator.DEUTSCHE_WOERTER
generiere_deutsches_passwort = _passwort_generator.generiere_deutsches_passwort

GERICHT_ERSETZUNGEN = _portal_io.GERICHT_ERSETZUNGEN
WINDOWS_RESERVIERTE_NAMEN = _portal_io.WINDOWS_RESERVIERTE_NAMEN
WINDOWS_VERBOTENE_ZEICHEN = _portal_io.WINDOWS_VERBOTENE_ZEICHEN
berechne_verzeichnis_groesse_mb = _portal_io.berechne_verzeichnis_groesse_mb
bereinige_download_dateinamen = _portal_io.bereinige_download_dateinamen
bilde_stabilen_akten_schluessel = _portal_io.bilde_stabilen_akten_schluessel
extrahiere_dateinamen_aus_header = _portal_io.extrahiere_dateinamen_aus_header
formatiere_download_datum = _portal_io.formatiere_download_datum
kuerze_gericht_bezeichnung = _portal_io.kuerze_gericht_bezeichnung
map_python_type_to_pg = _portal_io.map_python_type_to_pg
naechster_freier_dateiname_nummer = _portal_io.naechster_freier_dateiname_nummer
naechster_freier_dateiname_zeitstempel = _portal_io.naechster_freier_dateiname_zeitstempel
normalisiere_bekannte_akten = _portal_io.normalisiere_bekannte_akten
normalize_odbc_value = _portal_io.normalize_odbc_value
sanitize_filename = _portal_io.sanitize_filename
sanitize_pg_identifier = _portal_io.sanitize_pg_identifier

OfflineReconcileResult = _offline_store.OfflineReconcileResult
OfflineStore = _offline_store.OfflineStore
PostgresSqliteCache = _offline_store.PostgresSqliteCache

rtf_zu_klartext = _rtf_text.rtf_zu_klartext

GebuehrenBaumKnoten = _rvg_repo.GebuehrenBaumKnoten
GebuehrenEintrag = _rvg_repo.GebuehrenEintrag
berechne_dateien_pauschale = _rvg_repo.berechne_dateien_pauschale
berechne_kopien_pauschale = _rvg_repo.berechne_kopien_pauschale
berechne_ptp_pauschale = _rvg_repo.berechne_ptp_pauschale
berechne_rvg21_wertgebuehr = _rvg_repo.berechne_rvg21_wertgebuehr
berechne_rvg25_wertgebuehr = _rvg_repo.berechne_rvg25_wertgebuehr
buche_erstellte_erechnung_postgres = _rvg_repo.buche_erstellte_erechnung_postgres
buche_rechnung_ohne_nr_postgres = _rvg_repo.buche_rechnung_ohne_nr_postgres
ermittle_erech_profile = _rvg_repo.ermittle_erech_profile
format_leistungszeitraum_pipe = _rvg_repo.format_leistungszeitraum_pipe
lade_gebuehren_und_info = _rvg_repo.lade_gebuehren_und_info
lade_gebuehrenbaum = _rvg_repo.lade_gebuehrenbaum
lese_erech_rueckgabe_json = _rvg_repo.lese_erech_rueckgabe_json
parse_leistungszeitraum_datum = _rvg_repo.parse_leistungszeitraum_datum
pruefe_zugferd_erstellt = _rvg_repo.pruefe_zugferd_erstellt
reserviere_naechste_rechnungsnummer = _rvg_repo.reserviere_naechste_rechnungsnummer
schreibe_erech_transfer_csv = _rvg_repo.schreibe_erech_transfer_csv
speichere_gebuehren_feld = _rvg_repo.speichere_gebuehren_feld
vergib_naechste_rechnungsnummer_und_buche = _rvg_repo.vergib_naechste_rechnungsnummer_und_buche

OLE_EPOCH = _siu_io.OLE_EPOCH
ProgramPasswordCrypto = _siu_io.ProgramPasswordCrypto
SiuManager = _siu_io.SiuManager
WinCredentialStore = _siu_io.WinCredentialStore
atomic_write_bytes = _siu_io.atomic_write_bytes
bring_window_to_foreground = _siu_io.bring_window_to_foreground
cx_datum_zeit = _siu_io.cx_datum_zeit
cx_jetzt_timestamp = _siu_io.cx_jetzt_timestamp
detect_and_decode = _siu_io.detect_and_decode
ermittle_siu_datei_pfad = _siu_io.ermittle_siu_datei_pfad
find_pg_tool = _siu_io.find_pg_tool
format_bytes = _siu_io.format_bytes
formatiere_datum_oder_serial = _siu_io.formatiere_datum_oder_serial
get_bundled_resource = _siu_io.get_bundled_resource
get_ini_ci = _siu_io.get_ini_ci
get_int_flexible = _siu_io.get_int_flexible
get_offline_pg_journal_path = _siu_io.get_offline_pg_journal_path
get_pg_sqlite_cache_path = _siu_io.get_pg_sqlite_cache_path
get_special_folder_26 = _siu_io.get_special_folder_26
get_systemstatus_path = _siu_io.get_systemstatus_path
ist_offline_pg_konfiguriert = _siu_io.ist_offline_pg_konfiguriert
ist_systemstatus_online = _siu_io.ist_systemstatus_online
lade_offline_pg_konfig = _siu_io.lade_offline_pg_konfig
lese_akte_version = _siu_io.lese_akte_version
lese_aktiven_basis_pfad = _siu_io.lese_aktiven_basis_pfad
lese_aktiven_db_modus = _siu_io.lese_aktiven_db_modus
lese_rubrum_aus_siu = _siu_io.lese_rubrum_aus_siu
lese_systemstatus = _siu_io.lese_systemstatus
parse_cx_serial_datum = _siu_io.parse_cx_serial_datum
parse_und_normalisiere_az = _siu_io.parse_und_normalisiere_az
parse_verjaehrung_datum = _siu_io.parse_verjaehrung_datum
pruefe_netz_und_postgres_status = _siu_io.pruefe_netz_und_postgres_status
read_ini_safe = _siu_io.read_ini_safe
resolve_pg_password = _siu_io.resolve_pg_password
setze_aktiven_db_modus = _siu_io.setze_aktiven_db_modus
setze_systemstatus_online = _siu_io.setze_systemstatus_online
speichere_offline_pg_konfig = _siu_io.speichere_offline_pg_konfig
starte_akte_programm = _siu_io.starte_akte_programm
teile_az_in_felder = _siu_io.teile_az_in_felder
write_ini_cp1252 = _siu_io.write_ini_cp1252
write_text_cp1252 = _siu_io.write_text_cp1252

STANDARD_ARCHIV_MONATE = _wiedervorlagen_repo.STANDARD_ARCHIV_MONATE
STANDARD_ARCHIV_TAGE = _wiedervorlagen_repo.STANDARD_ARCHIV_TAGE
WIEDERVORLAGEN_CREATE_SQL = _wiedervorlagen_repo.WIEDERVORLAGEN_CREATE_SQL
WIEDERVORLAGEN_INDEX_SQL = _wiedervorlagen_repo.WIEDERVORLAGEN_INDEX_SQL
WIEDERVORLAGEN_SPALTEN = _wiedervorlagen_repo.WIEDERVORLAGEN_SPALTEN
WV_FRIST_TYPEN = _wiedervorlagen_repo.WV_FRIST_TYPEN
WV_TYPEN = _wiedervorlagen_repo.WV_TYPEN
WV_TYP_SYMBOLE = _wiedervorlagen_repo.WV_TYP_SYMBOLE
ErledigungStatsStore = _wiedervorlagen_repo.ErledigungStatsStore
FristenConfig = _wiedervorlagen_repo.FristenConfig
WiedervorlageEintrag = _wiedervorlagen_repo.WiedervorlageEintrag
WiedervorlagenOfflineStore = _wiedervorlagen_repo.WiedervorlagenOfflineStore
WiedervorlagenRepository = _wiedervorlagen_repo.WiedervorlagenRepository
baue_erledigung_queue = _wiedervorlagen_repo.baue_erledigung_queue
berechne_erledigungs_score = _wiedervorlagen_repo.berechne_erledigungs_score
datum_zu_wv_serial = _wiedervorlagen_repo.datum_zu_wv_serial
finde_wv_typ_fuer_taste = _wiedervorlagen_repo.finde_wv_typ_fuer_taste
hat_zukuenftige_wv_fuer_akte = _wiedervorlagen_repo.hat_zukuenftige_wv_fuer_akte
ist_eintrag_im_erledigt_zeitraum = _wiedervorlagen_repo.ist_eintrag_im_erledigt_zeitraum
standard_archiv_stichtag = _wiedervorlagen_repo.standard_archiv_stichtag
standard_archiv_stichtag_monate = _wiedervorlagen_repo.standard_archiv_stichtag_monate
standard_frist_datum_ein_monat = _wiedervorlagen_repo.standard_frist_datum_ein_monat
lade_fristen_config = _wiedervorlagen_repo.lade_fristen_config
parse_wv_datum_flexibel = _wiedervorlagen_repo.parse_wv_datum_flexibel
pg_repariere_wiedervorlagen_schema = _wiedervorlagen_repo.pg_repariere_wiedervorlagen_schema
schreibe_offene_wv_markdown_datei = _wiedervorlagen_repo.schreibe_offene_wv_markdown_datei
wv_serial_zu_datum = _wiedervorlagen_repo.wv_serial_zu_datum

atexit.register(_init_deferred_akte_aliases)

__all__ = [
    "AktenNotiz",
    "NotizFristEintrag",
    "NotizenRepository",
    "DocxVorlageMeta",
    "baue_variablen_kontext",
    "bereinige_vorlagen_dateiname",
    "ermittle_briefkopf_vorlagen",
    "ermittle_docx_vorlagen_verzeichnis",
    "ermittle_standard_briefkopf",
    "ermittle_kategorien_und_schlagwoerter",
    "ersetze_variablen_im_text",
    "erzeuge_docx_aus_vorlage",
    "lese_docx_vorlage_text",
    "CURSOR_BOOKMARK_NAME",
    "liste_docx_vorlagen",
    "loese_vorlagen_vorgaben",
    "oeffne_docx_und_springe_zu_cursor",
    "parse_schlagwoerter",
    "pruefe_python_docx_verfuegbar",
    "schreibe_docx_vorlage_inhalt",
    "setze_standard_briefkopf",
    "speichere_docx_vorlage_metadaten",
    "variablen_katalog_fuer_editor",
    "DEUTSCHE_WOERTER",
    "generiere_deutsches_passwort",
    "GERICHT_ERSETZUNGEN",
    "WINDOWS_RESERVIERTE_NAMEN",
    "WINDOWS_VERBOTENE_ZEICHEN",
    "berechne_verzeichnis_groesse_mb",
    "bereinige_download_dateinamen",
    "bilde_stabilen_akten_schluessel",
    "extrahiere_dateinamen_aus_header",
    "formatiere_download_datum",
    "kuerze_gericht_bezeichnung",
    "map_python_type_to_pg",
    "naechster_freier_dateiname_nummer",
    "naechster_freier_dateiname_zeitstempel",
    "normalisiere_bekannte_akten",
    "normalize_odbc_value",
    "sanitize_filename",
    "sanitize_pg_identifier",
    "STANDARD_ARCHIV_MONATE",
    "STANDARD_ARCHIV_TAGE",
    "ErledigungStatsStore",
    "baue_erledigung_queue",
    "berechne_erledigungs_score",
    "hat_zukuenftige_wv_fuer_akte",
    "bereinige_notiz_slug",
    "extrahiere_titel_aus_markdown",
    "formattiere_markdown_notiz",
    "ist_eintrag_im_erledigt_zeitraum",
    "standard_archiv_stichtag",
    "standard_archiv_stichtag_monate",
    "parse_verjaehrung_datum",
]
