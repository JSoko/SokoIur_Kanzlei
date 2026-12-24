# -*- coding: utf-8 -*-
r"""
Kopfzeilen-, Schrift- und Verbindungsstatus-/Ampel-Mixin für SokoIur Akte.
"""
# Datei: si/Akte/akte_kopf_status_ui.py
from __future__ import annotations

import sys
import time
import tkinter.font as tkfont
from tkinter import messagebox, ttk

from si_core import ermittle_ampel_und_db_status


class AkteKopfStatusUiMixin:
    """Mixin für Kopfzeilenfarben (abgelegt/offline), Schriftenanwendung, Ampel-Status und Offline-Sync-Abfrage."""

    def _aktualisiere_kopf_farbe(self) -> None:
        ist_ab = bool(getattr(self.aktuelle_akte, "ist_abgelegt", False))
        ist_off = bool(getattr(self.cfg, "offline_modus", False))
        try:
            std_fg = ttk.Style(self.root).lookup("TLabel", "foreground") or "#0f172a"
        except Exception:
            std_fg = "#0f172a"
        if ist_ab:
            farbe = "#dc2626"
        elif ist_off:
            farbe = "#4169e1"
        else:
            farbe = std_fg
        if hasattr(self, "lbl_az_titel") and self.lbl_az_titel.winfo_exists():
            self.lbl_az_titel.configure(foreground=farbe)
        if hasattr(self, "lbl_rubrum_titel") and self.lbl_rubrum_titel.winfo_exists():
            self.lbl_rubrum_titel.configure(foreground=farbe)

    def _wende_akte_schriften_an(self) -> None:
        if not hasattr(self, "root") or not self.root.winfo_exists():
            return
        ui_fam, ui_sz, ui_wt = self.cfg.schriften.get("ui", (self.cfg.schriftart, self.cfg.schriftgroesse, "normal"))
        self.cfg.schriftart = ui_fam
        self.cfg.schriftgroesse = ui_sz

        try:
            style = ttk.Style(self.root)
            style.configure(".", font=(ui_fam, ui_sz, "bold" if "bold" in ui_wt else "normal"))
            baum_font = self._schrift_fuer_bereich("baum")
            style.configure("Treeview", font=baum_font, rowheight=max(20, int(baum_font[1] * 2.1)))
            style.configure("Treeview.Heading", font=(ui_fam, max(8, ui_sz), "bold"))
        except Exception:
            pass

        if hasattr(self, "lbl_az_titel") and self.lbl_az_titel.winfo_exists():
            self.lbl_az_titel.configure(font=self._schrift_fuer_bereich("kopf", delta_groesse=1, extra_weight="bold"))
        if hasattr(self, "lbl_rubrum_titel") and self.lbl_rubrum_titel.winfo_exists():
            self.lbl_rubrum_titel.configure(font=self._schrift_fuer_bereich("kopf", extra_weight="bold"))
        if hasattr(self, "lbl_status_text") and self.lbl_status_text.winfo_exists():
            self.lbl_status_text.configure(font=self._schrift_fuer_bereich("ui"))

        if hasattr(self, "text_detail") and self.text_detail.winfo_exists():
            det_font = self._schrift_fuer_bereich("detail")
            self.text_detail.configure(font=det_font)
            for tag_n in tuple(self.text_detail.tag_names()):
                if tag_n == "kopf":
                    self.text_detail.tag_configure("kopf", font=self._schrift_fuer_bereich("detail", delta_groesse=1, extra_weight="bold"))
                elif tag_n == "abschnitt":
                    self.text_detail.tag_configure("abschnitt", font=self._schrift_fuer_bereich("detail", extra_weight="bold"))
                elif tag_n.startswith("ges_"):
                    self.text_detail.tag_configure(tag_n, font=self._schrift_fuer_bereich("detail", extra_weight="bold"))
                elif tag_n.startswith("ak_aktiv_"):
                    self.text_detail.tag_configure(tag_n, font=self._schrift_fuer_bereich("detail", extra_weight="bold"))
                elif tag_n.startswith("ak_abl_"):
                    self.text_detail.tag_configure(tag_n, font=self._schrift_fuer_bereich("detail"))

        if hasattr(self, "tree_files") and self.tree_files.winfo_exists():
            f_font = self._schrift_fuer_bereich("dateien")
            try:
                tkfont.nametofont("AkteDateienFont").configure(family=f_font[0], size=f_font[1])
            except Exception:
                pass

        if hasattr(self, "tree_fristen") and self.tree_fristen.winfo_exists():
            wv_font = self._schrift_fuer_bereich("fristen")
            try:
                tkfont.nametofont("AkteFristenFont").configure(family=wv_font[0], size=wv_font[1])
            except Exception:
                pass

        if hasattr(self, "tree_aktenkonto") and self.tree_aktenkonto.winfo_exists():
            ak_font = self._schrift_fuer_bereich("aktenkonto")
            try:
                tkfont.nametofont("AkteKontoFont").configure(family=ak_font[0], size=ak_font[1])
            except Exception:
                pass

        self._aktualisiere_kopf_farbe()
        if self.aktuelle_akte is not None:
            self._ansicht_aktualisieren()

    def _pruefe_verbindung_und_schalte_offline(self, timeout_sek: float = 2.0) -> dict[str, object]:
        status = ermittle_ampel_und_db_status(
            self.siu,
            self.db_cfg,
            timeout_sek=max(0.2, float(timeout_sek)),
        )
        pg_ok = bool(status.get("pg_online"))
        self.cfg.offline_modus = (str(status.get("modus")) == "offline")
        self.systemstatus = status
        self._aktualisiere_kopf_farbe()
        self._last_status_check_ts = time.monotonic()
        self._ampel_tooltip_text = str(status.get("ampel_tooltip") or status.get("ampel_text") or "")

        if hasattr(self, "service") and hasattr(self.service, "akten_repo"):
            self.service.akten_repo.offline_modus = self.cfg.offline_modus
        if hasattr(self, "_ensure_wv_repo_db_cfg_fuer_modus"):
            self._ensure_wv_repo_db_cfg_fuer_modus()
            if not pg_ok and hasattr(self.service.akten_repo, "invalidiere_pg_status"):
                self.service.akten_repo.invalidiere_pg_status()

        if self.lbl_ampel_symbol is not None and self.lbl_ampel_symbol.winfo_exists():
            self.lbl_ampel_symbol.configure(fg=str(status.get("ampel_farbe") or "#dc2626"))

        if hasattr(self, "var_online_anzeige"):
            self.var_online_anzeige.set(str(status.get("ampel_text") or ""))
        return status

    def _frage_und_synchronisiere_bei_stabiler_verbindung(self) -> None:
        if getattr(self, "_sync_prompt_aktiv", False):
            return
        status = self._pruefe_verbindung_und_schalte_offline(timeout_sek=2.0)
        if str(status.get("modus")) != "network" or not bool(status.get("netz_pg_online")):
            return
        ausstehend = int(status.get("offene_journal") or 0)
        if ausstehend <= 0:
            return

        self._sync_prompt_aktiv = True
        try:
            bestaetigt = messagebox.askyesno(
                "Stabile Verbindung erkannt – Rückabgleich?",
                f"Es besteht wieder eine Verbindung zur Netzwerk-PostgreSQL und es liegen "
                f"{ausstehend} lokale Offline-Änderungen im Journal vor.\n\n"
                "Sollen die Offline-Änderungen jetzt mit PostgreSQL abgeglichen werden?",
                parent=self.root,
            )
            if not bestaetigt:
                return
            if hasattr(self, "service") and hasattr(self.service, "sync_pending_offline_changes"):
                self.service.sync_pending_offline_changes()
            self.var_status.set("Offline-Änderungen wurden mit PostgreSQL abgeglichen.")
            self._aktualisiere_status(force_check=True)
            if self.aktuelle_akte is not None:
                self.akte_laden_und_anzeigen(self.aktuelle_akte.az)
        finally:
            self._sync_prompt_aktiv = False

    def _systemstatus_umschalten(self) -> None:
        self.dialog_offline_postgres_umschalten()

    def _aktualisiere_status(self, force_check: bool = False) -> None:
        jetzt_mono = time.monotonic()
        if not force_check and self.systemstatus and (jetzt_mono - self._last_status_check_ts) < 2.0:
            status = self.systemstatus
        else:
            status = ermittle_ampel_und_db_status(
                self.siu,
                self.db_cfg,
                timeout_sek=2.0,
            )
            self._last_status_check_ts = jetzt_mono
            self.systemstatus = status

        self._ampel_tooltip_text = str(status.get("ampel_tooltip") or status.get("ampel_text") or "")
        self.cfg.offline_modus = (str(status.get("modus")) == "offline")
        self._aktualisiere_kopf_farbe()
        farbe = str(status.get("ampel_farbe") or "#dc2626")
        ampel_txt = str(status.get("ampel_text") or "")

        if hasattr(self, "service") and hasattr(self.service, "akten_repo"):
            self.service.akten_repo.offline_modus = self.cfg.offline_modus
        if hasattr(self, "_ensure_wv_repo_db_cfg_fuer_modus"):
            self._ensure_wv_repo_db_cfg_fuer_modus()

        if self.lbl_ampel_symbol is not None and self.lbl_ampel_symbol.winfo_exists():
            self.lbl_ampel_symbol.configure(fg=farbe)

        if hasattr(self, "var_online_anzeige"):
            self.var_online_anzeige.set(ampel_txt)

        az_txt = self.aktuelle_akte.az if self.aktuelle_akte else "keine Akte"
        rub_txt = (self.aktuelle_akte.rubrum[:30] if self.aktuelle_akte else "")
        basis_titel = f"SokoIurAkte: {az_txt} | {rub_txt} V{self.version}".strip()
        if not getattr(sys, "frozen", False):
            basis_titel = f"{basis_titel} PYTHON"
        self.root.title(basis_titel)
        self.var_status.set(f"{ampel_txt} | Pfad {self.cfg.effektives_netz_verzeichnis}")
        self._aktualisiere_mail_eingang_button()
