"""Rotas da pesquisa, proteção e exportação de passagens."""

from __future__ import annotations

import asyncio
import json
import math
from dataclasses import asdict
from typing import Any

from aiohttp import web

from .passages import PassageQuery
from .web_base import RADAR, Level, access, error, own_page_only


def _invalid(name: str) -> web.Response:
    return error(400, f"Parâmetro inválido: {name}.")


def _number(request: web.Request, name: str) -> float | None:
    value = request.query.get(name)
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except ValueError:
        raise ValueError(name) from None
    if not math.isfinite(number):
        raise ValueError(name)
    return number


def _limit(request: web.Request) -> int:
    value = request.query.get("limit", "50")
    try:
        limit = int(value)
    except ValueError:
        raise ValueError("limit") from None
    if not 1 <= limit <= 200:
        raise ValueError("limit")
    return limit


def _bbox(request: web.Request) -> tuple[float, float, float, float] | None:
    value = request.query.get("bbox")
    if value is None or value == "":
        return None
    try:
        bbox = tuple(float(part) for part in value.split(","))
    except ValueError:
        raise ValueError("bbox") from None
    if len(bbox) != 4 or not all(math.isfinite(part) for part in bbox):
        raise ValueError("bbox")
    south, west, north, east = bbox
    if not -90 <= south <= north <= 90 or not -180 <= west <= 180 or not -180 <= east <= 180:
        raise ValueError("bbox")
    return bbox


def _query(request: web.Request) -> PassageQuery:
    try:
        start = _number(request, "from")
        end = _number(request, "to")
        min_alt = _number(request, "min_alt")
        max_alt = _number(request, "max_alt")
        if start is not None and end is not None and start > end:
            raise ValueError("from")
        if min_alt is not None and max_alt is not None and min_alt > max_alt:
            raise ValueError("min_alt")
        protected = request.query.get("protected")
        if protected not in (None, "", "0", "1"):
            raise ValueError("protected")
        return PassageQuery(
            request.query.get("q") or None,
            start=start,
            end=end,
            type=request.query.get("type") or None,
            kind=request.query.get("kind") or None,
            agency=request.query.get("agency") or None,
            min_alt=min_alt,
            max_alt=max_alt,
            bbox=_bbox(request),
            protected=protected == "1",
            limit=_limit(request),
            cursor=request.query.get("cursor") or None,
        )
    except ValueError as exc:
        raise web.HTTPBadRequest(text=exc.args[0]) from None


def _user_name(request: web.Request) -> str:
    user = request.get("user")
    if user is None:
        return ""
    return str(getattr(user, "name", user.get("name", "") if isinstance(user, dict) else ""))


def _admin(request: web.Request) -> bool:
    user = request.get("user")
    if user is None:
        return False
    return int(getattr(user, "level", user.get("level", 0) if isinstance(user, dict) else 0)) >= int(Level.ADMIN)


async def _details(request: web.Request, passage: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    radar = request.app[RADAR]
    if radar.simulate:
        info = radar.enrich.lookup_local(passage["hex"], passage["flight"])
        route = None
    else:
        info, route = await radar.enrich.details(passage["hex"], passage["flight"])
    return (asdict(info) if info else None, asdict(route) if route else None)


@access(Level.RESEARCH)
async def list_passages(request: web.Request) -> web.Response:
    try:
        query = _query(request)
        passages, cursor = await asyncio.to_thread(request.app[RADAR].recording.index.search, query)
    except web.HTTPBadRequest as exc:
        return _invalid(str(exc.text))
    except ValueError as exc:
        return error(400, str(exc))
    return web.json_response({"passages": passages, "next": cursor})


@access(Level.RESEARCH)
async def passage_details(request: web.Request) -> web.Response:
    passage_id = int(request.match_info["id"])
    index = request.app[RADAR].recording.index
    passage = await asyncio.to_thread(index.get, passage_id)
    if passage is None:
        return error(404, "Passagem inexistente.")
    # PT-11 fornece este tipo e a linha do tempo; o import tardio também mantém
    # este módulo importável enquanto os pacotes são integrados em paralelo.
    from .recording import TrackPoint

    points: list[TrackPoint] = await asyncio.to_thread(
        request.app[RADAR].recording.timeline.points, passage["hex"], passage["start"], passage["end"]
    )
    info, route = await _details(request, passage)
    return web.json_response(
        {"passage": passage, "points": [asdict(point) for point in points], "info": info, "route": route}
    )


async def _protection_body(request: web.Request) -> str | None:
    try:
        body = await request.json()
    except (json.JSONDecodeError, web.HTTPException, ValueError):
        return None
    if not isinstance(body, dict) or set(body) != {"scope"} or body["scope"] not in ("track", "airspace"):
        return None
    return body["scope"]


@access(Level.RESEARCH)
@own_page_only
async def set_protection(request: web.Request) -> web.Response:
    scope = await _protection_body(request)
    if scope is None:
        return error(400, "Corpo inválido.")
    return await _protect(request, scope)


@access(Level.RESEARCH)
@own_page_only
async def remove_protection(request: web.Request) -> web.Response:
    return await _protect(request, None)


async def _protect(request: web.Request, scope: str | None) -> web.Response:
    index = request.app[RADAR].recording.index
    passage_id = int(request.match_info["id"])
    # Mudar a marca de outra pessoa também a tiraria dela: vale a mesma regra de desfazer.
    if await asyncio.to_thread(index.protect, passage_id, scope, _user_name(request), any_owner=_admin(request)):
        return web.Response(status=204)
    if await asyncio.to_thread(index.get, passage_id) is None:
        return error(404, "Passagem inexistente.")
    return error(403, "Só quem marcou ou um admin pode mudar esta proteção.")


def _export_ids(request: web.Request) -> list[int]:
    raw = request.query.get("ids", "")
    try:
        values = [int(part) for part in raw.split(",")]
    except ValueError:
        raise ValueError("ids") from None
    if not 1 <= len(values) <= 10 or any(not 0 < value < 2**63 for value in values) or len(set(values)) != len(values):
        raise ValueError("ids")
    return values


@access(Level.RESEARCH)
async def export_passages(request: web.Request) -> web.Response:
    try:
        ids = _export_ids(request)
    except ValueError as exc:
        return _invalid(str(exc))
    format_ = request.query.get("format", "")
    if format_ not in ("csv", "geojson", "kml"):
        return _invalid("format")
    # Os dois tipos são de PT-11/PT-12-export. Só são carregados quando esta rota
    # for usada, pois ambos os módulos são entregues por outros pacotes.
    from .export import Track, export
    from .recording import TrackPoint

    radar = request.app[RADAR]
    index = radar.recording.index
    tracks: list[Track] = []
    for passage_id in ids:
        passage = await asyncio.to_thread(index.get, passage_id)
        if passage is None:
            return error(404, "Passagem inexistente.")
        points: list[TrackPoint] = await asyncio.to_thread(
            radar.recording.timeline.points, passage["hex"], passage["start"], passage["end"]
        )
        # export.py recebe os dataclasses, não suas versões para JSON.
        if radar.simulate:
            info = radar.enrich.lookup_local(passage["hex"], passage["flight"])
            route = None
        else:
            info, route = await radar.enrich.details(passage["hex"], passage["flight"])
        tracks.append(Track(passage, points, info, route))
    try:
        data, mime, extension = await asyncio.to_thread(export, format_, tracks)
    except ValueError:
        return _invalid("format")
    return web.Response(
        body=data,
        content_type=mime,
        headers={"Content-Disposition": f'attachment; filename="passagens.{extension}"'},
    )


def setup(app: web.Application) -> None:
    app.router.add_get("/api/passages", list_passages)
    app.router.add_get("/api/passages/export", export_passages)
    app.router.add_get(r"/api/passages/{id:\d{1,15}}", passage_details)
    app.router.add_put(r"/api/passages/{id:\d{1,15}}/protection", set_protection)
    app.router.add_delete(r"/api/passages/{id:\d{1,15}}/protection", remove_protection)
