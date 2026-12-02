from dataclasses import dataclass
from ipaddress import ip_address, ip_network

from .adapters import validate_public_address


_PRIVATE_MCP_NETWORKS = tuple(ip_network(value) for value in (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "fc00::/7",
))
_METADATA_ADDRESSES = frozenset(ip_address(value) for value in (
    "100.100.100.200",
    "fd00:ec2::254",
    "fd20:ce::254",
))


@dataclass(frozen=True)
class McpAddressPolicy:
    require_public_ip: bool

    def validate(self, literal: str) -> str:
        address = ip_address(literal)
        if (
            address in _METADATA_ADDRESSES
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
            or getattr(address, "ipv4_mapped", None) is not None
            or "%" in literal
        ):
            raise ValueError("Unsafe MCP address")
        if not self.require_public_ip and any(address in network for network in _PRIVATE_MCP_NETWORKS):
            return literal
        return validate_public_address(literal)
