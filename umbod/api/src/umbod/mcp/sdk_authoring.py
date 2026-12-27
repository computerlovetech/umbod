from dataclasses import dataclass
from importlib.resources import files

from fastmcp import FastMCP
from fastmcp.utilities.authorization import AuthCheck


_BASE = "umbod://admin/sdk-connectors"
SDK_AUTHORING_GUIDE_URI = f"{_BASE}/authoring"


@dataclass(frozen=True, slots=True)
class _Reference:
    topic: str
    filename: str
    title: str
    description: str

    @property
    def uri(self) -> str:
        return f"{_BASE}/{self.topic}"

    def read(self) -> str:
        directory = files("umbod_sdk").joinpath("skills", "draft-agent-connector", "references")
        markdown = directory.joinpath(self.filename).read_text(encoding="utf-8")
        for reference in _REFERENCES:
            markdown = markdown.replace(f"]({reference.filename})", f"]({reference.uri})")
        return markdown


_REFERENCES = (
    _Reference("sdk", "sdk-connector.md", "Umbod SDK", "Declare a connector, configuration check and business tools."),
    _Reference("http", "sdk-http.md", "SDK HTTP", "Define operations, credentials, headers and response schemas."),
    _Reference("errors", "sdk-errors.md", "SDK tool failures", "Choose a ToolFailure code and handle uncertain outcomes."),
    _Reference("testing", "sdk-testing.md", "SDK connector testing", "Test offline with fake HTTP responses and verify Monty compatibility."),
    _Reference("examples", "sdk-examples.md", "SDK connector examples", "Adapt complete offline and HTTP connectors."),
)


def register_sdk_authoring_resources(server: FastMCP, authorize: AuthCheck) -> None:
    @server.resource(
        SDK_AUTHORING_GUIDE_URI,
        name="sdk_connector_authoring",
        title="Connector authoring with the Umbod SDK",
        description="Find SDK references, then draft, validate and submit an SDK connector.",
        mime_type="text/markdown",
        auth=authorize,
    )
    def sdk_connector_authoring() -> str:
        guide = files(__package__).joinpath("assets", "sdk-connector-authoring.md").read_text(encoding="utf-8")
        index = "\n".join(f"- [{ref.title}]({ref.uri}) — {ref.description}" for ref in _REFERENCES)
        return guide.replace("## SDK references", f"## SDK references\n\n{index}")

    for reference in _REFERENCES:
        server.resource(
            reference.uri,
            name=f"sdk_connector_{reference.topic}",
            title=reference.title,
            description=reference.description,
            mime_type="text/markdown",
            auth=authorize,
        )(reference.read)
