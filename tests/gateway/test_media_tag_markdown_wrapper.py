"""Regression for #178787 — stripping a MEDIA: tag inside a Markdown link left a dangling `[label]()`.

A model that wraps its directive in a link or image (``[label](MEDIA:/tmp/x.html)``,
``![alt](MEDIA:/tmp/x.png)``) had only the MEDIA: span removed by the display/extract strip, so the
message text kept a hollow link. When the tag is the WHOLE destination the wrapper is now unwrapped
and the author's label is kept; a tag that is only part of a destination is left as before.
"""
import pytest

from gateway.platforms.base import BasePlatformAdapter, _strip_media_tag_directives


@pytest.mark.parametrize("text,expected", [
    ("Here is the presentation: **[Open or download HTML](MEDIA:/tmp/presentation.html)**",
     "Here is the presentation: **Open or download HTML**"),
    ("[Open or download HTML](MEDIA:/tmp/presentation.html)", "Open or download HTML"),
    ("- [Recovered ZIP](MEDIA:/tmp/archive.zip)", "- Recovered ZIP"),
    ("- ![Render](MEDIA:/tmp/render.png)", "- Render"),
    ("![Render](MEDIA:/tmp/render.png)", "Render"),
    ("see [deck](MEDIA:/tmp/d.html) now", "see deck now"),
    ("[](MEDIA:/tmp/a.png)", ""),
    ("[a](MEDIA:/tmp/a.png) and [b](MEDIA:/tmp/b.png)", "a and b"),
], ids=["bold", "link", "list-link", "list-image", "image", "mid-line", "empty-label", "two-links"])
def test_a_media_tag_that_is_the_whole_link_destination_unwraps_to_its_label(text, expected):
    assert _strip_media_tag_directives(text) == expected
    assert BasePlatformAdapter.strip_media_directives_for_display(text) == expected


def test_extract_media_unwraps_the_link_in_the_cleaned_caption():
    media, cleaned = BasePlatformAdapter.extract_media(
        "Here is the presentation: **[Open or download HTML](MEDIA:/tmp/presentation.html)**")
    assert media == [("/tmp/presentation.html", False)]
    assert cleaned == "Here is the presentation: **Open or download HTML**"


@pytest.mark.parametrize("text,expected", [
    ("Standalone MEDIA:/tmp/a.html end", "Standalone  end"),
    ("[x](MEDIA:/a.png \"title\")", "[x]( \"title\")"),     # tag is only part of the destination
    ("[x](MEDIA:/a.png#frag)", "[x](MEDIA:/a.png#frag)"),  # fragment: not the reported shape
    ("[a [b]](MEDIA:/tmp/a.png)", "[a [b]]()"),            # nested label: outside the narrow rule
], ids=["plain-tag", "title", "fragment", "nested-label"])
def test_plain_tags_and_partial_destinations_keep_todays_strip(text, expected):
    assert _strip_media_tag_directives(text) == expected


def test_a_tag_inside_a_code_span_stays_literal():
    text = "example `[x](MEDIA:/tmp/a.png)` here"
    assert _strip_media_tag_directives(text) == text
    assert BasePlatformAdapter.strip_media_directives_for_display(text) == text
