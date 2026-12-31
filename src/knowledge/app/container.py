"""The composition root of the whole application: one object that wires every use case for one `Locations` and one `Clock`.

An entry point (the Typer app, the build script, an embedding program, a test) makes one `Container` and
asks it for what it needs. Nothing is built at import and nothing is global: two containers with different
locations are independent, and a container made without locations reads them (`paths.load()`) the first time
a use case is asked for.
"""

__arbor__ = {"ring": "composition"}

from functools import cached_property

from knowledge.app import add_fact
from knowledge.app import autobuild
from knowledge.app import building
from knowledge.base import console
from knowledge.base import clock as clocks
from knowledge.app import entities
from knowledge.app import db_export
from knowledge.app import db_snapshot
from knowledge.app import docs
from knowledge.app import facts_batch
from knowledge.app import lifecycle
from knowledge.app import live_storage
from knowledge.facts import local_datafiles
from knowledge.build import local_inputs
from knowledge.app import migrate_memory
from knowledge.base import paths
from knowledge.mcp import mcp_moded_store
from knowledge.privacy import modes
from knowledge.app import client_bootstrap
from knowledge.build import local_buildfiles
from knowledge.app import normal_outputs
from knowledge.app import queries
from knowledge.app import db_switch
from knowledge.app import db_side_by_side
from knowledge.app import db_switch_back
from knowledge.app import refresh
from knowledge.database import snapshot_store
from knowledge.app import review
from knowledge.app import rules_edit
from knowledge.app import scripts
from knowledge.sources import source_page_store
from knowledge.app import subjects


class Container:
    prepare_console = staticmethod(console.use_utf8)   # called once, by the `know` entry point

    # what a command meets when the database it reads is damaged or absent; the CLI answers it without a traceback
    DATABASE_ERROR = snapshot_store.DATABASE_ERROR
    database_unreadable = staticmethod(snapshot_store.database_unreadable)

    def database_is_empty(self):
        """Whether the configured database is a zero-length file."""
        return snapshot_store.database_empty(self.locations.db_path)

    def __init__(self, locations=None, clock=None):
        self._locations = locations
        self._clock = clock

    @cached_property
    def locations(self):
        return self._locations if self._locations is not None else paths.load()

    @cached_property
    def clock(self):
        """The clock every use case is given: the one passed in, else KNOWLEDGE_FROZEN_NOW or the system clock."""
        return self._clock if self._clock is not None else clocks.from_environment()

    @cached_property
    def inputs(self):
        """Read-only access to files the command line is pointed at (a facts JSON file for add-facts)."""
        return local_inputs

    @cached_property
    def datafiles(self):
        """The data files a maintenance tool reads and rewrites: locked, atomic, byte-exact (`datafiles_port`)."""
        return local_datafiles

    @cached_property
    def review(self):
        return review.compose(self.locations, self.clock)

    @cached_property
    def lifecycle(self):
        return lifecycle.compose(self.locations, self.clock)

    @cached_property
    def add_fact(self):
        return add_fact.compose(self.locations, self.clock)

    @cached_property
    def facts_batch(self):
        return facts_batch.compose(self.locations, self.clock, self.add_fact)

    @cached_property
    def migrate_memory(self):
        return migrate_memory.compose(self.locations, self.clock, self.add_fact)

    @cached_property
    def rules_edit(self):
        return rules_edit.compose(self.locations, self.clock)

    @cached_property
    def entities(self):
        return entities.compose(self.locations, self.clock)

    @cached_property
    def subjects(self):
        return subjects.compose(self.locations, self.clock)

    def db_export(self, db_path=None, directory=None):
        """Export and verify use cases for a database (default: the configured one), an export directory (default:
        `export/` in the private data directory) and the configured notes vault's `sources/` (for the notes part)."""
        vault = self.locations.notes_vault
        return db_export.compose_export(db_path or self.locations.db_path, directory or self.locations.in_data_dir("export"),
                                        self.locations.in_notes_vault("sources") if vault else None,
                                        client_sources=self.locations.client_sources)

    def db_import(self, db_path, directory=None, notes_into=None):
        """The import use case: build a new database at `db_path` from an export directory (default as for
        `db_export`); notes, when asked for, are written into `notes_into`."""
        return db_export.compose_import(db_path, directory or self.locations.in_data_dir("export"), notes_into)

    def db_snapshots(self, db_path=None, directory=None):
        """Snapshot use cases for a database (default: the configured one) and a snapshot directory (default: `snapshots/`
        beside it)."""
        return db_snapshot.compose_snapshots(db_path or self.locations.db_path, directory or self.locations.snapshot_dir, self.clock)

    def db_migrations(self, db_path=None, snapshot_dir=None):
        """Schema-migration use case for a database (default: the configured one)."""
        return db_snapshot.compose_migrations(db_path or self.locations.db_path, snapshot_dir or self.locations.snapshot_dir, self.clock)

    def db_restore_tables(self, db_path=None, snapshot_source=None, export_dir=None, snapshot_dir=None):
        """Table-restore use cases for a database (default: the configured one), reading rows from a snapshot file or an
        export folder (default folder: `export/` in the private data directory)."""
        return db_snapshot.compose_restore_tables(
            db_path or self.locations.db_path, snapshot_dir or self.locations.snapshot_dir, self.clock, snapshot_source,
            export_dir or self.locations.in_data_dir("export"))

    def docs_at(self, root=None):
        """Generated documentation use case, rooted at this checkout or an explicit repository copy."""
        return docs.compose(root)

    @cached_property
    def mcp_session(self):
        """The mode the MCP server runs under (`mcp_mode` in the config file): fixed for the life of the process."""
        return modes.Session(mode=self.locations.mcp_mode)

    def check_local_mcp_storage(self):
        """Refuse a local fallback if cutover markers expect a different or missing live database."""
        live_storage.is_live(self.locations)

    @cached_property
    def mcp_lookup(self):
        return mcp_moded_store.ModedFactLookup(self.locations.db_path, self.mcp_session)

    @cached_property
    def mcp_capture(self):
        return mcp_moded_store.ModedCapture(self.add_fact, self.mcp_session)

    @cached_property
    def mcp_source_pages(self):
        return source_page_store.SourcePages(self.mcp_session)

    @cached_property
    def queries(self):
        return queries.compose(self.locations, self.clock)

    @cached_property
    def scripts(self):
        return scripts.compose(self.locations, self.clock)

    @cached_property
    def autobuild(self):
        return autobuild.compose(self.locations, self.scripts)

    def autobuild_install(self):
        return autobuild.install(self.locations)

    @cached_property
    def build_steps(self):
        """The step registry of the rebuild: every lane's registrations (`building.register_steps`) applied once."""
        return building.compose_registry()

    @cached_property
    def build_sessions(self):
        """The session factory of the rebuild: the one place a build database is opened, with the step context."""
        return building.compose_sessions(self.locations, inputs=self.inputs)

    def db_refresh(self, emit=lambda line: None):
        """Refresh the live database's imported tables from the input files (`refresh.compose`)."""
        outputs = normal_outputs.NormalOutputs(local_buildfiles, self.locations)
        return refresh.compose(self.locations, self.clock, self.build_use_case(outputs), client_bootstrap.registry(), emit)

    def db_switch(self, emit=lambda line: None):
        """Make a fresh build the source of truth (`db_switch.compose`)."""
        outputs = normal_outputs.NormalOutputs(local_buildfiles, self.locations)
        return db_switch.compose(self.locations, self.clock, self.build_use_case(outputs), outputs, emit)

    def db_compare(self, emit=lambda line: None):
        """The side-by-side commands (`db_side_by_side.compose`)."""
        outputs = normal_outputs.NormalOutputs(local_buildfiles, self.locations)
        return db_side_by_side.compose(self.locations, self.clock, self.build_use_case(outputs), emit)

    def db_switch_back(self, emit=lambda line: None):
        """The way back to the files (`db_switch_back.compose`)."""
        outputs = normal_outputs.NormalOutputs(local_buildfiles, self.locations)

        def build_for(locations):
            return building.compose(locations, self.clock, normal_outputs.NormalOutputs(local_buildfiles, locations),
                                    registry=self.build_steps,
                                    sessions=building.compose_sessions(locations, inputs=self.inputs))
        return db_switch_back.compose(self.locations, self.clock, build_for, outputs, emit)

    def build_use_case(self, outputs, files=None):
        """The rebuild use case (`build_service`): `rebuild(emit)`, `check(emit)`, `build_database(path, sources, emit)`.
        `outputs` is the `build_port.BuildOutputs` the entry point supplies (the normal-db builder is pipeline code)."""
        if files is None:
            return building.compose(self.locations, self.clock, outputs, registry=self.build_steps,
                                    sessions=self.build_sessions)
        # `files` given (a test's, or an entry point's own): the registry and the session factory run over it too,
        # so every step is loaded and every connection opened through the one BuildFiles the caller supplied.
        return building.compose(self.locations, self.clock, outputs, files=files,
                                registry=building.compose_registry(files),
                                sessions=building.compose_sessions(self.locations, files, inputs=self.inputs))
