"""Unit tests on invented values only (no project data)."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fha.normalize import iso6346_ok, norm_container, parse_amount, parse_date  # noqa: E402


def test_amounts():
    assert parse_amount("1.320,00") == 1320.0
    assert parse_amount("100,00-") == -100.0
    assert parse_amount("58298.71") == 58298.71
    assert parse_amount("720,00") == 720.0


def test_dates():
    assert parse_date("25.06.2026") == date(2026, 6, 25)
    assert parse_date("19.06.26") == date(2026, 6, 19)
    assert parse_date("03-Jul") == date(2026, 7, 3)
    assert parse_date("20261109") == date(2026, 11, 9)
    assert parse_date("16/08/2026") == date(2026, 8, 16)


def test_containers():
    assert norm_container("hrdu-3812037") == "HRDU3812037"
    assert norm_container("KMRU 143608 9") == "KMRU1436089"
    assert iso6346_ok("CSQU3054383")


def test_masking():
    from fha.privacy.gateway import Masker
    m = Masker()
    m.add_party("P9", "Kopi Hijau Enterprise")
    m.add_person("Ong Mei Ling")
    out = m.mask("Hi Ong,\nKOPI HIJAU ENTERPRISE IC 880101-14-5566 tel +60 12-345 0101 ong@x.test IM269001")
    for bad in ("Ong", "KOPI", "880101", "345 0101", "@"):
        assert bad not in out, out
    assert "IM269001" in out
