"""Pure-Python server-generated thermal-receipt PNG preview card for changed links.

Uses only Python stdlib (zlib + struct) and the strict two-colour palette:
ink #14213D and paper #F5F0E6 (+ tints). Never renders gated, blocked, or dismissed content.
"""

from __future__ import annotations

import struct
import zlib

# Thermal receipt RGB colours (ink #14213D, paper #F5F0E6, plus tints)
INK = (0x14, 0x21, 0x3D)
PAPER = (0xF5, 0xF0, 0xE6)
BACKDROP = (0xE2, 0xDD, 0xD4)
INK_MUTED = (0x56, 0x5E, 0x70)
PAPER_TINT = (0xEA, 0xE4, 0xD8)
PAPER_TINT2 = (0xDF, 0xD9, 0xCE)

# Compact 5x7 uppercase/ASCII bitmap font for crisp thermal-printer rendering.
_FONT_5X7: dict[str, tuple[str, ...]] = {
    " ": (".....", ".....", ".....", ".....", ".....", ".....", "....."),
    "!": ("..#..", "..#..", "..#..", "..#..", "..#..", ".....", "..#.."),
    '"': (".#.#.", ".#.#.", ".....", ".....", ".....", ".....", "....."),
    "#": (".#.#.", "#####", ".#.#.", ".#.#.", "#####", ".#.#.", "....."),
    "$": ("..#..", ".####", "#.#..", ".###.", "..#.#", "####.", "..#.."),
    "%": ("##..#", "##.#.", "..#..", ".#...", "#.##.", "#..##", "....."),
    "&": (".##..", "#..#.", ".##..", "#.#.#", "#..#.", ".##.#", "....."),
    "'": ("..#..", "..#..", ".....", ".....", ".....", ".....", "....."),
    "(": ("...#.", "..#..", ".#...", ".#...", ".#...", "..#..", "...#."),
    ")": (".#...", "..#..", "...#.", "...#.", "...#.", "..#..", ".#..."),
    "*": (".....", "#.#.#", ".###.", "#####", ".###.", "#.#.#", "....."),
    "+": (".....", "..#..", "..#..", "#####", "..#..", "..#..", "....."),
    ",": (".....", ".....", ".....", ".....", "..#..", "..#..", ".#..."),
    "-": (".....", ".....", ".....", "#####", ".....", ".....", "....."),
    ".": (".....", ".....", ".....", ".....", ".....", "..#..", "..#.."),
    "/": ("....#", "...#.", "...#.", "..#..", ".#...", ".#...", "#...."),
    "0": (".###.", "#..##", "#.#.#", "#.#.#", "##..#", "#...#", ".###."),
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": (".###.", "#...#", "....#", "..##.", ".#...", "#....", "#####"),
    "3": ("####.", "....#", "....#", ".###.", "....#", "....#", "####."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "6": (".###.", "#....", "####.", "#...#", "#...#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "...#.", ".##.."),
    ":": (".....", "..#..", "..#..", ".....", "..#..", "..#..", "....."),
    ";": (".....", "..#..", "..#..", ".....", "..#..", "..#..", ".#..."),
    "=": (".....", ".....", "#####", ".....", "#####", ".....", "....."),
    "?": (".###.", "#...#", "...#.", "..#..", "..#..", ".....", "..#.."),
    "@": (".###.", "#...#", "#.###", "#.#.#", "#.###", "#....", ".###."),
    "A": (".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": (".###.", "#...#", "#....", "#....", "#....", "#...#", ".###."),
    "D": ("####.", "#...#", "#...#", "#...#", "#...#", "#...#", "####."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "F": ("#####", "#....", "#....", "####.", "#....", "#....", "#...."),
    "G": (".###.", "#...#", "#....", "#.###", "#...#", "#...#", ".###."),
    "H": ("#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "I": (".###.", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "J": ("..###", "...#.", "...#.", "...#.", "#..#.", "#..#.", ".##.."),
    "K": ("#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"),
    "L": ("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": ("#...#", "##.##", "#.#.#", "#.#.#", "#...#", "#...#", "#...#"),
    "N": ("#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#", "#...#"),
    "O": (".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "Q": (".###.", "#...#", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": (".###.", "#...#", "#....", ".###.", "....#", "#...#", ".###."),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "U": ("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": ("#...#", "#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "W": ("#...#", "#...#", "#...#", "#.#.#", "#.#.#", "##.##", "#...#"),
    "X": ("#...#", "#...#", ".#.#.", "..#..", ".#.#.", "#...#", "#...#"),
    "Y": ("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."),
    "Z": ("#####", "....#", "...#.", "..#..", ".#...", "#....", "#####"),
    "[": (".###.", ".#...", ".#...", ".#...", ".#...", ".#...", ".###."),
    "]": (".###.", "...#.", "...#.", "...#.", "...#.", "...#.", ".###."),
    "_": (".....", ".....", ".....", ".....", ".....", ".....", "#####"),
    "|": ("..#..", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
}


class _Canvas:
    def __init__(self, width: int, height: int, bg: tuple[int, int, int]) -> None:
        self.width = width
        self.height = height
        self.buf = bytearray(bytes(bg) * (width * height))

    def fill_rect(
        self, x: int, y: int, w: int, h: int, color: tuple[int, int, int]
    ) -> None:
        x0 = max(0, x)
        y0 = max(0, y)
        x1 = min(self.width, x + w)
        y1 = min(self.height, y + h)
        if x0 >= x1 or y0 >= y1:
            return
        row_bytes = bytes(color) * (x1 - x0)
        for py in range(y0, y1):
            start = (py * self.width + x0) * 3
            self.buf[start : start + len(row_bytes)] = row_bytes

    def draw_dashed_hline(
        self, x0: int, x1: int, y: int, color: tuple[int, int, int], dash: int = 6, gap: int = 4
    ) -> None:
        x = x0
        while x < x1:
            self.fill_rect(x, y, min(dash, x1 - x), 1, color)
            x += dash + gap

    def draw_text(
        self,
        x: int,
        y: int,
        text: str,
        color: tuple[int, int, int],
        *,
        scale: int = 2,
        strike: bool = False,
    ) -> int:
        # Normalize common currency/punctuation into ASCII glyph table
        norm = (
            text.replace("₹", "INR ")
            .replace("€", "EUR ")
            .replace("£", "GBP ")
            .replace("—", "-")
            .replace("–", "-")
            .replace("…", "...")
            .upper()
        )
        cx = x
        step = 6 * scale
        for ch in norm:
            glyph = _FONT_5X7.get(ch, _FONT_5X7[" "])
            for gy, row in enumerate(glyph):
                for gx, pixel in enumerate(row):
                    if pixel == "#":
                        self.fill_rect(cx + gx * scale, y + gy * scale, scale, scale, color)
            cx += step
        if strike and cx > x:
            self.fill_rect(x, y + 3 * scale, cx - x - scale, max(1, scale // 2 + 1), color)
        return cx - x

    def to_png(self) -> bytes:
        raw = bytearray()
        stride = self.width * 3
        for y in range(self.height):
            raw.append(0)  # Filter type 0 (None)
            row_start = y * stride
            raw.extend(self.buf[row_start : row_start + stride])

        def _chunk(chunk_type: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        idat = zlib.compress(bytes(raw), level=6)
        return (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", idat)
            + _chunk(b"IEND", b"")
        )


def _wrap_text(text: str, max_chars: int, max_lines: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        cand = f"{current} {word}".strip()
        if len(cand) <= max_chars:
            current = cand
        else:
            if current:
                lines.append(current)
            current = word[:max_chars]
            if len(lines) >= max_lines:
                break
    if current and len(lines) < max_lines:
        lines.append(current)
    return lines or ["(NONE)"]


def render_change_card_png(
    *,
    code: str,
    host: str,
    kind_label: str,
    before_excerpt: str | None,
    after_excerpt: str | None,
    from_timestamp: str,
    to_timestamp: str,
) -> bytes:
    """Render a 720x400 thermal-receipt PNG preview image using only #14213D and #F5F0E6."""
    w, h = 720, 400
    c = _Canvas(w, h, BACKDROP)

    # Thermal receipt body
    left, top, card_w, card_bottom = 24, 18, w - 48, h - 28
    c.fill_rect(left, top, card_w, card_bottom - top, PAPER)
    # Border lines
    c.fill_rect(left, top, card_w, 2, INK)
    c.fill_rect(left, top, 2, card_bottom - top, INK)
    c.fill_rect(left + card_w - 2, top, 2, card_bottom - top, INK)
    # Torn sawtooth bottom edge
    tooth = 16
    for tx in range(left, left + card_w, tooth):
        for row in range(8):
            span = max(0, tooth - row * 2)
            rw = min(span, left + card_w - (tx + row))
            c.fill_rect(tx + row, card_bottom + row, rw, 1, PAPER)

    # Header & stamp
    c.draw_text(44, 34, "SHORTTRACE - WHAT WE SAW", INK, scale=2)
    stamp = kind_label.upper()[:24]
    stamp_w = len(stamp) * 12 + 16
    c.fill_rect(44, 58, stamp_w, 22, INK)
    c.draw_text(52, 62, stamp, PAPER, scale=2)
    c.draw_text(44, 88, f"/{code}+  |  {host[:42]}", INK_MUTED, scale=1)
    c.draw_dashed_hline(44, w - 44, 104, INK_MUTED)

    # Before excerpt (struck-through)
    c.fill_rect(44, 114, w - 88, 104, PAPER_TINT)
    c.fill_rect(44, 114, 4, 104, INK_MUTED)
    c.draw_text(58, 122, f"WE SAW ON {from_timestamp}", INK_MUTED, scale=1)
    before_lines = _wrap_text(before_excerpt or "(NOT PRESENT)", 48, 3)
    for idx, line in enumerate(before_lines):
        c.draw_text(58, 140 + idx * 22, line, INK, scale=2, strike=bool(before_excerpt))

    # After excerpt
    c.fill_rect(44, 228, w - 88, 104, PAPER_TINT2)
    c.fill_rect(44, 228, 4, 104, INK)
    c.draw_text(58, 236, f"WE SAW ON {to_timestamp}", INK, scale=1)
    after_lines = _wrap_text(after_excerpt or "(REMOVED FROM PAGE)", 48, 3)
    for idx, line in enumerate(after_lines):
        c.draw_text(58, 254 + idx * 22, line, INK, scale=2)

    # Footer
    c.draw_text(
        44,
        348,
        "SNAPSHOTS RECORD WHAT OUR SERVER SAW AT THE TIMES SHOWN.",
        INK_MUTED,
        scale=1,
    )
    return c.to_png()
