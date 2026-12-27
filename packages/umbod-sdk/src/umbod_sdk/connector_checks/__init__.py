from umbod_sdk.connector_checks.checker import ConnectorProjectChecker
from umbod_sdk.connector_checks.compatibility import SdkReleaseMetadataReader
from umbod_sdk.connector_checks.readers import FileProjectReader
from umbod_sdk.connector_checks.registry import RegistrySdkReleaseMetadataReader
from umbod_sdk.connector_checks.registry_transport import HttpRegistryTransport


def create_checker() -> ConnectorProjectChecker:
    return ConnectorProjectChecker(FileProjectReader())


def create_release_reader() -> SdkReleaseMetadataReader:
    return RegistrySdkReleaseMetadataReader(HttpRegistryTransport())
