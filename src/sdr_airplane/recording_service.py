"""Decide quando gravar, alimenta o gravador e o índice e faz a limpeza diária."""

import asyncio
import logging
import math
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from .clock import Clock
from .config import Config
from .models import Aircraft
from .passages import PassageIndex
from .recording import Recorder, RecordingStore, Replay, Timeline
from .retention import DAY, Retention
from .settings import Settings
from .state import AircraftState

log = logging.getLogger(__name__)

GIGABYTE = 1e9
MAINTENANCE_EVERY = 10.0
RETRY_AFTER = 3600.0  # após uma falha na limpeza ou na indexação
INDEX_STEP = 5.0  # intervalo entre os quadros de uma gravação antiga ao indexá-la
INDEX_BATCH = 60  # quadros


class CannotRecord(RuntimeError):
    """O texto é para o usuário."""


class RecordingService:
    def __init__(
        self,
        config: Config,
        settings: Settings,
        state: AircraftState,
        identify: Callable[[Aircraft], Aircraft],
        *,
        simulated: bool = False,
    ) -> None:
        self.path = config.data_dir / "recordings.sqlite"
        self.store = RecordingStore(self.path)
        self.index = PassageIndex(self.store)
        self.timeline = Timeline(self.store)
        self.clock = Clock(config.data_dir / "clock-confirmed.json")
        self.retention = Retention(self.store, settings, self.clock.ok)
        self.recorder = Recorder(self.store)
        self._settings = settings
        self._state = state
        self._identify = identify
        self._simulated = simulated
        self._auto = config.record_auto
        self._lock = threading.RLock()  # uma decisão de gravar por vez
        self._continuous = False  # a gravação ativa segue a opção de gravar sempre
        self._interrupted = False  # gravação manual parada por falta de espaço
        self._closed = False
        self._last_step: float | None = None
        self._disk_low = False
        self._failure: str | None = None  # falha ao gravar
        self._cleanup_failure: str | None = None
        self._index_error = ""
        self._index_live = not self.store.pending()
        self._cleaned_on: date | None = None

    @property
    def active(self) -> dict[str, Any] | None:
        return self.recorder.active

    @property
    def problem(self) -> str | None:
        """Texto para o painel do receptor."""
        values = self._settings.values
        if self._disk_low:
            return f"Pouco espaço no disco: menos de {values.min_free_gb:g} GB livres. A gravação está parada."
        if self._failure:
            return self._failure
        if (values.record_always or values.retention_days is not None) and not self.clock.ok():
            return (
                "A hora do computador não foi sincronizada. "
                "A gravação contínua e a exclusão de dados antigos esperam a hora certa."
            )
        return self._cleanup_failure

    async def start(self) -> None:
        """Ao iniciar o programa."""
        await asyncio.to_thread(self.clock.check)
        if self._auto and not self._settings.values.record_always:
            try:
                await self.begin()
            except (CannotRecord, sqlite3.Error) as error:
                log.error("A gravação não começou: %s", error)

    async def stop(self) -> None:
        """Ao encerrar o programa."""
        self._closed = True
        await asyncio.to_thread(self.retention.close)
        await self.end()
        await asyncio.to_thread(self.store.close)

    async def begin(self) -> int:
        """Inicia uma gravação. RuntimeError se já houver uma; CannotRecord se não houver espaço."""
        return await asyncio.to_thread(self._begin, time.time())

    async def end(self) -> bool:
        """Encerra a gravação. False se não havia uma."""
        return await asyncio.to_thread(self._end, time.time())

    async def run(self) -> None:
        await asyncio.gather(self._record(), self._maintain())

    # --- Gravação: a cada segundo ---

    async def _record(self) -> None:
        while True:
            now = time.time()
            planes = []
            if self.recorder.active or self._settings.values.record_always:
                planes = [self._identify(plane) for plane in self._state.snapshot(now)]
            await asyncio.to_thread(self._step, now, planes)
            await asyncio.sleep(1.0)

    def _step(self, now: float, planes: list[Aircraft]) -> None:
        with self._lock:
            if self._closed:
                return
            try:
                self._decide(now)
                self.recorder.add(now, planes)
                if not self.recorder.failing:
                    self._failure = None
            except (OSError, sqlite3.Error) as error:  # disco cheio, por exemplo: tenta de novo
                self._fail(error)
            self._last_step = now
            active = self.recorder.active
            if active and self._index_live:
                self._add_to_index(now, planes, active["id"])

    def _decide(self, now: float) -> None:
        """Inicia, troca ou encerra a gravação, conforme as opções, o disco e a hora."""
        always = self._settings.values.record_always
        self._check_disk()
        allowed = not self._disk_low and (not always or self.clock.ok())
        if active := self.recorder.active:
            previous = self._last_step or active["started_at"]
            # Com a hora mudada, os dados novos pareceriam antigos, ou o bloco abrangeria meses.
            stepped = not previous - 5 <= now <= previous + DAY
            if not allowed:
                self._interrupted = self._disk_low and not always
                self._finish(previous)
            elif self._continuous and not always:
                self._finish(now)
            elif stepped:
                self._finish(previous)
                self._start(now)
            elif always and _day(active["started_at"]) != _day(now):
                self._finish(now)
                self._start(now)
        elif allowed and (always or self._interrupted):
            self._start(now)
        self._continuous = always

    def _check_disk(self) -> None:
        limit = self._settings.values.min_free_gb * GIGABYTE
        free = shutil.disk_usage(self.path.parent).free
        self._disk_low = free < limit * (1.1 if self._disk_low else 1.0)

    def _start(self, now: float) -> int:
        recording_id = self.recorder.start(now, simulated=self._simulated)
        self._interrupted = False
        return recording_id

    def _finish(self, now: float) -> None:
        """Encerra mesmo se os últimos dados não couberem no disco."""
        try:
            self.recorder.stop(now)
        except sqlite3.Error as error:
            self._fail(error)
        if self._index_live:
            try:
                self.index.flush()
            except Exception as error:
                self._report_index(error)

    def _fail(self, error: Exception) -> None:
        text = f"Falha ao gravar em disco: {error}"
        if text != self._failure:
            log.error(text)
        self._failure = text

    def _begin(self, now: float) -> int:
        with self._lock:
            if self.recorder.active:
                raise RuntimeError("Já existe uma gravação ativa.")
            self._check_disk()
            if self._disk_low or (self._settings.values.record_always and not self.clock.ok()):
                raise CannotRecord(self.problem)
            self._last_step = now
            self._continuous = False
            return self._start(now)

    def _end(self, now: float) -> bool:
        with self._lock:
            active = self.recorder.active is not None or self._interrupted
            self._interrupted = False
            self._finish(now)
            return active

    def _add_to_index(self, now: float, planes: list[Aircraft], recording_id: int) -> None:
        try:
            self.index.add(now, planes, recording_id, simulated=self._simulated)
        except Exception as error:  # o índice pode ser refeito; a gravação, não
            self._report_index(error)

    def _report_index(self, error: Exception) -> None:
        if str(error) != self._index_error:
            log.error("Falha no índice de passagens: %s", error, exc_info=error)
        self._index_error = str(error)

    # --- Manutenção: hora, índice das gravações antigas e limpeza ---

    async def _maintain(self) -> None:
        retry_at = float("-inf")
        while True:
            clock_ok = await asyncio.to_thread(self.clock.check)
            if time.monotonic() >= retry_at:
                try:
                    if not self._index_live:
                        await self._index_old()
                    today = _day(time.time())
                    if clock_ok and today != self._cleaned_on:
                        await asyncio.to_thread(self.retention.run, time.time())
                        self._cleaned_on = today
                    self._cleanup_failure = None
                except Exception as error:  # nada se perde: a próxima vez continua daqui
                    retry_at = time.monotonic() + RETRY_AFTER
                    self._cleanup_failure = f"Falha ao organizar as gravações antigas: {error}"
                    log.exception("Falha ao organizar as gravações antigas")
            await asyncio.sleep(MAINTENANCE_EVERY)

    async def _index_old(self) -> None:
        """Indexa em ordem de tempo as gravações de versões anteriores.

        A gravação ativa entra na fila: o índice ao vivo só começa quando esta termina.
        """
        while pending := await asyncio.to_thread(self.store.pending):
            recording_id, until, simulated = pending[0]
            try:
                await self._index_recording(recording_id, until, simulated)
            except sqlite3.Error:
                raise
            except Exception:
                log.exception("A gravação %d não pôde ser indexada", recording_id)
            await asyncio.to_thread(self._indexed, recording_id)
        self._index_live = True

    def _indexed(self, recording_id: int) -> None:
        with self._lock:
            self.store.set_indexed(recording_id, None)
            self._index_live = not self.store.pending()

    async def _index_recording(self, recording_id: int, until: float | None, simulated: bool) -> None:
        try:
            replay = await asyncio.to_thread(Replay, self.store, recording_id)
        except KeyError:  # excluída enquanto isso
            return
        at = replay.start if until is None else until
        while span := await asyncio.to_thread(self.store.span, recording_id):
            if at > span[1]:  # em uma gravação ativa, `span` avança
                return
            # O último quadro cai no fim exato da gravação.
            count = min(INDEX_BATCH, math.ceil((span[1] - at) / INDEX_STEP) + 1)
            times = [min(at + i * INDEX_STEP, span[1]) for i in range(count)]
            frames = await asyncio.to_thread(lambda: [(t, replay.frame(t)) for t in times])
            for _, planes in frames:
                for plane in planes:
                    self._identify(plane)
                await asyncio.sleep(0)
            at = times[-1] + INDEX_STEP
            await asyncio.to_thread(self._index_frames, recording_id, simulated, frames, at)

    def _index_frames(
        self, recording_id: int, simulated: bool, frames: list[tuple[float, list[Aircraft]]], until: float
    ) -> None:
        for now, planes in frames:
            self.index.add(now, planes, recording_id, simulated=simulated)
        self.index.flush()
        self.store.set_indexed(recording_id, until)


def _day(ts: float) -> date:
    """Dia local. Compara datas, e não 24 h, por causa do horário de verão."""
    return datetime.fromtimestamp(ts).date()
