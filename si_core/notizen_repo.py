# -*- coding: utf-8 -*-
"""Gemeinsamer Baustein für aktenbasierte Markdown-Notizen & notizbasierte Wiedervorlagen."""
from __future__ import annotations

import os
import re
import shutil
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable


WV_DDMMYY_RE = re.compile(r"(?i)\bwv:(\d{2})(\d{2})(\d{2})\b")
PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
SONDER_ORDNER_NAMEN: tuple[str, ...] = (
    "_Eingang",
    "_verworfen",
    "_allgemein",
    "_vorlagen",
    "_privat",
)
_AKTEN_ORDNER_RE = re.compile(r"^\d{2,4}$")
_AKTEN_NR_ORDNER_RE = re.compile(r"^\d+$")
_FTS_TOKEN_RE = re.compile(r"[0-9A-Za-zÄÖÜäöüß_./-]+\*?")


GROSSE_NOTIZ_SCHWELLWERT_BYTES: int = 500 * 1024
SUCHINDEX_MAX_TEXT_BYTES: int = 500 * 1024
NOTIZ_KOPF_LESE_BYTES: int = 65536


def lese_notiz_kopf_und_wv(pfad: Path, max_bytes: int = NOTIZ_KOPF_LESE_BYTES) -> tuple[str, str, str, date | None]:
    """
    Liest bei großen Dateien nur Kopf- und Endbereich (ohne Volltext-Scan),
    um Titel, Rubrum und WV-Code/Datum schnell zu ermitteln.
    Liefert (titel, rubrum, wv_code, wv_datum).
    """
    p = Path(pfad)
    try:
        size = p.stat().st_size
    except OSError:
        return (p.stem, "", "", None)

    cap = max(4096, int(max_bytes))
    try:
        with open(p, "rb") as fh:
            head_raw = fh.read(cap)
            tail_raw = b""
            if size > cap:
                fh.seek(max(0, size - min(cap, 16384)))
                tail_raw = fh.read()
    except OSError:
        return (p.stem, "", "", None)

    def _dec(b: bytes) -> str:
        try:
            return b.decode("utf-8")
        except UnicodeDecodeError:
            return b.decode("cp1252", errors="replace")

    head_txt = _dec(head_raw)
    tail_txt = _dec(tail_raw) if tail_raw else ""
    titel = extrahiere_titel_aus_markdown(head_txt, p.name)
    rubrum = extrahiere_rubrum_aus_markdown(head_txt)
    wv_code, wv_dt = extrahiere_wv_code_und_datum(head_txt)
    if wv_dt is None and tail_txt:
        wv_code, wv_dt = extrahiere_wv_code_und_datum(tail_txt)
    return (titel, rubrum, wv_code, wv_dt)


def lese_notiz_inhalt_sicher(pfad: Path, max_bytes: int | None = None) -> tuple[str, bool]:
    """
    Liest den Inhalt einer Notizdatei. Bei Angabe von max_bytes wird bei Überschreitung
    nur der Anfang gekürzt gelesen und `(text, True)` zurückgegeben.
    """
    p = Path(pfad)
    try:
        size = p.stat().st_size
    except OSError:
        return ("", False)

    if max_bytes is not None and size > int(max_bytes):
        try:
            with open(p, "rb") as fh:
                raw = fh.read(int(max_bytes))
            try:
                txt = raw.decode("utf-8", errors="replace")
            except Exception:
                txt = raw.decode("cp1252", errors="replace")
            return (txt, True)
        except OSError:
            return ("", True)

    try:
        return (p.read_text(encoding="utf-8"), False)
    except UnicodeDecodeError:
        return (p.read_text(encoding="cp1252", errors="replace"), False)


@dataclass
class AktenNotiz:
    az: str
    titel: str
    dateiname: str
    pfad: Path
    inhalt: str
    mtime_ts: float
    groesse_kb: int
    ist_abgelegt: bool = False
    rubrum: str = ""
    wv_datum: date | None = None
    wv_code: str = ""
    kategorie: str = ""
    auszug: str = ""


@dataclass
class NotizFristEintrag:
    wv_datum: date
    wv_code: str
    az: str
    rubrum: str
    titel: str
    dateiname: str
    pfad: Path
    ordner_typ: str = "akte"
    mtime_ts: float = 0.0
    id: int = field(default=0)


def parse_wv_ddmmyy(text: str | None) -> date | None:
    """Parst einen Code im Format 'wv:DDMMYY' (z. B. 'wv:201226' -> 2026-12-20)."""
    if not text:
        return None
    m = WV_DDMMYY_RE.search(text)
    if not m:
        return None
    dd, mm, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
    yyyy = 2000 + yy if yy <= 79 else 1900 + yy
    try:
        return date(yyyy, mm, dd)
    except ValueError:
        return None


def extrahiere_wv_code_und_datum(text: str | None) -> tuple[str, date | None]:
    """Liefert ('wv:DDMMYY', date | None) aus einem Notiztext."""
    if not text:
        return "", None
    m = WV_DDMMYY_RE.search(text)
    if not m:
        return "", None
    dt = parse_wv_ddmmyy(m.group(0))
    return (m.group(0), dt) if dt is not None else ("", None)


def normalisiere_sonderzeichen(text: str | None) -> str:
    """Normalisiert Umlaute und Sonderzeichen auf ASCII ([A-Za-z0-9_-])."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text)).strip()
    umlaute = {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
        "Ä": "Ae",
        "Ö": "Oe",
        "Ü": "Ue",
    }
    for src, dst in umlaute.items():
        s = s.replace(src, dst)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_-")
    return s


def rubrum_fuer_dateiname(rubrum: str | None, max_len: int = 10) -> str:
    """Liefert maximal die ersten max_len Zeichen des normalisierten Rubrums."""
    norm = normalisiere_sonderzeichen(rubrum)
    if not norm:
        return ""
    return norm[:max_len].strip("_-")


def _az_vergleichs_key(az: str | None) -> str:
    """Erzeugt einen normalisierten Vergleichsschlüssel für Aktenzeichen (z. B. '25/00555' -> '25/555')."""
    raw = (az or "").strip().lower()
    if not raw:
        return ""
    nn, mmmm = _split_az_teile(raw)
    try:
        nn_norm = str(int(nn)) if nn.isdigit() else nn.lstrip("0") or nn
    except Exception:
        nn_norm = nn
    try:
        mmmm_norm = str(int(mmmm)) if mmmm.isdigit() else mmmm.lstrip("0") or mmmm
    except Exception:
        mmmm_norm = mmmm
    return f"{nn_norm}/{mmmm_norm}"


def _split_az_teile(az: str) -> tuple[str, str]:
    """Zerlegt ein Aktenzeichen in (nn, mmmm) für das Ordnerschema nn/mmmm."""
    raw = (az or "").strip().replace("\\", "/")
    if "/" in raw:
        j, n = raw.split("/", 1)
        nn = normalisiere_sonderzeichen(j) or "00"
        mmmm = normalisiere_sonderzeichen(n) or "0"
        return nn, mmmm
    m = re.match(r"^(\d{2,4})[-_ ]?(\d+)$", raw)
    if m:
        return normalisiere_sonderzeichen(m.group(1)) or "00", normalisiere_sonderzeichen(m.group(2)) or "0"
    digits = re.findall(r"\d+", raw)
    if len(digits) >= 2:
        return digits[0][:2].zfill(2), digits[1]
    clean = normalisiere_sonderzeichen(raw)
    return "00", clean or "0"


def normalisiere_aktenzeichen_eingabe(raw_az: str) -> str:
    s = (raw_az or "").strip()
    if not s:
        return ""
    if "/" in s:
        parts = [p.strip() for p in s.split("/", 1)]
        if parts[0] and parts[1]:
            return f"{parts[0]}/{parts[1]}"
        return ""
    m = re.match(r"^(\d{2})(\d+)$", s)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return s


def bereinige_notiz_slug(titel: str) -> str:
    txt = normalisiere_sonderzeichen(titel)
    return (txt or "Notiz")[:40]


def baue_notiz_dateiname(az: str, rubrum: str = "", titel: str = "") -> str:
    """
    Erzeugt den Dateinamen nach dem Aktenzeichen inkl. maximal der ersten 10 Zeichen
    des normalisierten Rubrums: <az>_<rubrum10>_<slug>.md.
    """
    nn, mmmm = _split_az_teile(az)
    az_part = f"{nn}_{mmmm}" if az.strip() else "Notiz"
    rub_part = rubrum_fuer_dateiname(rubrum, max_len=10)
    slug_part = bereinige_notiz_slug(titel)
    teile = [p for p in (az_part, rub_part, slug_part) if p]
    return f"{'_'.join(teile)}.md"


def rendert_vorlage_platzhalter(vorlage_text: str, werte: dict[str, str]) -> str:
    """Ersetzt {{platzhalter}} im Vorlagentext sicher durch übergebene Werte."""
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1).strip()
        return werte.get(key, match.group(0))

    return PLACEHOLDER_RE.sub(_replace, vorlage_text or "")


def extrahiere_titel_aus_markdown(inhalt: str, fallback_dateiname: str = "Notiz") -> str:
    for line in (inhalt or "").splitlines():
        s = line.strip()
        if not s or s == "---":
            continue
        if s.startswith("#"):
            title = s.lstrip("#").strip()
            if title:
                return title
        if not re.match(r"^[A-Za-z0-9_-]+:\s*", s):
            return s[:80]
    return Path(fallback_dateiname).stem


def extrahiere_rubrum_aus_markdown(inhalt: str) -> str:
    for line in (inhalt or "").splitlines():
        s = line.strip()
        if s == "---":
            continue
        m = re.match(r"^rubrum\s*:\s*(.+)$", s, flags=re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return ""


def extrahiere_az_aus_markdown(inhalt: str) -> str:
    m = re.search(r"^\s*az\s*:\s*(.+)$", inhalt or "", flags=re.IGNORECASE | re.MULTILINE)
    return m.group(1).strip() if m else ""


def _kategorie_aus_rel_teilen(teile: tuple[str, ...]) -> str:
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


def suchbegriff_zu_pg_tsquery(suchtext: str, *, auto_prefix: bool = True) -> str:
    """
    Übersetzt eine Benutzereingabe (inkl. Wildcards '*' bzw. '?') in eine sichere
    PostgreSQL-tsquery-Zeichenkette mit Präfixsuche (':*').

    Beispiele:
    - 'Kündig*'        -> 'Kündig:*'
    - 'Mietvertrag'    -> 'Mietvertrag:*' (bei auto_prefix=True) bzw. 'Mietvertrag'
    - 'Kündig* Frist'  -> 'Kündig:* & Frist:*'
    - 'A OR B'         -> 'A:* | B:*'
    """
    raw = (suchtext or "").strip()
    if not raw:
        return ""

    tokens = _FTS_TOKEN_RE.findall(raw)
    if not tokens:
        return ""

    teile: list[str] = []
    pending_op = "&"
    for tok in tokens:
        upper = tok.upper()
        if upper in ("UND", "AND"):
            if teile:
                pending_op = "&"
            continue
        if upper in ("ODER", "OR"):
            if teile:
                pending_op = "|"
            continue
        if upper in ("NICHT", "NOT"):
            if teile:
                teile.append(pending_op)
                pending_op = "&"
            teile.append("!")
            continue

        has_wildcard = tok.endswith("*") or ("*" in tok) or ("?" in tok)
        raw_clean = tok.replace("*", "").replace("?", "")
        sub_terms = [part for part in re.findall(r"[0-9A-Za-zÄÖÜäöüß_]+", raw_clean) if part]
        if not sub_terms:
            continue

        for idx_sub, clean_term in enumerate(sub_terms):
            if teile and teile[-1] != "!":
                teile.append(pending_op)
                pending_op = "&"

            is_last_sub = idx_sub == len(sub_terms) - 1
            if (has_wildcard and is_last_sub) or auto_prefix:
                teile.append(f"{clean_term}:*")
            else:
                teile.append(clean_term)

    while teile and teile[-1] in ("&", "|", "!"):
        teile.pop()
    return " ".join(teile)


def suchbegriff_zu_like_muster(suchtext: str) -> list[str]:
    """Erzeugt SQL-ILIKE-Muster aus Suchbegriffen mit Wildcards ('*', '?')."""
    raw = (suchtext or "").strip()
    if not raw:
        return []
    muster: list[str] = []
    for part in raw.split():
        p = part.strip()
        if not p or p.upper() in ("AND", "OR", "NOT", "UND", "ODER", "NICHT"):
            continue
        escaped = p.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        escaped = escaped.replace("*", "%").replace("?", "_")
        if "%" not in escaped:
            escaped = f"%{escaped}%"
        muster.append(escaped)
    return muster


def _suchbegriff_passt_lokal(suchtext: str, haystack: str) -> bool:
    """Lokaler Fallback-Matcher mit Wildcard-Unterstützung (* und ?)."""
    raw = (suchtext or "").strip()
    if not raw:
        return True
    text_low = (haystack or "").lower()
    for part in raw.split():
        p = part.strip().lower()
        if not p or p in ("and", "or", "not", "und", "oder", "nicht"):
            continue
        if "*" in p or "?" in p:
            rx = re.escape(p).replace(r"\*", ".*").replace(r"\?", ".")
            if not re.search(rx, text_low, flags=re.DOTALL):
                return False
        else:
            if p not in text_low:
                return False
    return True


def formattiere_markdown_notiz(
    az: str,
    titel: str,
    body: str,
    rubrum: str = "",
    erstellt_str: str | None = None,
) -> str:
    clean_titel = (titel or "").strip() or "Aktennotiz"
    ts = erstellt_str or datetime.now().strftime("%Y-%m-%d %H:%M")
    clean_body = (body or "").lstrip("\r\n")
    if clean_body.lstrip().startswith(f"# {clean_titel}"):
        return clean_body
    kopf = [
        "---",
        f"az: {az.strip()}",
        f"erstellt: {ts}",
    ]
    if rubrum.strip():
        kopf.append(f"rubrum: {rubrum.strip().replace(chr(10), ' ')}")
    kopf.extend([
        "---",
        f"# {clean_titel}",
        "",
    ])
    return "\n".join(kopf) + clean_body


def _setze_metadaten_im_frontmatter(inhalt: str, ziel_az: str, rubrum: str = "") -> str:
    az_clean = (ziel_az or "").strip()
    rubrum_clean = (rubrum or "").strip().replace("\r", " ").replace("\n", " ")
    text = inhalt or ""
    lines = text.splitlines()

    if len(lines) >= 2 and lines[0].strip() == "---":
        end_idx = None
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                end_idx = i
                break
        if end_idx is not None:
            fm_lines = lines[1:end_idx]
            az_gesetzt = False
            rubrum_gesetzt = False
            neue_fm: list[str] = []
            for fl in fm_lines:
                if az_clean and re.match(r"^\s*az\s*:", fl, flags=re.IGNORECASE):
                    neue_fm.append(f"az: {az_clean}")
                    az_gesetzt = True
                elif rubrum_clean and re.match(r"^\s*rubrum\s*:", fl, flags=re.IGNORECASE):
                    neue_fm.append(f"rubrum: {rubrum_clean}")
                    rubrum_gesetzt = True
                else:
                    neue_fm.append(fl)
            insert_pos = 0
            if az_clean and not az_gesetzt:
                neue_fm.insert(insert_pos, f"az: {az_clean}")
                insert_pos += 1
            if rubrum_clean and not rubrum_gesetzt:
                neue_fm.insert(insert_pos, f"rubrum: {rubrum_clean}")
            trailing = "\n" if text.endswith("\n") else ""
            return "\n".join(["---", *neue_fm, "---", *lines[end_idx + 1 :]]) + trailing

    kopf: list[str] = ["---"]
    if az_clean:
        kopf.append(f"az: {az_clean}")
    if rubrum_clean:
        kopf.append(f"rubrum: {rubrum_clean}")
    kopf.append("---")
    return "\n".join(kopf) + "\n" + text.lstrip("\r\n")


def _schreibe_utf8_sicher(ziel: Path, text: str) -> None:
    """Schreibt UTF-8 zuverlässig auf lokale und Netz-/SMB-/Nextcloud-Pfade."""
    ziel.parent.mkdir(parents=True, exist_ok=True)
    data = (text or "").encode("utf-8")

    try:
        if ziel.exists():
            os.chmod(str(ziel), 0o666)
    except OSError:
        pass

    last_exc: OSError | None = None
    for attempt in range(4):
        try:
            with open(str(ziel), mode="wb") as fh:
                fh.write(data)
            return
        except OSError as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(0.08 * (attempt + 1))

    if last_exc is not None:
        raise last_exc


def _verschiebe_datei_sicher(quelle: Path, ziel_pfad: Path) -> Path:
    """Verschiebt eine Datei zuverlässig nach ziel_pfad und stellt sicher, dass quelle entfernt wird."""
    ziel_pfad.parent.mkdir(parents=True, exist_ok=True)
    try:
        if ziel_pfad.exists():
            os.chmod(str(ziel_pfad), 0o666)
    except OSError:
        pass

    if not ziel_pfad.exists():
        try:
            shutil.move(str(quelle), str(ziel_pfad))
        except OSError:
            shutil.copy2(str(quelle), str(ziel_pfad))
    else:
        shutil.copy2(str(quelle), str(ziel_pfad))

    if not ziel_pfad.exists():
        raise IOError(f"Zieldatei '{ziel_pfad}' konnte nicht erstellt werden.")

    if not quelle.exists():
        return ziel_pfad

    last_err: OSError | None = None
    for attempt in range(6):
        try:
            os.chmod(str(quelle), 0o666)
        except OSError:
            pass
        try:
            quelle.unlink()
            if not quelle.exists():
                return ziel_pfad
        except OSError as exc:
            last_err = exc
            time.sleep(0.1 * (attempt + 1))

    raise PermissionError(
        f"Die Notiz wurde nach '{ziel_pfad}' verschoben/kopiert, konnte aber aus '{quelle}' "
        f"nicht gelöscht werden (Datei ggf. durch Sync/Programm gesperrt): {last_err}"
    )


def _kuerze_text_fuer_suchindex(inhalt: str, max_bytes: int = SUCHINDEX_MAX_TEXT_BYTES) -> tuple[str, bool]:
    """Begrenzt Notiztexte für den PostgreSQL-Suchindex auf max_bytes (UTF-8-sicher)."""
    raw = inhalt or ""
    encoded = raw.encode("utf-8", errors="replace")
    if len(encoded) <= int(max_bytes):
        return (raw, False)
    gekuerzt = encoded[: int(max_bytes)].decode("utf-8", errors="ignore")
    marker = "\n\n[Index gekürzt bei 500 KB]"
    return (gekuerzt + marker, True)


class NotizenRepository:
    """
    Verwaltet aktenbasierte Markdown-Notizen im Schema <netz_pfad>/notes/<nn>/<mmmm>,
    die Sonderordner _Eingang, _verworfen, _allgemein, _vorlagen und _privat sowie
    optional den PostgreSQL-Volltextsuchindex (`public.notizen_suchindex` mit GIN-Index).
    """

    def __init__(
        self,
        netz_pfad: Path,
        pg_connect_fn: Callable[[], Any] | None = None,
    ) -> None:
        self.netz_pfad = Path(netz_pfad)
        self._pg_connect_fn = pg_connect_fn
        self._pg_schema_initialisiert: bool = False
        self._notiz_fristen_cache: tuple[bool, float, list[NotizFristEintrag]] | None = None

    def set_pg_connector(self, pg_connect_fn: Callable[[], Any] | None) -> None:
        """Setzt oder aktualisiert die PostgreSQL-Verbindungsfabrik für den Volltextindex."""
        self._pg_connect_fn = pg_connect_fn
        self._pg_schema_initialisiert = False

    def _hole_pg_verbindung(self):
        if callable(self._pg_connect_fn):
            try:
                return self._pg_connect_fn()
            except Exception:
                return None
        try:
            from si_core import get_pg_connection  # type: ignore[attr-defined]
            if callable(get_pg_connection):
                return get_pg_connection()
        except Exception:
            pass
        return None

    def ensure_postgres_volltext_index(self, conn=None) -> bool:
        """
        Legt die Tabelle `public.notizen_suchindex` inklusive deutscher GIN-Volltextindizes
        (`to_tsvector('german', ...)`) und Zusatzindizes für AZ, Kategorie und WV-Datum an.
        """
        own_conn = False
        if conn is None:
            conn = self._hole_pg_verbindung()
            own_conn = True
        if conn is None:
            return False

        ddl_statements = (
            """
            CREATE TABLE IF NOT EXISTS public.notizen_suchindex (
                rel_pfad TEXT PRIMARY KEY,
                abs_pfad TEXT NOT NULL,
                ist_abgelegt BOOLEAN NOT NULL DEFAULT FALSE,
                ist_akte BOOLEAN NOT NULL DEFAULT FALSE,
                az TEXT NOT NULL DEFAULT '',
                kategorie TEXT NOT NULL DEFAULT '',
                rubrum TEXT NOT NULL DEFAULT '',
                titel TEXT NOT NULL DEFAULT '',
                dateiname TEXT NOT NULL DEFAULT '',
                inhalt TEXT NOT NULL DEFAULT '',
                wv_datum DATE NULL,
                wv_code TEXT NOT NULL DEFAULT '',
                mtime_ts DOUBLE PRECISION NOT NULL DEFAULT 0,
                groesse_kb INTEGER NOT NULL DEFAULT 1,
                suchvektor TSVECTOR GENERATED ALWAYS AS (
                    setweight(to_tsvector('german', coalesce(titel, '')), 'A') ||
                    setweight(to_tsvector('german', coalesce(az, '') || ' ' || coalesce(rubrum, '') || ' ' || coalesce(kategorie, '')), 'B') ||
                    setweight(to_tsvector('german', coalesce(dateiname, '')), 'C') ||
                    setweight(to_tsvector('german', coalesce(inhalt, '')), 'D')
                ) STORED,
                aktualisiert_am TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_notizen_suchindex_fts_gin
            ON public.notizen_suchindex USING GIN (suchvektor)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_notizen_suchindex_az
            ON public.notizen_suchindex (az)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_notizen_suchindex_kategorie
            ON public.notizen_suchindex (kategorie)
            """,
            """
            CREATE INDEX IF NOT EXISTS idx_notizen_suchindex_wv_datum
            ON public.notizen_suchindex (wv_datum)
            WHERE wv_datum IS NOT NULL
            """,
        )

        migration_statements = (
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS ist_abgelegt BOOLEAN NOT NULL DEFAULT FALSE",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS ist_akte BOOLEAN NOT NULL DEFAULT FALSE",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS az TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS kategorie TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS rubrum TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS titel TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS dateiname TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS inhalt TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS wv_datum DATE NULL",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS wv_code TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS mtime_ts DOUBLE PRECISION NOT NULL DEFAULT 0",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS groesse_kb INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE public.notizen_suchindex ADD COLUMN IF NOT EXISTS aktualisiert_am TIMESTAMPTZ NOT NULL DEFAULT NOW()",
        )

        try:
            with conn.cursor() as cur:
                for sql in ddl_statements:
                    cur.execute(sql)
                for mig_sql in migration_statements:
                    cur.execute(mig_sql)
            conn.commit()
            self._pg_schema_initialisiert = True
            return True
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            return False
        finally:
            if own_conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def _berechne_index_metadaten(self, pfad: Path, inhalt: str | None = None) -> dict[str, Any]:
        p = Path(pfad)
        st_pre = p.stat()
        if inhalt is None:
            if st_pre.st_size > GROSSE_NOTIZ_SCHWELLWERT_BYTES:
                inhalt, _ = lese_notiz_inhalt_sicher(p, max_bytes=SUCHINDEX_MAX_TEXT_BYTES)
            else:
                try:
                    inhalt = p.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    inhalt = p.read_text(encoding="cp1252", errors="replace")
        inhalt_index, _ = _kuerze_text_fuer_suchindex(inhalt, max_bytes=SUCHINDEX_MAX_TEXT_BYTES)

        st = p.stat()
        root_aktiv = self.notes_root(abgelegt=False)
        root_abg = self.notes_root(abgelegt=True)
        ist_abgelegt = False
        rel_pfad = p.name
        rel_parts: tuple[str, ...] = ()

        try:
            rel_obj = p.resolve().relative_to(root_aktiv.resolve())
            rel_pfad = rel_obj.as_posix()
            rel_parts = rel_obj.parts
            ist_abgelegt = False
        except Exception:
            try:
                rel_obj = p.resolve().relative_to(root_abg.resolve())
                rel_pfad = f"NotesAbgelegt/{rel_obj.as_posix()}"
                rel_parts = rel_obj.parts
                ist_abgelegt = True
            except Exception:
                rel_pfad = p.as_posix()
                rel_parts = (p.name,)

        ist_akte = (
            len(rel_parts) >= 3
            and not rel_parts[0].startswith("_")
            and not rel_parts[1].startswith("_")
            and bool(_AKTEN_ORDNER_RE.match(rel_parts[0]) and _AKTEN_NR_ORDNER_RE.match(rel_parts[1]))
        )
        az_val = extrahiere_az_aus_markdown(inhalt)
        if not az_val and ist_akte and len(rel_parts) >= 3:
            az_val = f"{rel_parts[0]}/{rel_parts[1]}"
        kategorie_val = f"Akte {az_val}" if ist_akte else _kategorie_aus_rel_teilen(rel_parts[:-1])
        wv_code, wv_dt = extrahiere_wv_code_und_datum(inhalt)

        return {
            "rel_pfad": rel_pfad,
            "abs_pfad": str(p),
            "ist_abgelegt": ist_abgelegt,
            "ist_akte": ist_akte,
            "az": az_val,
            "kategorie": kategorie_val,
            "rubrum": extrahiere_rubrum_aus_markdown(inhalt),
            "titel": extrahiere_titel_aus_markdown(inhalt, p.name),
            "dateiname": p.name,
            "inhalt": inhalt_index,
            "wv_datum": wv_dt,
            "wv_code": wv_code,
            "mtime_ts": float(st.st_mtime),
            "groesse_kb": max(1, int(round(st.st_size / 1024.0))),
        }

    def indexiere_einzelne_notiz_pg(self, pfad: Path, inhalt: str | None = None, conn=None) -> bool:
        """Aktualisiert oder ergänzt eine einzelne Notiz im PostgreSQL-Volltextindex."""
        p = Path(pfad)
        if not p.exists() or not p.is_file() or p.suffix.lower() != ".md":
            return False

        own_conn = False
        if conn is None:
            conn = self._hole_pg_verbindung()
            own_conn = True
        if conn is None:
            return False

        try:
            if not self._pg_schema_initialisiert:
                if not self.ensure_postgres_volltext_index(conn=conn):
                    return False
            meta = self._berechne_index_metadaten(p, inhalt=inhalt)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO public.notizen_suchindex (
                        rel_pfad, abs_pfad, ist_abgelegt, ist_akte, az, kategorie,
                        rubrum, titel, dateiname, inhalt, wv_datum, wv_code,
                        mtime_ts, groesse_kb, aktualisiert_am
                    ) VALUES (
                        %(rel_pfad)s, %(abs_pfad)s, %(ist_abgelegt)s, %(ist_akte)s, %(az)s, %(kategorie)s,
                        %(rubrum)s, %(titel)s, %(dateiname)s, %(inhalt)s, %(wv_datum)s, %(wv_code)s,
                        %(mtime_ts)s, %(groesse_kb)s, NOW()
                    )
                    ON CONFLICT (rel_pfad) DO UPDATE SET
                        abs_pfad = EXCLUDED.abs_pfad,
                        ist_abgelegt = EXCLUDED.ist_abgelegt,
                        ist_akte = EXCLUDED.ist_akte,
                        az = EXCLUDED.az,
                        kategorie = EXCLUDED.kategorie,
                        rubrum = EXCLUDED.rubrum,
                        titel = EXCLUDED.titel,
                        dateiname = EXCLUDED.dateiname,
                        inhalt = EXCLUDED.inhalt,
                        wv_datum = EXCLUDED.wv_datum,
                        wv_code = EXCLUDED.wv_code,
                        mtime_ts = EXCLUDED.mtime_ts,
                        groesse_kb = EXCLUDED.groesse_kb,
                        aktualisiert_am = NOW()
                    """,
                    meta,
                )
            conn.commit()
            return True
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            return False
        finally:
            if own_conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def entferne_notiz_aus_pg_index(self, pfad: Path, conn=None) -> bool:
        """Entfernt einen gelöschten oder verschobenen Notizpfad aus `public.notizen_suchindex`."""
        p = Path(pfad)
        own_conn = False
        if conn is None:
            conn = self._hole_pg_verbindung()
            own_conn = True
        if conn is None:
            return False

        rel_kandidaten = {p.as_posix()}
        try:
            rel_kandidaten.add(p.resolve().relative_to(self.notes_root(abgelegt=False).resolve()).as_posix())
        except Exception:
            pass
        try:
            rel_kandidaten.add(f"NotesAbgelegt/{p.resolve().relative_to(self.notes_root(abgelegt=True).resolve()).as_posix()}")
        except Exception:
            pass

        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM public.notizen_suchindex
                    WHERE rel_pfad = ANY(%s) OR abs_pfad = %s
                    """,
                    (list(rel_kandidaten), str(p)),
                )
            conn.commit()
            return True
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            return False
        finally:
            if own_conn:
                try:
                    conn.close()
                except Exception:
                    pass

    def baue_postgres_suchindex_neu(
        self,
        *,
        include_abgelegt: bool = False,
        include_privat: bool = True,
    ) -> dict[str, Any]:
        """
        Erstellt/aktualisiert den PostgreSQL-Volltextindex (`public.notizen_suchindex` + GIN-Index)
        für alle Notizen im Dateisystem und bereinigt verwaiste Index-Einträge.
        """
        conn = self._hole_pg_verbindung()
        if conn is None:
            return {"ok": False, "anzahl": 0, "hinweis": "Keine PostgreSQL-Verbindung konfiguriert."}

        try:
            if not self.ensure_postgres_volltext_index(conn=conn):
                return {"ok": False, "anzahl": 0, "hinweis": "PostgreSQL-Volltexttabelle/GIN-Index konnte nicht angelegt werden."}

            roots: list[tuple[Path, bool]] = [(self.notes_root(abgelegt=False), False)]
            if include_abgelegt:
                roots.append((self.notes_root(abgelegt=True), True))

            aktive_rel_pfade: set[str] = set()
            anzahl = 0
            with conn.cursor() as cur:
                for root_dir, _abg in roots:
                    if not root_dir.exists() or not root_dir.is_dir():
                        continue
                    for md_file in root_dir.rglob("*.md"):
                        if not md_file.is_file():
                            continue
                        try:
                            rel_parts = md_file.relative_to(root_dir).parts
                        except ValueError:
                            continue
                        if not rel_parts:
                            continue
                        top = rel_parts[0]
                        if top in ("_vorlagen", "_verworfen"):
                            continue
                        if top == "_privat" and not include_privat:
                            continue
                        meta = self._berechne_index_metadaten(md_file)
                        aktive_rel_pfade.add(meta["rel_pfad"])
                        cur.execute(
                            """
                            INSERT INTO public.notizen_suchindex (
                                rel_pfad, abs_pfad, ist_abgelegt, ist_akte, az, kategorie,
                                rubrum, titel, dateiname, inhalt, wv_datum, wv_code,
                                mtime_ts, groesse_kb, aktualisiert_am
                            ) VALUES (
                                %(rel_pfad)s, %(abs_pfad)s, %(ist_abgelegt)s, %(ist_akte)s, %(az)s, %(kategorie)s,
                                %(rubrum)s, %(titel)s, %(dateiname)s, %(inhalt)s, %(wv_datum)s, %(wv_code)s,
                                %(mtime_ts)s, %(groesse_kb)s, NOW()
                            )
                            ON CONFLICT (rel_pfad) DO UPDATE SET
                                abs_pfad = EXCLUDED.abs_pfad,
                                ist_abgelegt = EXCLUDED.ist_abgelegt,
                                ist_akte = EXCLUDED.ist_akte,
                                az = EXCLUDED.az,
                                kategorie = EXCLUDED.kategorie,
                                rubrum = EXCLUDED.rubrum,
                                titel = EXCLUDED.titel,
                                dateiname = EXCLUDED.dateiname,
                                inhalt = EXCLUDED.inhalt,
                                wv_datum = EXCLUDED.wv_datum,
                                wv_code = EXCLUDED.wv_code,
                                mtime_ts = EXCLUDED.mtime_ts,
                                groesse_kb = EXCLUDED.groesse_kb,
                                aktualisiert_am = NOW()
                            """,
                            meta,
                        )
                        anzahl += 1

                if aktive_rel_pfade:
                    if include_abgelegt:
                        cur.execute(
                            "DELETE FROM public.notizen_suchindex WHERE NOT (rel_pfad = ANY(%s))",
                            (list(aktive_rel_pfade),),
                        )
                    else:
                        cur.execute(
                            "DELETE FROM public.notizen_suchindex WHERE ist_abgelegt = FALSE AND NOT (rel_pfad = ANY(%s))",
                            (list(aktive_rel_pfade),),
                        )
                else:
                    if include_abgelegt:
                        cur.execute("DELETE FROM public.notizen_suchindex")
                    else:
                        cur.execute("DELETE FROM public.notizen_suchindex WHERE ist_abgelegt = FALSE")

            conn.commit()
            return {"ok": True, "anzahl": anzahl, "hinweis": f"{anzahl} Notizen in PostgreSQL indexiert."}
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            return {"ok": False, "anzahl": 0, "hinweis": str(exc)}
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def suche_notizen_volltext(
        self,
        suchtext: str,
        *,
        nur_aktenlose: bool = False,
        include_privat: bool = True,
        include_abgelegt: bool = False,
        kategorie_filter: str = "",
        limit: int = 250,
    ) -> tuple[list[AktenNotiz], str]:
        """
        Volltextsuche über alle Notizen mit automatischer Wildcard-/Präfix-Übersetzung
        (`*` -> PostgreSQL `to_tsquery('german', '...:*')` + `ILIKE`-Fallback für Teilwörter/AZ).
        Liefert `(ergebnisliste, quelle)` mit `quelle` in `('postgres', 'dateisystem')`.
        """
        query_raw = (suchtext or "").strip()
        ts_query = suchbegriff_zu_pg_tsquery(query_raw, auto_prefix=True)
        like_muster = suchbegriff_zu_like_muster(query_raw)
        kat_clean = (kategorie_filter or "").strip()

        conn = self._hole_pg_verbindung()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('public.notizen_suchindex')")
                    reg_row = cur.fetchone()
                    if not reg_row or not reg_row[0]:
                        raise RuntimeError("PG-Index noch nicht über Button PG-Index erstellt")
                    cur.execute("SELECT COUNT(*) FROM public.notizen_suchindex")
                    cnt_row = cur.fetchone()
                    if not cnt_row or int(cnt_row[0] or 0) == 0:
                        raise RuntimeError("PG-Index ist noch leer")

                    where_clauses: list[str] = ["1=1"]
                    params: list[Any] = []

                    if not include_abgelegt:
                        where_clauses.append("ist_abgelegt = FALSE")
                    if nur_aktenlose:
                        where_clauses.append("ist_akte = FALSE")
                    if not include_privat:
                        where_clauses.append("LOWER(kategorie) <> 'privat' AND LOWER(kategorie) NOT LIKE 'privat/%'")
                    if kat_clean and kat_clean.lower() != "alle":
                        where_clauses.append("(LOWER(kategorie) = LOWER(%s) OR LOWER(kategorie) LIKE LOWER(%s))")
                        params.extend([kat_clean, f"{kat_clean}/%"])

                    if ts_query or like_muster:
                        sub_conds: list[str] = []
                        if ts_query:
                            sub_conds.append("suchvektor @@ to_tsquery('german', %s)")
                            params.append(ts_query)
                        if like_muster:
                            like_and: list[str] = []
                            for pat in like_muster:
                                like_and.append(
                                    "(titel ILIKE %s ESCAPE '\\' OR az ILIKE %s ESCAPE '\\' "
                                    "OR rubrum ILIKE %s ESCAPE '\\' OR kategorie ILIKE %s ESCAPE '\\' "
                                    "OR dateiname ILIKE %s ESCAPE '\\' OR inhalt ILIKE %s ESCAPE '\\')"
                                )
                                params.extend([pat, pat, pat, pat, pat, pat])
                            sub_conds.append("(" + " AND ".join(like_and) + ")")
                        where_clauses.append("(" + " OR ".join(sub_conds) + ")")

                    if ts_query:
                        rank_sql = "ts_rank_cd(suchvektor, to_tsquery('german', %s))"
                        headline_sql = (
                            "ts_headline('german', coalesce(inhalt, ''), to_tsquery('german', %s), "
                            "'MaxWords=22, MinWords=8, ShortWord=2, HighlightAll=FALSE, StartSel=[, StopSel=]')"
                        )
                        select_params: list[Any] = [ts_query, ts_query]
                    else:
                        rank_sql = "0.0"
                        headline_sql = "LEFT(regexp_replace(coalesce(inhalt, ''), E'[\r\n]+', ' ', 'g'), 140)"
                        select_params = []

                    sql = f"""
                        SELECT
                            abs_pfad, ist_abgelegt, az, kategorie, rubrum, titel,
                            dateiname, inhalt, wv_datum, wv_code, mtime_ts, groesse_kb,
                            {rank_sql} AS rang,
                            {headline_sql} AS auszug
                        FROM public.notizen_suchindex
                        WHERE {' AND '.join(where_clauses)}
                        ORDER BY rang DESC, mtime_ts DESC, dateiname ASC
                        LIMIT %s
                    """
                    cur.execute(sql, [*select_params, *params, int(max(1, limit))])
                    rows = cur.fetchall()

                treffer: list[AktenNotiz] = []
                for row in rows:
                    pfad_obj = Path(str(row[0]))
                    if not pfad_obj.exists():
                        continue
                    notiz = AktenNotiz(
                        az=str(row[2] or ""),
                        titel=str(row[5] or pfad_obj.stem),
                        dateiname=str(row[6] or pfad_obj.name),
                        pfad=pfad_obj,
                        inhalt=_kuerze_text_fuer_suchindex(str(row[7] or ""), max_bytes=SUCHINDEX_MAX_TEXT_BYTES)[0],
                        mtime_ts=float(row[10] or 0.0),
                        groesse_kb=int(row[11] or 1),
                        ist_abgelegt=bool(row[1]),
                        rubrum=str(row[4] or ""),
                        wv_datum=row[8],
                        wv_code=str(row[9] or ""),
                        kategorie=str(row[3] or ""),
                        auszug=str(row[13] or ""),
                    )
                    treffer.append(notiz)
                return treffer, "postgres"
            except Exception:
                self._pg_schema_initialisiert = False
                try:
                    conn.rollback()
                except Exception:
                    pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

        # Fallback: Dateisystem-Suche mit Wildcards
        roots: list[tuple[Path, bool]] = [(self.notes_root(abgelegt=False), False)]
        if include_abgelegt:
            roots.append((self.notes_root(abgelegt=True), True))

        ergebnis: list[AktenNotiz] = []
        for root_dir, is_abg in roots:
            if not root_dir.exists() or not root_dir.is_dir():
                continue
            for md_file in root_dir.rglob("*.md"):
                if not md_file.is_file():
                    continue
                try:
                    rel_parts = md_file.relative_to(root_dir).parts
                except ValueError:
                    continue
                if not rel_parts:
                    continue
                top = rel_parts[0]
                if top in ("_vorlagen", "_verworfen"):
                    continue
                if top == "_privat" and not include_privat:
                    continue

                ist_akte = (
                    len(rel_parts) >= 3
                    and not rel_parts[0].startswith("_")
                    and not rel_parts[1].startswith("_")
                    and bool(_AKTEN_ORDNER_RE.match(rel_parts[0]) and _AKTEN_NR_ORDNER_RE.match(rel_parts[1]))
                )
                if nur_aktenlose and ist_akte:
                    continue

                notiz = self._baue_notiz_objekt(
                    md_file,
                    az_label=(f"{rel_parts[0]}/{rel_parts[1]}" if ist_akte and len(rel_parts) >= 3 else ""),
                    abgelegt=is_abg,
                )
                kat_val = f"Akte {notiz.az}" if ist_akte else _kategorie_aus_rel_teilen(rel_parts[:-1])
                notiz.kategorie = kat_val

                if kat_clean and kat_clean.lower() != "alle":
                    if not (kat_val.lower() == kat_clean.lower() or kat_val.lower().startswith(kat_clean.lower() + "/")):
                        continue

                haystack = f"{notiz.titel}\n{notiz.az}\n{notiz.rubrum}\n{kat_val}\n{notiz.dateiname}\n{notiz.inhalt}"
                if not _suchbegriff_passt_lokal(query_raw, haystack):
                    continue
                ergebnis.append(notiz)

        ergebnis.sort(key=lambda n: (-n.mtime_ts, n.dateiname.lower()))
        return ergebnis[: int(max(1, limit))], "dateisystem"

    def invalidiere_notiz_fristen_cache(self) -> None:
        self._notiz_fristen_cache = None

    def notes_root(self, abgelegt: bool = False) -> Path:
        ordner = "NotesAbgelegt" if abgelegt else "notes"
        return self.netz_pfad / ordner

    def sonder_ordner(self, name: str, erstellen: bool = False) -> Path:
        ziel = self.notes_root(abgelegt=False) / name
        if erstellen:
            ziel.mkdir(parents=True, exist_ok=True)
        return ziel

    def eingang_ordner(self) -> Path:
        return self.sonder_ordner("_Eingang")

    def verworfen_ordner(self) -> Path:
        return self.sonder_ordner("_verworfen")

    def allgemein_ordner(self) -> Path:
        return self.sonder_ordner("_allgemein")

    def vorlagen_ordner(self) -> Path:
        return self.sonder_ordner("_vorlagen")

    def privat_ordner(self) -> Path:
        return self.sonder_ordner("_privat")

    def ensure_sonder_ordner(self) -> None:
        root = self.notes_root(abgelegt=False)
        root.mkdir(parents=True, exist_ok=True)
        for name in SONDER_ORDNER_NAMEN:
            (root / name).mkdir(parents=True, exist_ok=True)

    def akten_notiz_ordner(self, az: str, abgelegt: bool = False) -> Path:
        nn, mmmm = _split_az_teile(az)
        return self.notes_root(abgelegt=abgelegt) / nn / mmmm

    def liste_vorlagen(self) -> list[Path]:
        vdir = self.vorlagen_ordner()
        if not vdir.exists() or not vdir.is_dir():
            return []
        return sorted([p for p in vdir.glob("*.md") if p.is_file()], key=lambda x: x.name.lower())

    def wende_vorlage_auf_text(
        self,
        vorlage_pfad: Path,
        *,
        az: str = "",
        rubrum: str = "",
        titel: str = "",
        wv_datum: date | None = None,
    ) -> str:
        roh = vorlage_pfad.read_text(encoding="utf-8", errors="replace")
        jetzt = datetime.now()
        wv_code = f"wv:{wv_datum.strftime('%d%m%y')}" if wv_datum else ""
        werte = {
            "az": az,
            "rubrum": rubrum,
            "titel": titel,
            "datum": jetzt.strftime("%d.%m.%Y"),
            "uhrzeit": jetzt.strftime("%H:%M"),
            "wv_datum": wv_datum.strftime("%d.%m.%Y") if wv_datum else "",
            "wv_code": wv_code,
        }
        return rendert_vorlage_platzhalter(roh, werte)

    def _baue_notiz_objekt(
        self,
        p: Path,
        az_label: str = "",
        abgelegt: bool = False,
        *,
        lade_inhalt: bool = True,
    ) -> AktenNotiz:
        st = p.stat()
        groesse_kb = max(1, int(round(st.st_size / 1024.0)))
        if not lade_inhalt and st.st_size > GROSSE_NOTIZ_SCHWELLWERT_BYTES:
            titel_txt, rubrum_txt, wv_code, wv_dt = lese_notiz_kopf_und_wv(p)
            return AktenNotiz(
                az=az_label.strip(),
                titel=titel_txt,
                dateiname=p.name,
                pfad=p,
                inhalt="",
                mtime_ts=float(st.st_mtime),
                groesse_kb=groesse_kb,
                ist_abgelegt=abgelegt,
                rubrum=rubrum_txt,
                wv_datum=wv_dt,
                wv_code=wv_code,
            )
        try:
            inhalt = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            inhalt = p.read_text(encoding="cp1252", errors="replace")
        wv_code, wv_dt = extrahiere_wv_code_und_datum(inhalt)
        rubrum_txt = extrahiere_rubrum_aus_markdown(inhalt)
        return AktenNotiz(
            az=az_label.strip(),
            titel=extrahiere_titel_aus_markdown(inhalt, p.name),
            dateiname=p.name,
            pfad=p,
            inhalt=inhalt,
            mtime_ts=float(st.st_mtime),
            groesse_kb=groesse_kb,
            ist_abgelegt=abgelegt,
            rubrum=rubrum_txt,
            wv_datum=wv_dt,
            wv_code=wv_code,
        )

    def _lese_notizen_aus_ordner(self, ordner: Path, az_label: str = "", abgelegt: bool = False) -> list[AktenNotiz]:
        if not ordner.exists() or not ordner.is_dir():
            return []
        ergebnis: list[AktenNotiz] = []
        for p in sorted(ordner.glob("*.md"), key=lambda item: item.name.lower()):
            if not p.is_file():
                continue
            ergebnis.append(self._baue_notiz_objekt(p, az_label=az_label, abgelegt=abgelegt))
        return ergebnis

    def liste_notizen_fuer_akte(self, az: str, abgelegt: bool = False) -> list[AktenNotiz]:
        ordner = self.akten_notiz_ordner(az, abgelegt=abgelegt)
        return self._lese_notizen_aus_ordner(ordner, az_label=az, abgelegt=abgelegt)

    def hat_wv_notiz_fuer_akte(self, az: str) -> bool:
        """Prüft gezielt im Akten-Notizordner, ob eine Markdown-Notiz mit 'wv:DDMMYY' vorliegt."""
        az_clean = (az or "").strip()
        if not az_clean:
            return False
        ordner = self.akten_notiz_ordner(az_clean, abgelegt=False)
        if not ordner.exists() or not ordner.is_dir():
            return False
        for md_file in ordner.glob("*.md"):
            if not md_file.is_file():
                continue
            try:
                inhalt = md_file.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            _, wv_dt = extrahiere_wv_code_und_datum(inhalt)
            if wv_dt is not None:
                return True
        return False

    def lade_notiz_fristen_fuer_akte_inkl_frontmatter(
        self,
        az: str,
        *,
        force_refresh: bool = False,
    ) -> list[NotizFristEintrag]:
        """Lädt Notiz-WVs für eine Akte aus dem Aktenordner UND (falls vorhanden) per Frontmatter-az."""
        az_clean = (az or "").strip()
        if not az_clean:
            return []
        az_key = _az_vergleichs_key(az_clean)
        az_low = az_clean.lower()
        by_pfad: dict[str, NotizFristEintrag] = {}

        for nf in self.lade_notiz_fristen_fuer_akte(az_clean):
            try:
                key = str(nf.pfad.resolve()).lower()
            except OSError:
                key = str(nf.pfad).lower()
            by_pfad[key] = nf

        for nf in self.lade_notiz_fristen(include_privat=True, force_refresh=force_refresh):
            nf_az = (nf.az or "").strip()
            if not nf_az:
                continue
            if nf_az.lower() == az_low or (az_key and _az_vergleichs_key(nf_az) == az_key):
                try:
                    key = str(nf.pfad.resolve()).lower()
                except OSError:
                    key = str(nf.pfad).lower()
                if key not in by_pfad:
                    by_pfad[key] = nf

        eintraege = list(by_pfad.values())
        eintraege.sort(key=lambda e: (e.wv_datum, e.titel.lower(), e.dateiname.lower()))
        for pos, item in enumerate(eintraege, start=1):
            item.id = pos
        return eintraege

    def lade_notiz_fristen_fuer_akte(self, az: str) -> list[NotizFristEintrag]:
        """
        Lädt Wiedervorlage-Codes ('wv:DDMMYY') gezielt nur aus dem Notizordner der
        angegebenen Akte (ohne vollständigen Baum-Scan über alle Akten).
        """
        az_clean = (az or "").strip()
        if not az_clean:
            return []
        ordner = self.akten_notiz_ordner(az_clean, abgelegt=False)
        if not ordner.exists() or not ordner.is_dir():
            return []

        eintraege: list[NotizFristEintrag] = []
        idx_counter = 1
        for md_file in sorted(ordner.glob("*.md"), key=lambda item: item.name.lower()):
            if not md_file.is_file():
                continue
            notiz = self._baue_notiz_objekt(md_file, az_label=az_clean, abgelegt=False)
            if notiz.wv_datum is None or not notiz.wv_code:
                continue
            az_aus_fm = ""
            m_az = re.search(r"^\s*az\s*:\s*(.+)$", notiz.inhalt, flags=re.IGNORECASE | re.MULTILINE)
            if m_az:
                az_aus_fm = m_az.group(1).strip()
            eintraege.append(
                NotizFristEintrag(
                    wv_datum=notiz.wv_datum,
                    wv_code=notiz.wv_code,
                    az=az_aus_fm or az_clean,
                    rubrum=notiz.rubrum,
                    titel=notiz.titel,
                    dateiname=notiz.dateiname,
                    pfad=notiz.pfad,
                    ordner_typ="akte",
                    mtime_ts=notiz.mtime_ts,
                    id=idx_counter,
                )
            )
            idx_counter += 1

        eintraege.sort(key=lambda e: (e.wv_datum, e.titel.lower(), e.id))
        for pos, item in enumerate(eintraege, start=1):
            item.id = pos
        return eintraege

    def liste_eingangs_notizen(self) -> list[AktenNotiz]:
        self.ensure_sonder_ordner()
        eintraege = self._lese_notizen_aus_ordner(self.eingang_ordner(), az_label="", abgelegt=False)
        eintraege.sort(key=lambda n: (n.mtime_ts, n.dateiname.lower()), reverse=True)
        return eintraege

    def anzahl_eingangs_notizen(self) -> int:
        ordner = self.eingang_ordner()
        if not ordner.exists() or not ordner.is_dir():
            return 0
        return sum(1 for p in ordner.glob("*.md") if p.is_file())

    @staticmethod
    def schlage_az_aus_notiz_vor(notiz: AktenNotiz) -> str:
        inhalt_sample = (notiz.inhalt or "")[:16384]
        text_quelle = f"{notiz.titel}\n{notiz.dateiname}\n{inhalt_sample}"
        m_az = re.search(r"\b(\d{2,4})\s*/\s*(\d{1,6})\b", text_quelle)
        if m_az:
            return f"{m_az.group(1)}/{m_az.group(2)}"
        m_dash = re.search(r"\bAZ\s*[:#]?\s*(\d{2,4})[-_](\d{1,6})\b", text_quelle, flags=re.IGNORECASE)
        if m_dash:
            return f"{m_dash.group(1)}/{m_dash.group(2)}"
        return ""

    def _naechster_freier_pfad(self, ziel_dir: Path, basis_name: str, exclude_path: Path | None = None) -> Path:
        kandidat = ziel_dir / f"{basis_name}.md"
        idx = 1
        while kandidat.exists():
            if exclude_path is not None:
                try:
                    if kandidat.resolve() == exclude_path.resolve():
                        return kandidat
                except OSError:
                    pass
            idx += 1
            kandidat = ziel_dir / f"{basis_name}_{idx}.md"
        return kandidat

    def erstelle_notiz(
        self,
        az: str,
        titel: str,
        inhalt: str = "",
        rubrum: str = "",
        vorlage_pfad: Path | None = None,
        wv_datum: date | None = None,
        sonder_ordner: str = "",
    ) -> Path:
        self.ensure_sonder_ordner()
        sonder_clean = (sonder_ordner or "").strip()
        if sonder_clean in ("_Eingang", "_verworfen", "_allgemein", "_privat"):
            ziel_dir = self.sonder_ordner(sonder_clean, erstellen=True)
        else:
            ziel_dir = self.akten_notiz_ordner(az, abgelegt=False)
            ziel_dir.mkdir(parents=True, exist_ok=True)

        body_teile: list[str] = []
        if vorlage_pfad is not None and vorlage_pfad.exists():
            body_teile.append(
                self.wende_vorlage_auf_text(
                    vorlage_pfad,
                    az=az,
                    rubrum=rubrum,
                    titel=titel,
                    wv_datum=wv_datum,
                ).strip()
            )
        if (inhalt or "").strip():
            body_teile.append((inhalt or "").strip())
        if wv_datum is not None:
            wv_tag = f"wv:{wv_datum.strftime('%d%m%y')}"
            verbundener_text = "\n".join(body_teile)
            if wv_tag.lower() not in verbundener_text.lower():
                body_teile.append(wv_tag)

        final_body = "\n\n".join(part for part in body_teile if part)
        dateiname_ohne_ext = Path(baue_notiz_dateiname(az or sonder_clean, rubrum=rubrum, titel=titel)).stem
        kandidat = self._naechster_freier_pfad(ziel_dir, dateiname_ohne_ext)

        md_text = formattiere_markdown_notiz(
            az=az,
            titel=titel,
            body=final_body,
            rubrum=rubrum,
        )
        _schreibe_utf8_sicher(kandidat, md_text)
        self.indexiere_einzelne_notiz_pg(kandidat, inhalt=md_text)
        self.invalidiere_notiz_fristen_cache()
        return kandidat

    def speichere_notiz(self, pfad: Path, inhalt: str) -> None:
        ziel = Path(pfad)
        _schreibe_utf8_sicher(ziel, inhalt or "")
        self.indexiere_einzelne_notiz_pg(ziel, inhalt=inhalt or "")
        self.invalidiere_notiz_fristen_cache()

    def notiz_akte_zuordnen(
        self,
        quell_pfad: Path,
        ziel_az: str,
        rubrum: str = "",
        abgelegt: bool = False,
        sonder_ordner: str = "",
    ) -> Path:
        """
        Überführt eine Notiz in die Zielakte (<nn>/<mmmm>) oder einen Sonderordner,
        aktualisiert Frontmatter und passt den Dateinamen (<az>_<rubrum10>_<slug>.md) an.
        """
        quelle = Path(quell_pfad)
        if not quelle.exists() or not quelle.is_file():
            raise FileNotFoundError(f"Notizdatei nicht gefunden: {quelle}")

        sonder_clean = (sonder_ordner or "").strip()
        if sonder_clean in ("_Eingang", "_verworfen", "_allgemein", "_privat"):
            ziel_dir = self.sonder_ordner(sonder_clean, erstellen=True)
            az_norm = normalisiere_aktenzeichen_eingabe(ziel_az)
            inhalt = quelle.read_text(encoding="utf-8", errors="replace")
            titel = extrahiere_titel_aus_markdown(inhalt, quelle.name)
            inhalt_mit_meta = _setze_metadaten_im_frontmatter(inhalt, az_norm, rubrum=rubrum)
            basis_name = Path(baue_notiz_dateiname(az_norm or sonder_clean, rubrum=rubrum, titel=titel)).stem
            ziel_pfad = self._naechster_freier_pfad(ziel_dir, basis_name, exclude_path=quelle)
            _schreibe_utf8_sicher(ziel_pfad, inhalt_mit_meta)
            if ziel_pfad.resolve() != quelle.resolve():
                self.entferne_notiz_aus_pg_index(quelle)
                quelle.unlink()
            self.indexiere_einzelne_notiz_pg(ziel_pfad, inhalt=inhalt_mit_meta)
            self.invalidiere_notiz_fristen_cache()
            return ziel_pfad

        az_norm = normalisiere_aktenzeichen_eingabe(ziel_az)
        if not az_norm:
            raise ValueError(f"Ungültiges Ziel-Aktenzeichen: {ziel_az}")

        try:
            inhalt = quelle.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            inhalt = quelle.read_text(encoding="cp1252", errors="replace")

        titel = extrahiere_titel_aus_markdown(inhalt, quelle.name)
        eff_rubrum = (rubrum or "").strip() or extrahiere_rubrum_aus_markdown(inhalt)
        inhalt_mit_meta = _setze_metadaten_im_frontmatter(inhalt, az_norm, rubrum=eff_rubrum)

        ziel_dir = self.akten_notiz_ordner(az_norm, abgelegt=abgelegt)
        ziel_dir.mkdir(parents=True, exist_ok=True)

        basis_name = Path(baue_notiz_dateiname(az_norm, rubrum=eff_rubrum, titel=titel)).stem
        ziel_pfad = self._naechster_freier_pfad(ziel_dir, basis_name, exclude_path=quelle)

        _schreibe_utf8_sicher(ziel_pfad, inhalt_mit_meta)

        if ziel_pfad.resolve() == quelle.resolve():
            self.indexiere_einzelne_notiz_pg(ziel_pfad, inhalt=inhalt_mit_meta)
            self.invalidiere_notiz_fristen_cache()
            return ziel_pfad

        last_err: OSError | None = None
        for attempt in range(4):
            try:
                os.chmod(str(quelle), 0o666)
            except OSError:
                pass
            try:
                self.entferne_notiz_aus_pg_index(quelle)
                quelle.unlink()
                last_err = None
                break
            except OSError as exc:
                last_err = exc
                if attempt < 3:
                    time.sleep(0.08 * (attempt + 1))
        if last_err is not None:
            raise PermissionError(
                f"Notiz wurde nach '{ziel_pfad}' kopiert, konnte aber aus dem Quellordner nicht entfernt werden: {last_err}"
            ) from last_err

        self.indexiere_einzelne_notiz_pg(ziel_pfad, inhalt=inhalt_mit_meta)
        self.invalidiere_notiz_fristen_cache()
        return ziel_pfad

    def notiz_verwerfen(self, pfad: Path) -> Path:
        """Verschiebt eine Notiz in den Ordner <netz>/notes/_verworfen."""
        self.ensure_sonder_ordner()
        quelle = Path(pfad)
        if not quelle.exists() or not quelle.is_file():
            raise FileNotFoundError(f"Notizdatei nicht gefunden: {quelle}")
        ziel_dir = self.verworfen_ordner()
        ziel_dir.mkdir(parents=True, exist_ok=True)
        ziel_pfad = ziel_dir / quelle.name
        if ziel_pfad.exists():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            ziel_pfad = ziel_dir / f"{quelle.stem}_{stamp}{quelle.suffix}"
        self.entferne_notiz_aus_pg_index(quelle)
        res = _verschiebe_datei_sicher(quelle, ziel_pfad)
        self.invalidiere_notiz_fristen_cache()
        return res

    def notiz_loeschen(self, pfad: Path) -> None:
        """Löscht eine Notizdatei endgültig."""
        ziel = Path(pfad)
        if not ziel.exists() or not ziel.is_file():
            raise FileNotFoundError(f"Notizdatei nicht gefunden: {ziel}")
        try:
            os.chmod(str(ziel), 0o666)
        except OSError:
            pass
        self.entferne_notiz_aus_pg_index(ziel)
        ziel.unlink()
        self.invalidiere_notiz_fristen_cache()

    def _verschiebe_baum(self, quell_dir: Path, ziel_dir: Path) -> int:
        if not quell_dir.exists() or not quell_dir.is_dir():
            return 0
        verschoben = 0
        for item in list(quell_dir.iterdir()):
            if item.name.startswith("_"):
                continue
            if item.is_dir():
                verschoben += self._verschiebe_baum(item, ziel_dir / item.name)
                try:
                    if not any(item.iterdir()):
                        item.rmdir()
                except OSError:
                    pass
            elif item.is_file():
                ziel_dir.mkdir(parents=True, exist_ok=True)
                ziel_file = ziel_dir / item.name
                if ziel_file.exists():
                    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                    ziel_file = ziel_dir / f"{item.stem}_{stamp}{item.suffix}"
                self.entferne_notiz_aus_pg_index(item)
                shutil.move(str(item), str(ziel_file))
                self.indexiere_einzelne_notiz_pg(ziel_file)
                verschoben += 1
        try:
            if quell_dir.exists() and not any(quell_dir.iterdir()):
                quell_dir.rmdir()
        except OSError:
            pass
        return verschoben

    def notizen_ablegen(self, az: str) -> int:
        """Verschiebt Notizen einer Akte von <netz>/notes nach <netz>/NotesAbgelegt."""
        src = self.akten_notiz_ordner(az, abgelegt=False)
        dst = self.akten_notiz_ordner(az, abgelegt=True)
        res = self._verschiebe_baum(src, dst)
        self.invalidiere_notiz_fristen_cache()
        return res

    def notizen_wiederherstellen(self, az: str) -> int:
        """Verschiebt Notizen einer Akte von <netz>/NotesAbgelegt zurück nach <netz>/notes."""
        src = self.akten_notiz_ordner(az, abgelegt=True)
        dst = self.akten_notiz_ordner(az, abgelegt=False)
        res = self._verschiebe_baum(src, dst)
        self.invalidiere_notiz_fristen_cache()
        return res

    def lade_notiz_fristen(
        self,
        include_privat: bool = True,
        force_refresh: bool = False,
        max_cache_alter_sek: float = 20.0,
    ) -> list[NotizFristEintrag]:
        """
        Durchsucht Notizen nach Wiedervorlage-Codes ('wv:DDMMYY') und liefert
        sortierte NotizFristEintrag-Objekte für die Einblendung in der Fristenliste.
        Nutzt einen kurzzeitigen In-Memory-Cache, um redundante Netzlaufwerk-Scans zu vermeiden.
        """
        now_ts = time.monotonic()
        if (
            not force_refresh
            and self._notiz_fristen_cache is not None
            and self._notiz_fristen_cache[0] == bool(include_privat)
            and (now_ts - self._notiz_fristen_cache[1]) < max_cache_alter_sek
        ):
            return list(self._notiz_fristen_cache[2])

        root = self.notes_root(abgelegt=False)
        if not root.exists() or not root.is_dir():
            return []

        eintraege: list[NotizFristEintrag] = []
        idx_counter = 1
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

            notiz = self._baue_notiz_objekt(md_file, az_label="", abgelegt=False)
            if notiz.wv_datum is None or not notiz.wv_code:
                continue

            az_aus_fm = ""
            m_az = re.search(r"^\s*az\s*:\s*(.+)$", notiz.inhalt, flags=re.IGNORECASE | re.MULTILINE)
            if m_az:
                az_aus_fm = m_az.group(1).strip()

            ordner_typ = top if top in SONDER_ORDNER_NAMEN else "akte"
            if ordner_typ == "akte" and not az_aus_fm and len(rel_parts) >= 3:
                az_aus_fm = f"{rel_parts[0]}/{rel_parts[1]}"

            eintraege.append(
                NotizFristEintrag(
                    wv_datum=notiz.wv_datum,
                    wv_code=notiz.wv_code,
                    az=az_aus_fm,
                    rubrum=notiz.rubrum,
                    titel=notiz.titel,
                    dateiname=notiz.dateiname,
                    pfad=notiz.pfad,
                    ordner_typ=ordner_typ,
                    mtime_ts=notiz.mtime_ts,
                    id=idx_counter,
                )
            )
            idx_counter += 1

        eintraege.sort(key=lambda e: (e.wv_datum, e.az.lower(), e.titel.lower(), e.id))
        for pos, item in enumerate(eintraege, start=1):
            item.id = pos
        self._notiz_fristen_cache = (bool(include_privat), now_ts, list(eintraege))
        return eintraege
