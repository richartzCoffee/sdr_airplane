"""Rotas das opções, do prazo e do espaço em disco."""

import asyncio
import json
import shutil
import time
from dataclasses import asdict
from typing import Any

from aiohttp import web

from .api_accounts import audit
from .recording_service import RecordingService
from .settings import checked
from .web_base import RADAR, Level, access, error, own_page_only

CHANGING = web.AppKey("settings_lock", asyncio.Lock)
CLOCK_TOLERANCE = 300.0  # diferença aceita entre o radar e o aparelho do admin, em segundos


@access(Level.ADMIN)
async def get_settings(request: web.Request) -> web.Response:
    return web.json_response(asdict(request.app[RADAR].settings.values))


@access(Level.ADMIN)
@own_page_only
async def change_settings(request: web.Request) -> web.Response:
    radar = request.app[RADAR]
    try:
        changes = await read_object(request)
        confirmed = changes.pop("confirm", False)
        if not isinstance(confirmed, bool):
            raise ValueError("A confirmação é inválida.")
        async with request.app[CHANGING]:
            current = radar.settings.values
            wanted = checked(current, changes).retention_days
            shorter = wanted is not None and (current.retention_days is None or wanted < current.retention_days)
            if shorter and await asyncio.to_thread(radar.recording.store.pending):
                # A prévia contaria passagens a menos.
                return error(409, "As gravações antigas ainda estão sendo organizadas. Tente de novo em alguns minutos.")
            if shorter and not confirmed:
                preview = await asyncio.to_thread(radar.recording.retention.preview, wanted)
                text = "Os dados mais antigos que este prazo serão excluídos, sem volta. Confirme."
                return web.json_response({"error": text, "preview": preview}, status=409)
            values = await asyncio.to_thread(lambda: radar.settings.update(**changes))
    except ValueError as reason:
        return error(400, str(reason))
    except OSError:
        return error(500, "Não foi possível gravar as opções no disco.")
    # A posição da antena é o endereço de alguém: fica fora do registro.
    changed = [f"{name} = {value}" for name, value in changes.items() if not name.startswith("antenna")]
    if len(changed) < len(changes):
        changed.append("posição da antena")
    await audit(request, "mudou opções", ", ".join(changed))
    return web.json_response(asdict(values))


@access(Level.ADMIN)
async def preview_retention(request: web.Request) -> web.Response:
    text = request.query.get("days", "")
    if not (text.isascii() and text.isdigit() and len(text) <= 5 and 1 <= int(text) <= 36500):
        return error(400, "O prazo deve ser de 1 a 36500 dias.")
    return web.json_response(await asyncio.to_thread(request.app[RADAR].recording.retention.preview, int(text)))


@access(Level.ADMIN)
async def get_storage(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(storage, request.app[RADAR].recording))


def storage(service: RecordingService) -> dict[str, Any]:
    start, end = service.timeline.span() or (None, None)
    with service.store.connection() as conn:
        passages = conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
        protected = conn.execute("SELECT COUNT(*) FROM passages WHERE protection > ''").fetchone()[0]
    return {
        "bytes": service.path.stat().st_size,
        "free": shutil.disk_usage(service.path.parent).free,
        "start": start,
        "end": end,
        "passages": passages,
        "protected": protected,
        "now": time.time(),  # para o admin conferir a hora do radar
        "clock_ok": service.clock.ok(),
        "problem": service.problem,
        "last_cleanup": service.retention.last,
    }


@access(Level.ADMIN)
@own_page_only
async def confirm_clock(request: web.Request) -> web.Response:
    """O corpo pode ter {"now": segundos}, a hora do aparelho do admin, para impedir um engano."""
    try:
        body = await read_object(request) if request.can_read_body else {}
        if body.keys() - {"now"}:
            raise ValueError("Campo desconhecido.")
        now = body.get("now", time.time())
        if type(now) not in (int, float):
            raise ValueError("A hora é inválida.")
    except ValueError as reason:
        return error(400, str(reason))
    if not abs(now - time.time()) <= CLOCK_TOLERANCE:
        return error(409, "A hora do radar é diferente da hora deste aparelho. Acerte a hora do radar.")
    if not await asyncio.to_thread(request.app[RADAR].recording.clock.confirm):
        return error(409, "A hora do radar está errada. Acerte a hora antes de confirmar.")
    await audit(request, "confirmou a hora do radar")
    return web.Response(status=204)


async def read_object(request: web.Request) -> dict[str, Any]:
    """Corpo JSON. ValueError se não for um objeto."""
    try:
        body = json.loads(await request.text())
    except (ValueError, LookupError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise ValueError("O pedido não é um JSON válido.")
    return body


def setup(app: web.Application) -> None:
    app[CHANGING] = asyncio.Lock()
    app.router.add_get("/api/settings", get_settings)
    app.router.add_patch("/api/settings", change_settings)
    app.router.add_get("/api/retention/preview", preview_retention)
    app.router.add_get("/api/storage", get_storage)
    app.router.add_post("/api/clock/confirm", confirm_clock)
