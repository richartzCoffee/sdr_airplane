"""Radar em modo real com receptor, `readsb`, sensores e bases falsos, para o painel do receptor."""

import asyncio
import importlib
import inspect
import json
import re
import shutil
import sqlite3
import sys
from collections import namedtuple
from pathlib import Path

import pytest

import sdr_airplane.radar as radar
from helpers import wait_until
from live import config, fast, now  # noqa: F401
from sdr_airplane.enrich.service import EnrichmentService
from sdr_airplane.server import create_app
from sdr_airplane.web_base import RADAR
from test_receiver import SCRIPT, FakeReadsb, dongle, strings

URL = "/api/health"
ITEMS = {"usb", "decoder", "signal", "computer", "clock", "recording", "internet"}
FAULT = {"warning", "error"}
PLANE = {"hex": "e4a001", "flight": "AZU7305 ", "alt_baro": 9000, "gs": 300.0, "track": 90.0,
         "lat": -17.123456, "lon": -57.654321, "seen": 0.1, "seen_pos": 0.1, "messages": 900,
         "rssi": -18.0}  # fmt: skip


class Readsb(FakeReadsb):
    """Como o falso dos testes do supervisor, mas com uma aeronave no arquivo."""

    def install(self):
        temp = self.base / "novo"
        script = SCRIPT.replace("aircraft=[]", "aircraft=[json.loads({plane!r})]")
        temp.write_text(script.format(python=sys.executable, base=str(self.base), plane=json.dumps(PLANE)))
        temp.chmod(0o755)
        temp.rename(self.path)
        return self


class Computer:
    """Sensores do computador em uma pasta. Só o Raspberry Pi tem `get_throttled`."""

    THERMAL = "sys/class/thermal/thermal_zone0"
    THROTTLED = "sys/devices/platform/soc/soc:firmware"

    def __init__(self, root: Path):
        self.root = root
        self.write(f"{self.THERMAL}/type", "cpu-thermal\n")
        self.temperature(48)

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def temperature(self, celsius: float) -> None:
        self.write(f"{self.THERMAL}/temp", f"{int(celsius * 1000)}\n")

    def raspberry(self, flags: str) -> None:
        self.write("proc/device-tree/model", "Raspberry Pi 4 Model B Rev 1.4\0")
        self.write("sys/firmware/devicetree/base/model", "Raspberry Pi 4 Model B Rev 1.4\0")
        if flags:
            self.write(f"{self.THROTTLED}/get_throttled", flags + "\n")

    def clear(self) -> None:
        shutil.rmtree(self.root)


@pytest.fixture
def computer(tmp_path):
    """Faz o painel ler os sensores desta pasta, e não os do computador dos testes.

    Peça antes de `browse`: o programa precisa encerrar com os mesmos módulos.
    """
    computer = Computer(tmp_path / "computador")
    modules = [importlib.import_module(f"sdr_airplane.{name}") for name in ("health", "api_health")]
    before = [dict(vars(module)) for module in modules]
    for module in modules:
        source = Path(module.__file__).read_text(encoding="utf-8")
        source = re.sub(
            r"""(["'])/(sys|proc/device-tree)\b""", rf"\1{computer.root}/\2", source
        )
        exec(compile(source, module.__file__, "exec"), vars(module))
    yield computer
    for module, names in zip(modules, before, strict=True):
        vars(module).clear()
        vars(module).update(names)


def healthy_stats() -> dict:
    """Um minuto de recepção normal, no formato do `stats.json` do readsb."""
    period = {
        "local": {
            "samples_processed": 144_000_000, "samples_dropped": 0, "samples_lost": 0, "modeac": 0,
            "modes": 2_000_000, "bad": 900_000, "unknown_icao": 300_000, "accepted": [2800, 200],
            "signal": -14.2, "noise": -33.1, "peak_signal": -6.3, "strong_signals": 0,
        },
        "messages": 3000, "messages_valid": 3000, "max_distance": 210_000, "tracks": {"all": 6},
    }  # fmt: skip
    return {"gain_db": 49.6, "aircraft_with_pos": 5, "aircraft_without_pos": 1, "last1min": period}


class Station:
    def __init__(self, browse, config, now, computer, readsb):
        self._browse, self.config, self.now = browse, config, now
        self.computer, self.readsb = computer, readsb
        self.dongles = [dongle()]
        self.stats: dict | str | None = healthy_stats()
        self.enrich = {"ready": True, "updated_at": now() - 3600, "error": None}
        self.admin = self._writer = None

    async def open(self):
        self.admin = await self._browse(create_app(self.config))
        self._writer = asyncio.create_task(self._write_stats())
        return self.admin

    async def close(self) -> None:
        if self._writer:
            self._writer.cancel()
        await self.admin.client.close()

    async def _write_stats(self) -> None:
        path, temp = self.config.runtime_dir / "stats.json", self.config.runtime_dir / "stats.novo"
        while True:
            if self.stats is None:
                path.unlink(missing_ok=True)
            elif self.config.runtime_dir.is_dir():
                text = self.stats
                if isinstance(text, dict):
                    at = self.now()
                    period = self.stats["last1min"] | {"start": at - 60, "end": at}
                    names = ("latest", "last1min", "last5min", "last15min", "total")
                    text = json.dumps(self.stats | {"now": at} | dict.fromkeys(names, period))
                temp.write_text(text)
                temp.replace(path)
            await asyncio.sleep(0.1)

    @property
    def supervisor(self):
        return self.admin.app[RADAR].supervisor

    async def health(self) -> dict:
        return await self.admin.json(URL)

    async def item(self, id: str, levels=FAULT, timeout: float = 45) -> dict:
        """Espera o item chegar a um dos níveis."""

        async def reached():
            items = {i["id"]: i for i in (await self.health()).get("items") or []}
            return items.get(id) if id in items and items[id]["level"] in levels else None

        return await wait_until(reached, timeout=timeout, interval=0.05)

    async def settle(self) -> None:
        """Espera duas coletas completas, percebidas pelo item da internet."""
        for error, levels in (("sem acesso", FAULT), (None, {"ok"})):
            self.enrich["error"] = error
            await self.item("internet", levels)

    async def failures(self, pattern: str) -> list[dict]:
        found = (await self.health())["failures"]
        return [f for f in found if re.search(pattern, f"{f['title']} {f['text']}", re.I)]

    def copy_data(self, target: Path) -> None:
        """Os arquivos como estariam depois de uma queda do programa."""
        target.mkdir()
        for path in self.config.data_dir.glob("*.sqlite"):
            source, copy = sqlite3.connect(path), sqlite3.connect(target / path.name)
            with copy:
                source.backup(copy)
            source.close()
            copy.close()


@pytest.fixture
def disk(monkeypatch):
    """`disk["free"]`: bytes livres."""
    usage = namedtuple("usage", "total used free")
    values = {"free": 200 * 10**9}

    def fake(_path):
        return usage(256 * 10**9, 256 * 10**9 - values["free"], values["free"])

    real = shutil.disk_usage
    monkeypatch.setattr(shutil, "disk_usage", fake)
    for name in ("health", "api_health"):
        module = importlib.import_module(f"sdr_airplane.{name}")
        for key, value in list(vars(module).items()):
            if value is real:
                monkeypatch.setattr(module, key, fake)
    return values


@pytest.fixture
async def station(computer, browse, config, now, fast, disk, monkeypatch, tmp_path):  # noqa: F811
    base = tmp_path / "falso"
    base.mkdir()
    readsb = Readsb(base).install()
    config.readsb_path = str(readsb.path)
    config.tile_enabled, config.tile_upstream = True, "http://127.0.0.1:9/{z}/{x}/{y}.png"
    station = Station(browse, config, now, computer, readsb)
    supervisor = radar.ReceiverSupervisor

    def fake_supervisor(config):
        return supervisor(
            config, scan_fn=lambda: list(station.dongles),
            strings_fn=lambda: [strings(d) for d in station.dongles],
            poll_interval=0.05, backoff_initial=0.05, backoff_max=0.2, no_signal_after=1.0,
        )  # fmt: skip

    async def nothing(self):
        pass

    monkeypatch.setattr(radar, "ReceiverSupervisor", fake_supervisor)
    monkeypatch.setattr(EnrichmentService, "start", nothing)
    monkeypatch.setattr(EnrichmentService, "status", lambda self: dict(station.enrich))
    yield station
    if station._writer:
        station._writer.cancel()


async def restart(supervisor) -> None:
    """O contrato não diz se `restart()` é assíncrono."""
    result = supervisor.restart()
    if inspect.isawaitable(result):
        await asyncio.wait_for(result, 20)


__all__ = ["FAULT", "ITEMS", "PLANE", "URL", "Readsb", "computer", "config", "disk", "fast", "now",
           "restart", "station"]  # fmt: skip
