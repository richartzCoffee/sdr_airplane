"""Utilitários dos testes. Todos os dados de pessoas são fictícios."""

import asyncio
import csv
import gzip
import importlib
import inspect
import io
import json
import struct
import sys
import time
import zlib
from email.utils import formatdate
from pathlib import Path

import pytest
from aiohttp import web

FIXTURE = Path(__file__).parent / "fixtures" / "aircraft.json"
DAY = 86400


class FakeClock:
    """Relógio parado; só anda com advance()."""

    def __init__(self, now: float | None = None):
        self.now = float(int(time.time() if now is None else now))

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def wait_until(predicate, timeout: float = 15.0, interval: float = 0.01):
    """Espera a condição ser verdadeira e devolve o valor dela."""
    limit = time.monotonic() + timeout
    while True:
        value = predicate()
        if inspect.isawaitable(value):
            value = await value
        if value:
            return value
        if time.monotonic() > limit:
            raise AssertionError(f"condição não atingida em {timeout} s")
        await asyncio.sleep(interval)


# --- módulos do contrato ----------------------------------------------------


class Module:
    """Módulo do programa, importado só no uso. Se faltar, o teste falha e diz qual é."""

    def __init__(self, name: str):
        self._name = name

    def __getattr__(self, attribute: str):
        if attribute.startswith("_"):  # sondagem do pytest durante a coleta
            raise AttributeError(attribute)
        full = f"sdr_airplane.{self._name}"
        try:
            module = importlib.import_module(full)
        except ModuleNotFoundError as error:
            if error.name != full:
                raise
            pytest.fail(f"módulo do contrato ausente: {full}")
        if not hasattr(module, attribute):
            pytest.fail(f"{full} não tem {attribute}")
        return getattr(module, attribute)


def refused(action, *args, **kwargs) -> Exception:
    """O contrato pede a recusa, mas não diz a classe do erro. Defeito de programação não vale."""
    with pytest.raises(Exception) as caught:
        action(*args, **kwargs)
    bugs = (AttributeError, NameError, TypeError, ImportError, AssertionError)
    assert not isinstance(caught.value, bugs), repr(caught.value)
    return caught.value


def set_clock(monkeypatch, answer) -> None:
    """Troca a resposta de `clock_ok` em todos os módulos. `answer`: bool ou função."""
    try:
        clock = importlib.import_module("sdr_airplane.clock")
    except ModuleNotFoundError:
        return  # test_clock.py acusa a falta

    def fake(*args, **kwargs) -> bool:
        return answer() if callable(answer) else answer

    fake.replaces_clock = True
    importlib.import_module("sdr_airplane.server")
    original = clock.clock_ok
    for name, module in list(sys.modules.items()):
        if name.startswith("sdr_airplane"):
            for key, value in list(vars(module).items()):
                if value is original or getattr(value, "replaces_clock", False):
                    monkeypatch.setattr(module, key, fake)


# --- contas -----------------------------------------------------------------

RADAR = {"X-Radar": "1"}
ADMIN, PASSWORD = "chefe", "senha-do-chefe-1"


async def enter(client, name: str = ADMIN, password: str = PASSWORD) -> None:
    """Entra pela API pública. No primeiro uso da pasta de dados, cria o admin."""
    # Sem reaproveitar a conexão: `Browser` define o endereço de origem ao abri-la.
    headers = RADAR | {"Connection": "close"}
    response = await client.get("/api/session", headers=headers)
    if response.status != 200:
        pytest.fail(f"GET /api/session respondeu {response.status}: o PT-10 está integrado?")
    first = (await response.json())["setup"]
    path, expected = ("/api/setup", 201) if first else ("/api/login", 200)
    response = await client.post(path, json={"name": name, "password": password}, headers=headers)
    assert response.status == expected, await response.text()


class Browser:
    """Navegador com os próprios cookies. Escolhe o endereço de origem visto pelo servidor."""

    HOST = "192.168.0.10"  # endereço simulado do computador do radar

    def __init__(self, client, addresses, open_client):
        self.client, self.addresses, self._open = client, addresses, open_client
        self.app = client.server.app

    def request(self, method, path, peer="127.0.0.1", *, header=True, own=None, host=None,
                headers=None, **options):  # fmt: skip
        self.addresses[:] = [peer, own or self.HOST]
        # Conexão nova a cada pedido: o endereço é definido quando ela é aberta.
        sent = {"Connection": "close"} | ({"X-Radar": "1"} if header else {}) | (headers or {})
        if host is not None:
            sent["Host"] = host
        return self.client.request(method, path, headers=sent, **options)

    async def status(self, method, path, peer="127.0.0.1", **options) -> int:
        async with self.request(method, path, peer, **options) as response:
            return response.status

    async def json(self, path, peer="127.0.0.1", *, method="GET", expect=200, json=None):
        async with self.request(method, path, peer, json=json) as response:
            assert response.status == expect, (method, path, await response.text())
            return await response.json() if response.status != 204 else None

    def cookies(self) -> dict[str, str]:
        return {c.key: c.value for c in self.client.session.cookie_jar}

    async def another(self) -> "Browser":
        """Outro navegador, sem login, no mesmo servidor."""
        return Browser(await self._open(self.client.server), self.addresses, self._open)

    async def login(self, name, password, peer="127.0.0.1", expect=200):
        return await self.json(
            "/api/login", peer, method="POST", expect=expect,
            json={"name": name, "password": password},
        )  # fmt: skip

    async def person(self, name: str, level: str) -> "Browser":
        """O admin cadastra; a pessoa entra e troca a senha provisória por `senha-de-NOME`."""
        temporary, final = f"provisoria-{name}", f"senha-de-{name}"
        await self.json(
            "/api/users", method="POST", expect=201,
            json={"name": name, "level": level, "password": temporary},
        )  # fmt: skip
        browser = await self.another()
        await browser.login(name, temporary)
        change = {"current": temporary, "new": final}
        await browser.json("/api/password", method="POST", expect=204, json=change)
        # O contrato encerra as outras sessões; esta continua.
        return browser

    async def user_id(self, name: str) -> int:
        users = (await self.json("/api/users"))["users"]
        return next(u["id"] for u in users if u["name"].lower() == name.lower())


# --- bases públicas ---------------------------------------------------------

TAR_OPERATOR = "SICRANO IMAGINARIO DE TESTE"  # coluna `operador`: nunca é importada
TAR_LINES = [
    "E4F001;PS-ZZA;E295;00;EMBRAER ERJ-190-400;;;",
    "E4F002;PR-TST;B738;00;BOEING 737-800;2010;" + TAR_OPERATOR + ";",
    "4B1234;HB-TST;A320;00;AIRBUS A-320;2005;" + TAR_OPERATOR + ";",
]


def write_tar1090(path: Path, lines=TAR_LINES) -> Path:
    path.write_bytes(tar1090_bytes(lines))
    return path


def tar1090_bytes(lines=TAR_LINES) -> bytes:
    return gzip.compress(("\n".join(lines) + "\n").encode())


# Mesmas colunas e ordem do arquivo publicado pela ANAC.
RAB_COLUMNS = [
    "MARCAS", "PROPRIETARIOS", "OPERADORES", "NR_CERT_MATRICULA", "NR_SERIE", "CD_TIPO",
    "DS_MODELO", "NM_FABRICANTE", "CD_CLS", "NR_PMD", "CD_TIPO_ICAO", "NR_TRIPULACAO_MIN",
    "NR_PASSAGEIROS_MAX", "NR_ASSENTOS", "NR_ANO_FABRICACAO", "DT_VALIDADE_CVA",
    "DT_VALIDADE_CA", "DT_CANC", "DS_MOTIVO_CANC", "CD_INTERDICAO", "DS_GRAVAME",
    "DT_MATRICULA", "TP_MOTOR", "QT_MOTOR", "TP_POUSO", "TP_CA", "CD_PROPOSITO_CAVE",
    "NM_PROPOSITO_CAVE", "CF_OPERACIONAL", "DS_CATEGORIA_HOMOLOGACAO", "TP_OPERACAO",
    "DT_VENDA", "DS_MOEDA", "NR_PRECO_VENDA",
]  # fmt: skip
OWNER = "FULANO FICTICIO DE TESTE"
OPERATOR = "BELTRANA INVENTADA OPERADORA"
DOCUMENT = "DOCUMENTO-FICTICIO-000"
RAB_ROWS = [
    {
        "MARCAS": "PSZZA", "DS_MODELO": "ERJ 190-400", "NM_FABRICANTE": "EMBRAER S.A.",
        "NR_ANO_FABRICACAO": "2019", "NR_ASSENTOS": "143", "DT_VALIDADE_CVA": "15032027",
    },
    # Só o fabricante é informado: o resto não pode apagar os dados da outra base.
    {"MARCAS": "PRTST", "NM_FABRICANTE": "BOEING COMPANY"},
    {"MARCAS": "PTZZZ", "DS_MODELO": "SEM PAR", "NM_FABRICANTE": "NEIVA"},
]  # fmt: skip


def rab_bytes(rows=RAB_ROWS, columns=RAB_COLUMNS) -> bytes:
    """Formato real: BOM, data sem aspas e os demais campos sempre entre aspas."""

    def person(name):
        names = [name] if isinstance(name, str) else name
        data = [{"NOME": n, "DOCUMENTO": DOCUMENT, "PERCENTUAL": "100", "UF": "SP"} for n in names]
        return json.dumps(data, separators=(",", ":"))

    text = io.StringIO("Atualizado em: 2026-12-25\r\n")
    text.seek(0, io.SEEK_END)
    writer = csv.writer(text, delimiter=";", quoting=csv.QUOTE_ALL)
    writer.writerow(columns)
    for row in rows:
        # `owner` e `operator` (nome ou lista de nomes) trocam as pessoas fictícias.
        row = row | {
            "PROPRIETARIOS": person(row.get("owner", OWNER)),
            "OPERADORES": person(row.get("operator", OPERATOR)),
        }
        writer.writerow([row.get(c, "") for c in columns])
    return text.getvalue().encode("utf-8-sig")


def write_rab(path: Path, rows=RAB_ROWS, columns=RAB_COLUMNS) -> Path:
    path.write_bytes(rab_bytes(rows, columns))
    return path


async def wait_bases(service, hex: str) -> None:
    """Espera as duas bases: `ready` pode valer já com a primeira importada."""

    def complete():
        info = service.lookup_local(hex)
        return service.status()["ready"] and info is not None and info.manufacturer

    await wait_until(complete)


class FakeBases:
    """Servidor local com os dois arquivos das bases públicas."""

    def __init__(self, tar: bytes | None = None, rab: bytes | None = None):
        self.files = {
            "/aircraft.csv.gz": tar1090_bytes() if tar is None else tar,
            "/rab.csv": rab_bytes() if rab is None else rab,
        }
        self.hits: list[str] = []
        self.status = 200
        self.release = asyncio.Event()
        self.release.set()

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/{name}", self._get)
        return app

    async def _get(self, request):
        self.hits.append(request.path)
        await self.release.wait()
        return web.Response(status=self.status, body=self.files[request.path])


# --- imagens do mapa --------------------------------------------------------


def make_png(tag: str = "a", size: int = 0) -> bytes:
    """PNG 1x1 válido; `tag` torna o conteúdo único e `size` define o tamanho mínimo."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    text = b"Comment\0" + tag.encode().ljust(size, b".")
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
        + chunk(b"tEXt", text)
        + chunk(b"IDAT", zlib.compress(b"\0\x80"))
        + chunk(b"IEND", b"")
    )


class FakeTiles:
    """Servidor local de imagens. `reply` decide a resposta de cada pedido."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.requests: list[tuple[str, dict]] = []
        self.active = self.max_active = 0
        self.png_size = 0
        self.headers: dict[str, str] = {}
        self.reply = self.ok
        self.release = asyncio.Event()
        self.release.set()
        self.url = ""

    @property
    def hits(self) -> int:
        return len(self.requests)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/{z}/{x}/{y}.png", self._get)
        return app

    async def _get(self, request):
        self.requests.append((request.path, {k.lower(): v for k, v in request.headers.items()}))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await self.release.wait()
            result = self.reply(request)
            if inspect.isawaitable(result):
                result = await result
            result.headers.setdefault("Date", formatdate(self.clock(), usegmt=True))
            return result
        finally:
            self.active -= 1

    def png(self, path: str) -> bytes:
        return make_png(path, self.png_size)

    def ok(self, request):
        return web.Response(
            body=self.png(request.path), content_type="image/png", headers=self.headers
        )


def drop_connection(request):
    request.transport.abort()
    return web.Response()


# --- SSE --------------------------------------------------------------------


async def sse_events(response):
    """Gera (evento, objeto JSON) de um fluxo text/event-stream."""
    event, data = "message", []
    async for raw in response.content:
        line = raw.decode().rstrip("\r\n")
        if not line:
            if data:
                yield event, json.loads("\n".join(data))
            event, data = "message", []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))


async def wait_event(events, name: str, accept=lambda _: True, timeout: float = 15.0):
    async with asyncio.timeout(timeout):
        async for event, data in events:
            if event == name and accept(data):
                return data
    raise AssertionError(f"fluxo encerrado sem o evento {name}")
