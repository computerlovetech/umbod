from typing import Any, get_args

from umbod.mcp.administrator import operation_inputs as inputs
from umbod.mcp.administrator import operation_registration as registration
from umbod.mcp.administrator import operation_results as results

_NAMESPACE_INPUTS = {inputs.ListNamespaces, inputs.CreateNamespace, inputs.UpdateNamespace}
_NAMESPACE_RESULTS = {results.NamespaceList, results.NamespaceCreated, results.NamespaceUpdated}


def members(union: Any) -> set[Any]:
    arguments = get_args(union)
    return set(get_args(arguments[0])) if getattr(union, "__metadata__", None) else set(arguments)


def test_operations_without_namespaces_are_the_full_operations_minus_namespaces() -> None:
    assert members(inputs.DiscoverOperationWithoutNamespaces) == members(inputs.DiscoverOperation) - _NAMESPACE_INPUTS
    assert members(inputs.ApplyOperationWithoutNamespaces) == members(inputs.ApplyOperation) - _NAMESPACE_INPUTS
    assert members(results.DiscoverResultWithoutNamespaces) == members(results.DiscoverResult) - _NAMESPACE_RESULTS
    assert members(results.ApplyResultWithoutNamespaces) == members(results.ApplyResult) - _NAMESPACE_RESULTS
    assert _NAMESPACE_INPUTS <= members(inputs.DiscoverOperation) | members(inputs.ApplyOperation)
    assert _NAMESPACE_RESULTS <= members(results.DiscoverResult) | members(results.ApplyResult)


def test_guidance_without_namespaces_keeps_every_other_instruction() -> None:
    for full, reduced in (
        (registration._DISCOVER, registration._DISCOVER_WITHOUT_NAMESPACES),
        (registration._APPLY, registration._APPLY_WITHOUT_NAMESPACES),
    ):
        assert "namespace" in full.lower()
        assert "namespace" not in reduced.lower()
        instructions = [sentence for sentence in full.split(". ")[2:] if "namespace" not in sentence.lower()]
        assert instructions
        for sentence in instructions:
            assert sentence.rstrip(".") in reduced
