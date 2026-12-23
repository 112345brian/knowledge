"""Editing and reading the privacy rules file (#31): the facade (composition root) that binds the use case in
`rules_edit_service` to the real adapters (`privacy_store` for the rules file, `private_git` for the safety
net) and keeps the public API. `know privacy ...` calls this and imports no adapter itself.

    edit_rules(edit, describe, allow_dirty, dry_run) -> RulesEditResult   (writes and commits the rules file)
    load_rules() / rules_path() / rules_file_exists(path)                (read-only)
"""

__arbor__ = {"ring": "composition"}

from knowledge.app import database_curation
from knowledge.app import live_storage
from knowledge.base import locks
from knowledge.cutover import side_by_side_store
from knowledge.base import private_git
from knowledge.privacy import rules_edit_service
from knowledge.app.wiring import bind_all

API = ("edit_rules", "rules_path", "rules_file_exists", "load_rules")


def compose(locations, clock):
    """The privacy-rules editing API wired to the real adapters for these `locations`."""
    deps = rules_edit_service.RulesEditDeps(rules=live_storage.ConfiguredRules(locations), git=private_git,
                                            locations=locations)
    api = bind_all(rules_edit_service, deps, API)
    edit_file_rules = api.edit_rules

    def edit_rules(edit, describe, allow_dirty, dry_run):
        """Edit the rules file; on a database that is the source of truth, raise what the new rules cover. Held
        against a switch, so a rule is never committed between the switch's build and its publish."""
        second = side_by_side_store.Shadow(locations)
        with second.writing(), locks.file_lock(live_storage.switch_lock_path(locations)):
            result = locked(edit, describe, allow_dirty, dry_run)
            if not dry_run and result.changed and second.active() and not live_storage.is_live(locations):
                second.replay("rules", lambda: database_curation.DatabaseCuration(second.locations, clock)
                              .reapply_privacy().commit_error)
            return result

    def locked(edit, describe, allow_dirty, dry_run):
        result = edit_file_rules(edit, describe, allow_dirty, dry_run)
        if not dry_run and live_storage.is_live(locations):    # also when unchanged: an earlier apply may have failed
            applied = database_curation.DatabaseCuration(locations, clock).reapply_privacy()
            problem = applied.commit_error or "; ".join(applied.errors)
            if problem:
                result.apply_error = problem
        return result
    api.edit_rules = edit_rules
    return api
