from unittest.mock import create_autospec

import pytest
from pydantic import ValidationError

from umbod.core.filesystem.uploads import UploadService
from umbod.rest.filesystem.deps import get_filesystem_uploads
from umbod.rest.filesystem.models import BeginUploadRequest, SameOriginAuthorization, SingleUploadTransfer

from .http_support import FilesystemHttp
from .test_content import begin_typed_upload, upload_path as upload_path


@pytest.mark.parametrize("content_type", ["", "\r\n", "text/plain\r\nX-Injected: yes", " text/plain", "text/plain ", "text", "text/", "text/😀", "text/plain\x00"])
def test_begin_rejects_content_types_that_cannot_form_usable_headers(content_type: str) -> None:
    with pytest.raises(ValidationError) as rejected:
        BeginUploadRequest.model_validate({
            "name": "invalid", "size_bytes": 1, "metadata": {"content_type": content_type, "attributes": {}},
        })
    assert all(error["loc"][0] == "metadata" for error in rejected.value.errors())


@pytest.mark.parametrize("content_type", ["text", "text/plain\r\nX-Injected: yes"])
def test_invalid_content_type_returns_422_before_upload_admission(
    filesystem_http: FilesystemHttp, upload_path: str, content_type: str,
) -> None:
    uploads = create_autospec(UploadService, instance=True)

    def provide() -> UploadService:
        return uploads

    filesystem_http.app.dependency_overrides[get_filesystem_uploads] = provide
    response = begin_typed_upload(filesystem_http.client, upload_path, "invalid", b"x", content_type)
    assert response.status_code == 422
    uploads.begin_transfer.assert_not_called()


@pytest.mark.parametrize("headers", [
    {"Content-Type": "application/octet-stream", "X-Receiver-Checksum": "checksum", "x-provider-option": "custom"},
    {"Content-Type": "text/plain; charset=utf-8"},
])
def test_single_transfer_supports_valid_custom_receiver_headers(headers: dict[str, str]) -> None:
    transfer = SingleUploadTransfer(
        url="/uploads/content", headers=headers, authorization=SameOriginAuthorization(),
    )
    assert transfer.headers == headers


@pytest.mark.parametrize("headers", [
    {"": "value"}, {"Invalid Header": "value"}, {"X-Injected\r\n": "value"}, {"😀": "value"},
    {"X-Receiver": "value\r\nInjected: yes"}, {"X-Receiver": "value\n"}, {"X-Receiver": "\x00"},
])
def test_single_transfer_rejects_invalid_header_names_and_values(headers: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        SingleUploadTransfer(url="/uploads/content", headers=headers, authorization=SameOriginAuthorization())
