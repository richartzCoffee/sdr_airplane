"""Partes comuns das rotas: acesso, respostas de erro e eventos SSE."""

import asyncio
import contextlib
import ipaddress
import json
import math
from collections.abc import Awaitable, Callable
from enum import IntEnum
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from .config import Config
from .radar import Radar

ANY_ADDRESS = "0.0.0.0"
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]
RADAR = web.AppKey("radar", Radar)
CONFIG = web.AppKey("config", Config)


class Level(IntEnum):
    """Nível mínimo para usar uma rota."""

    PUBLIC = 0  # sem login
    VIEWER = 1
    RESEARCH = 2
    ADMIN = 3


def access(level: Level) -> Callable[[Handler], Handler]:
    """Declara o nível da rota. Rota sem declaração exige ADMIN. Use como o decorador mais externo."""

    def mark(handler: Handler) -> Handler:
        handler.level = level  # type: ignore[attr-defined]
        return handler

    return mark


def is_local(address: str | None) -> bool:
    """Este computador, a rede local ou o Tailscale. A internet fica de fora."""
    try:
        ip = ipaddress.ip_address(address or "")
    except ValueError:
        return False
    return ip.is_private or ip in TAILSCALE


def is_own_name(host: str, configured: str) -> bool:
    """O endereço digitado no navegador é um IP ou um nome de rede local ou do Tailscale.

    Recusa domínios comuns: um site poderia apontar o próprio domínio para este
    computador e comandar o radar pelo navegador de quem o visita (DNS rebinding).
    """
    try:
        name = (urlsplit(f"//{host}").hostname or "").lower()
    except ValueError:
        return False
    if not name:
        return False
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(name)
        return True
    return "." not in name or name.endswith((".local", ".ts.net")) or name == configured.lower()


def from_this_computer(request: web.Request) -> bool:
    """Vale também quando a página é aberta aqui pelo endereço da rede."""
    if request.transport is None or not request.remote:
        return False
    own = request.transport.get_extra_info("sockname")
    return ipaddress.ip_address(request.remote).is_loopback or request.remote == own[0]


@web.middleware
async def local_network_only(request: web.Request, handler: Handler) -> web.StreamResponse:
    # Com um endereço específico em config.toml, a escolha é do usuário.
    if request.app[CONFIG].host == ANY_ADDRESS and not is_local(request.remote):
        return error(403, "Acesso permitido somente na rede local ou no Tailscale.")
    if not is_own_name(request.host, request.app[CONFIG].host):
        return error(403, "Endereço não reconhecido. Abra o radar pelo endereço que aparece no terminal.")
    return await handler(request)


def still_allowed(request: web.Request) -> bool:
    """A sessão que abriu este fluxo continua válida. Conferida a cada envio."""
    check = request.get("session_valid")
    return check is None or check()


async def open_events(request: web.Request) -> web.StreamResponse:
    response = web.StreamResponse(
        headers={"Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-cache"}
    )
    await response.prepare(request)
    return response


async def send_event(response: web.StreamResponse, name: str, data: Any) -> None:
    await response.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())


async def pause(radar: Radar, seconds: float) -> None:
    """Espera, mas termina antes se o servidor estiver encerrando."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(radar.closing.wait(), seconds)


def error(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


def own_page_only(handler: Handler) -> Handler:
    """Outro site não consegue enviar este cabeçalho, então não aciona a gravação."""

    async def checked(request: web.Request) -> web.StreamResponse:
        if request.headers.get("X-Radar") != "1":
            return error(403, "Pedido recusado: falta o cabeçalho X-Radar.")
        return await handler(request)

    return checked


def number(request: web.Request, name: str, default: float) -> float:
    try:
        value = float(request.query.get(name, default))
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise web.HTTPBadRequest(text=f"Parâmetro inválido: {name}")
    return value
