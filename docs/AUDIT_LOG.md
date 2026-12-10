# Audit log integrity
 
MoneyTrack writes an audit row for every change, in the same database transaction as the change. From migration 002 the log is **tamper-evident** (ISO 27001:2022 control 8.15).
 
## How the chain works
 
Each row stores `prev_hash` (the previous row's hash) and `row_hash`:
 
```
row_hash = SHA-256( prev_hash 0x1F actor 0x1F action 0x1F detail_json 0x1F occurred_at )
```
 
- `detail_json` is canonical JSON: sorted keys, no spaces, ASCII only.
- `occurred_at` is UTC with microseconds, formatted `YYYY-MM-DD HH:MM:SS.ffffff`.
- The first chained row uses 64 zeros as `prev_hash`.
- A single-row table, `audit_chain_head`, holds the newest hash and row id. Writers lock it first, so concurrent writers take turns and cannot fork the chain.
- Rows written before migration 002 have no hashes. They are counted as `legacy_rows` and are not verified.
 
## What is detected
 
| Change by someone with database access | Detected by |
|---|---|
| Editing any field of a row | Row hash mismatch |
| Deleting or inserting a row in the middle, or reordering rows | Previous hash mismatch |
| Deleting the newest rows | Chain head does not match the newest row |
 
An administrator who recomputes every hash after an edit, and updates the chain head, can still rewrite history in the database alone. Close that gap by keeping a copy of the log, or of its newest hash, somewhere the administrator cannot change.
 
## Verify
 
```bash
moneytrack audit verify
```
 
Prints a JSON result and exits with code **5** if tampering is found (0 if the chain is intact). Run it on a schedule and alert on a non-zero exit code.
 
## Ship the log to a write-once store
 
`audit export` prints chained rows as JSON lines, in id order, after a given id:
 
```bash
moneytrack audit export --after-id 0 --limit 1000 > audit-0001.jsonl
```
 
Suggested routine (for example from cron, once an hour):
 
1. Read the last shipped id from your own record (start at 0).
2. Run `moneytrack audit export --after-id <id> --limit 10000`.
3. Upload the file to a write-once location: an object store bucket with Object Lock in compliance mode, WORM storage, or an append-only log service. Use a credential that can add objects but not delete or overwrite them.
4. Record the highest id in the file as the new last shipped id.
 
Also store the newest `row_hash` from each export in a second location (a signed ticket or email, for example). To check a database against the external copy, compare the exported rows with `audit export` output for the same ids, and compare the stored newest hash with the chain.
 
## Operating notes
 
- After upgrading a local install, run `moneytrack admin migrate` (with the `ADMIN_DB_*` variables set), then `mysql -u root -p < sql/002_app_grants.sql`. For Docker, run `docker compose exec db bash /docker-entrypoint-initdb.d/02_create_app_user.sh`. The application user needs `SELECT` and `UPDATE` on `audit_chain_head`, which the grants file gives it.
- Audit writes now serialise on one row, which is appropriate for this application's write rate. For very high write rates, batch the audited operations.
- `occurred_at` is set by the application, in UTC. Keep server clocks synchronised (NTP).
 