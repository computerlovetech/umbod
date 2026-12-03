import pytest

from umbod.core.network import McpAddressPolicy


@pytest.mark.parametrize("address", ["10.0.0.2", "172.16.0.2", "192.168.0.2", "100.84.162.113", "fd7a:115c:a1e0::2"])
def test_private_addresses_require_explicit_opt_in(address: str) -> None:
    with pytest.raises(ValueError):
        McpAddressPolicy(require_public_ip=True).validate(address)

    assert McpAddressPolicy(require_public_ip=False).validate(address) == address


@pytest.mark.parametrize("address", [
    "127.0.0.1", "::1", "169.254.169.254", "fe80::1", "100.100.100.200",
    "fd00:ec2::254", "fd20:ce::254", "0.0.0.0", "224.0.0.1",
    "::ffff:8.8.8.8", "192.0.2.1",
])
def test_private_opt_in_still_rejects_unusable_and_metadata_addresses(address: str) -> None:
    with pytest.raises(ValueError):
        McpAddressPolicy(require_public_ip=False).validate(address)
