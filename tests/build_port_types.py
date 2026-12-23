"""Static check (``uv run mypy``) that the in-memory fakes satisfy the build ports structurally.

Runtime name/signature conformance is tests/test_build_contracts.py; these assignments add mypy's structural
type check of parameter and return types.
"""
from knowledge.entity_files_port import EntityRepository
from knowledge.build_port import FactRepository
from knowledge.privacy_rules_port import PrivacyRepository
from knowledge.fact_repository_port import RevisionRepository
from knowledge.sources_port import SourceRepository
from knowledge.subject_files_port import SubjectRepository
from knowledge.build_steps_port import UnitOfWork
from knowledge.build_steps_port import Diagnostics
from fake_build_repositories import (CollectingDiagnostics, FakeEntities, FakeFacts, FakePrivacy, FakeRevisions,
                                     FakeSources, FakeState, FakeSubjects, FakeUnitOfWork)

_s = FakeState()
sources: SourceRepository = FakeSources(_s)
subjects: SubjectRepository = FakeSubjects(_s)
facts: FactRepository = FakeFacts(_s)
revisions: RevisionRepository = FakeRevisions(_s)
privacy: PrivacyRepository = FakePrivacy(_s)
entities: EntityRepository = FakeEntities(_s)
unit_of_work: UnitOfWork = FakeUnitOfWork(_s)
diagnostics: Diagnostics = CollectingDiagnostics()
