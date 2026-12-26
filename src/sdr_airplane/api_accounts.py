"""Login, pessoas e a verificação de nível de todas as rotas."""

import asyncio
import ipaddress
import json
import logging
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from typing import Any

from aiohttp import web

from .accounts import HASHES_AT_ONCE, LEVEL_NAMES, LEVELS, AccountError, Accounts, User
from .web_base import CONFIG, Handler, Level, access, error, from_this_computer, own_page_only, still_allowed

log = logging.getLogger(__name__)

ACCOUNTS = web.AppKey("accounts", Accounts)
# Fila própria: muitas tentativas de entrar não ocupam as threads usadas pela gravação e pelo mapa.
HASHERS = web.AppKey("hashers", ThreadPoolExecutor)

COOKIE = "radar_session"
COOKIE_AGE = 400 * 86400  # o prazo real, 30 dias sem uso, é conferido no servidor
MAX_BODY = 8192
BODY_TIMEOUT = 10.0
CHECK_EVERY = 2.0
TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
SETUP_ROUTES = {"/", "/static", "/api/session", "/api/setup"}


@web.middleware
async def authenticate(request: web.Request, handler: Handler) -> web.StreamResponse:
    accounts = request.app[ACCOUNTS]
    match = request.match_info
    path = match.route.resource.canonical if match.route.resource else None
    if match.http_exception is not None:
        level = Level.VIEWER  # rota inexistente: só quem entrou recebe 404
    elif path == "/static" and isinstance(match.route.resource, web.StaticResource):
        level = Level.PUBLIC
    else:
        level = getattr(match.handler, "level", Level.ADMIN)

    token = request.cookies.get(COOKIE)
    user = accounts.session(token) if token else None
    request["user"] = user
    if user:
        request["session_valid"] = lambda: accounts.session(token) is not None

    if accounts.needs_setup and path not in SETUP_ROUTES:
        return error(401, "Cadastre primeiro o admin do sistema.")
    if level > Level.PUBLIC:
        if user is None:
            return error(401, "Entre com o seu nome e a sua senha.")
        if user.must_change and path != "/api/password":
            message = "Troque a senha provisória para continuar."
            return web.json_response({"error": message, "must_change": True}, status=403)
        if user.level < level:
            return error(403, "O seu nível de acesso não permite esta ação.")
    return await handler(request)


def audit(request: web.Request, action: str, detail: str = "") -> asyncio.Future[None]:
    """Registra uma ação de quem fez o pedido. Pode ser usada com ou sem `await`."""
    user = request.get("user")
    loop = asyncio.get_running_loop()
    return loop.run_in_executor(None, request.app[ACCOUNTS].audit, user.name if user else "", action, detail)


def _refusals(handler: Handler) -> Handler:
    @wraps(handler)
    async def checked(request: web.Request) -> web.StreamResponse:
        try:
            return await handler(request)
        except AccountError as refused:
            response = error(refused.status, str(refused))
            if refused.retry_after:
                response.headers["Retry-After"] = str(refused.retry_after)
            return response

    return checked


async def _body(request: web.Request, required: dict[str, type], optional: dict[str, type] | None = None) -> dict:
    """Lê o JSON com tamanho e tempo limitados e confere os campos."""
    data = bytearray()
    try:
        async with asyncio.timeout(BODY_TIMEOUT):
            async for part in request.content.iter_any():
                data += part
                if len(data) > MAX_BODY:
                    raise AccountError(413, "Pedido grande demais.")
    except TimeoutError:
        raise AccountError(408, "O pedido demorou demais para chegar.") from None
    try:
        body = json.loads(bytes(data).decode())
        json.dumps(body, ensure_ascii=False).encode()  # recusa texto que não existe em UTF-8
    except (ValueError, RecursionError):
        raise AccountError(400, "Pedido inválido: JSON incorreto.") from None
    fields = {**required, **(optional or {})}
    if (
        not isinstance(body, dict)
        or not required.keys() <= body.keys() <= fields.keys()
        or any(type(value) is not fields[name] for name, value in body.items())
    ):
        raise AccountError(400, "Pedido inválido: confira os campos.")
    # A sessão pode ter sido encerrada enquanto o corpo chegava.
    if not still_allowed(request):
        raise AccountError(401, "Entre com o seu nome e a sua senha.")
    return body


async def _hashing(request: web.Request, call: Callable[..., Any], *args: Any) -> Any:
    return await asyncio.get_running_loop().run_in_executor(request.app[HASHERS], call, *args)


def _forwarded(request: web.Request) -> bool:
    """O pedido passou por outro programa, como o `tailscale serve`, que se conecta daqui mesmo."""
    names = {name.lower() for name in request.headers}
    return bool(names & {"forwarded", "via", "x-real-ip"}) or any(name.startswith("x-forwarded-") for name in names)


def _code_required(request: web.Request) -> bool:
    return _forwarded(request) or not from_this_computer(request)


def _address(request: web.Request) -> str:
    """Endereço usado no limite de tentativas."""
    try:
        ip = _plain(request.remote or "")
        # O último endereço é o que o intermediário deste computador viu. De fora, o cabeçalho não vale.
        if ip.is_loopback and _forwarded(request):
            sent = request.headers.getall("X-Forwarded-For", [""])
            ip = _plain(sent[-1].split(",")[-1].strip())
            if ip.is_loopback:
                return "intermediário"
    except ValueError:
        return "intermediário"
    if ip.version == 6 and not ip.is_loopback and ip not in TAILSCALE_V6:
        # Um aparelho pode trocar de endereço à vontade dentro da própria rede /64.
        return str(ipaddress.IPv6Network((int(ip), 64), strict=False))
    return str(ip)


def _plain(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    ip = ipaddress.ip_address(address)
    return getattr(ip, "ipv4_mapped", None) or ip


def _public(user: User) -> dict[str, Any]:
    return {"id": user.id, "name": user.name, "level": LEVEL_NAMES[user.level], "must_change": user.must_change}


def _set_cookie(request: web.Request, response: web.Response, token: str) -> None:
    secure = request.secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
    response.set_cookie(
        COOKIE, token, max_age=COOKIE_AGE, path="/", httponly=True, samesite="Strict", secure=secure
    )


def _entered(request: web.Request, user: User, token: str, status: int = 200) -> web.Response:
    response = web.json_response({"user": _public(user)}, status=status, headers={"Cache-Control": "no-store"})
    _set_cookie(request, response, token)
    return response


@access(Level.PUBLIC)
async def get_session(request: web.Request) -> web.Response:
    setup, user = request.app[ACCOUNTS].needs_setup, request["user"]
    response = web.json_response(
        {"setup": setup, "code_required": setup and _code_required(request), "user": _public(user) if user else None},
        headers={"Cache-Control": "no-store"},
    )
    if user:
        _set_cookie(request, response, request.cookies[COOKIE])
    return response


@access(Level.PUBLIC)
@own_page_only
@_refusals
async def setup_admin(request: web.Request) -> web.Response:
    body = await _body(request, {"name": str, "password": str}, {"code": str})
    # None dispensa o código: só para pedido deste computador.
    code = body.get("code", "") if _code_required(request) else None
    accounts = request.app[ACCOUNTS]
    user = await _hashing(request, accounts.create_admin, body["name"], body["password"], code, _address(request))
    return _entered(request, user, await asyncio.to_thread(accounts.open_session, user.id), status=201)


@access(Level.PUBLIC)
@own_page_only
@_refusals
async def login(request: web.Request) -> web.Response:
    body = await _body(request, {"name": str, "password": str})
    accounts = request.app[ACCOUNTS]
    user, token = await _hashing(request, accounts.login, body["name"], body["password"], _address(request))
    if old := request.cookies.get(COOKIE):
        await asyncio.to_thread(accounts.logout, old)
    return _entered(request, user, token)


@access(Level.PUBLIC)
@own_page_only
async def logout(request: web.Request) -> web.Response:
    if token := request.cookies.get(COOKIE):
        await asyncio.to_thread(request.app[ACCOUNTS].logout, token)
    response = web.Response(status=204)
    response.del_cookie(COOKIE, path="/", httponly=True, samesite="Strict")
    return response


@access(Level.VIEWER)
@own_page_only
@_refusals
async def change_password(request: web.Request) -> web.Response:
    body = await _body(request, {"current": str, "new": str})
    change = request.app[ACCOUNTS].change_password
    await _hashing(request, change, request["user"].id, body["current"], body["new"], request.cookies[COOKIE])
    return web.Response(status=204)


@access(Level.ADMIN)
async def list_users(request: web.Request) -> web.Response:
    users = await asyncio.to_thread(request.app[ACCOUNTS].users)
    return web.json_response({"users": [{**user, "level": LEVEL_NAMES[user["level"]]} for user in users]})


def _level(name: str) -> Level:
    if name not in LEVELS:
        raise AccountError(400, "Nível de acesso inexistente.")
    return LEVELS[name]


@access(Level.ADMIN)
@own_page_only
@_refusals
async def create_user(request: web.Request) -> web.Response:
    body = await _body(request, {"name": str, "level": str, "password": str})
    create = request.app[ACCOUNTS].create_user
    user_id = await _hashing(request, create, request["user"], body["name"], _level(body["level"]), body["password"])
    return web.json_response({"id": user_id}, status=201)


@access(Level.ADMIN)
@own_page_only
@_refusals
async def update_user(request: web.Request) -> web.Response:
    body = await _body(request, {}, {"level": str, "active": bool, "password": str})
    if not body:
        raise AccountError(400, "Pedido inválido: nada para mudar.")
    if "level" in body:
        body["level"] = _level(body["level"])
    accounts, user_id = request.app[ACCOUNTS], int(request.match_info["id"])
    await _hashing(request, lambda: accounts.update_user(request["user"], user_id, **body))
    return web.Response(status=204)


@access(Level.ADMIN)
@own_page_only
@_refusals
async def delete_user(request: web.Request) -> web.Response:
    await asyncio.to_thread(request.app[ACCOUNTS].delete_user, request["user"], int(request.match_info["id"]))
    return web.Response(status=204)


@access(Level.ADMIN)
async def list_audit(request: web.Request) -> web.Response:
    limit = request.query.get("limit", "100")
    if not (limit.isdecimal() and len(limit) <= 4 and 1 <= int(limit) <= 1000):
        return error(400, "O limite precisa ser de 1 a 1000.")
    return web.json_response({"entries": await asyncio.to_thread(request.app[ACCOUNTS].entries, int(limit))})


async def _maintain(accounts: Accounts) -> None:
    while True:
        await asyncio.sleep(CHECK_EVERY)
        try:
            await asyncio.to_thread(accounts.maintain)
        except Exception:
            log.exception("Falha ao atualizar as contas.")


async def _lifecycle(app: web.Application) -> AsyncIterator[None]:
    accounts = app[ACCOUNTS] = await asyncio.to_thread(Accounts, app[CONFIG].data_dir / "users.sqlite")
    app[HASHERS] = ThreadPoolExecutor(HASHES_AT_ONCE, "senha")
    task = asyncio.create_task(_maintain(accounts))
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    app[HASHERS].shutdown(cancel_futures=True)
    await asyncio.to_thread(accounts.close)


def setup(app: web.Application) -> None:
    app.cleanup_ctx.append(_lifecycle)
    app.router.add_get("/api/session", get_session)
    app.router.add_post("/api/setup", setup_admin)
    app.router.add_post("/api/login", login)
    app.router.add_post("/api/logout", logout)
    app.router.add_post("/api/password", change_password)
    app.router.add_get("/api/users", list_users)
    app.router.add_post("/api/users", create_user)
    app.router.add_patch(r"/api/users/{id:\d{1,15}}", update_user)
    app.router.add_delete(r"/api/users/{id:\d{1,15}}", delete_user)
    app.router.add_get("/api/audit", list_audit)
