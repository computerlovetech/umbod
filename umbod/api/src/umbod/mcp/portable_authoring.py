from dataclasses import dataclass
from importlib.resources import files

from fastmcp import FastMCP
from fastmcp.utilities.authorization import AuthCheck


_BASE = "umbod://admin/portable-connectors"
PORTABLE_AUTHORING_GUIDE_URI = f"{_BASE}/authoring"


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
    _Reference("sdk", "portable-connector.md", "Portable SDK", "Declare a connector, configuration check and business tools."),
    _Reference("http", "portable-http.md", "Portable HTTP", "Define operations, credentials, headers and response schemas."),
    _Reference("errors", "portable-errors.md", "Portable tool failures", "Choose a ToolFailure code and handle uncertain outcomes."),
    _Reference("testing", "portable-testing.md", "Portable connector testing", "Test offline with fake HTTP responses and verify Monty compatibility."),
    _Reference("examples", "portable-examples.md", "Portable connector examples", "Adapt complete offline and HTTP connectors."),
)


def register_portable_authoring_resources(server: FastMCP, authorize: AuthCheck) -> None:
    @server.resource(
        PORTABLE_AUTHORING_GUIDE_URI,
        name="portable_connector_authoring",
        title="Portable connector authoring with the Umbod SDK",
        description="Find SDK references, then draft, validate and submit a portable connector.",
        mime_type="text/markdown",
        auth=authorize,
    )
    def portable_connector_authoring() -> str:
        guide = files(__package__).joinpath("assets", "portable-connector-authoring.md").read_text(encoding="utf-8")
        index = "\n".join(f"- [{ref.title}]({ref.uri}) — {ref.description}" for ref in _REFERENCES)
        return guide.replace("## SDK references", f"## SDK references\n\n{index}")

    for reference in _REFERENCES:
        server.resource(
            reference.uri,
            name=f"portable_connector_{reference.topic}",
            title=reference.title,
            description=reference.description,
            mime_type="text/markdown",
            auth=authorize,
        )(reference.read)
