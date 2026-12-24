# -*- coding: utf-8 -*-
r"""
Fenstergeometrie-, INI-Persistenz-, Historien- und Session-Mixin für SokoIur Akte.
"""
# Datei: si/Akte/akte_fenster_persistenz.py
from __future__ import annotations

import os
import platform
import re
import subprocess
import tkinter as tk

from si_core import get_ini_ci, read_ini_safe, write_ini_cp1252


class AkteFensterPersistenzMixin:
    """Mixin für Fenstergeometrie, Aktess-/sizentrale-INI, Aktenhistorie und Session-Schließen."""

    def _lade_und_sichere_aktess_sektion(self) -> None:
        cp = read_ini_safe(self.siu.lokal_siu_path)
        for key, attr, min_v in (
            ("X", "fenster_x", -16000),
            ("Y", "fenster_y", -16000),
            ("Breite", "fenster_b", 640),
            ("Höhe", "fenster_h", 400),
        ):
            raw = ""
            for sec in (self.SEKTION_LOKAL, "AktesFenster", "AkteFenster"):
                raw = get_ini_ci(cp, sec, key, "").strip()
                if raw != "":
                    break
            if raw != "":
                try:
                    val = int(round(float(raw.replace(",", "."))))
                    if val >= min_v:
                        setattr(self.cfg, attr, val)
                except ValueError:
                    pass

        max_raw = (
            get_ini_ci(cp, self.SEKTION_LOKAL, "Maximiert", "")
            or get_ini_ci(cp, "AktesFenster", "Maximiert", "")
            or get_ini_ci(cp, "AkteFenster", "Maximiert", "")
        ).strip()
        if max_raw in ("0", "1"):
            self.cfg.fenster_maximiert = (max_raw == "1")

        geaendert = False
        if not cp.has_section(self.SEKTION_LOKAL):
            cp.add_section(self.SEKTION_LOKAL)
            geaendert = True

        defaults: dict[str, str] = {
            "Breite": str(self.cfg.fenster_b),
            "Höhe": str(self.cfg.fenster_h),
            "Schriftgroesse": str(self.cfg.schriftgroesse),
            "Version": self.version,
        }
        if self.cfg.fenster_x is not None:
            defaults["X"] = str(self.cfg.fenster_x)
        if self.cfg.fenster_y is not None:
            defaults["Y"] = str(self.cfg.fenster_y)

        vorhanden = {k.lower() for k in cp.options(self.SEKTION_LOKAL)}
        for k, v in defaults.items():
            if k.lower() not in vorhanden:
                cp.set(self.SEKTION_LOKAL, k, v)
                geaendert = True
        if geaendert:
            try:
                write_ini_cp1252(self.siu.lokal_siu_path, cp)
            except Exception:
                pass

    @staticmethod
    def _parse_tk_geometry(geom_str: str) -> tuple[int, int, int, int] | None:
        m = re.match(r"^(\d+)x(\d+)([+-]\d+)([+-]\d+)$", (geom_str or "").strip())
        if not m:
            return None
        return int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))

    def _on_root_configure(self, event=None) -> None:
        if not self._fenster_init_fertig:
            return
        if event is not None and event.widget is not self.root:
            return
        try:
            if not self.root.winfo_exists():
                return
            st = str(self.root.state() or "").lower()
            if st != "normal":
                return
            parsed = self._parse_tk_geometry(self.root.geometry())
            if parsed is None:
                return
            b, h, x, y = parsed
            if b >= 640 and h >= 400 and x > -16000 and y > -16000:
                self._letzte_normale_geometrie = (b, h, x, y)
        except Exception:
            pass

    def _wende_gespeicherte_fenstergeometrie_an(self) -> None:
        b = max(640, int(self.cfg.fenster_b))
        h = max(400, int(self.cfg.fenster_h))
        x = self.cfg.fenster_x
        y = self.cfg.fenster_y

        if x is not None and y is not None and x > -16000 and y > -16000:
            self.root.geometry(f"{b}x{h}{x:+d}{y:+d}")
            self._letzte_normale_geometrie = (b, h, x, y)
        else:
            self.root.geometry(f"{b}x{h}")

        if bool(getattr(self.cfg, "fenster_maximiert", False)) and platform.system() == "Windows":
            try:
                self.root.state("zoomed")
            except tk.TclError:
                pass

        self._fenster_init_fertig = True

    def _sichere_sizentrale_sektion(self) -> None:
        cp = read_ini_safe(self.siu.lokal_siu_path)
        geaendert = False
        if not cp.has_section("sizentrale"):
            cp.add_section("sizentrale")
            geaendert = True
        defaults: dict[str, str] = {
            "ZentraleExe": f'"{self.cfg.pfad_prog / "aktes.exe"}" -sizentrale',
            "AutoWaehl": "1",
        }
        vorhanden = {k.lower() for k in cp.options("sizentrale")}
        for k, v in defaults.items():
            if k.lower() not in vorhanden:
                cp.set("sizentrale", k, v)
                geaendert = True
        if geaendert:
            try:
                write_ini_cp1252(self.siu.lokal_siu_path, cp)
            except Exception:
                pass

    def _speichere_fensterdaten_in_lokal_siu(self) -> None:
        if not self.root.winfo_exists():
            return
        self.root.update_idletasks()
        st = str(self.root.state() or "").lower()
        ist_maximiert = (st == "zoomed")

        geom_tuple: tuple[int, int, int, int] | None = None
        if st == "normal":
            geom_tuple = self._parse_tk_geometry(self.root.geometry())
            if geom_tuple is not None:
                b_cur, h_cur, x_cur, y_cur = geom_tuple
                if b_cur >= 640 and h_cur >= 400 and x_cur > -16000 and y_cur > -16000:
                    self._letzte_normale_geometrie = geom_tuple
                else:
                    geom_tuple = self._letzte_normale_geometrie
        else:
            geom_tuple = self._letzte_normale_geometrie

        cp = read_ini_safe(self.siu.lokal_siu_path)

        if not cp.has_section(self.SEKTION_LOKAL):
            cp.add_section(self.SEKTION_LOKAL)
        if geom_tuple is not None:
            b_val, h_val, x_val, y_val = geom_tuple
            cp.set(self.SEKTION_LOKAL, "X", str(int(x_val)))
            cp.set(self.SEKTION_LOKAL, "Y", str(int(y_val)))
            cp.set(self.SEKTION_LOKAL, "Breite", str(int(b_val)))
            cp.set(self.SEKTION_LOKAL, "Höhe", str(int(h_val)))
            cp.set(self.SEKTION_LOKAL, "FensterGeometrie", f"{int(b_val)}x{int(h_val)}{int(x_val):+d}{int(y_val):+d}")
        elif ist_maximiert:
            cp.set(self.SEKTION_LOKAL, "FensterGeometrie", "zoomed")
        cp.set(self.SEKTION_LOKAL, "Maximiert", "1" if ist_maximiert else "0")

        for legacy_sec in ("AkteFenster", "AktesFenster"):
            if cp.has_section(legacy_sec):
                for legacy_key in ("X", "Y", "Breite", "Höhe", "Hoehe", "Maximiert", "FensterGeometrie"):
                    cp.remove_option(legacy_sec, legacy_key)
                if not cp.options(legacy_sec):
                    cp.remove_section(legacy_sec)

        cp.set(self.SEKTION_LOKAL, "Version", self.version)

        if not cp.has_section("Versionen"):
            cp.add_section("Versionen")
        cp.set("Versionen", "aktes.exe", self.version)

        write_ini_cp1252(self.siu.lokal_siu_path, cp)

    def _arbeitsplatz_key_fuer_historie(self) -> str:
        raw = (os.environ.get("COMPUTERNAME") or platform.node() or "Standard").strip()
        return re.sub(r"[^A-Za-z0-9_.-]+", "_", raw) or "Standard"

    def _speichere_letzte_akte_rubrum_arbeitsplatz(self, az: str, rubrum: str, limit: int = 20) -> None:
        az_clean = (az or "").strip()
        if not az_clean:
            return
        rub_clean = (rubrum or "").strip().replace("\n", " ").replace("\r", " ")
        sektion = f"LetzteAkten_{self._arbeitsplatz_key_fuer_historie()}"
        cp = read_ini_safe(self.siu.lokal_siu_path)
        eintraege: list[tuple[str, str]] = [(az_clean, rub_clean)]
        for i in range(1, limit + 1):
            alt_az = get_ini_ci(cp, sektion, f"AZ{i}", "").strip()
            alt_rub = get_ini_ci(cp, sektion, f"Rubrum{i}", "").strip()
            if alt_az and alt_az.lower() != az_clean.lower():
                eintraege.append((alt_az, alt_rub))
            if len(eintraege) >= limit:
                break
        if cp.has_section(sektion):
            cp.remove_section(sektion)
        cp.add_section(sektion)
        for idx, (a_val, r_val) in enumerate(eintraege[:limit], start=1):
            cp.set(sektion, f"AZ{idx}", a_val)
            cp.set(sektion, f"Rubrum{idx}", r_val)
        write_ini_cp1252(self.siu.lokal_siu_path, cp)

    def _lade_letzte_akten_mit_rubrum(self, limit: int = 20) -> list[tuple[str, str]]:
        sektion = f"LetzteAkten_{self._arbeitsplatz_key_fuer_historie()}"
        cp = read_ini_safe(self.siu.lokal_siu_path)
        ergebnis: list[tuple[str, str]] = []
        gesehen: set[str] = set()
        for i in range(1, limit + 1):
            az_val = get_ini_ci(cp, sektion, f"AZ{i}", "").strip()
            rub_val = get_ini_ci(cp, sektion, f"Rubrum{i}", "").strip()
            if az_val and az_val.lower() not in gesehen:
                gesehen.add(az_val.lower())
                ergebnis.append((az_val, rub_val))
        for az_fb in (self.cfg.letzte_akten or []):
            az_clean = (az_fb or "").strip()
            if az_clean and az_clean.lower() not in gesehen:
                gesehen.add(az_clean.lower())
                ergebnis.append((az_clean, ""))
            if len(ergebnis) >= limit:
                break
        return ergebnis[:limit]

    def _alle_fenster_speichern_und_schliessen(self) -> None:
        """Speichert alle offenen Aktes-Fenster still und schliesst alle SokoIur-Fenster."""
        import subprocess
        try:
            from si_fenster import FensterUebersichtApp
            tmp_win = tk.Toplevel(self.root)
            tmp_win.withdraw()
            try:
                helper = FensterUebersichtApp(tmp_win, siu=self.siu, eigene_root=False)
                if hasattr(helper, "speichere_aktuelle_fensterliste_still"):
                    helper.speichere_aktuelle_fensterliste_still("Alle Fenster speichern & schliessen")
            finally:
                try:
                    tmp_win.destroy()
                except Exception:
                    pass
        except Exception:
            if self.aktuelle_akte is not None:
                try:
                    self.service.fenster_session_speichern([self.aktuelle_akte.az], notiz="Auto-Speichern")
                except Exception:
                    pass

        if platform.system() == "Windows":
            eigene_pid = os.getpid()
            for exe_name in ("Fristen.exe", "AEPortal.exe", "sizentrale.exe", "aktenbh.exe", "fibu.exe", "FibuEA.exe", "aktes.exe"):
                try:
                    cmd = ["taskkill", "/F", "/IM", exe_name]
                    if exe_name.lower() == "aktes.exe":
                        cmd = ["taskkill", "/F", "/FI", f"PID ne {eigene_pid}", "/IM", "aktes.exe"]
                    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                except Exception:
                    pass

        self._beenden()
