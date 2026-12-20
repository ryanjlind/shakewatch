# ShakeWatch

## Map

```
pip install -r requirements.txt
flask --app web run
```

Reads `MOTHERDUCK_TOKEN` from `.env`. `SHAKEWATCH_DB` overrides the database (default `md:shakewatch`), e.g. a local DuckDB file built with `python ingest/load_events.py backfill --years 1 --db shakewatch.duckdb`.
