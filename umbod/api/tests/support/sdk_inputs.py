from typing import Any

from pydantic import JsonValue


def task_schema() -> dict[str, Any]:
    task = {"$ref": "#/$defs/Task"}
    nullable_task = {"anyOf": [task, {"type": "null"}]}
    return {
        "type": "object",
        "$defs": {
            "Task": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"}, "children": {"type": "array", "items": task},
                    "context": {"type": ["string", "null"]},
                },
                "required": ["name", "children"], "additionalProperties": False,
            },
            "project.Filter": {
                "type": "object", "properties": {"project_id": {"type": "string"}}, "required": ["project_id"],
            },
            "team.Filter": {
                "type": "object", "properties": {"team_id": {"type": "integer"}}, "required": ["team_id"],
            },
        },
        "properties": {
            "root": task, "selected": nullable_task, "previous": nullable_task,
            "request": {"type": "object", "properties": {
                "filters": {"type": "array", "items": {"$ref": "#/$defs/project.Filter"}},
                "team": {"$ref": "#/$defs/team.Filter"},
            }},
        },
        "required": ["root", "selected"], "additionalProperties": False,
    }


def task_arguments() -> dict[str, JsonValue]:
    return {
        "root": {"name": "root", "children": [{"name": "leaf", "children": [], "context": None}]},
        "selected": None,
        "request": {"filters": [{"project_id": "project"}], "team": {"team_id": 1}},
    }


def invalid_tasks() -> tuple[dict[str, JsonValue], ...]:
    valid = task_arguments()
    return (
        {**valid, "root": {"name": "root", "children": [{"children": []}]}},
        {**valid, "root": {"name": "root", "children": [{"name": "leaf", "children": False}]}},
        {**valid, "selected": {"name": 1, "children": []}},
        {**valid, "previous": False},
        {**valid, "request": {"filters": [{"team_id": 1}]}},
        {**valid, "request": {"team": {"project_id": "project"}}},
        {"root": valid["root"]},
    )
