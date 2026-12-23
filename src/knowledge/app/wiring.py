"""Composition helper: verify a service's dependencies, then publish its functions with them bound.

Composition ring (tach layer `composition`): used only by composition roots, never by a service or a rule.

An application service function takes its `*Deps` object first. A composition root builds that object from
the real adapters and calls `bind(fn, deps)` to publish `fn` without the leading argument. This lives in the
composition ring because binding is wiring, not domain: the domain ring holds only the port protocols
(`*_port.py`).

`verify(deps)` is what makes a mis-wired port fail at startup instead of on the one code path that happens to
call the missing or renamed method: every field of a `*Deps` must be a known port, and the adapter given for it
must have each of the protocol's methods with the protocol's parameters (in order) and attributes. A forgotten
adapter is already a TypeError (the Deps fields are required); this catches the wrong adapter, or a renamed one.
"""

__arbor__ = {"ring": "composition"}

import dataclasses
import functools
import inspect
from types import SimpleNamespace
from typing import Any, Callable, Iterable, List, Mapping, Optional, Union

from knowledge.intake.add_fact_port import AddFact
from knowledge.autobuild.autobuild_port import AutobuildWorld, Builder
from knowledge.build.build_files_port import BuildFiles
from knowledge.build.build_port import BuildOutputs, ProvenanceReader, SessionFactory, StepRegistry
from knowledge.privacy.privacy_rules_port import PrivacyRepository
from knowledge.facts.fact_repository_port import RevisionRepository
from knowledge.base.build_steps_port import UnitOfWork
from knowledge.build.client_registry import ClientSources
from knowledge.base.clock_port import Clock
from knowledge.facts.datafiles_port import DataFiles
from knowledge.docgen.docs_files_port import DocsFiles
from knowledge.database.export_port import ExportFiles, ExportReads, ExportScope, ImportTarget, NotesFiles
from knowledge.cutover.switch_port import SwitchStore
from knowledge.cutover.switch_back_port import SwitchBackStore
from knowledge.cutover.side_by_side_port import Builds, SecondDatabase
from knowledge.database.snapshot_port import SchemaMigrations, Snapshots, TableRestore
from knowledge.entities.entity_files_port import EntityFileReader, EntityFiles
from knowledge.entities.entity_migration_port import EntityMigration
from knowledge.cutover.refresh_port import RefreshStore, ScratchBuild
from knowledge.entities.entity_files_port import EntityRepository
from knowledge.base.entity_queries_port import EntityQueries
from knowledge.recall.fact_reads_port import FactReads
from knowledge.facts.fact_repository_port import FactEntityLinks, FactRepositories, FactRepository
from knowledge.sources.sources_port import SourceRepository
from knowledge.base.build_steps_port import UnitOfWork
from knowledge.build.fact_ingest_port import FactRevisionWriter, FactStore, Identity, PrivacyFloor
from knowledge.intake.facts_file_port import FactsFile
from knowledge.base.ids_port import Ids
from knowledge.base.inputs_port import Inputs
from knowledge.base.locations import Locations
from knowledge.mcp.mcp_port import FactCapture, FactLookup, Session
from knowledge.sources.sources_port import SourcePages
from knowledge.intake.memory_files_port import MemoryFiles
from knowledge.normaltier.normal_db_port import LeakScan, NormalSink, NormalSource
from knowledge.base.private_git_port import PrivateGit
from knowledge.privacy.privacy_floor_service import FloorRows
from knowledge.privacy.privacy_rules_port import Rules
from knowledge.review.review_reads_port import ReviewReads
from knowledge.base.script_runner_port import ScriptRunner
from knowledge.subjects.subject_files_port import SubjectFiles, SubjectMerge
from knowledge.curation.curation_port import CurationStore
from knowledge.subjects.subject_files_port import SubjectRepository


def bind(fn: Callable, deps: Any) -> Callable:
    """`fn(deps, *args, **kw)` as `bound(*args, **kw)`: the facade's public function. The signature and
    docstring are those of `fn` minus the leading `deps`, so introspection and help() still work."""
    @functools.wraps(fn)
    def bound(*args, **kwargs):
        return fn(deps, *args, **kwargs)

    params = list(inspect.signature(fn).parameters.values())[1:]
    setattr(bound, "__signature__", inspect.Signature(params, return_annotation=inspect.signature(fn).return_annotation))
    return bound


def bind_all(service, deps: Any, names: Union[Iterable[str], Mapping[str, str]],
             ports: Optional[Mapping[str, Any]] = None) -> SimpleNamespace:
    """The public API of one composition root: `names` is either the service function names, or a mapping of
    public name -> service function name. Each is bound to `deps`; `deps` itself is kept as `.deps` so a test or
    a debugger can see what the root wired. `ports` names the protocols of a client source's own ports (see
    `verify`)."""
    verify(deps, ports)
    mapping = dict(names) if isinstance(names, Mapping) else {n: n for n in names}
    api = SimpleNamespace(**{public: bind(getattr(service, fn), deps) for public, fn in mapping.items()})
    api.deps = deps
    return api


# The core's ports. A client source's ports are not listed here (the core does not know the client): its composition
# root passes them as `ports=` to `bind_all`/`verify`/`conformance_problems`.
PORT_PROTOCOLS = {
    "git": PrivateGit, "fact_repositories": FactRepositories, "repository": FactRepository, "entity_links": FactEntityLinks, "rules": Rules, "reads": ReviewReads,
    "facts_file": FactsFile, "clock": Clock, "ids": Ids,
    "memory": MemoryFiles, "add_fact": AddFact, "fact_reads": FactReads, "runner": ScriptRunner,
    "entity_files": EntityFiles, "entity_reader": EntityFileReader, "entity_migration": EntityMigration,
    "subject_files": SubjectFiles, "subject_merge": SubjectMerge, "curation": CurationStore, "entity_queries": EntityQueries, "subjects": SubjectRepository,
    "facts": FactStore, "revision_writer": FactRevisionWriter, "sources": SourceRepository,
    "unit_of_work": UnitOfWork, "identity": Identity, "inputs": Inputs, "privacy_floor": PrivacyFloor,
    "datafiles": DataFiles,
    "revision_repository": RevisionRepository, "privacy_repository": PrivacyRepository,
    "floor_rows": FloorRows, "entities": EntityRepository,
    "clients": ClientSources, "files": BuildFiles, "source": NormalSource, "sink": NormalSink, "leak_scan": LeakScan,
    "sessions": SessionFactory, "steps": StepRegistry, "provenance": ProvenanceReader,
    "outputs": BuildOutputs, "refresh_store": RefreshStore, "scratch": ScratchBuild,
    "export_reads": ExportReads, "export_files": ExportFiles, "import_target": ImportTarget,
    "export_scope": ExportScope, "switch_store": SwitchStore,
    "back_store": SwitchBackStore, "second": SecondDatabase, "builds": Builds, "snapshots": Snapshots, "table_restore": TableRestore, "snapshot_reads": ExportReads, "notes_source": NotesFiles, "notes_target": NotesFiles,
    "docs_files": DocsFiles, "world": AutobuildWorld, "builder": Builder, "migrations": SchemaMigrations, "capture": FactCapture, "lookup": FactLookup, "session": Session, "source_pages": SourcePages,
}


class PortMismatch(TypeError):
    """A dependency does not have the shape of the port it was wired to."""


def _call_problems(name: str, member: str, proto_fn, impl) -> List[str]:
    """Whether `impl` accepts every call the protocol method allows. Three sample calls are bound against its
    signature: the minimal one (only the protocol's required parameters, positionally), the maximal one (every
    parameter, positionally) and the keyword one (every parameter by name). A required extra parameter, a
    missing default, a wrong name or the wrong order fails one of them. A `(*args, **kwargs)` forwarder (an
    instrument or a patch) accepts anything and is left alone."""
    wanted = [p for p in inspect.signature(proto_fn).parameters.values()
              if p.name != "self" and p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)]
    try:
        have = inspect.signature(impl)
    except (TypeError, ValueError):
        return []        # a builtin or C callable: no signature to compare
    if any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in have.parameters.values()) and \
            any(p.kind is inspect.Parameter.VAR_KEYWORD for p in have.parameters.values()):
        return []
    positional = [p for p in wanted if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    keyword_only = [p for p in wanted if p.kind is inspect.Parameter.KEYWORD_ONLY]
    required = lambda ps: [p for p in ps if p.default is inspect.Parameter.empty]   # noqa: E731
    calls = {
        "minimal": (len(required(positional)), {p.name: None for p in required(keyword_only)}),
        "maximal": (len(positional), {p.name: None for p in keyword_only}),
    }
    problems = []
    for label, (n_pos, kw) in calls.items():
        try:
            have.bind(*([None] * n_pos), **kw)
        except TypeError as e:
            problems.append(f"{name}.{member}: the {label} call the protocol allows is not accepted ({e}); "
                            f"signature is {have}")
    by_name = {p.name: None for p in positional + keyword_only}
    try:
        have.bind(**by_name)
    except TypeError as e:
        problems.append(f"{name}.{member}: a call by parameter name is not accepted ({e}); signature is {have}")
    return problems


def conformance_problems(name: str, adapter: Any, ports: Optional[Mapping[str, Any]] = None) -> List[str]:
    """What is missing or not call-compatible in `adapter` against the protocol for port `name` (empty = conforms).
    `ports` adds a client source's own protocols to the core's."""
    proto = {**PORT_PROTOCOLS, **(ports or {})}[name]
    problems = []
    methods, annotations = _protocol_members(proto)
    for member, value in methods.items():
        impl = getattr(adapter, member, None)
        if impl is None:
            problems.append(f"{name}: {member} is missing")
            continue
        problems.extend(_call_problems(name, member, value, impl))
    for member in annotations:
        if not hasattr(adapter, member):
            problems.append(f"{name}: attribute {member} is missing")
    return problems


def _protocol_members(proto: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return callable members and annotations from `proto` and its Protocol bases.

    Base protocols are read before derived protocols, so a derived override wins. The
    `typing.Protocol` helper class is not part of the port's declared contract.
    """
    methods: dict[str, Any] = {}
    annotations: dict[str, Any] = {}
    for base in reversed(proto.__mro__):
        if base is object or not getattr(base, "_is_protocol", False):
            continue
        if base.__module__ == "typing" and base.__name__ == "Protocol":
            continue
        for member, value in vars(base).items():
            if not member.startswith("_") and callable(value):
                methods[member] = value
        annotations.update(vars(base).get("__annotations__", {}))
    return methods, annotations


def verify(deps: Any, ports: Optional[Mapping[str, Any]] = None) -> Any:
    """Raise PortMismatch unless every dependency in `deps` (a frozen *Deps dataclass) is a known port and has the
    shape of its protocol. `locations` is a value, not a port. `ports` adds a client source's own protocols (name ->
    protocol) to the core's. Returns `deps`."""
    known = {**PORT_PROTOCOLS, **(ports or {})}
    problems = []
    for field in dataclasses.fields(deps):
        value = getattr(deps, field.name)
        if field.name == "locations":
            if not isinstance(value, Locations):
                problems.append(f"locations: expected a Locations, got {type(value).__name__}")
            continue
        if field.name not in known:
            problems.append(f"{field.name}: not a known port (add it to wiring.PORT_PROTOCOLS)")
            continue
        problems.extend(conformance_problems(field.name, value, ports))
    if problems:
        raise PortMismatch(f"{type(deps).__name__} is wired wrong:\n  " + "\n  ".join(problems))
    return deps
