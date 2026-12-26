"""Isolamento global: nenhum teste acessa a internet nem o ambiente real do usuário."""

import os
import socket
import time

import aiohttp
import pytest
from aiohttp.web_protocol import RequestHandler

from helpers import Browser, FakeClock, enter, set_clock

LOCAL = "127.0.0.1"


@pytest.fixture(scope="session", autouse=True)
def bloqueio_de_rede():
    """Recusa qualquer conexão ou resolução de nome fora de 127.0.0.1."""
    connect, connect_ex = socket.socket.connect, socket.socket.connect_ex
    getaddrinfo = socket.getaddrinfo

    def conferir(sock, address):
        if sock.family != socket.AF_UNIX and address[0] != LOCAL:
            raise ConnectionRefusedError(f"rede bloqueada nos testes: {address}")

    def connect_local(self, address):
        conferir(self, address)
        return connect(self, address)

    def connect_ex_local(self, address):
        conferir(self, address)
        return connect_ex(self, address)

    def getaddrinfo_local(host, *args, **kwargs):
        if host not in (None, "", LOCAL, LOCAL.encode()):
            raise socket.gaierror(socket.EAI_NONAME, f"DNS bloqueado nos testes: {host}")
        return getaddrinfo(host, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socket.socket, "connect", connect_local)
        mp.setattr(socket.socket, "connect_ex", connect_ex_local)
        mp.setattr(socket, "getaddrinfo", getaddrinfo_local)
        yield


@pytest.fixture(autouse=True)
def ambiente_isolado(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "xdg"))


@pytest.fixture(autouse=True)
def hora_certa(monkeypatch):
    """O resultado não depende de o computador dos testes ter a hora sincronizada."""
    set_clock(monkeypatch, True)


@pytest.fixture
def local_time():
    """`local_time(ts, "23:30")`: escolhe o fuso em que `ts` cai nessa hora local.

    Quem conta dias não pode depender da hora em que os testes rodam.
    """
    before = os.environ.get("TZ")

    def choose(ts: float, text: str) -> None:
        hours, minutes = map(int, text.split(":"))
        west = int(ts - hours * 3600 - minutes * 60) % 86400  # segundos a oeste de Greenwich
        if west > 43200:
            west -= 86400
        sign, value = "-" if west < 0 else "", abs(west)
        os.environ["TZ"] = f"TST{sign}{value // 3600}:{value // 60 % 60:02}:{value % 60:02}"
        time.tzset()
        assert time.strftime("%H:%M:%S", time.localtime(ts)) == f"{text}:00"

    yield choose
    if before is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = before
    time.tzset()


@pytest.fixture
def radar_client(aiohttp_client):
    """Abre a aplicação em um navegador que já entrou como admin, pela API pública."""

    async def start(app):
        client = await aiohttp_client(app)
        await enter(client)
        return client

    return start


@pytest.fixture
def browse(aiohttp_client, monkeypatch):
    """Abre a aplicação em um `Browser`, que simula pedidos de outros aparelhos."""
    addresses = ["127.0.0.1", "127.0.0.1"]
    original = RequestHandler.connection_made

    def connection_made(self, transport):
        peer, own = addresses
        transport._extra["peername"] = (peer, 50000)
        transport._extra["sockname"] = (own, 8080)
        original(self, transport)

    monkeypatch.setattr(RequestHandler, "connection_made", connection_made)

    async def start(app, *, login=True) -> Browser:
        client = await aiohttp_client(app)
        if login:
            await enter(client)
        return Browser(client, addresses, aiohttp_client)

    return start


@pytest.fixture
async def session():
    async with aiohttp.ClientSession() as s:
        yield s


@pytest.fixture
def clock():
    return FakeClock()
