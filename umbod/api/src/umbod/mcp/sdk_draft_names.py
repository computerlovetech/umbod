CREATE_DRAFT = "sdk_connector_create_draft"
SAVE_REVISION = "sdk_connector_save_revision"
VALIDATE_REVISION = "sdk_connector_validate_revision"
SUBMIT_REVISION = "sdk_connector_submit_revision"
LIST_DRAFTS = "sdk_connector_list_drafts"
READ_DRAFT = "sdk_connector_read_draft"
SDK_DRAFT_CHANGE_TOOL_NAMES = frozenset({CREATE_DRAFT, SAVE_REVISION, VALIDATE_REVISION, SUBMIT_REVISION})
SDK_DRAFT_TOOL_NAMES = SDK_DRAFT_CHANGE_TOOL_NAMES | {LIST_DRAFTS, READ_DRAFT}
