"""Rotas das gravações e da reprodução."""

import asyncio
import contextlib
import time
from typing import NamedTuple

from aiohttp import web

from .api_accounts import audit
from .recording import ProtectedError, Replay, Timeline
from .recording_service import CannotRecord
from .web_base import (
    RADAR, Level, access, error, number, open_events, own_page_only, pause, send_event, still_allowed,
)  # fmt: skip

MAX_SPEED = 120.0


@access(Level.RESEARCH)
async def list_recordings(request: web.Request) -> web.Response:
    return web.json_response({"recordings": await asyncio.to_thread(request.app[RADAR].recording.store.list)})


@access(Level.ADMIN)
@own_page_only
async def start_recording(request: web.Request) -> web.Response:
    try:
        return web.json_response({"id": await request.app[RADAR].recording.begin()}, status=201)
    except CannotRecord as reason:
        return error(409, str(reason))
    except RuntimeError:
        return error(409, "Já existe uma gravação ativa.")


@access(Level.ADMIN)
@own_page_only
async def stop_recording(request: web.Request) -> web.Response:
    if request.app[RADAR].settings.values.record_always:
        return error(409, "A gravação é contínua. Para encerrar, desligue a opção de gravar sempre.")
    return web.json_response({"stopped": await request.app[RADAR].recording.end()})


@access(Level.ADMIN)
@own_page_only
async def delete_recording(request: web.Request) -> web.Response:
    try:
        found = await asyncio.to_thread(request.app[RADAR].recording.store.delete, int(request.match_info["id"]))
    except ValueError:
        return error(409, "Encerre a gravação antes de excluir.")
    except ProtectedError as reason:
        text = "Esta gravação tem passagens marcadas para não excluir. Desfaça a proteção antes."
        return web.json_response({"error": text, "protected": reason.count}, status=409)
    if not found:
        return error(404, "Gravação inexistente.")
    await audit(request, "excluiu gravação", f"número {request.match_info['id']}")
    return web.Response(status=204)


class Playback(NamedTuple):
    """Reprodução pedida. `at` já está limitado ao intervalo gravado."""

    player: Replay | Timeline
    id: int | None  # None: linha do tempo com todas as gravações
    start: float
    end: float
    at: float


async def open_replay(request: web.Request) -> Playback:
    recording_id = int(request.match_info["id"])
    try:
        replay = await asyncio.to_thread(Replay, request.app[RADAR].recording.store, recording_id)
    except KeyError:
        raise web.HTTPNotFound(text="Gravação inexistente.") from None
    return playback(request, replay, recording_id, replay.start, replay.end)


async def open_timeline(request: web.Request) -> Playback:
    # Uma por pedido, como em Replay: cada pessoa vê um instante diferente.
    timeline = Timeline(request.app[RADAR].recording.store)
    span = await asyncio.to_thread(timeline.span)
    if span is None:
        raise web.HTTPNotFound(text="Nada foi gravado.")
    return playback(request, timeline, None, *span)


def playback(request: web.Request, player: Replay | Timeline, id: int | None, start: float, end: float) -> Playback:
    return Playback(player, id, start, end, min(max(number(request, "at", start), start), end))


async def send_playback(request: web.Request, play: Playback) -> web.StreamResponse:
    radar = request.app[RADAR]
    speed = number(request, "speed", 1.0)
    if not 0 <= speed <= MAX_SPEED:
        raise web.HTTPBadRequest(text="Parâmetro inválido: speed")
    response = await open_events(request)
    began = time.monotonic()
    # KeyError: a gravação foi excluída durante a reprodução.
    with contextlib.suppress(ConnectionResetError, KeyError):
        while not radar.closing.is_set() and still_allowed(request):
            at = min(play.at + (time.monotonic() - began) * speed, play.end)
            ended = speed > 0 and at >= play.end
            planes = await asyncio.to_thread(play.player.frame, at)
            await send_event(response, "status", radar.status())
            position = {"id": play.id, "at": at, "start": play.start, "end": play.end}
            await send_event(response, "replay", {**position, "speed": speed, "ended": ended})
            await send_event(response, "aircraft", radar.present(at, planes))
            if ended:
                break
            # Quadros mais frequentes deixam a reprodução acelerada mais suave.
            await pause(radar, 0.25 if speed > 1 else 1.0)
    return response


async def send_aircraft(request: web.Request, play: Playback) -> web.Response:
    hex_code = request.match_info["hex"].lower()
    planes = await asyncio.to_thread(play.player.frame, play.at)
    trail = await asyncio.to_thread(play.player.trail, hex_code, play.at)
    details = await request.app[RADAR].describe(hex_code, planes, trail)
    return web.json_response(details) if details else error(404, "Aeronave ausente neste instante.")


@access(Level.RESEARCH)
async def replay_events(request: web.Request) -> web.StreamResponse:
    return await send_playback(request, await open_replay(request))


@access(Level.RESEARCH)
async def replay_aircraft(request: web.Request) -> web.Response:
    return await send_aircraft(request, await open_replay(request))


@access(Level.RESEARCH)
async def timeline_span(request: web.Request) -> web.Response:
    start, end = await asyncio.to_thread(request.app[RADAR].recording.timeline.span) or (None, None)
    return web.json_response({"start": start, "end": end})


@access(Level.RESEARCH)
async def timeline_events(request: web.Request) -> web.StreamResponse:
    return await send_playback(request, await open_timeline(request))


@access(Level.RESEARCH)
async def timeline_aircraft(request: web.Request) -> web.Response:
    return await send_aircraft(request, await open_timeline(request))


def setup(app: web.Application) -> None:
    app.router.add_get("/api/recordings", list_recordings)
    app.router.add_post("/api/recordings", start_recording)
    app.router.add_post("/api/recordings/stop", stop_recording)
    app.router.add_delete(r"/api/recordings/{id:\d{1,15}}", delete_recording)
    app.router.add_get(r"/api/replay/{id:\d{1,15}}/events", replay_events)
    app.router.add_get(r"/api/replay/{id:\d{1,15}}/aircraft/{hex}", replay_aircraft)
    app.router.add_get("/api/timeline", timeline_span)
    app.router.add_get("/api/timeline/events", timeline_events)
    app.router.add_get("/api/timeline/aircraft/{hex}", timeline_aircraft)
