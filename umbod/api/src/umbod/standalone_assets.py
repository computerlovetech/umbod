from pathlib import Path


def standalone_asset(packaged: Path) -> Path:
    if packaged.is_file():
        return packaged
    assets = packaged.parent.parent
    package = assets.parent.parent
    api = package.parent.parent
    if package == api / "src/umbod" and (api / "pyproject.toml").is_file():
        return api.parent / "frontend/build" / packaged.relative_to(assets)
    return packaged
