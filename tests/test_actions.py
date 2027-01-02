"""Tests for reading corporate actions. No internet and no real data needed.

Run from the project root:  python -m pytest tests/test_actions.py
"""
import csv
import re
import zipfile
from datetime import date
from pathlib import Path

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
    ("CNSLDATN RE 1 TO RS 10", "split", 10),            # a consolidation: ten shares become one
    ("CNSLDATNRE1 TO RS10", "split", 10),
    ("CNSLDATNRS10 TO RS1000", "split", 100),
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


def test_the_record_date_is_used_when_a_consolidation_or_demerger_has_no_ex_date(tmp_path):
    path = write_report(tmp_path, MONDAY, HEADER,
                        "BE,KAUSHALYA,A name,29/10/2024,,,,,,CNSLDATNRS10 TO RS1000",
                        "EQ,HINDWAREAP,A name,2024-10-29,,,,,,MERGER/DEMERGER",
                        "EQ,POWERMECH,Date not final,29/10/2024,,,,,,BONUS 1:1",
                        "EQ,VERTOZ,Both dates,30/10/2024,,,29/10/2024,,,CNSLDATNRE1 TO RS10")
    assert actions.read_report(path) == [("KAUSHALYA", TUESDAY, "CNSLDATNRS10 TO RS1000"),
                                         ("HINDWAREAP", TUESDAY, "MERGER/DEMERGER"),
                                         ("VERTOZ", TUESDAY, "CNSLDATNRE1 TO RS10")]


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


def test_wording_nobody_has_seen_is_reported(tmp_path, capsys):
    line = "EQ,{0},A name,29/10/2024,,,{1},,,{2}"
    write_report(tmp_path / "pr", MONDAY, HEADER,
                 line.format("NEWWORD", "", "SHARES COMBINED 10:1"),        # no ex-date either
                 line.format("MIXED", "29/10/2024", "CONSO/CAP RED"),
                 line.format("HIDDEN", "29/10/2024", "DIV RS 5/FVSPLT RS10 TO RS2"),
                 line.format("KNOWN", "29/10/2024", "BONUS 1:1"), line.format("DULL", "29/10/2024", "AGM/DIV-2.7/SPLDIV-1.5"),
                 line.format("MEETING", "29/10/2024", "EXTRA- ORDINARY GENERAL M"),
                 line.format("FREEPREF", "29/10/2024", "SCH AGMT-BONUS NCRPS 4:1"), line.format("GONE", "", "CAPITAL REDUCTION"))
    write_report(tmp_path / "pr", TUESDAY, HEADER, line.format("X", "29/10/2024", "BUY BACK"))
    assert [a.symbol for a in actions.read_all(tmp_path)] == ["KNOWN"]
    reported = [text.split(": ")[1].split()[0] for text in capsys.readouterr().out.splitlines()]
    assert reported == ["HIDDEN", "MIXED", "NEWWORD"]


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


def test_a_demerged_share_that_stays_away_uses_its_first_day_back(tmp_path):
    write_prices(tmp_path, FRIDAY, "BACK,EQ,190,200", "GONE,EQ,100,100")
    write_prices(tmp_path, MONDAY, "OTHER,EQ,1,1")
    write_prices(tmp_path, TUESDAY, "BACK,BE,150,155")
    write_prices(tmp_path, date(2024, 10, 30), "BACK,BE,90,95")
    found = actions.build_actions([("BACK", MONDAY, "DEMERGER"), ("GONE", MONDAY, "DEMERGER")], [], tmp_path)
    assert {a.symbol: a.factor for a in found} == {"BACK": 0.75, "GONE": None}      # 150 / 200, not 90 / 200
    assert found[0].ex_date == MONDAY


def test_a_demerger_factor_typed_in_the_fixes_is_not_estimated_again(tmp_path):
    write_prices(tmp_path, FRIDAY, "LISTED,EQ,990,1000", "MISSED,EQ,100,100", "PLAIN,EQ,100,100")
    write_prices(tmp_path, MONDAY, "LISTED,EQ,600,630", "MISSED,EQ,50,50", "PLAIN,EQ,70,70")
    fixes = [Action(name, MONDAY, "demerger", 0.8262, "Fix: x") for name in ("LISTED", "MISSED")]       # MISSED is not in NSE's list
    found = actions.build_actions([("LISTED", MONDAY, "DEMERGER"), ("PLAIN", MONDAY, "DEMERGER")], fixes, tmp_path)
    assert {(a.symbol, a.factor, a.source) for a in found} == {
        ("LISTED", 0.8262, "Fix: x"), ("MISSED", 0.8262, "Fix: x"), ("PLAIN", 0.7, "DEMERGER")}


def test_the_real_fixes_file_is_valid():
    fixes = actions.read_fixes()
    assert len({fix[:3] for fix in fixes}) == len(fixes)
    assert all(fix.kind in ("split", "bonus") and len(fix.source) > 20 for fix in fixes)
    with actions.FIXES_FILE.open(newline="", encoding="utf-8") as f:        # a comma without quotes cuts a reason off
        assert {len(row) for row in csv.reader(f)} == {5}


def test_a_short_download_only_uses_the_fixes_of_its_own_days(tmp_path):
    """The README loads one month. Fixes for other years must not break it or slip into the table."""
    write_report(tmp_path / "pr", FRIDAY, HEADER, "EQ,RELIANCE,Reliance,,,,28/10/2024,,,BONUS 1:1")
    write_report(tmp_path / "pr", TUESDAY, HEADER, "EQ,TCS,Tata,,,,30/10/2024,,,DIV - RS 5 PER SH")
    assert [(a.symbol, a.ex_date) for a in actions.read_all(tmp_path)] == [("RELIANCE", MONDAY)]


# ---------- a day without a report ----------

class WentOn(Exception):
    """The load got as far as the database."""


def test_a_trading_day_without_a_report_stops_the_load(tmp_path, monkeypatch):
    """LATE is listed one day ahead only. Without that day's report nobody would notice its bonus."""
    def database():
        raise WentOn

    def run(*options):
        monkeypatch.setattr("sys.argv", ["actions", *options])
        actions.main()

    monkeypatch.setattr(actions, "get_engine", database)
    monkeypatch.chdir(tmp_path)                                         # data/raw is looked up from here
    raw, line = tmp_path / "data" / "raw", "EQ,{0},A name,,,,{1},,,BONUS 1:1"
    for day in (FRIDAY, MONDAY, TUESDAY):
        write_prices(raw, day, "ABC,EQ,100,100")
    write_report(raw / "pr", FRIDAY, HEADER, line.format("EARLY", "28/10/2024"))
    write_report(raw / "pr", TUESDAY, HEADER)
    for options in ([], ["--load"]):
        with pytest.raises(SystemExit, match="2024-10-28.*download_actions.*--force"):
            run(*options)
    with pytest.raises(WentOn):
        run("--load", "--force")                                        # NSE really has none: a person decides

    write_report(raw / "pr", MONDAY, HEADER, line.format("LATE", "29/10/2024"))
    with pytest.raises(WentOn):
        run("--load")
    assert [a.symbol for a in actions.read_all()] == ["EARLY", "LATE"]


@pytest.mark.skipif(not Path("README.md").exists(), reason="the README is not in the Docker image")
def test_the_readme_refreshes_splits_and_bonuses_before_the_portfolio():
    after_new_prices = Path("README.md").read_text(encoding="utf-8").split("After every trading day")[1].split("```")[1]
    steps = re.findall(r"^(?:python -m \S+(?: --load)?|psql .*?-f \S+)", after_new_prices, flags=re.MULTILINE)
    assert [step.split()[-1] if step.startswith("psql") else step.removeprefix("python -m src.") for step in steps] == [
        "ingest.download", "ingest.load", "ingest.download_actions", "ingest.actions --load",
        "sql/03_validation.sql", "sql/10_analytics_checks.sql",
        "risk.portfolio --load", "risk.daily_var --load", "backtest.report --load", "stress.save --load",
        "sql/15_risk_checks.sql", "sql/17_backtest_checks.sql", "sql/19_stress_checks.sql"]
