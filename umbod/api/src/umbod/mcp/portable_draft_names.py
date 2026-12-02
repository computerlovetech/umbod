CREATE_DRAFT = "portable_connector_create_draft"
SAVE_REVISION = "portable_connector_save_revision"
VALIDATE_REVISION = "portable_connector_validate_revision"
SUBMIT_REVISION = "portable_connector_submit_revision"
LIST_DRAFTS = "portable_connector_list_drafts"
READ_DRAFT = "portable_connector_read_draft"
PORTABLE_DRAFT_CHANGE_TOOL_NAMES = frozenset({CREATE_DRAFT, SAVE_REVISION, VALIDATE_REVISION, SUBMIT_REVISION})
PORTABLE_DRAFT_TOOL_NAMES = PORTABLE_DRAFT_CHANGE_TOOL_NAMES | {LIST_DRAFTS, READ_DRAFT}
