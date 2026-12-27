from re import fullmatch
from uuid import UUID

from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name, sdk_tool_label


def test_long_stems_preserve_operation_and_exact_identity_discriminator() -> None:
    operation = "read-" + "x" * 81
    declared = "Example.Product-" * 12
    first = sdk_public_tool_name(UUID(int=1), declared, operation)
    assert fullmatch(r"sdk\.example_produc\.read_x{81}\.[0-9a-f]{16}", first)
    assert len(first) <= 128
    assert first == sdk_public_tool_name(UUID(int=1), declared, operation)
    assert first != sdk_public_tool_name(UUID(int=2), declared, operation)
    assert first != sdk_public_tool_name(UUID(int=1), declared, operation.replace("-", "_"))


def test_catalogue_labels_split_punctuation_and_word_boundaries() -> None:
    assert sdk_tool_label("getItem_by-id") == "Get item by id"
