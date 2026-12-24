# -*- coding: utf-8 -*-
r"""
Wiederverwendbarer Tkinter-Markdown-Renderer und Viewer/Editor für SokoIur (si_core).

Rendert Markdown-Dokumente in einem tk.Text-Widget sauber formatiert ohne sichtbare
Markdown-Syntaxzeichen (#, **, *, ~~, `, ```, >, -, 1., Tabellen-Pipes, Link-Syntax),
unterstützt Links (inkl. interner Inhaltsverzeichnis-Anker #... sowie Auto-URLs) und
Pipe-Tabellen mit Spaltenausrichtung sowie TOC-Generierung aus Überschriften.
"""
from __future__ import annotations

import os
import platform
import re
import subprocess
import tempfile
import tkinter as tk
import webbrowser
from pathlib import Path
import tkinter.font as tkfont
from tkinter import messagebox, ttk
from typing import Callable

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^(\s*)(\d+)[.)]\s+(.*)$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)\s*([A-Za-z0-9_+-]*)\s*$")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")

_INLINE_TOKEN_RE = re.compile(
    r"(`[^`]+`)"
    r"|(\*\*\*[^*\n]+?\*\*\*|___[^_\n]+?___)"
    r"|(\*\*[^*\n]+?\*\*|__[^_\n]+?__)"
    r"|(\*[^*\n]+?\*|_[^_\n]+?_)"
    r"|(~~[^~\n]+?~~)"
    r"|(\[[^\]]+\]\([^)]+\))"
    r"|(<(?:https?://|mailto:|tel:)[^>\s]+>)"
    r"|((?<![(\w/])https?://[^\s<>)\]]+)"
)


def _heading_slug(title: str, seen_counts: dict[str, int] | None = None) -> str:
    """Erzeugt einen GitHub-/Markdown-kompatiblen Anker-Slug aus einem Überschriftentext."""
    plain = _strip_inline_markdown_plain(title or "").strip().lower()
    umlaut_map = str.maketrans({
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
    })
    slug = plain.translate(umlaut_map)
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_]+", "-", slug).strip("-")
    if not slug:
        slug = "abschnitt"
    if seen_counts is not None:
        cnt = seen_counts.get(slug, 0)
        seen_counts[slug] = cnt + 1
        if cnt > 0:
            slug = f"{slug}-{cnt}"
    return slug


def generiere_markdown_toc(
    markdown_text: str,
    *,
    titel: str = "Inhalt",
    max_ebene: int = 4,
) -> str:
    """
    Erstellt aus allen Markdown-Überschriften (# .. ######) ein strukturiertes
    Markdown-Inhaltsverzeichnis mit internen Sprung-Links (#anker).
    Überschriften innerhalb von Codeblöcken sowie ein bereits vorhandenes
    Inhaltsverzeichnis werden ignoriert.
    """
    normalized = (markdown_text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    in_fence = False
    fence_marker = ""
    headings: list[tuple[int, str, str]] = []
    seen_slugs: dict[str, int] = {}

    for line in lines:
        m_fence = _FENCE_RE.match(line)
        if m_fence:
            marker = m_fence.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif line.strip().startswith(fence_marker):
                in_fence = False
                fence_marker = ""
            continue
        if in_fence:
            continue

        m_head = _HEADING_RE.match(line.strip())
        if not m_head:
            continue
        level = len(m_head.group(1))
        raw_title = m_head.group(2).strip()
        plain_title = _strip_inline_markdown_plain(raw_title).strip()
        if not plain_title:
            continue
        if plain_title.lower() in ("inhalt", "inhaltsverzeichnis", "table of contents", "toc"):
            continue
        slug = _heading_slug(plain_title, seen_slugs)
        if level <= max(1, int(max_ebene)):
            headings.append((level, plain_title, slug))

    if not headings:
        return ""

    min_level = min(lvl for lvl, _, _ in headings)
    toc_lines: list[str] = []
    if titel.strip():
        toc_lines.append(f"## {titel.strip()}")
        toc_lines.append("")
    for lvl, plain_title, slug in headings:
        indent = "  " * max(0, lvl - min_level)
        safe_label = plain_title.replace("[", "\\[").replace("]", "\\]")
        toc_lines.append(f"{indent}- [{safe_label}](#{slug})")
    toc_lines.append("")
    return "\n".join(toc_lines)


def _split_table_row(line: str) -> list[str]:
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


def _strip_inline_markdown_plain(text: str) -> str:
    """Entfernt Inline-Markdown-Syntaxzeichen für reine Längenberechnungen (z. B. Tabellen)."""
    if not text:
        return ""
    out: list[str] = []
    last = 0
    for m in _INLINE_TOKEN_RE.finditer(text):
        if m.start() > last:
            out.append(text[last:m.start()])
        token = m.group(0)
        if m.group(1):
            out.append(token[1:-1])
        elif m.group(2):
            out.append(token[3:-3])
        elif m.group(3):
            out.append(token[2:-2])
        elif m.group(4):
            out.append(token[1:-1])
        elif m.group(5):
            out.append(token[2:-2])
        elif m.group(6):
            bracket_end = token.find("](")
            out.append(token[1:bracket_end])
        elif m.group(7):
            out.append(token[1:-1])
        elif m.group(8):
            out.append(token)
        last = m.end()
    if last < len(text):
        out.append(text[last:])
    return "".join(out)


def _konfiguriere_markdown_tags(
    text_widget: tk.Text,
    *,
    schriftart: str = "Segoe UI",
    schriftgroesse: int = 10,
    mono_schriftart: str = "Consolas",
) -> None:
    base_size = max(8, int(schriftgroesse or 10))
    fam = (schriftart or "Segoe UI").strip()
    mono = (mono_schriftart or "Consolas").strip()

    text_widget.tag_configure("md_body", font=(fam, base_size), foreground="#0f172a")
    text_widget.tag_configure(
        "md_h1",
        font=(fam, base_size + 5, "bold"),
        foreground="#0f172a",
        spacing1=8,
        spacing3=4,
    )
    text_widget.tag_configure(
        "md_h2",
        font=(fam, base_size + 3, "bold"),
        foreground="#1e293b",
        spacing1=7,
        spacing3=3,
    )
    text_widget.tag_configure(
        "md_h3",
        font=(fam, base_size + 2, "bold"),
        foreground="#1e293b",
        spacing1=6,
        spacing3=2,
    )
    text_widget.tag_configure(
        "md_h4",
        font=(fam, base_size + 1, "bold"),
        foreground="#334155",
        spacing1=5,
        spacing3=2,
    )
    text_widget.tag_configure(
        "md_h5",
        font=(fam, base_size, "bold"),
        foreground="#334155",
        spacing1=4,
        spacing3=2,
    )
    text_widget.tag_configure(
        "md_h6",
        font=(fam, base_size, "bold italic"),
        foreground="#475569",
        spacing1=4,
        spacing3=2,
    )
    text_widget.tag_configure("md_bold", font=(fam, base_size, "bold"))
    text_widget.tag_configure("md_italic", font=(fam, base_size, "italic"))
    text_widget.tag_configure("md_bold_italic", font=(fam, base_size, "bold italic"))
    text_widget.tag_configure("md_strike", overstrike=True, foreground="#64748b")
    text_widget.tag_configure(
        "md_code_inline",
        font=(mono, max(8, base_size - 1)),
        background="#e2e8f0",
        foreground="#0f172a",
    )
    text_widget.tag_configure(
        "md_code_block",
        font=(mono, max(8, base_size - 1)),
        background="#f1f5f9",
        foreground="#0f172a",
        lmargin1=14,
        lmargin2=14,
        rmargin=10,
    )
    text_widget.tag_configure(
        "md_quote",
        font=(fam, base_size, "italic"),
        foreground="#334155",
        background="#f8fafc",
        lmargin1=16,
        lmargin2=16,
    )
    text_widget.tag_configure(
        "md_list",
        font=(fam, base_size),
        foreground="#0f172a",
        lmargin1=14,
        lmargin2=26,
    )
    text_widget.tag_configure(
        "md_table_header",
        font=(mono, max(8, base_size - 1), "bold"),
        background="#e2e8f0",
        foreground="#0f172a",
    )
    text_widget.tag_configure(
        "md_table_row",
        font=(mono, max(8, base_size - 1)),
        background="#ffffff",
        foreground="#0f172a",
    )
    text_widget.tag_configure(
        "md_table_row_alt",
        font=(mono, max(8, base_size - 1)),
        background="#f8fafc",
        foreground="#0f172a",
    )
    text_widget.tag_configure(
        "md_table_border",
        font=(mono, max(8, base_size - 1)),
        foreground="#64748b",
    )
    text_widget.tag_configure(
        "md_hr",
        font=(mono, max(8, base_size - 2)),
        foreground="#94a3b8",
        spacing1=4,
        spacing3=4,
    )
    text_widget.tag_configure(
        "md_link",
        font=(fam, base_size, "underline"),
        foreground="#1d4ed8",
    )


def _link_ausfuehren(
    text_widget: tk.Text,
    url: str,
    anchor_positions: dict[str, str],
) -> None:
    target = (url or "").strip()
    if not target:
        return
    if target.startswith("#"):
        slug = target[1:].strip().lower()
        idx = anchor_positions.get(slug)
        if idx:
            try:
                text_widget.see(idx)
                text_widget.mark_set(tk.INSERT, idx)
            except tk.TclError:
                pass
        return
    if target.lower().startswith(("http://", "https://", "mailto:", "tel:", "file://")):
        webbrowser.open(target)


def _bind_link_tag(
    text_widget: tk.Text,
    label_raw: str,
    url: str,
    base_tags: tuple[str, ...],
    link_counter: list[int],
    anchor_positions: dict[str, str],
) -> None:
    link_counter[0] += 1
    link_tag = f"md_link_target_{link_counter[0]}"
    text_widget.tag_configure(link_tag)
    text_widget.tag_bind(
        link_tag,
        "<Button-1>",
        lambda _e, w=text_widget, u=url, ap=anchor_positions: _link_ausfuehren(w, u, ap),
    )
    text_widget.tag_bind(
        link_tag,
        "<Enter>",
        lambda _e, w=text_widget: w.configure(cursor="hand2"),
    )
    text_widget.tag_bind(
        link_tag,
        "<Leave>",
        lambda _e, w=text_widget: w.configure(cursor=""),
    )
    clean_label = _strip_inline_markdown_plain(label_raw) if ("[" in label_raw or "`" in label_raw or "*" in label_raw) else label_raw
    text_widget.insert(tk.END, clean_label, base_tags + ("md_link", link_tag))
    text_widget.tag_raise("md_link")
    text_widget.tag_raise(link_tag)


def _insert_inline_markdown(
    text_widget: tk.Text,
    text: str,
    base_tags: tuple[str, ...],
    link_counter: list[int],
    anchor_positions: dict[str, str] | None = None,
) -> None:
    if not text:
        return
    anchors = anchor_positions if anchor_positions is not None else {}
    last = 0
    for m in _INLINE_TOKEN_RE.finditer(text):
        if m.start() > last:
            text_widget.insert(tk.END, text[last:m.start()], base_tags)

        token = m.group(0)
        if m.group(1):
            text_widget.insert(tk.END, token[1:-1], base_tags + ("md_code_inline",))
        elif m.group(2):
            _insert_inline_markdown(text_widget, token[3:-3], base_tags + ("md_bold_italic",), link_counter, anchors)
        elif m.group(3):
            _insert_inline_markdown(text_widget, token[2:-2], base_tags + ("md_bold",), link_counter, anchors)
        elif m.group(4):
            _insert_inline_markdown(text_widget, token[1:-1], base_tags + ("md_italic",), link_counter, anchors)
        elif m.group(5):
            _insert_inline_markdown(text_widget, token[2:-2], base_tags + ("md_strike",), link_counter, anchors)
        elif m.group(6):
            bracket_end = token.find("](")
            label_raw = token[1:bracket_end]
            url = token[bracket_end + 2 : -1].strip()
            if " \"" in url and url.endswith("\""):
                url = url[: url.index(" \"")].strip()
            url_low = url.lower()
            if url.startswith("#") or url_low.startswith(("http://", "https://", "mailto:", "tel:", "file://")):
                _bind_link_tag(text_widget, label_raw, url, base_tags, link_counter, anchors)
            else:
                _insert_inline_markdown(text_widget, label_raw, base_tags, link_counter, anchors)
        elif m.group(7):
            auto_url = token[1:-1].strip()
            _bind_link_tag(text_widget, auto_url, auto_url, base_tags, link_counter, anchors)
        elif m.group(8):
            bare_url = token.rstrip(".,;:!?")
            trailing = token[len(bare_url):]
            _bind_link_tag(text_widget, bare_url, bare_url, base_tags, link_counter, anchors)
            if trailing:
                text_widget.insert(tk.END, trailing, base_tags)
        last = m.end()

    if last < len(text):
        text_widget.insert(tk.END, text[last:], base_tags)


def _insert_table_block(
    text_widget: tk.Text,
    header_cells: list[str],
    alignments: list[str],
    body_rows: list[list[str]],
    link_counter: list[int],
    anchor_positions: dict[str, str],
    extra_tags: tuple[str, ...] = (),
) -> None:
    col_count = max(len(header_cells), len(alignments), max((len(r) for r in body_rows), default=0))
    if col_count == 0:
        return
    norm_aligns = [alignments[i] if i < len(alignments) else "left" for i in range(col_count)]

    all_rows = [header_cells] + body_rows
    col_widths = [3] * col_count
    for row in all_rows:
        for c_idx in range(col_count):
            raw_val = row[c_idx] if c_idx < len(row) else ""
            plain_len = len(_strip_inline_markdown_plain(raw_val))
            if plain_len > col_widths[c_idx]:
                col_widths[c_idx] = plain_len

    top_border = "┌─" + "─┬─".join("─" * w for w in col_widths) + "─┐\n"
    mid_border = "├─" + "─┼─".join("─" * w for w in col_widths) + "─┤\n"
    bot_border = "└─" + "─┴─".join("─" * w for w in col_widths) + "─┘\n"

    def _insert_formatted_row(row_cells: list[str], row_tag: str) -> None:
        text_widget.insert(tk.END, "│ ", (row_tag, "md_table_border") + extra_tags)
        for c_idx in range(col_count):
            if c_idx > 0:
                text_widget.insert(tk.END, " │ ", (row_tag, "md_table_border") + extra_tags)
            raw_val = row_cells[c_idx] if c_idx < len(row_cells) else ""
            plain_val = _strip_inline_markdown_plain(raw_val)
            pad = max(0, col_widths[c_idx] - len(plain_val))
            align = norm_aligns[c_idx]
            if align == "right":
                left_pad, right_pad = pad, 0
            elif align == "center":
                left_pad = pad // 2
                right_pad = pad - left_pad
            else:
                left_pad, right_pad = 0, pad

            if left_pad:
                text_widget.insert(tk.END, " " * left_pad, (row_tag,) + extra_tags)
            _insert_inline_markdown(text_widget, raw_val, (row_tag,) + extra_tags, link_counter, anchor_positions)
            if right_pad:
                text_widget.insert(tk.END, " " * right_pad, (row_tag,) + extra_tags)
        text_widget.insert(tk.END, " │\n", (row_tag, "md_table_border") + extra_tags)

    text_widget.insert(tk.END, top_border, ("md_table_border",) + extra_tags)
    _insert_formatted_row(header_cells, "md_table_header")
    text_widget.insert(tk.END, mid_border, ("md_table_border",) + extra_tags)
    for r_idx, row in enumerate(body_rows):
        r_tag = "md_table_row" if r_idx % 2 == 0 else "md_table_row_alt"
        _insert_formatted_row(row, r_tag)
    text_widget.insert(tk.END, bot_border + "\n", ("md_table_border",) + extra_tags)


def rendere_markdown_in_tk_text(
    text_widget: tk.Text,
    markdown_text: str,
    *,
    schriftart: str = "Segoe UI",
    schriftgroesse: int = 10,
    mono_schriftart: str = "Consolas",
    disable_after: bool = True,
    max_zeichen: int = 250_000,
) -> None:
    """
    Rendert Markdown in ein tk.Text-Widget ohne sichtbare Markdown-Steuerzeichen.
    Alle Tags werden vorab sauber zurückgesetzt.
    """
    prev_state = str(text_widget.cget("state"))
    text_widget.configure(state="normal")
    text_widget.delete("1.0", tk.END)
    for tag_name in tuple(text_widget.tag_names()):
        if tag_name != "sel":
            text_widget.tag_delete(tag_name)

    _konfiguriere_markdown_tags(
        text_widget,
        schriftart=schriftart,
        schriftgroesse=schriftgroesse,
        mono_schriftart=mono_schriftart,
    )

    normalized = (markdown_text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    n = len(lines)
    i = 0
    link_counter = [0]
    seen_slugs: dict[str, int] = {}
    anchor_positions: dict[str, str] = {}

    while i < n:
        src_tag = (f"md_src_line_{i}",)
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            text_widget.insert(tk.END, "\n", ("md_body",) + src_tag)
            i += 1
            continue

        m_fence = _FENCE_RE.match(line)
        if m_fence:
            start_i = i
            fence_marker = m_fence.group(1)
            i += 1
            code_lines: list[str] = []
            while i < n and not lines[i].strip().startswith(fence_marker):
                code_lines.append(lines[i])
                i += 1
            if i < n and lines[i].strip().startswith(fence_marker):
                i += 1
            block_txt = "\n".join(code_lines)
            if block_txt:
                text_widget.insert(tk.END, block_txt + "\n", ("md_code_block", f"md_src_line_{start_i}"))
            continue

        m_head = _HEADING_RE.match(stripped)
        if m_head:
            level = min(6, max(1, len(m_head.group(1))))
            h_tag = f"md_h{level}"
            heading_raw = m_head.group(2)
            plain_title = _strip_inline_markdown_plain(heading_raw).strip()
            if plain_title and plain_title.lower() not in ("inhaltsverzeichnis", "table of contents", "toc"):
                slug = _heading_slug(plain_title, seen_slugs)
                anchor_positions[slug] = text_widget.index(tk.END + "-1c")
            _insert_inline_markdown(text_widget, heading_raw, (h_tag,) + src_tag, link_counter, anchor_positions)
            text_widget.insert(tk.END, "\n", (h_tag,) + src_tag)
            i += 1
            continue

        if _HR_RE.match(line):
            text_widget.insert(tk.END, "─" * 52 + "\n", ("md_hr",) + src_tag)
            i += 1
            continue

        if "|" in line and (i + 1) < n:
            aligns = _parse_table_alignments(lines[i + 1])
            if aligns is not None:
                start_i = i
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
                _insert_table_block(
                    text_widget,
                    header_cells,
                    aligns,
                    body_rows,
                    link_counter,
                    anchor_positions,
                    extra_tags=(f"md_src_line_{start_i}",),
                )
                continue

        m_quote = _QUOTE_RE.match(line)
        if m_quote:
            quote_content = m_quote.group(1)
            text_widget.insert(tk.END, "▎ ", ("md_quote",) + src_tag)
            _insert_inline_markdown(text_widget, quote_content, ("md_quote",) + src_tag, link_counter, anchor_positions)
            text_widget.insert(tk.END, "\n", ("md_quote",) + src_tag)
            i += 1
            continue

        m_ul = _UL_RE.match(line)
        if m_ul:
            indent_spaces = len(m_ul.group(1).replace("\t", "    "))
            level_indent = "  " * (indent_spaces // 2)
            bullet_char = "◦" if indent_spaces >= 2 else "•"
            text_widget.insert(tk.END, f"{level_indent}{bullet_char} ", ("md_list",) + src_tag)
            _insert_inline_markdown(text_widget, m_ul.group(2).strip(), ("md_list",) + src_tag, link_counter, anchor_positions)
            text_widget.insert(tk.END, "\n", ("md_list",) + src_tag)
            i += 1
            continue

        m_ol = _OL_RE.match(line)
        if m_ol:
            indent_spaces = len(m_ol.group(1).replace("\t", "    "))
            level_indent = "  " * (indent_spaces // 2)
            num_str = m_ol.group(2)
            text_widget.insert(tk.END, f"{level_indent}{num_str}. ", ("md_list",) + src_tag)
            _insert_inline_markdown(text_widget, m_ol.group(3).strip(), ("md_list",) + src_tag, link_counter, anchor_positions)
            text_widget.insert(tk.END, "\n", ("md_list",) + src_tag)
            i += 1
            continue

        _insert_inline_markdown(text_widget, line, ("md_body",) + src_tag, link_counter, anchor_positions)
        text_widget.insert(tk.END, "\n", ("md_body",) + src_tag)
        i += 1

    if disable_after:
        text_widget.configure(state="disabled")
    else:
        text_widget.configure(state=prev_state)


class MarkdownAnsichtEditorWidget:
    """
    Kombinierter Markdown-Viewer und -Editor für Tkinter.

    - Im Ansichtsmodus (Standard beim Öffnen bestehender Notizen) wird Markdown
      interpretiert dargestellt; Markdown-Syntaxzeichen sind ausgeblendet.
    - Im Bearbeiten-Modus wird der reine Markdown-Quelltext bearbeitet und die
      Formatierungs-Toolbar ist eingeblendet.
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        initial_text: str = "",
        schriftart: str = "Segoe UI",
        schriftgroesse: int = 10,
        mono_schriftart: str = "Consolas",
        start_im_bearbeiten_modus: bool = False,
        on_mode_change: Callable[[bool], None] | None = None,
        view_background: str = "#f8fafc",
    ) -> None:
        self.parent = parent
        self.schriftart = (schriftart or "Segoe UI").strip()
        self.schriftgroesse = max(8, int(schriftgroesse or 10))
        self.mono_schriftart = (mono_schriftart or "Consolas").strip()
        self.on_mode_change = on_mode_change
        self.view_background = (view_background or "#f8fafc").strip()

        self._raw_markdown: str = initial_text or ""
        self._edit_mode: bool = False
        self._dirty: bool = False
        self._last_view_src_line: int | None = None
        self._last_selection_text: str = ""
        self._last_selection_ratio: float = 0.0
        self._last_clipboard_auto_text: str = ""
        self._copy_job: str | None = None

        self.frame = ttk.Frame(parent)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(0, weight=1)

        self.text = tk.Text(
            self.frame,
            wrap="word",
            undo=True,
            font=(self.schriftart, self.schriftgroesse),
            background=self.view_background,
            foreground="#0f172a",
            padx=10,
            pady=8,
        )
        self.scrollbar = ttk.Scrollbar(self.frame, orient=tk.VERTICAL, command=self.text.yview)
        self.text.configure(yscrollcommand=self.scrollbar.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")

        self.text.bind("<<Modified>>", self._on_text_modified)
        self.text.bind("<ButtonRelease-1>", self._on_view_click_release, add="+")
        self.text.bind("<Control-c>", self._on_manual_copy, add="+")
        self.text.bind("<Control-C>", self._on_manual_copy, add="+")

        if start_im_bearbeiten_modus:
            self.set_edit_mode(True, force=True)
        else:
            self.set_edit_mode(False, force=True)

    @property
    def is_edit_mode(self) -> bool:
        return self._edit_mode

    def _extract_src_line_from_index(self, idx: str) -> int | None:
        try:
            for tag in self.text.tag_names(idx):
                if tag.startswith("md_src_line_"):
                    return int(tag.rsplit("_", 1)[1])
        except Exception:
            pass
        return None

    def _kopiere_in_zwischenablage(self, text: str, *, force: bool = False) -> None:
        if not text:
            return
        if not force and text == self._last_clipboard_auto_text:
            return
        try:
            top = self.text.winfo_toplevel()
            top.clipboard_clear()
            top.clipboard_append(text)
            self._last_clipboard_auto_text = text
        except tk.TclError:
            pass

    def _on_manual_copy(self, _event=None) -> str | None:
        try:
            sel_ranges = self.text.tag_ranges(tk.SEL)
            if not sel_ranges:
                return None
            snippet = self.text.get(str(sel_ranges[0]), str(sel_ranges[1]))
            if snippet:
                self._kopiere_in_zwischenablage(snippet, force=True)
                return "break"
        except tk.TclError:
            pass
        return None

    def _flush_view_selection_copy(self) -> None:
        self._copy_job = None
        if self._edit_mode or not self.text.winfo_exists():
            return
        try:
            sel_ranges = self.text.tag_ranges(tk.SEL)
            if not sel_ranges:
                self._last_clipboard_auto_text = ""
                return
            sel_start = str(sel_ranges[0])
            snippet = self.text.get(sel_start, str(sel_ranges[1]))
            if snippet.strip():
                self._last_selection_text = snippet.strip()
                total_lines = max(1, int(self.text.index("end-1c").split(".", 1)[0]))
                cur_line = max(1, int(sel_start.split(".", 1)[0]))
                self._last_selection_ratio = max(0.0, min(1.0, (cur_line - 1) / float(total_lines)))
                self._kopiere_in_zwischenablage(snippet)
            src_line = self._extract_src_line_from_index(sel_start)
            if src_line is not None:
                self._last_view_src_line = src_line
        except tk.TclError:
            pass

    def _on_view_click_release(self, event=None) -> None:
        if self._edit_mode:
            return
        try:
            idx = self.text.index(f"@{event.x},{event.y}") if event is not None else self.text.index(tk.INSERT)
            src_line = self._extract_src_line_from_index(idx)
            if src_line is not None:
                self._last_view_src_line = src_line
        except tk.TclError:
            pass

        if self._copy_job is not None:
            try:
                self.text.after_cancel(self._copy_job)
            except tk.TclError:
                pass
        try:
            self._copy_job = self.text.after_idle(self._flush_view_selection_copy)
        except tk.TclError:
            self._copy_job = None

    def _on_text_modified(self, _event=None) -> None:
        if not self._edit_mode:
            try:
                self.text.edit_modified(False)
            except tk.TclError:
                pass
            return
        try:
            if self.text.edit_modified():
                self._dirty = True
        except tk.TclError:
            pass

    def get_markdown(self) -> str:
        if self._edit_mode:
            self._raw_markdown = self.text.get("1.0", tk.END).rstrip("\n") + "\n"
        return self._raw_markdown

    def set_markdown(self, markdown_text: str, *, mark_clean: bool = True) -> None:
        self._raw_markdown = markdown_text or ""
        self._last_view_src_line = None
        self._last_selection_text = ""
        self._last_selection_ratio = 0.0
        self._last_clipboard_auto_text = ""
        if mark_clean:
            self._dirty = False
        if self._edit_mode:
            self.text.configure(state="normal")
            self.text.delete("1.0", tk.END)
            self.text.insert("1.0", self._raw_markdown)
            if mark_clean:
                self.text.edit_modified(False)
        else:
            rendere_markdown_in_tk_text(
                self.text,
                self._raw_markdown,
                schriftart=self.schriftart,
                schriftgroesse=self.schriftgroesse,
                mono_schriftart=self.mono_schriftart,
                disable_after=True,
            )

    def is_modified(self) -> bool:
        if self._edit_mode:
            try:
                return bool(self._dirty or self.text.edit_modified())
            except tk.TclError:
                return self._dirty
        return self._dirty

    def set_modified(self, flag: bool) -> None:
        self._dirty = bool(flag)
        if self._edit_mode:
            try:
                self.text.edit_modified(bool(flag))
            except tk.TclError:
                pass

    def _suche_index_im_editor_widget(self, selected_text: str, approx_ratio: float) -> str | None:
        snippet = (selected_text or "").strip()
        if not snippet:
            return None

        first_line = re.split(r"[\r\n]+", snippet)[0].strip()
        clean_first = _strip_inline_markdown_plain(first_line).strip()
        cand = re.sub(r"^[•◦▎]\s+", "", clean_first or snippet).strip()
        if len(cand) < 2:
            return None

        total_lines = max(1, int(self.text.index("end-1c").split(".", 1)[0]))
        target_line = max(1, int(approx_ratio * total_lines))

        matches: list[str] = []
        pos = "1.0"
        for _ in range(25):
            try:
                idx = self.text.search(cand, pos, stopindex=tk.END, nocase=True)
            except tk.TclError:
                break
            if not idx:
                break
            matches.append(idx)
            pos = f"{idx}+{max(1, len(cand))}c"
        if not matches:
            return None
        return min(matches, key=lambda m: abs(int(m.split(".", 1)[0]) - target_line))

    def _ermittle_ziel_index_im_raw_markdown(
        self,
        view_insert_idx: str,
        view_top_frac: float,
    ) -> str:
        raw_lines = (self._raw_markdown or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if not raw_lines:
            return "1.0"

        src_line = self._extract_src_line_from_index(view_insert_idx)
        if src_line is None:
            line_no = view_insert_idx.split(".", 1)[0]
            src_line = self._extract_src_line_from_index(f"{line_no}.0")
        if src_line is None and self._last_view_src_line is not None:
            src_line = self._last_view_src_line

        if src_line is not None:
            idx_clamped = max(0, min(len(raw_lines) - 1, int(src_line)))
            return f"{idx_clamped + 1}.0"

        ratio = max(0.0, min(1.0, float(view_top_frac)))
        target_idx = int(round(ratio * max(0, len(raw_lines) - 1)))
        return f"{target_idx + 1}.0"

    def set_edit_mode(self, edit_mode: bool, *, force: bool = False) -> None:
        ziel = bool(edit_mode)
        if not force and ziel == self._edit_mode:
            return

        view_insert_idx = "1.0"
        view_top_frac = 0.0
        selected_text = ""
        approx_ratio = self._last_selection_ratio
        try:
            view_top_frac = float(self.text.yview()[0])
            sel_ranges = self.text.tag_ranges(tk.SEL)
            if sel_ranges:
                view_insert_idx = str(sel_ranges[0])
                selected_text = self.text.get(str(sel_ranges[0]), str(sel_ranges[1])).strip()
                total_lines = max(1, int(self.text.index("end-1c").split(".", 1)[0]))
                cur_line = max(1, int(view_insert_idx.split(".", 1)[0]))
                approx_ratio = max(0.0, min(1.0, (cur_line - 1) / float(total_lines)))
            else:
                view_insert_idx = self.text.index(tk.INSERT)
                selected_text = self._last_selection_text
        except tk.TclError:
            selected_text = self._last_selection_text

        if not ziel and self._edit_mode:
            self._raw_markdown = self.text.get("1.0", tk.END).rstrip("\n") + "\n"
            if self.text.edit_modified():
                self._dirty = True

        self._edit_mode = ziel
        if self._edit_mode:
            fallback_idx = self._ermittle_ziel_index_im_raw_markdown(view_insert_idx, view_top_frac)
            for tag_name in tuple(self.text.tag_names()):
                if tag_name != "sel":
                    self.text.tag_delete(tag_name)
            self.text.configure(
                state="normal",
                font=(self.mono_schriftart, max(10, self.schriftgroesse)),
                background="#ffffff",
                foreground="#0f172a",
            )
            self.text.delete("1.0", tk.END)
            self.text.insert("1.0", self._raw_markdown)
            self.text.edit_modified(self._dirty)

            target_idx = self._suche_index_im_editor_widget(selected_text, approx_ratio) or fallback_idx

            def _apply_cursor(idx: str = target_idx) -> None:
                if not self.text.winfo_exists() or not self._edit_mode:
                    return
                try:
                    self.text.mark_set(tk.INSERT, idx)
                    self.text.see(idx)
                except tk.TclError:
                    pass

            _apply_cursor(target_idx)
            try:
                self.text.after_idle(_apply_cursor)
            except tk.TclError:
                pass
            self.text.focus_set()
        else:
            src_line_from_edit: int | None = None
            try:
                src_line_from_edit = max(0, int(view_insert_idx.split(".", 1)[0]) - 1)
            except Exception:
                src_line_from_edit = None
            self.text.configure(
                font=(self.schriftart, self.schriftgroesse),
                background=self.view_background,
                foreground="#0f172a",
            )
            rendere_markdown_in_tk_text(
                self.text,
                self._raw_markdown,
                schriftart=self.schriftart,
                schriftgroesse=self.schriftgroesse,
                mono_schriftart=self.mono_schriftart,
                disable_after=True,
            )
            self._last_view_src_line = src_line_from_edit

            def _restore_view_pos() -> None:
                if not self.text.winfo_exists() or self._edit_mode:
                    return
                try:
                    if src_line_from_edit is not None:
                        ranges = self.text.tag_ranges(f"md_src_line_{src_line_from_edit}")
                        if ranges:
                            self.text.see(ranges[0])
                            return
                    if view_top_frac > 0.0:
                        self.text.yview_moveto(view_top_frac)
                except tk.TclError:
                    pass

            try:
                self.text.after_idle(_restore_view_pos)
            except tk.TclError:
                pass

        if callable(self.on_mode_change):
            try:
                self.on_mode_change(self._edit_mode)
            except Exception:
                pass

    def set_font_settings(self, schriftart: str, schriftgroesse: int) -> None:
        self.schriftart = (schriftart or "Segoe UI").strip() or "Segoe UI"
        self.schriftgroesse = max(7, min(36, int(schriftgroesse or 10)))
        if self._edit_mode:
            self.text.configure(font=(self.mono_schriftart, max(10, self.schriftgroesse)))
        else:
            self.text.configure(font=(self.schriftart, self.schriftgroesse))
            rendere_markdown_in_tk_text(
                self.text,
                self._raw_markdown,
                schriftart=self.schriftart,
                schriftgroesse=self.schriftgroesse,
                mono_schriftart=self.mono_schriftart,
                disable_after=True,
            )

    def toggle_mode(self) -> bool:
        self.set_edit_mode(not self._edit_mode)
        return self._edit_mode

    def wrap_selection(self, prefix: str, suffix: str = "") -> None:
        if not self._edit_mode:
            self.set_edit_mode(True)
        try:
            if self.text.tag_ranges(tk.SEL):
                sel_start = self.text.index(tk.SEL_FIRST)
                sel_end = self.text.index(tk.SEL_LAST)
                selected = self.text.get(sel_start, sel_end)
                self.text.delete(sel_start, sel_end)
                self.text.insert(sel_start, f"{prefix}{selected}{suffix}")
            else:
                self.text.insert(tk.INSERT, f"{prefix}{suffix}")
        except tk.TclError:
            self.text.insert(tk.INSERT, f"{prefix}{suffix}")
        self._dirty = True
        self.text.focus_set()

    def insert_toc(self, parent_dialog: tk.Misc | None = None) -> bool:
        """
        Erzeugt aus allen Überschriften des Dokuments ein Inhaltsverzeichnis (TOC)
        und fügt es an der aktuellen Cursorposition im Bearbeiten-Modus ein.
        """
        if not self._edit_mode:
            self.set_edit_mode(True)
        aktuell = self.text.get("1.0", tk.END)
        toc_md = generiere_markdown_toc(aktuell, titel="Inhalt")
        if not toc_md:
            if parent_dialog is not None:
                messagebox.showinfo(
                    "Keine Überschriften",
                    "Im Dokument wurden keine Markdown-Überschriften (#, ##, ### …) gefunden.",
                    parent=parent_dialog,
                )
            return False

        try:
            cur_idx = self.text.index(tk.INSERT)
            prev_ch = self.text.get("insert - 1c", "insert")
            prefix_nl = "\n\n" if prev_ch not in ("", "\n") else ""
            self.text.insert(cur_idx, f"{prefix_nl}{toc_md}\n")
        except tk.TclError:
            self.text.insert(tk.INSERT, f"\n{toc_md}\n")

        self._raw_markdown = self.text.get("1.0", tk.END).rstrip("\n") + "\n"
        self._dirty = True
        try:
            self.text.edit_modified(True)
        except tk.TclError:
            pass
        self.text.focus_set()
        return True


def drucke_markdown_dokument(
    markdown_text: str,
    *,
    titel: str = "Notiz",
    parent: tk.Misc | None = None,
    schriftart: str = "Segoe UI",
    schriftgroesse_pt: int = 11,
) -> bool:
    """
    Wandelt Markdown in sauber formatiertes HTML um und stößt den Druck an
    (unter Windows nativ über Shell-Verb 'print' bzw. Browser-Druckvorschau als Fallback).
    """
    try:
        from si_core.markdown_word import markdown_zu_word_html_dokument

        html_doc = markdown_zu_word_html_dokument(
            markdown_text or "",
            schriftart=schriftart,
            schriftgroesse_pt=schriftgroesse_pt,
        )
    except Exception:
        import html as _html

        escaped = _html.escape(markdown_text or "").replace("\n", "<br>\n")
        html_doc = (
            "<!DOCTYPE html><html lang=\"de\"><head><meta charset=\"utf-8\">"
            f"<title>{_html.escape(titel)}</title></head>"
            f"<body style=\"font-family:Segoe UI,Arial,sans-serif;font-size:{int(schriftgroesse_pt)}pt;\">{escaped}</body></html>"
        )

    print_script = "<script>window.addEventListener('load', function(){ setTimeout(function(){ window.print(); }, 250); });</script>"
    if "</body>" in html_doc:
        html_doc = html_doc.replace("</body>", f"{print_script}\n</body>", 1)
    else:
        html_doc += print_script

    safe_prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", (titel or "Notiz").strip())[:32] or "Notiz"
    try:
        tmp_dir = Path(tempfile.gettempdir()) / "sokoiur_print"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            suffix=".html",
            prefix=f"{safe_prefix}_",
            dir=str(tmp_dir),
            delete=False,
        ) as tf:
            tf.write(html_doc)
            tmp_path = Path(tf.name)
    except OSError as exc:
        if parent is not None:
            messagebox.showerror("Druckfehler", f"Temporäre Druckdatei konnte nicht erstellt werden:\n{exc}", parent=parent)
        return False

    if platform.system() == "Windows":
        try:
            os.startfile(str(tmp_path), "print")  # type: ignore[attr-defined]
            return True
        except OSError:
            pass
        try:
            webbrowser.open(tmp_path.resolve().as_uri())
            return True
        except Exception as exc:
            if parent is not None:
                messagebox.showerror("Druckfehler", f"Druckausgabe konnte nicht gestartet werden:\n{exc}", parent=parent)
            return False

    if platform.system() == "Darwin":
        try:
            subprocess.Popen(["lpr", str(tmp_path)])
            return True
        except Exception:
            webbrowser.open(tmp_path.resolve().as_uri())
            return True

    try:
        webbrowser.open(tmp_path.resolve().as_uri())
        return True
    except Exception as exc:
        if parent is not None:
            messagebox.showerror("Druckfehler", f"Druckausgabe konnte nicht gestartet werden:\n{exc}", parent=parent)
        return False


def lade_markdown_schrift_einstellungen(
    *,
    default_schriftart: str = "Segoe UI",
    default_schriftgroesse: int = 10,
) -> tuple[str, int]:
    """Liest gespeicherte Schriftart & Schriftgröße für Markdown-Anzeigen/Editoren aus lokal.siu."""
    fam_def = (default_schriftart or "Segoe UI").strip() or "Segoe UI"
    sz_def = max(8, min(32, int(default_schriftgroesse or 10)))
    try:
        from si_core import SiuManager, get_ini_ci, read_ini_safe

        siu = SiuManager()
        cp = read_ini_safe(siu.lokal_siu_path)
        fam = get_ini_ci(cp, "MarkdownDarstellung", "Schriftart", "").strip()
        sz_raw = get_ini_ci(cp, "MarkdownDarstellung", "Schriftgroesse", "").strip()
        sz = sz_def
        if sz_raw:
            sz_parsed = int(round(float(sz_raw.replace(",", "."))))
            if 7 <= sz_parsed <= 36:
                sz = sz_parsed
        return (fam or fam_def, sz)
    except Exception:
        return (fam_def, sz_def)


def speichere_markdown_schrift_einstellungen(schriftart: str, schriftgroesse: int) -> None:
    """Speichert Schriftart & Schriftgröße für alle Markdown-Anzeigen/Editoren in lokal.siu."""
    fam = (schriftart or "Segoe UI").strip() or "Segoe UI"
    sz = max(7, min(36, int(schriftgroesse or 10)))
    try:
        from si_core import SiuManager, read_ini_safe, write_ini_cp1252

        siu = SiuManager()
        cp = read_ini_safe(siu.lokal_siu_path)
        if not cp.has_section("MarkdownDarstellung"):
            cp.add_section("MarkdownDarstellung")
        cp.set("MarkdownDarstellung", "Schriftart", fam)
        cp.set("MarkdownDarstellung", "Schriftgroesse", str(sz))
        write_ini_cp1252(siu.lokal_siu_path, cp)
    except Exception:
        pass


def oeffne_markdown_schrift_dialog(
    parent: tk.Misc,
    *,
    aktuelle_schriftart: str | None = None,
    aktuelle_schriftgroesse: int | None = None,
    on_applied: Callable[[str, int], None] | None = None,
) -> tuple[str, int] | None:
    """Öffnet den Einstellungsdialog (Zahnrad) für Schriftart & Schriftgröße in Markdown-Fenstern."""
    saved_fam, saved_sz = lade_markdown_schrift_einstellungen()
    init_fam = (aktuelle_schriftart or saved_fam).strip() or saved_fam
    init_sz = int(aktuelle_schriftgroesse or saved_sz)

    dlg = tk.Toplevel(parent)
    dlg.title("Markdown-Schriftart & Größe")
    dlg.transient(parent)
    dlg.grab_set()
    dlg.resizable(False, False)

    try:
        parent.update_idletasks()
        dlg.update_idletasks()
        px = int(parent.winfo_rootx())
        py = int(parent.winfo_rooty())
        pw = max(420, int(parent.winfo_width()))
        ph = max(210, int(parent.winfo_height()))
        x = max(0, px + (pw - 420) // 2)
        y = max(0, py + (ph - 210) // 2)
        dlg.geometry(f"420x210+{x}+{y}")
    except Exception:
        dlg.geometry("420x210")

    frm = ttk.Frame(dlg, padding=12)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(1, weight=1)

    try:
        familien = sorted(set(tkfont.families(parent)))
    except Exception:
        familien = []
    for fallback in ("Segoe UI", "Calibri", "Arial", "Tahoma", "Verdana", "Georgia", "Consolas"):
        if fallback not in familien:
            familien.append(fallback)

    var_fam = tk.StringVar(value=init_fam)
    var_sz = tk.StringVar(value=str(init_sz))
    ergebnis: list[tuple[str, int] | None] = [None]

    ttk.Label(frm, text="Schriftart:").grid(row=0, column=0, sticky="e", padx=(0, 8), pady=(0, 8))
    cb_fam = ttk.Combobox(frm, textvariable=var_fam, values=familien)
    cb_fam.grid(row=0, column=1, sticky="ew", pady=(0, 8))

    ttk.Label(frm, text="Schriftgröße (pt):").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=(0, 8))
    cb_sz = ttk.Combobox(
        frm,
        textvariable=var_sz,
        values=["8", "9", "10", "11", "12", "13", "14", "15", "16", "18", "20", "22", "24"],
        width=8,
    )
    cb_sz.grid(row=1, column=1, sticky="w", pady=(0, 8))

    lbl_sample = tk.Label(
        frm,
        text="Beispieltext – Überschrift & Fließtext",
        background="#f8fafc",
        foreground="#0f172a",
        relief=tk.GROOVE,
        padx=8,
        pady=6,
        font=(init_fam, init_sz),
    )
    lbl_sample.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 10))

    def _lese_werte() -> tuple[str, int]:
        fam = var_fam.get().strip() or init_fam
        try:
            sz = max(7, min(36, int(round(float(var_sz.get().strip().replace(",", "."))))))
        except ValueError:
            sz = init_sz
        return fam, sz

    def _vorschau(*_args) -> None:
        fam, sz = _lese_werte()
        try:
            lbl_sample.configure(font=(fam, sz))
        except tk.TclError:
            pass

    cb_fam.bind("<<ComboboxSelected>>", _vorschau)
    cb_fam.bind("<KeyRelease>", _vorschau)
    cb_sz.bind("<<ComboboxSelected>>", _vorschau)
    cb_sz.bind("<KeyRelease>", _vorschau)

    def _speichern(_event=None) -> None:
        fam, sz = _lese_werte()
        speichere_markdown_schrift_einstellungen(fam, sz)
        ergebnis[0] = (fam, sz)
        dlg.destroy()
        if callable(on_applied):
            try:
                on_applied(fam, sz)
            except Exception:
                pass

    btns = ttk.Frame(frm)
    btns.grid(row=3, column=0, columnspan=2, sticky="ew")
    ttk.Button(btns, text="Übernehmen & Speichern", command=_speichern).pack(side=tk.LEFT)
    ttk.Button(btns, text="Abbrechen", command=dlg.destroy).pack(side=tk.RIGHT)
    dlg.bind("<Return>", _speichern)
    dlg.bind("<Escape>", lambda _e: dlg.destroy())
    parent.wait_window(dlg)
    return ergebnis[0]


def suche_und_markiere_in_tk_text(
    text_widget: tk.Text,
    query: str,
    *,
    case_sensitive: bool = False,
    start_from: str = "1.0",
    move_insert: bool = True,
) -> tuple[int, str | None]:
    """
    Sucht `query` im `tk.Text`-Widget, markiert alle Treffer mit dem Tag `md_search_match`
    und hebt den nächsten Treffer ab `start_from` mit `md_search_current` hervor.
    Liefert (anzahl_treffer, naechster_index_oder_none).
    """
    if not text_widget.winfo_exists():
        return (0, None)
    text_widget.tag_remove("md_search_match", "1.0", tk.END)
    text_widget.tag_remove("md_search_current", "1.0", tk.END)

    needle = re.sub(r"[\r\n]+", " ", (query or "")).strip()
    if not needle:
        return (0, None)

    text_widget.tag_configure("md_search_match", background="#fef08a", foreground="#0f172a")
    text_widget.tag_configure("md_search_current", background="#f97316", foreground="#ffffff")
    text_widget.tag_raise("md_search_match")
    text_widget.tag_raise("md_search_current")

    nocase = not bool(case_sensitive)
    matches: list[tuple[str, str]] = []
    pos = "1.0"
    step = f"+{max(1, len(needle))}c"
    for _ in range(500):
        try:
            idx = text_widget.search(needle, pos, stopindex=tk.END, nocase=nocase)
        except tk.TclError:
            break
        if not idx:
            break
        end_idx = f"{idx}{step}"
        matches.append((idx, end_idx))
        text_widget.tag_add("md_search_match", idx, end_idx)
        pos = end_idx

    if not matches:
        return (0, None)

    chosen_start, chosen_end = matches[0]
    try:
        cmp_res = text_widget.compare(start_from, "<=", "1.0")
    except tk.TclError:
        cmp_res = True
    if not cmp_res:
        for m_start, m_end in matches:
            try:
                if text_widget.compare(m_start, ">=", start_from):
                    chosen_start, chosen_end = m_start, m_end
                    break
            except tk.TclError:
                continue

    text_widget.tag_add("md_search_current", chosen_start, chosen_end)
    try:
        text_widget.see(chosen_start)
        if move_insert:
            text_widget.mark_set(tk.INSERT, chosen_end)
    except tk.TclError:
        pass

    return (len(matches), chosen_end)


def oeffne_markdown_suche_dialog(
    parent: tk.Misc,
    text_widget: tk.Text,
    *,
    titel: str = "Suchen im Markdown",
    on_replace_applied: Callable[[str], None] | None = None,
    allow_replace: bool | None = None,
) -> None:
    """Öffnet einen Such- und Ersetzen-Dialog (Strg+F), der Treffer markiert, anspringt und ersetzt."""
    dlg = tk.Toplevel(parent)
    dlg.title(titel)
    dlg.transient(parent)
    dlg.resizable(False, False)

    is_editable_target = (
        bool(allow_replace)
        if allow_replace is not None
        else (str(text_widget.cget("state")).lower() != "disabled")
    )

    win_w, win_h = (470, 168 if is_editable_target else 122)
    try:
        parent.update_idletasks()
        dlg.update_idletasks()
        px = int(parent.winfo_rootx())
        py = int(parent.winfo_rooty())
        pw = int(parent.winfo_width())
        x = max(0, px + max(0, pw - win_w) - 16)
        y = max(0, py + 44)
        dlg.geometry(f"{win_w}x{win_h}+{x}+{y}")
    except Exception:
        dlg.geometry(f"{win_w}x{win_h}")

    frm = ttk.Frame(dlg, padding=10)
    frm.pack(fill=tk.BOTH, expand=True)
    frm.columnconfigure(0, weight=1)

    var_query = tk.StringVar(value="")
    var_replace = tk.StringVar(value="")
    var_case = tk.BooleanVar(value=False)
    var_info = tk.StringVar(value="")
    cursor_state: dict[str, object] = {
        "next_idx": "1.0",
        "current_idx": -1,
        "current_range": None,
        "job": None,
        "busy": False,
    }

    top_row = ttk.Frame(frm)
    top_row.grid(row=0, column=0, sticky="ew")

    ttk.Label(top_row, text="Suchen:", width=8).pack(side=tk.LEFT)
    ent = ttk.Entry(top_row, textvariable=var_query)
    ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
    ent.focus_set()

    def _find_all_matches(needle: str, nocase: bool) -> list[tuple[str, str]]:
        matches: list[tuple[str, str]] = []
        if not needle or not text_widget.winfo_exists():
            return matches
        pos = "1.0"
        step = f"+{max(1, len(needle))}c"
        for _ in range(1000):
            try:
                idx = text_widget.search(needle, pos, stopindex=tk.END, nocase=nocase)
            except tk.TclError:
                break
            if not idx:
                break
            end_idx = f"{idx}{step}"
            matches.append((idx, end_idx))
            pos = end_idx
        return matches

    def _suchen(advance: bool = False, _event=None) -> None:
        if cursor_state["busy"] or not dlg.winfo_exists() or not text_widget.winfo_exists():
            return
        cursor_state["busy"] = True
        try:
            q_raw = var_query.get()
            needle = re.sub(r"[\r\n]+", " ", q_raw).strip()
            text_widget.tag_remove("md_search_match", "1.0", tk.END)
            text_widget.tag_remove("md_search_current", "1.0", tk.END)

            if not needle:
                var_info.set("")
                cursor_state["next_idx"] = "1.0"
                cursor_state["current_idx"] = -1
                cursor_state["current_range"] = None
                return

            nocase = not bool(var_case.get())
            matches = _find_all_matches(needle, nocase)
            if not matches:
                var_info.set("0 Treffer")
                cursor_state["next_idx"] = "1.0"
                cursor_state["current_idx"] = -1
                cursor_state["current_range"] = None
                return

            text_widget.tag_configure("md_search_match", background="#fef08a", foreground="#0f172a")
            text_widget.tag_configure("md_search_current", background="#f97316", foreground="#ffffff")
            for m_start, m_end in matches:
                text_widget.tag_add("md_search_match", m_start, m_end)
            text_widget.tag_raise("md_search_match")
            text_widget.tag_raise("md_search_current")

            cur_idx = int(cursor_state.get("current_idx") or 0)
            if advance:
                chosen_idx = (cur_idx + 1) % len(matches)
            else:
                start_at = str(cursor_state["next_idx"] or "1.0")
                chosen_idx = 0
                try:
                    if text_widget.compare(start_at, ">", "1.0"):
                        for i_m, (m_start, _m_end) in enumerate(matches):
                            if text_widget.compare(m_start, ">=", start_at):
                                chosen_idx = i_m
                                break
                except tk.TclError:
                    chosen_idx = 0

            chosen_start, chosen_end = matches[chosen_idx]
            next_match_start = matches[(chosen_idx + 1) % len(matches)][0]

            text_widget.tag_add("md_search_current", chosen_start, chosen_end)
            cursor_state["current_idx"] = chosen_idx
            cursor_state["current_range"] = (chosen_start, chosen_end)
            cursor_state["next_idx"] = next_match_start

            try:
                text_widget.see(chosen_start)
            except tk.TclError:
                pass

            var_info.set(f"{chosen_idx + 1} / {len(matches)} Treffer")
        finally:
            cursor_state["busy"] = False

    _NAV_KEYS = {
        "Return", "KP_Enter", "Escape", "F3", "Tab",
        "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
        "Up", "Down", "Left", "Right",
    }

    def _on_query_keyrelease(event=None) -> None:
        if event is not None and getattr(event, "keysym", "") in _NAV_KEYS:
            return
        _plane_suche(120)

    def _plane_suche(delay_ms: int = 120) -> None:
        job = cursor_state.get("job")
        if isinstance(job, str):
            try:
                dlg.after_cancel(job)
            except tk.TclError:
                pass
        cursor_state["next_idx"] = "1.0"
        cursor_state["current_idx"] = -1
        cursor_state["current_range"] = None
        try:
            cursor_state["job"] = dlg.after(delay_ms, lambda: _suchen(False))
        except tk.TclError:
            cursor_state["job"] = None

    def _clean_paste_into(entry_widget: ttk.Entry, _event=None) -> str:
        try:
            clip = dlg.clipboard_get()
        except tk.TclError:
            clip = ""
        if clip:
            clean = re.sub(r"[\r\n]+", " ", str(clip)).strip()
            try:
                if entry_widget.selection_present():
                    entry_widget.delete(tk.SEL_FIRST, tk.SEL_LAST)
            except tk.TclError:
                pass
            entry_widget.insert(tk.INSERT, clean)
        if entry_widget is ent:
            _plane_suche(180)
        return "break"

    def _naechster(_event=None) -> str:
        job = cursor_state.get("job")
        if isinstance(job, str):
            try:
                dlg.after_cancel(job)
            except tk.TclError:
                pass
            cursor_state["job"] = None
        _suchen(advance=True)
        return "break"

    def _ersetzen_naechstes(_event=None) -> str:
        if not is_editable_target:
            return "break"
        q_raw = var_query.get()
        needle = re.sub(r"[\r\n]+", " ", q_raw).strip()
        if not needle:
            return "break"
        replacement = var_replace.get()
        nocase = not bool(var_case.get())

        cur_range = cursor_state.get("current_range")
        target_start: str | None = None
        target_end: str | None = None
        if isinstance(cur_range, tuple) and len(cur_range) == 2:
            s_idx, e_idx = cur_range
            try:
                actual = text_widget.get(s_idx, e_idx)
                if (actual == needle) or (nocase and actual.lower() == needle.lower()):
                    target_start, target_end = s_idx, e_idx
            except tk.TclError:
                pass

        if target_start is None or target_end is None:
            matches = _find_all_matches(needle, nocase)
            if not matches:
                var_info.set("0 Treffer")
                return "break"
            target_start, target_end = matches[0]

        try:
            text_widget.configure(state="normal")
            text_widget.delete(target_start, target_end)
            text_widget.insert(target_start, replacement)
            text_widget.edit_modified(True)
            after_idx = f"{target_start}+{len(replacement)}c"
            cursor_state["next_idx"] = after_idx
            cursor_state["current_range"] = None
        except tk.TclError:
            return "break"

        if callable(on_replace_applied):
            try:
                on_replace_applied(text_widget.get("1.0", tk.END))
            except Exception:
                pass

        _suchen(advance=True)
        var_info.set(f"1 ersetzt | {var_info.get()}".strip(" |"))
        return "break"

    def _alle_ersetzen() -> None:
        if not is_editable_target:
            return
        q_raw = var_query.get()
        needle = re.sub(r"[\r\n]+", " ", q_raw).strip()
        if not needle:
            return
        replacement = var_replace.get()
        nocase = not bool(var_case.get())
        matches = _find_all_matches(needle, nocase)
        if not matches:
            var_info.set("0 Treffer")
            return

        try:
            text_widget.configure(state="normal")
            for m_start, m_end in reversed(matches):
                text_widget.delete(m_start, m_end)
                text_widget.insert(m_start, replacement)
            text_widget.edit_modified(True)
            cursor_state["next_idx"] = "1.0"
            cursor_state["current_range"] = None
        except tk.TclError:
            return

        if callable(on_replace_applied):
            try:
                on_replace_applied(text_widget.get("1.0", tk.END))
            except Exception:
                pass

        text_widget.tag_remove("md_search_match", "1.0", tk.END)
        text_widget.tag_remove("md_search_current", "1.0", tk.END)
        var_info.set(f"{len(matches)} ersetzt")

    def _schliessen(_event=None) -> None:
        job = cursor_state.get("job")
        if isinstance(job, str):
            try:
                dlg.after_cancel(job)
            except tk.TclError:
                pass
        try:
            if text_widget.winfo_exists():
                text_widget.tag_remove("md_search_match", "1.0", tk.END)
                text_widget.tag_remove("md_search_current", "1.0", tk.END)
        except tk.TclError:
            pass
        dlg.destroy()

    ttk.Button(top_row, text="Weiter", width=7, command=_naechster).pack(side=tk.LEFT, padx=(0, 4))
    ttk.Button(top_row, text="×", width=3, command=_schliessen).pack(side=tk.LEFT)

    ent_rep: ttk.Entry | None = None
    if is_editable_target:
        rep_row = ttk.Frame(frm)
        rep_row.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        ttk.Label(rep_row, text="Ersetzen:", width=8).pack(side=tk.LEFT)
        ent_rep = ttk.Entry(rep_row, textvariable=var_replace)
        ent_rep.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        ttk.Button(rep_row, text="Ersetzen", width=9, command=_ersetzen_naechstes).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(rep_row, text="Alle", width=6, command=_alle_ersetzen).pack(side=tk.LEFT)

        ent_rep.bind("<Control-v>", lambda e, w=ent_rep: _clean_paste_into(w, e))
        ent_rep.bind("<Control-V>", lambda e, w=ent_rep: _clean_paste_into(w, e))
        ent_rep.bind("<Return>", _ersetzen_naechstes)
        ent_rep.bind("<KP_Enter>", _ersetzen_naechstes)

    bot_row = ttk.Frame(frm)
    bot_row.grid(row=2 if is_editable_target else 1, column=0, sticky="ew", pady=(8, 0))
    ttk.Checkbutton(bot_row, text="Groß-/Kleinschreibung", variable=var_case, command=lambda: _suchen(False)).pack(side=tk.LEFT)
    ttk.Label(bot_row, textvariable=var_info, foreground="#475569").pack(side=tk.RIGHT)

    ent.bind("<KeyRelease>", _on_query_keyrelease)
    ent.bind("<Control-v>", lambda e, w=ent: _clean_paste_into(w, e))
    ent.bind("<Control-V>", lambda e, w=ent: _clean_paste_into(w, e))
    ent.bind("<Return>", _naechster)
    ent.bind("<KP_Enter>", _naechster)
    dlg.bind("<Return>", lambda e: _naechster(e) if e.widget is not ent else "break")
    dlg.bind("<KP_Enter>", lambda e: _naechster(e) if e.widget is not ent else "break")
    dlg.bind("<F3>", _naechster)
    dlg.bind("<Escape>", _schliessen)
    dlg.protocol("WM_DELETE_WINDOW", _schliessen)
