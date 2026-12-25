# knowledge/

Optional, learned design knowledge. The repository ships it empty.

- `design_profile.json`: typical feeder sizes and equipment, learned from **your own** network data. It is never
  committed (it would describe a real utility's network). Create it from CYME databases with
  `uv run gridwright profile --eqp EQP.mdb --net NET.mdb` (from `backend/`), or let the app learn it: with a
  database, the profile is learned from the imported networks on first start and stored in the database.

Without a profile, the rule book uses engineering defaults.
