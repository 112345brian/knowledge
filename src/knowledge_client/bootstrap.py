"""The client's registration with the build: which sources exist here, where their steps run, what they need.

`client_bootstrap` loads this module once the `client/` directory is recognised and calls `register(registry)`.
Adding a source of your own is a module (or several) in this directory plus one `registry.add(ClientSource(...))`
below; no file outside `client/` changes, so updating the repository does not touch it. The base never imports
this module by name from its own code; it is loaded by path.

Domain ring declaration only: it builds values from `client_registry`, does no I/O.
"""
from knowledge.build.client_registry import ClientRegistry, ClientSource, Input, Step, Tool
from knowledge.build.client_registry import TableSpec

AFTER_FACTS = "ingest/facts.py"
AFTER_GENERAL_FACTS = "ingest/seed_general_facts.py"      # claims may cite general facts, so they load last
AFTER_SUBJECTS = "ingest/seed_subject_hierarchy.py"

_MUSIC_TABLES = ("artists", "artist_members", "venues", "festivals", "concert_attendances", "albums", "tracks",
                 "import_sources", "scrobbles")
_MEASUREMENT_TABLES = ("metrics", "measurements", "fact_measurements", "fact_metric_links", "exercises",
                       "training_sets", "foods", "food_log_entries", "meal_log_entries", "muscles", "muscle_volume_weekly")
_MUSIC_REPORT_AFTER = dict(zip(
    _MUSIC_TABLES,
    ("muscle_volume_weekly", "artists", "artist_members", "venues", "festivals", "concert_attendances",
     "albums", "tracks", "import_sources")))
_MEASUREMENT_REPORT_AFTER = dict(zip(
    _MEASUREMENT_TABLES,
    ("publishers", "metrics", "fact_revisions", "fact_measurements", "fact_metric_links", "exercises", "training_sets", "foods",
     "food_log_entries", "meal_log_entries", "muscles")))

# Shared by the three music sources: declared in each, applied once.
_MUSIC_SCHEMA = ("client/music.sql",)
_MUSIC_MEMBERS = Step("client/seed_artist_members.py", after=AFTER_SUBJECTS, order=40)
_MUSIC_DATA = ("artist_rules.json",)


def _log(table, parents=()):
    """An event table: one row per thing that happened, replaced per source."""
    return TableSpec(table, "mirror", refs=parents + (("source_id", "sources"),), scope="source_id")


def _plays(table, key, refs):
    """A music event table: the input's rows are all of it, whatever path the input was read from."""
    return TableSpec(table, "mirror", key, refs, moves=("import_source_id",))


def _imported(table, key, refs=(), **extra):
    return TableSpec(table, "insert", key, refs, **extra)


_BY_IMPORT = ("import_source_id", "import_sources")
_MUSIC_REFRESH = (
    _imported("import_sources", ("path",)),
    _imported("artists", ("name",), fold=("name",)),
    TableSpec("artist_members", "mirror", refs=(("artist_id", "artists"), ("member_id", "artists"))),
    _imported("venues", ("name", "city_state")),
    _imported("festivals", ("name",)),
    _plays("concert_attendances", (),
           (("artist_id", "artists"), ("supporting_for_artist_id", "artists"), ("venue_id", "venues"),
            ("festival_id", "festivals"), _BY_IMPORT)),
    _plays("albums", ("rym_id",), (("artist_id", "artists"), _BY_IMPORT)),
    _imported("tracks", ("artist_id", "title", "album"), (("artist_id", "artists"),)),
    _plays("scrobbles", ("track_id", "played_at"), (("track_id", "tracks"), _BY_IMPORT)),
)
_MEASUREMENT_REFRESH = (
    TableSpec("metrics", "upsert", ("key",)),
    _log("measurements", (("subject_id", "subjects"), ("metric_id", "metrics"))),
    _imported("exercises", ("name",)),
    _log("training_sets", (("exercise_id", "exercises"),)),
    _imported("foods", ("name",)),
    _log("food_log_entries", (("food_id", "foods"),)),
    _log("meal_log_entries"),
    _imported("muscles", ("name",)),
    _log("muscle_volume_weekly", (("muscle_id", "muscles"),)),
)
_LINK_MEASUREMENTS = """INSERT OR IGNORE INTO fact_measurements (fact_id, measurement_id)
    SELECT l.fact_id, m.id FROM fact_metric_links l JOIN metrics mt ON mt.key = l.metric_key
    JOIN measurements m ON m.metric_id = mt.id"""


def register(registry: ClientRegistry) -> None:
    registry.add(ClientSource(
        "concerts", steps=(Step("client/concerts.py", after=AFTER_SUBJECTS, order=10), _MUSIC_MEMBERS),
        schema=_MUSIC_SCHEMA, inputs=(Input("CONCERTS_CSV", "concerts-csv", required=True),),
        report_tables=_MUSIC_TABLES, report_after=_MUSIC_REPORT_AFTER, data_files=_MUSIC_DATA, refresh=_MUSIC_REFRESH,
        tools=(Tool("clean-concerts", "knowledge_client.clean_concerts_csv", "Clean concerts.csv in place (dedupes rows)."),),
        leak_rows=(("INSERT INTO artists (id, name) VALUES (1, 'Secret Band')", ()),)))
    registry.add(ClientSource(
        "ratings", steps=(Step("client/music_ratings.py", after=AFTER_SUBJECTS, order=20), _MUSIC_MEMBERS),
        schema=_MUSIC_SCHEMA, inputs=(Input("RYM_EXPORT_CSV", "rym-export-csv", required=True),),
        report_tables=_MUSIC_TABLES, report_after=_MUSIC_REPORT_AFTER, data_files=_MUSIC_DATA, refresh=_MUSIC_REFRESH))
    registry.add(ClientSource(
        "scrobbles", steps=(Step("client/scrobbles.py", after=AFTER_SUBJECTS, order=30), _MUSIC_MEMBERS),
        schema=_MUSIC_SCHEMA, inputs=(Input("SCROBBLES_JSON", "scrobbles-json", required=True),),
        report_tables=_MUSIC_TABLES, report_after=_MUSIC_REPORT_AFTER, data_files=_MUSIC_DATA, refresh=_MUSIC_REFRESH))
    registry.add(ClientSource(
        "measurements",
        steps=(Step("client/measurements.py", after="ingest/literature_sources.py"),
               Step("client/link_fact_measurements.py", after=AFTER_FACTS, order=10)),
        schema=("client/measurements.sql",),
        inputs=(Input("VAULT_DB", "vault-db", required=True),),
        report_tables=_MEASUREMENT_TABLES, report_after=_MEASUREMENT_REPORT_AFTER,
        data_files=("measurements_snapshot.json", "measurements_config.json"),
        personal_fact_keys=("measurement_metric_link",),
        refresh=_MEASUREMENT_REFRESH, derivations=(_LINK_MEASUREMENTS,)))
    registry.add(ClientSource("claims", steps=(Step("client/seed_claims.py", after=AFTER_GENERAL_FACTS),),
                              data_files=("claims.json",)))
