"""Pure-Python ISO/IEC 18004 QR Code Model 2 SVG generator (Versions 1–6, EC Level M).

Zero external dependencies — works 100% offline with 0 MB mobile data.
Supports Byte mode payloads up to 106 UTF-8 bytes (plenty for local LAN URLs).
"""

from __future__ import annotations

from typing import List, Tuple

# (version, total_codewords, ec_codewords_per_block, num_blocks_g1, data_cw_g1, num_blocks_g2, data_cw_g2)
_EC_M_TABLE = {
    1: (26, 10, 1, 16, 0, 0),
    2: (44, 16, 1, 28, 0, 0),
    3: (70, 26, 1, 44, 0, 0),
    4: (100, 18, 2, 32, 0, 0),
    5: (134, 24, 2, 43, 0, 0),
    6: (172, 16, 4, 27, 0, 0),
}

# Alignment pattern centers for Versions 1–6
_ALIGNMENT_CENTERS = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
}

# Precomputed GF(256) exp/log tables with primitive polynomial 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> List[int]:
    g = [1]
    for i in range(degree):
        ng = [0] * (len(g) + 1)
        alpha = _GF_EXP[i]
        for j, coef in enumerate(g):
            ng[j] ^= coef
            ng[j + 1] ^= _gf_mul(coef, alpha)
        g = ng
    return g


def _rs_encode(data: List[int], ec_len: int) -> List[int]:
    gen = _rs_generator_poly(ec_len)
    buf = data + [0] * ec_len
    for i in range(len(data)):
        factor = buf[i]
        if factor != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], factor)
    return buf[len(data):]


def _select_version(byte_len: int) -> int:
    # Byte mode header (4 bits) + char count (8 bits for v1-v9) + terminator (up to 4 bits)
    for ver in range(1, 7):
        _, _, g1_b, g1_d, g2_b, g2_d = _EC_M_TABLE[ver]
        data_cw = g1_b * g1_d + g2_b * g2_d
        if byte_len + 2 <= data_cw:
            return ver
    raise ValueError(f"Payload too long ({byte_len} bytes); max is 106 bytes for Versions 1-6 EC-M.")


def _encode_data_codewords(payload: bytes, ver: int) -> List[int]:
    _, _, g1_b, g1_d, g2_b, g2_d = _EC_M_TABLE[ver]
    data_cw_count = g1_b * g1_d + g2_b * g2_d

    bits: List[int] = []

    def append_bits(value: int, count: int) -> None:
        for i in range(count - 1, -1, -1):
            bits.append((value >> i) & 1)

    # Mode indicator: Byte (0100)
    append_bits(0b0100, 4)
    # Character count indicator (8 bits for versions 1–9)
    append_bits(len(payload), 8)
    for b in payload:
        append_bits(b, 8)

    # Terminator (up to 4 zero bits)
    max_bits = data_cw_count * 8
    term_len = min(4, max_bits - len(bits))
    bits.extend([0] * term_len)

    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    # Convert to codewords
    codewords = []
    for i in range(0, len(bits), 8):
        val = 0
        for j in range(8):
            val = (val << 1) | bits[i + j]
        codewords.append(val)

    # Pad codewords alternating 0xEC, 0x11
    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(codewords) < data_cw_count:
        codewords.append(pad_bytes[idx & 1])
        idx += 1

    return codewords


def _build_interleaved_codewords(data_cw: List[int], ver: int) -> List[int]:
    _, ec_len, g1_b, g1_d, g2_b, g2_d = _EC_M_TABLE[ver]
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    offset = 0
    for _ in range(g1_b):
        blk = data_cw[offset:offset + g1_d]
        offset += g1_d
        data_blocks.append(blk)
        ec_blocks.append(_rs_encode(blk, ec_len))
    for _ in range(g2_b):
        blk = data_cw[offset:offset + g2_d]
        offset += g2_d
        data_blocks.append(blk)
        ec_blocks.append(_rs_encode(blk, ec_len))

    result: List[int] = []
    max_data = max(len(b) for b in data_blocks)
    for i in range(max_data):
        for blk in data_blocks:
            if i < len(blk):
                result.append(blk[i])
    for i in range(ec_len):
        for blk in ec_blocks:
            result.append(blk[i])
    return result


def _place_finder(matrix: List[List[int]], reserved: List[List[bool]], r0: int, c0: int) -> None:
    size = len(matrix)
    for r in range(-1, 8):
        for c in range(-1, 8):
            rr, cc = r0 + r, c0 + c
            if 0 <= rr < size and 0 <= cc < size:
                if 0 <= r <= 6 and 0 <= c <= 6:
                    is_dark = (
                        r in (0, 6)
                        or c in (0, 6)
                        or (2 <= r <= 4 and 2 <= c <= 4)
                    )
                    matrix[rr][cc] = 1 if is_dark else 0
                else:
                    matrix[rr][cc] = 0
                reserved[rr][cc] = True


def _place_alignment(matrix: List[List[int]], reserved: List[List[bool]], cr: int, cc: int) -> None:
    for r in range(-2, 3):
        for c in range(-2, 3):
            is_dark = max(abs(r), abs(c)) in (0, 2)
            matrix[cr + r][cc + c] = 1 if is_dark else 0
            reserved[cr + r][cc + c] = True


def _init_matrix(ver: int) -> Tuple[List[List[int]], List[List[bool]]]:
    size = 17 + 4 * ver
    matrix = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    # Finder patterns + separators
    _place_finder(matrix, reserved, 0, 0)
    _place_finder(matrix, reserved, 0, size - 7)
    _place_finder(matrix, reserved, size - 7, 0)

    # Alignment patterns
    centers = _ALIGNMENT_CENTERS[ver]
    for cr in centers:
        for cc in centers:
            if (cr < 8 and cc < 8) or (cr < 8 and cc > size - 9) or (cr > size - 9 and cc < 8):
                continue
            _place_alignment(matrix, reserved, cr, cc)

    # Timing patterns
    for i in range(8, size - 8):
        dark = 1 if i % 2 == 0 else 0
        matrix[6][i] = dark
        matrix[i][6] = dark
        reserved[6][i] = True
        reserved[i][6] = True

    # Dark module
    matrix[4 * ver + 9][8] = 1
    reserved[4 * ver + 9][8] = True

    # Reserve format info areas
    for i in range(9):
        reserved[8][i] = True
        reserved[i][8] = True
    for i in range(size - 8, size):
        reserved[8][i] = True
    for i in range(size - 7, size):
        reserved[i][8] = True

    return matrix, reserved


def _place_data(matrix: List[List[int]], reserved: List[List[bool]], codewords: List[int]) -> None:
    size = len(matrix)
    bits = []
    for cw in codewords:
        for i in range(7, -1, -1):
            bits.append((cw >> i) & 1)

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        row_range = range(size - 1, -1, -1) if upward else range(size)
        for r in row_range:
            for c in (col, col - 1):
                if not reserved[r][c]:
                    if bit_idx < len(bits):
                        matrix[r][c] = bits[bit_idx]
                        bit_idx += 1
                    else:
                        matrix[r][c] = 0
        upward = not upward
        col -= 2


def _mask_bit(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    if mask_id == 7:
        return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0
    return False


def _format_bits(mask_id: int) -> int:
    # EC Level M = 00
    data = (0b00 << 3) | mask_id
    val = data << 10
    gen = 0b10100110111
    for i in range(14, 9, -1):
        if (val >> i) & 1:
            val ^= gen << (i - 10)
    return ((data << 10) | val) ^ 0b101010000010010


def _apply_format_info(matrix: List[List[int]], mask_id: int) -> None:
    size = len(matrix)
    fmt = _format_bits(mask_id)
    bits = [(fmt >> i) & 1 for i in range(14, -1, -1)]

    # Top-left copy (MSB bit 14 -> matrix[8][0], LSB bit 0 -> matrix[0][8])
    coords_a = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    for (r, c), b in zip(coords_a, bits):
        matrix[r][c] = b

    # Split bottom-left & top-right copy
    coords_b = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for (r, c), b in zip(coords_b, bits):
        matrix[r][c] = b


def _penalty(matrix: List[List[int]]) -> int:
    size = len(matrix)
    score = 0

    # Rule 1: 5+ consecutive same color in row/col
    for line in matrix + [[matrix[r][c] for r in range(size)] for c in range(size)]:
        run = 1
        for i in range(1, size):
            if line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2

    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = matrix[r][c]
            if v == matrix[r][c + 1] == matrix[r + 1][c] == matrix[r + 1][c + 1]:
                score += 3

    # Rule 3: finder-like patterns
    p1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]
    p2 = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1]
    for line in matrix + [[matrix[r][c] for r in range(size)] for c in range(size)]:
        for i in range(size - 10):
            seg = line[i:i + 11]
            if seg == p1 or seg == p2:
                score += 40

    # Rule 4: dark ratio
    dark = sum(sum(row) for row in matrix)
    pct = (dark * 100) / (size * size)
    prev5 = int(pct // 5) * 5
    next5 = prev5 + 5
    score += min(abs(prev5 - 50), abs(next5 - 50)) * 2
    return score


def encode_qr(text: str) -> List[List[int]]:
    """Return a 2D list of 0/1 modules representing `text` as a QR Code Model 2 (EC-M)."""
    payload = text.encode("utf-8")
    ver = _select_version(len(payload))
    data_cw = _encode_data_codewords(payload, ver)
    all_cw = _build_interleaved_codewords(data_cw, ver)

    base, reserved = _init_matrix(ver)
    _place_data(base, reserved, all_cw)

    size = len(base)
    best_matrix = None
    best_score = None
    for mask_id in range(8):
        cand = [row[:] for row in base]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c] and _mask_bit(mask_id, r, c):
                    cand[r][c] ^= 1
        _apply_format_info(cand, mask_id)
        sc = _penalty(cand)
        if best_score is None or sc < best_score:
            best_score = sc
            best_matrix = cand
    return best_matrix  # type: ignore[return-value]


def qr_to_svg(text: str, quiet: int = 4, fg: str = "#0f172a", bg: str = "#ffffff") -> str:
    """Render a crisp, scalable SVG QR code string."""
    matrix = encode_qr(text)
    size = len(matrix)
    vb = size + quiet * 2
    rects = []
    for r, row in enumerate(matrix):
        for c, val in enumerate(row):
            if val:
                rects.append(f"M{c + quiet},{r + quiet}h1v1h-1z")
    path_d = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vb} {vb}" '
        f'shape-rendering="crispEdges" role="img" aria-label="QR Code">'
        f'<rect width="{vb}" height="{vb}" fill="{bg}"/>'
        f'<path d="{path_d}" fill="{fg}"/>'
        f'</svg>'
    )
