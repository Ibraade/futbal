"""Load football-data.co.uk results into the existing matches table.

Downloads are free and no database table/column is created or altered.
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta
from difflib import get_close_matches
from pathlib import Path
from typing import Iterable

from league_map import LEAGUE_MAP
from team_aliases import TEAM_ALIASES

try:
    import psycopg
except ImportError:
    psycopg = None


BASE_URL = "https://www.football-data.co.uk/mmz4281/{season}/{code}.csv"
PROJECT_DIR = Path(__file__).resolve().parent

COLUMN_MAP = {
    "FTHG": "home_goals",
    "FTAG": "away_goals",
    "HTHG": "ht_home_goals",
    "HTAG": "ht_away_goals",
    "HS": "home_shots",
    "AS": "away_shots",
    "HST": "home_sot",
    "AST": "away_sot",
    "HF": "home_fouls",
    "AF": "away_fouls",
    "HC": "home_corners",
    "AC": "away_corners",
    "HY": "home_yellows",
    "AY": "away_yellows",
    "HR": "home_reds",
    "AR": "away_reds",
    "Referee": "referee",
    "B365H": "odds_home",
    "B365D": "odds_draw",
    "B365A": "odds_away",
    "B365>2.5": "odds_over_2_5",
    "B365<2.5": "odds_under_2_5",
}

NUMERIC_COLUMNS = {
    "home_goals", "away_goals", "ht_home_goals", "ht_away_goals",
    "home_shots", "away_shots", "home_sot", "away_sot", "home_fouls",
    "away_fouls", "home_corners", "away_corners", "home_yellows",
    "away_yellows", "home_reds", "away_reds", "odds_home", "odds_draw",
    "odds_away", "odds_over_2_5", "odds_under_2_5",
}


def load_local_env() -> None:
    """Load a local .env without printing or storing credentials in source/logs."""
    env_path = PROJECT_DIR / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("\"'")
        if key and value:
            os.environ.setdefault(key, value)


def derive_season(today: date | None = None) -> str:
    """Derive the football season code; seasons start in July/August."""
    today = today or date.today()
    start_year = today.year if today.month >= 7 else today.year - 1
    return f"{start_year % 100:02d}{(start_year + 1) % 100:02d}"


def validate_season(value: str) -> str:
    if not value.isdigit() or len(value) != 4:
        raise argparse.ArgumentTypeError("SEASON must be a four-digit code such as 2627")
    return value


def clean_header(value: str) -> str:
    return value.lstrip("\ufeff").strip()


def download_league(season: str, league: str, code: str) -> tuple[str, list[str]]:
    url = BASE_URL.format(season=season, code=code)
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        text = response.read().decode("utf-8-sig")

    sample = io.StringIO(text)
    reader = csv.reader(sample)
    header = [clean_header(item) for item in next(reader)]
    return text, header


def parse_match_date(value: str) -> date | None:
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            pass
    return None


def parse_numeric(value: str) -> float | int | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        number = float(value)
        return int(number) if number.is_integer() else number
    except (TypeError, ValueError):
        return None


def parse_row(row: dict[str, str]) -> dict:
    result: dict = {}
    for csv_column, db_column in COLUMN_MAP.items():
        raw = row.get(csv_column)
        if db_column in NUMERIC_COLUMNS:
            result[db_column] = parse_numeric(raw)
        else:
            referee = (raw or "").strip()
            result[db_column] = referee or None
    return result


def read_csv_rows(text: str) -> tuple[list[str], list[dict[str, str]]]:
    reader = csv.DictReader(io.StringIO(text))
    headers = [clean_header(item) for item in (reader.fieldnames or [])]
    reader.fieldnames = headers
    rows = [row for row in reader]
    return headers, rows


def fetch_season(season: str) -> tuple[dict[str, tuple[str, list[str]]], list[str]]:
    """Download EPL first for header verification, then all mapped leagues.

    Every league is fetched before database access. A missing or failed URL is warned
    and excluded, while the remaining leagues continue.
    """
    fetched: dict[str, tuple[str, list[str]]] = {}
    failures: list[str] = []

    league_items = list(LEAGUE_MAP.items())
    epl = next(((league, code) for league, code in league_items if league == "EPL"), None)
    if epl:
        league, code = epl
        try:
            text, headers = download_league(season, league, code)
            fetched[league] = (text, headers)
            print(f"Real EPL headers: {headers}")
        except Exception as exc:
            failures.append(f"EPL ({BASE_URL.format(season=season, code=code)}): {exc}")

    for league, code in league_items:
        if league in fetched:
            continue
        try:
            text, headers = download_league(season, league, code)
            fetched[league] = (text, headers)
        except Exception as exc:
            url = BASE_URL.format(season=season, code=code)
            failures.append(f"{league} ({url}): {exc}")
            print(f"WARNING: download failed for {league}; {url}: {exc}", file=sys.stderr)

    return fetched, failures


def distinct_match_team_names(cursor, league: str) -> set[str]:
    cursor.execute(
        "SELECT DISTINCT home_team FROM matches WHERE league = %s UNION "
        "SELECT DISTINCT away_team FROM matches WHERE league = %s",
        (league, league),
    )
    return {row[0].strip() for row in cursor if row[0]}


def report_team_aliases(cursor, league: str, csv_names: Iterable[str]) -> None:
    db_names = distinct_match_team_names(cursor, league)
    aliases = TEAM_ALIASES.get(league, {})
    unmatched: list[str] = []

    for csv_name in sorted(set(csv_names)):
        resolved = aliases.get(csv_name, csv_name)
        if resolved not in db_names:
            unmatched.append(csv_name)

    for csv_name in unmatched:
        resolved = aliases.get(csv_name, csv_name)
        suggestions = get_close_matches(resolved, sorted(db_names), n=3, cutoff=0.35)
        suggestion_text = ", ".join(suggestions) if suggestions else "(none)"
        print(f"WARNING: unmatched team name {league}: {csv_name!r} -> closest {suggestion_text}")


def choose_existing_match(cursor, league: str, home: str, away: str, match_date: date):
    cursor.execute(
        """
        SELECT id, match_date, status, ht_home_goals, ht_away_goals,
               home_goals, away_goals, home_shots, away_shots,
               home_sot, away_sot, home_corners, away_corners,
               home_fouls, away_fouls, home_yellows, away_yellows,
               home_reds, away_reds, odds_home, odds_draw, odds_away,
               odds_over_2_5, odds_under_2_5, referee
        FROM matches
        WHERE league = %s AND home_team = %s AND away_team = %s
          AND match_date BETWEEN %s AND %s
        """,
        (league, home, away, match_date - timedelta(days=1), match_date + timedelta(days=1)),
    )
    candidates = cursor.fetchall()
    if not candidates:
        return None

    exact = [row for row in candidates if row[1] == match_date]
    if len(exact) == 1:
        return exact[0]
    if len(candidates) == 1:
        return candidates[0]
    return "AMBIGUOUS"


def row_changed(existing: tuple, incoming: dict) -> bool:
    names = (
        "status", "ht_home_goals", "ht_away_goals", "home_goals", "away_goals",
        "home_shots", "away_shots", "home_sot", "away_sot", "home_corners",
        "away_corners", "home_fouls", "away_fouls", "home_yellows",
        "away_yellows", "home_reds", "away_reds", "odds_home", "odds_draw",
        "odds_away", "odds_over_2_5", "odds_under_2_5", "referee",
    )
    existing_values = dict(zip(names, existing[2:]))
    for db_column, value in incoming.items():
        if value is not None and existing_values.get(db_column) != value:
            return True
    return existing_values["status"] != "finished"


def update_existing(cursor, match_id: int, incoming: dict) -> None:
    assignments = ["status = 'finished'", "updated_at = NOW()"]
    params: list = []
    for db_column in COLUMN_MAP.values():
        if db_column in incoming:
            assignments.append(f"{db_column} = COALESCE(%s, {db_column})")
            params.append(incoming[db_column])
    params.append(match_id)
    cursor.execute(
        f"UPDATE matches SET {', '.join(assignments)} WHERE id = %s",
        params,
    )


def insert_missing(cursor, league: str, home: str, away: str, match_date: date, incoming: dict) -> None:
    columns = ["match_date", "league", "home_team", "away_team", "status"]
    values: list = [match_date, league, home, away, "finished"]
    placeholders = ["%s"] * 5

    for db_column in COLUMN_MAP.values():
        if db_column in incoming:
            columns.append(db_column)
            values.append(incoming[db_column])
            placeholders.append("%s")

    updates = [f"{db_column} = COALESCE(EXCLUDED.{db_column}, matches.{db_column})"
               for db_column in COLUMN_MAP.values() if db_column in incoming]
    updates.append("status = 'finished'")
    updates.append("updated_at = NOW()")

    cursor.execute(
        f"""
        INSERT INTO matches ({', '.join(columns)})
        VALUES ({', '.join(placeholders)})
        ON CONFLICT (match_date, league, home_team, away_team)
        DO UPDATE SET {', '.join(updates)}
        """,
        values,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Load football-data.co.uk season results into matches")
    parser.add_argument("season", nargs="?", help="Season code such as 2627 (default: derived from today)")
    parser.add_argument("--dry-run", action="store_true", help="Read and report only; never write")
    parser.add_argument("--insert-missing", action="store_true", help="Create matches that have no existing match; default is update-only")
    args = parser.parse_args()

    season = validate_season(args.season) if args.season else derive_season()
    load_local_env()

    if psycopg is None:
        print("ERROR: psycopg is not installed. Install requirements.txt and try again.", file=sys.stderr)
        return 1

    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        print("ERROR: DATABASE_URL is not set.", file=sys.stderr)
        return 1

    print(f"Season: {season}")
    fetched, failures = fetch_season(season)

    if not fetched:
        print("ERROR: no league files downloaded; nothing was written.", file=sys.stderr)
        return 1

    for league, (_, headers) in fetched.items():
        if league == "EPL":
            continue
        print(f"Headers for {league}: {headers}")

    summary: dict[str, dict[str, int]] = {}
    try:
        with psycopg.connect(database_url) as connection:
            with connection.cursor() as cursor:
                for league, (text, headers) in fetched.items():
                    required = {"Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG"}
                    missing_required = sorted(required.difference(headers))
                    if missing_required:
                        print(f"WARNING: {league} is missing required headers {missing_required}; skipped")
                        summary[league] = {"matched": 0, "updated": 0, "unmatched": 0}
                        continue

                    _, csv_rows = read_csv_rows(text)
                    csv_team_names = [row.get("HomeTeam", "") for row in csv_rows]
                    csv_team_names += [row.get("AwayTeam", "") for row in csv_rows]
                    csv_team_names = [name.strip() for name in csv_team_names if name and name.strip()]
                    report_team_aliases(cursor, league, csv_team_names)

                    stats = {"matched": 0, "updated": 0, "unmatched": 0}
                    aliases = TEAM_ALIASES.get(league, {})

                    for row in csv_rows:
                        match_date = parse_match_date(row.get("Date", ""))
                        csv_home = (row.get("HomeTeam") or "").strip()
                        csv_away = (row.get("AwayTeam") or "").strip()
                        if not match_date or not csv_home or not csv_away:
                            stats["unmatched"] += 1
                            print(f"WARNING: {league} has an invalid or incomplete CSV row: {row}")
                            continue

                        home = aliases.get(csv_home, csv_home)
                        away = aliases.get(csv_away, csv_away)
                        incoming = parse_row(row)

                        existing = choose_existing_match(cursor, league, home, away, match_date)
                        if existing == "AMBIGUOUS":
                            stats["unmatched"] += 1
                            print(f"WARNING: ambiguous match for {league} {home} vs {away} within +/- 1 day of {match_date}")
                            continue

                        if existing:
                            stats["matched"] += 1
                            if row_changed(existing, incoming):
                                stats["updated"] += 1
                                if not args.dry_run:
                                    update_existing(cursor, int(existing[0]), incoming)
                        elif args.insert_missing:
                            stats["matched"] += 1
                            if not args.dry_run:
                                insert_missing(cursor, league, home, away, match_date, incoming)
                            else:
                                stats["updated"] += 1
                        else:
                            stats["unmatched"] += 1

                    summary[league] = stats

            if args.dry_run:
                connection.rollback()
                print("DRY-RUN: no database changes were written.")
            else:
                connection.commit()
                print("Database transaction committed.")
    except Exception as exc:
        print(f"ERROR: results load failed: {exc}", file=sys.stderr)
        return 1

    print("\nPer-league summary:")
    for league in LEAGUE_MAP:
        if league not in summary:
            continue
        stats = summary[league]
        print(f"{league}: matched={stats['matched']} updated={stats['updated']} unmatched={stats['unmatched']}")

    if failures:
        print("\nSkipped downloads:")
        for failure in failures:
            print(f"- {failure}")

    if args.dry_run:
        print("Dry-run complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
