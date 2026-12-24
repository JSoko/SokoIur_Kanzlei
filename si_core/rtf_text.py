# -*- coding: utf-8 -*-
"""RTF-zu-Klartext-Konverter für SokoIur (si_core)."""
from __future__ import annotations

import re
from typing import Any


def rtf_zu_klartext(roh_text: str) -> str:
    """Wandelt RTF-Inhalt über einen Gruppen-Stack in lesbaren Klartext um."""
    if not roh_text:
        return ""
    if "{\\rtf" not in roh_text and not roh_text.lstrip().startswith("{\\rtf"):
        return roh_text

    skip_destinations = {
        "fonttbl",
        "colortbl",
        "stylesheet",
        "info",
        "pict",
        "object",
        "header",
        "footer",
        "headerl",
        "headerr",
        "headerf",
        "footerl",
        "footerr",
        "footerf",
        "fldinst",
        "xmlnstbl",
        "listtable",
        "listoverridetable",
        "rsidtbl",
        "mmathPr",
    }

    stack: list[list[Any]] = [[False, 1, False]]
    out_chars: list[str] = []
    i = 0
    n = len(roh_text)
    skip_next_chars = 0

    while i < n:
        ch = roh_text[i]

        if ch == "{":
            stack.append([bool(stack[-1][0]), int(stack[-1][1]), False])
            i += 1
            continue

        if ch == "}":
            if len(stack) > 1:
                stack.pop()
            i += 1
            continue

        if ch == "\\":
            if i + 1 >= n:
                break
            nxt = roh_text[i + 1]

            if nxt == "*":
                stack[-1][2] = True
                i += 2
                continue

            if nxt in ("\\", "{", "}"):
                i += 2
                if not stack[-1][0]:
                    if skip_next_chars > 0:
                        skip_next_chars -= 1
                    else:
                        out_chars.append(nxt)
                stack[-1][2] = False
                continue

            if nxt == "'" and i + 3 < n:
                hex_part = roh_text[i + 2 : i + 4]
                i += 4
                if not stack[-1][0]:
                    if skip_next_chars > 0:
                        skip_next_chars -= 1
                    else:
                        try:
                            out_chars.append(bytes.fromhex(hex_part).decode("cp1252", errors="replace"))
                        except ValueError:
                            pass
                stack[-1][2] = False
                continue

            if nxt in ("\r", "\n"):
                i += 2
                if not stack[-1][0]:
                    out_chars.append("\n")
                stack[-1][2] = False
                continue

            m_word = re.match(r"\\([a-zA-Z]+)(-?\d+)? ?", roh_text[i:])
            if m_word:
                word = m_word.group(1)
                num_str = m_word.group(2)
                i = m_word.end()

                if stack[-1][2] or word.lower() in skip_destinations:
                    stack[-1][0] = True
                stack[-1][2] = False

                if stack[-1][0]:
                    continue

                w_low = word.lower()
                if w_low == "uc" and num_str is not None:
                    try:
                        stack[-1][1] = max(0, int(num_str))
                    except ValueError:
                        pass
                elif w_low == "u" and num_str is not None:
                    try:
                        code = int(num_str)
                        if code < 0:
                            code += 65536
                        if 0 <= code <= 0x10FFFF:
                            out_chars.append(chr(code))
                        skip_next_chars = int(stack[-1][1])
                    except ValueError:
                        pass
                elif w_low in ("par", "line", "br"):
                    out_chars.append("\n")
                elif w_low == "tab":
                    out_chars.append("    ")
                elif w_low == "emdash":
                    out_chars.append("—")
                elif w_low == "endash":
                    out_chars.append("–")
                elif w_low == "lquote":
                    out_chars.append("‘")
                elif w_low == "rquote":
                    out_chars.append("’")
                elif w_low == "ldblquote":
                    out_chars.append("“")
                elif w_low == "rdblquote":
                    out_chars.append("”")
                elif w_low == "bullet":
                    out_chars.append("•")
                continue

            i += 2
            if not stack[-1][0]:
                if nxt == "~":
                    out_chars.append(" ")
                elif nxt == "_":
                    out_chars.append("-")
            stack[-1][2] = False
            continue

        i += 1
        if ch in ("\r", "\n"):
            continue
        if not stack[-1][0]:
            if skip_next_chars > 0:
                skip_next_chars -= 1
            else:
                out_chars.append(ch)
        stack[-1][2] = False

    raw_out = "".join(out_chars)
    zeilen = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw_out.splitlines()]
    return "\n".join(ln for ln in zeilen if ln)
