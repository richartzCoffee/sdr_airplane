"""Inicia, vigia e reinicia o readsb."""

import asyncio
import contextlib
import json
import logging
import signal
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from .config import Config
from .detector import Dongle, choose, librtlsdr_strings, resolve_index, scan
from .models import ReceiverStatus

log = logging.getLogger(__name__)

STABLE_AFTER = 60.0  # tempo de execução que zera a espera entre reinícios
STOP_TIMEOUT = 5.0
MAX_TICK = 0.5  # intervalo máximo entre verificações com o readsb ativo
OUTPUT_TAIL = 4000
ERROR_LINES = 12

NOT_FOUND = "Receptor RTL-SDR não encontrado. Conecte o receptor à USB."
NOT_INSTALLED = "O readsb não foi encontrado. Instale com: sudo apt install readsb rtl-sdr"
BUSY = "O receptor está em uso por outro programa. Verifique: systemctl status readsb"
NO_PERMISSION = "Sem permissão para usar o receptor. Instale as regras USB: sudo apt install rtl-sdr"
NO_SIGNAL = "Nenhuma mensagem ADS-B recebida. Verifique a antena."


class ReceiverSupervisor:
    """Mantém um readsb ativo enquanto houver receptor. Uso único: após stop(), crie outro."""

    def __init__(
        self,
        config: Config,
        *,
        scan_fn: Callable[[], list[Dongle]] = scan,
        strings_fn: Callable[[], list[tuple[str, str, str]]] = librtlsdr_strings,
        poll_interval: float = 2.0,
        backoff_initial: float = 1.0,
        backoff_max: float = 30.0,
        no_signal_after: float = 60.0,
    ) -> None:
        self._config = config
        self._scan = scan_fn
        self._strings = strings_fn
        self._poll_interval = poll_interval
        self._tick = min(poll_interval, MAX_TICK)
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._no_signal_after = no_signal_after

        self.json_path: Path = config.runtime_dir / "aircraft.json"
        self.status = ReceiverStatus.SEARCHING
        self.detail: str | None = None
        self.dongle: Dongle | None = None
        # Telemetria curta para o painel de saúde. Os tempos monotônicos evitam
        # confundir um ajuste do relógio com uma sequência de reinícios.
        self.restarts = 0
        self.reconnections = 0
        self.restart_times: deque[float] = deque(maxlen=100)
        self.reconnection_times: deque[float] = deque(maxlen=100)
        self.last_errors: list[str] = []

        self._backoff = backoff_initial
        self._output = ""
        self._process: asyncio.subprocess.Process | None = None
        self._started_once = False
        self._was_missing = False
        self._restart_requested = asyncio.Event()
        self._stopping = asyncio.Event()
        self._idle = asyncio.Event()  # run() não está ativo
        self._idle.set()

    async def run(self) -> None:
        if not self._idle.is_set():
            raise RuntimeError("run() já está em execução")
        self._idle.clear()
        try:
            while not self._stopping.is_set():
                await self._cycle()
        finally:
            self._set(ReceiverStatus.SEARCHING, None)
            self.dongle = None
            self._idle.set()

    async def stop(self) -> None:
        """Encerra o readsb iniciado aqui e espera run() terminar."""
        self._stopping.set()
        await self._idle.wait()

    async def restart(self) -> None:
        """Reinicia somente o readsb que este supervisor criou.

        A próxima volta do laço ignora a espera progressiva. Não procura nem
        sinaliza processos alheios, inclusive outro ``readsb`` do sistema.
        """
        if self._stopping.is_set():
            return
        self._restart_requested.set()
        process = self._process
        if process is not None and process.returncode is None:
            await self._terminate(process)

    async def _cycle(self) -> None:
        """Uma busca e, se houver receptor, uma execução do readsb."""
        dongles = self._scan()
        previous = self.dongle
        self.dongle = choose(dongles)
        if self.dongle is None:
            self._was_missing = self._was_missing or previous is not None
            self._backoff = self._backoff_initial
            self._set(ReceiverStatus.SEARCHING, NOT_FOUND)
            await self._sleep(self._poll_interval)
            return

        if self._was_missing:
            self.reconnections += 1
            self.reconnection_times.append(time.monotonic())
            self._was_missing = False

        self._set(ReceiverStatus.STARTING, "Iniciando o receptor.")
        failure = await self._execute(self.dongle, dongles)
        if self._restart_requested.is_set():
            self._restart_requested.clear()
            self._started_once = False  # reinício pedido não conta como falha
            return
        if failure is None or self._stopping.is_set():
            return
        self._set(*failure)
        await self._wait_backoff(self.dongle)
        self._restart_requested.clear()

    async def _execute(
        self, dongle: Dongle, dongles: list[Dongle]
    ) -> tuple[ReceiverStatus, str] | None:
        """Executa o readsb até o fim. Retorna a falha, ou None se parou ou o receptor saiu."""
        try:
            strings = await asyncio.to_thread(self._strings)
            index = resolve_index(dongle, dongles, strings)
        except LookupError:
            return ReceiverStatus.ERROR, "Não foi possível identificar o receptor entre os conectados."
        try:
            self._config.runtime_dir.mkdir(parents=True, exist_ok=True)
            self.json_path.unlink(missing_ok=True)
        except OSError as error:
            log.error("Falha ao preparar %s: %s", self.json_path, error)
            return ReceiverStatus.ERROR, f"Sem acesso à pasta {self._config.runtime_dir}."
        if self._stopping.is_set():
            return None

        try:
            process = await asyncio.create_subprocess_exec(
                self._config.readsb_path,
                "--device-type", "rtlsdr",
                "--device", str(index),
                f"--gain={self._config.gain}",  # com "=", aceita valor negativo
                "--quiet",
                "--write-json", str(self._config.runtime_dir),
                "--write-json-every", "1",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,  # Ctrl+C chega só por stop()
            )  # fmt: skip
        except FileNotFoundError:
            return ReceiverStatus.ERROR, NOT_INSTALLED
        except OSError as error:
            log.error("Falha ao iniciar %s: %s", self._config.readsb_path, error)
            return ReceiverStatus.ERROR, "Não foi possível executar o readsb. Verifique a instalação."

        log.info("readsb iniciado (pid %s, índice %s)", process.pid, index)
        if self._started_once:
            self.restarts += 1
            self.restart_times.append(time.monotonic())
        self._started_once = True
        self._process = process
        self._restart_requested.clear()  # um pedido anterior já está atendido
        self._output = ""
        started = time.monotonic()
        reader = asyncio.create_task(self._read_output(process.stdout))
        try:
            exited = await self._watch(process, dongle)
            if exited:
                # Limitado: um processo filho pode manter a saída aberta.
                await asyncio.wait([reader], timeout=1.0)
        finally:
            await self._terminate(process)
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            if self._process is process:
                self._process = None

        if time.monotonic() - started >= STABLE_AFTER:
            self._backoff = self._backoff_initial
        if not exited or not self._present(dongle):
            return None
        log.warning("readsb encerrou (código %s): %s", process.returncode, self._output.strip())
        self._remember_errors()
        return self._classify(process.returncode)

    async def _watch(self, process: asyncio.subprocess.Process, dongle: Dongle) -> bool:
        """Atualiza o estado. True se o readsb encerrou; False se deve ser encerrado."""
        messages = 0
        last_increase = time.monotonic()
        while process.returncode is None:
            if self._stopping.is_set():
                return False
            if not self._present(dongle):
                self._set(ReceiverStatus.SEARCHING, NOT_FOUND)
                return False
            current = self._read_messages()
            if current is not None and current > messages:
                last_increase = time.monotonic()
                self._set(ReceiverStatus.RECEIVING, None)
            elif time.monotonic() - last_increase >= self._no_signal_after:
                self._set(ReceiverStatus.NO_SIGNAL, NO_SIGNAL)
            if current is not None:
                messages = current
            await self._sleep(self._tick)
        return True

    async def _wait_backoff(self, dongle: Dongle) -> None:
        """Espera antes de reiniciar. Termina antes se o receptor for retirado."""
        deadline = time.monotonic() + self._backoff
        self._backoff = min(self._backoff * 2, self._backoff_max)
        while (
            (left := deadline - time.monotonic()) > 0
            and not self._stopping.is_set()
            and not self._restart_requested.is_set()
        ):
            if not self._present(dongle):
                return
            await self._sleep(min(left, self._tick))

    async def _terminate(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            process.send_signal(signal.SIGINT)
            await asyncio.wait_for(process.wait(), STOP_TIMEOUT)
        except ProcessLookupError:
            pass
        except TimeoutError:
            log.warning("readsb não respondeu ao SIGINT; enviando SIGKILL")
            process.kill()
            await process.wait()
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            raise

    async def _read_output(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(4096):
            self._output = (self._output + chunk.decode(errors="replace"))[-OUTPUT_TAIL:]

    def _classify(self, returncode: int | None) -> tuple[ReceiverStatus, str]:
        output = self._output.lower()
        if "busy" in output or "usb_claim_interface" in output:
            return ReceiverStatus.BUSY, BUSY
        if "usb_open error -3" in output or "permission" in output:
            return ReceiverStatus.ERROR, NO_PERMISSION
        return ReceiverStatus.ERROR, f"O readsb encerrou (código {returncode}). Nova tentativa em breve."

    def _remember_errors(self) -> None:
        lines = [line.strip() for line in self._output.splitlines() if line.strip()]
        self.last_errors = lines[-ERROR_LINES:]

    def _read_messages(self) -> int | None:
        try:
            messages = json.loads(self.json_path.read_bytes())["messages"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return messages if isinstance(messages, int) else None

    def _present(self, dongle: Dongle) -> bool:
        # devnum muda ao reconectar, então uma troca rápida também é percebida.
        return dongle in self._scan()

    async def _sleep(self, seconds: float) -> None:
        """Dorme, mas acorda com stop()."""
        try:
            await asyncio.wait_for(self._stopping.wait(), seconds)
        except TimeoutError:
            pass

    def _set(self, status: ReceiverStatus, detail: str | None) -> None:
        if status != self.status:
            log.info("Receptor: %s%s", status, f" ({detail})" if detail else "")
        self.status, self.detail = status, detail
