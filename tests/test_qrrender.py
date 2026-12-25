# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The QR code rows and their terminal rendering (collins.qrrender)."""

import pytest

from collins import qrrender

# 33 bytes in byte mode: more than version 2 holds at level M (26), within
# version 3 (42), so the symbol is 29 modules and 37 with the quiet zone.
URL = "https://192.168.1.20:8443/pair#ab"
SIZE = 37
FINDER = ["1111111", "1000001", "1011101", "1011101", "1011101", "1000001", "1111111"]


def block(rows, x, y, width, height):
    return [row[x : x + width] for row in rows[y : y + height]]


def test_matrix_size_and_alphabet():
    rows = qrrender.matrix(URL)
    assert len(rows) == SIZE
    assert {len(row) for row in rows} == {SIZE}
    assert set("".join(rows)) == {"0", "1"}


def test_matrix_has_a_four_module_quiet_zone():
    rows = qrrender.matrix(URL)
    light = "0" * SIZE
    assert rows[:4] == [light] * 4
    assert rows[-4:] == [light] * 4
    assert all(row.startswith("0000") and row.endswith("0000") for row in rows)


def test_matrix_finder_patterns_in_three_corners():
    rows = qrrender.matrix(URL)
    far = SIZE - 4 - 7
    for x, y in ((4, 4), (far, 4), (4, far)):
        assert block(rows, x, y, 7, 7) == FINDER
    assert block(rows, far, far, 7, 7) != FINDER


def test_matrix_stays_at_level_m():
    # "A" would be raised to level H at no cost in size; the format bits (the
    # two beside the top-left finder) say level M, whose two bits are 00 and
    # read 10 through the format mask.
    rows = qrrender.matrix("A")
    assert rows[4 + 8][4:6] == "10"


def test_matrix_refuses_a_text_too_long():
    with pytest.raises(ValueError):
        qrrender.matrix("x" * 3000)


def test_half_blocks_characters():
    assert qrrender.half_blocks(["0101", "0011"]) == " ▀▄█"


def test_half_blocks_odd_last_row_pairs_with_light():
    assert qrrender.half_blocks(["11", "11", "10"]) == "██\n▀ "


def test_half_blocks_line_count_and_width():
    lines = qrrender.half_blocks(qrrender.matrix(URL)).split("\n")
    assert len(lines) == (SIZE + 1) // 2
    assert {len(line) for line in lines} == {SIZE}


def test_half_blocks_round_trip_of_rows():
    rows = qrrender.matrix(URL)
    modules = {" ": "00", "▀": "10", "▄": "01", "█": "11"}
    back = []
    for line in qrrender.half_blocks(rows).split("\n"):
        back.append("".join(modules[c][0] for c in line))
        back.append("".join(modules[c][1] for c in line))
    assert back == rows + ["0" * SIZE]
