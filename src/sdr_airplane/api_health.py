"""Rotas: situação do receptor e do sistema."""

import asyncio
from collections.abc import AsyncIterator

from aiohttp import web

from .api_accounts import audit
from .health import HealthMonitor
from .web_base import CONFIG, RADAR, Level, access, error, own_page_only

HEALTH = web.AppKey("health", HealthMonitor)


@access(Level.VIEWER)
async def get_health(request: web.Request) -> web.Response:
    user = request["user"]
    return web.json_response(await asyncio.to_thread(request.app[HEALTH].payload, admin=user.level >= Level.ADMIN))


@access(Level.ADMIN)
@own_page_only
async def restart_receiver(request: web.Request) -> web.Response:
    radar = request.app[RADAR]
    if radar.simulate:
        return error(409, "Não é possível reiniciar o receptor durante a simulação.")
    supervisor = radar.supervisor
    if supervisor is None:
        return error(409, "O receptor não está disponível.")
    if not request.app[HEALTH].restart_allowed():
        return error(429, "Aguarde 10 segundos antes de reiniciar o receptor de novo.")
    await supervisor.restart()
    await audit(request, "reiniciou o receptor")
    return web.Response(status=202)


@access(Level.ADMIN)
async def health_report(request: web.Request) -> web.Response:
    report = (await asyncio.to_thread(request.app[HEALTH].report)).encode()
    await audit(request, "baixou relatório de diagnóstico")
    return web.Response(
        body=report,
        content_type="text/plain",
        charset="utf-8",
        headers={"Content-Disposition": 'attachment; filename="diagnostico-sdr-airplane.txt"'},
    )


def setup(app: web.Application) -> None:
    async def lifecycle(app: web.Application) -> AsyncIterator[None]:
        monitor = app[HEALTH] = HealthMonitor(app[CONFIG], app[RADAR])
        await monitor.start()
        try:
            yield
        finally:
            await monitor.stop()

    app.cleanup_ctx.append(lifecycle)
    app.router.add_get("/api/health", get_health)
    app.router.add_post("/api/receiver/restart", restart_receiver)
    app.router.add_get("/api/health/report", health_report)
