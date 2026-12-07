class DownstreamConnectorNotFoundError(KeyError):
    pass


class DownstreamConnectorConflictError(ValueError):
    pass


class DownstreamPublicPathConflictError(DownstreamConnectorConflictError):
    pass


class DownstreamConnectorUnavailableError(DownstreamConnectorConflictError):
    pass


class DiscoveryDefinitionMissingError(DownstreamConnectorUnavailableError):
    pass


class PersonalDiscoveryUnavailableError(DownstreamConnectorUnavailableError):
    pass


class ObsoleteDownstreamCatalogError(DownstreamConnectorUnavailableError):
    pass


class DiscoveryResultConnectorMismatchError(ValueError):
    pass


class DownstreamCredentialMissingError(ValueError):
    pass
