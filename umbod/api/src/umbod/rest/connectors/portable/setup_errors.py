from fastapi import HTTPException


def invalid_setup_request() -> HTTPException:
    return HTTPException(422, detail={"code": "invalid_connector_setup_request"})


def setup_not_found() -> HTTPException:
    return HTTPException(404, detail={"code": "connector_setup_not_found"})


def setup_unavailable() -> HTTPException:
    return HTTPException(503, detail={"code": "connector_setup_unavailable"})


def setup_write_unconfirmed() -> HTTPException:
    return HTTPException(503, detail={"code": "connector_setup_write_unconfirmed"})
