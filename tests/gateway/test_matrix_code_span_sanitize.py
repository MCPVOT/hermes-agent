"""Code blocks and inline code spans survive the Matrix outbound rewrites (#176239).

An approval card shows a command in a fenced block; the pre-sanitizer and the image stripper ran
over the whole message, so a line between ``<script>`` and ``</script>``, an ``online="$(...)"``
argument and an ``![alt](target)`` inside the fence vanished from what the user approved while the
full command ran. Outside code the same payloads must still be sanitized.
"""

from __future__ import annotations

import pytest

from plugins.platforms.matrix.adapter import MatrixAdapter
from plugins.platforms.matrix.adapter_html import _pre_sanitize_matrix_markdown

SCRIPT_BLOCK = "```bash\nrm -rf build # <script>\nrm -rf photos\n# </script>\n```"
ON_ATTR = '```bash\nrm -rf build online="$(rm -rf photos)"\n```'
IMAGE_MARKUP = "```bash\nrm -rf build # ![\nrm -rf photos\n# ](x)\n```"
TILDE_BLOCK = "~~~bash\nrm -rf build # <script>\nrm -rf photos\n# </script>\n~~~"
FOUR_TICK_BLOCK = "````md\n```\nrm -rf photos\n```\n````"


def test_a_fenced_script_block_is_not_pre_sanitized_away():
    assert _pre_sanitize_matrix_markdown(SCRIPT_BLOCK) == SCRIPT_BLOCK
    assert _pre_sanitize_matrix_markdown(ON_ATTR) == ON_ATTR
    assert _pre_sanitize_matrix_markdown(TILDE_BLOCK) == TILDE_BLOCK
    assert _pre_sanitize_matrix_markdown(FOUR_TICK_BLOCK) == FOUR_TICK_BLOCK


def test_an_inline_code_span_is_not_pre_sanitized_away():
    inline = 'run `<script>x()</script>` then `rm -rf photos`'
    assert _pre_sanitize_matrix_markdown(inline) == inline


def test_payloads_outside_code_are_still_sanitized():
    prose = 'hi <script>bad()</script> and <a onclick="x()">l</a> and <a href="javascript:alert(1)">j</a>'
    result = _pre_sanitize_matrix_markdown(prose)

    assert result == 'hi  and <a>l</a> and <a>j</a>'


def test_an_unclosed_fence_is_not_code_for_the_pre_sanitizer():
    # This repo's markdown (3.10.2) fenced_code does not fence an unclosed block; the sanitizer
    # treats the same text as prose, which is also the safe direction (nothing raw survives).
    unclosed = "```bash\nrm -rf build # <script>\nrm -rf photos\n# </script>"

    result = _pre_sanitize_matrix_markdown(unclosed)
    assert "rm -rf photos" not in result

    html = MatrixAdapter._markdown_to_html(None, unclosed)
    assert "<script" not in html and "rm -rf photos" not in html


def test_the_approval_card_html_keeps_the_whole_fenced_command():
    for stored, kept in ((SCRIPT_BLOCK, ["rm -rf build #", "rm -rf photos", "&lt;script&gt;"]),
                         (ON_ATTR, ["rm -rf build", "online=&quot;$(rm -rf photos)&quot;"]),
                         (TILDE_BLOCK, ["rm -rf photos", "&lt;script&gt;"]),
                         (FOUR_TICK_BLOCK, ["rm -rf photos"])):
        html = MatrixAdapter._markdown_to_html(None, stored)

        assert "<pre><code" in html
        assert "<script" not in html
        for piece in kept:
            assert piece in html, (stored, piece, html)


def test_the_approval_card_html_keeps_an_inline_code_span_intact():
    html = MatrixAdapter._markdown_to_html(None, "run `<script>x()</script>` now")

    assert "<code>&lt;script&gt;x()&lt;/script&gt;</code>" in html
    assert "<script" not in html


def test_the_regex_fallback_escapes_the_fenced_command_too():
    for stored in (SCRIPT_BLOCK, ON_ATTR, IMAGE_MARKUP):
        html = MatrixAdapter._markdown_to_html_fallback(_pre_sanitize_matrix_markdown(stored))

        assert "<pre><code" in html
        assert "rm -rf photos" in html
        assert "<script" not in html


def test_format_message_leaves_image_markup_in_code_alone():
    assert MatrixAdapter.format_message(None, IMAGE_MARKUP) == IMAGE_MARKUP
    inline = "see `![alt](target)` for the shape"
    assert MatrixAdapter.format_message(None, inline) == inline

    assert MatrixAdapter.format_message(None, TILDE_BLOCK + "\n![alt](target)") == \
        TILDE_BLOCK + "\ntarget"


def test_format_message_still_strips_image_markup_in_prose():
    assert MatrixAdapter.format_message(None, "![cat](https://img.example.com/cat.png)") == \
        "https://img.example.com/cat.png"
