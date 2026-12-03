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

import io
import re
from itertools import pairwise

from pymupdf import TEXT_MEDIABOX_CLIP, TEXTFLAGS_TEXT, Document, Page, Point, Rect

from cas2json.enums import FileType
from cas2json.exceptions import CASParseError, IncorrectPasswordError
from cas2json.types import (
    BasePageData,
    CASMetaData,
    CASParsedData,
    DocumentData,
    InvestorInfo,
    LineData,
    WordData,
)

# Avoid dropping tiny separator glyphs from partially clipped rows.
TEXT_EXTRACTION_FLAGS = TEXTFLAGS_TEXT & ~TEXT_MEDIABOX_CLIP
# Words whose top or bottom edges differ by no more than this are sorted into one line.
WORD_SORT_TOLERANCE = 3

Word = tuple[float, float, float, float, str, int, int, int]
"""A word as PyMuPDF extracts it: ``(x0, y0, x1, y1, text, block_no, line_no, word_no)``."""
Glyph = tuple[str, float, float]
"""A character and the origin it is drawn at."""


def _is_rectangle(path: dict) -> bool:
    """True when the path is one axis-aligned rectangle: a single ``re``, or a loop of three or four lines."""
    items = path["items"]
    if len(items) == 1:
        return items[0][0] == "re"
    if len(items) not in (3, 4) or any(item[0] != "l" for item in items):
        return False
    # Filling closes the path: its last side runs back to the first corner, and must be straight too.
    corners = [items[0][1], *(item[2] for item in items), items[0][1]]
    joined = all(abs(a[2] - b[1]) < 0.01 for a, b in pairwise(items))
    return joined and all(abs(a.x - b.x) < 0.01 or abs(a.y - b.y) < 0.01 for a, b in pairwise(corners))


def _covered_glyphs(page: Page) -> set[Glyph]:
    """
    Characters that an opaque rectangle painted after them covers, i.e. that a reader cannot see.

    Text and paths share one drawing sequence (``seqno``), so a rectangle with a higher number lies on top.
    """
    try:
        covers = [
            (path["seqno"], path["rect"])
            for path in page.get_drawings()
            if path["type"] in ("f", "fs") and path.get("fill_opacity") == 1 and _is_rectangle(path)
        ]
        spans = page.get_texttrace() if covers else []
    except Exception:  # a malformed content stream must not abort text parsing
        return set()

    covered: set[Glyph] = set()
    for span in spans:
        later = [rect for seqno, rect in covers if seqno > span["seqno"] and rect.intersects(span["bbox"])]
        for code, _, origin, bbox in span["chars"] if later else ():
            if any(Point((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2) in rect for rect in later):
                covered.add((chr(code), origin[0], origin[1]))
    return covered


def _is_covered(word: Word, line_chars: list[dict], covered: set[Glyph]) -> bool:
    """A word is hidden when most of its characters (those of its line inside its box) are covered."""
    box = Rect(word[:4])
    flags = [
        (char["c"], char["origin"][0], char["origin"][1]) in covered
        for char in line_chars
        if not char["c"].isspace()
        and Point((char["bbox"][0] + char["bbox"][2]) / 2, (char["bbox"][1] + char["bbox"][3]) / 2) in box
    ]
    return sum(flags) * 2 > len(flags)


def _sort_words(words: list[Word], tolerance: float = WORD_SORT_TOLERANCE) -> list[Word]:
    """Sort words line-wise, forgiving small deviations: the order of PyMuPDF's ``get_text("words", sort=True)``."""
    if not words:
        return []
    words = sorted(words, key=lambda w: (w[3], w[0]))
    ordered: list[Word] = []
    line, lrect = [words[0]], Rect(words[0][:4])
    for word in words[1:]:
        rect = Rect(word[:4])
        if abs(rect.y0 - lrect.y0) <= tolerance or abs(rect.y1 - lrect.y1) <= tolerance:
            line.append(word)
            lrect |= rect
        else:
            ordered.extend(sorted(line, key=lambda w: w[0]))
            line, lrect = [word], rect
    ordered.extend(sorted(line, key=lambda w: w[0]))
    return ordered


class BaseCASParser:
    __slots__ = ("document",)

    def __init__(self, filename: str | io.IOBase, password: str | None = None) -> None:
        self.document: Document = self._get_document(filename, password)

    @staticmethod
    def _get_document(filename: str | io.IOBase, password: str | None) -> Document:
        """Open and return pymupdf Document instance."""
        if isinstance(filename, str):
            with open(filename, "rb") as f:
                data = f.read()
        elif hasattr(filename, "read") and hasattr(filename, "close"):  # file-like object
            filename.seek(0)
            data = filename.read()
        else:
            raise CASParseError("Invalid input. filename should be a string or a file like object")

        try:
            doc = Document(stream=data, filetype="pdf")
        except Exception as e:
            raise CASParseError(f"Unhandled error while opening file :: {e!s}") from e

        if doc.needs_pass and not doc.authenticate(password):
            raise IncorrectPasswordError("Incorrect PDF password!")
        return doc

    @staticmethod
    def parse_file_type(page_blocks: list[tuple]) -> FileType:
        """Parse file type using text of blocks. First page of File is preferred"""
        for block in page_blocks:
            block_text = block[4].strip()
            if re.search("CAMSCASWS", block_text):
                return FileType.CAMS
            elif re.search("KFINCASWS", block_text):
                return FileType.KFINTECH
            elif "NSDL Consolidated Account Statement" in block_text or "About NSDL" in block_text:
                return FileType.NSDL
            elif "Central Depository Services (India) Limited" in block_text:
                return FileType.CDSL
        return FileType.UNKNOWN

    @staticmethod
    def recover_lines(words: list[WordData], tolerance: int = 3, vertical_factor: int = 4) -> LineData:
        """
        Reconstitute text lines on the page by using the coordinates of the single words.

        Based on `get_sorted_text` of pymupdf.

        Parameters
        ----------
        words : list[WordData]
            List of words with their bounding boxes and text.
        tolerance : int
            The tolerance level for line reconstitution (should words be joined)
        vertical_factor : int
            Factor for detecting words aligned vertically.

        Returns
        -------
        LineData
            Generator of reconstituted text lines along with their word positions.
        """
        lines: list[tuple[str, Rect, list[WordData]]] = []
        line: list[WordData] = [words[0]]  # current line
        lrect: Rect = words[0][0]  # the line's rectangle

        for wr, text in words[1:]:
            # ignore vertical elements
            if abs(wr.x1 - wr.x0) * vertical_factor < abs(wr.y1 - wr.y0):
                continue
            # if this word matches top or bottom of the line, append it
            if abs(lrect.y0 - wr.y0) <= tolerance or abs(lrect.y1 - wr.y1) <= tolerance:
                line.append((wr, text))
                lrect |= wr
            else:
                # output current line and re-initialize
                # note that we sort the words in current line first
                word_pos = sorted(line, key=lambda w: w[0].x0)
                ltext = " ".join(w[1] for w in word_pos)
                lines.append((ltext, lrect, word_pos))
                line = [(wr, text)]
                lrect = wr

        # also append last unfinished line
        word_pos = sorted(line, key=lambda w: w[0].x0)
        ltext = " ".join(w[1] for w in word_pos)
        lines.append((ltext, lrect, word_pos))

        for ltext, _, word_pos in sorted(lines, key=lambda x: x[1].y1):
            yield ltext, word_pos

    @staticmethod
    def parse_investor_info(page: Page) -> InvestorInfo:
        """
        Parse investor info from NSDL statement using pymupdf tables.

        Parameters
        ----------
        page : Page
            The pymupdf page object to extract information from.

        Returns
        -------
        InvestorInfo
            The extracted investor information.
        """
        ...

    def extract_statement_metadata(self) -> CASMetaData:
        """Extract statement metadata like file type, version, statement period and investor info."""
        ...

    @staticmethod
    def extract_rules(
        page: Page,
    ) -> tuple[tuple[tuple[float, float, float], ...], tuple[tuple[float, float, float], ...]]:
        """
        Ruling lines drawn on the page: vertical ones as ``(x, y0, y1)`` and horizontal ones as ``(y, x0, x1)``.

        Parsers that read table cells from ruled grids override this; the base parser reads none.
        """
        return (), ()

    @staticmethod
    def extract_words(page: Page) -> list[WordData]:
        """
        Words of the page in reading order, without the text a reader cannot see.

        Newer NSDL statements carry their labels in language layers: the page content prints a label,
        then the visible layer paints its cell over it and prints the label again a few points away.
        Both copies are in the text layer; the covered one would double every title and merge
        neighbouring lines.
        """
        textpage = page.get_textpage(flags=TEXT_EXTRACTION_FLAGS)
        words: list[Word] = textpage.extractWORDS()
        # Drawing coordinates are those of the unrotated page; leave rotated pages as they are.
        if words and page.rotation == 0 and (covered := _covered_glyphs(page)):
            line_chars = {
                (block["number"], number): [char for span in line["spans"] for char in span["chars"]]
                for block in textpage.extractRAWDICT()["blocks"]
                for number, line in enumerate(block.get("lines", ()))
            }
            words = [word for word in words if not _is_covered(word, line_chars[(word[5], word[6])], covered)]
        return [(Rect(word[:4]), word[4]) for word in _sort_words(words)]

    def find_in_doc_page(self, text: str, page_no: int = 0) -> bool:
        """Check if the given text is present in the document's page."""
        page = self.document.load_page(page_no)
        return page.search_for(text) != []

    def parse_pdf(self) -> CASParsedData:
        """
        Parse CAS pdf and returns line data.

        Returns
        -------
        CASParsedData which includes investor info, file type, version and parsed text lines (as much as close to original layout)
        """

        metadata: CASMetaData = self.extract_statement_metadata()
        document_data: DocumentData[BasePageData] = []
        for page_num, page in enumerate(self.document):
            if metadata.file_type == FileType.NSDL and page_num == 0:
                # No useful data in first page of NSDL doc
                continue
            words = self.extract_words(page)
            if not words:
                continue
            width, height = page.rect.width, page.rect.height
            vertical_rules, horizontal_rules = self.extract_rules(page)
            document_data.append(
                BasePageData(
                    lines_data=self.recover_lines(words),
                    width=width,
                    height=height,
                    vertical_rules=vertical_rules,
                    horizontal_rules=horizontal_rules,
                )
            )

        return CASParsedData(document_data=document_data, metadata=metadata)
