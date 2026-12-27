from fastmcp.tools import ToolResult


class ConnectorToolRecoveryResult(ToolResult):
    @property
    def recovery_guidance(self) -> str:
        return " ".join(item.text for item in self.content if item.type == "text")
