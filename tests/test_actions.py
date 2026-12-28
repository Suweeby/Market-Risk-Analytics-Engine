"""Tests for reading corporate actions. No internet and no real data needed.

Run from the project root:  python -m pytest tests/test_actions.py
"""
import zipfile
from datetime import date

import pytest

from src.ingest import actions
from src.ingest.actions import Action

HEADER = "SERIES,SYMBOL,SECURITY,RECORD_DT,BC_STRT_DT,BC_END_DT,EX_DT,ND_STRT_DT,ND_END_DT,PURPOSE"
PRICE_HEADER = "MKT,SERIES,SYMBOL,SECURITY,CLOSE_PRICE,CORP_IND,TRADES"
FRIDAY, MONDAY, TUESDAY = date(2024, 10, 25), date(2024, 10, 28), date(2024, 10, 29)


# ---------- wording ----------

@pytest.mark.parametrize("text, kind, factor", [
    ("BONUS 1:1", "bonus", 0.5),
    ("BONUS 1:5", "bonus", 5 / 6),                      # 1 extra for 5 held: 5 become 6
    ("BONUS- 1:2", "bonus", 2 / 3),
    ("ADD ISSUANCE 9:1", "bonus", 0.1),
    ("FVSPLT FRM RS 10 TO RS 2", "split", 0.2),
    ("FV SPLT FRM RS 10 TO RE 1", "split", 0.1),
    ("FVSPLT RS100 TO RS2PERSH", "split", 0.02),
    ("FVSPLTFRM RS 100 TO RE 1", "split", 0.01),
    ("FVSPLT FRMRS 10 TO RE 1", "split", 0.1),
    ("FV SPLT FRM RS 10 TO 5", "split", 0.5),
    ("FV SPLT FRM RS 177.27 TO", "split", None),        # NSE cut the text off
    ("DEMERGER", "demerger", None),
    ("RIGHTS 1:4 @ PRM RS 21/-", "rights", None),
    ("RGHTS 1:3 PRM RS 5", "rights", None),
])
def test_wording_becomes_a_factor(text, kind, factor):
    found_kind, found_factor = actions.parse_purpose(text)
    assert found_kind == kind
    assert found_factor == (None if factor is None else pytest.approx(factor))


@pytest.mark.parametrize("text", [
    "DIV - RS 8 PER SH", "ANNUAL GENERAL MEETING",
    "AGM/DIV-2.7/SPLDIV-1.5",                           # SPLDIV is a special dividend, not a split
    "SCH AGMT-BONUS NCRPS 4:1",                         # free preference shares, not ordinary shares
])
def test_other_wording_is_ignored(text):
    assert actions.parse_purpose(text) is None


# ---------- one report ----------

def write_report(folder, day, *lines, marks=()):
    """One daily report: the list of actions, and a price file where marks are (series, symbol, mark)."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"PR{day:%d%m%y}.zip"
    prices = [f'N,{series},{symbol},"A NAME, LTD",100.00,{mark},5' for series, symbol, mark in marks]
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(f"Pd{day:%d%m%y}.csv", "\n".join([PRICE_HEADER, *prices, " , , ,,,,"]))
        z.writestr(f"bc{day:%d%m%Y}.csv", "\n".join(lines))
    return path


def test_both_date_styles_are_read_and_other_series_skipped(tmp_path):
    path = write_report(tmp_path, MONDAY, HEADER,
                        "EQ,RELIANCE,Reliance,28/10/2024, , ,28/10/2024, , ,BONUS 1:1   ",
                        "BE,TCS,Tata,2025-11-14,,,2025-11-14,,,DIV - RS 2,50 PER SH",
                        "GS,GOVT,A bond,,,,28/10/2024,,,INTEREST PAYMENT",
                        "EQ,INFY,No ex-date yet,,,,,,,BONUS 1:1", "")
    assert actions.read_report(path) == [("RELIANCE", MONDAY, "BONUS 1:1"),
                                         ("TCS", date(2025, 11, 14), "DIV - RS 2,50 PER SH")]


def test_an_empty_file_is_not_an_error(tmp_path):
    assert actions.read_report(write_report(tmp_path, MONDAY, "")) == []


# ---------- which actions happened ----------

def test_only_actions_still_listed_just_before_the_day_are_kept():
    real, cancelled, future = [(name, day, "BONUS 1:1") for name, day in
                               (("REAL", MONDAY), ("CANCELLED", TUESDAY), ("FUTURE", date(2025, 1, 1)))]
    reports = {FRIDAY: [real, cancelled, future],       # REAL is last listed the day before, as in 2023
               MONDAY: [future], TUESDAY: [future]}
    assert actions.confirmed(reports) == [real]


def test_an_empty_report_does_not_cancel_anything():
    real = ("REAL", TUESDAY, "BONUS 1:1")
    assert actions.confirmed({FRIDAY: [real], MONDAY: [], TUESDAY: [("X", TUESDAY, "DEMERGER")]})[0] == real


# ---------- rights issues NSE's list misses ----------

def test_a_rights_issue_is_also_found_by_its_mark_on_the_day(tmp_path):
    line = "EQ,{0},A name,,,,29/10/2024,,,RIGHTS 6:47@PRM RS 1641"
    write_report(tmp_path / "pr", FRIDAY, HEADER, line.format("VANISHED"), line.format("LISTED"))
    write_report(tmp_path / "pr", MONDAY, HEADER, line.format("LISTED"), line.format("UNMARKED"))
    write_report(tmp_path / "pr", TUESDAY, HEADER, "EQ,DIVIDEND,A name,,,,29/10/2024,,,DIV - RS 5 PER SH", marks=[
        ("EQ", "VANISHED", "XR"), ("BE", "NEVERLISTED", "XR"), ("EQ", "LISTED", "XR"),
        ("EQ", "UNMARKED", ""), ("EQ", "DIVIDEND", "XD"), ("GS", "ABOND", "XR")])
    found = {a.symbol: a for a in actions.read_all(tmp_path)}
    assert set(found) == {"VANISHED", "NEVERLISTED", "LISTED", "UNMARKED"}
    assert {(a.ex_date, a.kind, a.factor) for a in found.values()} == {(TUESDAY, "rights", None)}
    assert found["LISTED"].source.startswith("RIGHTS 6:47")         # NSE's own words when it has them
    assert "XR" in found["VANISHED"].source


def test_a_bonus_mark_on_a_postponed_day_is_not_a_bonus(tmp_path):
    """NSE marked four postponed bonuses XB on the old day. Using that would adjust the price twice."""
    write_report(tmp_path / "pr", FRIDAY, HEADER, "EQ,LATE,A name,,,,29/10/2024,,,BONUS 1:1")
    write_report(tmp_path / "pr", MONDAY, HEADER, "EQ,LATE,A name,,,,15/11/2024,,,BONUS 1:1")
    write_report(tmp_path / "pr", TUESDAY, HEADER, "EQ,LATE,A name,,,,15/11/2024,,,BONUS 1:1",
                 marks=[("EQ", "LATE", "XB")])
    assert actions.read_all(tmp_path) == []


# ---------- fixes and demergers ----------

def test_fixes_add_replace_and_remove():
    listed = [("CUT", MONDAY, "FV SPLT FRM RS 177.27 TO"), ("LATE", MONDAY, "BONUS 1:1")]
    fixes = [Action("CUT", MONDAY, "split", 0.1, "Fix: x"), Action("LATE", MONDAY, "bonus", None, "Fix: x"),
             Action("MISSED", TUESDAY, "split", 0.2, "Fix: x")]
    assert {(a.symbol, a.factor) for a in actions.build_actions(listed, fixes)} == {("CUT", 0.1), ("MISSED", 0.2)}


def test_an_unreadable_ratio_stops_the_run():
    with pytest.raises(ValueError, match="No ratio could be read"):
        actions.build_actions([("CUT", MONDAY, "FV SPLT FRM RS 177.27 TO")], [])


def write_prices(folder, day, *rows):
    (folder / "cm").mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / "cm" / f"BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip", "w") as z:
        z.writestr("prices.csv", "TckrSymb,SctySrs,OpnPric,ClsPric\n" + "\n".join(rows))


def test_a_demerger_is_estimated_from_prices_even_in_another_series(tmp_path):
    write_prices(tmp_path, FRIDAY, "ABC,EQ,990,1000", "BOTH,EQ,100,100", "UP,EQ,100,100")
    write_prices(tmp_path, MONDAY, "ABC,BE,600,630", "BOTH,EQ,40,41", "UP,EQ,103,104")
    listed = [(name, MONDAY, "DEMERGER") for name in ("ABC", "BOTH", "UP", "SUSPENDED")]
    found = actions.build_actions([*listed, ("BOTH", MONDAY, "BONUS 1:1")], [], tmp_path)
    factors = {(a.symbol, a.kind): a.factor for a in found}
    assert factors[("ABC", "demerger")] == pytest.approx(0.6)       # 600 / 1000
    assert factors[("BOTH", "demerger")] == pytest.approx(0.8)      # 0.4, of which 0.5 is the bonus
    assert factors[("UP", "demerger")] == 1.0                       # never above 1
    assert factors[("SUSPENDED", "demerger")] is None


def test_the_real_fixes_file_is_valid():
    fixes = actions.read_fixes()
    assert len({fix[:3] for fix in fixes}) == len(fixes)
    assert all(fix.kind in ("split", "bonus") and len(fix.source) > 20 for fix in fixes)


def test_a_short_download_only_uses_the_fixes_of_its_own_days(tmp_path):
    """The README loads one month. Fixes for other years must not break it or slip into the table."""
    write_report(tmp_path / "pr", FRIDAY, HEADER, "EQ,RELIANCE,Reliance,,,,28/10/2024,,,BONUS 1:1")
    write_report(tmp_path / "pr", TUESDAY, HEADER, "EQ,TCS,Tata,,,,30/10/2024,,,DIV - RS 5 PER SH")
    assert [(a.symbol, a.ex_date) for a in actions.read_all(tmp_path)] == [("RELIANCE", MONDAY)]
