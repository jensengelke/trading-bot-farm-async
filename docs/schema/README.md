# Database schema descriptions

One SQLite database per instance (`data/<instance>_positions.db`). The schema version is stored in `PRAGMA user_version`.

| Version | File | Status | Code |
|---|---|---|---|
| 4 | [schema-v4.md](schema-v4.md) | current | `framework/db_schema.py` (`SCHEMA_VERSION = 4`), `framework/db_transfer.py` (`FORMAT_VERSION = 2`) |

Older layouts (v1 to v3) were never described here and are rejected on open. There is no in-place migration.

## Rules for changing the schema

1. Any change to a table, column, constraint or index bumps `SCHEMA_VERSION` in `framework/db_schema.py`.
2. Create `schema-v<N>.md` for the new version. Never edit an older version file except to fix a factual error, so every version stays reproducible for migration and backup/restore.
3. Add a "Changes from v<N-1>" section to the new file, including the migration steps (or "no migration, archive and recreate" with the reason).
4. Update the table above and the schema section of `memory-bank/framework.md`.
5. Keep `framework/db_transfer.py` in step: every new table goes into `TABLES` (parents before children), and `FORMAT_VERSION` is bumped when the export layout changes. Add or adjust tests in `tests/test_db_transfer.py`.
