from collections.abc import Callable, Mapping
from contextvars import ContextVar

from fastapi import APIRouter, FastAPI
from starlette.types import Receive, Scope, Send


type Dependency = Callable[..., object]


class _RouteBindings:
    def __init__(self) -> None:
        self.current = ContextVar[FastAPI]("test_route_application")

    @property
    def dependency_overrides(self) -> Mapping[Dependency, Dependency]:
        return self.current.get().dependency_overrides


class _BoundApplication(FastAPI):
    def __init__(self, router: APIRouter, bindings: _RouteBindings) -> None:
        super().__init__(routes=list(router.routes), lifespan=router.lifespan_context, openapi_url=None)
        self._bindings = bindings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with self._bindings.current.set(self):
            await super().__call__(scope, receive, send)


class FastApiTestApplicationFactory:
    def __init__(self, *routers: APIRouter, reuse_routes: bool) -> None:
        self._routers = routers
        self._bindings = _RouteBindings()
        self._compiled = APIRouter(dependency_overrides_provider=self._bindings) if reuse_routes else None
        if self._compiled is not None:
            for router in routers:
                self._compiled.include_router(router)

    def create(self) -> FastAPI:
        if self._compiled is not None:
            return _BoundApplication(self._compiled, self._bindings)
        app = FastAPI(openapi_url=None)
        for router in self._routers:
            app.include_router(router)
        return app
