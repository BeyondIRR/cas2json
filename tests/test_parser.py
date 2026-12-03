# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2025-2026 BeyondIRR <https://beyondirr.com/>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""
Word extraction keeps only the text a reader can see.

From October 2026 NSDL prints every label twice: once in the page content, and once more in a
language layer that first paints an opaque cell over the original. Only the copy on top shows.
"""

from collections.abc import Iterator

import pymupdf
import pytest

from cas2json.parser import TEXT_EXTRACTION_FLAGS, BaseCASParser

CELL = pymupdf.Rect(5, 35, 120, 60)


@pytest.fixture
def page() -> Iterator[pymupdf.Page]:
    doc = pymupdf.open()
    yield doc.new_page(width=300, height=200)
    doc.close()


def texts(page: pymupdf.Page) -> list[str]:
    return [text for _, text in BaseCASParser.extract_words(page)]


def fill_polygon(page: pymupdf.Page, rect: pymupdf.Rect) -> None:
    """An opaque cell drawn as four lines, the way the NSDL layers draw theirs."""
    shape = page.new_shape()
    shape.draw_polyline([rect.tl, rect.tr, rect.br, rect.bl, rect.tl])
    shape.finish(color=None, fill=(0.6, 0.2, 0.2), closePath=True)
    shape.commit()


@pytest.mark.parametrize("cover", ["rectangle", "four-lines"])
def test_label_under_a_later_opaque_cell_is_dropped(page, cover):
    page.insert_text((10, 50), "Value in", fontsize=9)  # page content
    if cover == "rectangle":
        page.draw_rect(CELL, color=None, fill=(1, 1, 1))
    else:
        fill_polygon(page, CELL)
    page.insert_text((12, 51), "Value in", fontsize=9)  # the layer's copy, on top
    page.insert_text((10, 100), "INE000000101 ALPHA 10.00", fontsize=9)  # data, never covered

    words = BaseCASParser.extract_words(page)
    assert [text for _, text in words] == ["Value", "in", "INE000000101", "ALPHA", "10.00"]
    assert words[0][0].x0 == pytest.approx(12, abs=0.5)  # the copy a reader sees


def test_text_on_a_background_drawn_before_it_is_kept(page):
    page.draw_rect(CELL, color=None, fill=(0.6, 0.2, 0.2))
    page.insert_text((10, 50), "Value in", fontsize=9)
    assert texts(page) == ["Value", "in"]


def test_translucent_fill_does_not_hide_text(page):
    page.insert_text((10, 50), "Value in", fontsize=9)
    page.draw_rect(CELL, color=None, fill=(1, 1, 0), fill_opacity=0.4)
    assert texts(page) == ["Value", "in"]


def test_frame_with_a_hole_does_not_hide_the_text_inside(page):
    page.insert_text((10, 50), "Value in", fontsize=9)
    shape = page.new_shape()
    shape.draw_rect(pymupdf.Rect(CELL.x0 - 4, CELL.y0 - 4, CELL.x1 + 4, CELL.y1 + 4))
    shape.draw_rect(CELL)
    shape.finish(color=None, fill=(0, 0, 0), even_odd=True)
    shape.commit()
    assert texts(page) == ["Value", "in"]


def test_fill_that_is_not_a_rectangle_does_not_hide_text(page):
    page.insert_text((10, 50), "Value in", fontsize=9)
    # Three straight sides: filling closes the shape with a diagonal that leaves "Value" uncovered.
    shape = page.new_shape()
    shape.draw_polyline([CELL.tl, CELL.tr, CELL.br, pymupdf.Point(60, CELL.y1)])
    shape.finish(color=None, fill=(1, 1, 1), closePath=False)
    shape.commit()
    assert texts(page) == ["Value", "in"]


def test_page_without_hidden_text_reads_as_before(page):
    for i, line in enumerate(["NSDL Demat Account 2 1,234.50", "DP ID:IN300000 Client ID:10000001", "Total 1,234.50"]):
        page.insert_text((10 + 3 * i, 40 + 11 * i), line, fontsize=9)
    page.insert_text((200, 52), "superscript", fontsize=6)
    expected = [(pymupdf.Rect(w[:4]), w[4]) for w in page.get_text("words", sort=True, flags=TEXT_EXTRACTION_FLAGS)]
    assert BaseCASParser.extract_words(page) == expected
