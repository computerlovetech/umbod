from fastapi import FastAPI
from uvicorn import Config, Server
from uvicorn.supervisors import ChangeReload, Multiprocess

from umbod.config.telemetry import load_telemetry_app_config
from umbod.hosting.listener_sockets import bind_telemetry_sockets
from umbod.infrastructure import create_telemetry_app
from umbod.logging import configure_logging


def create_app() -> FastAPI:
    settings = load_telemetry_app_config(".env")
    configure_logging(settings.runtime.app_name, settings.runtime.log_level)
    return create_telemetry_app(settings)


def run_telemetry_server(*, host: str, port: int, reload: bool, log_level: str) -> None:
    config = Config(
        "umbod.hosting.telemetry_service:create_app",
        host=host,
        port=port,
        reload=reload,
        log_level=log_level,
        log_config=None,
        factory=True,
    )
    server = Server(config)
    supervised = config.should_reload or config.workers > 1
    with bind_telemetry_sockets(host, port, supervised=supervised) as sockets:
        try:
            if config.should_reload:
                ChangeReload(config, target=server.run, sockets=sockets).run()
            elif config.workers > 1:
                Multiprocess(config, target=server.run, sockets=sockets).run()
            else:
                server.run(sockets=sockets)
        except KeyboardInterrupt:
            return
    if not server.started and not config.should_reload and config.workers == 1:
        raise SystemExit(3)
