from collections import defaultdict

from umbod.core.telemetry.genai import Activity, Kind

from .reports import Operation, operation


class OperationLinks:
    def __init__(self, activities: tuple[Activity, ...]) -> None:
        self._spans: dict[str, set[str]] = defaultdict(set)
        self._related: dict[str, set[str]] = defaultdict(set)
        calls: dict[tuple[str, str], list[Activity]] = defaultdict(list)
        for item in activities:
            source = item.evidence
            if not source.instance.strip():
                continue
            labels = dict(item.fact.dimensions)
            if "trace_id" in labels and "span_id" in labels:
                key = source.scoped_id("span", labels["trace_id"], labels["span_id"])
                self._spans[key].add(item.id)
            call = labels.get("gen_ai.tool.call.id")
            if call and isinstance(conversation := item.conversation_id, str):
                calls[conversation, call].append(item)
        for matches in calls.values():
            tools = [item.id for item in matches if item.fact.kind == Kind.EXECUTE_TOOL]
            if len(tools) == 1:
                for item in matches:
                    if item.fact.kind == Kind.PERMISSION:
                        self._related[tools[0]].add(item.id)
                        self._related[item.id].add(tools[0])

    def describe(self, activity: Activity) -> Operation:
        result = operation(activity)
        if result.parent_id is None:
            return result
        matches = self._spans.get(result.parent_id, set())
        parent = next(iter(matches)) if len(matches) == 1 and activity.id not in matches else None
        return result.model_copy(update={"parent_id": parent})

    def related(self, operation_id: str) -> tuple[str, ...]:
        return tuple(sorted(self._related.get(operation_id, ())))
