from .connector_configuration.models import AdministratorPrincipal


class AdministratorAccessDenied(PermissionError):
    pass


class AdministratorAccess:
    def __init__(self, required_membership: str) -> None:
        if not required_membership.strip():
            raise ValueError("Administrator membership must not be blank")
        self._required_membership = required_membership

    def require(self, principal: AdministratorPrincipal) -> None:
        if self._required_membership not in principal.memberships:
            raise AdministratorAccessDenied()
