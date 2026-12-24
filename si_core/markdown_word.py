# -*- coding: utf-8 -*-
r"""
Markdown-zu-HTML/Word-Konverter und Win32-HTML-Zwischenablage für SokoIur (si_core).

Wandelt Markdown (Überschriften, Absätze, Fett/Kursiv/Durchgestrichen/Inline-Code,
Codeblöcke, Blockzitate, geordnete & ungeordnete Listen, Trennlinien, Links sowie
Pipe-Tabellen inkl. Spaltenausrichtung) ohne externe Abhängigkeiten in sauberes,
Word-kompatibles HTML um und legt dieses als CF_HTML + CF_UNICODETEXT in der
Windows-Zwischenablage ab (mit Tkinter-Fallback auf anderen Plattformen).
"""
from __future__ import annotations

import ctypes
import html
import platform
import re
from typing import Sequence

_INLINE_TOKEN_RE = re.compile(
    r"(`[^`]+`)"
    r"|(\*\*\*[^*\n]+?\*\*\*|___[^_\n]+?___)"
    r"|(\*\*[^*\n]+?\*\*|__[^_\n]+?__)"
    r"|(\*[^*\n]+?\*|_[^_\n]+?_)"
    r"|(~~[^~\n]+?~~)"
    r"|(\[[^\]]+\]\([^)]+\))"
)

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^(\s*)(\d+)[.)]\s+(.*)$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)\s*([A-Za-z0-9_+-]*)\s*$")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")


def _split_table_row(line: str) -> list[str]:
    """Zerlegt eine Markdown-Tabellenzeile unter Berücksichtigung von escaped Pipes."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]

    cells: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(buf).strip())
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _parse_table_alignments(sep_line: str) -> list[str] | None:
    """Prüft, ob eine Zeile eine gültige Tabellen-Trennlinie ist, und liefert Spaltenausrichtungen."""
    if "|" not in sep_line:
        return None
    cells = _split_table_row(sep_line)
    if not cells:
        return None
    aligns: list[str] = []
    for cell in cells:
        c = cell.strip()
        if not c or not _TABLE_SEP_CELL_RE.match(c):
            return None
        if c.startswith(":") and c.endswith(":"):
            aligns.append("center")
        elif c.endswith(":"):
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def _format_inline_markdown(text: str) -> str:
    """Konvertiert Inline-Markdown-Auszeichnungen in HTML."""
    if not text:
        return ""

    out: list[str] = []
    last = 0
    for m in _INLINE_TOKEN_RE.finditer(text):
        if m.start() > last:
            out.append(html.escape(text[last:m.start()]))

        token = m.group(0)
        if m.group(1):
            inner = html.escape(token[1:-1])
            out.append(
                f'<code style="font-family:Consolas,\'Courier New\',monospace;'
                f'background-color:#f1f5f9;padding:1pt 3pt;">{inner}</code>'
            )
        elif m.group(2):
            inner = _format_inline_markdown(token[3:-3])
            out.append(f"<strong><em>{inner}</em></strong>")
        elif m.group(3):
            inner = _format_inline_markdown(token[2:-2])
            out.append(f"<strong>{inner}</strong>")
        elif m.group(4):
            inner = _format_inline_markdown(token[1:-1])
            out.append(f"<em>{inner}</em>")
        elif m.group(5):
            inner = _format_inline_markdown(token[2:-2])
            out.append(f"<s>{inner}</s>")
        elif m.group(6):
            bracket_end = token.find("](")
            label = _format_inline_markdown(token[1:bracket_end])
            url = token[bracket_end + 2 : -1].strip()
            url_lower = url.lower()
            if url_lower.startswith(("http://", "https://", "mailto:", "tel:")):
                safe_url = html.escape(url, quote=True)
                out.append(f'<a href="{safe_url}" style="color:#1d4ed8;text-decoration:underline;">{label}</a>')
            else:
                out.append(label)

        last = m.end()

    if last < len(text):
        out.append(html.escape(text[last:]))

    return "".join(out)


def _render_paragraph_lines(lines: Sequence[str]) -> str:
    """Rendert Absatzzeilen; zwei Leerzeichen am Zeilenende erzeugen <br>."""
    rendered_parts: list[str] = []
    for idx, raw in enumerate(lines):
        hard_break = raw.endswith("  ")
        cleaned = raw.strip()
        formatted = _format_inline_markdown(cleaned)
        if idx < len(lines) - 1:
            rendered_parts.append(formatted + ("<br>\n" if hard_break else " "))
        else:
            rendered_parts.append(formatted)
    return f'<p style="margin:0 0 8pt 0;line-height:1.35;">{"".join(rendered_parts)}</p>'


def _render_table(header_cells: Sequence[str], alignments: Sequence[str], body_rows: Sequence[Sequence[str]]) -> str:
    """Erzeugt eine Word-freundliche HTML-Tabelle mit expliziten Rahmen und Polsterung."""
    col_count = max(len(header_cells), len(alignments), max((len(r) for r in body_rows), default=0))
    norm_aligns = [alignments[i] if i < len(alignments) else "left" for i in range(col_count)]

    parts: list[str] = [
        '<table border="1" cellspacing="0" cellpadding="5" '
        'style="border-collapse:collapse;border:1pt solid #64748b;margin:8pt 0 10pt 0;width:100%;">'
    ]

    parts.append("<thead><tr>")
    for c_idx in range(col_count):
        raw_val = header_cells[c_idx] if c_idx < len(header_cells) else ""
        align = norm_aligns[c_idx]
        cell_html = _format_inline_markdown(raw_val) if raw_val else "&nbsp;"
        parts.append(
            f'<th align="{align}" '
            f'style="border:1pt solid #64748b;background-color:#e2e8f0;font-weight:bold;'
            f'text-align:{align};padding:4pt 6pt;vertical-align:top;">{cell_html}</th>'
        )
    parts.append("</tr></thead>")

    if body_rows:
        parts.append("<tbody>")
        for r_idx, row in enumerate(body_rows):
            bg = "#ffffff" if r_idx % 2 == 0 else "#f8fafc"
            parts.append("<tr>")
            for c_idx in range(col_count):
                raw_val = row[c_idx] if c_idx < len(row) else ""
                align = norm_aligns[c_idx]
                cell_html = _format_inline_markdown(raw_val) if raw_val else "&nbsp;"
                parts.append(
                    f'<td align="{align}" '
                    f'style="border:1pt solid #94a3b8;background-color:{bg};'
                    f'text-align:{align};padding:4pt 6pt;vertical-align:top;">{cell_html}</td>'
                )
            parts.append("</tr>")
        parts.append("</tbody>")

    parts.append("</table>")
    return "\n".join(parts)


def markdown_zu_word_html_fragment(markdown_text: str) -> str:
    """Wandelt Markdown-Text in ein sauber formatiertes HTML-Fragment für Microsoft Word um."""
    normalized = (markdown_text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    n = len(lines)
    i = 0
    blocks: list[str] = []

    heading_styles = {
        1: "font-size:16pt;font-weight:bold;margin:14pt 0 6pt 0;color:#0f172a;",
        2: "font-size:13.5pt;font-weight:bold;margin:12pt 0 5pt 0;color:#1e293b;",
        3: "font-size:11.5pt;font-weight:bold;margin:10pt 0 4pt 0;color:#1e293b;",
        4: "font-size:11pt;font-weight:bold;margin:8pt 0 3pt 0;color:#334155;",
        5: "font-size:10.5pt;font-weight:bold;margin:6pt 0 3pt 0;color:#334155;",
        6: "font-size:10pt;font-weight:bold;font-style:italic;margin:6pt 0 3pt 0;color:#475569;",
    }

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        m_fence = _FENCE_RE.match(line)
        if m_fence:
            fence_marker = m_fence.group(1)
            i += 1
            code_lines: list[str] = []
            while i < n and not lines[i].strip().startswith(fence_marker):
                code_lines.append(lines[i])
                i += 1
            if i < n and lines[i].strip().startswith(fence_marker):
                i += 1
            escaped_code = html.escape("\n".join(code_lines))
            blocks.append(
                '<pre style="font-family:Consolas,\'Courier New\',monospace;font-size:9.5pt;'
                'background-color:#f8fafc;border:1pt solid #cbd5e1;padding:6pt 8pt;margin:6pt 0 8pt 0;'
                f'white-space:pre-wrap;">{escaped_code}</pre>'
            )
            continue

        m_head = _HEADING_RE.match(stripped)
        if m_head:
            level = len(m_head.group(1))
            title_html = _format_inline_markdown(m_head.group(2))
            st = heading_styles.get(level, heading_styles[3])
            blocks.append(f'<h{level} style="{st}">{title_html}</h{level}>')
            i += 1
            continue

        if _HR_RE.match(line):
            blocks.append('<hr style="border:none;border-top:1pt solid #94a3b8;margin:10pt 0;">')
            i += 1
            continue

        if "|" in line and (i + 1) < n:
            aligns = _parse_table_alignments(lines[i + 1])
            if aligns is not None:
                header_cells = _split_table_row(line)
                i += 2
                body_rows: list[list[str]] = []
                while i < n:
                    row_line = lines[i]
                    if not row_line.strip() or "|" not in row_line:
                        break
                    if _HEADING_RE.match(row_line.strip()) or _FENCE_RE.match(row_line):
                        break
                    body_rows.append(_split_table_row(row_line))
                    i += 1
                blocks.append(_render_table(header_cells, aligns, body_rows))
                continue

        if _QUOTE_RE.match(line):
            quote_lines: list[str] = []
            while i < n:
                mq = _QUOTE_RE.match(lines[i])
                if not mq:
                    break
                quote_lines.append(mq.group(1))
                i += 1
            inner_html = markdown_zu_word_html_fragment("\n".join(quote_lines))
            blocks.append(
                '<blockquote style="border-left:3pt solid #64748b;margin:6pt 0 8pt 8pt;'
                f'padding:2pt 0 2pt 10pt;color:#334155;">{inner_html}</blockquote>'
            )
            continue

        if _UL_RE.match(line):
            items: list[str] = []
            while i < n:
                mul = _UL_RE.match(lines[i])
                if not mul:
                    break
                item_text = mul.group(2).strip()
                i += 1
                while (
                    i < n
                    and lines[i].strip()
                    and not _UL_RE.match(lines[i])
                    and not _OL_RE.match(lines[i])
                    and not _HEADING_RE.match(lines[i].strip())
                    and not _QUOTE_RE.match(lines[i])
                    and not _FENCE_RE.match(lines[i])
                    and lines[i].startswith(("  ", "\t"))
                ):
                    item_text += " " + lines[i].strip()
                    i += 1
                items.append(f'<li style="margin:0 0 3pt 0;">{_format_inline_markdown(item_text)}</li>')
            blocks.append(f'<ul style="margin:4pt 0 8pt 18pt;padding:0;">{"".join(items)}</ul>')
            continue

        m_ol_first = _OL_RE.match(line)
        if m_ol_first:
            start_num = int(m_ol_first.group(2))
            items = []
            while i < n:
                mol = _OL_RE.match(lines[i])
                if not mol:
                    break
                item_text = mol.group(3).strip()
                i += 1
                while (
                    i < n
                    and lines[i].strip()
                    and not _UL_RE.match(lines[i])
                    and not _OL_RE.match(lines[i])
                    and not _HEADING_RE.match(lines[i].strip())
                    and not _QUOTE_RE.match(lines[i])
                    and not _FENCE_RE.match(lines[i])
                    and lines[i].startswith(("  ", "\t"))
                ):
                    item_text += " " + lines[i].strip()
                    i += 1
                items.append(f'<li style="margin:0 0 3pt 0;">{_format_inline_markdown(item_text)}</li>')
            start_attr = f' start="{start_num}"' if start_num != 1 else ""
            blocks.append(f'<ol{start_attr} style="margin:4pt 0 8pt 18pt;padding:0;">{"".join(items)}</ol>')
            continue

        para_lines: list[str] = []
        while i < n:
            cur = lines[i]
            if not cur.strip():
                break
            if para_lines:
                if (
                    _HEADING_RE.match(cur.strip())
                    or _HR_RE.match(cur)
                    or _FENCE_RE.match(cur)
                    or _QUOTE_RE.match(cur)
                    or _UL_RE.match(cur)
                    or _OL_RE.match(cur)
                ):
                    break
                if "|" in cur and (i + 1) < n and _parse_table_alignments(lines[i + 1]) is not None:
                    break
            para_lines.append(cur)
            i += 1
        blocks.append(_render_paragraph_lines(para_lines))

    return "\n".join(blocks)


def markdown_zu_word_html_dokument(
    markdown_text: str,
    *,
    schriftart: str = "Calibri",
    schriftgroesse_pt: int = 11,
) -> str:
    """Erstellt ein vollständiges HTML-Dokument inkl. StartFragment/EndFragment-Markern für Word."""
    fragment = markdown_zu_word_html_fragment(markdown_text)
    safe_font = html.escape(schriftart or "Calibri", quote=True)
    pt = max(8, min(24, int(schriftgroesse_pt)))
    return (
        "<!DOCTYPE html>\n"
        '<html lang="de">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        "<style>\n"
        f"body {{ font-family: '{safe_font}', 'Segoe UI', Arial, sans-serif; font-size: {pt}pt; color: #111827; }}\n"
        "table { border-collapse: collapse; }\n"
        "td, th { border: 1pt solid #64748b; padding: 4pt 6pt; }\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        "<!--StartFragment-->\n"
        f"{fragment}\n"
        "<!--EndFragment-->\n"
        "</body>\n"
        "</html>"
    )


def baue_win32_cf_html_payload(html_dokument: str) -> bytes:
    """Erzeugt den UTF-8-kodierten CF_HTML-Header + Body nach Microsoft-Spezifikation."""
    html_bytes = html_dokument.encode("utf-8")
    start_marker = b"<!--StartFragment-->"
    end_marker = b"<!--EndFragment-->"

    idx_start = html_bytes.find(start_marker)
    idx_end = html_bytes.find(end_marker)
    if idx_start >= 0:
        frag_rel_start = idx_start + len(start_marker)
    else:
        frag_rel_start = 0
    if idx_end >= 0:
        frag_rel_end = idx_end
    else:
        frag_rel_end = len(html_bytes)

    header_template = (
        "Version:0.9\r\n"
        "StartHTML:{:010d}\r\n"
        "EndHTML:{:010d}\r\n"
        "StartFragment:{:010d}\r\n"
        "EndFragment:{:010d}\r\n"
    )
    dummy_header = header_template.format(0, 0, 0, 0).encode("ascii")
    header_len = len(dummy_header)

    start_html = header_len
    end_html = header_len + len(html_bytes)
    start_fragment = header_len + frag_rel_start
    end_fragment = header_len + frag_rel_end

    real_header = header_template.format(
        start_html,
        end_html,
        start_fragment,
        end_fragment,
    ).encode("ascii")
    return real_header + html_bytes


def _kopiere_win32_html_und_text(cf_html_bytes: bytes, plain_text: str) -> None:
    """Schreibt CF_HTML und CF_UNICODETEXT gleichzeitig in die Windows-Zwischenablage."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    GMEM_MOVEABLE = 0x0002
    CF_UNICODETEXT = 13

    user32.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
    user32.RegisterClipboardFormatW.restype = ctypes.c_uint

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_bool
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_bool
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p

    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    cf_html_id = user32.RegisterClipboardFormatW("HTML Format")
    if not cf_html_id:
        raise OSError("Windows-Zwischenablageformat 'HTML Format' konnte nicht registriert werden.")

    def _alloc_bytes(raw_data: bytes) -> int:
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw_data))
        if not h_mem:
            raise MemoryError("GlobalAlloc für Zwischenablage fehlgeschlagen.")
        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            kernel32.GlobalFree(h_mem)
            raise MemoryError("GlobalLock für Zwischenablage fehlgeschlagen.")
        try:
            ctypes.memmove(ptr, raw_data, len(raw_data))
        finally:
            kernel32.GlobalUnlock(h_mem)
        return h_mem

    html_buf = cf_html_bytes + b"\x00"
    text_buf = (plain_text or "").replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-16-le") + b"\x00\x00"

    if not user32.OpenClipboard(None):
        raise OSError("Windows-Zwischenablage konnte nicht geöffnet werden (möglicherweise durch anderes Programm gesperrt).")

    try:
        if not user32.EmptyClipboard():
            raise OSError("Windows-Zwischenablage konnte nicht geleert werden.")

        h_html = _alloc_bytes(html_buf)
        if not user32.SetClipboardData(cf_html_id, h_html):
            kernel32.GlobalFree(h_html)
            raise OSError("SetClipboardData für HTML Format fehlgeschlagen.")

        h_txt = _alloc_bytes(text_buf)
        if not user32.SetClipboardData(CF_UNICODETEXT, h_txt):
            kernel32.GlobalFree(h_txt)
            raise OSError("SetClipboardData für CF_UNICODETEXT fehlgeschlagen.")
    finally:
        user32.CloseClipboard()


def kopiere_markdown_fuer_word_in_zwischenablage(
    markdown_text: str,
    *,
    tk_widget=None,
    schriftart: str = "Calibri",
    schriftgroesse_pt: int = 11,
) -> str:
    """
    Konvertiert Markdown in Word-kompatibles HTML und kopiert es in die Zwischenablage.

    Unter Windows wird nativ CF_HTML ('HTML Format') + CF_UNICODETEXT gesetzt,
    sodass Microsoft Word Überschriften, Listen, Fett/Kursiv, Zitate, Code und
    Tabellen inkl. Rahmen direkt beim Einfügen (Strg+V) übernimmt.
    Gibt das erzeugte HTML-Dokument zurück.
    """
    html_doc = markdown_zu_word_html_dokument(
        markdown_text,
        schriftart=schriftart,
        schriftgroesse_pt=schriftgroesse_pt,
    )
    if platform.system() == "Windows":
        cf_html_bytes = baue_win32_cf_html_payload(html_doc)
        _kopiere_win32_html_und_text(cf_html_bytes, markdown_text)
    elif tk_widget is not None:
        tk_widget.clipboard_clear()
        tk_widget.clipboard_append(markdown_text)
        tk_widget.update()
    else:
        raise RuntimeError("Zwischenablage-Zugriff außerhalb von Windows erfordert ein Tk-Widget.")
    return html_doc
