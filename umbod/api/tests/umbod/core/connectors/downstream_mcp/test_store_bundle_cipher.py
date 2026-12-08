import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.configuration import PrefixedTestCipher
from tests.support.personal_runtime_cases import create_runtime_case_with_cipher
from tests.umbod.core.connectors.downstream_mcp.test_unit_of_work_contract import _published_prefix_command
from umbod.core.connectors.downstream_mcp.stores import (
    ConnectorIdQuery,
    CredentialFound,
    create_downstream_mcp_stores,
)


class RecordingCipher:
    def __init__(self) -> None:
        self.encrypted: list[str] = []
        self.decrypted: list[str] = []

    def encrypt(self, plaintext: str) -> str:
        ciphertext = plaintext[::-1]
        self.encrypted.append(ciphertext)
        return ciphertext

    def decrypt(self, ciphertext: str) -> str:
        self.decrypted.append(ciphertext)
        return ciphertext[::-1]


@pytest.mark.asyncio
async def test_aggregate_write_and_shared_credential_read_use_injected_cipher() -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        cipher = RecordingCipher()
        stores = await create_downstream_mcp_stores(
            cipher, runtime.database, oauth_application_encryption_available=True,
        )
        command = _published_prefix_command("alpha", "Alpha")
        await stores.unit_of_work.create(command)
        result = await stores.credentials.get(ConnectorIdQuery(connector_id="alpha"))
        assert isinstance(result, CredentialFound)
        assert result.credential == command.credential.credential
        assert len(cipher.encrypted) == 1
        assert cipher.decrypted == cipher.encrypted
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_personal_oauth_grant_is_acquired_using_the_injected_cipher() -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        case = await create_runtime_case_with_cipher(runtime.database, PrefixedTestCipher())

        target = await case.store.resolve(case.query)

        assert target.access_token == case.grant.access_token
    finally:
        await runtime.shutdown()
