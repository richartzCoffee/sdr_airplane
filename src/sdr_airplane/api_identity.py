"""API das correções locais de identificação."""

import asyncio
from collections.abc import AsyncIterator

from aiohttp import web

from .api_accounts import audit
from .identity import IdentityStore
from .web_base import CONFIG, RADAR, Level, access, error, own_page_only

IDENTITY = web.AppKey("identity", IdentityStore)


async def _body(request: web.Request) -> dict[str, str | None] | None:
    try:
        data = await request.json()
    except (ValueError, web.HTTPException):
        return None
    if not isinstance(data, dict) or not data or data.keys() - {"registration", "kind", "agency"}:
        return None
    return data if all(value is None or isinstance(value, str) for value in data.values()) else None


@access(Level.ADMIN)
async def list_identity(request: web.Request) -> web.Response:
    records = await asyncio.to_thread(request.app[IDENTITY].all)
    return web.json_response({"identities": [record.to_dict() for record in records]})


@access(Level.ADMIN)
@own_page_only
async def put_identity(request: web.Request) -> web.Response:
    data = await _body(request)
    if data is None:
        return error(400, "Dados de correção inválidos.")
    try:
        await asyncio.to_thread(request.app[IDENTITY].put, request.match_info["hex"], data)
    except ValueError as exc:
        return error(400, str(exc))
    await audit(request, "corrigiu identificação", request.match_info["hex"].lower())
    return web.Response(status=204)


@access(Level.ADMIN)
@own_page_only
async def delete_identity(request: web.Request) -> web.Response:
    found = await asyncio.to_thread(request.app[IDENTITY].delete, request.match_info["hex"])
    if not found:
        return error(404, "Correção inexistente.")
    await audit(request, "desfez correção de identificação", request.match_info["hex"].lower())
    return web.Response(status=204)


async def _identity_context(app: web.Application) -> AsyncIterator[None]:
    store = await asyncio.to_thread(IdentityStore, app[CONFIG].data_dir / "identity.sqlite")
    app[IDENTITY] = store
    app[RADAR].enrich.set_identity(store)
    try:
        yield
    finally:
        app[RADAR].enrich.set_identity(None)
        await asyncio.to_thread(store.close)


def setup(app: web.Application) -> None:
    app.cleanup_ctx.append(_identity_context)
    app.router.add_get("/api/identity", list_identity)
    app.router.add_put("/api/identity/{hex}", put_identity)
    app.router.add_delete("/api/identity/{hex}", delete_identity)
