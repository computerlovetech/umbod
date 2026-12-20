from umbod.core.persistence import Database, TransactionMode
from umbod.core.system_settings.provider_exposure import read_exposure_state, save_exposure_state
from umbod.core.tool_exposure import ExposureState, ProviderExposure, ProviderExposureMap


async def seed_provider_exposure(database: Database, policies: ProviderExposureMap) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for key, policy in policies.items():
            current = await read_exposure_state(session, key, "direct")
            if policy != current.policy:
                await save_exposure_state(session, key, ExposureState(revision=current.revision + 1, policy=policy))


def provider_exposure(mode: str, *connector_ids: str) -> ProviderExposureMap:
    policy = {
        "direct": ProviderExposure(mode="direct"),
        "deferred": ProviderExposure(mode="deferred"),
        "codemode": ProviderExposure(mode="code_mode"),
    }[mode]
    return {f"connector:{connector_id}": policy for connector_id in connector_ids}
