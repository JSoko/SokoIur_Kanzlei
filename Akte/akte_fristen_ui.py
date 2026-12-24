# -*- coding: utf-8 -*-
r"""
Fristen- und Wiedervorlagen-Ansicht sowie zugehörige Dialoge und Kontextmenüs.
"""
from __future__ import annotations

import calendar
import re
import tkinter as tk
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from si_core import (
    WV_FRIST_TYPEN,
    WV_TYPEN,
    WV_TYP_SYMBOLE,
    WiedervorlageEintrag,
    datum_zu_wv_serial,
    finde_wv_typ_fuer_taste,
    get_ini_ci,
    parse_wv_datum_flexibel,
    read_ini_safe,
    schreibe_offene_wv_markdown_datei,
    standard_frist_datum_ein_monat,
    write_ini_cp1252,
)
from si_core.markdown_tk import lade_markdown_schrift_einstellungen, rendere_markdown_in_tk_text
from si_core.notizen_repo import NotizenRepository, extrahiere_wv_code_und_datum
from si_core.wiedervorlagen_repo import (
    STANDARD_ARCHIV_MONATE,
    ErledigungStatsStore,
    berechne_offene_wv_pro_akte,
)


class AkteFristenUiMixin:
    """Mixin für Fristen- und Wiedervorlagenverwaltung in SokoIurAkteApp."""

    def _get_fristen_stats_store(self) -> ErledigungStatsStore:
        store = getattr(self, "_fristen_stats_store", None)
        if store is None:
            store = ErledigungStatsStore()
            self._fristen_stats_store = store
        return store

    @staticmethod
    def _datum_hat_sich_geaendert(old_item: WiedervorlageEintrag, new_item: WiedervorlageEintrag) -> bool:
        old_dt = old_item.datum
        if old_dt is None and (old_item.datum_serial or "").strip():
            old_dt, _ = parse_wv_datum_flexibel(old_item.datum_serial)
        new_dt = new_item.datum
        if new_dt is None and (new_item.datum_serial or "").strip():
            new_dt, _ = parse_wv_datum_flexibel(new_item.datum_serial)
        if old_dt is not None and new_dt is not None:
            return old_dt.date() != new_dt.date()
        old_ser = (old_item.datum_serial or "").strip()
        new_ser = (new_item.datum_serial or "").strip()
        return (old_dt is None) != (new_dt is None) or old_ser != new_ser

    def _erfasse_statistik_fuer_speichern(
        self,
        saved_item: WiedervorlageEintrag,
        *,
        is_new: bool,
        vorher_item: WiedervorlageEintrag | None = None,
    ) -> None:
        if getattr(saved_item, "ist_notiz_vermerk", False):
            return
        store = self._get_fristen_stats_store()
        now = datetime.now()
        try:
            if is_new:
                store.registriere_erstellung(saved_item, zeitpunkt=now)
                return
            if vorher_item is not None:
                if not vorher_item.ist_erledigt and saved_item.ist_erledigt:
                    store.registriere_erledigung(saved_item, zeitpunkt=now)
                if self._datum_hat_sich_geaendert(vorher_item, saved_item):
                    store.registriere_verschiebung(saved_item, grund="", zeitpunkt=now)
        except Exception:
            pass

    def _lade_alle_eintraege_inkl_notiz_wv_fuer_statistik(self) -> list[WiedervorlageEintrag]:
        include_archiv = self._ist_fristen_archiv_aktiv()
        monate = int(
            getattr(getattr(self, "fristen_cfg", None), "archiv_erledigt_monate", STANDARD_ARCHIV_MONATE)
            or STANDARD_ARCHIV_MONATE
        )
        pg_online = self._fristen_pg_online()
        f_cfg = getattr(self, "fristen_cfg", None)
        db_items: list[WiedervorlageEintrag] = []
        try:
            if pg_online and hasattr(self, "wv_repo"):
                db_items = self.wv_repo.lade_alle(
                    include_archiv=include_archiv,
                    archiv_monate=monate,
                )
            elif hasattr(self, "wv_offline_store"):
                db_items = self.wv_offline_store.lade_alle_offline(
                    fristen_cfg=f_cfg,
                    include_archiv=include_archiv,
                    archiv_monate=monate,
                )
        except Exception:
            if hasattr(self, "wv_offline_store"):
                try:
                    db_items = self.wv_offline_store.lade_alle_offline(
                        fristen_cfg=f_cfg,
                        include_archiv=include_archiv,
                        archiv_monate=monate,
                    )
                except Exception:
                    db_items = []

        notiz_wv_items: list[WiedervorlageEintrag] = []
        nrepo = self._get_notizen_repo_fuer_fristen()
        if nrepo is not None:
            try:
                quell = nrepo.lade_notiz_fristen(include_privat=True) if hasattr(nrepo, "lade_notiz_fristen") else []
                for idx, nf in enumerate(quell, start=1):
                    az_nf = (nf.az or "").strip()
                    if not az_nf:
                        continue
                    dt_wv = datetime(nf.wv_datum.year, nf.wv_datum.month, nf.wv_datum.day, 0, 0, 0)
                    bezug = (nf.kategorie or "").strip() or az_nf
                    notiz_wv_items.append(
                        WiedervorlageEintrag(
                            id=-200_000 - idx,
                            aktenzeichen=az_nf,
                            kategorie=(nf.kategorie or "").strip(),
                            datum=dt_wv,
                            datum_serial=datum_zu_wv_serial(dt_wv),
                            text=f"[{bezug} | {nf.wv_code}] {nf.titel} ({nf.dateiname})",
                            typ="Wiedervorlage",
                            sterne=0,
                            notiz_pfad=str(nf.pfad),
                            sync_uuid=f"notiz-{nf.pfad}",
                            ist_notiz_vermerk=True,
                        )
                    )
            except Exception:
                pass

        ohne_notiz = [x for x in db_items if not getattr(x, "ist_notiz_vermerk", False)]
        return ohne_notiz + notiz_wv_items

    def oeffne_fristen_statistik_dialog(self) -> None:
        """Öffnet das Statistik-Fenster ('Stats') im Fristenfenster."""
        alle_eintraege = self._lade_alle_eintraege_inkl_notiz_wv_fuer_statistik()
        stats = self._get_fristen_stats_store().zusammenfassung()
        pro_akte = berechne_offene_wv_pro_akte(alle_eintraege)

        rubrum_map: dict[str, str] = {}
        az_liste = [str(r.get("aktenzeichen") or "").strip() for r in pro_akte if str(r.get("aktenzeichen") or "").strip()]
        if az_liste and hasattr(self, "wv_repo") and hasattr(self.wv_repo, "rubrum_fuer_akten_batch"):
            try:
                rubrum_map = self.wv_repo.rubrum_fuer_akten_batch(az_liste)
            except Exception:
                rubrum_map = {}

        sum_offen = sum(int(r.get("offen") or 0) for r in pro_akte)
        sum_ueberfaellig = sum(int(r.get("ueberfaellig") or 0) for r in pro_akte)

        dlg = tk.Toplevel(self.root)
        dlg.title("Fristen- & Wiedervorlagen-Statistik")
        dlg.transient(self.root)
        dlg.grab_set()
        if hasattr(self, "_positioniere_im_hauptfenster"):
            self._positioniere_im_hauptfenster(dlg, 740, 520)
        else:
            dlg.geometry("740x520")

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(2, weight=1)

        aktiv_box = ttk.LabelFrame(
            frm,
            text=f"Aktivitäten (alle Einträge inkl. Notiz-WV) — Heute ({stats['tag_datum']}) & Woche ({stats['woche_von']}–{stats['woche_bis']})",
            padding=10,
        )
        aktiv_box.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        for c in range(4):
            aktiv_box.columnconfigure(c, weight=1)

        ttk.Label(aktiv_box, text="Zeitraum", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w", padx=4, pady=2)
        ttk.Label(aktiv_box, text="Erstellt", font=("Segoe UI", 9, "bold")).grid(row=0, column=1, sticky="e", padx=8, pady=2)
        ttk.Label(aktiv_box, text="Erledigt", font=("Segoe UI", 9, "bold")).grid(row=0, column=2, sticky="e", padx=8, pady=2)
        ttk.Label(aktiv_box, text="Verschoben", font=("Segoe UI", 9, "bold")).grid(row=0, column=3, sticky="e", padx=8, pady=2)

        ttk.Label(aktiv_box, text="Heute").grid(row=1, column=0, sticky="w", padx=4, pady=2)
        ttk.Label(aktiv_box, text=str(stats.get("heute_erstellt", 0))).grid(row=1, column=1, sticky="e", padx=8, pady=2)
        ttk.Label(aktiv_box, text=str(stats.get("heute_erledigt", 0))).grid(row=1, column=2, sticky="e", padx=8, pady=2)
        ttk.Label(aktiv_box, text=str(stats.get("heute_verschoben", 0))).grid(row=1, column=3, sticky="e", padx=8, pady=2)

        ttk.Label(aktiv_box, text="Diese Woche").grid(row=2, column=0, sticky="w", padx=4, pady=2)
        ttk.Label(aktiv_box, text=str(stats.get("woche_erstellt", 0))).grid(row=2, column=1, sticky="e", padx=8, pady=2)
        ttk.Label(aktiv_box, text=str(stats.get("woche_erledigt", 0))).grid(row=2, column=2, sticky="e", padx=8, pady=2)
        ttk.Label(aktiv_box, text=str(stats.get("woche_verschoben", 0))).grid(row=2, column=3, sticky="e", padx=8, pady=2)

        offen_summary = ttk.Frame(frm)
        offen_summary.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(
            offen_summary,
            text=(
                f"Offene Einträge / Wiedervorlagen gesamt: {sum_offen}  |  "
                f"Davon überfällig (Datum < heute): {sum_ueberfaellig}  |  "
                f"Betroffene Akten: {len(pro_akte)}"
            ),
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT)

        akte_box = ttk.LabelFrame(
            frm,
            text="Offene Wiedervorlagen / Einträge pro Akte, davon überfällig",
            padding=8,
        )
        akte_box.grid(row=2, column=0, sticky="nsew")
        akte_box.columnconfigure(0, weight=1)
        akte_box.rowconfigure(0, weight=1)

        cols = ("aktenzeichen", "rubrum", "offen", "ueberfaellig")
        tree = ttk.Treeview(akte_box, columns=cols, show="headings", height=12)
        tree.heading("aktenzeichen", text="Aktenzeichen")
        tree.heading("rubrum", text="Rubrum")
        tree.heading("offen", text="Offen")
        tree.heading("ueberfaellig", text="Davon überfällig")

        tree.column("aktenzeichen", width=150, anchor="w", stretch=False)
        tree.column("rubrum", width=330, anchor="w", stretch=True)
        tree.column("offen", width=90, anchor="e", stretch=False)
        tree.column("ueberfaellig", width=120, anchor="e", stretch=False)

        sb = ttk.Scrollbar(akte_box, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")

        for r in pro_akte:
            az_val = str(r.get("aktenzeichen") or "")
            rub_val = rubrum_map.get(az_val.lower(), "")
            off_val = int(r.get("offen") or 0)
            ueb_val = int(r.get("ueberfaellig") or 0)
            tree.insert("", tk.END, values=(az_val, rub_val, off_val, ueb_val))

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self.root.wait_window(dlg)

    _fristen_statistik_dialog = oeffne_fristen_statistik_dialog

    def _get_notizen_repo_fuer_fristen(self) -> NotizenRepository | None:
        svc = getattr(self, "service", None)
        nrepo = getattr(svc, "notizen_repo", None) if svc is not None else None
        basis = getattr(getattr(self, "cfg", None), "effektives_netz_verzeichnis", None)
        if not basis and hasattr(self, "siu"):
            try:
                from si_core.siu_io import lese_aktiven_basis_pfad
                basis = lese_aktiven_basis_pfad(self.siu)
            except Exception:
                basis = None
        if nrepo is not None:
            if basis:
                try:
                    basis_path = Path(basis)
                    if Path(nrepo.netz_pfad).resolve() != basis_path.resolve():
                        nrepo = NotizenRepository(basis_path)
                except Exception:
                    pass
            return nrepo
        if basis:
            return NotizenRepository(Path(basis))
        return None

    def _hat_notiz_fuer_akte_cache_ermitteln(self, az_clean: str) -> bool:
        if not az_clean:
            return False
        nrepo = self._get_notizen_repo_fuer_fristen()
        if nrepo is None:
            return False
        try:
            if hasattr(nrepo, "hat_wv_notiz_fuer_akte"):
                return bool(nrepo.hat_wv_notiz_fuer_akte(az_clean))
            for notiz in nrepo.liste_notizen_fuer_akte(az_clean):
                _, wv_dt = extrahiere_wv_code_und_datum(notiz.inhalt)
                if wv_dt is not None:
                    return True
        except Exception:
            return False
        return False

    def _hat_notiz_fuer_frist(self, item: WiedervorlageEintrag, akte_hat_wv_notiz: bool | None = None) -> bool:
        if (getattr(item, "notiz_pfad", "") or "").strip():
            return True
        if akte_hat_wv_notiz is not None:
            return bool(akte_hat_wv_notiz)
        az_clean = (item.aktenzeichen or "").strip()
        return self._hat_notiz_fuer_akte_cache_ermitteln(az_clean)

    def _lade_notiz_wv_fuer_akte(self, az_clean: str, *, force_refresh: bool = False) -> list[WiedervorlageEintrag]:
        nrepo = self._get_notizen_repo_fuer_fristen()
        if nrepo is None:
            return []
        az_low = az_clean.strip().lower()
        try:
            from si_core.notizen_repo import _az_vergleichs_key
            az_key = _az_vergleichs_key(az_clean)
        except Exception:
            _az_vergleichs_key = None  # type: ignore[assignment]
            az_key = ""
        treffer: list[WiedervorlageEintrag] = []
        idx = 1
        try:
            if hasattr(nrepo, "lade_notiz_fristen_fuer_akte_inkl_frontmatter"):
                quell_liste = nrepo.lade_notiz_fristen_fuer_akte_inkl_frontmatter(
                    az_clean,
                    force_refresh=force_refresh,
                )
            elif hasattr(nrepo, "lade_notiz_fristen_fuer_akte"):
                quell_liste = nrepo.lade_notiz_fristen_fuer_akte(az_clean)
            else:
                quell_liste = nrepo.lade_notiz_fristen(include_privat=True, force_refresh=force_refresh)

            for nf in quell_liste:
                nf_az = (nf.az or "").strip()
                if nf_az:
                    if nf_az.lower() != az_low:
                        if not (_az_vergleichs_key is not None and az_key and _az_vergleichs_key(nf_az) == az_key):
                            continue
                dt_wv = datetime(nf.wv_datum.year, nf.wv_datum.month, nf.wv_datum.day, 0, 0, 0)
                bezug = (getattr(nf, "kategorie", "") or "").strip() or (nf.az or az_clean)
                treffer.append(
                    WiedervorlageEintrag(
                        id=-100_000 - idx,
                        aktenzeichen=nf.az or az_clean,
                        kategorie=(getattr(nf, "kategorie", "") or "").strip(),
                        datum=dt_wv,
                        datum_serial=datum_zu_wv_serial(dt_wv),
                        text=f"[{bezug} | {nf.wv_code}] {nf.titel} ({nf.dateiname})",
                        typ="Wiedervorlage",
                        sterne=0,
                        notiz_pfad=str(nf.pfad),
                        sync_uuid=f"notiz-{nf.pfad}",
                        ist_notiz_vermerk=True,
                    )
                )
                idx += 1
        except Exception as exc:
            if hasattr(self, "var_status"):
                try:
                    self.var_status.set(f"Hinweis Notiz-WV ({az_clean}): {exc}")
                except Exception:
                    pass
        return treffer

    def _lade_standard_posteingang_text(self) -> str:
        try:
            cp = read_ini_safe(self.siu.lokal_siu_path)
            return get_ini_ci(cp, "Posteingang", "StandardText", "")
        except Exception:
            return ""

    def _speichere_standard_posteingang_text(self, text_val: str) -> None:
        cp = read_ini_safe(self.siu.lokal_siu_path)
        if not cp.has_section("Posteingang"):
            cp.add_section("Posteingang")
        cp.set("Posteingang", "StandardText", text_val)
        write_ini_cp1252(self.siu.lokal_siu_path, cp)

    def dialog_posteingang(self) -> None:
        if self.aktuelle_akte is None:
            messagebox.showinfo(
                "Keine Akte geöffnet",
                "Bitte öffnen Sie zuerst eine Akte, um einen Posteingang einzutragen.",
                parent=self.root,
            )
            return
        self._fristen_posteingang_dialog()

    def _lade_wv_siu_markdown(self, az: str) -> str:
        jahr, nr = split_aktenzeichen(az)
        wv_pfad = self.cfg.effektives_netz_verzeichnis / "Akten" / "Daten" / jahr / nr / "wv.siu"
        fallback_msg = "## Keine Informationen zu Wiedervorlagen verfügbar. Bitte unten auf Fristen klicken..."
        if not wv_pfad.exists() or not wv_pfad.is_file():
            return fallback_msg

        try:
            raw_bytes = wv_pfad.read_bytes()
            if not raw_bytes.strip():
                return fallback_msg

            try:
                raw_text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                raw_text = raw_bytes.decode("cp1252", errors="ignore")

            cleaned = raw_text.replace("\r\n", "\n").strip()
            if not cleaned:
                return fallback_msg

            if cleaned.startswith("["):
                cp = read_ini_safe(wv_pfad)
                for sec in cp.sections():
                    val = get_ini_ci(cp, sec, "Txt", "")
                    if val.strip():
                        return val.replace("\r\n", "\n").strip()

            m = re.match(r"(?is)^txt\s*=\s*(.+)$", cleaned)
            if m:
                return m.group(1).replace("\r\n", "\n").strip()

            return cleaned
        except Exception:
            return fallback_msg

    def _rendere_markdown_in_text_detail(self, md_text: str) -> None:
        self.file_frame.grid_remove()
        if hasattr(self, "fristen_frame"):
            self.fristen_frame.grid_remove()
        if hasattr(self, "aktenkonto_frame"):
            self.aktenkonto_frame.grid_remove()
        self.text_detail.grid()
        def_fam = str(getattr(getattr(self, "cfg", None), "schriftart", "Segoe UI") or "Segoe UI")
        def_sz = int(getattr(getattr(self, "cfg", None), "schriftgroesse", 10) or 10)
        schrift_art, schrift_groesse = lade_markdown_schrift_einstellungen(
            default_schriftart=def_fam,
            default_schriftgroesse=def_sz,
        )
        rendere_markdown_in_tk_text(
            self.text_detail,
            md_text,
            schriftart=schrift_art,
            schriftgroesse=schrift_groesse,
            mono_schriftart="Consolas",
            disable_after=True,
        )

    def _ensure_wv_repo_db_cfg_fuer_modus(self) -> None:
        if not hasattr(self, "wv_repo") or not hasattr(self, "siu"):
            return
        try:
            from si_core import (
                baue_offline_pg_db_config,
                lese_aktiven_db_modus,
                pruefe_offline_pg_verfuegbar,
            )

            ist_offline = bool(getattr(self.cfg, "offline_modus", False)) or (
                lese_aktiven_db_modus(self.siu) == "offline"
            )
            if ist_offline:
                off_ok, _, _ = pruefe_offline_pg_verfuegbar(self.siu, timeout_sek=0.5)
                if off_ok:
                    off_cfg = baue_offline_pg_db_config(self.siu, mdb_spiegel_aktiv=False)
                    f_cfg = getattr(self, "fristen_cfg", None)
                    if f_cfg is not None and getattr(f_cfg, "pg_dbname", ""):
                        off_cfg.pg_dbname = f_cfg.pg_dbname
                    self.wv_repo.db_cfg = off_cfg
            elif hasattr(self, "db_cfg") and self.db_cfg is not None:
                self.wv_repo.db_cfg = self.db_cfg
        except Exception:
            pass

    def _fristen_pg_online(self) -> bool:
        self._ensure_wv_repo_db_cfg_fuer_modus()
        if bool(getattr(self.cfg, "offline_modus", False)):
            return False
        if hasattr(self, "service") and hasattr(self.service, "akten_repo"):
            return bool(self.service.akten_repo.ist_pg_erreichbar(max_alter_sek=10.0, timeout_sek=0.35))
        status = self._pruefe_verbindung_und_schalte_offline(timeout_sek=0.5)
        return bool(status.get("pg_online"))

    def _ist_fristen_archiv_aktiv(self) -> bool:
        if hasattr(self, "var_fristen_archiv"):
            return bool(self.var_fristen_archiv.get())
        return bool(getattr(self, "_fristen_archiv_geladen", False))

    def _on_fristen_ansicht_wechsel(self) -> None:
        modus = self.var_fristen_ansicht.get() if hasattr(self, "var_fristen_ansicht") else "OFFEN"
        if modus in ("ERLEDIGT", "ALLE") and not self._ist_fristen_archiv_aktiv():
            if hasattr(self, "var_fristen_archiv"):
                self.var_fristen_archiv.set(True)
            self._fristen_archiv_geladen = True
            if self.aktuelle_akte is not None:
                self._fristen_fuer_akte_laden(self.aktuelle_akte.az)
                return
        self._fristen_tabelle_rendern()

    def _on_fristen_archiv_toggle(self) -> None:
        self._fristen_archiv_geladen = self._ist_fristen_archiv_aktiv()
        if self.aktuelle_akte is not None:
            self._fristen_fuer_akte_laden(self.aktuelle_akte.az)

    def aktualisiere_fristen_fuer_akte_falls_sichtbar(self, az: str = "") -> None:
        """Aktualisiert die eingebettete Fristenliste im Akte-Fenster für die angegebene bzw. aktive Akte."""
        akt = getattr(self, "aktuelle_akte", None)
        if akt is None:
            return
        akt_az = (getattr(akt, "az", "") or "").strip()
        if not akt_az:
            return
        ziel_az = (az or "").strip() or akt_az
        if ziel_az.lower() != akt_az.lower():
            return
        nrepo = self._get_notizen_repo_fuer_fristen()
        if nrepo is not None and hasattr(nrepo, "invalidiere_notiz_fristen_cache"):
            try:
                nrepo.invalidiere_notiz_fristen_cache()
            except Exception:
                pass
        if not hasattr(self, "tree_fristen"):
            return
        self._fristen_fuer_akte_laden(akt_az)

    def _zeige_fristen_ansicht(self, az: str) -> None:
        self.text_detail.grid_remove()
        self.file_frame.grid_remove()
        if hasattr(self, "aktenkonto_frame"):
            self.aktenkonto_frame.grid_remove()
        self.fristen_frame.grid(row=0, column=0, sticky="nsew")
        self._fristen_fuer_akte_laden(az)

    def _fristen_fuer_akte_laden(self, az: str, select_id: int | None = None) -> None:
        az_clean = (az or "").strip()
        if not az_clean:
            self.aktuelle_fristen = []
            self._fristen_tabelle_rendern()
            return

        include_archiv = self._ist_fristen_archiv_aktiv()
        monate = int(
            getattr(getattr(self, "fristen_cfg", None), "archiv_erledigt_monate", STANDARD_ARCHIV_MONATE)
            or STANDARD_ARCHIV_MONATE
        )
        pg_online = self._fristen_pg_online()
        f_cfg = getattr(self, "fristen_cfg", None)
        try:
            if pg_online:
                items = self.wv_repo.lade_fuer_akte(
                    az_clean,
                    include_archiv=include_archiv,
                    archiv_monate=monate,
                )
            else:
                items = self.wv_offline_store.lade_fuer_akte_offline(
                    az_clean,
                    fristen_cfg=f_cfg,
                    include_archiv=include_archiv,
                    archiv_monate=monate,
                )
        except Exception:
            self._pruefe_verbindung_und_schalte_offline(timeout_sek=0.5)
            self._ensure_wv_repo_db_cfg_fuer_modus()
            items = self.wv_offline_store.lade_fuer_akte_offline(
                az_clean,
                fristen_cfg=f_cfg,
                include_archiv=include_archiv,
                archiv_monate=monate,
            )

        notiz_wv = self._lade_notiz_wv_fuer_akte(az_clean, force_refresh=True)
        db_ohne_notiz = [x for x in items if not getattr(x, "ist_notiz_vermerk", False)]
        notiz_pfade = {
            str(getattr(x, "notiz_pfad", "") or "").strip().lower()
            for x in notiz_wv
            if str(getattr(x, "notiz_pfad", "") or "").strip()
        }
        if notiz_pfade:
            db_ohne_notiz = [
                x for x in db_ohne_notiz
                if str(getattr(x, "notiz_pfad", "") or "").strip().lower() not in notiz_pfade
            ]
        self.aktuelle_fristen = db_ohne_notiz + notiz_wv
        self._fristen_tabelle_rendern(select_id=select_id)

    def _on_fristen_spalte_klick(self, col: str) -> None:
        if self.fristen_sort_col == col:
            self.fristen_sort_desc = not self.fristen_sort_desc
        else:
            self.fristen_sort_col = col
            self.fristen_sort_desc = False
        self._fristen_tabelle_rendern()

    def _sichtbare_fristen_eintraege(self) -> list[WiedervorlageEintrag]:
        modus = self.var_fristen_ansicht.get() if hasattr(self, "var_fristen_ansicht") else "OFFEN"
        if modus == "OFFEN":
            sichtbar = [x for x in self.aktuelle_fristen if not x.ist_erledigt]
        elif modus == "ERLEDIGT":
            sichtbar = [x for x in self.aktuelle_fristen if x.ist_erledigt]
        else:
            sichtbar = list(self.aktuelle_fristen)

        if self.fristen_sort_col == "typ":
            sichtbar.sort(key=lambda x: ((x.typ or "").lower(), x.id), reverse=self.fristen_sort_desc)
        elif self.fristen_sort_col == "sterne":
            sichtbar.sort(key=lambda x: (int(x.sterne or 0), x.id), reverse=self.fristen_sort_desc)
        else:
            if self.fristen_sort_desc:
                sichtbar.sort(
                    key=lambda x: (
                        x.datum is None,
                        -(x.datum.timestamp()) if x.datum is not None else 0.0,
                        x.id,
                    )
                )
            else:
                sichtbar.sort(key=lambda x: (x.datum is None, x.datum or datetime.max, x.id))
        return sichtbar

    def _fristen_tabelle_rendern(self, select_id: int | None = None) -> None:
        if not hasattr(self, "tree_fristen"):
            return
        existing_rows = self.tree_fristen.get_children()
        if existing_rows:
            self.tree_fristen.delete(*existing_rows)

        sichtbar = self._sichtbare_fristen_eintraege()
        az_cur = (self.aktuelle_akte.az if getattr(self, "aktuelle_akte", None) else "").strip()
        akte_hat_wv_notiz = any(bool(getattr(x, "ist_notiz_vermerk", False)) for x in self.aktuelle_fristen)
        if not akte_hat_wv_notiz and az_cur:
            akte_hat_wv_notiz = self._hat_notiz_fuer_akte_cache_ermitteln(az_cur)

        try:
            self.tree_fristen.tag_configure("notiz_wv", background="#e0f2fe", foreground="#0f172a")
        except Exception:
            pass
        typ_tag_map = {
            "notfrist": "typ_notfrist",
            "vorfrist": "typ_vorfrist",
            "zahlung": "typ_zahlung",
            "abrechnen": "typ_abrechnen",
            "posteingang": "typ_posteingang",
        }
        offen_cnt = 0

        for it in sichtbar:
            ist_erledigt = it.ist_erledigt
            if not ist_erledigt:
                offen_cnt += 1
            ist_md = bool(getattr(it, "ist_notiz_vermerk", False))
            d_txt = it.datum.strftime("%d.%m.%y") if it.datum else (it.datum_serial or "")
            e_txt = it.erledigt.strftime("%d.%m.%y") if it.erledigt else (it.erledigt_serial or "")
            sterne_int = int(it.sterne or 0)
            sterne_txt = "📝" if ist_md else ("★" * sterne_int + "☆" * max(0, 5 - sterne_int))
            notiz_kz = "✓" if self._hat_notiz_fuer_frist(it, akte_hat_wv_notiz=akte_hat_wv_notiz) else ""
            raw_t = (it.typ or "").strip()
            typ_sym = "📝" if ist_md else WV_TYP_SYMBOLE.get(raw_t.lower(), raw_t)

            tags: list[str] = []
            if ist_md:
                tags.append("notiz_wv")
            else:
                t_tag = typ_tag_map.get(raw_t.lower())
                if t_tag:
                    tags.append(t_tag)
            if ist_erledigt:
                tags.append("erledigt_row")

            id_anzeige = "MD" if ist_md else it.id
            self.tree_fristen.insert(
                "",
                tk.END,
                iid=str(it.id),
                tags=tuple(tags),
                values=(
                    id_anzeige,
                    typ_sym,
                    d_txt,
                    it.text,
                    notiz_kz,
                    sterne_txt,
                    e_txt,
                    it.erledigungsvermerk,
                ),
            )

        if select_id is not None and self.tree_fristen.exists(str(select_id)):
            self.tree_fristen.selection_set(str(select_id))
            self.tree_fristen.focus(str(select_id))
            self.tree_fristen.see(str(select_id))

        if hasattr(self, "var_fristen_info"):
            archiv_suffix = "" if self._ist_fristen_archiv_aktiv() else " (Erledigte ≤12M)"
            self.var_fristen_info.set(
                f"Offen: {offen_cnt} | Geladen zur Akte: {len(self.aktuelle_fristen)}{archiv_suffix}"
            )

    def _ausgewaehlte_frist(self) -> WiedervorlageEintrag | None:
        eintraege = self._ausgewaehlte_fristen()
        return eintraege[0] if eintraege else None

    def _ausgewaehlte_fristen(self) -> list[WiedervorlageEintrag]:
        if not hasattr(self, "tree_fristen"):
            return []
        sel = self.tree_fristen.selection()
        if not sel:
            return []
        by_id = {x.id: x for x in self.aktuelle_fristen}
        res: list[WiedervorlageEintrag] = []
        for iid in sel:
            try:
                wid = int(iid)
            except ValueError:
                continue
            item = by_id.get(wid)
            if item is not None:
                res.append(item)
        return res

    def _oeffne_notiz_aus_frist_item(self, item: WiedervorlageEintrag) -> bool:
        pfad_str = (getattr(item, "notiz_pfad", "") or "").strip()
        if not pfad_str:
            return False
        pfad = Path(pfad_str)
        if hasattr(self, "oeffne_markdown_editor"):
            az_cur = self.aktuelle_akte.az if getattr(self, "aktuelle_akte", None) else item.aktenzeichen
            self.oeffne_markdown_editor(
                pfad,
                titel_vorgabe=pfad.name,
                on_saved=lambda: self._fristen_fuer_akte_laden(az_cur),
            )
            return True
        return False

    def _mehrfach_aktion_pruefen(self, items: list[WiedervorlageEintrag]) -> bool:
        if len(items) <= 1:
            return True

        modus = self.var_fristen_ansicht.get() if hasattr(self, "var_fristen_ansicht") else "OFFEN"
        if modus != "OFFEN":
            messagebox.showinfo(
                "Mehrfachbearbeitung nur bei offenen Fristen",
                "Die Mehrfachfunktion steht nur zur Verfügung, wenn in der Fristenliste "
                "ausschließlich offene Fristen angezeigt werden ('Offene').",
                parent=self.root,
            )
            return False

        sichtbar_offen = self._sichtbare_fristen_eintraege()
        sichtbar_ids = {x.id for x in sichtbar_offen}
        ausgewaehlt_sichtbar_ids = {x.id for x in items if x.id in sichtbar_ids}

        if len(sichtbar_ids) > 0 and len(ausgewaehlt_sichtbar_ids) >= len(sichtbar_ids):
            messagebox.showinfo(
                "Nicht alle Fristen gleichzeitig",
                "Alle offenen Fristen können nicht gleichzeitig bearbeitet werden – "
                "mindestens eine Frist muss unverändert bleiben.",
                parent=self.root,
            )
            return False

        return True

    def _frist_speichern_und_aktualisieren(
        self,
        item: WiedervorlageEintrag,
        is_new: bool,
        vorher_item: WiedervorlageEintrag | None = None,
    ) -> WiedervorlageEintrag | None:
        if self.aktuelle_akte is None:
            return None
        az = self.aktuelle_akte.az
        pg_online = self._fristen_pg_online()
        try:
            if pg_online:
                saved = self.wv_repo.speichere(item, is_new=is_new)
            else:
                saved = self.wv_offline_store.speichere_offline(item, is_new=is_new, aktualisiere_siu_flag=False)
            self._fristen_fuer_akte_laden(az, select_id=saved.id)
            if bool(self.systemstatus.get("netz_online")):
                try:
                    schreibe_offene_wv_markdown_datei(self.cfg.effektives_netz_verzeichnis, az, self.aktuelle_fristen)
                except Exception:
                    pass
            self._erfasse_statistik_fuer_speichern(saved, is_new=is_new, vorher_item=vorher_item)
            self.var_status.set(f"Wiedervorlage/Frist #{saved.id} für Akte {az} gespeichert.")
            return saved
        except Exception as exc:
            messagebox.showerror("Speicherfehler (Fristen)", f"Eintrag konnte nicht gespeichert werden:\n{exc}", parent=self.root)
            return None

    def _hat_weitere_offene_pflichtfrist_in_akte(
        self,
        ausschliessen_id: int,
        zusatz_erledigte_ids: set[int] | None = None,
    ) -> bool:
        erledigt_set = set(zusatz_erledigte_ids or ())
        for it in self.aktuelle_fristen:
            if getattr(it, "ist_notiz_vermerk", False):
                continue
            if it.id == ausschliessen_id or it.id in erledigt_set:
                continue
            if not it.ist_erledigt and (it.typ or "").strip().lower() in WV_FRIST_TYPEN:
                return True
        return False

    def _akte_pflichtfrist_pruefen(
        self,
        item: WiedervorlageEintrag,
        aktion: str = "erledigen",
        zusatz_erledigte_ids: set[int] | None = None,
    ) -> bool:
        if getattr(item, "ist_notiz_vermerk", False):
            return True
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return True
        if (item.typ or "").strip().lower() not in WV_FRIST_TYPEN:
            return True
        if self._hat_weitere_offene_pflichtfrist_in_akte(
            ausschliessen_id=item.id,
            zusatz_erledigte_ids=zusatz_erledigte_ids,
        ):
            return True

        folge_anlegen = messagebox.askyesno(
            "Pflichtfrist der Akte fehlt",
            f"Die Akte '{self.aktuelle_akte.az}' ist noch aktiv, und dies ist die letzte offene Frist/Notfrist.\n\n"
            f"Ohne Folgefrist darf der Eintrag nicht {aktion} werden.\n"
            f"Möchten Sie jetzt direkt eine neue Folgefrist für die Akte '{self.aktuelle_akte.az}' anlegen?",
            icon=messagebox.WARNING,
            parent=self.root,
        )
        if not folge_anlegen:
            return False

        self._fristen_neu_dialog(
            preset_text=f"Folgefrist zu: {item.text}".strip(),
            preset_typ="Notfrist" if (item.typ or "").strip().lower() == "notfrist" else "Vorfrist",
        )
        return self._hat_weitere_offene_pflichtfrist_in_akte(
            ausschliessen_id=item.id,
            zusatz_erledigte_ids=zusatz_erledigte_ids,
        )

    def _fristen_neu_dialog(
        self,
        preset_text: str = "",
        preset_typ: str = "Wiedervorlage",
        erledige_vorlage_item: WiedervorlageEintrag | None = None,
        erledige_vorlage_items: list[WiedervorlageEintrag] | None = None,
    ) -> None:
        if self.aktuelle_akte is None:
            return
        start_datum = standard_frist_datum_ein_monat()
        draft = WiedervorlageEintrag(
            id=0,
            aktenzeichen=self.aktuelle_akte.az,
            datum=start_datum,
            datum_serial=datum_zu_wv_serial(start_datum),
            text=preset_text,
            typ=preset_typ if preset_typ in WV_TYPEN else "Wiedervorlage",
            sterne=3,
        )
        self._fristen_eintrag_dialog(
            draft,
            is_new=True,
            erledige_vorlage_item=erledige_vorlage_item,
            erledige_vorlage_items=erledige_vorlage_items,
        )

    def _fristen_bearbeiten_dialog(self) -> None:
        items = self._ausgewaehlte_fristen()
        if not items:
            messagebox.showinfo("Hinweis", "Bitte wählen Sie zuerst einen Eintrag in der Fristenliste aus.", parent=self.root)
            return
        if len(items) == 1 and getattr(items[0], "ist_notiz_vermerk", False):
            self._oeffne_notiz_aus_frist_item(items[0])
            return
        if len(items) > 1:
            if not self._mehrfach_aktion_pruefen(items):
                return
            for it in items:
                if getattr(it, "ist_notiz_vermerk", False):
                    self._oeffne_notiz_aus_frist_item(it)
                    continue
                akt_it = next((x for x in self.aktuelle_fristen if x.id == it.id), it)
                if not self._fristen_eintrag_dialog(
                    WiedervorlageEintrag.from_dict(akt_it.to_dict()),
                    is_new=False,
                    original_item=akt_it,
                ):
                    break
            return
        self._fristen_eintrag_dialog(
            WiedervorlageEintrag.from_dict(items[0].to_dict()),
            is_new=False,
            original_item=items[0],
        )

    def _oeffne_fristen_datum_picker(self, parent: tk.Widget, target_var: tk.StringVar, anchor: tk.Widget) -> None:
        parsed_dt, _ = parse_wv_datum_flexibel(target_var.get().strip())
        base_dt = parsed_dt or datetime.now()
        state = {"year": base_dt.year, "month": base_dt.month, "day": base_dt.day, "closed": False}

        win = tk.Toplevel(parent)
        win.withdraw()
        win.wm_overrideredirect(True)
        try:
            win.transient(parent.winfo_toplevel())
        except Exception:
            pass

        frm = ttk.Frame(win, padding=8, relief=tk.SOLID, borderwidth=1)
        frm.pack(fill=tk.BOTH, expand=True)

        nav = ttk.Frame(frm)
        nav.pack(fill=tk.X, pady=(0, 6))
        lbl_monat = ttk.Label(nav, text="", anchor="center", font=("Segoe UI", 9, "bold"))
        grid_frm = ttk.Frame(frm)
        grid_frm.pack(fill=tk.BOTH, expand=True)

        monate = (
            "Januar", "Februar", "März", "April", "Mai", "Juni",
            "Juli", "August", "September", "Oktober", "November", "Dezember",
        )
        wochentage = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")

        def close_picker(_e=None) -> None:
            if state["closed"]:
                return
            state["closed"] = True
            try:
                if win.winfo_exists():
                    win.destroy()
            except Exception:
                pass

        def check_focus_left() -> None:
            if state["closed"] or not win.winfo_exists():
                return
            try:
                focused = win.focus_get()
            except Exception:
                focused = None
            if focused is None:
                close_picker()
                return
            cur: tk.Widget | None = focused
            while cur is not None:
                if cur is win:
                    return
                parent_name = cur.winfo_parent()
                cur = cur._nametowidget(parent_name) if parent_name else None
            close_picker()

        def on_focus_out(_e=None) -> None:
            if state["closed"] or not win.winfo_exists():
                return
            win.after(80, check_focus_left)

        def setze_datum(j: int, m: int, t: int) -> None:
            try:
                chosen = datetime(j, m, t)
            except ValueError:
                return
            target_var.set(chosen.strftime("%d.%m.%Y"))
            close_picker()

        def render_kalender() -> None:
            for child in grid_frm.winfo_children():
                child.destroy()
            lbl_monat.config(text=f"{monate[state['month'] - 1]} {state['year']}")
            for col_i, wt in enumerate(wochentage):
                ttk.Label(grid_frm, text=wt, anchor="center", foreground="#475569").grid(
                    row=0, column=col_i, padx=1, pady=1, sticky="nsew"
                )
            cal = calendar.Calendar(firstweekday=0)
            for row_i, week in enumerate(cal.monthdayscalendar(state["year"], state["month"]), start=1):
                for col_i, day_num in enumerate(week):
                    if day_num == 0:
                        ttk.Label(grid_frm, text="", width=3).grid(row=row_i, column=col_i, padx=1, pady=1)
                    else:
                        btn = tk.Button(
                            grid_frm,
                            text=str(day_num),
                            width=3,
                            relief=tk.FLAT,
                            background="#e0f2fe" if day_num == state["day"] else "#ffffff",
                            command=lambda d=day_num: setze_datum(state["year"], state["month"], d),
                        )
                        btn.grid(row=row_i, column=col_i, padx=1, pady=1, sticky="nsew")

        def prev_m() -> None:
            if state["month"] == 1:
                state["month"] = 12
                state["year"] -= 1
            else:
                state["month"] -= 1
            render_kalender()

        def next_m() -> None:
            if state["month"] == 12:
                state["month"] = 1
                state["year"] += 1
            else:
                state["month"] += 1
            render_kalender()

        def waehle_heute() -> None:
            h = datetime.now()
            setze_datum(h.year, h.month, h.day)

        ttk.Button(nav, text="◀", width=3, command=prev_m).pack(side=tk.LEFT)
        lbl_monat.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(nav, text="▶", width=3, command=next_m).pack(side=tk.RIGHT)

        bot = ttk.Frame(frm)
        bot.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(bot, text="Heute", command=waehle_heute).pack(side=tk.LEFT)
        ttk.Button(bot, text="Schließen", command=close_picker).pack(side=tk.RIGHT)

        render_kalender()
        win.update_idletasks()
        w_pop = max(250, int(win.winfo_reqwidth()))
        h_pop = max(235, int(win.winfo_reqheight()))
        x = int(anchor.winfo_rootx())
        y = int(anchor.winfo_rooty()) + int(anchor.winfo_height()) + 2
        sw = int(win.winfo_screenwidth())
        sh = int(win.winfo_screenheight())
        if x + w_pop > sw:
            x = max(0, sw - w_pop)
        if y + h_pop > sh:
            y = max(0, int(anchor.winfo_rooty()) - h_pop - 2)
        win.geometry(f"{w_pop}x{h_pop}+{x}+{y}")
        win.deiconify()
        win.lift()
        win.focus_set()
        win.bind("<Escape>", close_picker)
        win.bind("<FocusOut>", on_focus_out)

    def _fristen_eintrag_dialog(
        self,
        draft: WiedervorlageEintrag,
        is_new: bool,
        erledige_vorlage_item: WiedervorlageEintrag | None = None,
        erledige_vorlage_items: list[WiedervorlageEintrag] | None = None,
        original_item: WiedervorlageEintrag | None = None,
    ) -> bool:
        if self.aktuelle_akte is None:
            return False
        dlg = tk.Toplevel(self.root)
        az_str = (self.aktuelle_akte.az or "").strip()
        if is_new:
            dlg.title(
                f"Neue Wiedervorlage / Frist - Akte {az_str}"
                if az_str
                else "Neue Wiedervorlage / Frist anlegen"
            )
        else:
            dlg.title(f"Frist / WV #{draft.id} bearbeiten – Akte {az_str}")
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 575, 395 if is_new else 355)

        gespeichert_flag: dict[str, bool] = {"ok": False}

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        typen_liste = list(WV_TYPEN)
        var_typ = tk.StringVar(value=draft.typ if draft.typ in typen_liste else "Wiedervorlage")
        init_datum_str = (
            draft.datum.strftime("%d.%m.%Y")
            if draft.datum
            else (draft.datum_serial or standard_frist_datum_ein_monat().strftime("%d.%m.%Y"))
        )
        var_datum = tk.StringVar(value=init_datum_str)
        init_erl_str = (
            draft.erledigt.strftime("%d.%m.%Y")
            if draft.erledigt
            else (draft.erledigt_serial or "")
        )
        var_erl = tk.StringVar(value=init_erl_str)
        var_text = tk.StringVar(value=draft.text)
        var_verm = tk.StringVar(value=draft.erledigungsvermerk)
        var_sterne = tk.StringVar(value=str(draft.sterne or 0))

        cb_typ_ref: list[ttk.Combobox | None] = [None]

        ttk.Label(frm, text="Aktenzeichen:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=4)
        ttk.Label(frm, text=az_str, font=(self.cfg.schriftart, self.cfg.schriftgroesse, "bold")).grid(
            row=0, column=1, sticky="w", pady=4
        )

        rows: list[tuple[str, tk.StringVar]] = [
            ("Typ:", var_typ),
            ("Datum:", var_datum),
        ]
        if not is_new:
            rows.append(("Erledigt:", var_erl))
        rows.extend([
            ("Text:", var_text),
            ("Erledigungsvermerk:", var_verm),
            ("Priorität (Sterne):", var_sterne),
        ])

        first_entry: ttk.Entry | None = None
        for offset, (lbl, var) in enumerate(rows, start=1):
            ttk.Label(frm, text=lbl).grid(row=offset, column=0, sticky="e", padx=(0, 8), pady=4)
            if lbl == "Typ:":
                cb_typ = ttk.Combobox(frm, textvariable=var, values=typen_liste, state="readonly")
                cb_typ.grid(row=offset, column=1, sticky="ew", pady=4)
                cb_typ_ref[0] = cb_typ
            elif lbl == "Priorität (Sterne):":
                ttk.Combobox(
                    frm,
                    textvariable=var,
                    values=["0", "1", "2", "3", "4", "5"],
                    state="readonly",
                    width=8,
                ).grid(row=offset, column=1, sticky="w", pady=4)
            elif lbl == "Datum:":
                wrap_d = ttk.Frame(frm)
                wrap_d.columnconfigure(0, weight=1)
                ent_d = ttk.Entry(wrap_d, textvariable=var)
                ent_d.grid(row=0, column=0, sticky="ew")
                btn_pick = ttk.Button(wrap_d, text="📅", width=3)
                btn_pick.configure(command=lambda v=var, b=btn_pick: self._oeffne_fristen_datum_picker(frm, v, b))
                btn_pick.grid(row=0, column=1, padx=(4, 0))
                wrap_d.grid(row=offset, column=1, sticky="ew", pady=4)
            else:
                ent = ttk.Entry(frm, textvariable=var)
                ent.grid(row=offset, column=1, sticky="ew", pady=4)
                if first_entry is None and lbl == "Text:":
                    first_entry = ent

        next_row = len(rows) + 1

        def _setze_schnell_datum_ohne_typ(tage_offset: int) -> None:
            ziel_dt = datetime.now() + timedelta(days=tage_offset)
            var_datum.set(ziel_dt.strftime("%d.%m.%Y"))

        def _on_alt_buchstabe(event: tk.Event) -> str | None:
            taste = (getattr(event, "char", "") or "").strip()
            if not taste or not taste.isalpha():
                ks = (getattr(event, "keysym", "") or "").strip()
                if len(ks) == 1 and ks.isalpha():
                    taste = ks
            treffer = finde_wv_typ_fuer_taste(taste, typen_liste)
            if not treffer:
                return None
            var_typ.set(treffer)
            if cb_typ_ref[0] is not None and cb_typ_ref[0].winfo_exists():
                cb_typ_ref[0].set(treffer)
            return "break"

        for kuerzel in ("a", "p", "n", "s", "v", "w", "z", "A", "P", "N", "S", "V", "W", "Z"):
            dlg.bind(f"<Alt-{kuerzel}>", _on_alt_buchstabe, add="+")

        schnell_zeitraeume: tuple[tuple[str, int, int], ...] = (
            ("1W", 7, 0), ("2W", 14, 0), ("3W", 21, 0), ("4W", 28, 0), ("6W", 42, 0),
            ("1M", 0, 1), ("2M", 0, 2), ("3M", 0, 3), ("6M", 0, 6), ("1J", 0, 12),
        )

        def speichern(_event=None, override_datum: datetime | None = None) -> None:
            if override_datum is not None:
                dt_d = override_datum
                ser_d = datum_zu_wv_serial(override_datum)
            else:
                raw_d = var_datum.get().strip()
                dt_d, ser_d = parse_wv_datum_flexibel(raw_d)
                if raw_d and dt_d is None and not ser_d:
                    messagebox.showwarning("Ungültiges Datum", f"Das Datum '{raw_d}' konnte nicht erkannt werden.", parent=dlg)
                    return

            if is_new:
                dt_e, ser_e = None, ""
            else:
                raw_e = var_erl.get().strip()
                dt_e, ser_e = parse_wv_datum_flexibel(raw_e)
                if raw_e and dt_e is None and not ser_e:
                    messagebox.showwarning(
                        "Ungültiges Erledigungsdatum",
                        f"Das Erledigungsdatum '{raw_e}' konnte nicht erkannt werden.",
                        parent=dlg,
                    )
                    return

            try:
                st_val = max(0, min(5, int(var_sterne.get() or "0")))
            except ValueError:
                st_val = 0

            updated = WiedervorlageEintrag(
                id=draft.id,
                aktenzeichen=self.aktuelle_akte.az,
                datum=dt_d,
                datum_serial=ser_d,
                erledigt=dt_e,
                erledigt_serial=ser_e,
                text=var_text.get(),
                erledigungsvermerk=var_verm.get(),
                typ=var_typ.get().strip() or "Wiedervorlage",
                sterne=st_val,
                notiz_pfad=draft.notiz_pfad,
                sync_uuid=draft.sync_uuid,
                kategorie=draft.kategorie,
            )

            if not draft.ist_erledigt and updated.ist_erledigt:
                if not self._akte_pflichtfrist_pruefen(updated, "erledigen"):
                    return

            gespeichert_flag["ok"] = True
            dlg.destroy()
            saved = self._frist_speichern_und_aktualisieren(
                updated,
                is_new=is_new,
                vorher_item=(None if is_new else (original_item or draft)),
            )
            if saved is not None and is_new:
                vorlagen_zum_erledigen: list[WiedervorlageEintrag] = []
                if erledige_vorlage_items:
                    vorlagen_zum_erledigen.extend(erledige_vorlage_items)
                elif erledige_vorlage_item is not None:
                    vorlagen_zum_erledigen.append(erledige_vorlage_item)

                offene_vorlagen = [v for v in vorlagen_zum_erledigen if not v.ist_erledigt]
                alle_ids = {v.id for v in offene_vorlagen}
                now = datetime.now()
                for v_item in offene_vorlagen:
                    andere_ids = alle_ids - {v_item.id}
                    if not self._akte_pflichtfrist_pruefen(v_item, "erledigen", zusatz_erledigte_ids=andere_ids):
                        break
                    upd_old = WiedervorlageEintrag.from_dict(v_item.to_dict())
                    upd_old.erledigt = now
                    upd_old.erledigt_serial = datum_zu_wv_serial(now)
                    self._frist_speichern_und_aktualisieren(upd_old, is_new=False, vorher_item=v_item)
                    alle_ids.discard(v_item.id)

        if is_new:
            zr_box = ttk.LabelFrame(frm, text="Schnellzeitraum ab heute", padding=6)
            zr_box.grid(row=next_row, column=0, columnspan=2, sticky="ew", pady=(6, 2))
            next_row += 1
            alle_zr_items: tuple[tuple[str, int, int, bool], ...] = (
                ("Heute", 0, 0, False),
                ("Morgen", 1, 0, False),
            ) + tuple((lbl_z, t_z, m_z, True) for lbl_z, t_z, m_z in schnell_zeitraeume)
            for idx_z, (lbl_z, t_z, m_z, direkt_speichern) in enumerate(alle_zr_items):
                btn_w = 6 if len(lbl_z) > 2 else 3
                if direkt_speichern:
                    cmd = lambda t=t_z, m=m_z: speichern(override_datum=self._berechne_wv_zeitraum(tage=t, monate=m))
                else:
                    cmd = lambda t=t_z: _setze_schnell_datum_ohne_typ(t)
                ttk.Button(
                    zr_box,
                    text=lbl_z,
                    width=btn_w,
                    command=cmd,
                ).grid(row=idx_z // 6, column=idx_z % 6, padx=2, pady=2, sticky="ew")
            for c_i in range(6):
                zr_box.columnconfigure(c_i, weight=1)

        btns = ttk.Frame(frm)
        btns.grid(row=next_row, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="Speichern", command=speichern).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        if first_entry is not None:
            first_entry.focus_set()
        dlg.bind("<Return>", speichern)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        self.root.wait_window(dlg)
        return gespeichert_flag["ok"]

    def _fristen_erledigen_direkt(self, item: WiedervorlageEintrag | None = None) -> None:
        items = [item] if item is not None else self._ausgewaehlte_fristen()
        if not items:
            messagebox.showinfo("Hinweis", "Bitte wählen Sie zuerst einen Eintrag zum Erledigen aus.", parent=self.root)
            return
        if len(items) == 1 and getattr(items[0], "ist_notiz_vermerk", False):
            self._oeffne_notiz_aus_frist_item(items[0])
            return
        if len(items) > 1 and not self._mehrfach_aktion_pruefen(items):
            return

        offene_items = [x for x in items if not x.ist_erledigt and not getattr(x, "ist_notiz_vermerk", False)]
        if not offene_items:
            messagebox.showinfo("Bereits erledigt", "Der ausgewählte Eintrag ist bereits als erledigt markiert.", parent=self.root)
            return

        alle_ids = {x.id for x in offene_items}
        gepruefte_items: list[WiedervorlageEintrag] = []
        for it in offene_items:
            andere_ids = alle_ids - {it.id}
            if not self._akte_pflichtfrist_pruefen(it, "erledigen", zusatz_erledigte_ids=andere_ids):
                return
            gepruefte_items.append(it)

        if len(gepruefte_items) == 1:
            it0 = gepruefte_items[0]
            prompt_txt = (
                f"Akte: {it0.aktenzeichen} | Typ: {it0.typ}\n"
                f"Text: {it0.text}\n\n"
                f"Optionaler Erledigungsvermerk:"
            )
            init_verm = it0.erledigungsvermerk or ""
        else:
            prompt_txt = (
                f"{len(gepruefte_items)} Einträge für Akte {gepruefte_items[0].aktenzeichen} erledigen.\n\n"
                f"Optionaler gemeinsamer Erledigungsvermerk:"
            )
            init_verm = ""

        vermerk = simpledialog.askstring(
            "Wiedervorlage / Frist erledigen",
            prompt_txt,
            initialvalue=init_verm,
            parent=self.root,
        )
        if vermerk is None:
            return

        now = datetime.now()
        vermerk_clean = vermerk.strip()
        for it in gepruefte_items:
            upd = WiedervorlageEintrag.from_dict(it.to_dict())
            upd.erledigt = now
            upd.erledigt_serial = datum_zu_wv_serial(now)
            upd.erledigungsvermerk = vermerk_clean
            self._frist_speichern_und_aktualisieren(upd, is_new=False, vorher_item=it)

    def _fristen_erl_und_neu_dialog(self, item: WiedervorlageEintrag | None = None) -> None:
        items = [item] if item is not None else self._ausgewaehlte_fristen()
        if not items:
            messagebox.showinfo("Hinweis", "Bitte wählen Sie zuerst einen Eintrag aus.", parent=self.root)
            return
        if len(items) > 1 and not self._mehrfach_aktion_pruefen(items):
            return

        offene_items = [x for x in items if not x.ist_erledigt and not getattr(x, "ist_notiz_vermerk", False)]
        if not offene_items:
            messagebox.showinfo("Bereits erledigt", "Die ausgewählten Einträge sind bereits erledigt.", parent=self.root)
            return

        alle_ids = {x.id for x in offene_items}
        for it in offene_items:
            andere_ids = alle_ids - {it.id}
            if not self._akte_pflichtfrist_pruefen(it, "erledigen", zusatz_erledigte_ids=andere_ids):
                return

        if len(offene_items) == 1:
            self._fristen_neu_dialog(erledige_vorlage_item=offene_items[0])
        else:
            self._fristen_neu_dialog(erledige_vorlage_items=offene_items)

    def _fristen_posteingang_dialog(self) -> None:
        if self.aktuelle_akte is None:
            return
        az = self.aktuelle_akte.az
        standard_txt = self._lade_standard_posteingang_text()

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Posteingang erfassen – Akte {az}")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, 500, 175)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)

        ttk.Label(
            frm,
            text=f"Bezeichnung des Posteingangs für Akte {az} (darf leer sein):",
            justify=tk.LEFT,
        ).grid(row=0, column=0, sticky="w", pady=(0, 8))

        var_bez = tk.StringVar(value=standard_txt)
        ent = ttk.Entry(frm, textvariable=var_bez)
        ent.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        ent.focus_set()
        ent.select_range(0, tk.END)

        def speichern_posteingang(als_standard: bool = False) -> None:
            bezeichnung = var_bez.get()
            if als_standard:
                try:
                    self._speichere_standard_posteingang_text(bezeichnung)
                except Exception as exc:
                    messagebox.showerror("Fehler beim Speichern", str(exc), parent=dlg)
                    return
            dlg.destroy()
            now = datetime.now()
            eintrag = WiedervorlageEintrag(
                id=0,
                aktenzeichen=az,
                datum=now,
                datum_serial=datum_zu_wv_serial(now),
                text=(bezeichnung or "").strip(),
                typ="Posteingang",
                sterne=3,
            )
            self._frist_speichern_und_aktualisieren(eintrag, is_new=True)

        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, sticky="ew")
        ttk.Button(btns, text="Übernehmen", command=lambda: speichern_posteingang(False)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Speichern als Standard", command=lambda: speichern_posteingang(True)).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbruch", command=dlg.destroy).pack(side=tk.RIGHT)

        ent.bind("<Return>", lambda _e: speichern_posteingang(False))
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    @staticmethod
    def _berechne_wv_zeitraum(tage: int = 0, monate: int = 0) -> datetime:
        basis = datetime.now()
        if monate:
            jahr_gesamt = (basis.year * 12 + (basis.month - 1)) + int(monate)
            ziel_jahr = jahr_gesamt // 12
            ziel_monat = (jahr_gesamt % 12) + 1
            if ziel_monat == 12:
                monatsletzter = 31
            else:
                monatsletzter = (datetime(ziel_jahr, ziel_monat + 1, 1) - timedelta(days=1)).day
            return basis.replace(year=ziel_jahr, month=ziel_monat, day=min(basis.day, monatsletzter))
        return basis + timedelta(days=tage)

    def _fristen_verschiebe_zeitraum(self, item: WiedervorlageEintrag | None, tage: int = 0, monate: int = 0) -> None:
        items = [item] if item is not None else self._ausgewaehlte_fristen()
        if not items:
            return
        if len(items) > 1 and not self._mehrfach_aktion_pruefen(items):
            return

        neues_dt = self._berechne_wv_zeitraum(tage=tage, monate=monate)
        neues_ser = datum_zu_wv_serial(neues_dt)
        for it in items:
            if getattr(it, "ist_notiz_vermerk", False):
                continue
            upd = WiedervorlageEintrag.from_dict(it.to_dict())
            upd.datum = neues_dt
            upd.datum_serial = neues_ser
            self._frist_speichern_und_aktualisieren(upd, is_new=False, vorher_item=it)

    def _fristen_kontext_datum_dialog(self, item: WiedervorlageEintrag | None) -> None:
        items = [item] if item is not None else self._ausgewaehlte_fristen()
        if not items:
            return
        if len(items) > 1 and not self._mehrfach_aktion_pruefen(items):
            return

        ref_item = items[0]
        start_txt = (
            ref_item.datum.strftime("%d.%m.%Y")
            if ref_item.datum
            else (ref_item.datum_serial or datetime.now().strftime("%d.%m.%Y"))
        )
        titel = (
            f"Datum ändern für {len(items)} Einträge ({ref_item.aktenzeichen})"
            if len(items) > 1
            else f"Datum ändern – #{ref_item.id} ({ref_item.aktenzeichen})"
        )
        raw_d = self._frage_text(
            titel,
            "Neues Datum (z. B. 30.11.2026, 30.11.26 oder 301126):",
            initial=start_txt,
        )
        if raw_d is None:
            return
        dt_d, ser_d = parse_wv_datum_flexibel(raw_d.strip())
        if raw_d.strip() and dt_d is None and not ser_d:
            messagebox.showwarning("Ungültiges Datum", f"Das Datum '{raw_d}' konnte nicht erkannt werden.", parent=self.root)
            return
        for it in items:
            if getattr(it, "ist_notiz_vermerk", False):
                continue
            upd = WiedervorlageEintrag.from_dict(it.to_dict())
            upd.datum = dt_d
            upd.datum_serial = ser_d
            self._frist_speichern_und_aktualisieren(upd, is_new=False, vorher_item=it)

    def _fristen_kontext_umbenennen_dialog(self, item: WiedervorlageEintrag | None) -> None:
        items = [item] if item is not None else self._ausgewaehlte_fristen()
        if not items:
            return
        if len(items) > 1 and not self._mehrfach_aktion_pruefen(items):
            return

        for it in items:
            if getattr(it, "ist_notiz_vermerk", False):
                self._oeffne_notiz_aus_frist_item(it)
                continue
            akt_it = next((x for x in self.aktuelle_fristen if x.id == it.id), it)
            neu_txt = self._frage_text(
                f"Umbenennen – #{akt_it.id} ({akt_it.aktenzeichen})",
                "Beschreibung / Text:",
                initial=akt_it.text or "",
            )
            if neu_txt is None:
                break
            upd = WiedervorlageEintrag.from_dict(akt_it.to_dict())
            upd.text = neu_txt
            self._frist_speichern_und_aktualisieren(upd, is_new=False, vorher_item=akt_it)

    def _fristen_kontext_typ_aendern_dialog(self, item: WiedervorlageEintrag | None) -> None:
        items = [item] if item is not None else self._ausgewaehlte_fristen()
        if not items:
            return
        if len(items) > 1 and not self._mehrfach_aktion_pruefen(items):
            return

        ref_item = items[0]
        dlg = tk.Toplevel(self.root)
        dlg.title(
            f"Typ ändern für {len(items)} Einträge ({ref_item.aktenzeichen})"
            if len(items) > 1
            else f"Typ ändern – #{ref_item.id} ({ref_item.aktenzeichen})"
        )
        dlg.transient(self.root)
        dlg.grab_set()
        self._positioniere_im_hauptfenster(dlg, 380, 155)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        typen_liste = list(self.fristen_cfg.standard_typen or WV_TYPEN)
        for it in items:
            if it.typ and it.typ not in typen_liste:
                typen_liste.append(it.typ)
        var_typ = tk.StringVar(value=ref_item.typ or "Wiedervorlage")

        ttk.Label(frm, text="Neuer Typ:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=(0, 10))
        cb = ttk.Combobox(frm, textvariable=var_typ, values=typen_liste, state="readonly")
        cb.grid(row=0, column=1, sticky="ew", pady=(0, 10))
        cb.focus_set()

        def speichern_typ(_event=None) -> None:
            neuer_typ = var_typ.get().strip()
            if not neuer_typ:
                return
            dlg.destroy()
            for it in items:
                if getattr(it, "ist_notiz_vermerk", False):
                    continue
                upd = WiedervorlageEintrag.from_dict(it.to_dict())
                upd.typ = neuer_typ
                self._frist_speichern_und_aktualisieren(upd, is_new=False, vorher_item=it)

        btns = ttk.Frame(frm)
        btns.grid(row=1, column=0, columnspan=2, sticky="ew")
        ttk.Button(btns, text="OK", command=speichern_typ).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        cb.bind("<Return>", speichern_typ)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _fristen_notiz_dialog(self) -> None:
        if self.aktuelle_akte is None:
            return
        az_clean = self.aktuelle_akte.az
        nrepo = self._get_notizen_repo_fuer_fristen()
        notizen = nrepo.liste_notizen_fuer_akte(az_clean) if nrepo is not None else []
        if not notizen and nrepo is not None:
            ndatei = nrepo.erstelle_notiz(
                az=az_clean,
                titel=f"Aktennotiz {az_clean}",
                inhalt="",
                rubrum=str(getattr(self.aktuelle_akte, "rubrum", "") or ""),
            )
        elif notizen:
            ndatei = notizen[0].pfad
        else:
            messagebox.showinfo("Notizen", "Kein Notizen-Repository verfügbar.", parent=self.root)
            return

        if hasattr(self, "oeffne_markdown_editor"):
            self.oeffne_markdown_editor(
                ndatei,
                titel_vorgabe=f"Aktennotiz {az_clean}",
                on_saved=lambda: self._fristen_fuer_akte_laden(az_clean),
            )
        else:
            messagebox.showinfo("Notizdatei", str(ndatei), parent=self.root)

    def _on_fristen_rechtsklick(self, event: tk.Event) -> None:
        row_iid = self.tree_fristen.identify_row(event.y)
        if not row_iid:
            return
        aktuelle_sel = set(self.tree_fristen.selection())
        if row_iid not in aktuelle_sel:
            self.tree_fristen.selection_set(row_iid)
        self.tree_fristen.focus(row_iid)

        ausgewaehlt = self._ausgewaehlte_fristen()
        if not ausgewaehlt:
            return
        geklickt_item = next(
            (x for x in ausgewaehlt if str(x.id) == str(row_iid)),
            ausgewaehlt[0],
        )

        menu = tk.Menu(self.root, tearoff=0)
        if getattr(geklickt_item, "ist_notiz_vermerk", False):
            menu.add_command(
                label="Notiz-Editor öffnen",
                command=lambda it=geklickt_item: self._oeffne_notiz_aus_frist_item(it),
            )
            menu.add_separator()
            menu.add_command(label="Abbruch", command=menu.unpost)
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
            return

        menu.add_command(label="Notiz", command=self._fristen_notiz_dialog)
        menu.add_command(label="Erl+Neu", command=self._fristen_erl_und_neu_dialog)
        menu.add_command(label="Neu", command=self._fristen_neu_dialog)
        menu.add_command(label="erledigt", command=self._fristen_erledigen_direkt)
        menu.add_command(
            label="AkteWV",
            command=lambda it=geklickt_item: self._starte_fristen_programm(["--Akte", it.aktenzeichen]),
        )
        menu.add_separator()
        menu.add_command(label="Morgen", command=lambda: self._fristen_verschiebe_zeitraum(None, tage=1))
        menu.add_command(label="1 Woche", command=lambda: self._fristen_verschiebe_zeitraum(None, tage=7))
        menu.add_command(label="2 Wochen", command=lambda: self._fristen_verschiebe_zeitraum(None, tage=14))
        menu.add_command(label="3 Wochen", command=lambda: self._fristen_verschiebe_zeitraum(None, tage=21))
        menu.add_command(label="1 Monat", command=lambda: self._fristen_verschiebe_zeitraum(None, monate=1))
        menu.add_command(label="6 Wochen", command=lambda: self._fristen_verschiebe_zeitraum(None, tage=42))
        menu.add_command(label="2 Monate", command=lambda: self._fristen_verschiebe_zeitraum(None, monate=2))
        menu.add_command(label="3 Monate", command=lambda: self._fristen_verschiebe_zeitraum(None, monate=3))
        menu.add_command(label="6 Monate", command=lambda: self._fristen_verschiebe_zeitraum(None, monate=6))
        menu.add_command(label="12 Monate", command=lambda: self._fristen_verschiebe_zeitraum(None, monate=12))
        menu.add_command(label="Datum", command=lambda: self._fristen_kontext_datum_dialog(None))
        menu.add_separator()
        menu.add_command(label="Umbenennen", command=lambda: self._fristen_kontext_umbenennen_dialog(None))
        menu.add_command(label="Typ ändern", command=lambda: self._fristen_kontext_typ_aendern_dialog(None))
        menu.add_command(
            label="Eintrag bearbeiten",
            command=self._fristen_bearbeiten_dialog,
        )
        menu.add_separator()
        menu.add_command(label="Abbruch", command=menu.unpost)

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
