"""The descriptions given to the LLM must match the real functions."""

import inspect
import json

import pytest

from src.agents import tools
from src.agents.tool_definitions import TOOL_DEFINITIONS


def test_all_four_tools_are_described():
    assert [d["name"] for d in TOOL_DEFINITIONS] == [
        "get_dataset_overview", "get_service_metrics", "get_top_templates", "search_logs"]
    json.dumps(TOOL_DEFINITIONS)


@pytest.mark.parametrize("definition", TOOL_DEFINITIONS, ids=lambda d: d["name"])
def test_definition_matches_function(definition):
    parameters = inspect.signature(getattr(tools, definition["name"])).parameters
    schema = definition["input_schema"]
    assert set(schema["properties"]) == set(parameters)
    assert set(schema["required"]) == {
        name for name, p in parameters.items() if p.default is inspect.Parameter.empty}
    # Defaults stated in the descriptions must be the real ones.
    for name, spec in schema["properties"].items():
        if "(default " in spec["description"]:
            assert f"(default {parameters[name].default})" in spec["description"]
    if "limit" in schema["properties"]:
        assert schema["properties"]["limit"]["maximum"] == tools.MAX_ROWS
