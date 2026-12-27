"""Download NSE's daily report zips, which list splits, bonuses and demergers.

Each zip (PR + date) holds a file named Bc..., where NSE lists upcoming corporate
actions. Some are listed only one day ahead, so we need the report of every
trading day. The trading days are the days with a stock file in data/raw/cm/,
so run src.ingest.download first.

Files are saved unchanged in data/raw/pr/. Files already on disk are skipped, so
it is safe to stop (Ctrl+C) and run the same command again.

Run from the project root:
    python -m src.ingest.download_actions --start 2024-10-01 --end 2024-10-31
    python -m src.ingest.download_actions            (every trading day we have)
"""
import argparse
import time
from datetime import date
from pathlib import Path

import requests

from src.ingest.download import (HEADERS, MAX_FAILURES_IN_A_ROW, PAUSE_SECONDS, RAW_DIR,
                                 DownloadFailed, fetch, save)
from src.ingest.parse import describe_file

REPORT_URL = "https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr"
PROGRESS_EVERY = 25     # print one line per 25 files


def report_name(day: date) -> str:
    """NSE's own file name, e.g. PR281024.zip for 28 Oct 2024."""
    return f"PR{day:%d%m%y}.zip"


def trading_days(raw_dir: Path = RAW_DIR) -> list[date]:
    """Every day we have a stock file for, oldest first."""
    return sorted(describe_file(path)[0] for path in (raw_dir / "cm").glob("*.zip"))


def download_reports(days: list[date], raw_dir: Path = RAW_DIR,
                     session: requests.Session | None = None,
                     pause: float = PAUSE_SECONDS) -> dict[str, list[date]]:
    """Download the report of each day not on disk yet. Returns the days by outcome."""
    if session is None:
        session = requests.Session()
        session.headers.update(HEADERS)
    outcome = {"downloaded": [], "already on disk": [], "no file": [], "failed": []}
    failures_in_a_row = 0

    for number, day in enumerate(days, start=1):
        path = raw_dir / "pr" / report_name(day)
        if path.exists():
            outcome["already on disk"].append(day)
            continue
        try:
            content = fetch(session, f"{REPORT_URL}/{path.name}")
        except DownloadFailed as error:
            outcome["failed"].append(day)
            failures_in_a_row += 1
            print(f"{day}  FAILED ({error})", flush=True)
            if failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                raise SystemExit(
                    f"Stopped: {failures_in_a_row} failures in a row. NSE may be blocking us, or "
                    "the internet is down. Wait a while, then run the same command again.")
        else:
            failures_in_a_row = 0
            if content is None:
                outcome["no file"].append(day)
                print(f"{day}  NSE has no report for this trading day", flush=True)
            else:
                save(content, path)
                outcome["downloaded"].append(day)
                if len(outcome["downloaded"]) % PROGRESS_EVERY == 0:
                    print(f"up to {day}: {number:,} of {len(days):,} days", flush=True)
        time.sleep(pause)
    return outcome


def main() -> None:
    parser = argparse.ArgumentParser(description="Download NSE's daily reports (corporate actions).")
    parser.add_argument("--start", type=date.fromisoformat, help="first date, YYYY-MM-DD")
    parser.add_argument("--end", type=date.fromisoformat, help="last date, YYYY-MM-DD")
    args = parser.parse_args()

    days = [day for day in trading_days()
            if (args.start is None or day >= args.start) and (args.end is None or day <= args.end)]
    if not days:
        raise SystemExit("No trading days in that range. Run  python -m src.ingest.download  first.")

    print(f"{len(days):,} trading days, {days[0]} to {days[-1]}", flush=True)
    began = time.perf_counter()
    try:
        outcome = download_reports(days)
    except KeyboardInterrupt:
        raise SystemExit("\nStopped by you. Run the same command again to continue.")
    print(f"\nDone in {(time.perf_counter() - began) / 60:.1f} min: "
          + ", ".join(f"{len(found):,} {name}" for name, found in outcome.items()))
    for name in ("no file", "failed"):
        if outcome[name]:
            print(f"  {name}: " + ", ".join(map(str, outcome[name])))


if __name__ == "__main__":
    main()
