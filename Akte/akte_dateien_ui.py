# -*- coding: utf-8 -*-
r"""
Dateilisten-Ansicht, Spaltenbreiten-Persistenz, Hover-Vorschau (PDF/Bilder/Office),
Win32-Drag&Drop-Feld und Datei-Kontextmenü.
"""
from __future__ import annotations

import os
import platform
import subprocess
import tkinter as tk
import urllib.parse
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

from si_core import get_ini_ci, read_ini_safe, write_ini_cp1252
from si_core.siu_io import ist_systemstatus_online, rtf_zu_klartext
from si_core.drop_fenster import DropWindowLauncher
from akte_service import DateiEintrag


class AkteDateienUiMixin:
    """Mixin für Datei- und Ordneransichten in SokoIurAkteApp."""

    def _ist_in_unterordner(self) -> bool:
        if not self.aktueller_unterordner or not self.basis_unterordner:
            return False
        akt = Path(self.aktueller_unterordner)
        bas = Path(self.basis_unterordner)
        return akt != bas and len(akt.parts) > len(bas.parts)

    def _aktueller_bereichs_pfad(self, bereich: str) -> Path:
        sub = "Akte" if bereich == "Dokumente" else bereich
        return (self.cfg.effektives_netz_verzeichnis / "Akten" / sub / self.aktueller_unterordner).resolve()

    def _pfad_in_zwischenablage_kopieren(self, bereich: str) -> None:
        ziel_str = str(self._aktueller_bereichs_pfad(bereich))
        self.root.clipboard_clear()
        self.root.clipboard_append(ziel_str)
        self.root.update()
        self.var_status.set("Pfad wurde in die Zwischenablage kopiert")

    @staticmethod
    def _formatiere_datum_dd_mm_yy(eintrag: DateiEintrag) -> str:
        if eintrag.ist_ordner:
            return ""
        raw = (eintrag.datum_yymmdd or "").strip()
        if len(raw) == 6 and raw.isdigit():
            yy, mm, dd = raw[:2], raw[2:4], raw[4:6]
            return f"{dd}.{mm}.{yy}"
        if eintrag.mtime_ts:
            try:
                return datetime.fromtimestamp(eintrag.mtime_ts).strftime("%d.%m.%y")
            except (ValueError, OSError):
                pass
        return raw

    @staticmethod
    def _parse_datum_flexibel_eingabe(raw_str: str) -> datetime | None:
        s = (raw_str or "").strip()
        if not s:
            return None
        for fmt in ("%d.%m.%Y", "%d.%m.%y", "%ddmmyyyy", "%ddmmyy"):
            try:
                if fmt == "%ddmmyyyy":
                    if len(s) == 8 and s.isdigit():
                        return datetime.strptime(s, "%d%m%Y")
                elif fmt == "%ddmmyy":
                    if len(s) == 6 and s.isdigit():
                        return datetime.strptime(s, "%d%m%y")
                else:
                    return datetime.strptime(s, fmt)
            except ValueError:
                continue
        return None

    def _update_dateispalten_koepfe(self) -> None:
        if not hasattr(self, "tree_files"):
            return
        for cid, base_title in self.SORTIERBARE_SPALTEN.items():
            if cid == self.file_sort_col:
                pfeil = " ▼" if self.file_sort_desc else " ▲"
                self.tree_files.heading(cid, text=f"{base_title}{pfeil}")
            else:
                self.tree_files.heading(cid, text=base_title)

    def _sortiere_und_rendere_dateien(self) -> None:
        hoch_eintrag = [d for d in self.aktuelle_dateien if d.ist_ordner and d.name == ".."]
        ordner = [d for d in self.aktuelle_dateien if d.ist_ordner and d.name != ".."]
        dateien = [d for d in self.aktuelle_dateien if not d.ist_ordner]
        ordner.sort(key=lambda d: d.name.lower())

        if self.file_sort_col == "beschreibung":
            dateien.sort(key=lambda d: (d.beschreibung.lower(), d.name.lower()), reverse=self.file_sort_desc)
        elif self.file_sort_col == "dateiname":
            dateien.sort(key=lambda d: (d.name.lower(), d.mtime_ts), reverse=self.file_sort_desc)
        elif self.file_sort_col == "kb":
            dateien.sort(key=lambda d: (d.groesse_kb, d.name.lower()), reverse=self.file_sort_desc)
        else:
            dateien.sort(key=lambda d: (d.mtime_ts, d.name.lower()), reverse=self.file_sort_desc)

        self.aktuelle_dateien = hoch_eintrag + ordner + dateien
        self._update_dateispalten_koepfe()
        self.tree_files.delete(*self.tree_files.get_children())
        az_cur = (getattr(getattr(self, "aktuelle_akte", None), "az", "") or "").strip()
        for idx, d in enumerate(self.aktuelle_dateien):
            if d.ist_ordner:
                typ_txt = ">"
                anzeige_name = d.name
                anzeige_kurz = d.kurzname
            else:
                prefix = "XX." if d.ist_ablage_alt else ("X." if d.ist_ablage else "")
                typ_txt = f"{prefix}{d.endung}"
                anzeige_name = d.name
                anzeige_kurz = d.kurzname
                if (
                    hasattr(self, "_ist_akten_notiz_eintrag")
                    and self._ist_akten_notiz_eintrag(d)
                    and hasattr(self, "_notiz_anzeigename_ohne_praefix")
                ):
                    anzeige_name = self._notiz_anzeigename_ohne_praefix(d.name, az_hinweis=az_cur)
                    anzeige_kurz = self._notiz_anzeigename_ohne_praefix(d.kurzname, az_hinweis=az_cur)
            self.tree_files.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(typ_txt, anzeige_kurz, d.beschreibung, self._formatiere_datum_dd_mm_yy(d), d.groesse_kb, anzeige_name),
            )
        self._on_datei_auswahl()

    def _on_dateispalte_klick(self, col: str) -> None:
        if col not in self.SORTIERBARE_SPALTEN:
            return
        if self.file_sort_col == col:
            self.file_sort_desc = not self.file_sort_desc
        else:
            self.file_sort_col = col
            self.file_sort_desc = col in ("datum", "kb")
        self._sortiere_und_rendere_dateien()

    @staticmethod
    def _normalisiere_dateibereich(bereich: str | None) -> str:
        b = (bereich or "Dokumente").strip()
        low = b.lower()
        if low == "cloud":
            return "Cloud"
        if low == "bea":
            return "Bea"
        return "Dokumente"

    def _ermittle_ansichts_modus(self) -> str:
        if self.aktuelle_akte is not None and self.aktuelle_akte.ist_abgelegt:
            return "abgelegt"
        try:
            if self.root.state() == "zoomed":
                return "maximiert"
        except Exception:
            pass
        return "normal"

    def _ermittle_aufloesung_dpi_schluessel(self) -> str:
        try:
            sw = int(self.root.winfo_screenwidth())
            sh = int(self.root.winfo_screenheight())
            dpi = int(round(float(self.root.winfo_fpixels("1i"))))
        except Exception:
            sw, sh, dpi = 0, 0, 96
        return f"{sw}x{sh}@{dpi}dpi"

    def _spalten_schluessel(self, bereich: str | None = None) -> tuple[str, str, str]:
        b_norm = self._normalisiere_dateibereich(bereich or getattr(self, "_aktiver_dateibereich", "Dokumente"))
        return (b_norm, self._ermittle_ansichts_modus(), self._ermittle_aufloesung_dpi_schluessel())

    def _standard_spaltenbreiten(self) -> dict[str, int]:
        return {cid: meta[1] for cid, meta in self.DATEISPALTE_DEFAULTS.items()}

    def _parse_spaltenbreiten_str(self, raw: str) -> dict[str, int]:
        breiten = self._standard_spaltenbreiten()
        for teil in (raw or "").split(";"):
            teil = teil.strip()
            if "=" not in teil:
                continue
            col, val = teil.split("=", 1)
            col_c = col.strip().lower()
            if col_c not in breiten:
                continue
            min_w = self.DATEISPALTE_DEFAULTS[col_c][2]
            try:
                breiten[col_c] = max(min_w, min(2000, int(round(float(val.strip().replace(",", "."))))))
            except ValueError:
                continue
        return breiten

    @staticmethod
    def _formatiere_spaltenbreiten_str(breiten: dict[str, int]) -> str:
        return ";".join(f"{col}={int(w)}" for col, w in breiten.items())

    @staticmethod
    def _benutzer_kennung() -> str:
        return (os.environ.get("USERNAME") or os.environ.get("USER") or "default").strip() or "default"

    def _pg_spalten_verbunden(self) -> bool:
        if not ist_systemstatus_online(self.siu):
            return False
        if not hasattr(self, "service") or not hasattr(self.service, "akten_repo"):
            return False
        return bool(self.service.akten_repo.ist_pg_erreichbar(max_alter_sek=5.0, timeout_sek=0.4))

    @staticmethod
    def _ensure_pg_spalten_tabelle(cur) -> None:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS public.akte_ui_spaltenbreiten (
                benutzer TEXT NOT NULL,
                bereich TEXT NOT NULL,
                ansichts_modus TEXT NOT NULL DEFAULT 'normal',
                aufloesung_dpi TEXT NOT NULL DEFAULT '0x0@96dpi',
                breiten_str TEXT NOT NULL,
                aktualisiert_am TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (benutzer, bereich, ansichts_modus, aufloesung_dpi)
            );
            """
        )

    def _lade_alle_dateispalteneinstellungen(self) -> None:
        self._datei_spaltenbreiten_cache = {}
        benutzer = self._benutzer_kennung()
        benutzer_low = benutzer.lower()

        if self._pg_spalten_verbunden():
            try:
                with self.service.akten_repo._connect_pg(timeout_sek=1.5) as conn:
                    with conn.cursor() as cur:
                        self._ensure_pg_spalten_tabelle(cur)
                        cur.execute(
                            """
                            SELECT bereich, ansichts_modus, aufloesung_dpi, breiten_str
                            FROM public.akte_ui_spaltenbreiten
                            WHERE benutzer = %s;
                            """,
                            (benutzer,),
                        )
                        for ber, modus, dpi_key, b_str in cur.fetchall() or []:
                            key = (
                                self._normalisiere_dateibereich(str(ber or "")),
                                str(modus or "normal").strip() or "normal",
                                str(dpi_key or "0x0@96dpi").strip() or "0x0@96dpi",
                            )
                            self._datei_spaltenbreiten_cache[key] = self._parse_spaltenbreiten_str(str(b_str or ""))
                return
            except Exception:
                pass

        if hasattr(self, "service") and hasattr(self.service, "sqlite_cache"):
            try:
                for row in self.service.sqlite_cache.load_cached_rows("akte_ui_spaltenbreiten"):
                    row_benutzer = str(row.get("benutzer") or "").strip().lower()
                    if row_benutzer and row_benutzer != benutzer_low:
                        continue
                    key = (
                        self._normalisiere_dateibereich(str(row.get("bereich") or "")),
                        str(row.get("ansichts_modus") or "normal").strip() or "normal",
                        str(row.get("aufloesung_dpi") or "0x0@96dpi").strip() or "0x0@96dpi",
                    )
                    self._datei_spaltenbreiten_cache[key] = self._parse_spaltenbreiten_str(
                        str(row.get("breiten_str") or "")
                    )
            except Exception:
                pass

    def _speichere_spaltenbreiten_in_pg(
        self,
        key: tuple[str, str, str],
        breiten: dict[str, int],
    ) -> None:
        if not self._pg_spalten_verbunden():
            return
        bereich, modus, dpi_key = key
        benutzer = self._benutzer_kennung()
        wert_str = self._formatiere_spaltenbreiten_str(breiten)
        try:
            with self.service.akten_repo._connect_pg(timeout_sek=1.5) as conn:
                with conn.cursor() as cur:
                    self._ensure_pg_spalten_tabelle(cur)
                    cur.execute(
                        """
                        INSERT INTO public.akte_ui_spaltenbreiten (
                            benutzer, bereich, ansichts_modus, aufloesung_dpi, breiten_str, aktualisiert_am
                        )
                        VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                        ON CONFLICT (benutzer, bereich, ansichts_modus, aufloesung_dpi)
                        DO UPDATE SET
                            breiten_str = EXCLUDED.breiten_str,
                            aktualisiert_am = CURRENT_TIMESTAMP;
                        """,
                        (benutzer, bereich, modus, dpi_key, wert_str),
                    )
        except Exception:
            pass

    def _lese_aktuelle_dateispaltenbreiten(self) -> dict[str, int]:
        breiten = self._standard_spaltenbreiten()
        if not hasattr(self, "tree_files") or not self.tree_files.winfo_exists():
            return breiten
        for cid, meta in self.DATEISPALTE_DEFAULTS.items():
            min_w = meta[2]
            try:
                w_val = int(self.tree_files.column(cid, "width"))
                if w_val > 0:
                    breiten[cid] = max(min_w, w_val)
            except Exception:
                pass
        return breiten

    def _wende_dateispaltenbreiten_an(self, bereich: str) -> None:
        if not hasattr(self, "tree_files") or not self.tree_files.winfo_exists():
            return
        b_norm = self._normalisiere_dateibereich(bereich)
        self._aktiver_dateibereich = b_norm
        key = self._spalten_schluessel(b_norm)
        if key not in self._datei_spaltenbreiten_cache and self._pg_spalten_verbunden():
            self._lade_alle_dateispalteneinstellungen()
        breiten = self._datei_spaltenbreiten_cache.get(key) or self._standard_spaltenbreiten()
        for cid, meta in self.DATEISPALTE_DEFAULTS.items():
            min_w = meta[2]
            w_val = max(min_w, int(breiten.get(cid, meta[1])))
            self.tree_files.column(cid, width=w_val, minwidth=min_w)

    def _merke_aktuelle_dateispaltenbreiten(
        self,
        bereich: str | None = None,
        sofort_pg: bool = False,
    ) -> None:
        if not hasattr(self, "tree_files") or not self.tree_files.winfo_exists():
            return
        key = self._spalten_schluessel(bereich)
        aktuelle = self._lese_aktuelle_dateispaltenbreiten()
        self._datei_spaltenbreiten_cache[key] = aktuelle

        if self._spalten_save_job is not None:
            try:
                self.root.after_cancel(self._spalten_save_job)
            except Exception:
                pass
            self._spalten_save_job = None

        if sofort_pg:
            self._speichere_spaltenbreiten_in_pg(key, aktuelle)
        else:
            self._spalten_save_job = self.root.after(
                250,
                lambda k=key, b=dict(aktuelle): self._flush_spaltenbreiten_pg(k, b),
            )

    def _flush_spaltenbreiten_pg(self, key: tuple[str, str, str], breiten: dict[str, int]) -> None:
        self._spalten_save_job = None
        self._speichere_spaltenbreiten_in_pg(key, breiten)

    def _zeige_dateiliste(self, bereich: str, unterordner: str) -> None:
        if hasattr(self, "_aktiver_dateibereich") and self.file_frame.winfo_ismapped():
            self._merke_aktuelle_dateispaltenbreiten(self._aktiver_dateibereich, sofort_pg=True)

        b_norm = self._normalisiere_dateibereich(bereich)
        self.aktueller_unterordner = unterordner
        self._wende_dateispaltenbreiten_an(b_norm)
        self.text_detail.grid_remove()
        if hasattr(self, "fristen_frame"):
            self.fristen_frame.grid_remove()
        if hasattr(self, "aktenkonto_frame"):
            self.aktenkonto_frame.grid_remove()
        self.file_frame.grid(row=0, column=0, sticky="nsew")
        eintraege = self.service.liste_verzeichnis(bereich, unterordner)

        if self._ist_in_unterordner():
            parent_rel = Path(unterordner).parent
            eintraege.insert(
                0,
                DateiEintrag(
                    name="..",
                    kurzname="..",
                    beschreibung="Übergeordneter Ordner",
                    endung="ORDNER",
                    pfad=Path(parent_rel),
                    ist_ordner=True,
                    ist_ablage=False,
                    ist_ablage_alt=False,
                    mtime_ts=0.0,
                    datum_yymmdd="",
                    groesse_kb=0,
                ),
            )

        self.aktuelle_dateien = eintraege
        self._sortiere_und_rendere_dateien()

    def _ausgewaehlte_datei(self) -> DateiEintrag | None:
        sel = self.tree_files.selection() if hasattr(self, "tree_files") else ()
        if not sel:
            return None
        try:
            idx = int(sel[0])
        except ValueError:
            return None
        if 0 <= idx < len(self.aktuelle_dateien):
            return self.aktuelle_dateien[idx]
        return None

    def _on_datei_auswahl(self, _event=None) -> None:
        eintrag = self._ausgewaehlte_datei()
        aktiv_datei = bool(
            eintrag is not None
            and eintrag.name != ".."
            and self.aktuelle_akte is not None
            and not self.aktuelle_akte.ist_abgelegt
            and not eintrag.ist_ablage
        )
        if self.btn_beschreibung_aendern is not None:
            self.btn_beschreibung_aendern.configure(state="normal" if aktiv_datei else "disabled")
        if self.btn_datei_umbenennen is not None:
            aktiv_umbenennen = bool(aktiv_datei and eintrag is not None and not eintrag.ist_ordner)
            self.btn_datei_umbenennen.configure(state="normal" if aktiv_umbenennen else "disabled")

    def _on_datei_doppelklick(self, _event=None) -> None:
        eintrag = self._ausgewaehlte_datei()
        if eintrag is None:
            return
        if eintrag.ist_ordner:
            if eintrag.name == "..":
                if self._ist_in_unterordner():
                    parent_rel = str(Path(self.aktueller_unterordner).parent)
                    self._zeige_dateiliste(self.aktueller_knoten, parent_rel)
                    self.var_status.set(f"Verzeichnis: {parent_rel}")
                return

            akten_root = self.cfg.effektives_netz_verzeichnis / "Akten"
            moegliche_basen = [
                akten_root / "Akte",
                akten_root / "Ablage",
                akten_root / "AblageAlt",
                akten_root / "Cloud",
                akten_root / "CloudAblage",
                akten_root / "Bea",
                akten_root / "BeaAblage",
            ]
            rel_pfad: str | None = None
            for basis in moegliche_basen:
                try:
                    rel_pfad = str(eintrag.pfad.resolve().relative_to(basis.resolve()))
                    break
                except ValueError:
                    continue

            if rel_pfad is None:
                messagebox.showwarning("Ordner kann nicht geöffnet werden", f"Der relative Pfad für '{eintrag.pfad}' konnte nicht ermittelt werden.", parent=self.root)
                return

            self._zeige_dateiliste(self.aktueller_knoten, rel_pfad)
            self.var_status.set(f"Ordner geöffnet: {rel_pfad}")
            return
        if platform.system() == "Windows":
            os.startfile(str(eintrag.pfad))  # type: ignore[attr-defined]
        self.var_status.set(f"'{eintrag.name}' geöffnet.")

    def _datei_hover_schliessen(self, _event=None) -> None:
        if getattr(self, "_hover_job", None):
            try:
                self.root.after_cancel(self._hover_job)
            except Exception:
                pass
            self._hover_job = None
        self._hover_row_iid = ""
        win = getattr(self, "_hover_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except Exception:
                pass
            self._hover_win = None
        self._hover_photo_ref = None

    def _on_datei_hover_motion(self, event: tk.Event) -> None:
        if not hasattr(self, "tree_files") or not self.tree_files.winfo_exists():
            return
        row_iid = self.tree_files.identify_row(event.y)
        if not row_iid:
            self._datei_hover_schliessen()
            return
        if row_iid == getattr(self, "_hover_row_iid", "") and getattr(self, "_hover_win", None) is not None:
            return
        self._datei_hover_schliessen()
        self._hover_row_iid = row_iid
        x_root = int(event.x_root) + 18
        y_root = int(event.y_root) + 18
        self._hover_job = self.root.after(
            350,
            lambda iid=row_iid, xr=x_root, yr=y_root: self._datei_hover_anzeigen(iid, xr, yr),
        )

    def _pdf_erste_seite_als_png(self, pdf_pfad: Path) -> Path | None:
        r"""Rendert Seite 1 eines PDFs mit pypdfium2 + Pillow als PNG; liefert None bei Fehler/Fehlen."""
        if not pdf_pfad.exists() or not pdf_pfad.is_file():
            return None
        try:
            st = pdf_pfad.stat()
        except OSError:
            return None

        cache_key = f"{pdf_pfad.resolve()}::{st.st_mtime_ns}::{st.st_size}"
        if cache_key in self._pdf_vorschau_cache:
            cached_p = self._pdf_vorschau_cache[cache_key]
            if cached_p.exists():
                return cached_p

        temp_root = (os.environ.get("TEMP") or os.environ.get("TMP") or "").strip()
        out_dir = (Path(temp_root) if temp_root else Path(__file__).resolve().parent) / "si_pdf_vorschau"
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None

        out_png = out_dir / f"prev_{abs(hash(cache_key))}.png"
        if out_png.exists():
            self._pdf_vorschau_cache[cache_key] = out_png
            return out_png

        try:
            import pypdfium2 as pdfium  # type: ignore[import-not-found]
            from PIL import Image  # type: ignore[import-not-found]

            doc = pdfium.PdfDocument(str(pdf_pfad))
            try:
                if len(doc) > 0:
                    page = doc[0]
                    try:
                        bitmap = page.render(scale=1.25)
                        pil_img = bitmap.to_pil()
                        if not isinstance(pil_img, Image.Image):
                            pil_img = pil_img.convert("RGBA")
                        pil_img.save(out_png, format="PNG")
                        self._pdf_vorschau_cache[cache_key] = out_png
                        return out_png
                    finally:
                        page.close()
            finally:
                doc.close()
        except Exception:
            return None

        return None

    def _get_drop_manager(self) -> Win32DropManager:
        mgr = getattr(self, "_win32_drop_manager", None)
        if mgr is None:
            mgr = Win32DropManager(self._on_win32_drop_paths)
            self._win32_drop_manager = mgr
        return mgr

    def _on_win32_drop_paths(self, paths: list[Path], _hwnd: int) -> None:
        if not hasattr(self, "root") or not self.root.winfo_exists():
            return
        kopie = [Path(p) for p in paths]
        self.root.after(0, lambda p_list=kopie: self._verarbeite_drop_pfade(p_list))

    def _dropfeld_aktualisieren(self) -> None:
        if not hasattr(self, "lbl_dropfeld") or not self.lbl_dropfeld.winfo_exists():
            return
        aktiv = (
            self.aktuelle_akte is not None
            and not self.aktuelle_akte.ist_abgelegt
            and getattr(self, "aktueller_knoten", "") in ("Dokumente", "Cloud", "Bea")
        )
        if aktiv:
            self.lbl_dropfeld.configure(
                text=f"Drop → {self.aktueller_knoten}",
                bg="#dcfce7",
                fg="#166534",
                relief=tk.RIDGE,
            )
            if not self.lbl_dropfeld.winfo_ismapped():
                self.lbl_dropfeld.pack(side=tk.RIGHT, padx=(2, 6))
            self._registriere_dropfeld_win32()
        else:
            if self.lbl_dropfeld.winfo_ismapped():
                self.lbl_dropfeld.pack_forget()
            mgr = getattr(self, "_win32_drop_manager", None)
            if mgr is not None:
                mgr.detach("lbl_dropfeld")

    def _registriere_drop_hwnd(self, widget: tk.Widget | None, tag_key: str) -> None:
        """Registriert ein Tkinter-Widget über den zentralen Win32DropManager."""
        if platform.system() != "Windows" or widget is None:
            return
        try:
            if not widget.winfo_exists():
                return
            hwnd = int(widget.winfo_id())
            if hwnd <= 0:
                return
            self._get_drop_manager().attach(tag_key, hwnd)
        except Exception:
            pass

    def _registriere_dropfeld_win32(self) -> None:
        if platform.system() != "Windows":
            return
        self.root.update_idletasks()
        if hasattr(self, "lbl_dropfeld") and self.lbl_dropfeld.winfo_exists():
            self._registriere_drop_hwnd(self.lbl_dropfeld, "lbl_dropfeld")
        if hasattr(self, "tree_files") and self.tree_files.winfo_exists():
            self._registriere_drop_hwnd(self.tree_files, "tree_files")
        if hasattr(self, "file_frame") and self.file_frame.winfo_exists():
            self._registriere_drop_hwnd(self.file_frame, "file_frame")

    def _get_drop_launcher(self) -> DropWindowLauncher:
        launcher = getattr(self, "_drop_window_launcher", None)
        if launcher is None:
            launcher = DropWindowLauncher()
            self._drop_window_launcher = launcher
        return launcher

    def _lade_drop_fenster_geometrie(self) -> tuple[int, int, int, int]:
        x, y, w, h = -1, -1, 380, 190
        try:
            cp = read_ini_safe(self.siu.lokal_siu_path)
            sec = getattr(self, "SEKTION_LOKAL", "Aktess")
            raw_x = get_ini_ci(cp, sec, "DropFensterX", "").strip()
            raw_y = get_ini_ci(cp, sec, "DropFensterY", "").strip()
            raw_w = get_ini_ci(cp, sec, "DropFensterBreite", "").strip()
            raw_h = get_ini_ci(cp, sec, "DropFensterHoehe", "").strip()
            if raw_x:
                x = int(float(raw_x.replace(",", ".")))
            if raw_y:
                y = int(float(raw_y.replace(",", ".")))
            if raw_w:
                w = max(240, int(float(raw_w.replace(",", "."))))
            if raw_h:
                h = max(120, int(float(raw_h.replace(",", "."))))
        except Exception:
            pass
        return x, y, w, h

    def _speichere_drop_fenster_geometrie(self, x: int, y: int, w: int, h: int) -> None:
        try:
            cp = read_ini_safe(self.siu.lokal_siu_path)
            sec = getattr(self, "SEKTION_LOKAL", "Aktess")
            if not cp.has_section(sec):
                cp.add_section(sec)
            cp.set(sec, "DropFensterX", str(int(x)))
            cp.set(sec, "DropFensterY", str(int(y)))
            cp.set(sec, "DropFensterBreite", str(max(240, int(w))))
            cp.set(sec, "DropFensterHoehe", str(max(120, int(h))))
            write_ini_cp1252(self.siu.lokal_siu_path, cp)
        except Exception:
            pass

    def _dropfeld_aktualisieren(self) -> None:
        if not hasattr(self, "lbl_dropfeld") or not self.lbl_dropfeld.winfo_exists():
            return
        aktiv = (
            self.aktuelle_akte is not None
            and not self.aktuelle_akte.ist_abgelegt
            and getattr(self, "aktueller_knoten", "") in ("Dokumente", "Cloud", "Bea")
        )
        if aktiv:
            self.lbl_dropfeld.configure(
                text=f"Drop -> {self.aktueller_knoten}",
                bg="#dcfce7",
                fg="#166534",
                relief=tk.RIDGE,
                cursor="hand2",
            )
            self.lbl_dropfeld.bind("<Button-1>", lambda _e: self.oeffne_drop_fenster())
            if not self.lbl_dropfeld.winfo_ismapped():
                self.lbl_dropfeld.pack(side=tk.RIGHT, padx=(2, 6))
        else:
            if self.lbl_dropfeld.winfo_ismapped():
                self.lbl_dropfeld.pack_forget()
            launcher = getattr(self, "_drop_window_launcher", None)
            if launcher is not None:
                launcher.close_window()

    def oeffne_drop_fenster(self) -> None:
        if (
            self.aktuelle_akte is None
            or self.aktuelle_akte.ist_abgelegt
            or getattr(self, "aktueller_knoten", "") not in ("Dokumente", "Cloud", "Bea")
        ):
            return

        x, y, w, h = self._lade_drop_fenster_geometrie()
        try:
            self.root.update_idletasks()
            rx = int(self.root.winfo_rootx())
            ry = int(self.root.winfo_rooty())
            rw = max(240, int(self.root.winfo_width()))
            rh = max(120, int(self.root.winfo_height()))
            w = min(w, rw)
            h = min(h, rh)
            max_x = rx + max(0, rw - w)
            max_y = ry + max(0, rh - h)
            if x < rx or y < ry or x > max_x or y > max_y:
                x = rx + max(0, (rw - w) // 2)
                y = ry + max(0, (rh - h) // 2)
        except Exception:
            if x < 0 or y < 0:
                x, y = 200, 200

        launcher = self._get_drop_launcher()
        ok = launcher.open_window(
            bereich=self.aktueller_knoten,
            az=self.aktuelle_akte.az,
            x=x,
            y=y,
            w=w,
            h=h,
        )
        if not ok:
            return

        self.var_status.set("Drop-Fenster geoeffnet - Dateien ablegen...")
        if getattr(self, "_drop_poll_job", None) is None:
            self._drop_poll_job = self.root.after(150, self._poll_drop_fenster)

    def _poll_drop_fenster(self) -> None:
        self._drop_poll_job = None
        if not hasattr(self, "root") or not self.root.winfo_exists():
            return
        launcher = getattr(self, "_drop_window_launcher", None)
        if launcher is None:
            return

        status, paths = launcher.poll_result()
        if status == "dropped" and paths:
            geom = launcher.read_saved_geometry()
            if geom is not None:
                self._speichere_drop_fenster_geometrie(*geom)
            self._verarbeite_drop_pfade(paths)
            return

        if status == "closed":
            geom = launcher.read_saved_geometry()
            if geom is not None:
                self._speichere_drop_fenster_geometrie(*geom)
            return

        self._drop_poll_job = self.root.after(150, self._poll_drop_fenster)

    def _verarbeite_drop_pfade(self, pfade: list[Path]) -> None:
        if not pfade:
            return
        if (
            self.aktuelle_akte is None
            or self.aktuelle_akte.ist_abgelegt
            or self.aktueller_knoten not in ("Dokumente", "Cloud", "Bea")
        ):
            self.var_status.set("Dropfeld ist nur bei geöffneter Akte in Dokumente, Cloud oder beA aktiv.")
            return

        bereich = self.aktueller_knoten
        unterordner = self.aktueller_unterordner
        if not unterordner:
            from akte_config import split_aktenzeichen
            jahr, nr = split_aktenzeichen(self.aktuelle_akte.az)
            unterordner = f"{jahr}\\{nr}"

        kopiert = 0
        eml_importiert = 0
        fehler: list[str] = []

        for q_pfad in pfade:
            if not q_pfad.exists():
                continue
            if q_pfad.is_file() and q_pfad.suffix.lower() == ".eml" and bereich == "Dokumente":
                try:
                    _parsed, konflikte = self.service.eml_konflikt_pruefen(q_pfad)
                    konflikt_aktion = "umbenennen"
                    if konflikte and hasattr(self, "_frage_eml_konflikt"):
                        konflikt_aktion = self._frage_eml_konflikt(_parsed, konflikte)
                        if konflikt_aktion == "abbrechen":
                            continue
                    self.service.eml_in_akte_uebernehmen(
                        eml_pfad=q_pfad,
                        ziel_az=self.aktuelle_akte.az,
                        konflikt_aktion=konflikt_aktion,
                        posteingang_anlegen=True,
                        verschieben_quelle=False,
                    )
                    eml_importiert += 1
                    continue
                except Exception as exc:
                    fehler.append(f"{q_pfad.name}: {exc}")
                    continue

            try:
                if q_pfad.is_dir():
                    fehler.append(f"{q_pfad.name}: Ordner werden beim Drop aktuell nicht unterstützt.")
                    continue
                self.service.datei_per_drop_kopieren(
                    q_pfad,
                    bereich=bereich,
                    unterordner=unterordner,
                )
                kopiert += 1
            except Exception as exc:
                fehler.append(f"{q_pfad.name}: {exc}")

        if kopiert > 0 or eml_importiert > 0:
            self._zeige_dateiliste(bereich, unterordner)
            if hasattr(self, "_aktualisiere_mail_eingang_button"):
                self._aktualisiere_mail_eingang_button()
            teile: list[str] = []
            if kopiert > 0:
                teile.append(f"{kopiert} Element(e) nach {bereich} ({unterordner}) kopiert")
            if eml_importiert > 0:
                teile.append(f"{eml_importiert} E-Mail(s) importiert")
            self.var_status.set(" | ".join(teile) + ".")
        if fehler:
            messagebox.showwarning("Drag & Drop", "\n".join(fehler), parent=self.root)

    def _verarbeite_dropfeld_hdrop(self, hdrop: int) -> None:
        """Abwärtskompatibler Einstieg für direkte HDROP-Aufrufe."""
        mgr = self._get_drop_manager()
        pfade = mgr._extract_hdrop_paths(hdrop) if mgr._enabled and mgr._configured else []
        self._verarbeite_drop_pfade(pfade)

    @staticmethod
    def _rtf_zu_klartext(roh_text: str) -> str:
        r"""Wandelt RTF-Inhalt über si_core.rtf_zu_klartext fehlerfrei in lesbaren Klartext um."""
        try:
            return rtf_zu_klartext(roh_text)
        except Exception:
            return ""

    @staticmethod
    def _docx_zu_klartext(docx_pfad: Path) -> str:
        r"""Liest Text aus DOCX (bevorzugt python-docx, sonst Fallback über word/document.xml)."""
        try:
            import docx  # type: ignore[import-not-found]

            doc = docx.Document(str(docx_pfad))
            teile: list[str] = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
            for tbl in doc.tables:
                for row in tbl.rows:
                    zellen = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
                    if zellen:
                        teile.append(" | ".join(zellen))
            return "\n".join(teile)
        except Exception:
            pass

        try:
            import zipfile
            import xml.etree.ElementTree as ET

            with zipfile.ZipFile(docx_pfad, "r") as zf:
                xml_bytes = zf.read("word/document.xml")
            root_xml = ET.fromstring(xml_bytes)
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            absaetze: list[str] = []
            for p_elem in root_xml.findall(".//w:p", ns):
                texte = [t_elem.text for t_elem in p_elem.findall(".//w:t", ns) if t_elem.text]
                if texte:
                    absaetze.append("".join(texte).strip())
            return "\n".join(a for a in absaetze if a)
        except Exception:
            return ""

    def _text_vorschau_fuer_datei(self, pfad: Path, max_zeichen: int = 800) -> str:
        r"""Liefert eine kompakte, schnelle Textvorschau für .rtf, .docx oder .txt."""
        if not pfad.exists() or not pfad.is_file():
            return ""
        ext = pfad.suffix.lower()
        try:
            if ext == ".docx":
                text = self._docx_zu_klartext(pfad)
            elif ext == ".rtf":
                raw_bytes = pfad.read_bytes()[:32_768]
                try:
                    roh = raw_bytes.decode("cp1252", errors="replace")
                except Exception:
                    roh = raw_bytes.decode("utf-8", errors="replace")
                if len(roh) > 12_000:
                    roh = roh[:12_000]
                text = self._rtf_zu_klartext(roh)
            elif ext == ".txt":
                raw_bytes = pfad.read_bytes()[:32_768]
                try:
                    text = raw_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    text = raw_bytes.decode("cp1252", errors="replace")
            else:
                return ""
        except Exception:
            return ""

        clean = " ".join((text or "").split()).strip()
        if not clean:
            return ""
        if len(clean) > max_zeichen:
            return clean[:max_zeichen].rstrip() + " …"
        return clean

    def _speichere_vorschau_groesse(self, max_w: int, max_h: int) -> None:
        self._hover_max_w = max(200, min(900, int(max_w)))
        self._hover_max_h = max(200, min(900, int(max_h)))
        try:
            cp = read_ini_safe(self.siu.lokal_siu_path)
            if not cp.has_section(self.SEKTION_LOKAL):
                cp.add_section(self.SEKTION_LOKAL)
            cp.set(self.SEKTION_LOKAL, "VorschauBreite", str(self._hover_max_w))
            cp.set(self.SEKTION_LOKAL, "VorschauHoehe", str(self._hover_max_h))
            write_ini_cp1252(self.siu.lokal_siu_path, cp)
        except Exception:
            pass

    def dialog_vorschau_groesse(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Vorschaugröße einstellen")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        self._positioniere_im_hauptfenster(dlg, 400, 195)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        v_w = tk.StringVar(value=str(getattr(self, "_hover_max_w", 380)))
        v_h = tk.StringVar(value=str(getattr(self, "_hover_max_h", 460)))

        ttk.Label(frm, text="Max. Breite (px, 200–900):").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_w = ttk.Entry(frm, textvariable=v_w, width=10)
        ent_w.grid(row=0, column=1, sticky="w", pady=4)

        ttk.Label(frm, text="Max. Höhe (px, 200–900):").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_h = ttk.Entry(frm, textvariable=v_h, width=10)
        ent_h.grid(row=1, column=1, sticky="w", pady=4)

        presets = ttk.Frame(frm)
        presets.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 4))
        for lbl_p, pw, ph in (("Kompakt", 240, 300), ("Standard (Groß)", 380, 460), ("XL", 520, 620)):
            ttk.Button(presets, text=lbl_p, command=lambda w=pw, h=ph: (v_w.set(str(w)), v_h.set(str(h)))).pack(side=tk.LEFT, padx=2)

        def speichern(_e=None) -> None:
            try:
                nw = int(v_w.get().strip())
                nh = int(v_h.get().strip())
                if not (200 <= nw <= 900 and 200 <= nh <= 900):
                    raise ValueError()
            except ValueError:
                messagebox.showwarning("Ungültige Größe", "Bitte Werte zwischen 200 und 900 Pixel eingeben.", parent=dlg)
                return
            self._speichere_vorschau_groesse(nw, nh)
            dlg.destroy()
            self.var_status.set(f"Vorschaugröße gesetzt auf {self._hover_max_w}x{self._hover_max_h} px.")

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="Speichern", command=speichern).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        ent_w.focus_set()
        dlg.bind("<Return>", speichern)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def _lade_vorschau_photo(self, bild_pfad: Path, max_w: int = 380, max_h: int = 460) -> Any | None:
        r"""Lädt ein Bild mit Pillow (PIL) als skaliertes tk.PhotoImage."""
        if not bild_pfad.exists() or not bild_pfad.is_file():
            return None
        try:
            from PIL import Image, ImageTk  # type: ignore[import-not-found]

            with Image.open(bild_pfad) as im:
                im_copy = im.copy()
                im_copy.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
                return ImageTk.PhotoImage(im_copy)
        except Exception:
            return None

    def _datei_hover_anzeigen(self, row_iid: str, x_root: int, y_root: int) -> None:
        self._hover_job = None
        if row_iid != getattr(self, "_hover_row_iid", "") or not hasattr(self, "tree_files"):
            return
        if not self.tree_files.winfo_exists():
            return
        try:
            idx = int(row_iid)
        except ValueError:
            return
        if not (0 <= idx < len(self.aktuelle_dateien)):
            return

        eintrag = self.aktuelle_dateien[idx]
        if eintrag.ist_ordner or eintrag.name == "..":
            return

        max_w = int(getattr(self, "_hover_max_w", 380))
        max_h = int(getattr(self, "_hover_max_h", 460))
        wrap_w = max(240, max_w - 24)

        ext = eintrag.pfad.suffix.lower()
        bild_quelle: Path | None = None
        text_vorschau = ""
        hinweis_zusatz = ""

        if ext == ".pdf":
            bild_quelle = self._pdf_erste_seite_als_png(eintrag.pfad)
            if bild_quelle is None:
                hinweis_zusatz = " (pypdfium2 + Pillow nicht verfügbar)"
        elif ext in (".png", ".gif", ".jpg", ".jpeg", ".bmp", ".webp"):
            bild_quelle = eintrag.pfad
        elif ext in (".rtf", ".docx", ".txt"):
            try:
                text_vorschau = self._text_vorschau_fuer_datei(eintrag.pfad, max_zeichen=800)
            except Exception:
                text_vorschau = ""

        photo = self._lade_vorschau_photo(bild_quelle, max_w=max_w, max_h=max_h) if bild_quelle is not None else None

        win = tk.Toplevel(self.root)
        win.wm_overrideredirect(True)
        win.configure(background="#ffffff", bd=1, relief=tk.SOLID)

        frm = ttk.Frame(win, padding=8)
        frm.pack(fill=tk.BOTH, expand=True)

        if photo is not None:
            self._hover_photo_ref = photo
            lbl_img = tk.Label(frm, image=photo, background="#ffffff")
            lbl_img.pack(pady=(0, 6))

        info_txt = (
            f"{eintrag.name}{hinweis_zusatz}\n"
            f"Datum: {self._formatiere_datum_dd_mm_yy(eintrag)} | {eintrag.groesse_kb} KB"
            + (f"\n{eintrag.beschreibung}" if eintrag.beschreibung else "")
        )
        ttk.Label(frm, text=info_txt, wraplength=wrap_w, justify=tk.LEFT).pack(anchor="w")

        if text_vorschau:
            ttk.Separator(frm, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(6, 6))
            tk.Label(
                frm,
                text=text_vorschau,
                wraplength=wrap_w,
                justify=tk.LEFT,
                anchor="nw",
                background="#f8fafc",
                foreground="#0f172a",
                font=("Consolas", max(8, self.cfg.schriftgroesse - 1)),
                padx=6,
                pady=4,
            ).pack(anchor="w", fill=tk.BOTH, expand=True)

        win.update_idletasks()
        w = max(200, int(win.winfo_reqwidth()))
        h = max(60, int(win.winfo_reqheight()))
        sw = int(self.root.winfo_screenwidth())
        sh = int(self.root.winfo_screenheight())
        px = min(max(0, x_root), max(0, sw - w - 8))
        py = min(max(0, y_root), max(0, sh - h - 8))
        win.geometry(f"+{px}+{py}")
        win.lift()
        self._hover_win = win

    def _on_datei_rechtsklick(self, event: tk.Event) -> None:
        self._datei_hover_schliessen()
        row_iid = self.tree_files.identify_row(event.y)
        if not row_iid:
            return
        self.tree_files.selection_set(row_iid)
        self.tree_files.focus(row_iid)
        self._on_datei_auswahl()
        eintrag = self._ausgewaehlte_datei()
        if eintrag is None or eintrag.name == "..":
            return

        akte_aktiv = bool(
            self.aktuelle_akte is not None
            and not self.aktuelle_akte.ist_abgelegt
            and not eintrag.ist_ablage
            and not eintrag.ist_ordner
        )

        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Öffnen", command=self._on_datei_doppelklick)
        menu.add_command(
            label="Beschreibung ändern…",
            state="normal" if (self.aktuelle_akte and not self.aktuelle_akte.ist_abgelegt and not eintrag.ist_ablage) else "disabled",
            command=self.dialog_beschreibung_aendern,
        )
        menu.add_command(label="Datei umbenennen…", state="normal" if akte_aktiv else "disabled", command=self.dialog_datei_umbenennen)
        menu.add_command(label="Kopie öffnen", state="normal" if akte_aktiv else "disabled", command=lambda d=eintrag: self._kontext_kopie_oeffnen(d))
        menu.add_command(label="Datum ändern…", state="normal" if not eintrag.ist_ablage else "disabled", command=lambda d=eintrag: self._kontext_datum_aendern(d))
        menu.add_separator()
        if self.aktueller_knoten in ("Cloud", "Bea"):
            menu.add_command(label="In Akte kopieren", state="normal" if akte_aktiv else "disabled", command=lambda d=eintrag: self._kontext_in_akte(d, verschieben=False))
            menu.add_command(label="In Akte verschieben", state="normal" if akte_aktiv else "disabled", command=lambda d=eintrag: self._kontext_in_akte(d, verschieben=True))
        else:
            menu.add_command(label="In die Cloud kopieren", state="normal" if akte_aktiv else "disabled", command=lambda d=eintrag: self._kontext_cloud(d, verschieben=False))
            menu.add_command(label="In die Cloud verschieben", state="normal" if akte_aktiv else "disabled", command=lambda d=eintrag: self._kontext_cloud(d, verschieben=True))
        menu.add_command(label="PDF erstellen", state="normal" if akte_aktiv else "disabled", command=lambda d=eintrag: self._kontext_pdf_erstellen(d))
        menu.add_command(label="Mit SecSigner signieren", state="normal" if (akte_aktiv and eintrag.endung == "pdf") else "disabled", command=lambda d=eintrag: self._kontext_secsigner(d))
        menu.add_command(label="Mit Thunderbird versenden", state="normal" if not eintrag.ist_ordner else "disabled", command=lambda d=eintrag: self._kontext_thunderbird(d))
        menu.add_command(label="7Zip Kopie erstellen", state="normal" if akte_aktiv else "disabled", command=lambda d=eintrag: self._kontext_7zip(d))
        menu.add_separator()
        menu.add_command(label="In den Papierkorb", state="normal" if (self.aktuelle_akte and not self.aktuelle_akte.ist_abgelegt and not eintrag.ist_ablage) else "disabled", command=lambda d=eintrag: self._kontext_papierkorb(d))
        menu.add_command(label="Endgültig löschen", state="normal" if (self.aktuelle_akte and not self.aktuelle_akte.ist_abgelegt and not eintrag.ist_ablage) else "disabled", command=lambda d=eintrag: self._kontext_endgueltig_loeschen(d))
        menu.add_separator()
        menu.add_command(label="Abbruch", command=menu.unpost)

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _ordner_im_explorer_oeffnen(self, bereich: str, unterordner: str) -> None:
        sub = "Akte" if bereich == "Dokumente" else bereich
        ziel = (self.cfg.effektives_netz_verzeichnis / "Akten" / sub / unterordner).resolve()
        try:
            ziel.mkdir(parents=True, exist_ok=True)
            if platform.system() == "Windows":
                subprocess.Popen(["explorer.exe", str(ziel)])
            else:
                messagebox.showinfo("Verzeichnis", str(ziel), parent=self.root)
            self.var_status.set(f"Explorer geöffnet: {ziel}")
        except Exception as exc:
            messagebox.showerror("Fehler beim Öffnen des Explorers", f"Das Verzeichnis konnte nicht im Explorer geöffnet werden:\n{ziel}\n\nFehler: {exc}", parent=self.root)

    def dialog_beschreibung_aendern(self) -> None:
        if self.aktuelle_akte is None:
            return
        eintrag = self._ausgewaehlte_datei()
        if eintrag is None or eintrag.ist_ablage or eintrag.name == "..":
            return
        neu = self._frage_text("Beschreibung ändern", f"Beschreibung für '{eintrag.name}' eingeben oder ändern:", initial=eintrag.beschreibung, width=540, height=170)
        if neu is None:
            return
        ziel_siu = self.service.dateibeschreibung_speichern(
            bereich=self.aktueller_knoten,
            unterordner=self.aktueller_unterordner,
            dateiname=eintrag.name,
            beschreibung=neu,
        )
        self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)
        self.var_status.set(f"Beschreibung gespeichert in: {ziel_siu}")

    def dialog_datei_umbenennen(self) -> None:
        if self.aktuelle_akte is None or self.aktuelle_akte.ist_abgelegt:
            return
        eintrag = self._ausgewaehlte_datei()
        if eintrag is None or eintrag.ist_ordner or eintrag.ist_ablage or eintrag.name == "..":
            return
        if (
            hasattr(self, "_ist_akten_notiz_eintrag")
            and self._ist_akten_notiz_eintrag(eintrag)
            and hasattr(self, "umbenenne_ausgewaehlte_akten_notiz")
        ):
            self.umbenenne_ausgewaehlte_akten_notiz()
            return
        alt_stem = Path(eintrag.name).stem
        endung = Path(eintrag.name).suffix
        if "_" in alt_stem:
            teil1_init, teil2_init = alt_stem.rsplit("_", 1)
        else:
            teil1_init, teil2_init = alt_stem, ""

        dlg = tk.Toplevel(self.root)
        dlg.title("Datei umbenennen")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        if hasattr(self, "_positioniere_im_hauptfenster"):
            self._positioniere_im_hauptfenster(dlg, 560, 210)

        result: dict[str, tuple[str, str] | None] = {"val": None}
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(frm, text=f"Datei: {eintrag.name}", wraplength=520, justify=tk.LEFT).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8)
        )

        v_teil1 = tk.StringVar(value=teil1_init)
        v_teil2 = tk.StringVar(value=teil2_init)

        ttk.Label(frm, text="Name (vor _):").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_t1 = ttk.Entry(frm, textvariable=v_teil1)
        ent_t1.grid(row=1, column=1, sticky="ew", pady=4)

        ttk.Label(frm, text="Zusatz (zwischen _ und .):").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=4)
        ent_t2 = ttk.Entry(frm, textvariable=v_teil2)
        ent_t2.grid(row=2, column=1, sticky="ew", pady=4)

        def on_ok(_e=None):
            result["val"] = (v_teil1.get().strip(), v_teil2.get().strip())
            dlg.destroy()

        def on_cancel(_e=None):
            result["val"] = None
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(btns, text="OK", command=on_ok).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=on_cancel).pack(side=tk.RIGHT)

        ent_t1.focus_set()
        ent_t1.select_range(0, tk.END)
        ent_t1.bind("<Return>", on_ok)
        ent_t2.bind("<Return>", on_ok)
        dlg.bind("<Escape>", on_cancel)
        dlg.protocol("WM_DELETE_WINDOW", on_cancel)
        self.root.wait_window(dlg)

        if result["val"] is None:
            return
        teil1_clean, teil2_clean = result["val"]
        if not teil1_clean:
            messagebox.showwarning("Ungültiger Name", "Bitte einen gültigen Dateinamen eingeben.", parent=self.root)
            return
        if teil2_clean:
            ziel_name = f"{teil1_clean}_{teil2_clean}{endung}"
        else:
            ziel_name = f"{teil1_clean}{endung}"
        try:
            neue_datei = self.service.datei_umbenennen(
                bereich=self.aktueller_knoten,
                unterordner=self.aktueller_unterordner,
                alter_dateiname=eintrag.name,
                neuer_dateiname=ziel_name,
            )
            self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)
            for idx, d in enumerate(self.aktuelle_dateien):
                if not d.ist_ordner and d.name.lower() == neue_datei.name.lower():
                    self.tree_files.selection_set(str(idx))
                    self.tree_files.focus(str(idx))
                    self.tree_files.see(str(idx))
                    self._on_datei_auswahl()
                    break
            self.var_status.set(f"Datei umbenannt in: {neue_datei.name}")
        except Exception as exc:
            messagebox.showerror("Umbenennen fehlgeschlagen", str(exc), parent=self.root)

    def _kontext_kopie_oeffnen(self, eintrag: DateiEintrag) -> None:
        if self.aktuelle_akte is None:
            return
        try:
            kopie = self.service.kopie_erstellen(self.aktuelle_akte, eintrag)
            self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)
            if platform.system() == "Windows":
                os.startfile(str(kopie))  # type: ignore[attr-defined]
            self.var_status.set(f"Kopie '{kopie.name}' erstellt und geöffnet.")
        except Exception as exc:
            messagebox.showerror("Kopie fehlgeschlagen", str(exc), parent=self.root)

    def _kontext_datum_aendern(self, eintrag: DateiEintrag) -> None:
        eingabe = self._frage_text("Datum ändern", f"Neues Datum für '{eintrag.name}' (dd.mm.yyyy, dd.mm.yy, ddmmyy oder ddmmyyyy):", initial=datetime.now().strftime("%d.%m.%Y"))
        if not eingabe:
            return
        dt = self._parse_datum_flexibel_eingabe(eingabe)
        if dt is None:
            messagebox.showwarning("Ungültiges Datum", "Bitte Datum im Format dd.mm.yyyy, dd.mm.yy, ddmmyy oder ddmmyyyy eingeben.", parent=self.root)
            return
        try:
            self.service.dateidatum_aendern(eintrag, dt)
            self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)
            self.var_status.set(f"Datum von '{eintrag.name}' geändert.")
        except Exception as exc:
            messagebox.showerror("Fehler", str(exc), parent=self.root)

    def _kontext_cloud(self, eintrag: DateiEintrag, verschieben: bool) -> None:
        if self.aktuelle_akte is None:
            return
        try:
            ziel = self.service.in_cloud_kopieren(self.aktuelle_akte, eintrag, verschieben=verschieben)
            self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)
            self.var_status.set(f"'{ziel.name}' in Cloud {'verschoben' if verschieben else 'kopiert'}.")
        except Exception as exc:
            messagebox.showwarning("Cloud-Aktion", str(exc), parent=self.root)

    def _kontext_in_akte(self, eintrag: DateiEintrag, verschieben: bool) -> None:
        if self.aktuelle_akte is None:
            return
        try:
            ziel = self.service.in_akte_kopieren(self.aktuelle_akte, eintrag, verschieben=verschieben)
            self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)
            self.var_status.set(f"'{ziel.name}' in Akte {'verschoben' if verschieben else 'kopiert'}.")
        except Exception as exc:
            messagebox.showwarning("Akte-Aktion", str(exc), parent=self.root)

    def _kontext_pdf_erstellen(self, eintrag: DateiEintrag) -> None:
        if eintrag.endung == "pdf":
            messagebox.showinfo("Bereits PDF", f"'{eintrag.name}' ist bereits eine PDF-Datei.", parent=self.root)
            return
        pdf_exe = Path(self.cfg.pdf_tool_pfad) if self.cfg.pdf_tool_pfad else Path(r"C:\Program Files (x86)\7-PDF\7-PDF Maker\7p.exe")
        if not pdf_exe.exists():
            messagebox.showwarning("PDF-Werkzeug nicht gefunden", "Bitte konfigurieren Sie den Pfad zur PDF-Erstellung in lokal.siu ([PDF7] Pfad).", parent=self.root)
            return
        if platform.system() == "Windows":
            subprocess.run([str(pdf_exe), str(eintrag.pfad)], check=False)
            self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)

    def _kontext_secsigner(self, eintrag: DateiEintrag) -> None:
        sign_exe = Path(r"C:\Program Files\SecCommerce SecSigner\SecSigner64.exe")
        if not sign_exe.exists():
            messagebox.showwarning("SecSigner nicht gefunden", f"'{sign_exe}' wurde nicht gefunden.", parent=self.root)
            return
        if platform.system() == "Windows":
            subprocess.Popen([str(sign_exe), f"{eintrag.pfad}~!!!embedinpdf!!!"])

    def _kontext_thunderbird(self, eintrag: DateiEintrag) -> None:
        tb_exe = Path(r"C:\Program Files\Mozilla Thunderbird\thunderbird.exe")
        if not tb_exe.exists():
            messagebox.showwarning("Thunderbird nicht gefunden", "Thunderbird wurde nicht gefunden.", parent=self.root)
            return
        subprocess.Popen([str(tb_exe), "-compose", f"subject='{urllib.parse.quote(f'Datei senden: {eintrag.name}')}',attachment='{urllib.parse.quote(str(eintrag.pfad))}'"])

    def _kontext_7zip(self, eintrag: DateiEintrag) -> None:
        zip_exe = Path(self.cfg.seven_zip_pfad) if self.cfg.seven_zip_pfad else Path(r"C:\Program Files\7-Zip\7zG.exe")
        if not zip_exe.exists():
            messagebox.showwarning("7-Zip nicht gefunden", "Bitte konfigurieren Sie 7zG.exe in lokal.siu ([7zip] 7ZipG).", parent=self.root)
            return
        subprocess.run([str(zip_exe), "a", str(eintrag.pfad.with_suffix(".7z")), str(eintrag.pfad)], check=False)
        self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)

    def _kontext_papierkorb(self, eintrag: DateiEintrag) -> None:
        if self.aktuelle_akte is None:
            return
        try:
            ziel = self.service.in_papierkorb_verschieben(self.aktuelle_akte, eintrag)
            self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)
            self.var_status.set(f"'{eintrag.name}' in Papierkorb ({ziel.parent}) verschoben.")
        except Exception as exc:
            messagebox.showerror("Fehler", str(exc), parent=self.root)

    def _kontext_endgueltig_loeschen(self, eintrag: DateiEintrag) -> None:
        if self.aktuelle_akte is None:
            return
        if not messagebox.askyesno("Endgültig löschen", f"Soll '{eintrag.name}' wirklich endgültig gelöscht werden?", parent=self.root):
            return
        try:
            self.service.endgueltig_loeschen(self.aktuelle_akte, eintrag)
            self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)
            self.var_status.set(f"'{eintrag.name}' endgültig gelöscht.")
        except Exception as exc:
            messagebox.showerror("Fehler", str(exc), parent=self.root)

    def dialog_papierkorb_wiederherstellen(self) -> None:
        if self.aktuelle_akte is None:
            return
        from akte_config import split_aktenzeichen
        jahr, nr = split_aktenzeichen(self.aktuelle_akte.az)
        if not jahr or not nr:
            return
        praefix_doppel = f"{jahr}_{nr}__"
        praefix_einfach = f"{jahr}_{nr}_"
        kandidaten_dirs: list[Path] = []
        for cand in (
            self.cfg.effektives_netz_verzeichnis / "Papierkorb",
            self.cfg.effektives_netz_verzeichnis.parent / "Papierkorb",
            Path(r"G:\sokoiur\Papierkorb"),
        ):
            try:
                res_c = cand.resolve()
            except Exception:
                res_c = cand
            if res_c not in kandidaten_dirs and cand.exists() and cand.is_dir():
                kandidaten_dirs.append(res_c)

        pk_dir = kandidaten_dirs[0] if kandidaten_dirs else (self.cfg.effektives_netz_verzeichnis / "Papierkorb")
        if not kandidaten_dirs:
            messagebox.showinfo("Papierkorb leer", "Für diese Akte liegen keine Dateien im Papierkorb.", parent=self.root)
            return

        nr_norm = nr.lstrip("0") or "0"
        praefixe_low = [
            f"{jahr}_{nr}__".lower(),
            f"{jahr}_{nr}_".lower(),
            f"{jahr}_{nr_norm}__".lower(),
            f"{jahr}_{nr_norm}_".lower(),
            f"{jahr}__{nr}__".lower(),
            f"{jahr}__{nr_norm}__".lower(),
        ]

        def _match_prefix(name: str) -> str:
            low = name.lower()
            for pref in praefixe_low:
                if pref.endswith("__"):
                    if low.startswith(pref):
                        return pref
                else:
                    if low.startswith(pref):
                        rest = name[len(pref):]
                        if rest and not rest.startswith("_"):
                            return pref
            return ""

        treffer_map: dict[str, tuple[Path, str]] = {}
        for d_dir in kandidaten_dirs:
            for p in d_dir.iterdir():
                if not p.is_file():
                    continue
                matched = _match_prefix(p.name)
                if matched:
                    treffer_map[str(p.resolve())] = (p, matched)

        treffer = sorted(
            [item[0] for item in treffer_map.values()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        prefix_by_resolved = {k: v[1] for k, v in treffer_map.items()}
        if not treffer:
            messagebox.showinfo(
                "Papierkorb leer",
                f"Für die Akte {self.aktuelle_akte.az} liegen keine Dateien im Papierkorb.\n(Geprüft: {pk_dir})",
                parent=self.root,
            )
            return
        dlg = tk.Toplevel(self.root)
        dlg.title(f"Papierkorb – Akte {self.aktuelle_akte.az}")
        dlg.transient(self.root)
        dlg.grab_set()
        if hasattr(self, "_positioniere_im_hauptfenster"):
            self._positioniere_im_hauptfenster(dlg, 680, 360)
        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(0, weight=1)
        cols = ("original", "datum", "kb", "datei")
        tree = ttk.Treeview(frm, columns=cols, show="headings", selectmode="extended")
        tree.heading("original", text="Originalname")
        tree.heading("datum", text="Gelöscht am")
        tree.heading("kb", text="KB")
        tree.heading("datei", text="Papierkorb-Datei")
        tree.column("original", width=260, anchor="w")
        tree.column("datum", width=120, anchor="w")
        tree.column("kb", width=70, anchor="e")
        tree.column("datei", width=200, anchor="w")
        pfad_map: dict[str, Path] = {}
        for p in treffer:
            eff_prefix = prefix_by_resolved.get(str(p.resolve()), praefix_einfach)
            orig_name = p.name[len(eff_prefix):]
            st = p.stat()
            dt_str = datetime.fromtimestamp(st.st_mtime).strftime("%d.%m.%Y %H:%M")
            kb_val = max(1, int(round(st.st_size / 1024.0)))
            iid = str(p)
            pfad_map[iid] = p
            tree.insert("", tk.END, iid=iid, values=(orig_name, dt_str, kb_val, p.name))
        sb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        if treffer:
            tree.selection_set(str(treffer[0]))
        def _wiederherstellen(_e=None) -> None:
            sel = list(tree.selection())
            if not sel:
                return
            ziel_dir = self.cfg.effektives_netz_verzeichnis / "Akten" / "Akte" / jahr / nr
            ziel_dir.mkdir(parents=True, exist_ok=True)
            wiederhergestellt: list[str] = []
            fehler: list[str] = []
            import shutil
            for iid_s in sel:
                src_p = pfad_map.get(iid_s)
                if src_p is None or not src_p.exists():
                    continue
                eff_prefix = prefix_by_resolved.get(str(src_p.resolve()), praefix_einfach)
                orig_name = src_p.name[len(eff_prefix):]
                ziel_p = ziel_dir / orig_name
                if ziel_p.exists():
                    if not messagebox.askyesno(
                        "Datei existiert bereits",
                        f"'{orig_name}' existiert bereits im Aktenverzeichnis.\nSoll die Datei überschrieben werden?",
                        parent=dlg,
                    ):
                        continue
                try:
                    shutil.move(str(src_p), str(ziel_p))
                    wiederhergestellt.append(orig_name)
                except Exception as exc:
                    fehler.append(f"{orig_name}: {exc}")
            if wiederhergestellt:
                self._zeige_dateiliste("Dokumente", f"{jahr}\\{nr}")
                if len(wiederhergestellt) == 1:
                    self.var_status.set(f"'{wiederhergestellt[0]}' aus Papierkorb wiederhergestellt.")
                else:
                    self.var_status.set(f"{len(wiederhergestellt)} Dateien aus Papierkorb wiederhergestellt.")
            if fehler:
                messagebox.showerror("Wiederherstellen fehlgeschlagen", "\n".join(fehler), parent=dlg)
            if not fehler:
                dlg.destroy()

        def _endgueltig_loeschen_pk(_e=None) -> None:
            sel = list(tree.selection())
            if not sel:
                return
            kandidaten: list[tuple[str, Path]] = []
            for iid_s in sel:
                src_p = pfad_map.get(iid_s)
                if src_p is not None and src_p.exists():
                    eff_prefix = prefix_by_resolved.get(str(src_p.resolve()), praefix_einfach)
                    orig_name = src_p.name[len(eff_prefix):]
                    kandidaten.append((orig_name, src_p))
            if not kandidaten:
                return
            if len(kandidaten) == 1:
                frage = f"Soll '{kandidaten[0][0]}' endgültig aus dem Papierkorb gelöscht werden?"
            else:
                frage = f"Sollen {len(kandidaten)} ausgewählte Dateien endgültig aus dem Papierkorb gelöscht werden?"
            if not messagebox.askyesno("Endgültig löschen", frage, parent=dlg):
                return
            geloescht = 0
            fehler: list[str] = []
            for orig_name, src_p in kandidaten:
                try:
                    src_p.unlink()
                    geloescht += 1
                except Exception as exc:
                    fehler.append(f"{orig_name}: {exc}")
            if geloescht > 0:
                self._zeige_dateiliste("Dokumente", f"{jahr}\\{nr}")
                self.var_status.set(
                    f"'{kandidaten[0][0]}' endgültig gelöscht."
                    if geloescht == 1
                    else f"{geloescht} Dateien endgültig gelöscht."
                )
            if fehler:
                messagebox.showerror("Löschen fehlgeschlagen", "\n".join(fehler), parent=dlg)
            if not fehler:
                dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(btns, text="Wiederherstellen", command=_wiederherstellen).pack(side=tk.LEFT)
        ttk.Button(btns, text="Endgültig löschen", command=_endgueltig_loeschen_pk).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(btns, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)
        tree.bind("<Double-Button-1>", _wiederherstellen)
        tree.bind("<Return>", lambda e: (_wiederherstellen(e), "break")[1])
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def dialog_dokument_direkt(self) -> None:
        nr = self._frage_text("Dokument direkt öffnen", "Bitte Nummer des Dokuments eingeben:")
        if not nr:
            return
        basis = self.cfg.effektives_netz_verzeichnis / "Akten" / "Akte"
        treffer = list(basis.rglob(f"*-{nr.strip()}.rtf")) + list(basis.rglob(f"*_{nr.strip()}.rtf"))
        if treffer and platform.system() == "Windows":
            os.startfile(str(treffer[0]))  # type: ignore[attr-defined]
        else:
            messagebox.showinfo("Nicht gefunden", f"Kein Dokument mit Nummer '{nr}' gefunden.", parent=self.root)
