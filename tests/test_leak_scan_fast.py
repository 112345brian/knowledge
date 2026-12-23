"""find_leaks must report exactly what the original pair-by-pair scan reported, in the same order.

`_reference` is the scan as it was before it was made fast (every cell against every marker, variants worked
out again each time); the fast one is checked against it on edge cases and on random text.
"""

import random
import unicodedata

import pytest

from knowledge.normaltier import leak_rules
from knowledge.normaltier.leak_rules import find_leaks


def _ref_variants(marker):
    return {unicodedata.normalize(form, marker).lower() for form in ("NFC", "NFD")}


def _reference(raw_bytes, cells, markers):
    markers = leak_rules.check_markers(markers)
    raw_lower = raw_bytes.lower()
    leaks = [(label, marker, "raw file bytes") for label, marker in markers.items()
             if any(v.encode("utf-8") in raw_lower for v in _ref_variants(marker))]
    for where, cell in cells:
        if isinstance(cell, bytes):
            cell = cell.decode("utf-8", "ignore")
        if not isinstance(cell, str):
            continue
        folded = unicodedata.normalize("NFC", cell).lower()
        leaks.extend((label, marker, where) for label, marker in markers.items()
                     if any(unicodedata.normalize("NFC", v) in folded for v in _ref_variants(marker)))
    return leaks


EDGE_CELLS = [
    ("t.a", "Secret Plan here"),
    ("t.b", None),
    ("t.c", 42),
    ("t.d", 3.5),
    ("t.e", ""),
    ("t.f", b"bytes with SECRET PLAN inside"),
    ("t.g", b"\xff\xfe broken utf8 secret plan"),
    ("t.h", "Caf\u0065\u0301 Noir"),          # NFD é
    ("t.i", "café noir again"),               # NFC é
    ("t.j", "secret\x00plan"),                # NUL inside a cell
    ("t.k", "ends with secret"),
    ("t.l", "plan begins the next"),          # a marker must not match across two cells
    ("t.m", "secret plan secret plan"),       # two hits in one cell: reported once
    ("t.a", "same where twice: Secret Plan"),
]


@pytest.mark.parametrize("markers", [
    {"m1": "secret plan", "m2": "café noir", "m3": "never present"},
    ["secret plan", "secret\x00plan", "with secret"],
    {"nul": "\x00", "x": "plan"},
    {"dup1": "secret plan", "dup2": "Secret Plan"},     # two labels, the same text
    {"ß": "STRASSE", "k": "\u212a"},                     # case folding is lower(), not casefold()
])
def test_matches_reference_on_edge_cases(markers):
    raw = "SECRET PLAN in raw, café".encode()
    assert find_leaks(raw, EDGE_CELLS, markers) == _reference(raw, EDGE_CELLS, markers)


def test_no_cells_and_no_hits():
    assert find_leaks(b"", [], {"a": "abcdef"}) == []
    assert find_leaks(b"", iter([]), ["abcdef"]) == []


def test_empty_marker_still_raises():
    with pytest.raises(ValueError):
        find_leaks(b"", [("t.a", "x")], {"a": "  "})


def test_cells_may_be_a_one_shot_iterator():
    cells = [("t.a", "the secret plan")]
    assert find_leaks(b"", iter(cells), ["secret plan"]) == [("secret plan", "secret plan", "t.a")]


def test_matches_reference_on_random_text():
    rng = random.Random(1234)
    alphabet = "abcdeé\u0301 ÉSß\x00K\u212a"
    def word(n):
        return "".join(rng.choice(alphabet) for _ in range(n))
    for _ in range(200):
        markers = {f"m{i}": word(rng.randint(1, 4)) for i in range(rng.randint(1, 6))}
        markers = {k: v for k, v in markers.items() if v.strip()} or {"m": "ab"}
        cells = []
        for i in range(rng.randint(0, 12)):
            kind = rng.random()
            value = word(rng.randint(0, 30))
            cells.append((f"t.c{i % 4}", value.encode("utf-8") if kind < 0.2 else (None if kind < 0.25 else value)))
        raw = word(rng.randint(0, 40)).encode("utf-8")
        assert find_leaks(raw, cells, markers) == _reference(raw, cells, markers), (markers, cells)
