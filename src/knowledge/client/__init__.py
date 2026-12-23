"""Optional client sources: data a given client may or may not have, and the code that ingests it.

Each source is registered in `client/bootstrap.py` (the base loads it by path once this directory exists; adding a
source of your own is a module here plus one `registry.add(...)` there, and no file outside `client/` changes) and
enabled per checkout with `client_sources` in the config file (see paths.py and client_registry.py).
The core pipeline (`ingest/`) builds a complete knowledge.db without any of them; a source adds its own tables
(`client/<source>.sql`, applied after schema.sql) and its own build steps.

    concerts      a concerts CSV                                  (client/concerts.py)
    ratings       a RateYourMusic ratings export                  (client/music_ratings.py)
    scrobbles     a Last.fm scrobbles export                      (client/scrobbles.py)
    measurements  a health/fitness vault's numeric readings       (client/measurements.py, link_fact_measurements.py)
    claims        hand-authored claims from the private data directory (client/seed_claims.py)

The three music sources share client/music.sql (the artists tables).

Nothing in `ingest/` imports from here. Run a standalone tool as `python3 -m knowledge.client.<name>`.
"""
