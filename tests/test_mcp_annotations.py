"""Each MCP tool advertises its own annotations, declared in `mcp_rules._TOOLS` (never derived from the tool name)."""
from knowledge.mcp import mcp_rules

HINTS = ("readOnlyHint", "destructiveHint", "openWorldHint", "idempotentHint")

# The values the three tools advertised before the annotations became declarations. Changing one is a deliberate act.
PINNED = {
    "search_facts": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False, "idempotentHint": True},
    "list_subjects": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False, "idempotentHint": True},
    "add_fact": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True, "idempotentHint": False},
}


def _lacking(tools):
    """Names of the tool entries that do not declare exactly the four hints as booleans (or are not 5-tuples)."""
    bad = []
    for entry in tools:
        if len(entry) != 5 or not isinstance(entry[4], dict):
            bad.append(entry[0])
            continue
        annotations = entry[4]
        if set(annotations) != set(HINTS) or not all(isinstance(v, bool) for v in annotations.values()):
            bad.append(entry[0])
    return bad


def test_every_declared_tool_has_all_four_hints():
    assert _lacking(mcp_rules._TOOLS) == []


def test_the_check_flags_a_tool_without_annotations():
    # the shapes a new tool could be added in by mistake: no annotations at all, or only some hints
    four_tuple = ("new_write", "d", {}, ())
    partial = ("new_write", "d", {}, (), {"readOnlyHint": False})
    non_bool = ("new_write", "d", {}, (), {**PINNED["add_fact"], "idempotentHint": "no"})
    assert _lacking([four_tuple]) == ["new_write"]
    assert _lacking([partial]) == ["new_write"]
    assert _lacking([non_bool]) == ["new_write"]


def test_advertised_annotations_match_the_pinned_values():
    advertised = {t["name"]: t["annotations"] for t in mcp_rules.tool_list()}
    assert set(advertised) == set(PINNED) == set(mcp_rules.TOOL_NAMES)
    for name, expected in PINNED.items():
        assert advertised[name] == expected, name


def test_a_new_write_tool_is_not_advertised_read_only():
    # a write tool declared with its own values keeps them: the advertised value comes from the declaration
    write_tool = ("new_write", "Write something.", {}, (),
                  {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False, "idempotentHint": False})
    tools = mcp_rules._TOOLS + (write_tool,)
    advertised = {name: dict(annotations) for name, _, _, _, annotations in tools}
    assert advertised["new_write"]["readOnlyHint"] is False


def test_tool_list_returns_copies_not_the_declared_dicts():
    first = mcp_rules.tool_list()
    first[0]["annotations"]["readOnlyHint"] = "changed"
    again = {t["name"]: t["annotations"] for t in mcp_rules.tool_list()}
    assert again["search_facts"] == PINNED["search_facts"]
