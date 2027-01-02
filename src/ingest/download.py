"""Download NSE's daily bhavcopy zips (CM = stocks, FO = futures and options).

Files are saved unchanged in data/raw/cm/ and data/raw/fo/. Files already on
disk are skipped, so it is safe to stop (Ctrl+C) and run the same command again.
It stops by itself when NSE has no files for 3 weekdays in a row: that is probably not a holiday.

Run from the project root:
    python -m src.ingest.download --start 2024-07-01 --end 2024-07-31
    python -m src.ingest.download            (1 Dec 2021 to yesterday)
"""
import argparse
import csv
import io
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path

import requests

BASE_URL = "https://nsearchives.nseindia.com/content"
RAW_DIR = Path("data/raw")
SEGMENTS = ("CM", "FO")
FIRST_DATE = date(2021, 12, 1)
UDIFF_START = date(2024, 7, 8)      # first trading day of NSE's new file format

# strftime("%b") depends on the computer's language settings, so spell months out.
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
          "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")

# NSE may reject requests that don't look like they come from a browser.
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                         "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}

PAUSE_SECONDS = 1.0
MAX_RETRIES = 3
MAX_FAILURES_IN_A_ROW = 5
SETTLED_AFTER_DAYS = 7              # a file still absent a week later isn't just late
TOO_MANY_CLOSED = 3                 # weekdays in a row. From Dec 2021 to Dec 2026 NSE never closed for more than 2

WEEKEND = "weekend"
HOLIDAY = "both segments missing on a weekday (probably a holiday)"
GAP = "GAP: the other segment has a file for this date"
NOT_A_HOLIDAY = f"FAILED: no files for {TOO_MANY_CLOSED} weekdays in a row, probably not a holiday"
LOG_COLUMNS = ["trade_date", "segment", "reason", "checked_on"]


class DownloadFailed(Exception):
    """NSE refused the request or could not be reached. Not the same as 'no file'."""


# ---------- URLs and dates (no internet needed) ----------

def build_url(day: date, segment: str) -> str:
    """Return the bhavcopy URL for one day and segment, in the right format."""
    if segment not in SEGMENTS:
        raise ValueError(f"segment must be one of {SEGMENTS}, got {segment!r}")
    if day >= UDIFF_START:
        return (f"{BASE_URL}/{segment.lower()}/"
                f"BhavCopy_NSE_{segment}_0_0_0_{day:%Y%m%d}_F_0000.csv.zip")
    folder = {"CM": "EQUITIES", "FO": "DERIVATIVES"}[segment]
    month = MONTHS[day.month - 1]
    return (f"{BASE_URL}/historical/{folder}/{day.year}/{month}/"
            f"{segment.lower()}{day:%d}{month}{day.year}bhav.csv.zip")


def local_path(day: date, segment: str, raw_dir: Path = RAW_DIR) -> Path:
    """Where the file is saved: NSE's own file name, in a folder per segment."""
    return raw_dir / segment.lower() / build_url(day, segment).rsplit("/", 1)[1]


def date_range(start: date, end: date) -> list[date]:
    """Every calendar day from start to end, inclusive.

    Weekends are included on purpose: NSE sometimes trades on them
    (e.g. Budget day, Saturday 1 Feb 2025).
    """
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def missing_reason(day: date, other_segment_exists: bool) -> str:
    """Explain why a file might be absent."""
    if other_segment_exists:
        return GAP
    return WEEKEND if day.weekday() >= 5 else HOLIDAY


# ---------- the log of missing files ----------

def read_log(path: Path) -> dict:
    """Return {(trade_date, segment): row} from the CSV, or {} if there is none."""
    if not path.exists():
        return {}
    with path.open(newline="") as f:
        return {(row["trade_date"], row["segment"]): row for row in csv.DictReader(f)}


def write_log(path: Path, log: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_COLUMNS)
        writer.writeheader()
        writer.writerows(log[key] for key in sorted(log))


def is_settled(row: dict | None) -> bool:
    """True if we already know there was no trading, so asking again is a waste."""
    if row is None or row["reason"] not in (WEEKEND, HOLIDAY):
        return False
    age = date.fromisoformat(row["checked_on"]) - date.fromisoformat(row["trade_date"])
    return age.days >= SETTLED_AFTER_DAYS


# ---------- downloading ----------

def is_good_zip(content: bytes) -> bool:
    """True if the bytes are an undamaged zip holding at least one file."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            return bool(z.namelist()) and z.testzip() is None
    except zipfile.BadZipFile:
        return False


def fetch(session: requests.Session, url: str) -> bytes | None:
    """Return the zip's bytes, or None if NSE has no such file (404).

    Anything else is retried after 2, 4 and 8 seconds, then raises DownloadFailed.
    """
    problem = ""
    for attempt in range(MAX_RETRIES + 1):
        if attempt:
            time.sleep(2 ** attempt)
        try:
            response = session.get(url, timeout=30)
        except requests.RequestException as error:
            problem = type(error).__name__
            continue
        if response.status_code == 404:
            return None
        if response.status_code == 200 and is_good_zip(response.content):
            return response.content
        problem = (f"HTTP {response.status_code}" if response.status_code != 200
                   else "response was not a valid zip")
    raise DownloadFailed(problem)


def save(content: bytes, path: Path) -> None:
    """Write to a temporary name, then rename, so a half-written file never counts."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    temporary.write_bytes(content)
    temporary.replace(path)


def download_range(start: date, end: date, raw_dir: Path = RAW_DIR,
                   session: requests.Session | None = None,
                   pause: float = PAUSE_SECONDS, force: bool = False) -> dict:
    """Download every missing file from start to end. Returns the counts.

    force: believe that NSE was closed, however many weekdays in a row have no files.
    """
    if session is None:
        session = requests.Session()
        session.headers.update(HEADERS)
    log_path = raw_dir / "missing_dates.csv"
    log = read_log(log_path)
    counts = {"downloaded": 0, "already on disk": 0, "no file": 0, "failed": 0}
    failures_in_a_row = 0
    closed = []                     # weekdays in a row without files

    try:
        for day in date_range(start, end):
            absent = []
            settled = all(is_settled(log.get((day.isoformat(), segment))) for segment in SEGMENTS)
            for segment in SEGMENTS:
                key = (day.isoformat(), segment)
                path = local_path(day, segment, raw_dir)
                if path.exists():
                    counts["already on disk"] += 1
                    log.pop(key, None)
                    continue
                if is_settled(log.get(key)):
                    counts["no file"] += 1
                    absent.append(segment)
                    continue

                try:
                    content = fetch(session, build_url(day, segment))
                except DownloadFailed as error:
                    counts["failed"] += 1
                    failures_in_a_row += 1
                    log[key] = _log_row(day, segment, f"FAILED: {error}")
                    print(f"{day} {segment}  FAILED ({error})", flush=True)
                    if failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                        raise SystemExit(
                            f"Stopped: {failures_in_a_row} failures in a row. NSE may be "
                            "blocking us, or the internet is down. Wait a while, then "
                            "run the same command again.")
                else:
                    failures_in_a_row = 0
                    if content is None:
                        counts["no file"] += 1
                        absent.append(segment)
                    else:
                        save(content, path)
                        counts["downloaded"] += 1
                        log.pop(key, None)
                        print(f"{day} {segment}  saved {len(content) / 1024:,.0f} KB", flush=True)
                time.sleep(pause)

            # Only now do we know whether the other segment had a file.
            for segment in absent:
                key = (day.isoformat(), segment)
                other = "FO" if segment == "CM" else "CM"
                reason = missing_reason(day, local_path(day, other, raw_dir).exists())
                if not (is_settled(log.get(key)) and log[key]["reason"] == reason):
                    log[key] = _log_row(day, segment, reason)
                if reason == GAP:
                    print(f"{day} {segment}  {GAP}", flush=True)

            if any(local_path(day, segment, raw_dir).exists() for segment in SEGMENTS):
                closed = []
            elif len(absent) == len(SEGMENTS) and day.weekday() < 5:
                closed.append(day)
                if len(closed) >= TOO_MANY_CLOSED and not settled and not force:
                    # Not written down as holidays, or nobody would ask for these days again.
                    for key in [(d.isoformat(), segment) for d in closed for segment in SEGMENTS]:
                        log[key]["reason"] = NOT_A_HOLIDAY
                    raise SystemExit(
                        f"Stopped: NSE has no files for {len(closed)} weekdays in a row, {closed[0]} to {closed[-1]}. "
                        "That is probably not a holiday. The newest file may only be late: try again later. Or NSE changed "
                        "the web address of its files: then build_url in this program needs the new one. "
                        "If NSE really was closed, run the same command again with  --force .")
    finally:
        write_log(log_path, log)    # runs even after Ctrl+C
    return counts


def _log_row(day: date, segment: str, reason: str) -> dict:
    return {"trade_date": day.isoformat(), "segment": segment,
            "reason": reason, "checked_on": date.today().isoformat()}


def main() -> None:
    parser = argparse.ArgumentParser(description="Download NSE bhavcopy files.")
    parser.add_argument("--start", type=date.fromisoformat, default=FIRST_DATE,
                        help="first date, YYYY-MM-DD (default 2021-12-01)")
    parser.add_argument("--end", type=date.fromisoformat,
                        default=date.today() - timedelta(days=1),
                        help="last date, YYYY-MM-DD (default yesterday)")
    parser.add_argument("--force", action="store_true",
                        help=f"go on although NSE has no files for {TOO_MANY_CLOSED} weekdays in a row: it really was closed")
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("--start must not be after --end")

    began = time.perf_counter()
    try:
        counts = download_range(args.start, args.end, force=args.force)
    except KeyboardInterrupt:
        raise SystemExit("\nStopped by you. Run the same command again to continue.")
    minutes = (time.perf_counter() - began) / 60
    print(f"\nDone in {minutes:.1f} min: "
          + ", ".join(f"{n:,} {name}" for name, n in counts.items()))
    print(f"Missing files are listed in {RAW_DIR / 'missing_dates.csv'}")


if __name__ == "__main__":
    main()
