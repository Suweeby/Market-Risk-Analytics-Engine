"""Read splits, bonuses and demergers from NSE's daily reports and turn each into a factor.

The factor is what older prices are multiplied by: 0.5 for a 1:1 bonus, 0.2 for a
split from Rs 10 to Rs 2. sql/07_adjusted_prices.sql uses the factors.

  split, bonus   the ratio NSE published. A consolidation is a split in reverse: ten
                 shares of Re 1 become one of Rs 10, so the factor is 10
  demerger       NSE publishes no ratio, so it is estimated: opening price on the
                 day (or the first day back) divided by the close before it. A factor
                 typed in action_fixes.csv is kept as it is
  rights         stored without a factor: those prices are not adjusted. NSE's list misses
                 some, so the XR (ex-rights) mark in its daily price file counts too

NSE's list has gaps and mistakes. action_fixes.csv (next to this file) corrects them;
a line there without a factor removes a listed action. Wording this file doesn't know is
printed, so a new kind of action can't slip through unseen. And it stops when a trading day
has no report, because some actions are listed on a single day only.

Run from the project root:
    python -m src.ingest.actions            (show what was found, changes nothing)
    python -m src.ingest.actions --load     (replace the table corporate_action)
    Add --force to go on without a report that NSE doesn't have.
"""
import argparse
import csv
import io
import re
import zipfile
from bisect import bisect_left
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import NamedTuple

from psycopg2.extras import execute_values

from src.db import get_engine
from src.ingest.download import RAW_DIR
from src.ingest.download_actions import trading_days
from src.ingest.parse import describe_file

FIXES_FILE = Path(__file__).with_name("action_fixes.csv")
STOCK_SERIES = {"EQ", "BE", "BZ"}       # BE and BZ: the same shares under trading restrictions

NUMBER = r"(\d+(?:\.\d+)?)"
SPLIT = re.compile(rf"F ?V ?SPLT ?(?:FRM)? ?RS ?{NUMBER} ?TO ?(?:R[SE])? ?{NUMBER}?")
CONSOLIDATION = re.compile(rf"CNSLDATN ?R[SE] ?{NUMBER} ?TO ?(?:R[SE])? ?{NUMBER}?")
BONUS = re.compile(r"(?:BONUS ?-?|ADD ISSUANCE) ?(\d+) ?: ?(\d+)")
RIGHTS = re.compile(r"R(?:IGH?TS?|GH?TS?|HTS) ?-? ?\d")
# Lines that never change the price basis. NCRPS: free preference shares. FIRST CL: a payment on partly paid shares.
HARMLESS = re.compile(r"(?!.*(?:SPLI?T|BONUS ?-? ?\d|CNS|CONS)).*(?:DIV|DV|INTEREST|AGM\b|ANNUAL GENERAL|EO?GM|EXTRA\W*ORD|MERGER"
                      r"|CAP(?:ITAL)? RED|BUY ?BACK|REDEMPTION|DELISTING|SUSPENSION|NCRPS|FIRST CL|CHANGE IN ATTRIBUTE)")
FORCE_HINT = "If NSE really has no report for that day, add  --force  to go on without it."
DAYS_AWAY = 60          # how many trading days a share may stay away after its demerger


class Action(NamedTuple):
    symbol: str
    ex_date: date
    kind: str                   # split, bonus, demerger or rights
    factor: float | None
    source: str                 # NSE's own words, or the reason from action_fixes.csv


# ---------- understanding one line ----------

def tidy(text: str) -> str:
    return " ".join(text.upper().split())


def parse_purpose(text: str) -> tuple[str, float | None] | None:
    """Turn NSE's wording into (kind, factor). None means it doesn't change the price basis."""
    text = tidy(text)
    if found := SPLIT.match(text) or CONSOLIDATION.match(text):
        old, new = found.groups()       # new is missing when NSE's text is cut off
        return "split", round(float(new) / float(old), 10) if new else None
    if found := BONUS.match(text):
        extra, held = map(int, found.groups())
        return "bonus", round(held / (held + extra), 10)
    if "DEMERGER" in text:
        return "demerger", None
    if RIGHTS.match(text):
        return "rights", None
    return None


def not_understood(listed: list[tuple[str, date, str]]) -> list[tuple[str, date, str]]:
    """The lines a person should look at: neither read by parse_purpose nor known to be harmless."""
    return sorted(line for line in listed if parse_purpose(line[2]) is None and not HARMLESS.match(tidy(line[2])))


def rows_of(path: Path, file: str, containing: str = "") -> list[list[str]]:
    """The rows of one file in a daily report: "bc" lists corporate actions, "pd" has the day's prices.

    containing: skip the lines without this text, except the header. Much faster on the price files.
    """
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if re.fullmatch(rf"{file}\d+\.csv", n, re.IGNORECASE))
        lines = io.StringIO(z.read(name).decode("latin-1"))
    return list(csv.reader(line for i, line in enumerate(lines) if i == 0 or containing in line))


def read_report(path: Path) -> list[tuple[str, date, str]]:
    """Return (symbol, ex-date, purpose) for every share listed in one daily report.

    For consolidations, demergers and mergers NSE often gives only the record date, so that one is
    used: the share stops trading before it. A split, bonus or rights issue without an ex-date has
    no final day yet, so it is skipped until NSE fills it in.
    """
    listed = []
    for row in rows_of(path, "bc")[1:]:
        if len(row) < 10:       # a blank line, or an empty file
            continue
        series, symbol, record_date, ex_date = (row[i].strip() for i in (0, 1, 3, 6))
        purpose = ",".join(row[9:]).strip()             # a few purposes contain a comma
        if not ex_date and not any(wording.match(tidy(purpose)) for wording in (SPLIT, BONUS, RIGHTS)):
            ex_date = record_date
        if series in STOCK_SERIES and ex_date:
            style = "%d/%m/%Y" if "/" in ex_date else "%Y-%m-%d"        # changed on 13 Oct 2025
            listed.append((symbol, datetime.strptime(ex_date, style).date(), purpose))
    return listed


def read_ex_rights(path: Path) -> set[str]:
    """Return the shares NSE marked XR (ex-rights) on the day of this report.

    Only the rights mark is used. NSE also left the bonus mark, XB, on the old dates of
    four postponed bonuses, so trusting that one would adjust their prices twice.
    """
    header, *rows = rows_of(path, "pd", containing="XR")
    series, symbol, mark = map([name.strip() for name in header].index, ("SERIES", "SYMBOL", "CORP_IND"))
    return {row[symbol].strip() for row in rows
            if len(row) > mark and row[mark].strip() == "XR" and row[series].strip() in STOCK_SERIES}


# ---------- which listed actions really happened ----------

def confirmed(reports: dict[date, list]) -> list[tuple[str, date, str]]:
    """Keep actions still listed in the last report before their ex-date.

    NSE drops an action from the list when it is postponed or cancelled. Actions
    whose ex-date is after our newest report haven't happened yet.
    """
    days = sorted(day for day, listed in reports.items() if listed)
    last_listed = {}
    for day in days:
        for action in reports[day]:
            last_listed[action] = day
    kept = []
    for action, last in last_listed.items():
        ex_date = action[1]
        earlier = bisect_left(days, ex_date)
        if ex_date <= max(reports) and (earlier == 0 or last >= days[earlier - 1]):
            kept.append(action)
    return kept


# ---------- demergers: estimating the factor from prices ----------

def stock_prices(path: Path) -> dict[str, tuple[float, float]]:
    """Return {symbol: (open, close)} from a raw stock file, including BE and BZ."""
    with zipfile.ZipFile(path) as z:
        rows = list(csv.reader(io.StringIO(z.read(z.namelist()[0]).decode("latin-1"))))
    header = [name.strip() for name in rows[0]]
    names = (("SYMBOL", "SERIES", "OPEN", "CLOSE") if "SYMBOL" in header
             else ("TckrSymb", "SctySrs", "OpnPric", "ClsPric"))
    symbol, series, open_, close = map(header.index, names)
    return {row[symbol].strip(): (float(row[open_]), float(row[close]))
            for row in rows[1:] if row[series].strip() in STOCK_SERIES}


def demerger_factor(symbol: str, ex_date: date, others: float, raw_dir: Path = RAW_DIR) -> float | None:
    """Opening price on the ex-date / close the day before. None if it didn't trade.

    Some shares stay away for a few weeks after a demerger. Then the first day back counts.
    others is the factor of a split or bonus on the same day, which is taken out.
    """
    files = sorted((describe_file(path)[0], path) for path in (raw_dir / "cm").glob("*.zip"))
    i = bisect_left(files, (ex_date,))
    before = stock_prices(files[i - 1][1]).get(symbol) if i else None
    if not before:
        return None
    days = (stock_prices(path).get(symbol) for _, path in files[i:i + DAYS_AWAY])     # read one by one, until it is found
    after = next((prices for prices in days if prices), None)
    if not after:
        return None
    return round(min(after[0] / before[1] / others, 1.0), 6)    # losing a business can't add value


# ---------- putting it together ----------

def read_fixes(path: Path = FIXES_FILE) -> list[Action]:
    with path.open(newline="", encoding="utf-8") as f:
        return [Action(row["symbol"], date.fromisoformat(row["ex_date"]), row["kind"],
                       float(row["factor"]) if row["factor"] else None, "Fix: " + row["reason"])
                for row in csv.DictReader(f)]


def build_actions(listed: list[tuple[str, date, str]], fixes: list[Action],
                  raw_dir: Path = RAW_DIR, ex_rights: list[tuple[str, date]] = ()) -> list[Action]:
    """Parse the confirmed lines, add the marked rights issues, apply the fixes and estimate the demergers."""
    found = {}
    for symbol, ex_date, purpose in sorted(listed):
        parsed = parse_purpose(purpose)
        if parsed is None:
            continue
        action = Action(symbol, ex_date, *parsed, purpose)
        same = found.setdefault(action[:3], action)
        if same.factor != action.factor:
            raise ValueError(f"Two different ratios for {action[:3]}: {same.source!r}, {purpose!r}")

    for symbol, day in ex_rights:       # setdefault: a listed one keeps NSE's own words
        found.setdefault((symbol, day, "rights"),
                         Action(symbol, day, "rights", None, "Not in NSE's list just before the day. Marked XR (ex-rights) in its price file"))

    for fix in fixes:
        if fix.factor is None:
            del found[fix[:3]]          # fails loudly if a fix no longer matches anything
        else:
            found[fix[:3]] = fix

    unreadable = [a for a in found.values() if a.kind in ("split", "bonus") and a.factor is None]
    if unreadable:
        raise ValueError(f"No ratio could be read. Add these to {FIXES_FILE.name}: {unreadable}")

    for key, action in found.items():
        if action.kind == "demerger" and action.factor is None:         # a factor from the fixes stays
            others = 1.0
            for kind in ("split", "bonus"):
                if same_day := found.get((action.symbol, action.ex_date, kind)):
                    others *= same_day.factor
            found[key] = action._replace(factor=demerger_factor(action.symbol, action.ex_date, others, raw_dir))
    return sorted(found.values())


def report_files(raw_dir: Path = RAW_DIR) -> dict[date, Path]:
    """The downloaded report of each trading day."""
    return {datetime.strptime(path.stem, "PR%d%m%y").date(): path for path in (raw_dir / "pr").glob("PR*.zip")}


def read_all(raw_dir: Path = RAW_DIR) -> list[Action]:
    """Every action in the downloaded reports, with the fixes applied."""
    paths = report_files(raw_dir)
    reports = {day: read_report(path) for day, path in paths.items()}
    if not reports:
        raise SystemExit("No reports found. Run  python -m src.ingest.download_actions  first.")
    # Only the fixes for days these reports cover, so a one-month download works too.
    fixes = [fix for fix in read_fixes() if min(reports) < fix.ex_date <= max(reports)]
    ex_rights = [(symbol, day) for day, path in paths.items() for symbol in read_ex_rights(path)]
    listed = confirmed(reports)
    for symbol, day, purpose in not_understood(listed):
        print(f"Wording not understood, please check: {symbol} {day} {purpose!r}")
    return build_actions(listed, fixes, raw_dir, ex_rights)


def replace_table(cursor, actions: list[Action]) -> int:
    """Empty the table and fill it again. The caller commits, so it is all or nothing."""
    cursor.execute("DELETE FROM corporate_action")
    execute_values(cursor, "INSERT INTO corporate_action (symbol, ex_date, kind, factor, source) VALUES %s", actions)
    cursor.execute("SELECT count(*) FROM corporate_action")
    return cursor.fetchone()[0]


def check_no_gaps(raw_dir: Path = RAW_DIR) -> None:
    """Stop if a trading day has no report. An action listed only there would be lost, and one cancelled there would be kept."""
    if missing := sorted(set(trading_days(raw_dir)) - report_files(raw_dir).keys()):
        examples = ", ".join(map(str, missing[:3])) + (", ..." if len(missing) > 3 else "")
        raise SystemExit(f"The report with splits and bonuses is missing for {len(missing):,} of the trading days: {examples}. "
                         f"Run  python -m src.ingest.download_actions  first. {FORCE_HINT}")


def check_up_to_date(cursor, newest_prices: date, raw_dir: Path = RAW_DIR, force: bool = False) -> None:
    """Stop if a split or bonus may be missing in the database. It would look like a crash in every past day's profit.

    force: accept days without a report. The table must still agree with the reports that are there.
    """
    newest_report = max(report_files(raw_dir), default=None)
    if not force and (newest_report is None or newest_report < newest_prices):
        raise SystemExit(f"The newest report with splits and bonuses is of {newest_report or 'no day'}, but the prices go up to {newest_prices}. "
                         f"Run  python -m src.ingest.download_actions  and then  python -m src.ingest.actions --load  first. {FORCE_HINT}")
    if not force:
        check_no_gaps(raw_dir)

    cursor.execute("SELECT symbol, ex_date, kind, factor::float FROM corporate_action")
    saved = {row[:3]: row[3] for row in cursor.fetchall()}
    listed = {action[:3]: action.factor and round(action.factor, 10) for action in read_all(raw_dir)}       # the table keeps 10 decimals
    if wrong := sorted(key for key in saved.keys() | listed.keys() if key not in saved or key not in listed or saved[key] != listed[key]):
        examples = ", ".join(f"{symbol} {ex_date} ({kind})" for symbol, ex_date, kind in wrong[:3])
        raise SystemExit(f"{len(wrong)} corporate actions in the database differ from NSE's reports, for example {examples}. "
                         "Run  python -m src.ingest.actions --load  first.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Read corporate actions from NSE's daily reports.")
    parser.add_argument("--load", action="store_true", help="replace the table corporate_action")
    parser.add_argument("--force", action="store_true", help="go on although the report of a trading day is missing")
    args = parser.parse_args()

    if not args.force:
        check_no_gaps()
    actions = read_all()
    print(f"{len(actions):,} corporate actions, {min(a.ex_date for a in actions)} to {max(a.ex_date for a in actions)}")
    for kind, count in Counter(a.kind for a in actions).most_common():
        missing = sum(a.kind == kind and a.factor is None for a in actions)
        print(f"  {kind:9} {count:4}" + (f"   ({missing} without a factor, not adjusted)" if missing else ""))
    print(f"  {sum(a.source.startswith('Fix: ') for a in actions)} of these come from {FIXES_FILE.name}")

    if not args.load:
        print("\nNothing was saved. Add --load to put them in the database.")
        return
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            saved = replace_table(cursor, actions)
        connection.commit()
        print(f"\nSaved {saved:,} rows in corporate_action.")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
