"""Rotas da página, do radar ao vivo e das imagens do mapa."""

import contextlib
import re

from aiohttp import web

from .tiles import TileInvalid, TileUnavailable
from .web_base import CONFIG, RADAR, Level, access, open_events, pause, send_event, still_allowed

HEX = re.compile(r"~?[0-9a-f]{6}")


@access(Level.PUBLIC)
async def index(request: web.Request) -> web.FileResponse:
    headers = {"Cache-Control": "no-cache"}
    if request.get("user") is None:
        # As versões sem login não pediam a conferência dos arquivos. Antes de entrar, descarta os guardados.
        headers["Clear-Site-Data"] = '"cache"'
    return web.FileResponse(request.app[CONFIG].web_dir / "index.html", headers=headers)


@access(Level.VIEWER)
async def api_status(request: web.Request) -> web.Response:
    return web.json_response(request.app[RADAR].status())


@access(Level.VIEWER)
async def api_aircraft(request: web.Request) -> web.Response:
    hex_code = request.match_info["hex"].lower()
    details = await request.app[RADAR].details(hex_code) if HEX.fullmatch(hex_code) else None
    if details is None:
        return web.json_response({"error": "Aeronave desconhecida."}, status=404)
    return web.json_response(details)


@access(Level.VIEWER)
async def api_events(request: web.Request) -> web.StreamResponse:
    radar = request.app[RADAR]
    response = await open_events(request)
    with contextlib.suppress(ConnectionResetError):
        while not radar.closing.is_set() and still_allowed(request):
            await send_event(response, "status", radar.status())
            await send_event(response, "aircraft", radar.aircraft())
            await pause(radar, 1.0)
    return response


@access(Level.VIEWER)
async def tile(request: web.Request) -> web.Response:
    try:
        z, x, y = (int(request.match_info[name]) for name in ("z", "x", "y"))
        result = await request.app[RADAR].tiles.get(z, x, y)
    except (TileInvalid, ValueError):
        return web.Response(status=400, text="Imagem de mapa inválida.")
    except TileUnavailable:
        return web.Response(status=503, text="Imagem de mapa indisponível.", headers={"Cache-Control": "no-store"})
    return web.Response(
        body=result.data,
        content_type="image/png",
        headers={"X-Tile-Source": result.source, "Cache-Control": "max-age=3600"},
    )


def setup(app: web.Application) -> None:
    app.router.add_get("/", index)
    app.router.add_get("/api/events", api_events)
    app.router.add_get("/api/status", api_status)
    app.router.add_get("/api/aircraft/{hex}", api_aircraft)
    app.router.add_get("/tiles/{z}/{x}/{y}.png", tile)
