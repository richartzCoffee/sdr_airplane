"""Une os módulos do radar e monta as respostas da API."""

import asyncio
import logging
import time
from collections.abc import Coroutine
from dataclasses import asdict
from typing import Any

import aiohttp

from .classify import identify
from .config import Config
from .enrich.service import EnrichmentService
from .models import Aircraft, ReceiverStatus, TrailPoint
from .receiver import ReceiverSupervisor
from .recording_service import RecordingService
from .settings import Settings
from .simulator import Simulator
from .state import AircraftState
from .tiles import TileCache

log = logging.getLogger(__name__)


class Radar:
    """Estado do programa em execução."""

    def __init__(self, config: Config, session: aiohttp.ClientSession, simulate: bool) -> None:
        self.simulate = simulate
        self.closing = asyncio.Event()
        self.supervisor: ReceiverSupervisor | None = None
        self.simulator: Simulator | None = None
        if simulate:
            out_dir = config.runtime_dir / "simulador"
            self.simulator = Simulator(out_dir)
            json_path = out_dir / "aircraft.json"
        else:
            self.supervisor = ReceiverSupervisor(config)
            json_path = self.supervisor.json_path
        self.state = AircraftState(json_path)
        self.enrich = EnrichmentService(config, session)
        self.tiles = TileCache(
            config.data_dir / "tiles",
            session,
            upstream=config.tile_upstream,
            contact=config.tile_contact,
            enabled=config.tile_enabled,
            max_bytes=config.tile_max_bytes,
        )
        self.settings = Settings(config.data_dir / "settings.json")
        self.recording = RecordingService(config, self.settings, self.state, self.identify, simulated=simulate)
        self._tasks: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        source = self.simulator or self.supervisor
        assert source is not None
        # Um arquivo da execução anterior seria lido como dado atual.
        self.state.json_path.unlink(missing_ok=True)
        self._spawn("fonte de dados", source.run())
        self._spawn("leitor de estado", self.state.run())
        await self.recording.start()
        self._spawn("gravação", self.recording.run())
        # O simulador usa aeronaves fictícias: não baixa bases nem consulta a API.
        if not self.simulate:
            await self.enrich.start()

    async def stop(self) -> None:
        # Libera o receptor primeiro.
        if self.supervisor:
            await self.supervisor.stop()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.enrich.stop()
        await self.recording.stop()

    def _spawn(self, name: str, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work, name=name)
        task.add_done_callback(self._report)
        self._tasks.append(task)

    @staticmethod
    def _report(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and task.exception():
            log.error("Falha em '%s'", task.get_name(), exc_info=task.exception())

    def aircraft(self) -> dict[str, Any]:
        return self.present(time.time(), self.state.snapshot())

    def present(self, now: float, planes: list[Aircraft]) -> dict[str, Any]:
        return {"now": now, "aircraft": [self.identify(plane).to_dict() for plane in planes]}

    def identify(self, plane: Aircraft) -> Aircraft:
        """Completa matrícula, modelo e classificação com as bases locais. Altera e devolve `plane`."""
        return identify(plane, self.enrich.lookup_local(plane.hex, plane.flight))

    def status(self) -> dict[str, Any]:
        if self.supervisor:
            dongle = self.supervisor.dongle
            receiver = {
                "status": self.supervisor.status.value,
                "detail": self.supervisor.detail,
                "device": f"{dongle.manufacturer} {dongle.product}".strip() if dongle else None,
            }
        else:
            receiver = {"status": ReceiverStatus.RECEIVING.value, "detail": None, "device": "Simulador"}
        return {
            "receiver": receiver,
            "last_message_at": self.state.last_message_at,
            "simulated": self.simulate,
            "enrich": self.enrich.status(),
            "tiles": self.tiles.status(),
            "recording": self.recording.active,
        }

    async def details(self, hex_code: str) -> dict[str, Any] | None:
        return await self.describe(hex_code, self.state.snapshot(), self.state.trail(hex_code))

    async def describe(self, hex_code: str, planes: list[Aircraft], trail: list[TrailPoint]) -> dict[str, Any] | None:
        plane = next((a for a in planes if a.hex == hex_code), None)
        if plane is None:
            return None
        if self.simulate:
            info, route = self.enrich.lookup_local(hex_code, plane.flight), None
        else:
            info, route = await self.enrich.details(hex_code, plane.flight)
        identify(plane, info)
        return {
            "aircraft": plane.to_dict(),
            "info": asdict(info) if info else None,
            "route": asdict(route) if route else None,
            "trail": [asdict(point) for point in trail],
        }
