from pytest import MonkeyPatch

from umbod.config import AppConfig, OperatorSettings, build_app_config


def build_config_from_env(monkeypatch: MonkeyPatch, **env: str) -> AppConfig:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return build_app_config(OperatorSettings(_env_file=None))
