"""Static checks for adapter modules against the ports declared in the `*_port.py` modules.

Run with ``uv run mypy``. These assignments supplement the runtime name/signature checks
in ``test_ports.py`` with mypy's structural type checks.
"""
from knowledge.build_files_port import BuildFiles
from knowledge.add_fact_port import AddFact
from knowledge.client_registry import ClientSources
from knowledge.datafiles_port import DataFiles
from knowledge.fact_reads_port import FactReads
from knowledge.mcp_port import FactCapture, FactLookup, Session
from knowledge.sources_port import SourcePages
from knowledge.fact_ingest_port import Identity
from knowledge.inputs_port import Inputs
from knowledge.script_runner_port import ScriptRunner
from knowledge.docs_files_port import DocsFiles
from knowledge.autobuild_port import AutobuildWorld, Builder
from knowledge import autobuild
from knowledge import autobuild_store
from knowledge.snapshot_port import SchemaMigrations, Snapshots, TableRestore
from knowledge.switch_port import SwitchStore
from knowledge.switch_back_port import SwitchBackStore
from knowledge.side_by_side_port import Builds, SecondDatabase
from knowledge.export_port import ExportFiles, ExportReads, ExportScope, ImportTarget, NotesFiles
from knowledge.build_port import BuildOutputs, BuildSession, ProvenanceReader, SessionFactory, StepRegistry
from knowledge.clock_port import Clock
from knowledge.entity_files_port import EntityRepository
from knowledge.entity_files_port import EntityFileReader, EntityFiles
from knowledge.entity_migration_port import EntityMigration
from knowledge.entity_queries_port import EntityQueries
from knowledge.build_steps_port import UnitOfWork
from knowledge.fact_ingest_port import FactRevisionWriter, FactStore, PrivacyFloor
from knowledge.facts_file_port import FactsFile
from knowledge.ids_port import Ids
from knowledge.memory_files_port import MemoryFiles
from knowledge.client.music_export_port import MusicExportReads
from knowledge.client.music_port import MusicRepository
from knowledge.normal_db_port import LeakScan, NormalSink, NormalSource
from knowledge.private_git_port import PrivateGit
from knowledge.privacy_rules_port import Rules
from knowledge.sql_runner_port import SqlRunner
from knowledge.review_reads_port import ReviewReads
from knowledge.subject_files_port import SubjectFiles
from knowledge.privacy_rules_port import PrivacyRepository
from knowledge.fact_repository_port import RevisionRepository
from knowledge.subject_files_port import SubjectRepository
from knowledge.build_steps_port import UnitOfWork
from knowledge.privacy_floor_service import FloorRows
from knowledge import local_stores
import sqlite3
from knowledge import add_fact_store
from knowledge import add_fact
from knowledge import mcp
from knowledge import source_page_store
from knowledge import queries
from knowledge import build
from knowledge import normal_outputs
from knowledge import curation_store
from knowledge import database_curation
from knowledge.curation_port import CurationStore
from knowledge.subject_files_port import SubjectMerge
from knowledge import client_registry
from knowledge import build_info_store
from knowledge import docs_store
from knowledge import export_store
from knowledge import snapshot_store
from knowledge import switch_store
from knowledge import switch_back_store
from knowledge import side_by_side_store
from knowledge.client_registry import ClientRegistry
from knowledge import add_fact_store
from knowledge import client_bootstrap
from knowledge import fact_ingest
from knowledge import fact_reads_store
from knowledge import local_datafiles
from knowledge import local_inputs
from knowledge import review
from knowledge import script_runner
from knowledge import building
from knowledge import local_buildfiles
from knowledge import clock
import sqlite3
from knowledge import entities_store
from knowledge import entity_migration_store
from knowledge import entity_queries_store
from knowledge import entity_repository_store
from knowledge import fact_ingest_store
from knowledge import ids
from knowledge import leak_scan_store
from knowledge import local_stores
from knowledge import migrate_memory_store
from knowledge.client import music_export_store, music_store
from knowledge import normal_db_store
from knowledge import privacy_store
from knowledge import private_git
from knowledge import review_store
from knowledge import revisions_store
import sqlite3
from knowledge import subject_repository_store
from knowledge import sql_runner_store
from knowledge import subjects_store

git: PrivateGit = private_git
rules: Rules = privacy_store
review_reads: ReviewReads = review_store
facts_file: FactsFile = add_fact_store
clock_port: Clock = clock.SystemClock()
ids_port: Ids = ids
memory: MemoryFiles = migrate_memory_store
entity_files: EntityFiles = entities_store
entity_migration: EntityMigration = entity_migration_store
entity_reader: EntityFileReader = entity_repository_store
subject_files: SubjectFiles = subjects_store
entity_queries: EntityQueries = entity_queries_store
music_export: MusicExportReads = music_export_store.open_reads("")
subjects_repository: SubjectRepository = subject_repository_store.SqliteSubjects(sqlite3.connect(":memory:"))
facts: FactStore = fact_ingest_store.SqliteFactRepository(sqlite3.connect(":memory:"))
revision_writer: FactRevisionWriter = fact_ingest_store.SqliteFactRevisions(sqlite3.connect(":memory:"))
unit_of_work: UnitOfWork = fact_ingest_store.SqliteUnitOfWork(sqlite3.connect(":memory:"))
privacy_floor: PrivacyFloor = local_stores
revision_repository: RevisionRepository = revisions_store.SqliteRevisionRepository(sqlite3.connect(":memory:"))
privacy_repository: PrivacyRepository = privacy_store.SqlitePrivacyRepository(sqlite3.connect(":memory:"))
floor_rows: FloorRows = privacy_store._FloorRows(sqlite3.connect(":memory:"))


def _sqlite_tables(con: sqlite3.Connection) -> None:
    unit_of_work: UnitOfWork = local_stores.unit_of_work(con)
    entities: EntityRepository = entity_repository_store.SqliteEntityRepository(con)
    entity_file_reader: EntityFileReader = entities
from knowledge.client.measurements_port import MeasurementRepository  # noqa: E402
from knowledge.client.measurements_service import FactLinks  # noqa: E402
from knowledge.client.vault_reader_port import VaultReader  # noqa: E402
from knowledge.client import measurements_store, vault_reader_store  # noqa: E402
import sqlite3  # noqa: E402
_scratch = sqlite3.connect(":memory:")
vault_reader: VaultReader = vault_reader_store.SqliteVaultReader(_scratch)
measurement_repository: MeasurementRepository = measurements_store.SqliteMeasurementRepository(_scratch)
fact_links: FactLinks = measurements_store.SqliteFactMeasurementLinks(_scratch)
music: MusicRepository = music_store.SqliteMusicRepository(sqlite3.connect(":memory:"))
normal_source: NormalSource = normal_db_store
normal_sink: NormalSink = normal_db_store
leak_scan: LeakScan = leak_scan_store
sql_runner: SqlRunner = sql_runner_store
build_files: BuildFiles = local_buildfiles
provenance: ProvenanceReader = build_info_store.BuildProvenance(None, "", private_git)
build_session: BuildSession = building.Session(local_buildfiles, "", None, None, client_registry.ClientRegistry(()))
build_sessions: SessionFactory = building.Sessions(local_buildfiles, "", None, client_registry.ClientRegistry(()))
build_steps: StepRegistry = building.Registry(local_buildfiles, "")
build_outputs: BuildOutputs = normal_outputs.NormalOutputs(local_buildfiles, None)
docs_files: DocsFiles = docs_store.RepoDocs()
export_reads: ExportReads = export_store.SqliteExportReads("")
export_files: ExportFiles = export_store.DirExportFiles("")
import_target: ImportTarget = export_store.SqliteImportTarget("")
snapshots: Snapshots = snapshot_store.SqliteSnapshots("", "")
table_restore: TableRestore = snapshot_store.SqliteTableRestore("")
schema_migrations: SchemaMigrations = snapshot_store.SqliteSchemaMigrations("")
switch: SwitchStore = switch_store.SwitchFiles(None, None, None, None, "", private_git)
back: SwitchBackStore = switch_back_store.SwitchBackFiles(None, None, None, None, "", private_git)
second: SecondDatabase = side_by_side_store.Shadow(None)
builds: Builds = side_by_side_store.SecondBuilds(None, None, None, None)
snapshot_reads: ExportReads = export_store.SqliteExportReads("")
export_scope: ExportScope = export_store.RegistryScope(ClientRegistry(()))
notes_source: NotesFiles = export_store.DirNotes("")
notes_target: NotesFiles = export_store.DirNotes("")
add_fact_port: AddFact = add_fact.compose(None, None)
fact_capture: FactCapture = add_fact.compose(None, None)
session: Session = mcp.RunSession("s")
source_pages: SourcePages = source_page_store.SourcePages(None)
autobuild_world: AutobuildWorld = autobuild_store.LocalAutobuildWorld("/data", "/slot")
autobuild_builder: Builder = autobuild.ScriptBuild(None)
fact_lookup: FactLookup = queries.compose(None, None)
client_sources: ClientSources = client_bootstrap.registry()
datafiles: DataFiles = local_datafiles
fact_reads: FactReads = fact_reads_store
identity: Identity = fact_ingest.BuildIdentity(None, None, local_inputs)
inputs: Inputs = local_inputs
script_runner_port: ScriptRunner = script_runner
from knowledge import refresh  # noqa: E402
from knowledge import refresh_store  # noqa: E402
from knowledge.refresh_port import RefreshStore, ScratchBuild  # noqa: E402
refresh_stores: RefreshStore = refresh_store.SqliteRefreshStore("")
scratch_build: ScratchBuild = refresh.BuildScratch(None, local_buildfiles, print)
from knowledge import fact_repository_store  # noqa: E402
from knowledge import privacy_store  # noqa: E402
from knowledge.fact_repository_port import FactChange, FactEntityLinks, FactRepositories, FactRepository  # noqa: E402
file_facts: FactRepository = fact_repository_store.FileFactRepository("")
file_fact_repositories: FactRepositories = fact_repository_store.FileFactRepositories(private_git)
database_facts: FactRepository = fact_repository_store.SqliteFactRepository("", privacy_store, "")
database_links: FactEntityLinks = entity_repository_store.SqliteFactLinks("")
file_change: FactChange | None = file_facts.begin(publish=False).change
curation: CurationStore = curation_store.SqliteCurationStore("")
subject_merge: SubjectMerge = database_curation.ConfiguredSubjectFiles(None, None)
