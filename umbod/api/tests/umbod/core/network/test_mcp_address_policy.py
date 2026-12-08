import pytest

from umbod.core.network import McpAddressPolicy


@pytest.mark.parametrize("address", ["10.0.0.2", "172.16.0.2", "192.168.0.2", "100.84.162.113", "fd7a:115c:a1e0::2"])
def test_private_addresses_require_explicit_opt_in(address: str) -> None:
    with pytest.raises(ValueError, match=r"^Nonpublic address$"):
        McpAddressPolicy(require_public_ip=True).validate(address)

    assert McpAddressPolicy(require_public_ip=False).validate(address) == address


@pytest.mark.parametrize(("address", "expected_message"), [
    ("127.0.0.1", "Unsafe MCP address"),
    ("::1", "Unsafe MCP address"),
    ("169.254.169.254", "Unsafe MCP address"),
    ("fe80::1", "Unsafe MCP address"),
    ("100.100.100.200", "Unsafe MCP address"),
    ("fd00:ec2::254", "Unsafe MCP address"),
    ("fd20:ce::254", "Unsafe MCP address"),
    ("0.0.0.0", "Unsafe MCP address"),
    ("224.0.0.1", "Unsafe MCP address"),
    ("::ffff:8.8.8.8", "Unsafe MCP address"),
    ("192.0.2.1", "Nonpublic address"),
])
def test_private_opt_in_still_rejects_unusable_and_metadata_addresses(address: str, expected_message: str) -> None:
    with pytest.raises(ValueError, match=rf"^{expected_message}$"):
        McpAddressPolicy(require_public_ip=False).validate(address)
