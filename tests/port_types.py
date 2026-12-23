"""Static checks for adapter modules against the ports declared in the `*_port.py` modules.

Run with ``uv run mypy``. These assignments supplement the runtime name/signature checks
in ``test_ports.py`` with mypy's structural type checks.
"""
from knowledge.build.build_files_port import BuildFiles
from knowledge.intake.add_fact_port import AddFact
from knowledge.build.client_registry import ClientSources
from knowledge.facts.datafiles_port import DataFiles
from knowledge.recall.fact_reads_port import FactReads
from knowledge.mcp.mcp_port import FactCapture, FactLookup, Session
from knowledge.sources.sources_port import SourcePages
from knowledge.build.fact_ingest_port import Identity
from knowledge.base.inputs_port import Inputs
from knowledge.base.script_runner_port import ScriptRunner
from knowledge.docgen.docs_files_port import DocsFiles
from knowledge.autobuild.autobuild_port import AutobuildWorld, Builder
from knowledge.app import autobuild
from knowledge.autobuild import autobuild_store
from knowledge.database.snapshot_port import SchemaMigrations, Snapshots, TableRestore
from knowledge.cutover.switch_port import SwitchStore
from knowledge.cutover.switch_back_port import SwitchBackStore
from knowledge.cutover.side_by_side_port import Builds, SecondDatabase
from knowledge.database.export_port import ExportFiles, ExportReads, ExportScope, ImportTarget, NotesFiles
from knowledge.build.build_port import BuildOutputs, BuildSession, ProvenanceReader, SessionFactory, StepRegistry
from knowledge.base.clock_port import Clock
from knowledge.entities.entity_files_port import EntityRepository
from knowledge.entities.entity_files_port import EntityFileReader, EntityFiles
from knowledge.entities.entity_migration_port import EntityMigration
from knowledge.base.entity_queries_port import EntityQueries
from knowledge.base.build_steps_port import UnitOfWork
from knowledge.build.fact_ingest_port import FactRevisionWriter, FactStore, PrivacyFloor
from knowledge.intake.facts_file_port import FactsFile
from knowledge.base.ids_port import Ids
from knowledge.intake.memory_files_port import MemoryFiles
from knowledge_client.music_export_port import MusicExportReads
from knowledge_client.music_port import MusicRepository
from knowledge.normaltier.normal_db_port import LeakScan, NormalSink, NormalSource
from knowledge.base.private_git_port import PrivateGit
from knowledge.privacy.privacy_rules_port import Rules
from knowledge.base.sql_runner_port import SqlRunner
from knowledge.review.review_reads_port import ReviewReads
from knowledge.subjects.subject_files_port import SubjectFiles
from knowledge.privacy.privacy_rules_port import PrivacyRepository
from knowledge.facts.fact_repository_port import RevisionRepository
from knowledge.subjects.subject_files_port import SubjectRepository
from knowledge.base.build_steps_port import UnitOfWork
from knowledge.privacy.privacy_floor_service import FloorRows
from knowledge.build import local_stores
import sqlite3
from knowledge.facts import add_fact_store
from knowledge.app import add_fact
from knowledge.app import mcp
from knowledge.sources import source_page_store
from knowledge.app import queries
from knowledge.app import build
from knowledge.app import normal_outputs
from knowledge.curation import curation_store
from knowledge.app import database_curation
from knowledge.curation.curation_port import CurationStore
from knowledge.subjects.subject_files_port import SubjectMerge
from knowledge.build import client_registry
from knowledge.recall import build_info_store
from knowledge.docgen import docs_store
from knowledge.database import export_store
from knowledge.database import snapshot_store
from knowledge.cutover import switch_store
from knowledge.cutover import switch_back_store
from knowledge.cutover import side_by_side_store
from knowledge.build.client_registry import ClientRegistry
from knowledge.facts import add_fact_store
from knowledge.app import client_bootstrap
from knowledge.app import fact_ingest
from knowledge.recall import fact_reads_store
from knowledge.facts import local_datafiles
from knowledge.build import local_inputs
from knowledge.app import review
from knowledge.base import script_runner
from knowledge.app import building
from knowledge.build import local_buildfiles
from knowledge.base import clock
import sqlite3
from knowledge.entities import entities_store
from knowledge.entities import entity_migration_store
from knowledge.recall import entity_queries_store
from knowledge.entities import entity_repository_store
from knowledge.build import fact_ingest_store
from knowledge.base import ids
from knowledge.normaltier import leak_scan_store
from knowledge.build import local_stores
from knowledge.intake import migrate_memory_store
from knowledge_client import music_export_store, music_store
from knowledge.normaltier import normal_db_store
from knowledge.entities import privacy_store
from knowledge.base import private_git
from knowledge.review import review_store
from knowledge.facts import revisions_store
import sqlite3
from knowledge.subjects import subject_repository_store
from knowledge.base import sql_runner_store
from knowledge.subjects import subjects_store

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
from knowledge_client.measurements_port import MeasurementRepository  # noqa: E402
from knowledge_client.measurements_service import FactLinks  # noqa: E402
from knowledge_client.vault_reader_port import VaultReader  # noqa: E402
from knowledge_client import measurements_store, vault_reader_store  # noqa: E402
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
autobuild_world: AutobuildWorld = autobuild_store.LocalAutobuildWorld("/data", "/slot", "/attempt")
autobuild_builder: Builder = autobuild.ScriptBuild(None)
fact_lookup: FactLookup = queries.compose(None, None)
client_sources: ClientSources = client_bootstrap.registry()
datafiles: DataFiles = local_datafiles
fact_reads: FactReads = fact_reads_store
identity: Identity = fact_ingest.BuildIdentity(None, None, local_inputs)
inputs: Inputs = local_inputs
script_runner_port: ScriptRunner = script_runner
from knowledge.app import refresh  # noqa: E402
from knowledge.cutover import refresh_store  # noqa: E402
from knowledge.cutover.refresh_port import RefreshStore, ScratchBuild  # noqa: E402
refresh_stores: RefreshStore = refresh_store.SqliteRefreshStore("")
scratch_build: ScratchBuild = refresh.BuildScratch(None, local_buildfiles, print)
from knowledge.facts import fact_repository_store  # noqa: E402
from knowledge.entities import privacy_store  # noqa: E402
from knowledge.facts.fact_repository_port import FactChange, FactEntityLinks, FactRepositories, FactRepository  # noqa: E402
file_facts: FactRepository = fact_repository_store.FileFactRepository("")
file_fact_repositories: FactRepositories = fact_repository_store.FileFactRepositories(private_git)
database_facts: FactRepository = fact_repository_store.SqliteFactRepository("", privacy_store, "")
database_links: FactEntityLinks = entity_repository_store.SqliteFactLinks("")
file_change: FactChange | None = file_facts.begin(publish=False).change
curation: CurationStore = curation_store.SqliteCurationStore("")
subject_merge: SubjectMerge = database_curation.ConfiguredSubjectFiles(None, None)
