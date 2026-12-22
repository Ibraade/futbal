# Football Match Predictor

The project trains per-league football match models and creates daily fixture predictions. The interactive notebook remains the modeling reference; `predict_daily.py` is the command-line entry point intended for local runs and later GitHub Actions automation.

## Daily prediction script (Task 0)

Install packages from `requirements.txt`, then run `python predict_daily.py`. It writes `predictions/predictions_YYYY-MM-DD.xlsx` with a `Data` sheet. Use `--date YYYY-MM-DD` to select a UTC prediction date explicitly.

The script downloads historical football-data.co.uk league CSVs as needed and reuses the repository's `cache/` files. Extra-league CSVs are retrieved from football-data.co.uk and cached in `cache_extra/`. Highlightly historical data is optional and is read from `highlightly_data/` when present; the prediction script does not invoke Highlightly endpoints. The optional `fixtures_local.csv` backup is only used by interactive notebook code; the script fetches fixtures online.

### Timezone contract

Kickoff `Time` values written to the workbook are UTC. For timestamp sources, the pipeline converts only timestamps that include a reliable timezone offset. If the timestamp is timezone-naive or its source timezone is undocumented, the script leaves `Time` blank and prints a warning rather than guessing. The football-data.co.uk data dictionary defines its fixture `Time` as kickoff time but does not state a timezone, so those fixture times are deliberately blank. The UTC kickoff date is derived from a valid offset-aware timestamp; if no trustworthy timestamp exists, the source fixture date is retained with a warning and cannot be independently guaranteed to be the UTC date. Resolve this source limitation before treating those rows as exact UTC date/time pairs.

### API calls, limits, and runtime

- **football-data.co.uk:** the prediction run downloads historical league CSVs and the fixture CSV. The accessed data notes document file fields but do not publish a request quota. The notebook waits 0.5 seconds between historical league fetches.
- **API-Football:** optional fixture fallback, only when `API_FOOTBALL_KEY` is configured; normally one fixtures request for the requested date. The notebook describes the free plan as 100 requests/day, but verify the current account quota with the key owner before relying on it.
- **Highlightly:** no API endpoints are called by `predict_daily.py`; it can read pre-existing local CSV history. The separate Highlightly downloader has a code-level daily budget of 85 calls, but the vendor free-tier quota was not confirmed.

A clean-runner duration has not yet been measured because dependencies are not installed in the current environment. The notebook's historical loader may make up to roughly 110 season/league CSV fetches (five seasons by 22 leagues), plus 16 extra-league fetches; with its 0.5-second per-success pause, that implies a lower bound around one minute before network/model time. Treat **about 2–5 minutes as an estimate**, not a benchmark. GitHub Actions cache configuration belongs to Task 3; cache `cache/`, `cache_extra/`, and (if used) `highlightly_data/` there.

## Secrets

API keys are read only from `API_FOOTBALL_KEY` and `HIGHLIGHTLY_API_KEY`. For local use, put them in `.env` (one `KEY=value` per line); `.env` is excluded by `.gitignore`. In GitHub Actions, configure them as repository/environment secrets. Never print or commit values. Rotate and revoke any old keys that may have been committed; the opened folder has no `.git` directory, so Git history could not be inspected here.

## Database automation tasks

Database table creation or alteration is out of scope. The next planned work is Task 1 (predictions loader with a dry run before any real write), then Task 2 (football-data.co.uk results loader), then Task 3 (daily GitHub Actions workflow). Each task should be reviewed and tested before moving on. See `agent.md` for the working contract and progress log.

## Results loader (Task 2)

`load_results.py [SEASON]` downloads mapped football-data.co.uk CSV files and updates existing rows in `matches`. A season argument is a code such as `2627`; when omitted, it is derived from today's date (a season starts in July/August).

```powershell
python load_results.py --dry-run
python load_results.py 2627 --dry-run
python load_results.py 2627 --dry-run --insert-missing
python load_results.py 2627
```

The loader prints the real EPL headers and verifies each mapped league URL before opening a database transaction. League mappings are in `league_map.py`; CSV-to-database team aliases belong in `team_aliases.py`. It reports CSV names that do not resolve to database names and three `difflib` suggestions.

Matching is performed only on league, resolved home team, resolved away team, and `match_date` within +/- 1 day. It never creates a missing match unless `--insert-missing` is supplied. Missing source columns remain NULL and never erase existing values: database updates use `COALESCE(new_value, existing_value)`. The result status is set to `finished` only for matched or inserted rows.

Every run uses one transaction and is idempotent. `--dry-run` executes selects and rollbacks; it does not write. Start with a dry run, then review the per-league matched/updated/unmatched summary before any real write.

## Daily GitHub Actions workflow (Task 3)

`.github/workflows/daily.yml` runs at 06:00 UTC every day and also supports a manual dispatch.

The workflow:

1. Checks out the repository and installs Python 3.12 dependencies.
2. Uses the current UTC date and runs `python predict_daily.py --date YYYY-MM-DD`.
3. Writes `predictions/predictions_YYYY-MM-DD.xlsx`.
4. Uploads that workbook as an artifact with 90-day retention.
5. Runs `python load_predictions.py predictions/predictions_YYYY-MM-DD.xlsx`.
6. Runs `python load_results.py` even if an earlier prediction step fails.

The workflow does not commit files or trigger a website deployment.

### Add GitHub secrets

In the GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret**.

Add:

- `DATABASE_URL`: the Supabase Session pooler connection URI.
- `API_FOOTBALL_KEY`: only if the prediction workflow uses API-Football.
- `HIGHLIGHTLY_API_KEY`: only if a future script or notebook downloader needs it.

Never add secret values to YAML, code, logs, issue comments, or pull requests. Repository secrets are injected only as environment variables.

### Run manually

Open **Actions → Daily football predictions and results → Run workflow**. Confirm the default branch and select **Run workflow**.

To test database loading before the first real run, a loader must support `--dry-run`; run it locally or from an approved temporary workflow invocation. Do not enable production database writes until the reviewed loader output is correct.

### Read a run

Open **Actions**, select the workflow run, and expand each job step. The prediction, database-loader, and results-loader summaries are printed in their step logs. Open the **Artifacts** section for `predictions-YYYY-MM-DD`; artifacts are retained for 90 days and are the sole prediction-history backup.

A failed prediction-generation or loader step makes the workflow fail. The results step is configured with `if: always()` so it still runs after prediction failures. The workflow does not force success after a failed step.

**Current prerequisite:** `load_predictions.py` was not found in this project folder when Task 3 was created. The workflow references the required command, so it will turn red at that step until Task 1's loader is available. This workflow change does not implement or bypass Task 1.
