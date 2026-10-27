"""
A minimal PDF writer (no third-party library): A4 pages of text, rules and filled boxes in the built-in
Helvetica fonts, enough for the one-page ROI summary. Text is written as WinAnsi (cp1252); characters outside it
become "?". Content streams are left uncompressed (a few KB per page), so the file is easy to inspect and test.
"""

from typing import List, Tuple

PAGE_WIDTH, PAGE_HEIGHT = 595.0, 842.0

# Average Helvetica glyph width as a share of the font size (wrapping is approximate, on the safe side).
_AVG_WIDTH = 0.53


def _escape(text: str) -> bytes:
    data = text.encode("cp1252", errors="replace")
    return data.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _number(value: float) -> bytes:
    return f"{value:.2f}".encode()


def wrap(text: str, width: float, size: float) -> List[str]:
    """Greedy word wrap to `width` points."""

    limit = max(int(width / (size * _AVG_WIDTH)), 10)
    lines, current = [], ""

    for word in text.split():
        while len(word) > limit:  # a word longer than a line
            if current:
                lines.append(current)
                current = ""

            lines.append(word[:limit])
            word = word[limit:]

        candidate = f"{current} {word}".strip()

        if len(candidate) <= limit:
            current = candidate
        else:
            lines.append(current)
            current = word

    if current:
        lines.append(current)

    return lines or [""]


class SimplePdf:
    """Draw with top-left coordinates in points (y grows downwards); call new_page() when a page is full."""

    def __init__(self, title: str = ""):
        self.title = title
        self.pages: List[List[bytes]] = []
        self.new_page()

    def new_page(self) -> None:
        self.pages.append([])

    @property
    def _ops(self) -> List[bytes]:
        return self.pages[-1]

    def text(self, x: float, y: float, text: str, size: float = 10, bold: bool = False, gray: float = 0.0) -> None:
        """One line of text whose top is at y."""

        font = b"/F2" if bold else b"/F1"
        baseline = PAGE_HEIGHT - y - size
        self._ops.append(
            b"BT " + _number(gray) + b" g " + font + b" " + _number(size) + b" Tf "
            + _number(x) + b" " + _number(baseline) + b" Td (" + _escape(text) + b") Tj ET"
        )

    def paragraph(self, x: float, y: float, text: str, width: float, size: float = 9, gray: float = 0.0,
                  leading: float = 1.3) -> float:
        """Wrapped text; returns the y below it."""

        for line in wrap(text, width, size):
            self.text(x, y, line, size, gray=gray)
            y += size * leading

        return y

    def rule(self, x1: float, y: float, x2: float, gray: float = 0.75) -> None:
        self._ops.append(
            _number(gray) + b" G 0.5 w " + _number(x1) + b" " + _number(PAGE_HEIGHT - y) + b" m "
            + _number(x2) + b" " + _number(PAGE_HEIGHT - y) + b" l S"
        )

    def box(self, x: float, y: float, width: float, height: float, fill: float = 0.95, stroke: float = 0.8) -> None:
        self._ops.append(
            _number(fill) + b" g " + _number(stroke) + b" G 0.5 w " + _number(x) + b" "
            + _number(PAGE_HEIGHT - y - height) + b" " + _number(width) + b" " + _number(height) + b" re B"
        )

    def render(self) -> bytes:
        objects: List[bytes] = []  # object n is objects[n - 1]

        def add(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        add(b"<< /Type /Catalog /Pages 2 0 R >>")  # 1
        add(b"")  # 2: pages, filled in below
        add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")  # 3
        add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")  # 4
        info = add(b"<< /Title (" + _escape(self.title) + b") /Producer (Supply Chain Digital Twin) >>")

        page_ids: List[int] = []

        for ops in self.pages:
            stream = b"\n".join(ops)
            content = add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
            page_ids.append(add(
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 " + _number(PAGE_WIDTH) + b" " + _number(PAGE_HEIGHT)
                + b"] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents " + str(content).encode() + b" 0 R >>"
            ))

        kids = b" ".join(str(i).encode() + b" 0 R" for i in page_ids)
        objects[1] = b"<< /Type /Pages /Kids [" + kids + b"] /Count " + str(len(page_ids)).encode() + b" >>"

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: List[Tuple[int]] = []

        for number, body in enumerate(objects, start=1):
            offsets.append((len(out),))
            out += str(number).encode() + b" 0 obj\n" + body + b"\nendobj\n"

        xref = len(out)
        out += b"xref\n0 " + str(len(objects) + 1).encode() + b"\n0000000000 65535 f \n"

        for (offset,) in offsets:
            out += f"{offset:010d} 00000 n \n".encode()

        out += (
            b"trailer\n<< /Size " + str(len(objects) + 1).encode() + b" /Root 1 0 R /Info " + str(info).encode()
            + b" 0 R >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF\n"
        )
        return bytes(out)
