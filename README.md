# ShakeWatch

## Map

```
pip install -r requirements.txt
flask --app web run
```

Reads `MOTHERDUCK_TOKEN` from `.env`. `SHAKEWATCH_DB` overrides the database (default `md:shakewatch`), e.g. a local DuckDB file built with `python ingest/load_events.py backfill --years 1 --db shakewatch.duckdb`.

## Data quality

`/admin` runs the checks in `web/quality.py` against both tables (joined on event id at query time for the cross-source checks). Thresholds are constants at the top of that module.
