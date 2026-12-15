from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from umbod.core.configuration import (
    ConnectorCurrentConfigurationStore,
    configuration_fields_from_schema,
    masked_configuration_dump,
    save_connector_configuration,
    validate_connector_configuration_input,
)
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.connectors.native.registry import ConnectorDefinitionFilter, ConnectorRegistry
from umbod.rest.connectors.dependencies import (
    get_connector_publishing_store,
)
from umbod.rest.connectors.native.dependencies import (
    ConnectorConfigurationSaveDependencies,
    ConnectorPublicationDependencies,
    get_connector_configuration_save_dependencies,
    get_connector_current_configuration_store,
    get_connector_presentation_service,
    get_connector_publication_dependencies,
    get_connector_registry,
)
from umbod.rest.connectors.native.schemas import (
    ConnectorConfigurationConnectorSummary,
    ConnectorConfigurationPageResponse,
    ConnectorConfigurationSaveRequest,
    ConnectorConfigurationSaveResponse,
    ConnectorConfigurationSchemaResponse,
    ConnectorListResponse,
    ConnectorPublicationResponse,
)
from umbod.rest.connectors.native.service import ConnectorPresentationService


router = APIRouter(prefix="/connectors/catalog", tags=["connectors"])


@router.get("")
async def list_connectors(
    connector_registry: Annotated[ConnectorRegistry, Depends(get_connector_registry)],
    presentation_service: Annotated[
        ConnectorPresentationService, Depends(get_connector_presentation_service)
    ],
) -> ConnectorListResponse:
    return ConnectorListResponse(
        connectors=[
            await presentation_service.list_item(connector_definition.metadata)
            for connector_definition in connector_registry.list_connector_definitions(
                ConnectorDefinitionFilter(availability="available")
            )
        ]
    )


@router.get("/{connector_id}/configuration")
async def get_connector_configuration(
    connector_id: str,
    connector_registry: Annotated[ConnectorRegistry, Depends(get_connector_registry)],
    store: Annotated[
        ConnectorCurrentConfigurationStore,
        Depends(get_connector_current_configuration_store),
    ],
) -> ConnectorConfigurationPageResponse:
    connector_definition = connector_registry.get_connector_definition(
        connector_id, ConnectorDefinitionFilter(availability="available")
    )
    if connector_definition is None:
        raise HTTPException(status_code=404, detail="Connector is not available for configuration")
    current_configuration = await store.get_current_configuration(connector_id)
    masked_configuration = (
        None if current_configuration is None else masked_configuration_dump(current_configuration)
    )
    return ConnectorConfigurationPageResponse(
        connector=ConnectorConfigurationConnectorSummary(
            id=connector_definition.metadata.id,
            display_name=connector_definition.metadata.display_name,
        ),
        schema=ConnectorConfigurationSchemaResponse(
            fields=configuration_fields_from_schema(connector_definition.configuration_schema)
        ),
        configuration=masked_configuration,
    )


@router.post("/{connector_id}/configuration/validations")
async def post_connector_configuration_check(
    connector_id: str,
    save_request: ConnectorConfigurationSaveRequest,
    dependencies: Annotated[
        ConnectorConfigurationSaveDependencies,
        Depends(get_connector_configuration_save_dependencies),
    ],
) -> ConnectorConfigurationCheckResult:
    connector_definition = dependencies.connector_registry.get_connector_definition(
        connector_id, ConnectorDefinitionFilter(availability="available")
    )
    if connector_definition is None:
        raise HTTPException(status_code=404, detail="Connector is not available for configuration")
    try:
        configuration = await validate_connector_configuration_input(
            connector_id=connector_id,
            schema=connector_definition.configuration_schema,
            store=dependencies.store,
            configuration=save_request.configuration,
        )
    except ValidationError as error:
        raise HTTPException(status_code=422, detail=error.errors(include_input=False)) from error
    return dependencies.connector_registry.check_configuration(connector_id, configuration)


@router.put("/{connector_id}/publication", response_model=None)
async def put_connector_publication(
    connector_id: str,
    dependencies: Annotated[
        ConnectorPublicationDependencies, Depends(get_connector_publication_dependencies)
    ],
) -> ConnectorPublicationResponse | JSONResponse:
    if (
        dependencies.connector_registry.get_connector_definition(
            connector_id, ConnectorDefinitionFilter(availability="available")
        )
        is None
    ):
        raise HTTPException(status_code=404, detail="Connector is not available for publication")
    validation_error = await _connector_publication_validation_error(dependencies, connector_id)
    if validation_error is not None:
        return validation_error
    await dependencies.publishing_store.publish_connector(connector_id)
    return ConnectorPublicationResponse(connector_id=connector_id, publication_status="published")


@router.delete("/{connector_id}/publication")
async def delete_connector_publication(
    connector_id: str,
    connector_registry: Annotated[ConnectorRegistry, Depends(get_connector_registry)],
    publishing_store: Annotated[ConnectorPublishingStore, Depends(get_connector_publishing_store)],
) -> ConnectorPublicationResponse:
    if (
        connector_registry.get_connector_definition(
            connector_id, ConnectorDefinitionFilter(availability="available")
        )
        is None
    ):
        raise HTTPException(status_code=404, detail="Connector is not available for publication")
    await publishing_store.unpublish_connector(connector_id)
    return ConnectorPublicationResponse(connector_id=connector_id, publication_status="unpublished")


@router.put(
    "/{connector_id}/configuration",
    response_model=ConnectorConfigurationSaveResponse,
)
async def put_connector_configuration(
    connector_id: str,
    save_request: ConnectorConfigurationSaveRequest,
    dependencies: Annotated[
        ConnectorConfigurationSaveDependencies,
        Depends(get_connector_configuration_save_dependencies),
    ],
) -> ConnectorConfigurationSaveResponse:
    connector_definition = dependencies.connector_registry.get_connector_definition(
        connector_id, ConnectorDefinitionFilter(availability="available")
    )
    if connector_definition is None:
        raise HTTPException(status_code=404, detail="Connector is not available for configuration")
    try:
        configuration = await save_connector_configuration(
            connector_id=connector_id,
            schema=connector_definition.configuration_schema,
            store=dependencies.store,
            configuration=save_request.configuration,
        )
    except ValidationError as error:
        raise HTTPException(status_code=422, detail=error.errors(include_input=False)) from error
    masked_configuration = masked_configuration_dump(configuration)
    return ConnectorConfigurationSaveResponse(
        connector_id=connector_id,
        status="configured",
        configuration=masked_configuration or {},
    )


async def _connector_publication_validation_error(
    dependencies: ConnectorPublicationDependencies, connector_id: str
) -> JSONResponse | None:
    configuration = await dependencies.configuration_store.get_current_configuration(connector_id)
    if configuration is None:
        return JSONResponse(
            status_code=422,
            content={"message": "Connector configuration must be valid before publishing"},
        )
    check_result = dependencies.connector_registry.check_configuration(connector_id, configuration)
    if not check_result.valid:
        return JSONResponse(
            status_code=422,
            content=check_result.model_dump(exclude_none=True),
        )
    return None
