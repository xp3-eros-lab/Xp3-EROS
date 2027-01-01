#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0 AND MIT
"""OpenVG GVFF parser, encoder, and vector badge/icon glyph synthesizer.

Clean-room Python implementation of Fujifilm's OpenVG 1.1 GVFF vector container
format for X-Pro3 v2.00 playback canister icons, film-dial icons, and aspect
ratio menu badges. Uses single-contour zero-width cut splicing (following the
MIT-licensed xt3-cfw technique) for X-Processor 4 menu renderers.
"""

from __future__ import annotations

import struct

# Normalized glyph polygons in [0, 1]^2 (y=0 bottom, y=1 top).
# Index 0 is outer contour; subsequent polygons are cutout holes.
_GLYPH_POLYS: dict[str, list[list[tuple[float, float]]]] = {
    "0": [
        [(0.2, 0.0), (0.8, 0.0), (1.0, 0.2), (1.0, 0.8), (0.8, 1.0), (0.2, 1.0), (0.0, 0.8), (0.0, 0.2)],
        [(0.30, 0.22), (0.70, 0.22), (0.74, 0.28), (0.74, 0.72), (0.70, 0.78), (0.30, 0.78), (0.26, 0.72), (0.26, 0.28)],
    ],
    "1": [
        [(0.2, 0.0), (0.85, 0.0), (0.85, 0.2), (0.65, 0.2), (0.65, 1.0), (0.4, 1.0), (0.15, 0.78), (0.25, 0.62), (0.42, 0.75), (0.42, 0.2), (0.2, 0.2)],
    ],
    "2": [
        [(0.0, 0.0), (1.0, 0.0), (1.0, 0.2), (0.32, 0.2), (0.98, 0.62), (0.98, 0.84), (0.76, 1.0), (0.24, 1.0), (0.02, 0.84), (0.02, 0.7), (0.26, 0.7), (0.32, 0.8), (0.68, 0.8), (0.74, 0.72), (0.74, 0.65), (0.0, 0.2)],
    ],
    "3": [
        [(0.05, 0.16), (0.25, 0.0), (0.76, 0.0), (1.0, 0.18), (1.0, 0.40), (0.80, 0.50), (0.96, 0.62), (0.96, 0.84), (0.74, 1.0), (0.24, 1.0), (0.06, 0.84), (0.22, 0.72), (0.32, 0.80), (0.66, 0.80), (0.72, 0.72), (0.66, 0.58), (0.42, 0.58), (0.42, 0.42), (0.68, 0.42), (0.74, 0.30), (0.66, 0.20), (0.32, 0.20), (0.20, 0.28)],
    ],
    "4": [
        [(0.62, 0.0), (0.86, 0.0), (0.86, 0.21), (1.0, 0.21), (1.0, 0.42), (0.86, 0.42), (0.86, 1.0), (0.56, 1.0), (0.0, 0.41), (0.0, 0.21), (0.62, 0.21)],
        [(0.27, 0.42), (0.62, 0.42), (0.62, 0.81)],
    ],
    "5": [
        [(0.06, 0.16), (0.26, 0.0), (0.76, 0.0), (1.0, 0.20), (1.0, 0.46), (0.78, 0.64), (0.26, 0.64), (0.26, 0.80), (0.94, 0.80), (0.94, 1.0), (0.04, 1.0), (0.04, 0.46), (0.68, 0.46), (0.74, 0.34), (0.68, 0.20), (0.28, 0.20), (0.20, 0.28)],
    ],
    "6": [
        [(0.20, 0.0), (0.80, 0.0), (1.0, 0.18), (1.0, 0.46), (0.80, 0.60), (0.28, 0.60), (0.28, 0.76), (0.40, 0.82), (0.78, 0.82), (0.90, 0.96), (0.72, 1.0), (0.26, 1.0), (0.0, 0.80), (0.0, 0.18)],
        [(0.28, 0.20), (0.72, 0.20), (0.75, 0.30), (0.72, 0.42), (0.28, 0.42)],
    ],
    "7": [
        [(0.0, 1.0), (1.0, 1.0), (1.0, 0.76), (0.48, 0.0), (0.20, 0.0), (0.70, 0.78), (0.0, 0.78)],
    ],
    "8": [
        [(0.20, 0.0), (0.80, 0.0), (1.0, 0.16), (1.0, 0.40), (0.84, 0.50), (0.98, 0.60), (0.98, 0.84), (0.78, 1.0), (0.22, 1.0), (0.02, 0.84), (0.02, 0.60), (0.16, 0.50), (0.0, 0.40), (0.0, 0.16)],
        [(0.26, 0.18), (0.74, 0.18), (0.74, 0.40), (0.26, 0.40)],
        [(0.26, 0.60), (0.74, 0.60), (0.74, 0.82), (0.26, 0.82)],
    ],
    "9": [
        [(0.12, 0.04), (0.30, 0.0), (0.74, 0.0), (1.0, 0.20), (1.0, 0.82), (0.80, 1.0), (0.20, 1.0), (0.0, 0.82), (0.0, 0.54), (0.20, 0.40), (0.72, 0.40), (0.72, 0.24), (0.60, 0.18), (0.22, 0.18)],
        [(0.28, 0.58), (0.72, 0.58), (0.72, 0.80), (0.28, 0.80)],
    ],
    "A": [
        [(0.0, 0.0), (0.24, 0.0), (0.32, 0.24), (0.68, 0.24), (0.76, 0.0), (1.0, 0.0), (0.64, 1.0), (0.36, 1.0)],
        [(0.38, 0.42), (0.50, 0.78), (0.62, 0.42)],
    ],
    "B": [
        [(0.0, 0.0), (0.72, 0.0), (0.88, 0.04), (0.97, 0.13), (1.0, 0.26), (0.97, 0.39), (0.87, 0.48), (0.76, 0.51), (0.86, 0.55), (0.94, 0.64), (0.96, 0.75), (0.93, 0.87), (0.84, 0.96), (0.68, 1.0), (0.0, 1.0)],
        [(0.25, 0.60), (0.25, 0.83), (0.62, 0.83), (0.70, 0.79), (0.72, 0.72), (0.69, 0.64), (0.61, 0.60)],
        [(0.25, 0.17), (0.25, 0.42), (0.64, 0.42), (0.73, 0.37), (0.75, 0.29), (0.72, 0.21), (0.63, 0.17)],
    ],
    "C": [
        [(1.0, 0.11), (0.72, 0.0), (0.31, 0.0), (0.0, 0.20), (0.0, 0.80), (0.31, 1.0), (0.72, 1.0), (1.0, 0.89), (0.91, 0.70), (0.68, 0.79), (0.40, 0.79), (0.25, 0.68), (0.25, 0.32), (0.40, 0.21), (0.68, 0.21), (0.91, 0.30)],
    ],
    "D": [
        [(0.0, 0.0), (0.68, 0.0), (0.92, 0.14), (1.0, 0.35), (1.0, 0.65), (0.92, 0.86), (0.68, 1.0), (0.0, 1.0)],
        [(0.25, 0.20), (0.25, 0.80), (0.62, 0.80), (0.75, 0.68), (0.75, 0.32), (0.62, 0.20)],
    ],
    "E": [
        [(0.0, 0.0), (1.0, 0.0), (1.0, 0.24), (0.27, 0.24), (0.27, 0.39), (0.90, 0.39), (0.90, 0.61), (0.27, 0.61), (0.27, 0.76), (1.0, 0.76), (1.0, 1.0), (0.0, 1.0)],
    ],
    "F": [
        [(0.0, 0.0), (0.25, 0.0), (0.25, 0.43), (0.87, 0.43), (0.87, 0.64), (0.25, 0.64), (0.25, 0.79), (1.0, 0.79), (1.0, 1.0), (0.0, 1.0)],
    ],
    "G": [
        [(1.0, 0.12), (0.72, 0.0), (0.30, 0.0), (0.0, 0.20), (0.0, 0.80), (0.30, 1.0), (0.74, 1.0), (0.98, 0.88), (0.88, 0.70), (0.68, 0.80), (0.38, 0.80), (0.25, 0.68), (0.25, 0.32), (0.38, 0.20), (0.74, 0.20), (0.74, 0.38), (0.50, 0.38), (0.50, 0.56), (1.0, 0.56)],
    ],
    "H": [
        [(0.0, 0.0), (0.26, 0.0), (0.26, 0.39), (0.74, 0.39), (0.74, 0.0), (1.0, 0.0), (1.0, 1.0), (0.74, 1.0), (0.74, 0.61), (0.26, 0.61), (0.26, 1.0), (0.0, 1.0)],
    ],
    "I": [
        [(0.20, 0.0), (0.80, 0.0), (0.80, 0.20), (0.63, 0.20), (0.63, 0.80), (0.80, 0.80), (0.80, 1.0), (0.20, 1.0), (0.20, 0.80), (0.37, 0.80), (0.37, 0.20), (0.20, 0.20)],
    ],
    "J": [
        [(0.04, 0.18), (0.26, 0.0), (0.72, 0.0), (0.94, 0.20), (0.94, 1.0), (0.68, 1.0), (0.68, 0.24), (0.58, 0.18), (0.34, 0.18), (0.24, 0.28), (0.04, 0.28)],
    ],
    "K": [
        [(0.0, 0.0), (0.26, 0.0), (0.26, 0.38), (0.68, 0.0), (1.0, 0.0), (0.52, 0.50), (1.0, 1.0), (0.68, 1.0), (0.26, 0.60), (0.26, 1.0), (0.0, 1.0)],
    ],
    "L": [
        [(0.0, 0.0), (0.96, 0.0), (0.96, 0.22), (0.28, 0.22), (0.28, 1.0), (0.0, 1.0)],
    ],
    "M": [
        [(0.0, 0.0), (0.22, 0.0), (0.22, 0.62), (0.43, 0.18), (0.57, 0.18), (0.78, 0.62), (0.78, 0.0), (1.0, 0.0), (1.0, 1.0), (0.74, 1.0), (0.50, 0.48), (0.26, 1.0), (0.0, 1.0)],
    ],
    "N": [
        [(0.0, 0.0), (0.25, 0.0), (0.25, 0.62), (0.75, 0.0), (1.0, 0.0), (1.0, 1.0), (0.75, 1.0), (0.75, 0.38), (0.25, 1.0), (0.0, 1.0)],
    ],
    "O": [
        [(0.22, 0.0), (0.78, 0.0), (1.0, 0.22), (1.0, 0.78), (0.78, 1.0), (0.22, 1.0), (0.0, 0.78), (0.0, 0.22)],
        [(0.30, 0.20), (0.70, 0.20), (0.75, 0.28), (0.75, 0.72), (0.70, 0.80), (0.30, 0.80), (0.25, 0.72), (0.25, 0.28)],
    ],
    "P": [
        [(0.0, 0.0), (0.26, 0.0), (0.26, 0.35), (0.69, 0.35), (0.88, 0.42), (1.0, 0.59), (1.0, 0.76), (0.90, 0.91), (0.72, 1.0), (0.0, 1.0)],
        [(0.26, 0.55), (0.26, 0.79), (0.64, 0.79), (0.74, 0.73), (0.74, 0.62), (0.64, 0.55)],
    ],
    "Q": [
        [(0.22, 0.04), (0.72, 0.04), (0.86, 0.0), (1.0, 0.14), (0.90, 0.24), (1.0, 0.34), (1.0, 0.78), (0.78, 1.0), (0.22, 1.0), (0.0, 0.78), (0.0, 0.26)],
        [(0.30, 0.22), (0.68, 0.22), (0.75, 0.30), (0.75, 0.72), (0.70, 0.80), (0.30, 0.80), (0.25, 0.72), (0.25, 0.30)],
    ],
    "R": [
        [(0.0, 0.0), (0.25, 0.0), (0.25, 0.40), (0.52, 0.40), (0.75, 0.0), (1.0, 0.0), (0.75, 0.44), (0.87, 0.50), (0.95, 0.60), (0.98, 0.72), (0.95, 0.85), (0.85, 0.95), (0.68, 1.0), (0.0, 1.0)],
        [(0.25, 0.57), (0.25, 0.82), (0.62, 0.82), (0.71, 0.78), (0.73, 0.70), (0.70, 0.61), (0.61, 0.57)],
    ],
    "S": [
        [(0.04, 0.16), (0.24, 0.0), (0.76, 0.0), (0.98, 0.18), (0.98, 0.44), (0.78, 0.58), (0.28, 0.62), (0.24, 0.76), (0.34, 0.82), (0.76, 0.82), (0.90, 0.96), (0.74, 1.0), (0.24, 1.0), (0.02, 0.84), (0.02, 0.58), (0.22, 0.44), (0.72, 0.40), (0.76, 0.24), (0.66, 0.18), (0.22, 0.18)],
    ],
    "T": [
        [(0.37, 0.0), (0.63, 0.0), (0.63, 0.78), (1.0, 0.78), (1.0, 1.0), (0.0, 1.0), (0.0, 0.78), (0.37, 0.78)],
    ],
    "U": [
        [(0.0, 0.20), (0.22, 0.0), (0.78, 0.0), (1.0, 0.20), (1.0, 1.0), (0.74, 1.0), (0.74, 0.24), (0.66, 0.18), (0.34, 0.18), (0.26, 0.24), (0.26, 1.0), (0.0, 1.0)],
    ],
    "V": [
        [(0.36, 0.0), (0.64, 0.0), (1.0, 1.0), (0.74, 1.0), (0.50, 0.26), (0.26, 1.0), (0.0, 1.0)],
    ],
    "W": [
        [(0.18, 0.0), (0.38, 0.0), (0.50, 0.52), (0.62, 0.0), (0.82, 0.0), (1.0, 1.0), (0.78, 1.0), (0.68, 0.34), (0.56, 0.82), (0.44, 0.82), (0.32, 0.34), (0.22, 1.0), (0.0, 1.0)],
    ],
    "X": [
        [(0.0, 0.0), (0.28, 0.0), (0.50, 0.34), (0.72, 0.0), (1.0, 0.0), (0.64, 0.50), (1.0, 1.0), (0.72, 1.0), (0.50, 0.66), (0.28, 1.0), (0.0, 1.0), (0.36, 0.50)],
    ],
    "Y": [
        [(0.37, 0.0), (0.63, 0.0), (0.63, 0.42), (1.0, 1.0), (0.72, 1.0), (0.50, 0.62), (0.28, 1.0), (0.0, 1.0), (0.37, 0.42)],
    ],
    "Z": [
        [(0.0, 0.0), (1.0, 0.0), (1.0, 0.20), (0.34, 0.20), (1.0, 0.80), (1.0, 1.0), (0.0, 1.0), (0.0, 0.80), (0.66, 0.80), (0.0, 0.20)],
    ],
    "p": [
        [(0.0, -0.20), (0.24, -0.20), (0.24, 0.07), (0.38, 0.0), (0.76, 0.0), (0.97, 0.16), (1.0, 0.36), (0.97, 0.56), (0.76, 0.72), (0.38, 0.72), (0.24, 0.65), (0.24, 0.72), (0.0, 0.72)],
        [(0.24, 0.22), (0.36, 0.17), (0.67, 0.17), (0.76, 0.26), (0.76, 0.46), (0.67, 0.55), (0.36, 0.55), (0.24, 0.50)],
    ],
    "a": [
        [(0.22, 0.0), (0.64, 0.0), (0.76, 0.07), (0.78, 0.0), (1.0, 0.0), (1.0, 0.72), (0.78, 0.72), (0.76, 0.65), (0.64, 0.72), (0.22, 0.72), (0.02, 0.56), (0.0, 0.36), (0.02, 0.16)],
        [(0.27, 0.17), (0.65, 0.17), (0.75, 0.26), (0.75, 0.46), (0.65, 0.55), (0.27, 0.55), (0.22, 0.44), (0.22, 0.28)],
    ],
    "n": [
        [(0.0, 0.0), (0.24, 0.0), (0.24, 0.48), (0.35, 0.54), (0.66, 0.54), (0.76, 0.46), (0.76, 0.0), (1.0, 0.0), (1.0, 0.54), (0.94, 0.66), (0.73, 0.72), (0.36, 0.72), (0.24, 0.64), (0.24, 0.72), (0.0, 0.72)],
    ],
    ":": [
        [(0.28, 0.14), (0.72, 0.14), (0.72, 0.36), (0.28, 0.36)],
        [(0.28, 0.64), (0.72, 0.64), (0.72, 0.86), (0.28, 0.86)],
    ],
    "-": [
        [(0.10, 0.40), (0.90, 0.40), (0.90, 0.60), (0.10, 0.60)],
    ],
    "+": [
        [(0.38, 0.10), (0.62, 0.10), (0.62, 0.38), (0.90, 0.38), (0.90, 0.62), (0.62, 0.62), (0.62, 0.90), (0.38, 0.90), (0.38, 0.62), (0.10, 0.62), (0.10, 0.38), (0.38, 0.38)],
    ],
}

# Coordinate consumption per OpenVG path command byte (even indices are x,y pairs * 2).
_VG_CMD_FLOATS = {
    0x00: 0,  # VG_CLOSE_PATH
    0x02: 2,  # VG_MOVE_TO_ABS
    0x03: 2,  # VG_MOVE_TO_REL
    0x04: 2,  # VG_LINE_TO_ABS
    0x05: 2,  # VG_LINE_TO_REL
    0x06: 1,  # VG_HLINE_TO_ABS
    0x08: 1,  # VG_VLINE_TO_ABS
    0x0A: 4,  # VG_QUAD_TO_ABS
    0x0C: 6,  # VG_CUBIC_TO_ABS
    0x0E: 2,  # VG_SQUAD_TO_ABS
    0x10: 4,  # VG_SCUBIC_TO_ABS
    0x12: 5,  # VG_SCCWARC_TO_ABS
    0x14: 5,  # VG_SCWARC_TO_ABS
    0x16: 5,  # VG_LCCWARC_TO_ABS
    0x18: 5,  # VG_LCWARC_TO_ABS
}


def signed_area(pts: list[tuple[float, float]]) -> float:
    area = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return area * 0.5


def subpath_signed_area(cmds: list[int], coords: list[float]) -> float:
    pts: list[tuple[float, float]] = []
    idx = 0
    for c in cmds:
        op = c & 0x1E
        if op == 0x00:
            break
        nf = _VG_CMD_FLOATS.get(op, 2)
        if nf >= 2 and idx + nf <= len(coords):
            pts.append((coords[idx + nf - 2], coords[idx + nf - 1]))
        idx += nf
    return signed_area(pts) if len(pts) >= 3 else 0.0


def split_subpaths(cmds: list[int], coords: list[float]) -> list[tuple[list[int], list[float]]]:
    subs: list[tuple[list[int], list[float]]] = []
    cur_c: list[int] = []
    cur_xy: list[float] = []
    idx = 0
    for c in cmds:
        op = c & 0x1E
        if op not in _VG_CMD_FLOATS:
            raise ValueError(f"Unsupported OpenVG path opcode {c:#04x}")
        if op == 0x02 and cur_c:
            subs.append((cur_c, cur_xy))
            cur_c, cur_xy = [], []
        nf = _VG_CMD_FLOATS[op]
        if idx + nf > len(coords):
            raise ValueError(f"Truncated OpenVG coordinates for opcode {c:#04x}: need {idx + nf}, have {len(coords)}")
        cur_c.append(c)
        cur_xy.extend(coords[idx : idx + nf])
        idx += nf
        if op == 0x00:
            subs.append((cur_c, cur_xy))
            cur_c, cur_xy = [], []
    if cur_c:
        subs.append((cur_c, cur_xy))
    return subs


def join_subpaths(subs: list[tuple[list[int], list[float]]]) -> tuple[list[int], list[float]]:
    cmds: list[int] = []
    coords: list[float] = []
    for c, xy in subs:
        cmds.extend(c)
        coords.extend(xy)
    return cmds, coords


def gvff_byte_len(buf: bytes | bytearray, start: int) -> int:
    """Compute exact byte size of a GVFF payload at buf[start:]."""
    if buf[start : start + 4] != b"GVFF":
        raise ValueError(f"Expected GVFF signature at {start:#x}")
    hdr_size, n_paths, n_paints = struct.unpack_from("<3I", buf, start + 0x10)
    if hdr_size != 0x38:
        raise ValueError(f"Unexpected GVFF header size {hdr_size:#x}")
    pos = start + hdr_size + n_paints * 36
    for _ in range(n_paths):
        n_cmds, coord_bytes = struct.unpack_from("<2I", buf, pos + 44)
        pos += 52 + ((n_cmds + 4) & ~3) + coord_bytes
    return pos - start


def parse_gvff(data: bytes) -> dict:
    if data[:4] != b"GVFF":
        raise ValueError("Invalid GVFF magic")
    hdr_size, n_paths, n_paints = struct.unpack_from("<3I", data, 0x10)
    if hdr_size != 0x38:
        raise ValueError(f"Unexpected GVFF header size {hdr_size:#x}")
    pos = hdr_size
    paints = [{"raw": data[pos + i * 36 : pos + (i + 1) * 36]} for i in range(n_paints)]
    pos += n_paints * 36
    paths = []
    for _ in range(n_paths):
        p_hdr = bytearray(data[pos : pos + 44])
        n_cmds, coord_bytes = struct.unpack_from("<2I", data, pos + 44)
        pos += 52
        cmds = list(data[pos : pos + n_cmds])
        pos += (n_cmds + 4) & ~3
        coords = list(struct.unpack_from(f"<{coord_bytes // 4}f", data, pos))
        pos += coord_bytes
        paths.append({"hdr": p_hdr, "cmds": cmds, "coords": coords})
    if pos != len(data):
        raise ValueError(f"GVFF trailing bytes: parsed {pos} != len {len(data)}")
    return {"hdr": bytearray(data[:hdr_size]), "paints": paints, "paths": paths}


def encode_gvff(g: dict) -> bytes:
    out = bytearray(g["hdr"])
    struct.pack_into("<2I", out, 0x14, len(g["paths"]), len(g["paints"]))
    for p in g["paints"]:
        out.extend(p["raw"])
    for path in g["paths"]:
        out.extend(path["hdr"])
        n_cmds = len(path["cmds"])
        out.extend(struct.pack("<2I", n_cmds, len(path["coords"]) * 4))
        out.extend(bytes(path["cmds"]))
        out.extend(b"\x00" * (((n_cmds + 4) & ~3) - n_cmds))
        out.extend(struct.pack(f"<{len(path['coords'])}f", *path["coords"]))
    return bytes(out)


def _map_letter_with_winding(
    polys: list[list[tuple[float, float]]],
    box: tuple[float, float, float, float],
    outer_sign: float,
) -> list[tuple[list[int], list[float]]]:
    """Map normalized letter polygons into box with opposite winding for outer vs holes."""
    x0, x1, y_bot, y_top = box
    out_subs: list[tuple[list[int], list[float]]] = []
    for idx, poly in enumerate(polys):
        mapped = [(x0 + u * (x1 - x0), y_bot + v * (y_top - y_bot)) for u, v in poly]
        # For ':' (all standalone solid boxes), every polygon is an outer contour.
        is_outer = idx == 0 or (len(polys) == 2 and all(len(p) == 4 for p in polys))
        want_sign = outer_sign if is_outer else -outer_sign
        if signed_area(mapped) * want_sign < 0:
            mapped.reverse()
        cmds = [0x02] + [0x04] * (len(mapped) - 1) + [0x00]
        coords: list[float] = []
        for x, y in mapped:
            coords.extend([x, y])
        out_subs.append((cmds, coords))
    return out_subs


def badge_tag_for_name(name: str) -> str:
    """Derive a crisp 2-4 character canister code from an Xp3 EROS LookSpec name."""
    upper = name.upper()
    cleaned = "".join(ch for ch in upper if ch in _GLYPH_POLYS)
    if "T800" in upper or "TUNGSTEN" in upper:
        return "T800"
    if "SOLAR" in upper or "DAYLIGHT" in upper:
        return "800"
    if "TOKYO" in upper or "88" in upper:
        return "88"
    if "SKIN" in upper or "400" in upper:
        return "400"
    if "SLIDE" in upper or "64" in upper:
        return "64"
    if "MONO" in upper:
        return "BW"
    if "CHROMA" in upper:
        return "CHRM"
    if "CYBER" in upper or "TEAL" in upper:
        return "CYBR"
    if "PORTRAIT" in upper or "WARM" in upper:
        return "WARM"
    if "VIVID" in upper:
        return "VIVD"
    if "IDENTITY" in upper or "1:1" in upper:
        return "1:1"
    return cleaned[:4] or "LUT"


def build_custom_canister_60x30(stock_canister_gvff: bytes, label: str) -> bytes:
    """Synthesize a custom 60x30 playback GVFF icon with OpenVG double-winding vector text.

    Uses Fujifilm X-Pro3's 60x30 GVFF container (0xFF000696, path[0]=60x30 bounds,
    path[1]=foreground paint), enforces VG_EVEN_ODD (0x1900) and opposite outer/hole
    winding so cutouts work identically under both EVEN_ODD and NON_ZERO fill rules.
    """
    tag = "".join(ch for ch in label.upper() if ch in _GLYPH_POLYS)[:4]
    if not tag:
        tag = "LUT"
    g = parse_gvff(stock_canister_gvff)
    if len(g["paths"]) < 2:
        raise ValueError("Expected >= 2 paths in stock 60x30 GVFF template")

    fg_path = dict(g["paths"][1])
    fg_path["hdr"] = bytearray(fg_path["hdr"])
    struct.pack_into("<I", fg_path["hdr"], 0x18, 0x1900)  # VG_EVEN_ODD

    # Center text inside 60x30 (x=[4..56], y=[-25..-5]).
    avail_w = 50.0
    n_chars = len(tag)
    gap = 2.0 if n_chars <= 3 else 1.5
    char_w = min(13.0, (avail_w - gap * (n_chars - 1)) / n_chars)
    total_w = char_w * n_chars + gap * (n_chars - 1)
    x_cur = (60.0 - total_w) * 0.5
    y_bot, y_top = -24.5, -5.5

    all_subs: list[tuple[list[int], list[float]]] = []
    for ch in tag:
        all_subs.extend(
            _map_letter_with_winding(_GLYPH_POLYS[ch], (x_cur, x_cur + char_w, y_bot, y_top), outer_sign=1.0)
        )
        x_cur += char_w + gap

    fg_path["cmds"], fg_path["coords"] = join_subpaths(all_subs)
    g["paths"] = [g["paths"][0], fg_path]
    encoded = encode_gvff(g)
    if encode_gvff(parse_gvff(encoded)) != encoded:
        raise RuntimeError("GVFF roundtrip re-encode mismatch")
    return encoded


def _split_subpaths(cmds: list[int], coords: list[float]) -> list[tuple[list[int], list[float]]]:
    """Split flattened OpenVG command/coord arrays into individual MoveTo subpaths."""
    subs: list[tuple[list[int], list[float]]] = []
    cur_c: list[int] = []
    cur_xy: list[float] = []
    ci = 0
    arg_counts = {0x00: 0, 0x02: 2, 0x04: 2, 0x0A: 4, 0x0C: 6}
    for c in cmds:
        if c == 0x02 and cur_c:
            subs.append((cur_c, cur_xy))
            cur_c, cur_xy = [], []
        n = arg_counts[c]
        cur_c.append(c)
        cur_xy.extend(coords[ci : ci + n])
        ci += n
    if cur_c:
        subs.append((cur_c, cur_xy))
    return subs


def _map_letter_one_contour(
    polys: list[list[tuple[float, float]]],
    box: tuple[float, float, float, float],
    outer_sign: float,
) -> list[tuple[list[int], list[float]]]:
    """Map letter polygons into box using xt3-cfw one_contour zero-width cut splicing.

    X-Processor 4's menu-row OpenVG renderer draws separate counter subpaths as filled blobs.
    Joining each hole to the outer contour via a zero-width bridge at the closest vertex pair
    produces a single closed polyline compatible with both VG_EVEN_ODD and VG_NON_ZERO.
    """
    x0, x1, y_bot, y_top = box
    mapped_polys = [[(x0 + u * (x1 - x0), y_bot + v * (y_top - y_bot)) for u, v in p] for p in polys]

    # Standalone two-box characters (e.g. ':') stay separate outer contours.
    if len(mapped_polys) == 2 and all(len(p) == 4 for p in mapped_polys):
        out_subs: list[tuple[list[int], list[float]]] = []
        for poly in mapped_polys:
            pts = list(poly)
            if signed_area(pts) * outer_sign < 0:
                pts.reverse()
            cmds = [0x02] + [0x04] * (len(pts) - 1) + [0x00]
            coords = [v for xy in pts for v in xy]
            out_subs.append((cmds, coords))
        return out_subs

    mapped_polys.sort(key=lambda p: -abs(signed_area(p)))
    outer = list(mapped_polys[0])
    if signed_area(outer) * outer_sign < 0:
        outer.reverse()
    for inner in mapped_polys[1:]:
        hole = list(inner)
        if signed_area(hole) * outer_sign > 0:
            hole.reverse()
        i, j = min(
            ((a, b) for a in range(len(outer)) for b in range(len(hole))),
            key=lambda ab: (outer[ab[0]][0] - hole[ab[1]][0]) ** 2 + (outer[ab[0]][1] - hole[ab[1]][1]) ** 2,
        )
        outer = outer[: i + 1] + hole[j:] + hole[: j + 1] + outer[i:]
    cmds = [0x02] + [0x04] * (len(outer) - 1) + [0x00]
    coords = [v for xy in outer for v in xy]
    return [(cmds, coords)]


def build_custom_dial_icon_36x36(stock_dial_gvff: bytes, label: str) -> bytes:
    """Synthesize a crisp 36x36 monochrome film canister GVFF dial icon (x18[4] or x18[6]).

    Preserves the authentic 35mm canister subpath (largest bbox subpath from
    stock 0x002FB514 selected / 0x002FBC84 unselected template) AND its original
    fg_path fill_rule (0x1900 EVEN_ODD selected / 0x1901 NON_ZERO unselected) and paints,
    splicing single-contour glyphs inside [4.2..28.5, -26.5..-11.0].
    """
    tag = "".join(ch for ch in label.upper() if ch in _GLYPH_POLYS)[:4]
    if not tag:
        tag = "LUT"
    g = parse_gvff(stock_dial_gvff)
    if len(g["paths"]) < 2:
        raise ValueError("Expected >= 2 paths in stock 36x36 GVFF template")

    fg_path = dict(g["paths"][1])
    fg_path["hdr"] = bytearray(fg_path["hdr"])

    subs = _split_subpaths(fg_path["cmds"], fg_path["coords"])
    canister_sub = max(
        subs,
        key=lambda sc: (max(sc[1][0::2]) - min(sc[1][0::2])) * (max(sc[1][1::2]) - min(sc[1][1::2])),
    )
    canister_pts = list(zip(canister_sub[1][0::2], canister_sub[1][1::2]))
    canister_sign = 1.0 if signed_area(canister_pts) >= 0 else -1.0
    letter_outer_sign = -canister_sign

    avail_w = 24.0
    n_chars = len(tag)
    gap = 1.5 if n_chars <= 2 else (1.2 if n_chars == 3 else 0.9)
    char_w = min(7.5, (avail_w - gap * (n_chars - 1)) / n_chars)
    total_w = char_w * n_chars + gap * (n_chars - 1)
    x_cur = 4.2 + (avail_w - total_w) * 0.5
    y_bot, y_top = -26.2, -11.2

    all_subs: list[tuple[list[int], list[float]]] = []
    for ch in tag:
        all_subs.extend(
            _map_letter_one_contour(
                _GLYPH_POLYS[ch],
                (x_cur, x_cur + char_w, y_bot, y_top),
                outer_sign=letter_outer_sign,
            )
        )
        x_cur += char_w + gap
    all_subs.append(canister_sub)

    fg_path["cmds"], fg_path["coords"] = join_subpaths(all_subs)
    g["paths"] = [g["paths"][0], fg_path]
    encoded = encode_gvff(g)
    if encode_gvff(parse_gvff(encoded)) != encoded:
        raise RuntimeError("GVFF 36x36 roundtrip re-encode mismatch")
    return encoded


# Bold condensed aspect-ratio glyphs tuned to match Fujifilm's native 3:2 / 16:9 / 1:1 UI weight.
_ASPECT_GLYPH_POLYS: dict[str, list[list[tuple[float, float]]]] = {
    "4": [
        [(0.58, 0.0), (0.87, 0.0), (0.87, 0.22), (1.0, 0.22), (1.0, 0.45), (0.87, 0.45), (0.87, 1.0), (0.54, 1.0), (0.0, 0.44), (0.0, 0.22), (0.58, 0.22)],
        [(0.28, 0.45), (0.58, 0.45), (0.58, 0.78)],
    ],
    "3": [
        [(0.04, 0.17), (0.24, 0.0), (0.78, 0.0), (1.0, 0.18), (1.0, 0.41), (0.82, 0.51), (0.97, 0.62), (0.97, 0.84), (0.76, 1.0), (0.23, 1.0), (0.04, 0.84), (0.22, 0.70), (0.33, 0.78), (0.64, 0.78), (0.70, 0.71), (0.64, 0.59), (0.39, 0.59), (0.39, 0.41), (0.66, 0.41), (0.72, 0.30), (0.65, 0.22), (0.33, 0.22), (0.20, 0.30)],
    ],
    ":": [
        [(0.18, 0.15), (0.82, 0.15), (0.82, 0.39), (0.18, 0.39)],
        [(0.18, 0.61), (0.82, 0.61), (0.82, 0.85), (0.18, 0.85)],
    ],
    "X": [
        [(0.0, 0.0), (0.31, 0.0), (0.50, 0.33), (0.69, 0.0), (1.0, 0.0), (0.66, 0.50), (1.0, 1.0), (0.69, 1.0), (0.50, 0.67), (0.31, 1.0), (0.0, 1.0), (0.34, 0.50)],
    ],
    "p": [
        [(0.0, -0.20), (0.28, -0.20), (0.28, 0.06), (0.40, 0.0), (0.76, 0.0), (0.97, 0.16), (1.0, 0.37), (0.97, 0.58), (0.76, 0.74), (0.40, 0.74), (0.28, 0.67), (0.28, 0.74), (0.0, 0.74)],
        [(0.28, 0.23), (0.38, 0.19), (0.65, 0.19), (0.73, 0.27), (0.73, 0.47), (0.65, 0.55), (0.38, 0.55), (0.28, 0.50)],
    ],
    "a": [
        [(0.21, 0.0), (0.62, 0.0), (0.74, 0.06), (0.76, 0.0), (1.0, 0.0), (1.0, 0.74), (0.76, 0.74), (0.74, 0.67), (0.62, 0.74), (0.21, 0.74), (0.02, 0.58), (0.0, 0.37), (0.02, 0.16)],
        [(0.28, 0.19), (0.63, 0.19), (0.72, 0.27), (0.72, 0.47), (0.63, 0.55), (0.28, 0.55), (0.24, 0.45), (0.24, 0.29)],
    ],
    "n": [
        [(0.0, 0.0), (0.28, 0.0), (0.28, 0.48), (0.37, 0.53), (0.64, 0.53), (0.72, 0.46), (0.72, 0.0), (1.0, 0.0), (1.0, 0.55), (0.94, 0.67), (0.72, 0.74), (0.37, 0.74), (0.28, 0.66), (0.28, 0.74), (0.0, 0.74)],
    ],
}


def build_aspect_badge_gvff(stock_template: bytes, label: str, width: int, height: int) -> bytes:
    """Synthesize a crisp OpenVG GVFF aspect-ratio menu badge keeping the stock [L]/[M]/[S] pill + 4:3/65:24."""
    g = parse_gvff(stock_template)
    if len(g["paths"]) < 2:
        raise ValueError("Expected stock aspect GVFF with >= 2 paths")
    tmpl_w, tmpl_neg_h = struct.unpack_from("<2f", g["hdr"], 0x30)
    if (round(tmpl_w), round(-tmpl_neg_h)) != (width, height):
        struct.pack_into("<2f", g["hdr"], 0x30, float(width), -float(height))
        bg_path = dict(g["paths"][0])
        bg_path["hdr"] = bytearray(bg_path["hdr"])
        bg_path["cmds"] = [0x02, 0x04, 0x04, 0x04, 0x00]
        bg_path["coords"] = [float(width), -float(height), 0.0, -float(height), 0.0, 0.0, float(width), 0.0]
        g["paths"][0] = bg_path

    fg_path = dict(g["paths"][1])
    fg_path["hdr"] = bytearray(fg_path["hdr"])
    clean = label.strip()
    has_lower = any("a" <= c <= "z" for c in clean)
    pill_scale = 1.0
    pill_dx = 0.0
    if width >= 120 and height <= 34:
        # 136x32 Level-2 submenu (0x012C / 0x00BF col 2): match stock pill x=[3.8..39.4] & stock text x~65.5
        pill_scale = float(height) / 42.0
        pill_dx = 3.0
        pill_cut = 50.0
        rx0, rx1 = 65.5, float(width) - 2.0
        ry_bot, ry_top = (-26.8 if has_lower else -27.5), (-4.8 if has_lower else -4.5)
        gap = 1.8
        max_cw = 11.4 if has_lower else 12.2
    elif width >= 120:
        # 150x42 I.Q. parent-row preview (col 1): match stock 150x42 digit width (~15-16px)
        pill_cut, rx0, rx1, ry_bot, ry_top, gap, max_cw = (
            50.0,
            55.0,
            144.0,
            (-34.5 if has_lower else -37.0),
            -5.0,
            3.0,
            16.0,
        )
    elif width <= 74:
        pill_cut, rx0, rx1, ry_bot, ry_top, gap, max_cw = 35.5, 37.0, 70.8, (-27.0 if has_lower else -29.0), -7.0, 0.9, 11.0
    else:
        pill_cut, rx0, rx1, ry_bot, ry_top, gap, max_cw = 38.0, 39.0, 78.8, (-37.0 if has_lower else -40.0), -8.0, 1.1, 13.0

    # Keep the exact stock rounded [L]/[M]/[S] pill box + letter cutout on the left
    all_subs: list[tuple[list[int], list[float]]] = [
        (
            cmds,
            [
                v * pill_scale + (pill_dx if (i & 1) == 0 else 0.0)
                for i, v in enumerate(coords)
            ]
            if (pill_scale != 1.0 or pill_dx != 0.0)
            else coords,
        )
        for cmds, coords in split_subpaths(fg_path["cmds"], fg_path["coords"])
        if max(coords[0::2]) <= pill_cut
    ]
    if len(all_subs) < 2:
        raise ValueError(f"Expected >= 2 pill contours below x={pill_cut}, got {len(all_subs)}")

    avail_w = rx1 - rx0
    colon_ratio = 0.35 if (width >= 120 and height <= 34) else 0.45
    n_slots = sum(colon_ratio if ch == ":" else 1.0 for ch in clean)
    n_gaps = max(0, len(clean) - 1)
    unit_w = min(max_cw, (avail_w - gap * n_gaps) / max(1.0, n_slots))
    x_cur = rx0
    for ch in clean:
        cw = unit_w * (colon_ratio if ch == ":" else 1.0)
        polys = _ASPECT_GLYPH_POLYS.get(ch, _GLYPH_POLYS[ch])
        all_subs.extend(
            _map_letter_one_contour(
                polys,
                (x_cur, x_cur + cw, ry_bot, ry_top),
                outer_sign=1.0,
            )
        )
        x_cur += cw + gap

    fg_path["cmds"], fg_path["coords"] = join_subpaths(all_subs)
    g["paths"] = [g["paths"][0], fg_path]
    encoded = encode_gvff(g)
    if encode_gvff(parse_gvff(encoded)) != encoded:
        raise RuntimeError(f"GVFF {width}x{height} aspect roundtrip mismatch")
    return encoded
