# -*- coding: utf-8 -*-
r"""
Erweiterung für AkteDateienUiMixin: Aktenbasierte Markdown-Notizen
in der Dokumentenansicht, Notiz-Eingang (_Eingang -> Akte / _verworfen / Löschen),
Notizen-Übersicht/Editor für aktenlose Notizen sowie Volltextsuche über alle Notizen
(PostgreSQL GIN-Volltextindex mit Wildcard-/Präfixsuche),
Erstellen neuer Notizen ohne Akte mit Auswahl aus Nicht-Akten-Kategorien,
Vorlagen mit Platzhaltern, "Akte ändern" im Markdown-Editor sowie wv:DDMMYY-Codes.
"""
from __future__ import annotations

import os
import platform
import re
import tkinter as tk
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from akte_service import DateiEintrag
from si_core.markdown_tk import (
    MarkdownAnsichtEditorWidget,
    drucke_markdown_dokument,
    lade_markdown_schrift_einstellungen,
    oeffne_markdown_schrift_dialog,
    oeffne_markdown_suche_dialog,
    rendere_markdown_in_tk_text,
)
from si_core.notizen_repo import (
    AktenNotiz,
    WV_DDMMYY_RE,
    _schreibe_utf8_sicher,
    extrahiere_rubrum_aus_markdown,
    extrahiere_titel_aus_markdown,
    extrahiere_wv_code_und_datum,
    parse_wv_ddmmyy,
    suchbegriff_zu_pg_tsquery,
)

def _finde_notiz_ico_pfad(parent: tk.Misc | None = None) -> Path | None:
    """Sucht notiz.ico im Bundle/Executable-Verzeichnis, im Modulordner oder über das Elternobjekt."""
    import sys

    rel = Path("notiz.ico")
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.extend([Path(meipass) / rel, Path(meipass) / rel.name])
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for base in (exe_dir, exe_dir / "_internal"):
            candidates.extend([base / rel, base / rel.name])
    script_dir = Path(__file__).resolve().parent
    candidates.extend([
        script_dir / rel,
        script_dir / rel.name,
        script_dir.parent / "Akte" / rel.name,
        script_dir.parent / "akte" / rel.name,
    ])

    if parent is not None:
        for holder in (parent, getattr(parent, "winfo_toplevel", lambda: None)()):
            if holder is None:
                continue
            for attr in ("cfg", "siu"):
                obj = getattr(holder, attr, None)
                if obj is not None:
                    for sub_attr in ("pfad_prog", "lokal_siu_path", "basis_pfad"):
                        p_val = getattr(obj, sub_attr, None)
                        if p_val:
                            p_obj = Path(p_val)
                            base_dir = p_obj if p_obj.is_dir() else p_obj.parent
                            candidates.extend([base_dir / rel, base_dir / rel.name])

    seen: set[Path] = set()
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            resolved = cand
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            if resolved.exists() and resolved.is_file():
                return resolved
        except OSError:
            continue
    return None


def _wende_notiz_icon_an(win: tk.Misc, parent: tk.Misc | None = None) -> None:
    """Setzt notiz.ico als Fenster-Icon für Notizen-Fenster und -Dialoge unter Windows."""
    if platform.system() != "Windows":
        return
    ico_path = _finde_notiz_ico_pfad(parent if parent is not None else win)
    if ico_path is None:
        return
    try:
        win.iconbitmap(str(ico_path))
    except tk.TclError:
        pass


_AKTEN_ORDNER_RE = re.compile(r"^\d{2,4}$")
_AKTEN_NR_ORDNER_RE = re.compile(r"^\d+$")


def _fallback_ist_akten_rel_pfad(rel_parts: tuple[str, ...]) -> bool:
    if len(rel_parts) < 3:
        return False
    ebene1, ebene2 = rel_parts[0].strip(), rel_parts[1].strip()
    if ebene1.startswith("_") or ebene2.startswith("_"):
        return False
    return bool(_AKTEN_ORDNER_RE.match(ebene1) and _AKTEN_NR_ORDNER_RE.match(ebene2))


def _fallback_kategorie_aus_ordner_teilen(teile: tuple[str, ...]) -> str:
    if not teile:
        return "Allgemein"
    sonder_labels = {
        "_eingang": "Eingang",
        "_allgemein": "Allgemein",
        "_privat": "Privat",
        "_verworfen": "Verworfen",
        "_vorlagen": "Vorlagen",
    }
    norm_teile: list[str] = []
    for idx, part in enumerate(teile):
        clean = (part or "").strip()
        if not clean:
            continue
        low = clean.lower()
        if idx == 0 and low in sonder_labels:
            norm_teile.append(sonder_labels[low])
        elif clean.startswith("_") and len(clean) > 1:
            stripped = clean[1:]
            norm_teile.append(stripped[0].upper() + stripped[1:])
        else:
            norm_teile.append(clean)
    return "/".join(norm_teile) if norm_teile else "Allgemein"


def _fallback_setze_oder_entferne_wv(text: str, wv_datum: date | None) -> str:
    raw = text or ""
    if wv_datum is None:
        bereinigt = WV_DDMMYY_RE.sub("", raw)
        bereinigt = re.sub(r"[ \t]{2,}", " ", bereinigt)
        bereinigt = re.sub(r" *\r?\n", "\n", bereinigt)
        return bereinigt.strip() + ("\n" if bereinigt.strip() else "")
    neuer_code = f"wv:{wv_datum.strftime('%d%m%y')}"
    if WV_DDMMYY_RE.search(raw):
        aktualisiert = WV_DDMMYY_RE.sub(neuer_code, raw, count=1)
        return aktualisiert if aktualisiert.endswith("\n") else aktualisiert + "\n"
    if not raw.strip():
        return f"{neuer_code}\n"
    return raw.rstrip("\r\n") + f"\n\n{neuer_code}\n"


def _ist_notiz_noch_leer_oder_nur_kopf(md_text: str) -> bool:
    """Prüft, ob eine neu angelegte Notiz noch keinen eigentlichen Fließtext enthält."""
    zeilen = [z.strip() for z in (md_text or "").splitlines() if z.strip()]
    inhalt_zeilen = [
        z for z in zeilen
        if not z.startswith("#")
        and not z.lower().startswith("**akte:**")
        and not z.lower().startswith("**rubrum:**")
        and not z.lower().startswith("**erstellt:**")
    ]
    return len(inhalt_zeilen) == 0


def _zentriere_dialog_im_fenster(win: tk.Toplevel, parent: tk.Misc, width: int, height: int) -> None:
    """Positioniert einen Dialog zentriert über dem übergeordneten Fenster (inkl. Bildschirmgrenzen)."""
    try:
        parent.update_idletasks()
        win.update_idletasks()
        px = int(parent.winfo_rootx())
        py = int(parent.winfo_rooty())
        pw = int(parent.winfo_width())
        ph = int(parent.winfo_height())
        if pw <= 1 or ph <= 1:
            pw = max(width, int(parent.winfo_reqwidth()))
            ph = max(height, int(parent.winfo_reqheight()))
        pos_x = px + max(0, (pw - width) // 2)
        pos_y = py + max(0, (ph - height) // 2)
        sw = int(win.winfo_screenwidth())
        sh = int(win.winfo_screenheight())
        if pos_x + width > sw:
            pos_x = max(0, sw - width)
        if pos_y + height > sh:
            pos_y = max(0, sh - height)
        if pos_x < 0:
            pos_x = 0
        if pos_y < 0:
            pos_y = 0
        win.geometry(f"{width}x{height}+{pos_x}+{pos_y}")
        win.lift()
    except Exception:
        win.geometry(f"{width}x{height}")


def _attach_hover_tooltip(widget: tk.Widget, text: str) -> None:
    """Zeigt einen kompakten Hover-Tooltip über dem angegebenen Widget an."""
    tip_state: dict[str, tk.Toplevel | None] = {"win": None}

    def _show(_event=None) -> None:
        if tip_state["win"] is not None:
            return
        try:
            w = tk.Toplevel(widget.winfo_toplevel())
            w.wm_overrideredirect(True)
            x = int(widget.winfo_rootx()) + 8
            y = int(widget.winfo_rooty()) + int(widget.winfo_height()) + 4
            w.wm_geometry(f"+{x}+{y}")
            lbl = tk.Label(
                w,
                text=text,
                background="#ffffe0",
                foreground="#111827",
                relief=tk.SOLID,
                borderwidth=1,
                padx=6,
                pady=3,
                font=("Segoe UI", 9),
            )
            lbl.pack()
            tip_state["win"] = w
        except Exception:
            tip_state["win"] = None

    def _hide(_event=None) -> None:
        w = tip_state.get("win")
        if w is not None:
            try:
                w.destroy()
            except Exception:
                pass
            tip_state["win"] = None

    widget.bind("<Enter>", _show, add="+")
    widget.bind("<Leave>", _hide, add="+")
    widget.bind("<ButtonPress>", _hide, add="+")


_WIN_INVALID_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WIN_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}
_AKTEN_PREFIX_RE = re.compile(r"^(\d{2,4}[_\-]\d{1,6}(?:[_\-][A-Za-z0-9]+)?)[_\s\-]+(.+)$")


def _bereinige_md_stem(raw_stem: str) -> str:
    cleaned = _WIN_INVALID_CHARS_RE.sub("_", (raw_stem or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return ""
    if cleaned.upper() in _RESERVED_WIN_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def _teile_akten_notiz_stem(stem: str, az_hinweis: str = "") -> tuple[str, str]:
    """
    Trennt bei Aktennotizen den geschützten Musteil (Präfix) vom veränderbaren Namens-/Titelteil.
    Liefert (prefix, editable_body).
    """
    clean_stem = (stem or "").strip()
    az_clean = (az_hinweis or "").strip()
    if az_clean:
        az_variants = [
            az_clean.replace("/", "_"),
            az_clean.replace("/", "-"),
            re.sub(r"[^A-Za-z0-9_-]+", "_", az_clean),
        ]
        low_stem = clean_stem.lower()
        for var in az_variants:
            v = var.strip("_ -")
            if not v:
                continue
            for sep in ("_", "-", " "):
                pref = v + sep
                if low_stem.startswith(pref.lower()) and len(clean_stem) > len(pref):
                    return (clean_stem[: len(pref)], clean_stem[len(pref) :])
    m = _AKTEN_PREFIX_RE.match(clean_stem)
    if m:
        return (m.group(1) + "_", m.group(2))
    return ("", clean_stem)


class _FlowButtonBar(ttk.Frame):
    """Button-Leiste, die Widgets bei zu geringer Breite automatisch in Folgezeilen umbricht."""

    def __init__(self, parent: tk.Misc, *, gap_x: int = 4, gap_y: int = 4) -> None:
        super().__init__(parent)
        self._gap_x = int(gap_x)
        self._gap_y = int(gap_y)
        self._items: list[tk.Widget] = []
        self._relayout_job: str | None = None
        self.bind("<Configure>", self._schedule_relayout)

    def add_widget(self, widget: tk.Widget) -> tk.Widget:
        self._items.append(widget)
        self._schedule_relayout()
        return widget

    def _schedule_relayout(self, _event=None) -> None:
        if self._relayout_job is not None:
            try:
                self.after_cancel(self._relayout_job)
            except tk.TclError:
                pass
        try:
            self._relayout_job = self.after_idle(self._relayout)
        except tk.TclError:
            self._relayout_job = None

    def _relayout(self) -> None:
        self._relayout_job = None
        if not self.winfo_exists():
            return
        avail_w = int(self.winfo_width())
        if avail_w <= 1:
            self.update_idletasks()
            avail_w = int(self.winfo_width())
        if avail_w <= 1:
            avail_w = 800

        x = 0
        y = 0
        row_h = 0
        for w in self._items:
            if not w.winfo_exists():
                continue
            w.update_idletasks()
            ww = max(1, int(w.winfo_reqwidth()))
            wh = max(1, int(w.winfo_reqheight()))
            if x > 0 and (x + ww) > avail_w:
                x = 0
                y += row_h + self._gap_y
                row_h = 0
            w.place(x=x, y=y)
            x += ww + self._gap_x
            if wh > row_h:
                row_h = wh

        total_h = max(24, y + row_h)
        self.configure(height=total_h)


class AkteNotizenUiMixin:
    @staticmethod
    def _askstring_im_fenster(parent: tk.Misc, title: str, prompt: str, initialvalue: str = "") -> str | None:
        dlg = tk.Toplevel(parent)
        _wende_notiz_icon_an(dlg, parent)
        dlg.title(title)
        dlg.transient(parent)
        dlg.grab_set()
        dlg.resizable(False, False)
        _zentriere_dialog_im_fenster(dlg, parent, 460, 165)

        result: dict[str, str | None] = {"val": None}
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)

        ttk.Label(frm, text=prompt, wraplength=430, justify=tk.LEFT).grid(row=0, column=0, sticky="w", pady=(0, 8))
        var = tk.StringVar(value=initialvalue)
        ent = ttk.Entry(frm, textvariable=var)
        ent.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        ent.focus_set()
        ent.select_range(0, tk.END)

        def _ok(_e=None) -> None:
            result["val"] = var.get()
            dlg.destroy()

        def _cancel(_e=None) -> None:
            result["val"] = None
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, sticky="ew")
        ttk.Button(btns, text="OK", command=_ok).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=_cancel).pack(side=tk.RIGHT)
        ent.bind("<Return>", _ok)
        dlg.bind("<Escape>", _cancel)
        dlg.protocol("WM_DELETE_WINDOW", _cancel)
        parent.wait_window(dlg)
        return result["val"]

    """Mixin für Markdown-Notizen im Bereich Dokumente, Posteingang, Notizen-Dialog und Editor."""

    def _stelle_notizen_pg_connector_sicher(self) -> None:
        """Stellt sicher, dass NotizenRepository auf die bestehende PostgreSQL-Verbindung zugreifen kann."""
        svc = getattr(self, "service", None)
        nrepo = getattr(svc, "notizen_repo", None) if svc is not None else None
        if nrepo is None or not hasattr(nrepo, "set_pg_connector"):
            return
        if getattr(nrepo, "_pg_connect_fn", None) is not None:
            return

        def _pg_connect():
            akten_repo = getattr(svc, "akten_repo", None) if svc is not None else None
            if akten_repo is not None and hasattr(akten_repo, "_connect_pg"):
                try:
                    return akten_repo._connect_pg(timeout_sek=2)
                except Exception:
                    pass

            db_cfg = getattr(self, "db_cfg", None) or getattr(svc, "db_cfg", None)
            siu = getattr(self, "siu", None) or getattr(svc, "siu", None)
            if db_cfg is not None:
                eff_cfg = db_cfg
                try:
                    from si_core import resolve_active_pg_config
                    if siu is not None:
                        _, eff_cfg = resolve_active_pg_config(siu, db_cfg)
                except Exception:
                    pass
                host = str(getattr(eff_cfg, "pg_host", "") or "").strip()
                dbname = str(getattr(eff_cfg, "pg_dbname", "") or "").strip()
                user = str(getattr(eff_cfg, "pg_user", "") or "").strip()
                port = int(getattr(eff_cfg, "pg_port", 5432) or 5432)
                sslmode = str(getattr(eff_cfg, "pg_sslmode", "prefer") or "prefer")
                raw_pw = str(getattr(eff_cfg, "pg_password", "") or "").strip()
                cred_target = str(getattr(eff_cfg, "pg_cred_target", "") or "").strip()
                password = raw_pw
                try:
                    from si_core.siu_io import resolve_pg_password
                    password = resolve_pg_password(raw_pw, cred_target=cred_target)
                except Exception:
                    pass
                if host and dbname and user:
                    for mod_name in ("psycopg", "psycopg2"):
                        try:
                            pg_mod = __import__(mod_name)
                            return pg_mod.connect(
                                host=host,
                                port=port,
                                dbname=dbname,
                                user=user,
                                password=password,
                                sslmode=sslmode,
                                connect_timeout=2,
                            )
                        except Exception:
                            continue

            for attr_holder in (svc, self):
                if attr_holder is None:
                    continue
                for fn_name in ("_pg_connect", "get_pg_connection", "_connect_pg", "connect_pg"):
                    fn = getattr(attr_holder, fn_name, None)
                    if callable(fn):
                        return fn()
                for repo_attr in ("akten_repo", "wiedervorlagen_repo", "adress_repo", "db_repo"):
                    sub = getattr(attr_holder, repo_attr, None)
                    if sub is None:
                        continue
                    for fn_name in ("_connect", "_pg_connect", "connect", "get_connection"):
                        fn = getattr(sub, fn_name, None)
                        if callable(fn):
                            return fn()
            if siu is not None and hasattr(siu, "connect_postgres"):
                return siu.connect_postgres()
            return None

        nrepo.set_pg_connector(_pg_connect)

    def _umbenennen_notiz_dialog(
        self,
        parent: tk.Misc,
        pfad: Path,
        *,
        ist_akten_notiz: bool = False,
        az_hinweis: str = "",
        on_renamed=None,
    ) -> Path | None:
        src_path = Path(pfad)
        if not src_path.exists() or not src_path.is_file():
            messagebox.showwarning("Notiz nicht gefunden", f"Die Datei '{src_path}' existiert nicht.", parent=parent)
            return None

        prefix, editable_body = _teile_akten_notiz_stem(src_path.stem, az_hinweis=az_hinweis) if ist_akten_notiz else ("", src_path.stem)

        dlg = tk.Toplevel(parent)
        _wende_notiz_icon_an(dlg, parent)
        dlg.title("Notiz umbenennen")
        dlg.transient(parent)
        dlg.grab_set()
        dlg.resizable(False, False)
        _zentriere_dialog_im_fenster(dlg, parent, 540, 225)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(frm, text="Ordner:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=(0, 4))
        ttk.Label(frm, text=str(src_path.parent), foreground="#475569").grid(row=0, column=1, sticky="w", pady=(0, 4))

        var_prefix = tk.StringVar(value=prefix)
        var_body = tk.StringVar(value=editable_body)
        var_unlock = tk.BooleanVar(value=False)

        row_idx = 1
        lbl_prefix: ttk.Label | None = None
        ent_prefix: ttk.Entry | None = None
        prefix_row_idx = row_idx
        if prefix:
            # Pflichtanteil standardmäßig ausblenden; wird erst beim bewussten Entsperren sichtbar
            lbl_prefix = ttk.Label(frm, text="Musteil (Akte):")
            ent_prefix = ttk.Entry(frm, textvariable=var_prefix, state="readonly")
            row_idx += 1

        ttk.Label(frm, text="Dateiname (.md):").grid(row=row_idx, column=0, sticky="e", padx=(0, 8), pady=(0, 6))
        wrap_name = ttk.Frame(frm)
        wrap_name.columnconfigure(0, weight=1)
        ent_body = ttk.Entry(wrap_name, textvariable=var_body)
        ent_body.grid(row=0, column=0, sticky="ew")
        ttk.Label(wrap_name, text=".md", foreground="#475569").grid(row=0, column=1, padx=(4, 0))
        wrap_name.grid(row=row_idx, column=1, sticky="ew", pady=(0, 6))
        ent_body.focus_set()
        ent_body.select_range(0, tk.END)
        row_idx += 1

        if prefix:
            def _on_unlock_toggle() -> None:
                if ent_prefix is not None:
                    if var_unlock.get():
                        if messagebox.askyesno(
                            "Musteil entsperren",
                            "Das Entsperren des Akten-Musteils kann die Zuordnung oder Verknüpfung beeinträchtigen.\n\n"
                            "Trotzdem entsperren?",
                            icon=messagebox.WARNING,
                            parent=dlg,
                        ):
                            if lbl_prefix is not None:
                                lbl_prefix.grid(row=prefix_row_idx, column=0, sticky="e", padx=(0, 8), pady=(0, 4))
                            ent_prefix.grid(row=prefix_row_idx, column=1, sticky="ew", pady=(0, 4))
                            ent_prefix.configure(state="normal")
                        else:
                            var_unlock.set(False)
                    else:
                        var_prefix.set(prefix)
                        ent_prefix.configure(state="readonly")
                        if lbl_prefix is not None:
                            lbl_prefix.grid_remove()
                        ent_prefix.grid_remove()

            ttk.Checkbutton(
                frm,
                text="Musteil vor Veränderung schützen (entsperren nur mit Warnung)",
                variable=var_unlock,
                command=_on_unlock_toggle,
            ).grid(row=row_idx, column=0, columnspan=2, sticky="w", pady=(0, 6))
            row_idx += 1

        result_path: list[Path | None] = [None]

        def _ausfuehren(_event=None) -> None:
            pref_val = _bereinige_md_stem(var_prefix.get()) if prefix else ""
            body_val = _bereinige_md_stem(var_body.get())
            if not body_val:
                messagebox.showwarning("Name fehlt", "Bitte einen gültigen Dateinamen eingeben.", parent=dlg)
                return

            if prefix:
                if not var_unlock.get():
                    pref_val = prefix
                combined_stem = f"{pref_val}{body_val}" if pref_val.endswith(("_", "-", " ")) else (f"{pref_val}_{body_val}" if pref_val else body_val)
            else:
                combined_stem = body_val

            combined_stem = _bereinige_md_stem(combined_stem)
            if not combined_stem:
                messagebox.showwarning("Ungültiger Name", "Der Zielname ist ungültig.", parent=dlg)
                return

            ziel_path = src_path.parent / f"{combined_stem}.md"
            if ziel_path == src_path:
                dlg.destroy()
                return
            if ziel_path.exists():
                messagebox.showwarning(
                    "Datei existiert bereits",
                    f"Die Datei '{ziel_path.name}' existiert bereits in diesem Ordner.",
                    parent=dlg,
                )
                return
            try:
                self._stelle_notizen_pg_connector_sicher()
                nrepo = self.service.notizen_repo
                if hasattr(nrepo, "entferne_notiz_aus_pg_index"):
                    nrepo.entferne_notiz_aus_pg_index(src_path)
                src_path.replace(ziel_path)
                if hasattr(nrepo, "indexiere_einzelne_notiz_pg"):
                    nrepo.indexiere_einzelne_notiz_pg(ziel_path)
            except OSError as exc:
                messagebox.showerror("Umbenennen fehlgeschlagen", f"Datei konnte nicht umbenannt werden:\n{exc}", parent=dlg)
                return

            result_path[0] = ziel_path
            dlg.destroy()
            self._aktualisiere_dateiliste_falls_aktiv()
            self.aktualisiere_eingang_button()
            if hasattr(self, "var_status"):
                self.var_status.set(f"Notiz umbenannt: {ziel_path.name}")
            if callable(on_renamed):
                try:
                    on_renamed(ziel_path)
                except Exception:
                    pass

        btns = ttk.Frame(frm)
        btns.grid(row=row_idx, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Button(btns, text="Umbenennen", command=_ausfuehren).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        ent_body.bind("<Return>", _ausfuehren)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)
        parent.wait_window(dlg)
        return result_path[0]

    def _importiere_md_als_notiz_dialog(self, parent: tk.Misc, kategorien: list[str], default_kategorie: str = "") -> Path | None:
        auswahl = filedialog.askopenfilename(
            parent=parent,
            title="Markdown-Datei als Notiz importieren",
            filetypes=[("Markdown-Dateien", "*.md"), ("Alle Dateien", "*.*")],
        )
        if not auswahl:
            return None
        quell = Path(auswahl)
        if not quell.exists() or not quell.is_file():
            messagebox.showwarning("Datei nicht gefunden", f"Die Datei '{quell}' wurde nicht gefunden.", parent=parent)
            return None

        try:
            roh = quell.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            roh = quell.read_text(encoding="cp1252", errors="replace")

        cats = list(kategorien) if kategorien else ["Allgemein", "Privat", "Eingang"]
        start_kat = default_kategorie if default_kategorie in cats else cats[0]

        dlg = tk.Toplevel(parent)
        _wende_notiz_icon_an(dlg, parent)
        dlg.title("Markdown als Notiz importieren")
        dlg.transient(parent)
        dlg.grab_set()
        dlg.resizable(False, False)
        _zentriere_dialog_im_fenster(dlg, parent, 490, 210)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        v_kat = tk.StringVar(value=start_kat)
        v_name = tk.StringVar(value=_bereinige_md_stem(quell.stem) or "Importierte_Notiz")

        ttk.Label(frm, text="Quelle:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=(0, 6))
        ttk.Label(frm, text=quell.name, foreground="#475569").grid(row=0, column=1, sticky="w", pady=(0, 6))

        ttk.Label(frm, text="Kategorie:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=(0, 6))
        ttk.Combobox(frm, textvariable=v_kat, values=cats, state="readonly").grid(row=1, column=1, sticky="ew", pady=(0, 6))

        ttk.Label(frm, text="Zielname (.md):").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=(0, 10))
        ent_name = ttk.Entry(frm, textvariable=v_name)
        ent_name.grid(row=2, column=1, sticky="ew", pady=(0, 10))
        ent_name.focus_set()

        imported_path: list[Path | None] = [None]

        def _import_ok(_event=None) -> None:
            stem_clean = _bereinige_md_stem(v_name.get())
            if not stem_clean:
                messagebox.showwarning("Name fehlt", "Bitte einen gültigen Zielnamen angeben.", parent=dlg)
                return
            ziel_dir = self._kategorie_zu_unterordner_pfad(v_kat.get().strip())
            try:
                self._stelle_notizen_pg_connector_sicher()
                ziel_dir.mkdir(parents=True, exist_ok=True)
                nrepo = self.service.notizen_repo
                ziel_pfad = nrepo._naechster_freier_pfad(ziel_dir, stem_clean) if hasattr(nrepo, "_naechster_freier_pfad") else (ziel_dir / f"{stem_clean}.md")
                inhalt_norm = roh if roh.endswith("\n") else (roh + "\n")
                _schreibe_utf8_sicher(ziel_pfad, inhalt_norm)
                if hasattr(nrepo, "indexiere_einzelne_notiz_pg"):
                    nrepo.indexiere_einzelne_notiz_pg(ziel_pfad, inhalt=inhalt_norm)
            except Exception as exc:
                messagebox.showerror("Import fehlgeschlagen", str(exc), parent=dlg)
                return
            imported_path[0] = ziel_pfad
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=2, sticky="ew")
        ttk.Button(btns, text="Importieren", command=_import_ok).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        ent_name.bind("<Return>", _import_ok)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.wait_window()
        return imported_path[0]

    def eingang_notizen_anzahl(self) -> int:
        try:
            return int(self.service.notizen_repo.anzahl_eingangs_notizen())
        except Exception:
            return 0

    def aktualisiere_eingang_button(self) -> None:
        btn = getattr(self, "btn_notiz_eingang", None)
        if btn is not None and btn.winfo_exists():
            cnt = self.eingang_notizen_anzahl()
            btn.configure(text=str(cnt)[:3])

    def _notiz_anzeigename_ohne_praefix(self, dateiname: str, az_hinweis: str = "") -> str:
        """Blendet bei Aktennotizen den Pflicht-Präfix (<az>_<rubrum10>_) für die Anzeige aus."""
        raw = (dateiname or "").strip()
        if not raw:
            return ""
        p = Path(raw)
        ext = p.suffix if p.suffix.lower() == ".md" else ""
        stem = p.stem if ext else raw
        _pref, body = _teile_akten_notiz_stem(stem, az_hinweis=az_hinweis)
        if _pref and body:
            return f"{body}{ext}"
        return raw

    def _ist_akten_notiz_eintrag(self, eintrag: DateiEintrag) -> bool:
        if eintrag.ist_ordner or eintrag.pfad.suffix.lower() != ".md":
            return False
        try:
            notes_dir = self.service.notizen_repo.notes_root(abgelegt=False).resolve()
            return eintrag.pfad.resolve().is_relative_to(notes_dir)
        except Exception:
            return "notes" in {p.lower() for p in eintrag.pfad.parts}

    def _ermittle_rubrum_fuer_az(self, az_clean: str) -> str:
        akt = getattr(self, "aktuelle_akte", None)
        if akt is not None and str(getattr(akt, "az", "") or "").strip().lower() == az_clean.lower():
            return str(getattr(akt, "rubrum", "") or "").strip()
        svc = getattr(self, "service", None)
        if svc is not None and hasattr(svc, "akte_laden"):
            try:
                det = svc.akte_laden(az_clean)
                if det is not None:
                    return str(getattr(det, "rubrum", "") or "").strip()
            except Exception:
                pass
        return ""

    def _aktualisiere_dateiliste_falls_aktiv(self) -> None:
        if hasattr(self, "_zeige_dateiliste") and getattr(self, "aktueller_knoten", "") in ("Dokumente", "Cloud", "Bea"):
            self._zeige_dateiliste(self.aktueller_knoten, self.aktueller_unterordner)

    def _aktualisiere_fristen_falls_aktiv(self, az: str = "") -> None:
        if hasattr(self, "aktualisiere_fristen_fuer_akte_falls_sichtbar"):
            try:
                self.aktualisiere_fristen_fuer_akte_falls_sichtbar(az)
            except Exception:
                pass
        elif hasattr(self, "_fristen_fuer_akte_laden"):
            akt = getattr(self, "aktuelle_akte", None)
            akt_az = (getattr(akt, "az", "") or "").strip() if akt is not None else ""
            ziel_az = (az or "").strip() or akt_az
            if akt_az and ziel_az.lower() == akt_az.lower():
                try:
                    self._fristen_fuer_akte_laden(akt_az)
                except Exception:
                    pass

    def _hole_nicht_akten_kategorien_sicher(self, include_privat: bool = True) -> list[str]:
        nrepo = self.service.notizen_repo
        if hasattr(nrepo, "liste_nicht_akten_kategorien"):
            return nrepo.liste_nicht_akten_kategorien(include_privat=include_privat)

        nrepo.ensure_sonder_ordner()
        root = nrepo.notes_root(abgelegt=False)
        kategorien: set[str] = {"Allgemein", "Privat", "Eingang"}
        if not include_privat:
            kategorien.discard("Privat")

        if root.exists() and root.is_dir():
            for dir_path in root.rglob("*"):
                if not dir_path.is_dir():
                    continue
                try:
                    rel_parts = dir_path.relative_to(root).parts
                except ValueError:
                    continue
                if not rel_parts:
                    continue
                top = rel_parts[0]
                if top in ("_vorlagen", "_verworfen"):
                    continue
                if top == "_privat" and not include_privat:
                    continue
                if len(rel_parts) == 1 and _AKTEN_ORDNER_RE.match(top):
                    continue
                if len(rel_parts) >= 2 and _AKTEN_ORDNER_RE.match(rel_parts[0]) and _AKTEN_NR_ORDNER_RE.match(rel_parts[1]):
                    continue
                kategorien.add(_fallback_kategorie_aus_ordner_teilen(rel_parts))
        return sorted(kategorien, key=lambda s: s.lower())

    def _erstelle_notiz_ohne_akte_in_kategorie(
        self,
        kategorie: str,
        titel: str,
        inhalt: str = "",
        vorlage_pfad: Path | None = None,
        wv_datum: date | None = None,
    ) -> Path:
        self._stelle_notizen_pg_connector_sicher()
        nrepo = self.service.notizen_repo
        if hasattr(nrepo, "erstelle_notiz_in_kategorie"):
            return nrepo.erstelle_notiz_in_kategorie(
                kategorie=kategorie,
                titel=titel,
                inhalt=inhalt,
                vorlage_pfad=vorlage_pfad,
                wv_datum=wv_datum,
            )

        nrepo.ensure_sonder_ordner()
        root = nrepo.notes_root(abgelegt=False)
        raw = (kategorie or "").strip().replace("\\", "/")
        teile = [p.strip() for p in raw.split("/") if p.strip()] or ["_allgemein"]
        erste = teile[0]
        if not erste.startswith("_"):
            erste = {
                "eingang": "_Eingang",
                "allgemein": "_allgemein",
                "privat": "_privat",
                "verworfen": "_verworfen",
                "vorlagen": "_vorlagen",
            }.get(erste.lower(), erste)
        ziel_dir = root / Path(erste, *teile[1:])
        ziel_dir.mkdir(parents=True, exist_ok=True)

        from si_core.notizen_repo import baue_notiz_dateiname, formattiere_markdown_notiz

        body_teile: list[str] = []
        if vorlage_pfad is not None and vorlage_pfad.exists():
            body_teile.append(nrepo.wende_vorlage_auf_text(vorlage_pfad, az="", rubrum="", titel=titel, wv_datum=wv_datum).strip())
        if (inhalt or "").strip():
            body_teile.append((inhalt or "").strip())
        if wv_datum is not None:
            wv_tag = f"wv:{wv_datum.strftime('%d%m%y')}"
            if wv_tag.lower() not in "\n".join(body_teile).lower():
                body_teile.append(wv_tag)

        slug_name = Path(baue_notiz_dateiname("", rubrum="", titel=titel)).stem
        kandidat = nrepo._naechster_freier_pfad(ziel_dir, slug_name)
        md_text = formattiere_markdown_notiz(
            az="",
            titel=titel,
            body="\n\n".join(p for p in body_teile if p),
            rubrum=_fallback_kategorie_aus_ordner_teilen((erste, *teile[1:])),
        )
        _schreibe_utf8_sicher(kandidat, md_text)
        if hasattr(nrepo, "indexiere_einzelne_notiz_pg"):
            nrepo.indexiere_einzelne_notiz_pg(kandidat, inhalt=md_text)
        return kandidat

    def _hole_aktenlose_notizen_sicher(self, include_privat: bool = True) -> list[AktenNotiz]:
        nrepo = self.service.notizen_repo
        if hasattr(nrepo, "liste_aktenlose_notizen"):
            return nrepo.liste_aktenlose_notizen(include_privat=include_privat)

        nrepo.ensure_sonder_ordner()
        root = nrepo.notes_root(abgelegt=False)
        if not root.exists() or not root.is_dir():
            return []

        ergebnis: list[AktenNotiz] = []
        for md_file in root.rglob("*.md"):
            if not md_file.is_file():
                continue
            try:
                rel_parts = md_file.relative_to(root).parts
            except ValueError:
                continue
            if not rel_parts:
                continue
            top = rel_parts[0]
            if top in ("_vorlagen", "_verworfen"):
                continue
            if top == "_privat" and not include_privat:
                continue
            if _fallback_ist_akten_rel_pfad(rel_parts):
                continue

            try:
                inhalt = md_file.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                inhalt = md_file.read_text(encoding="cp1252", errors="replace")
            st = md_file.stat()
            wv_code, wv_dt = extrahiere_wv_code_und_datum(inhalt)
            notiz = AktenNotiz(
                az="",
                titel=extrahiere_titel_aus_markdown(inhalt, md_file.name),
                dateiname=md_file.name,
                pfad=md_file,
                inhalt=inhalt,
                mtime_ts=float(st.st_mtime),
                groesse_kb=max(1, int(round(st.st_size / 1024.0))),
                ist_abgelegt=False,
                rubrum=extrahiere_rubrum_aus_markdown(inhalt),
                wv_datum=wv_dt,
                wv_code=wv_code,
            )
            setattr(notiz, "kategorie", _fallback_kategorie_aus_ordner_teilen(rel_parts[:-1]))
            ergebnis.append(notiz)

        ergebnis.sort(key=lambda n: (str(getattr(n, "kategorie", "")).lower(), -n.mtime_ts, n.dateiname.lower()))
        return ergebnis

    def _setze_notiz_wv_sicher(self, pfad: Path, wv_datum: date | None) -> None:
        self._stelle_notizen_pg_connector_sicher()
        nrepo = self.service.notizen_repo
        if hasattr(nrepo, "setze_notiz_wiedervorlage"):
            nrepo.setze_notiz_wiedervorlage(pfad, wv_datum)
            return
        ziel = Path(pfad)
        try:
            inhalt = ziel.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            inhalt = ziel.read_text(encoding="cp1252", errors="replace")
        neu = _fallback_setze_oder_entferne_wv(inhalt, wv_datum)
        _schreibe_utf8_sicher(ziel, neu)
        if hasattr(nrepo, "indexiere_einzelne_notiz_pg"):
            nrepo.indexiere_einzelne_notiz_pg(ziel, inhalt=neu)

    def _vorlage_auswahl_dialog(self, parent: tk.Widget, vorlagen: list[Path]) -> Path | None:
        if not vorlagen:
            messagebox.showinfo(
                "Keine Vorlagen vorhanden",
                f"Im Ordner '{self.service.notizen_repo.vorlagen_ordner()}' liegen keine *.md-Vorlagen.",
                parent=parent,
            )
            return None

        dlg = tk.Toplevel(parent)
        _wende_notiz_icon_an(dlg, parent)
        dlg.title("Notizvorlage auswählen")
        dlg.transient(parent)
        dlg.grab_set()
        _zentriere_dialog_im_fenster(dlg, parent, 460, 260)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        ttk.Label(frm, text="Vorlage mit Platzhaltern wählen:").grid(row=0, column=0, sticky="w", pady=(0, 6))

        lb = tk.Listbox(frm, height=8)
        for p in vorlagen:
            lb.insert(tk.END, p.name)
        lb.selection_set(0)
        lb.focus_set()
        lb.grid(row=1, column=0, sticky="nsew", pady=(0, 8))

        ausgewaehlt: list[Path | None] = [None]

        def _ok(_event=None) -> None:
            sel = lb.curselection()
            if sel:
                ausgewaehlt[0] = vorlagen[int(sel[0])]
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, sticky="ew")
        ttk.Button(btns, text="Übernehmen", command=_ok).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        lb.bind("<Double-Button-1>", _ok)
        dlg.bind("<Return>", _ok)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.wait_window()
        return ausgewaehlt[0]

    def _neue_notiz_ohne_akte_dialog(self, parent: tk.Widget, kategorien: list[str], default_kategorie: str = "") -> Path | None:
        dlg = tk.Toplevel(parent)
        _wende_notiz_icon_an(dlg, parent)
        dlg.title("Neue Notiz ohne Akte")
        dlg.transient(parent)
        dlg.grab_set()
        _zentriere_dialog_im_fenster(dlg, parent, 480, 220)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(1, weight=1)

        kat_werte = list(kategorien) if kategorien else ["Allgemein", "Privat", "Eingang"]
        start_kat = default_kategorie if default_kategorie in kat_werte else kat_werte[0]
        v_kategorie = tk.StringVar(value=start_kat)
        v_titel = tk.StringVar(value="Notiz")

        ttk.Label(frm, text="Kategorie:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=(0, 8))
        cb_kat = ttk.Combobox(frm, textvariable=v_kategorie, values=kat_werte, state="readonly")
        cb_kat.grid(row=0, column=1, sticky="ew", pady=(0, 8))

        ttk.Label(frm, text="Titel:").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=(0, 12))
        ent_titel = ttk.Entry(frm, textvariable=v_titel)
        ent_titel.grid(row=1, column=1, sticky="ew", pady=(0, 12))
        ent_titel.focus_set()
        ent_titel.select_range(0, tk.END)

        erstellt_pfad: list[Path | None] = [None]

        def _anlegen(_event=None) -> None:
            titel_clean = v_titel.get().strip()
            kat_clean = v_kategorie.get().strip() or "Allgemein"
            if not titel_clean:
                messagebox.showwarning("Titel fehlt", "Bitte einen Titel für die Notiz eingeben.", parent=dlg)
                return
            vorlagen = self.service.notizen_repo.liste_vorlagen()
            vorlage_pfad: Path | None = None
            if vorlagen and messagebox.askyesno(
                "Vorlage verwenden",
                "Soll eine Notizvorlage mit Platzhaltern aus _vorlagen angewendet werden?",
                parent=dlg,
            ):
                vorlage_pfad = self._vorlage_auswahl_dialog(dlg, vorlagen)
            try:
                erstellt_pfad[0] = self._erstelle_notiz_ohne_akte_in_kategorie(
                    kategorie=kat_clean,
                    titel=titel_clean,
                    inhalt="",
                    vorlage_pfad=vorlage_pfad,
                    wv_datum=None,
                )
            except Exception as exc:
                messagebox.showerror("Fehler beim Erstellen", str(exc), parent=dlg)
                return
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=2, column=0, columnspan=2, sticky="ew")
        ttk.Button(btns, text="Erstellen & Öffnen", command=_anlegen).pack(side=tk.LEFT)
        ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
        ent_titel.bind("<Return>", _anlegen)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.wait_window()
        return erstellt_pfad[0]

    def oeffne_markdown_editor(
        self,
        pfad: Path,
        titel_vorgabe: str = "",
        on_saved=None,
        *,
        start_im_bearbeiten_modus: bool | None = None,
        entkoppelt: bool = False,
        on_closed=None,
    ) -> tk.Toplevel | None:
        self._stelle_notizen_pg_connector_sicher()
        akt_pfad = Path(pfad)
        if not akt_pfad.exists() or not akt_pfad.is_file():
            messagebox.showwarning(
                "Notiz nicht gefunden",
                f"Die Notizdatei '{akt_pfad}' wurde nicht gefunden.",
                parent=self.root,
            )
            return
        try:
            datei_groesse_bytes = akt_pfad.stat().st_size
        except OSError:
            datei_groesse_bytes = 0
        if datei_groesse_bytes > 500 * 1024:
            if not messagebox.askyesno(
                "Große Notiz (> 500 KB)",
                f"Die Notiz '{akt_pfad.name}' ist {datei_groesse_bytes / (1024 * 1024):.1f} MB groß.\n"
                "Das Laden im Editor kann kurzzeitig dauern.\n\nTrotzdem öffnen?",
                parent=self.root,
            ):
                return
        try:
            roh = akt_pfad.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            roh = akt_pfad.read_text(encoding="cp1252", errors="replace")

        if start_im_bearbeiten_modus is None:
            start_edit = _ist_notiz_noch_leer_oder_nur_kopf(roh)
        else:
            start_edit = bool(start_im_bearbeiten_modus)

        ueb_parent = getattr(self, "_notizen_uebersicht_win", None)
        if ueb_parent is not None:
            try:
                if not ueb_parent.winfo_exists():
                    ueb_parent = None
            except tk.TclError:
                ueb_parent = None
        parent_win = self.root if entkoppelt else (ueb_parent if ueb_parent is not None else self.root)

        dlg = tk.Toplevel(parent_win)
        _wende_notiz_icon_an(dlg, parent_win)
        if not entkoppelt and ueb_parent is not None:
            try:
                dlg.transient(ueb_parent)
            except tk.TclError:
                pass
        _zentriere_dialog_im_fenster(dlg, ueb_parent if (entkoppelt and ueb_parent is not None) else parent_win, 840, 600)
        try:
            dlg.deiconify()
            dlg.lift()
        except tk.TclError:
            pass
        if not entkoppelt:
            try:
                dlg.grab_set()
            except tk.TclError:
                pass

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(2, weight=1)

        kopf_bar = ttk.Frame(frm)
        kopf_bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        kopf_bar.columnconfigure(0, weight=1)

        def_fam = str(getattr(getattr(self, "cfg", None), "schriftart", "Segoe UI") or "Segoe UI")
        def_sz = int(getattr(getattr(self, "cfg", None), "schriftgroesse", 10) or 10)
        schrift_art, schrift_groesse = lade_markdown_schrift_einstellungen(
            default_schriftart=def_fam,
            default_schriftgroesse=def_sz,
        )

        var_pfad_info = tk.StringVar(value=str(akt_pfad))
        ttk.Label(kopf_bar, textvariable=var_pfad_info, foreground="#475569").grid(row=0, column=0, sticky="w")

        btn_suche_ed = ttk.Button(kopf_bar, text="🔍", width=3)
        btn_suche_ed.grid(row=0, column=1, sticky="e", padx=(8, 4))
        _attach_hover_tooltip(btn_suche_ed, "Text suchen (Strg+F)")

        btn_schrift_ed = ttk.Button(kopf_bar, text="⚙", width=3)
        btn_schrift_ed.grid(row=0, column=2, sticky="e", padx=(0, 4))
        _attach_hover_tooltip(btn_schrift_ed, "Schriftart & Schriftgröße für Markdown-Anzeigen einstellen")

        btn_modus = ttk.Button(kopf_bar, text="Bearbeiten (Strg+E)")
        btn_modus.grid(row=0, column=3, sticky="e")

        toolbar = ttk.Frame(frm)

        def _on_mode_change(ist_edit: bool) -> None:
            if ist_edit:
                toolbar.grid(row=1, column=0, sticky="ew", pady=(0, 6))
                btn_modus.configure(text="Ansicht (Markdown ausblenden)")
            else:
                toolbar.grid_remove()
                btn_modus.configure(text="Bearbeiten (Strg+E)")
            _aktualisiere_fenstertitel()

        viewer_editor = MarkdownAnsichtEditorWidget(
            frm,
            initial_text=roh,
            schriftart=schrift_art,
            schriftgroesse=schrift_groesse,
            mono_schriftart="Consolas",
            start_im_bearbeiten_modus=start_edit,
            on_mode_change=_on_mode_change,
            view_background="#fefce8",
        )
        viewer_editor.frame.grid(row=2, column=0, sticky="nsew")
        txt = viewer_editor.text

        def _aktualisiere_fenstertitel() -> None:
            inhalt_akt = viewer_editor.get_markdown()
            wv_dt = parse_wv_ddmmyy(inhalt_akt)
            wv_zusatz = f" | WV: {wv_dt.strftime('%d.%m.%Y')}" if wv_dt else ""
            modus_label = "Bearbeiten" if viewer_editor.is_edit_mode else "Ansicht"
            dlg.title(f"Notiz ({modus_label}) – {titel_vorgabe or akt_pfad.name}{wv_zusatz}")
            var_pfad_info.set(f"{akt_pfad}{wv_zusatz}")

        def _modus_umschalten(_event=None) -> str:
            viewer_editor.toggle_mode()
            return "break"

        def _schrift_einstellen_ed() -> None:
            nonlocal schrift_art, schrift_groesse
            res = oeffne_markdown_schrift_dialog(
                dlg,
                aktuelle_schriftart=schrift_art,
                aktuelle_schriftgroesse=schrift_groesse,
            )
            if res is not None:
                schrift_art, schrift_groesse = res
                viewer_editor.set_font_settings(schrift_art, schrift_groesse)

        def _suche_oeffnen_ed(_event=None) -> str:
            oeffne_markdown_suche_dialog(dlg, txt, titel="Suchen in Notiz")
            return "break"

        btn_suche_ed.configure(command=_suche_oeffnen_ed)
        dlg.bind("<Control-f>", _suche_oeffnen_ed)
        dlg.bind("<Control-F>", _suche_oeffnen_ed)
        btn_schrift_ed.configure(command=_schrift_einstellen_ed)
        btn_modus.configure(command=_modus_umschalten)

        def _einfuegen(prefix: str, suffix: str = "") -> None:
            viewer_editor.wrap_selection(prefix, suffix)
            _aktualisiere_fenstertitel()

        def _wv_code_einfuegen() -> None:
            if not viewer_editor.is_edit_mode:
                viewer_editor.set_edit_mode(True)
            default_ddmmyy = datetime.now().strftime("%d%m%y")
            eingabe = self._askstring_im_fenster(
                dlg,
                "Wiedervorlage (wv:DDMMYY)",
                "Datum als DDMMYY eingeben (z. B. 201226 für 20.12.2026):",
                initialvalue=default_ddmmyy,
            )
            if not eingabe:
                return
            code_clean = eingabe.strip()
            if not code_clean.lower().startswith("wv:"):
                code_clean = f"wv:{code_clean}"
            if parse_wv_ddmmyy(code_clean) is None:
                messagebox.showwarning(
                    "Ungültiger WV-Code",
                    "Bitte ein gültiges Datum als DDMMYY angeben (z. B. 201226).",
                    parent=dlg,
                )
                return
            _einfuegen(f" {code_clean} " if txt.get("insert - 1c", "insert") not in ("", " ", "\n") else f"{code_clean} ")

        def _vorlage_ergaenzen() -> None:
            if not viewer_editor.is_edit_mode:
                viewer_editor.set_edit_mode(True)
            vorlagen = self.service.notizen_repo.liste_vorlagen()
            gewaehlt = self._vorlage_auswahl_dialog(dlg, vorlagen)
            if gewaehlt is None:
                return
            aktueller_text = viewer_editor.get_markdown()
            akt_obj = getattr(self, "aktuelle_akte", None)
            az_val = str(getattr(akt_obj, "az", "") or "").strip()
            rubrum_val = extrahiere_rubrum_aus_markdown(aktueller_text) or str(getattr(akt_obj, "rubrum", "") or "").strip()
            titel_val = extrahiere_titel_aus_markdown(aktueller_text, akt_pfad.name)
            wv_val = parse_wv_ddmmyy(aktueller_text)
            gerendert = self.service.notizen_repo.wende_vorlage_auf_text(
                gewaehlt,
                az=az_val,
                rubrum=rubrum_val,
                titel=titel_val,
                wv_datum=wv_val,
            )
            txt.insert(tk.INSERT, ("\n" + gerendert.strip() + "\n") if aktueller_text.strip() else gerendert)
            viewer_editor.set_modified(True)
            _aktualisiere_fenstertitel()
            txt.focus_set()

        def _akte_aendern() -> None:
            nonlocal akt_pfad
            inhalt_aktuell = viewer_editor.get_markdown().rstrip("\n") + "\n"
            self.service.notizen_repo.speichere_notiz(akt_pfad, inhalt_aktuell)

            akt_obj = getattr(self, "aktuelle_akte", None)
            start_az = str(getattr(akt_obj, "az", "") or "").strip()
            neue_az = self._askstring_im_fenster(
                dlg,
                "Akte ändern",
                "Neues Aktenzeichen (z. B. 26/00123) oder leer lassen für Sonderordner (_allgemein/_privat):",
                initialvalue=start_az,
            )
            if neue_az is None:
                return

            az_clean = neue_az.strip()
            sonder_ziel = ""
            if not az_clean:
                sonder_wahl = self._askstring_im_fenster(
                    dlg,
                    "Sonderordner wählen",
                    "Ziel-Sonderordner eingeben (_allgemein, _privat oder _Eingang):",
                    initialvalue="_allgemein",
                )
                if sonder_wahl is None:
                    return
                sonder_ziel = sonder_wahl.strip()

            rubrum_val = self._ermittle_rubrum_fuer_az(az_clean) if az_clean else extrahiere_rubrum_aus_markdown(inhalt_aktuell)
            try:
                ziel_pfad = self.service.notizen_repo.notiz_akte_zuordnen(
                    akt_pfad,
                    ziel_az=az_clean,
                    rubrum=rubrum_val,
                    sonder_ordner=sonder_ziel,
                )
            except Exception as exc:
                messagebox.showerror("Akte ändern fehlgeschlagen", str(exc), parent=dlg)
                return

            akt_pfad = ziel_pfad
            viewer_editor.set_modified(False)
            _aktualisiere_fenstertitel()
            self._aktualisiere_dateiliste_falls_aktiv()
            self.aktualisiere_eingang_button()
            self._aktualisiere_fristen_falls_aktiv(
                str(getattr(getattr(self, "aktuelle_akte", None), "az", "") or "")
            )
            if callable(on_saved):
                try:
                    on_saved()
                except Exception:
                    pass
            if hasattr(self, "var_status"):
                self.var_status.set(f"Notiz zugeordnet: {akt_pfad.name}")

        def _neu_ohne_akte_aus_editor() -> None:
            nonlocal akt_pfad, titel_vorgabe
            if viewer_editor.is_modified():
                wahl = messagebox.askyesnocancel(
                    "Ungespeicherte Änderungen",
                    "Aktuelle Notiz vor dem Anlegen einer neuen Notiz speichern?",
                    parent=dlg,
                )
                if wahl is None:
                    return
                if wahl and not speichern():
                    return

            kategorien = self._hole_nicht_akten_kategorien_sicher(include_privat=True)
            neue_pfad = self._neue_notiz_ohne_akte_dialog(dlg, kategorien)
            if neue_pfad is None:
                return

            try:
                neuer_inhalt = neue_pfad.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                neuer_inhalt = neue_pfad.read_text(encoding="cp1252", errors="replace")

            akt_pfad = neue_pfad
            titel_vorgabe = extrahiere_titel_aus_markdown(neuer_inhalt, neue_pfad.name)
            viewer_editor.set_markdown(neuer_inhalt, mark_clean=True)
            viewer_editor.set_edit_mode(True, force=True)
            _aktualisiere_fenstertitel()
            self._aktualisiere_dateiliste_falls_aktiv()
            self.aktualisiere_eingang_button()
            self._aktualisiere_fristen_falls_aktiv(
                str(getattr(getattr(self, "aktuelle_akte", None), "az", "") or "")
            )
            if callable(on_saved):
                try:
                    on_saved()
                except Exception:
                    pass

        def _toc_einfuegen() -> None:
            if viewer_editor.insert_toc(parent_dialog=dlg):
                _aktualisiere_fenstertitel()

        ttk.Button(toolbar, text="# H1", width=6, command=lambda: _einfuegen("# ", "")).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="## H2", width=6, command=lambda: _einfuegen("## ", "")).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Fett", width=6, command=lambda: _einfuegen("**", "**")).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Kursiv", width=7, command=lambda: _einfuegen("*", "*")).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Liste", width=6, command=lambda: _einfuegen("- ", "")).pack(side=tk.LEFT, padx=2)
        btn_toc = ttk.Button(toolbar, text="TOC", width=5, command=_toc_einfuegen)
        btn_toc.pack(side=tk.LEFT, padx=2)
        _attach_hover_tooltip(btn_toc, "Inhaltsverzeichnis (Inhalt) aus Überschriften einfügen")
        ttk.Button(toolbar, text="WV (wv:DDMMYY)", command=_wv_code_einfuegen).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Vorlage einfügen", command=_vorlage_ergaenzen).pack(side=tk.LEFT, padx=2)

        def _umbenennen_im_editor() -> None:
            nonlocal akt_pfad, titel_vorgabe
            if viewer_editor.is_modified():
                wahl = messagebox.askyesnocancel(
                    "Ungespeicherte Änderungen",
                    "Notiz vor dem Umbenennen speichern?",
                    parent=dlg,
                )
                if wahl is None:
                    return
                if wahl and not speichern():
                    return
            akt_obj = getattr(self, "aktuelle_akte", None)
            az_val = str(getattr(akt_obj, "az", "") or "").strip()
            ist_akte_md = False
            try:
                notes_dir = self.service.notizen_repo.notes_root(abgelegt=False).resolve()
                rel_p = akt_pfad.resolve().relative_to(notes_dir)
                ist_akte_md = _fallback_ist_akten_rel_pfad(rel_p.parts)
            except Exception:
                ist_akte_md = bool(az_val)
            neu_pfad = self._umbenennen_notiz_dialog(
                dlg,
                akt_pfad,
                ist_akten_notiz=ist_akte_md,
                az_hinweis=az_val,
            )
            if neu_pfad is None:
                return
            akt_pfad = neu_pfad
            titel_vorgabe = neu_pfad.stem
            _aktualisiere_fenstertitel()
            if callable(on_saved):
                try:
                    on_saved()
                except Exception:
                    pass

        ttk.Button(toolbar, text="Umbenennen", command=_umbenennen_im_editor).pack(side=tk.LEFT, padx=(8, 2))
        ttk.Button(toolbar, text="Akte ändern", command=_akte_aendern).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Neue Notiz (ohne Akte)", command=_neu_ohne_akte_aus_editor).pack(side=tk.LEFT, padx=2)

        def speichern(_event=None) -> bool:
            inhalt_neu = viewer_editor.get_markdown().rstrip("\n") + "\n"
            try:
                self.service.notizen_repo.speichere_notiz(akt_pfad, inhalt_neu)
            except OSError as exc:
                messagebox.showerror(
                    "Fehler beim Speichern",
                    f"Die Notiz '{akt_pfad.name}' konnte nicht gespeichert werden:\n{exc}",
                    parent=dlg,
                )
                return False
            viewer_editor.set_modified(False)
            if viewer_editor.is_edit_mode:
                viewer_editor.set_edit_mode(False)
            else:
                viewer_editor.set_markdown(inhalt_neu, mark_clean=True)
            _aktualisiere_fenstertitel()
            self._aktualisiere_dateiliste_falls_aktiv()
            self.aktualisiere_eingang_button()
            self._aktualisiere_fristen_falls_aktiv(
                str(getattr(getattr(self, "aktuelle_akte", None), "az", "") or "")
            )
            if callable(on_saved):
                try:
                    on_saved()
                except Exception:
                    pass
            if hasattr(self, "var_status"):
                self.var_status.set(f"Notiz gespeichert: {akt_pfad.name}")
            return True

        def _final_destroy() -> None:
            try:
                dlg.destroy()
            finally:
                if callable(on_closed):
                    try:
                        on_closed()
                    except Exception:
                        pass

        def speichern_und_schliessen(_event=None) -> str:
            if speichern():
                _final_destroy()
            return "break"

        def schliessen() -> None:
            if viewer_editor.is_modified():
                wahl = messagebox.askyesnocancel(
                    "Ungespeicherte Änderungen",
                    "Sollen die Änderungen an der Notiz gespeichert werden?",
                    parent=dlg,
                )
                if wahl is None:
                    return
                if wahl and not speichern():
                    return
            _final_destroy()

        def _drucken(_event=None) -> str:
            inhalt_druck = viewer_editor.get_markdown()
            druck_titel = titel_vorgabe or extrahiere_titel_aus_markdown(inhalt_druck, akt_pfad.name)
            if drucke_markdown_dokument(
                inhalt_druck,
                titel=druck_titel,
                parent=dlg,
                schriftart=schrift_art,
                schriftgroesse_pt=max(10, schrift_groesse),
            ):
                if hasattr(self, "var_status"):
                    self.var_status.set(f"Notiz gedruckt: {akt_pfad.name}")
            return "break"

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        btn_save = ttk.Button(btns, text="Speichern (Alt+S)", command=speichern)
        btn_save.pack(side=tk.LEFT, padx=(0, 6))
        _attach_hover_tooltip(btn_save, "Notiz speichern und weiter bearbeiten")
        btn_ok_close = ttk.Button(btns, text="OK (Strg+S)", command=speichern_und_schliessen)
        btn_ok_close.pack(side=tk.LEFT, padx=(0, 6))
        _attach_hover_tooltip(btn_ok_close, "Notiz speichern und schließen")
        ttk.Button(btns, text="Drucken", command=_drucken).pack(side=tk.LEFT)
        ttk.Button(btns, text="Schließen", command=schliessen).pack(side=tk.RIGHT)

        dlg.bind("<Control-e>", _modus_umschalten)
        dlg.bind("<Control-E>", _modus_umschalten)
        dlg.bind("<Control-p>", _drucken)
        dlg.bind("<Control-P>", _drucken)
        dlg.bind("<Alt-s>", lambda _e: (speichern(), "break")[1])
        dlg.bind("<Alt-S>", lambda _e: (speichern(), "break")[1])
        txt.bind("<Alt-s>", lambda _e: (speichern(), "break")[1])
        txt.bind("<Alt-S>", lambda _e: (speichern(), "break")[1])
        dlg.bind("<Control-s>", speichern_und_schliessen)
        dlg.bind("<Control-S>", speichern_und_schliessen)
        txt.bind("<Control-s>", speichern_und_schliessen)
        txt.bind("<Control-S>", speichern_und_schliessen)
        dlg.bind("<Escape>", lambda _e: schliessen())
        dlg.protocol("WM_DELETE_WINDOW", schliessen)
        _on_mode_change(viewer_editor.is_edit_mode)
        try:
            dlg.update_idletasks()
            dlg.deiconify()
            dlg.lift()
            if viewer_editor.is_edit_mode:
                txt.focus_force()
            else:
                dlg.focus_force()
        except tk.TclError:
            pass
        return dlg

    def dialog_notiz_erstellen(self) -> None:
        if self.aktuelle_akte is None:
            return
        if self.aktuelle_akte.ist_abgelegt:
            messagebox.showwarning(
                "Akte abgelegt",
                "Bei abgelegten Akten können keine neuen Notizen erstellt werden.",
                parent=self.root,
            )
            return
        titel = self._frage_text("Neue Notiz erstellen", "Titel der Notiz:", initial="Aktennotiz")
        if titel is None or not titel.strip():
            return

        vorlagen = self.service.notizen_repo.liste_vorlagen()
        vorlage_pfad: Path | None = None
        if vorlagen and messagebox.askyesno(
            "Vorlage verwenden",
            "Soll eine Notizvorlage mit Platzhaltern aus _vorlagen angewendet werden?",
            parent=self.root,
        ):
            vorlage_pfad = self._vorlage_auswahl_dialog(self.root, vorlagen)

        self._stelle_notizen_pg_connector_sicher()
        pfad = self.service.notizen_repo.erstelle_notiz(
            az=self.aktuelle_akte.az,
            titel=titel.strip(),
            inhalt="",
            rubrum=self.aktuelle_akte.rubrum,
            vorlage_pfad=vorlage_pfad,
            wv_datum=None,
        )
        self._aktualisiere_dateiliste_falls_aktiv()
        self.aktualisiere_eingang_button()
        az_cur = self.aktuelle_akte.az
        self.oeffne_markdown_editor(
            pfad,
            titel_vorgabe=titel.strip(),
            on_saved=lambda a=az_cur: self._aktualisiere_fristen_falls_aktiv(a),
            start_im_bearbeiten_modus=True,
        )

    def _finde_existierenden_kategorie_ordner(self, kategorie: str) -> Path | None:
        """Sucht den realen Unterordner zur Kategorie (inkl. Case-Insensitive- und Notizpfad-Fallback)."""
        nrepo = self.service.notizen_repo
        nrepo.ensure_sonder_ordner()
        root = nrepo.notes_root(abgelegt=False)
        kandidat = self._kategorie_zu_unterordner_pfad(kategorie)
        if kandidat.exists() and kandidat.is_dir():
            return kandidat

        kat_low = (kategorie or "").strip().replace("\\", "/").lower()
        for n in self._hole_aktenlose_notizen_sicher(include_privat=True):
            n_kat = str(getattr(n, "kategorie", "") or "").strip().replace("\\", "/").lower()
            if n_kat == kat_low and n.pfad.parent.exists() and n.pfad.parent.is_dir():
                return n.pfad.parent

        raw = (kategorie or "").strip().replace("\\", "/")
        teile = [p.strip() for p in raw.split("/") if p.strip()]
        if not teile or not root.exists():
            return None
        cur = root
        for idx, part in enumerate(teile):
            part_low = part.lower()
            candidates = [part]
            if idx == 0 and not part.startswith("_"):
                candidates.append("_" + part)
            matched: Path | None = None
            try:
                for entry in cur.iterdir():
                    if not entry.is_dir():
                        continue
                    el = entry.name.lower()
                    if el in {c.lower() for c in candidates} or el.lstrip("_") == part_low.lstrip("_"):
                        matched = entry
                        break
            except OSError:
                return None
            if matched is None:
                return None
            cur = matched
        return cur if cur.is_dir() else None

    def _kategorie_zu_unterordner_pfad(self, kategorie: str) -> Path:
        nrepo = self.service.notizen_repo
        nrepo.ensure_sonder_ordner()
        root = nrepo.notes_root(abgelegt=False)
        raw = (kategorie or "").strip().replace("\\", "/")
        if not raw or raw.lower() in ("alle", "allgemein", "_allgemein"):
            return root / "_allgemein"
        teile = [p.strip() for p in raw.split("/") if p.strip()]
        erste = teile[0]
        if not erste.startswith("_"):
            erste = {
                "eingang": "_Eingang",
                "allgemein": "_allgemein",
                "privat": "_privat",
                "verworfen": "_verworfen",
                "vorlagen": "_vorlagen",
            }.get(erste.lower(), erste)
        return root / Path(erste, *teile[1:])

    def _lade_notizen_ui_geometrie(self) -> tuple[str, int | None]:
        siu = getattr(self, "siu", None)
        if siu is None:
            return ("940x620", None)
        try:
            from si_core import get_ini_ci, read_ini_safe

            cp = read_ini_safe(siu.lokal_siu_path)
            geom = get_ini_ci(cp, "NotizenVerwaltung", "Geometrie", "").strip()
            if not geom:
                geom = get_ini_ci(cp, "Aktess", "NotizenVerwaltungGeometrie", "").strip()
            sash_raw = get_ini_ci(cp, "NotizenVerwaltung", "VorschauHoehe", "").strip()
            sash_val: int | None = None
            if sash_raw:
                sash_val = max(70, int(float(sash_raw.replace(",", "."))))
            return (geom or "940x620", sash_val)
        except Exception:
            return ("940x620", None)

    def _speichere_notizen_ui_geometrie(self, dlg: tk.Toplevel, sash_y: int | None = None) -> None:
        siu = getattr(self, "siu", None)
        if siu is None or not dlg.winfo_exists():
            return
        try:
            from si_core import read_ini_safe, write_ini_cp1252

            dlg.update_idletasks()
            geom = dlg.geometry()
            cp = read_ini_safe(siu.lokal_siu_path)
            if not cp.has_section("NotizenVerwaltung"):
                cp.add_section("NotizenVerwaltung")
            cp.set("NotizenVerwaltung", "Geometrie", geom)
            if sash_y is not None and sash_y >= 70:
                cp.set("NotizenVerwaltung", "VorschauHoehe", str(int(sash_y)))
            write_ini_cp1252(siu.lokal_siu_path, cp)
        except Exception:
            pass

    def dialog_notizen_uebersicht(self) -> None:
        """
        Notizen-Editordialog (Datei -> Notizen / Strg+M): Listet Notizen außerhalb von Aktenordnern
        sowie bei aktiver Volltextsuche alle Notizen (inkl. Aktennotizen via PostgreSQL-GIN-Index
        mit automatischer Wildcard-/Präfix-Übersetzung), mit Kategorie-Auswahl/-Verwaltung,
        Zuordnung zu einer Akte, Wiedervorlage, Bearbeiten (Strg+E), Löschen sowie persistierter
        Fenstergröße/-position und Teilung.
        """
        bestehend = getattr(self, "_notizen_uebersicht_win", None)
        if bestehend is not None:
            try:
                if bestehend.winfo_exists():
                    if str(bestehend.state()) == "iconic":
                        bestehend.deiconify()
                    bestehend.lift()
                    bestehend.focus_force()
                    return
            except tk.TclError:
                pass
            setattr(self, "_notizen_uebersicht_win", None)

        self._stelle_notizen_pg_connector_sicher()
        nrepo = self.service.notizen_repo
        nrepo.ensure_sonder_ordner()
        alle_notizen: list[AktenNotiz] = self._hole_aktenlose_notizen_sicher(include_privat=True)
        sichtbare_notizen: list[AktenNotiz] = []

        dlg = tk.Toplevel(self.root)
        _wende_notiz_icon_an(dlg, self.root)
        dlg.title("Notizen & Volltextsuche")
        setattr(self, "_notizen_uebersicht_win", dlg)

        gespeicherte_geom, gespeicherte_vorschau_h = self._lade_notizen_ui_geometrie()
        if "+" in gespeicherte_geom or "-" in gespeicherte_geom:
            try:
                dlg.geometry(gespeicherte_geom)
            except tk.TclError:
                _zentriere_dialog_im_fenster(dlg, self.root, 960, 640)
        else:
            _zentriere_dialog_im_fenster(dlg, self.root, 960, 640)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(2, weight=1)

        kat_bar = ttk.Frame(frm)
        kat_bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))

        v_kat_filter = tk.StringVar(value="Alle")
        ttk.Label(kat_bar, text="Kategorie:").pack(side=tk.LEFT, padx=(0, 4))
        cb_kat_filter = ttk.Combobox(kat_bar, textvariable=v_kat_filter, state="readonly", width=26)
        cb_kat_filter.pack(side=tk.LEFT, padx=(0, 8))

        such_bar = ttk.Frame(frm)
        such_bar.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        such_bar.columnconfigure(1, weight=1)

        v_volltext_suche = tk.StringVar(value="")
        v_suche_inkl_abgelegt = tk.BooleanVar(value=False)
        v_suche_info = tk.StringVar(value="")

        ttk.Label(such_bar, text="Volltextsuche:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ent_suche = ttk.Entry(such_bar, textvariable=v_volltext_suche)
        ent_suche.grid(row=0, column=1, sticky="ew", padx=(0, 6))
        _attach_hover_tooltip(
            ent_suche,
            "Volltextsuche über alle Notizen (inkl. Aktennotizen). Wildcards wie '*' (z. B. Kündig*) werden automatisch in PostgreSQL-Präfixsuchen (':*') übersetzt.",
        )

        btn_suche_start = ttk.Button(such_bar, text="Suchen", width=8)
        btn_suche_start.grid(row=0, column=2, padx=(0, 4))
        _attach_hover_tooltip(btn_suche_start, "Volltextsuche ausführen (Enter)")

        btn_suche_reset = ttk.Button(such_bar, text="✕", width=3)
        btn_suche_reset.grid(row=0, column=3, padx=(0, 6))
        _attach_hover_tooltip(btn_suche_reset, "Suchbegriff löschen und Standardansicht zeigen")

        chk_abg = ttk.Checkbutton(
            such_bar,
            text="inkl. abgelegte Akten",
            variable=v_suche_inkl_abgelegt,
        )
        chk_abg.grid(row=0, column=4, padx=(0, 6))

        btn_pg_index = ttk.Button(such_bar, text="PG-Index", width=9)
        btn_pg_index.grid(row=0, column=5)
        _attach_hover_tooltip(btn_pg_index, "PostgreSQL-Volltextindex (GIN) für alle Notizen manuell anlegen/aktualisieren")

        v_pg_status = tk.StringVar(value="")
        lbl_pg_status = ttk.Label(such_bar, textvariable=v_pg_status, foreground="#1d4ed8")
        lbl_pg_status.grid(row=0, column=6, sticky="e", padx=(8, 0))

        lbl_suche_info = ttk.Label(such_bar, textvariable=v_suche_info, foreground="#334155")
        lbl_suche_info.grid(row=1, column=0, columnspan=7, sticky="w", pady=(3, 0))

        def _ermittle_alle_kategorien_liste() -> list[str]:
            cats = self._hole_nicht_akten_kategorien_sicher(include_privat=True)
            for n in alle_notizen:
                k = str(getattr(n, "kategorie", "") or "").strip()
                if k and not k.lower().startswith("akte ") and k not in cats:
                    cats.append(k)
            return sorted(set(cats), key=lambda s: s.lower())

        def _ermittle_hauptkategorien_liste() -> list[str]:
            haupt: set[str] = set()
            for k in _ermittle_alle_kategorien_liste():
                top = k.split("/", 1)[0].strip()
                if top:
                    haupt.add(top)
            return sorted(haupt, key=lambda s: s.lower())

        def _ermittle_unterkategorien_fuer(basis_kat: str) -> list[str]:
            b = (basis_kat or "").strip()
            if not b or b == "Alle":
                return []
            prefix = b.lower() + "/"
            subs: list[str] = []
            for k in _ermittle_alle_kategorien_liste():
                if k.lower().startswith(prefix):
                    subs.append(k)
            return sorted(set(subs), key=lambda s: s.lower())

        def _aktualisiere_kat_combobox() -> None:
            haupt = _ermittle_hauptkategorien_liste()
            akt = v_kat_filter.get().strip()
            if not akt or akt == "Alle":
                cb_kat_filter["values"] = ["Alle"] + haupt
                v_kat_filter.set("Alle")
                return
            top_akt = akt.split("/", 1)[0].strip()
            subs = _ermittle_unterkategorien_fuer(top_akt)
            werte = ["Alle"] + haupt + [s for s in subs if s not in haupt]
            cb_kat_filter["values"] = werte
            if akt not in werte:
                v_kat_filter.set("Alle")

        split_pane = ttk.PanedWindow(frm, orient=tk.VERTICAL)
        split_pane.grid(row=2, column=0, sticky="nsew")

        list_frm = ttk.Frame(split_pane)
        list_frm.columnconfigure(0, weight=1)
        list_frm.rowconfigure(0, weight=1)

        cols = ("kategorie", "titel", "wv", "dateiname", "kb")
        tree = ttk.Treeview(list_frm, columns=cols, show="headings", selectmode="browse", height=10)
        tree.heading("kategorie", text="Kategorie / Akte")
        tree.heading("titel", text="Titel")
        tree.heading("wv", text="Wiedervorlage")
        tree.heading("dateiname", text="Dateiname")
        tree.heading("kb", text="KB")
        tree.column("kategorie", width=190, anchor="w")
        tree.column("titel", width=280, anchor="w")
        tree.column("wv", width=110, anchor="w")
        tree.column("dateiname", width=275, anchor="w")
        tree.column("kb", width=55, anchor="e")

        sb_list = ttk.Scrollbar(list_frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb_list.set)
        tree.grid(row=0, column=0, sticky="nsew")
        sb_list.grid(row=0, column=1, sticky="ns")

        def_fam = str(getattr(getattr(self, "cfg", None), "schriftart", "Segoe UI") or "Segoe UI")
        def_sz = int(getattr(getattr(self, "cfg", None), "schriftgroesse", 10) or 10)
        schrift_art, schrift_groesse = lade_markdown_schrift_einstellungen(
            default_schriftart=def_fam,
            default_schriftgroesse=def_sz,
        )

        vorschau_frm = ttk.LabelFrame(split_pane, text="Vorschau (Größe über Trennlinie variabel)", padding=4)
        vorschau_frm.columnconfigure(0, weight=1)
        vorschau_frm.rowconfigure(0, weight=1)

        txt_vorschau = tk.Text(
            vorschau_frm,
            wrap="word",
            height=9,
            font=(schrift_art, schrift_groesse),
            background="#fefce8",
            state="disabled",
            padx=8,
            pady=6,
        )
        sb_vorschau = ttk.Scrollbar(vorschau_frm, orient=tk.VERTICAL, command=txt_vorschau.yview)
        txt_vorschau.configure(yscrollcommand=sb_vorschau.set)
        txt_vorschau.grid(row=0, column=0, sticky="nsew")
        sb_vorschau.grid(row=0, column=1, sticky="ns")

        split_pane.add(list_frm, weight=3)
        split_pane.add(vorschau_frm, weight=2)

        akt_az = self.aktuelle_akte.az if getattr(self, "aktuelle_akte", None) else ""
        v_ziel_az = tk.StringVar(value=akt_az)
        v_wv_ddmmyy = tk.StringVar(value="")

        aktionen_frm = _FlowButtonBar(frm, gap_x=4, gap_y=4)
        aktionen_frm.grid(row=3, column=0, sticky="ew", pady=(8, 8))

        def _aktuelle_notiz() -> AktenNotiz | None:
            sel = tree.selection()
            if not sel:
                return None
            try:
                idx = int(sel[0])
            except ValueError:
                return None
            if 0 <= idx < len(sichtbare_notizen):
                return sichtbare_notizen[idx]
            return None

        vorschau_job: list[str | None] = [None]

        def _rendere_vorschau_fuer(n: AktenNotiz) -> None:
            vorschau_job[0] = None
            if not txt_vorschau.winfo_exists():
                return
            inhalt_txt = n.inhalt
            if not inhalt_txt and n.pfad.exists():
                try:
                    size_b = n.pfad.stat().st_size
                except OSError:
                    size_b = 0
                if size_b > 500 * 1024:
                    txt_vorschau.configure(state="normal")
                    txt_vorschau.delete("1.0", tk.END)
                    txt_vorschau.insert(
                        tk.END,
                        f"Große Notiz ({size_b / (1024 * 1024):.1f} MB) – Vorschau aus Performancegründen pausiert.\n"
                        "Zum Lesen/Bearbeiten bitte 'Bearbeiten' verwenden.",
                    )
                    txt_vorschau.configure(state="disabled")
                    return
                try:
                    inhalt_txt = n.pfad.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    inhalt_txt = ""
            rendere_markdown_in_tk_text(
                txt_vorschau,
                inhalt_txt,
                schriftart=schrift_art,
                schriftgroesse=schrift_groesse,
                disable_after=True,
            )

        def _on_auswahl(_event=None) -> None:
            n = _aktuelle_notiz()
            if n is None:
                v_wv_ddmmyy.set("")
                return
            if vorschau_job[0] is not None:
                try:
                    dlg.after_cancel(vorschau_job[0])
                except tk.TclError:
                    pass
                vorschau_job[0] = None
            try:
                vorschau_job[0] = dlg.after(90, lambda item=n: _rendere_vorschau_fuer(item))
            except tk.TclError:
                _rendere_vorschau_fuer(n)
            if n.wv_datum is not None:
                v_wv_ddmmyy.set(n.wv_datum.strftime("%d%m%y"))
            else:
                v_wv_ddmmyy.set("")
            if n.az:
                v_ziel_az.set(n.az)
            else:
                sugg = nrepo.schlage_az_aus_notiz_vor(n)
                if sugg:
                    v_ziel_az.set(sugg)
                elif akt_az and not v_ziel_az.get().strip():
                    v_ziel_az.set(akt_az)

        def _befuelle_tree(select_idx: int = 0) -> None:
            tree.delete(*tree.get_children())
            for i, n in enumerate(sichtbare_notizen):
                wv_txt = n.wv_datum.strftime("%d.%m.%Y") if n.wv_datum else ""
                kat_txt = str(getattr(n, "kategorie", "") or (f"Akte {n.az}" if n.az else "Allgemein"))
                tree.insert(
                    "",
                    tk.END,
                    iid=str(i),
                    values=(kat_txt, n.titel, wv_txt, n.dateiname, n.groesse_kb),
                )
            if sichtbare_notizen:
                idx_sel = max(0, min(select_idx, len(sichtbare_notizen) - 1))
                tree.selection_set(str(idx_sel))
                tree.focus(str(idx_sel))
                _on_auswahl()
            else:
                txt_vorschau.configure(state="normal")
                txt_vorschau.delete("1.0", tk.END)
                txt_vorschau.configure(state="disabled")
                v_wv_ddmmyy.set("")

        def _filter_und_rendern(select_idx: int = 0) -> None:
            nonlocal sichtbare_notizen
            such_raw = v_volltext_suche.get().strip()
            kat_sel = v_kat_filter.get().strip()

            if such_raw and hasattr(nrepo, "suche_notizen_volltext"):
                treffer, quelle = nrepo.suche_notizen_volltext(
                    such_raw,
                    nur_aktenlose=False,
                    include_privat=True,
                    include_abgelegt=bool(v_suche_inkl_abgelegt.get()),
                    kategorie_filter="" if kat_sel in ("", "Alle") else kat_sel,
                    limit=300,
                )
                sichtbare_notizen = treffer
                ts_q = suchbegriff_zu_pg_tsquery(such_raw, auto_prefix=True)
                quelle_lbl = "PostgreSQL-GIN" if quelle == "postgres" else "Dateisystem-Fallback"
                ts_hinweis = f" | tsquery: {ts_q}" if (quelle == "postgres" and ts_q) else ""
                v_suche_info.set(f"{len(treffer)} Treffer über alle Notizen ({quelle_lbl}{ts_hinweis})")
                _befuelle_tree(select_idx=select_idx)
                return

            v_suche_info.set("")
            if not kat_sel or kat_sel == "Alle":
                sichtbare_notizen = list(alle_notizen)
            else:
                kat_low = kat_sel.lower()
                prefix_low = kat_low + "/"
                direkt: list[AktenNotiz] = []
                unter: list[AktenNotiz] = []
                for n in alle_notizen:
                    n_kat = str(getattr(n, "kategorie", "") or "Allgemein")
                    n_kat_low = n_kat.lower()
                    if n_kat_low == kat_low:
                        direkt.append(n)
                    elif n_kat_low.startswith(prefix_low):
                        unter.append(n)
                unter.sort(
                    key=lambda n: (
                        str(getattr(n, "kategorie", "") or "Allgemein").lower(),
                        -n.mtime_ts,
                        n.dateiname.lower(),
                    )
                )
                sichtbare_notizen = direkt + unter
            _befuelle_tree(select_idx=select_idx)

        def _liste_neu_laden(select_idx: int = 0) -> None:
            nonlocal alle_notizen
            alle_notizen = self._hole_aktenlose_notizen_sicher(include_privat=True)
            _aktualisiere_kat_combobox()
            _filter_und_rendern(select_idx=select_idx)
            self.aktualisiere_eingang_button()

        def _pg_index_neu_aufbauen() -> None:
            self._stelle_notizen_pg_connector_sicher()
            if not hasattr(nrepo, "baue_postgres_suchindex_neu"):
                messagebox.showinfo("Nicht verfügbar", "PostgreSQL-Volltextindex wird von diesem Repository nicht unterstützt.", parent=dlg)
                return
            btn_pg_index.configure(state="disabled")
            v_pg_status.set("⏳ PG-Index wird aufgebaut…")
            v_suche_info.set("PG-Index wird aufgebaut – bitte warten…")
            if hasattr(self, "var_status"):
                self.var_status.set("PG-Index wird aufgebaut…")
            try:
                dlg.configure(cursor="watch")
                dlg.update_idletasks()
                dlg.update()
            except Exception:
                pass
            try:
                res = nrepo.baue_postgres_suchindex_neu(
                    include_abgelegt=bool(v_suche_inkl_abgelegt.get()),
                    include_privat=True,
                )
            finally:
                try:
                    if dlg.winfo_exists():
                        dlg.configure(cursor="")
                except Exception:
                    pass
                try:
                    if btn_pg_index.winfo_exists():
                        btn_pg_index.configure(state="normal")
                except Exception:
                    pass

            if res.get("ok"):
                hinweis_txt = str(res.get("hinweis") or "PostgreSQL-Index aktualisiert.")
                v_pg_status.set("✓ PG-Index aktuell")
                v_suche_info.set(hinweis_txt)
                if hasattr(self, "var_status"):
                    self.var_status.set(hinweis_txt)
                if v_volltext_suche.get().strip():
                    _filter_und_rendern()
            else:
                err_txt = str(res.get("hinweis", "Unbekannter Fehler"))
                v_pg_status.set("⚠ PG-Index Fehler")
                messagebox.showwarning(
                    "PostgreSQL-Index",
                    f"Index konnte nicht in PostgreSQL erstellt werden:\n{err_txt}",
                    parent=dlg,
                )

        def _suche_zuruecksetzen() -> None:
            v_volltext_suche.set("")
            _filter_und_rendern(0)
            ent_suche.focus_set()

        btn_suche_start.configure(command=lambda: _filter_und_rendern(0))
        btn_suche_reset.configure(command=_suche_zuruecksetzen)
        btn_pg_index.configure(command=_pg_index_neu_aufbauen)
        chk_abg.configure(command=lambda: _filter_und_rendern(0) if v_volltext_suche.get().strip() else None)
        ent_suche.bind("<Return>", lambda _e: (_filter_und_rendern(0), "break")[1])

        def _neue_kategorie() -> None:
            name = self._askstring_im_fenster(
                dlg,
                "Neue Kategorie / Unterordner",
                "Name der Kategorie (z. B. Mandanten/Info oder Steuer):",
            )
            if not name or not name.strip():
                return
            ziel_dir = self._kategorie_zu_unterordner_pfad(name.strip())
            try:
                ziel_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                messagebox.showerror("Kategorie anlegen fehlgeschlagen", str(exc), parent=dlg)
                return
            _aktualisiere_kat_combobox()
            cats = _ermittle_alle_kategorien_liste()
            k_label = _fallback_kategorie_aus_ordner_teilen(
                ziel_dir.relative_to(nrepo.notes_root(abgelegt=False)).parts
            )
            if k_label in cats:
                v_kat_filter.set(k_label)
            _filter_und_rendern()

        def _kategorie_umbenennen() -> None:
            kat_alt = v_kat_filter.get().strip()
            if not kat_alt or kat_alt == "Alle":
                messagebox.showinfo("Kategorie wählen", "Bitte zuerst eine konkrete Kategorie auswählen.", parent=dlg)
                return
            alt_dir = self._finde_existierenden_kategorie_ordner(kat_alt)
            if alt_dir is None or not alt_dir.exists() or not alt_dir.is_dir():
                fallback_pfad = self._kategorie_zu_unterordner_pfad(kat_alt)
                messagebox.showwarning("Ordner nicht gefunden", f"Ordner '{fallback_pfad}' existiert nicht.", parent=dlg)
                return
            neu_name = self._askstring_im_fenster(
                dlg,
                "Kategorie umbenennen",
                f"Neuer Name für '{kat_alt}':",
                initialvalue=kat_alt,
            )
            if not neu_name or not neu_name.strip():
                return
            neu_dir = self._kategorie_zu_unterordner_pfad(neu_name.strip())
            if neu_dir == alt_dir:
                return
            if neu_dir.exists():
                messagebox.showwarning("Bereits vorhanden", f"Zielordner '{neu_dir}' existiert bereits.", parent=dlg)
                return
            try:
                neu_dir.parent.mkdir(parents=True, exist_ok=True)
                alt_dir.rename(neu_dir)
            except OSError as exc:
                messagebox.showerror("Umbenennen fehlgeschlagen", str(exc), parent=dlg)
                return
            v_kat_filter.set("Alle")
            _liste_neu_laden()

        def _notiz_in_kategorie_verschieben() -> None:
            n = _aktuelle_notiz()
            if n is None:
                messagebox.showinfo("Keine Notiz", "Bitte zuerst eine Notiz auswählen.", parent=dlg)
                return
            cats = _ermittle_alle_kategorien_liste()
            if not cats:
                cats = ["Allgemein", "Privat", "Eingang"]

            pick_dlg = tk.Toplevel(dlg)
            _wende_notiz_icon_an(pick_dlg, dlg)
            pick_dlg.title("Notiz in Kategorie verschieben")
            pick_dlg.transient(dlg)
            pick_dlg.grab_set()
            _zentriere_dialog_im_fenster(pick_dlg, dlg, 380, 140)
            pf = ttk.Frame(pick_dlg, padding=12)
            pf.pack(fill=tk.BOTH, expand=True)
            pf.columnconfigure(1, weight=1)
            v_ziel_kat = tk.StringVar(value=cats[0])
            ttk.Label(pf, text="Ziel-Kategorie:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=(0, 12))
            ttk.Combobox(pf, textvariable=v_ziel_kat, values=cats).grid(row=0, column=1, sticky="ew", pady=(0, 12))

            ok_flag = [False]

            def _ok(_e=None) -> None:
                ok_flag[0] = True
                pick_dlg.destroy()

            bf = ttk.Frame(pf)
            bf.grid(row=1, column=0, columnspan=2, sticky="ew")
            ttk.Button(bf, text="Verschieben", command=_ok).pack(side=tk.LEFT)
            ttk.Button(bf, text="Abbrechen", command=pick_dlg.destroy).pack(side=tk.RIGHT)
            pick_dlg.bind("<Return>", _ok)
            pick_dlg.bind("<Escape>", lambda _e: pick_dlg.destroy())
            pick_dlg.wait_window()
            if not ok_flag[0]:
                return

            ziel_dir = self._kategorie_zu_unterordner_pfad(v_ziel_kat.get().strip())
            try:
                ziel_dir.mkdir(parents=True, exist_ok=True)
                ziel_pfad = nrepo._naechster_freier_pfad(ziel_dir, n.pfad.stem)
                if hasattr(nrepo, "entferne_notiz_aus_pg_index"):
                    nrepo.entferne_notiz_aus_pg_index(n.pfad)
                n.pfad.replace(ziel_pfad)
                if hasattr(nrepo, "indexiere_einzelne_notiz_pg"):
                    nrepo.indexiere_einzelne_notiz_pg(ziel_pfad)
            except Exception as exc:
                messagebox.showerror("Verschieben fehlgeschlagen", str(exc), parent=dlg)
                return
            _liste_neu_laden()

        def _schrift_einstellen_ueb() -> None:
            nonlocal schrift_art, schrift_groesse
            res = oeffne_markdown_schrift_dialog(
                dlg,
                aktuelle_schriftart=schrift_art,
                aktuelle_schriftgroesse=schrift_groesse,
            )
            if res is not None:
                schrift_art, schrift_groesse = res
                txt_vorschau.configure(font=(schrift_art, schrift_groesse))
                _on_auswahl()

        ttk.Button(kat_bar, text="+ Kategorie", command=_neue_kategorie).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(kat_bar, text="Umbenennen", command=_kategorie_umbenennen).pack(side=tk.LEFT, padx=(0, 4))
        btn_kat_move = ttk.Button(kat_bar, text="Notiz → Kategorie", command=_notiz_in_kategorie_verschieben)
        btn_kat_move.pack(side=tk.LEFT)
        _attach_hover_tooltip(btn_kat_move, "Notiz in eine andere Kategorie verschieben")
        btn_schrift_ueb = ttk.Button(kat_bar, text="⚙", width=3, command=_schrift_einstellen_ueb)
        btn_schrift_ueb.pack(side=tk.RIGHT)
        _attach_hover_tooltip(btn_schrift_ueb, "Schriftart & Schriftgröße für Markdown-Anzeigen einstellen")

        def _on_kat_ausgewaehlt(_e=None) -> None:
            akt = v_kat_filter.get().strip()
            if akt and akt != "Alle":
                top_akt = akt.split("/", 1)[0].strip()
                subs = _ermittle_unterkategorien_fuer(top_akt)
                if subs:
                    haupt = _ermittle_hauptkategorien_liste()
                    werte = ["Alle"] + haupt + [s for s in subs if s not in haupt]
                    cb_kat_filter["values"] = werte
            _filter_und_rendern()

        cb_kat_filter.bind("<<ComboboxSelected>>", _on_kat_ausgewaehlt)

        def _neu_erstellen() -> None:
            cats = _ermittle_alle_kategorien_liste()
            akt_kat_filter = v_kat_filter.get().strip()
            vorgabe_kat = akt_kat_filter if (akt_kat_filter and akt_kat_filter != "Alle") else ""
            neue_pfad = self._neue_notiz_ohne_akte_dialog(dlg, cats, default_kategorie=vorgabe_kat)
            if neue_pfad is None:
                return
            _liste_neu_laden()
            for idx_n, n_item in enumerate(sichtbare_notizen):
                if n_item.pfad == neue_pfad:
                    tree.selection_set(str(idx_n))
                    tree.focus(str(idx_n))
                    tree.see(str(idx_n))
                    _on_auswahl()
                    break
            on_ed_open = getattr(self, "_on_standalone_editor_opened", None)
            on_ed_close = getattr(self, "_on_standalone_editor_closed", None)
            ed_win = self.oeffne_markdown_editor(
                neue_pfad,
                titel_vorgabe=neue_pfad.stem,
                on_saved=None,
                start_im_bearbeiten_modus=True,
                entkoppelt=True,
                on_closed=on_ed_close,
            )
            if callable(on_ed_open) and ed_win is not None:
                on_ed_open(ed_win)
            _schliessen()

        def _bearbeiten(start_edit: bool = True) -> None:
            n = _aktuelle_notiz()
            if n is None:
                messagebox.showinfo("Keine Notiz", "Bitte zuerst eine Notiz auswählen.", parent=dlg)
                return
            on_ed_open = getattr(self, "_on_standalone_editor_opened", None)
            on_ed_close = getattr(self, "_on_standalone_editor_closed", None)
            ed_win = self.oeffne_markdown_editor(
                n.pfad,
                titel_vorgabe=n.titel,
                on_saved=None,
                start_im_bearbeiten_modus=start_edit,
                entkoppelt=True,
                on_closed=on_ed_close,
            )
            if callable(on_ed_open) and ed_win is not None:
                on_ed_open(ed_win)
            _schliessen()

        def _loeschen() -> None:
            n = _aktuelle_notiz()
            if n is None:
                messagebox.showinfo("Keine Notiz", "Bitte zuerst eine Notiz auswählen.", parent=dlg)
                return
            if not messagebox.askyesno(
                "Notiz löschen",
                f"Soll die Notiz '{n.titel}' ({n.dateiname}) endgültig gelöscht werden?",
                parent=dlg,
            ):
                return
            try:
                nrepo.notiz_loeschen(n.pfad)
            except Exception as exc:
                messagebox.showerror("Löschen fehlgeschlagen", str(exc), parent=dlg)
                return
            _liste_neu_laden()
            if hasattr(self, "var_status"):
                self.var_status.set(f"Notiz gelöscht: {n.dateiname}")

        def _zu_akte_verschieben() -> None:
            n = _aktuelle_notiz()
            if n is None:
                messagebox.showinfo("Keine Notiz", "Bitte zuerst eine Notiz auswählen.", parent=dlg)
                return
            az_clean = v_ziel_az.get().strip()
            if not az_clean:
                messagebox.showwarning("Aktenzeichen fehlt", "Bitte ein Ziel-Aktenzeichen angeben.", parent=dlg)
                return
            rubrum_val = self._ermittle_rubrum_fuer_az(az_clean)
            try:
                ziel_pfad = nrepo.notiz_akte_zuordnen(
                    n.pfad,
                    ziel_az=az_clean,
                    rubrum=rubrum_val,
                )
            except Exception as exc:
                messagebox.showerror("Zuordnung fehlgeschlagen", str(exc), parent=dlg)
                return
            _liste_neu_laden()
            self._aktualisiere_dateiliste_falls_aktiv()
            self._aktualisiere_fristen_falls_aktiv(az_clean)
            if hasattr(self, "var_status"):
                self.var_status.set(f"Notiz nach Akte {az_clean} verschoben: {ziel_pfad.name}")

        def _wv_setzen() -> None:
            n = _aktuelle_notiz()
            if n is None:
                messagebox.showinfo("Keine Notiz", "Bitte zuerst eine Notiz auswählen.", parent=dlg)
                return
            raw_wv = v_wv_ddmmyy.get().strip()
            if not raw_wv:
                wv_dt = None
            else:
                code_probe = raw_wv if raw_wv.lower().startswith("wv:") else f"wv:{raw_wv}"
                wv_dt = parse_wv_ddmmyy(code_probe)
                if wv_dt is None:
                    messagebox.showwarning(
                        "Ungültiges Datum",
                        "Bitte das Wiedervorlagedatum als DDMMYY (z. B. 201226) angeben oder leer lassen zum Entfernen.",
                        parent=dlg,
                    )
                    return
            try:
                self._setze_notiz_wv_sicher(n.pfad, wv_dt)
            except Exception as exc:
                messagebox.showerror("Wiedervorlage fehlgeschlagen", str(exc), parent=dlg)
                return
            sel_idx = int(tree.selection()[0]) if tree.selection() else 0
            _liste_neu_laden(sel_idx)
            self._aktualisiere_fristen_falls_aktiv(getattr(n, "az", ""))
            if hasattr(self, "var_status"):
                if wv_dt is not None:
                    self.var_status.set(f"Wiedervorlage {wv_dt.strftime('%d.%m.%Y')} gesetzt.")
                else:
                    self.var_status.set("Wiedervorlage entfernt.")

        def _notiz_umbenennen() -> None:
            n = _aktuelle_notiz()
            if n is None:
                messagebox.showinfo("Keine Notiz", "Bitte zuerst eine Notiz auswählen.", parent=dlg)
                return
            sel_idx = int(tree.selection()[0]) if tree.selection() else 0
            neu_p = self._umbenennen_notiz_dialog(
                dlg,
                n.pfad,
                ist_akten_notiz=bool(n.az),
                az_hinweis=n.az,
            )
            if neu_p is not None:
                _liste_neu_laden(sel_idx)

        def _md_importieren() -> None:
            cats = _ermittle_alle_kategorien_liste()
            akt_kat_filter = v_kat_filter.get().strip()
            vorgabe_kat = akt_kat_filter if (akt_kat_filter and akt_kat_filter != "Alle") else ""
            neu_p = self._importiere_md_als_notiz_dialog(dlg, cats, default_kategorie=vorgabe_kat)
            if neu_p is None:
                return
            _liste_neu_laden()
            for idx_n, n_item in enumerate(sichtbare_notizen):
                if n_item.pfad == neu_p:
                    tree.selection_set(str(idx_n))
                    tree.focus(str(idx_n))
                    tree.see(str(idx_n))
                    _on_auswahl()
                    break

        btn_bearbeiten = ttk.Button(aktionen_frm, text="Bearbeiten", command=lambda: _bearbeiten(True))
        _attach_hover_tooltip(btn_bearbeiten, "Notiz bearbeiten (STG+E)")
        btn_zu_az = ttk.Button(aktionen_frm, text="zu AZ", width=6, command=_zu_akte_verschieben)
        _attach_hover_tooltip(btn_zu_az, "Einer Akte zuordnen")
        btn_wv = ttk.Button(aktionen_frm, text="WV", width=4, command=_wv_setzen)
        _attach_hover_tooltip(btn_wv, "Eine Wiedervorlage für diese Notiz setzen")
        btn_neu = ttk.Button(aktionen_frm, text="Neu", width=5, command=_neu_erstellen)
        btn_import = ttk.Button(aktionen_frm, text="Import", width=7, command=_md_importieren)
        _attach_hover_tooltip(btn_import, "Eine *.md Datei als Notiz aufnehmen")
        btn_loeschen = ttk.Button(aktionen_frm, text="🗑", width=3, command=_loeschen)
        _attach_hover_tooltip(btn_loeschen, "Notiz löschen")

        for _w in (
            btn_bearbeiten,
            ttk.Label(aktionen_frm, text="Akte:"),
            ttk.Entry(aktionen_frm, textvariable=v_ziel_az, width=14),
            btn_zu_az,
            ttk.Label(aktionen_frm, text="WV (DDMMYY):"),
            ttk.Entry(aktionen_frm, textvariable=v_wv_ddmmyy, width=10),
            btn_wv,
            btn_neu,
            ttk.Button(aktionen_frm, text="Umbenennen", command=_notiz_umbenennen),
            btn_import,
            btn_loeschen,
        ):
            aktionen_frm.add_widget(_w)

        dlg.bind("<Control-e>", lambda _e: (_bearbeiten(True), "break")[1])
        dlg.bind("<Control-E>", lambda _e: (_bearbeiten(True), "break")[1])

        tree.bind("<<TreeviewSelect>>", _on_auswahl)
        tree.bind("<Double-Button-1>", lambda _e: _bearbeiten(False))

        def _schliessen() -> None:
            sash_y: int | None = None
            try:
                pos = split_pane.sashpos(0)
                total_h = max(1, int(split_pane.winfo_height()))
                sash_y = max(70, total_h - int(pos))
            except Exception:
                sash_y = gespeicherte_vorschau_h
            self._speichere_notizen_ui_geometrie(dlg, sash_y=sash_y)
            if getattr(self, "_notizen_uebersicht_win", None) is dlg:
                setattr(self, "_notizen_uebersicht_win", None)
            dlg.destroy()

        def _drucken_ausgewaehlte() -> None:
            n = _aktuelle_notiz()
            if n is None:
                messagebox.showinfo("Keine Notiz", "Bitte zuerst eine Notiz auswählen.", parent=dlg)
                return
            if drucke_markdown_dokument(
                n.inhalt,
                titel=n.titel or n.dateiname,
                parent=dlg,
                schriftart=schrift_art,
                schriftgroesse_pt=max(10, schrift_groesse),
            ):
                if hasattr(self, "var_status"):
                    self.var_status.set(f"Notiz gedruckt: {n.dateiname}")

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=4, column=0, sticky="ew")
        btn_refresh = ttk.Button(btn_bar, text="↻", width=3, command=lambda: _liste_neu_laden())
        btn_refresh.pack(side=tk.LEFT, padx=(0, 6))
        _attach_hover_tooltip(btn_refresh, "neu laden")
        btn_suche_ueb = ttk.Button(btn_bar, text="🔍", width=3, command=lambda: oeffne_markdown_suche_dialog(dlg, txt_vorschau, titel="Suchen in Vorschau"))
        btn_suche_ueb.pack(side=tk.LEFT, padx=(0, 6))
        _attach_hover_tooltip(btn_suche_ueb, "Text suchen (Strg+F)")
        ttk.Button(btn_bar, text="Drucken", command=_drucken_ausgewaehlte).pack(side=tk.LEFT)
        ttk.Button(btn_bar, text="Schließen", command=_schliessen).pack(side=tk.RIGHT)
        dlg.bind("<Control-f>", lambda _e: (oeffne_markdown_suche_dialog(dlg, txt_vorschau, titel="Suchen in Vorschau"), "break")[1])
        dlg.bind("<Control-F>", lambda _e: (oeffne_markdown_suche_dialog(dlg, txt_vorschau, titel="Suchen in Vorschau"), "break")[1])

        def _wende_gespeicherte_sash() -> None:
            if gespeicherte_vorschau_h is None or not dlg.winfo_exists():
                return
            try:
                total_h = int(split_pane.winfo_height())
                if total_h > 140:
                    target_sash = max(70, min(total_h - 70, total_h - int(gespeicherte_vorschau_h)))
                    split_pane.sashpos(0, target_sash)
            except Exception:
                pass

        _liste_neu_laden()
        dlg.after(80, _wende_gespeicherte_sash)
        dlg.bind("<Escape>", lambda _e: _schliessen())
        dlg.protocol("WM_DELETE_WINDOW", _schliessen)

    def dialog_notiz_eingang(self) -> None:
        """Zeigt Eingangsnotizen aus notes/_Eingang zur Aktenzuordnung, zum Verwerfen oder Löschen."""
        self._stelle_notizen_pg_connector_sicher()
        self.service.notizen_repo.ensure_sonder_ordner()
        eingang_dir = self.service.notizen_repo.eingang_ordner()
        notizen = self.service.notizen_repo.liste_eingangs_notizen()

        dlg = tk.Toplevel(self.root)
        _wende_notiz_icon_an(dlg, self.root)
        dlg.title("Notiz-Eingang (_Eingang)")
        dlg.transient(self.root)
        dlg.grab_set()
        _zentriere_dialog_im_fenster(dlg, self.root, 820, 520)

        frm = ttk.Frame(dlg, padding=10)
        frm.pack(fill=tk.BOTH, expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        ein_kopf = ttk.Frame(frm)
        ein_kopf.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        ein_kopf.columnconfigure(0, weight=1)
        ttk.Label(ein_kopf, text=f"Eingangsordner: {eingang_dir}", foreground="#475569").grid(row=0, column=0, sticky="w")
        btn_suche_ein = ttk.Button(ein_kopf, text="🔍", width=3)
        btn_suche_ein.grid(row=0, column=1, sticky="e", padx=(0, 4))
        _attach_hover_tooltip(btn_suche_ein, "Text suchen (Strg+F)")
        btn_schrift_ein = ttk.Button(ein_kopf, text="⚙", width=3)
        btn_schrift_ein.grid(row=0, column=2, sticky="e")
        _attach_hover_tooltip(btn_schrift_ein, "Schriftart & Schriftgröße für Markdown-Anzeigen einstellen")

        list_frm = ttk.Frame(frm)
        list_frm.grid(row=1, column=0, columnspan=2, sticky="nsew")
        list_frm.columnconfigure(0, weight=1)
        list_frm.rowconfigure(0, weight=1)

        cols = ("titel", "vorschlag_az", "dateiname", "kb")
        tree = ttk.Treeview(list_frm, columns=cols, show="headings", selectmode="browse", height=8)
        tree.heading("titel", text="Titel")
        tree.heading("vorschlag_az", text="Vorschlag AZ")
        tree.heading("dateiname", text="Dateiname")
        tree.heading("kb", text="KB")
        tree.column("titel", width=260, anchor="w")
        tree.column("vorschlag_az", width=110, anchor="w")
        tree.column("dateiname", width=320, anchor="w")
        tree.column("kb", width=60, anchor="e")

        sb_list = ttk.Scrollbar(list_frm, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=sb_list.set)
        tree.grid(row=0, column=0, sticky="nsew")
        sb_list.grid(row=0, column=1, sticky="ns")

        def_fam_ein = str(getattr(getattr(self, "cfg", None), "schriftart", "Segoe UI") or "Segoe UI")
        def_sz_ein = int(getattr(getattr(self, "cfg", None), "schriftgroesse", 10) or 10)
        schrift_art, schrift_groesse = lade_markdown_schrift_einstellungen(
            default_schriftart=def_fam_ein,
            default_schriftgroesse=def_sz_ein,
        )
        vorschau_frm = ttk.Frame(frm)
        vorschau_frm.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 8))
        vorschau_frm.columnconfigure(0, weight=1)

        txt_vorschau = tk.Text(
            vorschau_frm,
            wrap="word",
            height=9,
            font=(schrift_art, schrift_groesse),
            background="#f8fafc",
            state="disabled",
            padx=8,
            pady=6,
        )
        sb_vorschau = ttk.Scrollbar(vorschau_frm, orient=tk.VERTICAL, command=txt_vorschau.yview)
        txt_vorschau.configure(yscrollcommand=sb_vorschau.set)
        txt_vorschau.grid(row=0, column=0, sticky="ew")
        sb_vorschau.grid(row=0, column=1, sticky="ns")

        zuord_frm = ttk.Frame(frm)
        zuord_frm.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        zuord_frm.columnconfigure(1, weight=1)

        akt_az = self.aktuelle_akte.az if getattr(self, "aktuelle_akte", None) else ""
        v_ziel_az = tk.StringVar(value=akt_az)
        v_hinweis = tk.StringVar(value="")

        ttk.Label(zuord_frm, text="Ziel-AZ:").grid(row=0, column=0, sticky="w", padx=(0, 6))
        ent_az = ttk.Entry(zuord_frm, textvariable=v_ziel_az, width=18)
        ent_az.grid(row=0, column=1, sticky="w", padx=(0, 8))

        def _aktuelle_notiz():
            sel = tree.selection()
            if not sel:
                return None
            try:
                idx = int(sel[0])
            except ValueError:
                return None
            if 0 <= idx < len(notizen):
                return notizen[idx]
            return None

        def _liste_neu_laden(select_idx: int = 0) -> None:
            nonlocal notizen
            notizen = self.service.notizen_repo.liste_eingangs_notizen()
            tree.delete(*tree.get_children())
            for i, n in enumerate(notizen):
                sugg = self.service.notizen_repo.schlage_az_aus_notiz_vor(n)
                tree.insert("", tk.END, iid=str(i), values=(n.titel, sugg, n.dateiname, n.groesse_kb))
            if notizen:
                idx_sel = max(0, min(select_idx, len(notizen) - 1))
                tree.selection_set(str(idx_sel))
                tree.focus(str(idx_sel))
                _on_auswahl()
            else:
                txt_vorschau.configure(state="normal")
                txt_vorschau.delete("1.0", tk.END)
                txt_vorschau.configure(state="disabled")
                v_hinweis.set("Keine Notizen im Eingang vorhanden.")
            self.aktualisiere_eingang_button()

        def _on_auswahl(_event=None) -> None:
            n = _aktuelle_notiz()
            if n is None:
                return
            rendere_markdown_in_tk_text(
                txt_vorschau,
                n.inhalt,
                schriftart=schrift_art,
                schriftgroesse=schrift_groesse,
                disable_after=True,
            )
            sugg = self.service.notizen_repo.schlage_az_aus_notiz_vor(n)
            if sugg:
                v_ziel_az.set(sugg)
                v_hinweis.set(f"Vorschlag aus Notiz: {sugg}")
            elif akt_az:
                v_ziel_az.set(akt_az)
                v_hinweis.set(f"Aktive Akte: {akt_az}")
            else:
                v_hinweis.set("")

        def _zuordnen(az_wert: str) -> None:
            n = _aktuelle_notiz()
            if n is None:
                messagebox.showinfo("Keine Notiz", "Bitte zuerst eine Eingangsnotiz auswählen.", parent=dlg)
                return
            az_clean = (az_wert or "").strip()
            if not az_clean:
                messagebox.showwarning("Aktenzeichen fehlt", "Bitte ein Ziel-Aktenzeichen angeben.", parent=dlg)
                return
            rubrum_val = self._ermittle_rubrum_fuer_az(az_clean)
            try:
                ziel_pfad = self.service.notizen_repo.notiz_akte_zuordnen(
                    n.pfad,
                    az_clean,
                    rubrum=rubrum_val,
                )
            except Exception as exc:
                messagebox.showerror("Zuordnung fehlgeschlagen", str(exc), parent=dlg)
                return
            _liste_neu_laden()
            self._aktualisiere_dateiliste_falls_aktiv()
            self._aktualisiere_fristen_falls_aktiv(az_clean)
            if hasattr(self, "var_status"):
                self.var_status.set(f"Notiz nach {ziel_pfad.parent} zugeordnet.")

        def _im_editor_oeffnen(start_edit: bool = True) -> None:
            n = _aktuelle_notiz()
            if n is None:
                return
            self.oeffne_markdown_editor(
                n.pfad,
                titel_vorgabe=n.titel,
                on_saved=lambda: _liste_neu_laden(int(tree.selection()[0]) if tree.selection() else 0),
                start_im_bearbeiten_modus=start_edit,
            )

        def _verwerfen() -> None:
            n = _aktuelle_notiz()
            if n is None:
                return
            try:
                ziel_verw = self.service.notizen_repo.notiz_verwerfen(n.pfad)
            except Exception as exc:
                messagebox.showerror("Verwerfen fehlgeschlagen", str(exc), parent=dlg)
                return
            _liste_neu_laden()
            if hasattr(self, "var_status"):
                self.var_status.set(f"Notiz in _verworfen verschoben: {ziel_verw.name}")

        def _loeschen() -> None:
            n = _aktuelle_notiz()
            if n is None:
                return
            if not messagebox.askyesno(
                "Notiz löschen",
                f"Soll die Eingangsnotiz '{n.titel}' ({n.dateiname}) endgültig gelöscht werden?",
                parent=dlg,
            ):
                return
            try:
                self.service.notizen_repo.notiz_loeschen(n.pfad)
            except Exception as exc:
                messagebox.showerror("Löschen fehlgeschlagen", str(exc), parent=dlg)
                return
            _liste_neu_laden()
            if hasattr(self, "var_status"):
                self.var_status.set(f"Notiz gelöscht: {n.dateiname}")

        ttk.Button(zuord_frm, text="Zuordnen", command=lambda: _zuordnen(v_ziel_az.get())).grid(row=0, column=2, padx=(0, 6))
        if akt_az:
            ttk.Button(zuord_frm, text=f"→ {akt_az}", command=lambda a=akt_az: _zuordnen(a)).grid(row=0, column=3, padx=(0, 8))
        ttk.Label(zuord_frm, textvariable=v_hinweis, foreground="#475569").grid(row=0, column=4, sticky="w")

        def _schrift_einstellen_ein() -> None:
            nonlocal schrift_art, schrift_groesse
            res = oeffne_markdown_schrift_dialog(
                dlg,
                aktuelle_schriftart=schrift_art,
                aktuelle_schriftgroesse=schrift_groesse,
            )
            if res is not None:
                schrift_art, schrift_groesse = res
                txt_vorschau.configure(font=(schrift_art, schrift_groesse))
                _on_auswahl()

        btn_suche_ein.configure(command=lambda: oeffne_markdown_suche_dialog(dlg, txt_vorschau, titel="Suchen im Eingang"))
        dlg.bind("<Control-f>", lambda _e: (oeffne_markdown_suche_dialog(dlg, txt_vorschau, titel="Suchen im Eingang"), "break")[1])
        dlg.bind("<Control-F>", lambda _e: (oeffne_markdown_suche_dialog(dlg, txt_vorschau, titel="Suchen im Eingang"), "break")[1])
        btn_schrift_ein.configure(command=_schrift_einstellen_ein)
        tree.bind("<<TreeviewSelect>>", _on_auswahl)
        tree.bind("<Double-Button-1>", lambda _e: _im_editor_oeffnen(False))

        def _drucken_eingang() -> None:
            n = _aktuelle_notiz()
            if n is None:
                messagebox.showinfo("Keine Notiz", "Bitte zuerst eine Eingangsnotiz auswählen.", parent=dlg)
                return
            if drucke_markdown_dokument(
                n.inhalt,
                titel=n.titel or n.dateiname,
                parent=dlg,
                schriftart=schrift_art,
                schriftgroesse_pt=max(10, schrift_groesse),
            ):
                if hasattr(self, "var_status"):
                    self.var_status.set(f"Notiz gedruckt: {n.dateiname}")

        btn_bar = ttk.Frame(frm)
        btn_bar.grid(row=4, column=0, columnspan=2, sticky="ew")
        ttk.Button(btn_bar, text="Bearbeiten", command=lambda: _im_editor_oeffnen(True)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Drucken", command=_drucken_eingang).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Verwerfen", command=_verwerfen).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btn_bar, text="Löschen", command=_loeschen).pack(side=tk.LEFT)
        ttk.Button(btn_bar, text="Schließen", command=dlg.destroy).pack(side=tk.RIGHT)

        _liste_neu_laden()
        dlg.bind("<Escape>", lambda _e: dlg.destroy())

    def oeffne_ausgewaehlte_datei_oder_notiz(self) -> None:
        eintrag = self._ausgewaehlte_datei() if hasattr(self, "_ausgewaehlte_datei") else None
        if eintrag is not None and self._ist_akten_notiz_eintrag(eintrag):
            self.oeffne_markdown_editor(eintrag.pfad, titel_vorgabe=eintrag.kurzname)
            return
        if hasattr(self, "_on_datei_doppelklick"):
            self._on_datei_doppelklick()
        elif eintrag is not None and not eintrag.ist_ordner and platform.system() == "Windows":
            os.startfile(str(eintrag.pfad))  # type: ignore[attr-defined]

    def umbenenne_ausgewaehlte_akten_notiz(self) -> bool:
        eintrag = self._ausgewaehlte_datei() if hasattr(self, "_ausgewaehlte_datei") else None
        if eintrag is None or not self._ist_akten_notiz_eintrag(eintrag):
            return False
        az_val = str(getattr(getattr(self, "aktuelle_akte", None), "az", "") or "").strip()
        neu_p = self._umbenennen_notiz_dialog(
            self.root,
            eintrag.pfad,
            ist_akten_notiz=True,
            az_hinweis=az_val,
        )
        return neu_p is not None

def oeffne_notizen_verwaltung_ohne_akte_gui(force_offline: bool | None = None) -> None:
    """Startet ausschließlich das Notizverwaltungsfenster ohne die Haupt-GUI von aktes."""
    from si_core import SiuManager
    from akte_config import lade_akte_konfiguration
    from akte_service import AkteService

    class _NotizenStandaloneHost(AkteNotizenUiMixin):
        def __init__(self, root_win: tk.Tk) -> None:
            self.root = root_win
            self.siu = SiuManager()
            self.cfg, self.db_cfg = lade_akte_konfiguration(
                self.siu,
                force_offline=force_offline,
                pruefe_verfuegbarkeit=True,
            )
            self.db_cfg.backend = "postgres"
            self.db_cfg.mdb_spiegel_aktiv = False
            self.db_cfg.akten_mdb_spiegel_aktiv = False
            self.service = AkteService(self.siu, self.cfg, self.db_cfg)
            self.aktuelle_akte = None
            self.aktueller_knoten = ""
            self.aktueller_unterordner = ""
            self.var_status = tk.StringVar(value="")

    root = tk.Tk()
    root.withdraw()
    host = _NotizenStandaloneHost(root)
    host._stelle_notizen_pg_connector_sicher()
    state = {"offene_editoren": 0}

    def _pruefe_beenden() -> None:
        ueb = getattr(host, "_notizen_uebersicht_win", None)
        ueb_offen = False
        if ueb is not None:
            try:
                ueb_offen = bool(ueb.winfo_exists())
            except tk.TclError:
                ueb_offen = False
        if not ueb_offen and state["offene_editoren"] <= 0:
            try:
                if root.winfo_exists():
                    root.quit()
                    root.destroy()
            except Exception:
                pass

    def _on_ed_opened(_win: tk.Toplevel) -> None:
        state["offene_editoren"] += 1

    def _on_ed_closed() -> None:
        state["offene_editoren"] = max(0, state["offene_editoren"] - 1)
        _pruefe_beenden()

    setattr(host, "_on_standalone_editor_opened", _on_ed_opened)
    setattr(host, "_on_standalone_editor_closed", _on_ed_closed)

    host.dialog_notizen_uebersicht()
    ueb_win = getattr(host, "_notizen_uebersicht_win", None)
    if ueb_win is not None and ueb_win.winfo_exists():
        def _on_ueb_destroy(event=None) -> None:
            if event is not None and event.widget is not ueb_win:
                return
            root.after(50, _pruefe_beenden)

        ueb_win.bind("<Destroy>", _on_ueb_destroy, add="+")
        try:
            ueb_win.deiconify()
            ueb_win.lift()
            ueb_win.focus_force()
        except tk.TclError:
            pass
        root.mainloop()
    else:
        _pruefe_beenden()
