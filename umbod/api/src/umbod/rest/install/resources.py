from importlib.metadata import distribution
from importlib.resources import files

from umbod.core.harness_plugins.ports import InstallerSource, PackageResources, ScriptKind


class BundledInstallerSourceReader:
    def read(self, kind: ScriptKind) -> InstallerSource:
        if kind not in {"sh", "ps1"}:
            raise ValueError("Unsupported installer source")
        resource = files("umbod.rest.install").joinpath("assets", "install." + kind)
        with resource.open("rb") as stream:
            content = stream.read(262145)
        if len(content) > 262144:
            raise ValueError("Installer source exceeds the resource limit")
        return InstallerSource(text=content.decode("utf-8"))


class BundledPackageResourceReader:
    def read(self) -> PackageResources:
        resources = distribution("umbod").locate_file("umbod/harness_plugin_resources")

        def read_resource(name: str) -> str:
            with resources.joinpath(name).open("rb") as stream:
                content = stream.read(262145)
            if len(content) > 262144:
                raise ValueError("Plugin resource exceeds the resource limit")
            return content.decode("utf-8")

        return PackageResources(
            run_diagnostics_skill=read_resource("RUN_DIAGNOSTICS_SKILL.md"),
            create_portable_connector_skill=read_resource("CREATE_PORTABLE_CONNECTOR_SKILL.md"),
            license_text=read_resource("LICENSE"),
        )
