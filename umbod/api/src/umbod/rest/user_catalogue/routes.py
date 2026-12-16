from typing import Annotated

from fastapi import APIRouter, Depends, Response

from umbod.core.user_catalogue import UserCatalogue, UserCatalogueReader

from .dependencies import get_user_catalogue

router = APIRouter(tags=["user-connectors"])


@router.get("/connectors", response_model=UserCatalogue)
async def list_user_connectors(
    response: Response,
    catalogue: Annotated[UserCatalogueReader, Depends(get_user_catalogue)],
) -> UserCatalogue:
    response.headers["Cache-Control"] = "no-store"
    return await catalogue.read()
