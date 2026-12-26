"""Monta a aplicação web."""

from collections.abc import AsyncIterator

import aiohttp
from aiohttp import web

from . import (
    api_accounts, api_alerts, api_health, api_identity, api_live, api_passages, api_recordings, api_settings,
)  # fmt: skip
from .config import Config
from .radar import Radar
from .web_base import (
    ANY_ADDRESS, CONFIG, RADAR, TAILSCALE, is_local, is_own_name, local_network_only,
)  # fmt: skip

__all__ = ["ANY_ADDRESS", "TAILSCALE", "create_app", "is_local", "is_own_name"]

# Cada módulo registra as suas rotas com setup(app).
MODULES = (
    api_accounts, api_live, api_recordings, api_passages, api_settings, api_identity, api_alerts, api_health,
)  # fmt: skip


# Uma segunda barreira: mesmo que um texto do rádio virasse HTML, nenhum script dele rodaria,
# e outro site não consegue mostrar o radar dentro da própria página.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob: https:; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    # O navegador confere cada arquivo: depois de atualizar, não mistura a página antiga com o servidor novo.
    "Cache-Control": "no-cache",
}


async def _protect(_request: web.Request, response: web.StreamResponse) -> None:
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)


def create_app(config: Config, *, simulate: bool = False) -> web.Application:
    app = web.Application(middlewares=[local_network_only, api_accounts.authenticate])
    app[CONFIG] = config

    async def lifecycle(app: web.Application) -> AsyncIterator[None]:
        timeout = aiohttp.ClientTimeout(total=300, connect=10, sock_read=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            radar = app[RADAR] = Radar(config, session, simulate)
            try:
                await radar.start()
                yield
            finally:
                await radar.stop()

    async def on_shutdown(app: web.Application) -> None:
        app[RADAR].closing.set()

    app.cleanup_ctx.append(lifecycle)
    app.on_shutdown.append(on_shutdown)
    app.on_response_prepare.append(_protect)
    app.router.add_static("/static/", config.web_dir)
    for module in MODULES:
        module.setup(app)
    return app
