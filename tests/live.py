"""Radar ao vivo com aeronaves, hora e ritmo controlados pelo teste."""

import asyncio
import importlib
import itertools
import time

import pytest

from helpers import RADAR as HEADERS
from helpers import wait_until
from sdr_airplane.config import Config
from sdr_airplane.server import create_app
from sdr_airplane.simulator import Simulator

MINUTE, HOUR = 60, 3600
KM = 1 / 111.195  # graus de latitude por quilômetro
LIVE_MODULES = ("alerts", "api_alerts", "health", "api_health")


class Now:
    """Hora do computador. `advance`: o tempo passa. `set_clock`: só a hora é acertada.

    `time.monotonic` continua real: o asyncio depende dele, e um salto venceria os prazos em curso.
    """

    def __init__(self):
        self.real, self.real_gettime = time.time, time.clock_gettime
        self.offset = self.elapsed = 0.0

    def __call__(self) -> float:
        return self.real() + self.offset

    def gettime(self, clock: int) -> float:
        """`time.clock_gettime`: CLOCK_BOOTTIME anda com o tempo, mas não muda com a hora."""
        if clock == time.CLOCK_REALTIME:
            return self()
        return self.real_gettime(clock) + (self.elapsed if clock == time.CLOCK_BOOTTIME else 0.0)

    def advance(self, seconds: float) -> None:
        self.offset += seconds
        self.elapsed += seconds

    def set_clock(self, seconds: float) -> None:
        self.offset += seconds


@pytest.fixture
def now(monkeypatch):
    """Vale para `time.time()`, `from time import time` e `clock=time.time`."""
    fake = Now()
    for name in LIVE_MODULES:
        module = importlib.import_module(f"sdr_airplane.{name}")
        for key, value in list(vars(module).items()):
            if value is fake.real:
                monkeypatch.setattr(module, key, fake)
            for function in [value, *(vars(value).values() if isinstance(value, type) else ())]:
                if getattr(function, "__module__", None) != module.__name__:
                    continue
                if defaults := getattr(function, "__defaults__", None):
                    changed = tuple(fake if d is fake.real else d for d in defaults)
                    monkeypatch.setattr(function, "__defaults__", changed)
                if options := getattr(function, "__kwdefaults__", None):
                    changed = {k: fake if d is fake.real else d for k, d in options.items()}
                    monkeypatch.setattr(function, "__kwdefaults__", changed)
    monkeypatch.setattr(time, "time", fake)
    monkeypatch.setattr(time, "clock_gettime", fake.gettime)
    return fake


@pytest.fixture
def fast(monkeypatch):
    """Encurta as esperas do programa. Sem isto, os testes só demorariam mais."""
    sleep = asyncio.sleep

    async def short(delay, result=None):
        return await sleep(0.1 if delay >= 0.5 else delay, result)

    monkeypatch.setattr(asyncio, "sleep", short)


@pytest.fixture
def config(tmp_path):
    return Config(
        readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip


def raw(hex: str, **fields) -> dict:
    """Uma aeronave no formato do readsb. `None` retira o campo."""
    base = {
        "hex": hex, "flight": f"T{hex[-5:].upper()}", "alt_baro": 1500, "gs": 95.0, "track": 270.0,
        "lat": -10.0, "lon": -50.0, "seen": 0.0, "seen_pos": 0.0, "messages": 50, "rssi": -20.0,
    } | fields  # fmt: skip
    return {k: v for k, v in base.items() if v is not None}


class Sky:
    """Substitui as aeronaves do simulador e confere os avisos pela API pública."""

    def __init__(self, browse, config, now):
        self._browse, self.config, self.now = browse, config, now
        self.planes: dict[str, dict] = {}
        self.admin = self._watcher = None
        self._messages = 0
        self._canaries = itertools.count(1)

    def step(self, _simulator, now):
        self._messages += 10
        return {"now": now, "messages": self._messages, "aircraft": list(self.planes.values())}

    def put(self, hex: str, **fields) -> None:
        self.planes[hex] = raw(hex, **fields)

    def remove(self, *hexes: str) -> None:
        for hex in hexes or list(self.planes):
            self.planes.pop(hex, None)

    async def open(self, config=None):
        """Abre o radar simulado, com o admin dentro."""
        self.admin = await self._browse(create_app(config or self.config, simulate=True))
        self._watcher = None
        return self.admin

    async def close(self) -> None:
        await self.admin.client.close()

    async def reopen(self, config=None):
        await self.close()
        return await self.open(config)

    async def antenna(self, lat, lon) -> None:
        body = {"antenna_lat": lat, "antenna_lon": lon}
        await self.admin.json("/api/settings", method="PATCH", json=body)

    async def settle(self) -> None:
        """Espera o programa avaliar as aeronaves atuais. Usa aeronaves-sinal, vistas por outra pessoa."""
        if self._watcher is None:
            name = "observador"
            users = (await self.admin.json("/api/users"))["users"]
            if any(u["name"] == name for u in users):
                self._watcher = await self.admin.another()
                await self._watcher.login(name, f"senha-de-{name}")
            else:
                self._watcher = await self.admin.person(name, "pesquisa")
        for _ in range(2):  # a primeira pode cair no meio de uma avaliação
            hex = f"fff{next(self._canaries):03x}"
            rule = await add(self._watcher, kind="aircraft", match=hex)
            self.put(hex)
            await wait_until(lambda: seen(self._watcher, hex), timeout=30, interval=0.05)
            self.remove(hex)
            await self._watcher.json(f"/api/alerts/{rule}", method="DELETE", expect=204)


@pytest.fixture
async def sky(browse, config, now, fast, monkeypatch):
    sky = Sky(browse, config, now)
    monkeypatch.setattr(Simulator, "step", lambda self, at: sky.step(self, at))
    return sky


async def add(browser, expect=201, **rule):
    data = await browser.json("/api/alerts", method="POST", json=rule, expect=expect)
    return data["id"] if expect == 201 else data


async def events(browser, query="") -> list[dict]:
    return (await browser.json(f"/api/alerts/events{query}"))["events"]


async def unread(browser) -> int:
    return (await browser.json("/api/alerts/events"))["unread"]


async def seen(browser, hex: str) -> list[dict]:
    return [e for e in await events(browser) if e["hex"] == hex]


async def arrives(browser, hex: str, count: int = 1) -> dict:
    """Espera o aviso número `count` sobre a aeronave e devolve o mais novo."""

    async def enough():
        found = await seen(browser, hex)
        return found if len(found) >= count else None

    found = await wait_until(enough, timeout=30, interval=0.05)
    assert len(found) == count, found
    return found[0]


__all__ = ["HEADERS", "HOUR", "KM", "MINUTE", "Now", "Sky", "add", "arrives", "config", "events",
           "fast", "now", "raw", "seen", "sky", "unread"]  # fmt: skip
