"""Matrix outbound HTML: allowlist sanitizer and TeX (``$...$``) -> ``data-mx-maths`` expansion.

Shared by the live adapter and the standalone sender so both emit the same ``formatted_body``.
"""

from __future__ import annotations

import re
from html import escape as _html_escape
from html.parser import HTMLParser


# --- LaTeX math ($...$, $$...$$) -> Element data-mx-maths markup ---
# Element (feature_latex_maths) typesets <div|span data-mx-maths="TEX"> at display time.
# Our sanitizer allowlists tags/attrs, so data-mx-maths cannot pass through HTML
# sanitization directly. Instead, math is swapped for opaque sentinel tokens before
# Markdown conversion (protecting TeX from escaping) and expanded back to math
# markup by the sanitizer, in text nodes only: a token in an attribute value
# (a link URL) reverts to its $source$, since markup there would break out of
# the quoted value. Tokens are plain printable text with no special
# HTML/Markdown meaning, so the Markdown converter passes them through verbatim.
_TEX_TOKEN_RE = re.compile(r"HERMESTEX(?:DISPLAY|INLINE)(\d+)HERMESTEXEND")
_TEX_DISPLAY_TOKEN = "HERMESTEXDISPLAY%dHERMESTEXEND"
_TEX_INLINE_TOKEN = "HERMESTEXINLINE%dHERMESTEXEND"


def _latex_to_tokens(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Replace ``$$...$$``/``$...$`` with sentinel tokens.

    Returns the tokenized text plus an ordered ``(tag, tex)`` store, where tag
    is ``div`` for display math and ``span`` for inline math. Dollars that do
    not form a pair (prices, literals) are left untouched.
    """
    if not text or "$" not in text:
        return text, []
    store: list[tuple[str, str]] = []

    def _sub_display(match: re.Match[str]) -> str:
        store.append(("div", match.group(1).strip()))
        return _TEX_DISPLAY_TOKEN % (len(store) - 1)

    def _sub_inline(match: re.Match[str]) -> str:
        store.append(("span", match.group(1).strip()))
        return _TEX_INLINE_TOKEN % (len(store) - 1)

    text = re.sub(r"\$\$([^\n$]+?)\$\$", _sub_display, text)
    text = re.sub(r"(?<![\\$\w])\$([^\n$]+?)\$(?!\w)", _sub_inline, text)
    return text, store


def _tokens_to_mx_maths(html: str, store: list[tuple[str, str]]) -> str:
    """Expand sentinel tokens into ``data-mx-maths`` markup (TeX HTML-escaped)."""

    def _expand(match: re.Match[str]) -> str:
        idx = int(match.group(1))
        if idx >= len(store):
            # Not one of our tokens (user-typed text that collides with the
            # sentinel format) — leave it verbatim.
            return match.group(0)
        tag, tex = store[idx]
        escaped = _html_escape(tex, quote=True)
        return f'<{tag} data-mx-maths="{escaped}">{escaped}</{tag}>'

    return _TEX_TOKEN_RE.sub(_expand, html)


def _tokens_to_tex_source(text: str, store: list[tuple[str, str]]) -> str:
    """Turn sentinel tokens back into their ``$tex$``/``$$tex$$`` source text."""

    def _restore(match: re.Match[str]) -> str:
        idx = int(match.group(1))
        if idx >= len(store):
            return match.group(0)
        tag, tex = store[idx]
        return f"$${tex}$$" if tag == "div" else f"${tex}$"

    return _TEX_TOKEN_RE.sub(_restore, text)


def _sanitize_matrix_html(html: str, tex_store: list[tuple[str, str]] | None = None) -> str:
    """Allowlist-sanitize ``html``; TeX tokens expand to ``data-mx-maths`` only in text nodes."""
    sanitizer = _MatrixHtmlSanitizer(tex_store)
    try:
        sanitizer.feed(html or "")
        sanitizer.close()
        return sanitizer.get_html()
    except Exception:
        return _html_escape(html or "")


class _MatrixHtmlSanitizer(HTMLParser):
    """Allowlist sanitizer for Matrix-compatible formatted HTML."""

    _ALLOWED_TAGS = {
        "a", "b", "blockquote", "br", "code", "del", "em", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "li", "ol",
        "p", "pre", "s", "strike", "strong", "table", "tbody", "td", "th", "thead", "tr", "ul"}
    _VOID_TAGS = {"br", "hr"}

    def __init__(self, tex_store: list[tuple[str, str]] | None = None) -> None:
        super().__init__(convert_charrefs=False)
        self._parts: list[str] = []
        self._skip_depth = 0
        self._tex_store = tex_store or []

    @staticmethod
    def _safe_url(value: str) -> str:
        stripped = re.sub(r"[\x00-\x1f\x7f]+", "", value or "").strip()
        match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", stripped)
        scheme = match.group(1).lower() if match else ""
        if scheme and scheme not in {"http", "https", "matrix", "mailto"}:
            return ""
        return stripped

    def _safe_attrs(self, tag: str, attrs: list[tuple[str, str | None]]) -> str:
        safe: list[str] = []
        for key, value in attrs:
            attr = str(key or "").lower()
            raw_value = _tokens_to_tex_source("" if value is None else str(value), self._tex_store)
            if tag == "a" and attr == "href":
                href = self._safe_url(raw_value)
                if href:
                    safe.append(f' href="{_html_escape(href, quote=True)}"')
            elif tag == "code" and attr == "class" and re.fullmatch(r"language-[A-Za-z0-9_+.-]{1,64}", raw_value):
                safe.append(f' class="{_html_escape(raw_value, quote=True)}"')
        return "".join(safe)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"script", "style"}:
            self._skip_depth += 1
        elif not self._skip_depth and tag in self._ALLOWED_TAGS:
            self._parts.append(f"<{tag}>" if tag in self._VOID_TAGS else f"<{tag}{self._safe_attrs(tag, attrs)}>")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style"} and self._skip_depth:
            self._skip_depth -= 1
            return
        if self._skip_depth or tag not in self._ALLOWED_TAGS or tag in self._VOID_TAGS:
            return
        self._parts.append(f"</{tag}>")

    def _emit(self, text: str) -> None:
        if not self._skip_depth:
            self._parts.append(text)

    def handle_data(self, data: str) -> None:
        self._emit(_tokens_to_mx_maths(_html_escape(data), self._tex_store))

    def handle_entityref(self, name: str) -> None:
        self._emit(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._emit(f"&#{name};")

    def get_html(self) -> str:
        return "".join(self._parts)


# Python-Markdown's ``fenced_code`` preprocessor rule (``FencedBlockPreprocessor.FENCED_BLOCK_RE``):
# the fence opens at column 0, carries an optional ``{attrs}`` / ``.lang`` / ``hl_lines`` info line,
# and closes with the identical fence string; an unclosed fence is not a block. Kept the same rule so
# the sanitizer calls the same text code that the Markdown converter does.
_FENCED_CODE_RE = re.compile(
    r"""(?P<fence>^(?:~{3,}|`{3,}))[ ]*
        ((?:\{(?P<attrs>[^\n]*)\})|(?:\.?(?P<lang>[\w#.+-]*)[ ]*)?
        (?:hl_lines=(?P<quot>"|')(?P<hl_lines>.*?)(?P=quot)[ ]*)?)
        \n(?P<code>.*?)(?<=\n)(?P=fence)[ ]*$""",
    re.MULTILINE | re.DOTALL | re.VERBOSE)
# Python-Markdown's inline backtick pattern (``inlinepatterns.BACKTICK_RE``): a run of n backticks
# closes at the next run of exactly n, across newlines; a backslash-escaped backtick opens nothing.
_INLINE_CODE_RE = re.compile(r"(?<!\\)(`+)(.+?)(?<!`)\1(?!`)", re.DOTALL)


def _inline_code_segments(text: str) -> list[tuple[bool, str]]:
    """``[(is_code, chunk), ...]`` covering ``text`` (no fenced block in it)."""
    segments: list[tuple[bool, str]] = []
    end = 0
    for match in _INLINE_CODE_RE.finditer(text):
        if match.start() > end:
            segments.append((False, text[end:match.start()]))
        segments.append((True, match.group()))
        end = match.end()
    if end < len(text):
        segments.append((False, text[end:]))
    return segments


def _code_segments(text: str) -> list[tuple[bool, str]]:
    """``[(is_code, chunk), ...]`` covering ``text``: fenced blocks and inline code spans are code."""
    segments: list[tuple[bool, str]] = []
    end = 0
    for match in _FENCED_CODE_RE.finditer(text):
        if match.start() > end:
            segments += _inline_code_segments(text[end:match.start()])
        segments.append((True, match.group()))
        end = match.end()
    if end < len(text):
        segments += _inline_code_segments(text[end:])
    return segments


def _edit_outside_code(edit, text: str) -> str:
    """Apply ``edit`` to the prose in ``text``; code (fenced blocks, inline spans) is left verbatim."""
    return "".join(chunk if is_code else edit(chunk) for is_code, chunk in _code_segments(text))


def _pre_sanitize_matrix_markdown(text: str) -> str:
    """Remove unsafe raw HTML from the prose before Markdown conversion can escape it.

    Code is skipped: the Markdown conversion escapes it itself (and the regex fallback escapes the
    prose it does not protect), so stripping inside it only deleted text the user was approving —
    a fenced ``rm -rf build online="$(...)"`` lost the substitution the command then ran.
    """
    return _edit_outside_code(_strip_unsafe_html, text or "")


def _strip_unsafe_html(text: str) -> str:
    result = re.sub(r"(?is)<\s*(script|style)\b[^>]*>.*?<\s*/\s*\1\s*>", "", text or "")
    result = re.sub(r"""(?is)\s+on[a-z0-9_-]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", "", result)
    return re.sub(
        r"""(?is)\s+(href|src)\s*=\s*("[^"]*(?:javascript|data|vbscript):[^"]*"|'[^']*(?:javascript|data|vbscript):[^']*'|[^\s>]*(?:javascript|data|vbscript):[^\s>]*)""",
        "", result)
