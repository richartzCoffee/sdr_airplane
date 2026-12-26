"""Rotas: regras de alerta e avisos."""

import asyncio
import json
import logging
import sqlite3
import time
from collections.abc import AsyncIterator, Callable
from functools import wraps
from pathlib import Path
from typing import Any

from aiohttp import web

from .accounts import Accounts, User
from .alerts import AlertError, Alerts
from .api_accounts import ACCOUNTS
from .models import Aircraft
from .radar import Radar
from .web_base import CONFIG, RADAR, Handler, Level, access, error, own_page_only, still_allowed

log = logging.getLogger(__name__)

EVERY = 1.0
RETRY_AFTER = 30.0  # se o banco não abrir
MAX_LIMIT = 1000


class AlertService:
    """Avalia as regras ao vivo. Uma falha aqui nunca sai para o radar."""

    def __init__(self, path: Path, radar: Radar, accounts: Accounts) -> None:
        self.alerts: Alerts | None = None  # None: o banco não abriu
        self._path = path
        self._radar = radar
        self._accounts = accounts
        self._failure = ""
        self._retry_at = float("-inf")

    async def run(self) -> None:
        while True:
            await self.step()
            await asyncio.sleep(EVERY)

    async def step(self) -> None:
        try:
            if self.alerts is None and time.monotonic() >= self._retry_at:
                self._retry_at = time.monotonic() + RETRY_AFTER
                await asyncio.to_thread(self._open)
            if self.alerts is None:
                return
            if not self.alerts.idle:
                await asyncio.to_thread(self._check, self.alerts, self._radar.state.snapshot())
            self._failure = ""
        except Exception as problem:
            if str(problem) != self._failure:
                log.exception("Falha nos alertas")
            self._failure = str(problem)

    def _open(self) -> None:
        self.alerts = Alerts(self._path, simulated=self._radar.simulate)

    def _check(self, alerts: Alerts, planes: list[Aircraft]) -> None:
        planes = [self._radar.identify(plane) for plane in planes]
        levels = {user["id"]: user["level"] if user["active"] else 0 for user in self._accounts.users()}
        alerts.check(planes, levels, self.antenna, clock_ok=self._radar.recording.clock.ok())

    @property
    def antenna(self) -> tuple[float, float] | None:
        values = self._radar.settings.values
        return None if values.antenna_lat is None else (values.antenna_lat, values.antenna_lon)

    def close(self) -> None:
        if self.alerts is not None:
            self.alerts.close()


SERVICE = web.AppKey("alerts", AlertService)


def _refusals(handler: Handler) -> Handler:
    @wraps(handler)
    async def checked(request: web.Request) -> web.StreamResponse:
        try:
            return await handler(request)
        except AlertError as refused:
            return error(refused.status, str(refused))
        except (OSError, sqlite3.Error):
            log.exception("Falha no banco dos alertas")
            return error(503, "Os alertas não estão disponíveis agora. Tente de novo em instantes.")

    return checked


async def _call(request: web.Request, method: Callable[..., Any], *args: Any, **options: Any) -> Any:
    """Chama um método de `Alerts` em outra thread, para a pessoa do pedido."""
    alerts = request.app[SERVICE].alerts
    if alerts is None:
        raise AlertError(503, "Os alertas não estão disponíveis agora. Tente de novo em instantes.")
    return await asyncio.to_thread(method, alerts, _user(request).id, *args, **options)


def _user(request: web.Request) -> User:
    return request["user"]


def _admin(request: web.Request) -> bool:
    return _user(request).level >= Level.ADMIN


async def _body(request: web.Request, fields: dict[str, tuple[type, ...]]) -> dict[str, Any]:
    try:
        body = json.loads(await request.text())
    except (ValueError, RecursionError):
        raise AlertError(400, "Pedido inválido: JSON incorreto.") from None
    if not isinstance(body, dict) or not body or not body.keys() <= fields.keys():
        raise AlertError(400, "Pedido inválido: confira os campos.")
    if any(type(value) not in fields[name] for name, value in body.items()):
        raise AlertError(400, "Pedido inválido: confira os campos.")
    # A sessão pode ter sido encerrada enquanto o corpo chegava.
    if not still_allowed(request):
        raise AlertError(401, "Entre com o seu nome e a sua senha.")
    return body


def _check_distance(request: web.Request, body: dict[str, Any]) -> None:
    """Avisos por distância revelariam a posição da antena a quem não pode vê-la."""
    if body.get("max_km") is None:
        return
    if not _admin(request):
        raise AlertError(403, "Só o admin pode criar alertas por distância.")
    if request.app[SERVICE].antenna is None:
        raise AlertError(409, "Informe primeiro a posição da antena, no painel Admin.")


TEXT = (str, type(None))
NUMBER = (int, float, type(None))


@access(Level.RESEARCH)
@_refusals
async def list_rules(request: web.Request) -> web.Response:
    antenna = request.app[SERVICE].antenna is not None
    rules = await _call(request, Alerts.rules, admin=_admin(request), antenna=antenna)
    return web.json_response({"rules": rules, "antenna": antenna})


@access(Level.RESEARCH)
@own_page_only
@_refusals
async def create_rule(request: web.Request) -> web.Response:
    body = await _body(request, {"kind": (str,), "match": TEXT, "max_km": NUMBER})
    if "kind" not in body:
        raise AlertError(400, "Informe o tipo do alerta.")
    _check_distance(request, body)
    return web.json_response({"id": await _call(request, Alerts.create, **body)}, status=201)


@access(Level.RESEARCH)
@own_page_only
@_refusals
async def update_rule(request: web.Request) -> web.Response:
    body = await _body(request, {"match": TEXT, "max_km": NUMBER, "enabled": (bool,)})
    _check_distance(request, body)
    await _call(request, Alerts.update, int(request.match_info["id"]), body)
    return web.Response(status=204)


@access(Level.RESEARCH)
@own_page_only
@_refusals
async def delete_rule(request: web.Request) -> web.Response:
    await _call(request, Alerts.delete, int(request.match_info["id"]))
    return web.Response(status=204)


@access(Level.RESEARCH)
@_refusals
async def list_events(request: web.Request) -> web.Response:
    after = _whole(request, "after", 0, 0, 10**15)
    limit = _whole(request, "limit", 50, 1, MAX_LIMIT)
    return web.json_response(await _call(request, Alerts.events, admin=_admin(request), after=after, limit=limit))


def _whole(request: web.Request, name: str, default: int, low: int, high: int) -> int:
    text = request.query.get(name, str(default))
    if not (text.isdecimal() and len(text) <= 16 and low <= int(text) <= high):
        raise AlertError(400, f"Parâmetro inválido: {name}.")
    return int(text)


@access(Level.RESEARCH)
@own_page_only
@_refusals
async def mark_read(request: web.Request) -> web.Response:
    until = (await _body(request, {"until": (int,)}))["until"]
    if not 0 <= until <= 10**15:
        raise AlertError(400, "Aviso inválido.")
    await _call(request, Alerts.read, until)
    return web.Response(status=204)


async def _lifecycle(app: web.Application) -> AsyncIterator[None]:
    service = app[SERVICE] = AlertService(app[CONFIG].data_dir / "alerts.sqlite", app[RADAR], app[ACCOUNTS])
    await service.step()  # abre o banco antes do primeiro pedido
    task = asyncio.create_task(service.run(), name="alertas")
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    try:
        await asyncio.to_thread(service.close)
    except Exception:
        log.exception("Falha ao encerrar os alertas")


def setup(app: web.Application) -> None:
    app.cleanup_ctx.append(_lifecycle)
    app.router.add_get("/api/alerts", list_rules)
    app.router.add_post("/api/alerts", create_rule)
    app.router.add_patch(r"/api/alerts/{id:\d{1,15}}", update_rule)
    app.router.add_delete(r"/api/alerts/{id:\d{1,15}}", delete_rule)
    app.router.add_get("/api/alerts/events", list_events)
    app.router.add_post("/api/alerts/read", mark_read)
