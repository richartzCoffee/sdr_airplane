"""Situação do receptor e do sistema."""

import asyncio
import json
import logging
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .models import ReceiverStatus

log = logging.getLogger(__name__)

INTERVAL = 10.0
FAILURE_WINDOW = 7 * 86400.0
REPEAT_WINDOW = 600.0
RESTART_WINDOW = 600.0
RESTARTS_WARNING = 3
RECONNECTS_WARNING = 3
HOT_C = 80.0
TOO_HOT_C = 90.0
NOISY_DBFS = -15.0  # ruído de fundo; o normal fica perto de -35
STATS_MAX_AGE = 180.0  # mais velho, é de uma execução anterior
GIGABYTE = 1_000_000_000


class HealthMonitor:
    """Coleta diagnósticos lentos fora do laço e guarda falhas recentes."""

    def __init__(
        self,
        config: Any,
        radar: Any,
        *,
        interval: float = INTERVAL,
        clock: Callable[[], float] = time.time,
        disk_usage: Callable[[str | Path], Any] | None = None,
        thermal_root: Path = Path("/sys/class/thermal"),
        throttled: Callable[[], int | None] | None = None,
    ) -> None:
        self._config = config
        self._radar = radar
        self._interval = interval
        self._clock = clock
        self._disk_usage = disk_usage or shutil.disk_usage
        self._thermal_root = thermal_root
        self._throttled = throttled or _throttled
        self._path = Path(config.data_dir) / "health.sqlite"
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._active: dict[str, int] = {}
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._last_restart = float("-inf")
        self._failures: list[dict[str, Any]] = []
        self._problem = ""
        self._items: list[dict[str, Any]] = _unknown_items()
        self._level = "ok"
        self._summary = "Tudo certo."

    async def start(self) -> None:
        """Faz a primeira coleta antes de atender a página."""
        await self._collect_safely()
        self._task = asyncio.create_task(self._run(), name="saúde do receptor")

    async def stop(self) -> None:
        self._closed = True
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        await asyncio.to_thread(self.close)

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            await self._collect_safely()

    async def _collect_safely(self) -> None:
        """Um defeito no painel nunca impede o radar de funcionar."""
        try:
            await asyncio.to_thread(self.collect)
        except Exception:
            log.exception("Falha no painel do receptor")

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def collect(self) -> dict[str, Any]:
        """Lê as fontes uma vez. Deve ser chamado em uma thread no servidor."""
        now = self._clock()
        items = self._collect_items(now)  # sem a trava: pode esperar outro programa
        with self._lock:
            if self._closed:
                return {}
            try:
                self._open()
                self._update_failures(items, now)
                self._failures = self._read_failures(now)
                self._problem = ""
            except (OSError, sqlite3.Error) as error:
                if str(error) != self._problem:
                    log.error("Falha no registro de falhas do receptor: %s", error)
                self._problem = str(error)
                self._drop_connection()
            self._items = items
            levels = {item["level"] for item in items}
            if "error" in levels:
                self._level, self._summary = "error", "Falha no receptor ou no computador."
            elif "warning" in levels:
                self._level, self._summary = "warning", "Atenção: há itens que precisam de verificação."
            else:
                self._level, self._summary = "ok", "Tudo certo."
            return self.payload(admin=True)

    def payload(self, *, admin: bool) -> dict[str, Any]:
        with self._lock:
            result: dict[str, Any] = {"level": self._level, "summary": self._summary}
            if admin:
                result["items"] = [dict(item) for item in self._items]
                result["failures"] = self.failures()
            return result

    def failures(self) -> list[dict[str, Any]]:
        """As falhas dos últimos 7 dias, como na última coleta."""
        with self._lock:
            return [dict(failure) for failure in self._failures]

    def _read_failures(self, now: float) -> list[dict[str, Any]]:
        assert self._conn is not None
        rows = self._conn.execute(
            "SELECT id, title, text, start, ending, count FROM failures"
            " WHERE ending IS NULL OR ending >= ? ORDER BY start DESC LIMIT 200",
            (now - FAILURE_WINDOW,),
        ).fetchall()
        return [
            {"id": row[0], "title": row[1], "text": row[2], "start": row[3], "end": row[4], "count": row[5]}
            for row in rows
        ]

    def _drop_connection(self) -> None:
        """Depois de um erro, a próxima coleta abre a base de novo."""
        self._active.clear()
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def restart_allowed(self) -> bool:
        """Reserva o intervalo entre pedidos de reinício."""
        with self._lock:
            now = time.monotonic()
            if now - self._last_restart < 10.0:
                return False
            self._last_restart = now
            return True

    def report(self) -> str:
        """Texto deliberadamente sem configuração, posições ou dados pessoais."""
        with self._lock:
            lines = [
                "Relatório de diagnóstico do sdr-airplane",
                f"Gerado (UTC): {_iso(self._clock())}",
                f"Situação: {self._summary}",
                "",
            ]
            for item in self._items:
                lines.append(f"{item['title']}: {item['level']} — {item['text']}")
                if item["cause"]:
                    lines.append(f"  Causa provável: {item['cause']}")
                if item["action"]:
                    lines.append(f"  Ação: {item['action']}")
            failures = self.failures()
            if failures:
                lines.extend(["", "Falhas dos últimos 7 dias:"])
                for failure in failures:
                    end = "em curso" if failure["end"] is None else _iso(failure["end"])
                    lines.append(
                        f"- {failure['title']}: {_iso(failure['start'])} até {end}; "
                        f"ocorrências: {failure['count']}"
                    )
            return _mask("\n".join(lines)) + "\n"

    def _open(self) -> None:
        if self._conn is not None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, timeout=5, check_same_thread=False)
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS failures (
                rowid INTEGER PRIMARY KEY,
                id TEXT NOT NULL,
                title TEXT NOT NULL,
                text TEXT NOT NULL,
                start REAL NOT NULL,
                ending REAL,
                seen REAL NOT NULL,
                count INTEGER NOT NULL
            )"""
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS failures_recent ON failures (id, start DESC)")
        # Depois de uma queda, o último instante registrado é o fim honesto
        # da falha que estava em curso; não a estendemos até o novo início.
        self._conn.execute("UPDATE failures SET ending = seen WHERE ending IS NULL")
        self._conn.execute("DELETE FROM failures WHERE ending < ?", (self._clock() - 2 * FAILURE_WINDOW,))
        self._conn.commit()

    def _collect_items(self, now: float) -> list[dict[str, Any]]:
        stats = _read_stats(Path(self._config.runtime_dir) / "stats.json", now)
        return [
            self._usb(now),
            self._decoder(now),
            self._signal(now, stats),
            self._computer(),
            self._clock_item(),
            self._recording(now),
            self._internet(),
        ]

    def _usb(self, now: float) -> dict[str, Any]:
        supervisor = getattr(self._radar, "supervisor", None)
        if supervisor is None:
            return _item("usb", "Receptor USB", "unknown", "A simulação não usa receptor USB.")
        status = getattr(supervisor, "status", None)
        detail = str(getattr(supervisor, "detail", "") or "").lower()
        if status == ReceiverStatus.BUSY:
            return _item(
                "usb", "Receptor USB", "error", "Receptor USB ocupado.",
                "Outro programa está usando o RTL-SDR.",
                "Pare o outro programa ou o serviço readsb que está usando o receptor.",
            )
        if "permiss" in detail or "usb_open error -3" in detail:
            return _item(
                "usb", "Receptor USB", "error", "Sem permissão para usar o receptor USB.",
                "A conta do serviço não tem acesso ao RTL-SDR.",
                "Confira as regras USB e o grupo plugdev; depois reinicie o serviço.",
            )
        if status == ReceiverStatus.SEARCHING and not detail:
            return _item("usb", "Receptor USB", "unknown", "Procurando o receptor USB.")
        if status == ReceiverStatus.SEARCHING:
            return _item(
                "usb", "Receptor USB", "error", "Receptor USB não encontrado.",
                "O RTL-SDR está desconectado ou não foi reconhecido.",
                "Conecte o receptor, confira o cabo e tente outra porta USB.",
            )
        reconnections = _recent(getattr(supervisor, "reconnection_times", ()), now)
        if reconnections >= RECONNECTS_WARNING:
            return _item(
                "usb", "Receptor USB", "warning", "O receptor USB reconectou várias vezes.",
                "Pode haver mau contato no cabo, na porta USB ou falta de energia.",
                "Confira cabo, fonte de energia e conectores do receptor.",
            )
        return _item("usb", "Receptor USB", "ok", "Receptor USB conectado.")

    def _decoder(self, now: float) -> dict[str, Any]:
        supervisor = getattr(self._radar, "supervisor", None)
        if supervisor is None:
            return _item("decoder", "Decodificador", "unknown", "A simulação não usa o readsb.")
        status = getattr(supervisor, "status", None)
        detail = str(getattr(supervisor, "detail", "") or "")
        lower = detail.lower()
        if "não foi encontrado" in lower and "readsb" in lower:
            return _item(
                "decoder", "Decodificador", "error", "O readsb não foi encontrado.",
                "O programa que decodifica ADS-B não está instalado.",
                "Instale readsb e rtl-sdr; depois reinicie o serviço.",
            )
        lines = getattr(supervisor, "last_errors", ())
        if status in (ReceiverStatus.SEARCHING, ReceiverStatus.BUSY) or "permiss" in lower:
            return _item("decoder", "Decodificador", "unknown", "O readsb espera o receptor USB.")
        if status == ReceiverStatus.ERROR:
            return _item(
                "decoder", "Decodificador", "error",
                "O readsb não está funcionando." + (f" Última mensagem: {lines[-1][:200]}" if lines else ""),
                detail or "O decodificador não iniciou ou parou.",
                "Veja o relatório de diagnóstico e reinicie o receptor.",
            )
        restarts = _recent(getattr(supervisor, "restart_times", ()), now)
        if restarts >= RESTARTS_WARNING:
            cause = str(lines[-1]) if lines else "O decodificador está parando ou falhando."
            return _item(
                "decoder", "Decodificador", "warning", "O readsb está reiniciando com frequência.",
                cause,
                "Veja o relatório de diagnóstico e confira o receptor USB.",
            )
        if status == ReceiverStatus.STARTING:
            return _item("decoder", "Decodificador", "unknown", "O readsb está iniciando.")
        return _item("decoder", "Decodificador", "ok", "O readsb está em execução.")

    def _signal(self, now: float, stats: dict[str, float] | None) -> dict[str, Any]:
        supervisor = getattr(self._radar, "supervisor", None)
        status = getattr(supervisor, "status", None) if supervisor is not None else None
        if status == ReceiverStatus.NO_SIGNAL:
            return _no_signal()
        last = getattr(getattr(self._radar, "state", None), "last_message_at", None)
        if isinstance(last, (int, float)) and now - last >= 60.0:
            return _no_signal()
        if stats is None:
            if isinstance(last, (int, float)) and now - last < 60.0:
                return _item("signal", "Sinal", "unknown", "Há mensagens recentes, mas as estatísticas do readsb não estão disponíveis.")
            return _item("signal", "Sinal", "unknown", "As estatísticas de sinal do readsb não estão disponíveis.")
        messages = stats.get("messages")
        if messages == 0:
            return _no_signal()
        processed = stats.get("samples_processed", 0)
        lost = stats.get("samples_dropped", 0) + stats.get("samples_lost", 0)
        if processed > 0 and lost * 1000 > processed:
            return _item(
                "signal", "Sinal", "warning", "Amostras de rádio estão sendo perdidas.",
                "O computador ou a ligação USB não está acompanhando os dados do receptor.",
                "Feche programas pesados e use outra porta USB, sem extensão.",
            )
        if messages is None:
            return _item("signal", "Sinal", "unknown", "O readsb não informou a quantidade de mensagens.")
        if stats.get("strong_signals", 0) * 10 > messages:
            return _item(
                "signal", "Sinal", "warning", "Sinal forte demais.",
                "Muitos sinais estão saturando o receptor.",
                "Reduza o ganho no arquivo de configuração ou afaste a antena de fontes de interferência.",
            )
        if stats.get("noise", float("-inf")) > NOISY_DBFS:
            return _item(
                "signal", "Sinal", "warning", "Há muito ruído no sinal.",
                "Um aparelho próximo pode interferir, ou o ganho está alto demais.",
                "Afaste a antena de fontes e aparelhos eletrônicos e confira os conectores.",
            )
        text = f"{messages:.0f} mensagens ADS-B no último minuto."
        try:
            located = sum(plane.lat is not None for plane in self._radar.state.snapshot(now))
        except Exception:
            return _item("signal", "Sinal", "ok", text)
        planes = {0: "Nenhuma aeronave", 1: "1 aeronave"}.get(located, f"{located} aeronaves")
        return _item("signal", "Sinal", "ok", f"{text} {planes} com posição agora.")

    def _computer(self) -> dict[str, Any]:
        disk: Any = None
        try:
            disk = self._disk_usage(Path(self._config.data_dir))
        except OSError:
            pass
        minimum = getattr(getattr(self._radar, "settings", None), "values", None)
        min_free = getattr(minimum, "min_free_gb", None)
        if disk is not None and isinstance(min_free, (int, float)) and disk.free < min_free * GIGABYTE:
            return _item(
                "computer", "Computador", "error", "Pouco espaço livre no disco.",
                f"Há menos de {min_free:g} GB livres para as gravações.",
                "Libere espaço em outro local ou aumente o disco; o radar não apaga dados fora do prazo.",
            )
        temperature = _temperature(self._thermal_root)
        power = self._throttled()
        if power is not None and power & 0x1:
            return _item(
                "computer", "Computador", "warning", "Energia insuficiente detectada.",
                "O Raspberry Pi está com tensão baixa neste momento.",
                "Use uma fonte de alimentação adequada e confira o cabo de energia.",
            )
        if power is not None and power & 0x1_0000:
            return _item(
                "computer", "Computador", "warning", "Houve falta de energia suficiente no Raspberry Pi.",
                "O Raspberry Pi registrou tensão baixa desde que ligou.",
                "Use uma fonte de alimentação adequada e confira o cabo de energia.",
            )
        if temperature is not None and temperature >= TOO_HOT_C:
            return _item(
                "computer", "Computador", "error", f"Temperatura muito alta: {temperature:.0f} °C.",
                "O computador pode reduzir o desempenho ou interromper a recepção para se proteger.",
                "Melhore a ventilação e confira a ventoinha, se houver.",
            )
        if temperature is not None and temperature >= HOT_C:
            return _item(
                "computer", "Computador", "warning", f"Temperatura alta: {temperature:.0f} °C.",
                "O computador está mais quente que o recomendado.",
                "Melhore a ventilação e confira a ventoinha, se houver.",
            )
        if disk is None and temperature is None and power is None:
            return _item("computer", "Computador", "unknown", "Não foi possível medir disco, temperatura ou energia.")
        if temperature is None and power is None:
            return _item("computer", "Computador", "unknown", "O disco está acessível; temperatura e energia não estão disponíveis neste computador.")
        return _item("computer", "Computador", "ok", "Disco, temperatura e energia sem problema conhecido.")

    def _clock_item(self) -> dict[str, Any]:
        clock = getattr(getattr(self._radar, "recording", None), "clock", None)
        if clock is None or not callable(getattr(clock, "ok", None)):
            return _item("clock", "Relógio", "unknown", "Não foi possível conferir a hora do computador.")
        try:
            correct = clock.ok()
        except OSError:
            correct = None
        if correct is None:
            return _item("clock", "Relógio", "unknown", "Não foi possível conferir a hora do computador.")
        if not correct:
            return _item(
                "clock", "Relógio", "warning", "A hora do computador não está sincronizada.",
                "Após ligar sem internet, a hora pode estar errada.",
                "Conecte à internet ou confirme a hora correta no painel Admin.",
            )
        return _item("clock", "Relógio", "ok", "Hora do computador sincronizada.")

    def _recording(self, now: float) -> dict[str, Any]:
        recording = getattr(self._radar, "recording", None)
        if recording is None:
            return _item("recording", "Gravação", "unknown", "O serviço de gravação não está disponível.")
        problem = getattr(recording, "problem", None)
        if problem:
            return _item(
                "recording", "Gravação", "error", "Há um problema na gravação.",
                str(problem),
                "Confira espaço em disco e a hora do computador; veja o relatório se continuar.",
            )
        active = getattr(recording, "active", None)
        always = bool(getattr(getattr(self._radar, "settings", None), "values", None) and getattr(self._radar.settings.values, "record_always", False))
        last_step = getattr(recording, "_last_step", None)
        if always and active is None and last_step is None:
            return _item("recording", "Gravação", "unknown", "A gravação contínua está começando.")
        if active is not None and isinstance(last_step, (int, float)) and now - last_step > 15.0:
            return _item(
                "recording", "Gravação", "error", "A gravação está atrasada.",
                "O gravador não atualiza há mais de 15 segundos.",
                "Veja o espaço em disco e reinicie o serviço se o atraso continuar.",
            )
        if always and active is None:
            return _item(
                "recording", "Gravação", "error", "A gravação contínua está parada.",
                "A opção de gravar sempre está ativa, mas não há gravação em curso.",
                "Confira espaço em disco e a hora do computador.",
            )
        if active is not None:
            return _item("recording", "Gravação", "ok", "Gravação em andamento.")
        return _item("recording", "Gravação", "ok", "Gravação manual está parada.")

    def _internet(self) -> dict[str, Any]:
        enrich = getattr(self._radar, "enrich", None)
        tiles = getattr(self._radar, "tiles", None)
        try:
            enrich_status = enrich.status() if enrich is not None else None
        except Exception:
            enrich_status = None
        try:
            tiles_status = tiles.status() if tiles is not None else None
        except Exception:
            tiles_status = None
        enrich_error = enrich_status.get("error") if isinstance(enrich_status, dict) else None
        if enrich_error:
            return _item(
                "internet", "Internet e bases", "warning", "As consultas ou bases externas não estão disponíveis.",
                str(enrich_error),
                "Confira a internet. A recepção ADS-B continua funcionando sem ela.",
            )
        if isinstance(tiles_status, dict) and tiles_status.get("enabled") is False:
            return _item(
                "internet", "Internet e bases", "unknown", "O acesso externo ao mapa está desligado.",
                "O mapa usa apenas imagens já salvas.",
                "Ative o mapa externo na configuração se quiser atualizá-lo.",
            )
        if enrich_status is None and tiles_status is None:
            return _item("internet", "Internet e bases", "unknown", "Não foi possível conferir mapas e bases externas.")
        return _item("internet", "Internet e bases", "ok", "Nenhum problema conhecido com mapas e bases externas.")

    def _update_failures(self, items: list[dict[str, Any]], now: float) -> None:
        assert self._conn is not None
        current = {item["id"]: item for item in items if item["level"] in {"warning", "error"}}
        for item_id, rowid in list(self._active.items()):
            if item_id not in current:
                self._conn.execute("UPDATE failures SET ending = ?, seen = ? WHERE rowid = ?", (now, now, rowid))
                self._active.pop(item_id)
        for item_id, item in current.items():
            rowid = self._active.get(item_id)
            if rowid is not None:
                self._conn.execute(
                    "UPDATE failures SET title = ?, text = ?, seen = ? WHERE rowid = ?",
                    (item["title"], item["text"], now, rowid),
                )
                continue
            previous = self._conn.execute(
                "SELECT rowid, ending FROM failures WHERE id = ? ORDER BY start DESC LIMIT 1", (item_id,)
            ).fetchone()
            if previous and previous[1] is not None and now - previous[1] <= REPEAT_WINDOW:
                rowid = int(previous[0])
                self._conn.execute(
                    "UPDATE failures SET title = ?, text = ?, ending = NULL, seen = ?, count = count + 1 WHERE rowid = ?",
                    (item["title"], item["text"], now, rowid),
                )
            else:
                cursor = self._conn.execute(
                    "INSERT INTO failures (id, title, text, start, ending, seen, count) VALUES (?, ?, ?, ?, NULL, ?, 1)",
                    (item_id, item["title"], item["text"], now, now),
                )
                rowid = int(cursor.lastrowid)
            self._active[item_id] = rowid
        self._conn.commit()


def _item(item_id: str, title: str, level: str, text: str, cause: str = "", action: str = "") -> dict[str, str]:
    return {"id": item_id, "title": title, "level": level, "text": text, "cause": cause, "action": action}


def _unknown_items() -> list[dict[str, str]]:
    return [_item(item_id, title, "unknown", "Aguardando a primeira coleta.") for item_id, title in (
        ("usb", "Receptor USB"), ("decoder", "Decodificador"), ("signal", "Sinal"),
        ("computer", "Computador"), ("clock", "Relógio"), ("recording", "Gravação"),
        ("internet", "Internet e bases"),
    )]


def _no_signal() -> dict[str, str]:
    return _item(
        "signal", "Sinal", "warning", "Sem sinal ADS-B.",
        "A antena pode estar solta ou não haver aviões por perto.",
        "Confira antena e conectores; se estiverem bons, aguarde alguns minutos.",
    )


def _recent(values: Any, now: float) -> int:
    try:
        values = tuple(value for value in values if isinstance(value, (int, float)))
        # O supervisor usa relógio monotônico; testes e versões mais antigas
        # podem fornecer instantes UTC. Aceitamos ambos sem misturá-los.
        reference = time.monotonic() if values and max(values) < 10_000_000 else now
        return sum(reference - value <= RESTART_WINDOW for value in values)
    except TypeError:
        return 0


def _read_stats(path: Path, now: float) -> dict[str, float] | None:
    """Os números do último minuto. None se não houver um minuto completo e recente."""
    try:
        period = json.loads(path.read_text(encoding="utf-8"))["last1min"]
        local = period.get("local") or {}
        if abs(now - period["end"]) > STATS_MAX_AGE:
            return None
        found = {"messages": period.get("messages")} | {
            name: local.get(name)
            for name in ("samples_processed", "samples_dropped", "samples_lost", "strong_signals", "noise")
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return {name: value for name, value in found.items() if type(value) in (int, float)} or None


def _temperature(root: Path) -> float | None:
    values: list[float] = []
    for path in root.glob("thermal_zone*/temp"):
        try:
            value = float(path.read_text(encoding="ascii"))
        except (OSError, ValueError):  # este sensor não responde; os outros podem servir
            continue
        if value > 1000:
            value /= 1000
        if -30 <= value <= 150:
            values.append(value)
    return max(values, default=None)


def _throttled() -> int | None:
    for path in Path("/sys/devices/platform/soc").glob("*/get_throttled"):
        try:
            return _parse_throttled(path.read_text(encoding="ascii"))
        except (OSError, ValueError):
            continue
    try:
        result = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_throttled(result.stdout) if result.returncode == 0 else None


def _parse_throttled(value: str) -> int | None:
    try:
        return int(value.strip().split("=", 1)[-1], 0)
    except ValueError:
        return None


def _iso(value: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))


_ADDRESS = re.compile(
    r"\b\d{1,3}(?:\.\d{1,3}){3}\b|\b(?:[0-9a-f]{1,4}:){3,7}:?[0-9a-f]{0,4}\b"
    r"|\b[0-9a-f]{1,4}(?::[0-9a-f]{1,4})*::[0-9a-f:]*",
    re.IGNORECASE,
)


def _mask(text: str) -> str:
    """As mensagens de erro podem trazer a pasta de uma pessoa, um endereço ou uma posição."""
    text = re.sub(r"/(home|Users)/[^/\s]+", r"/\1/…", text)
    return re.sub(r"-?\b\d{1,3}[.,]\d{3,}\b", "[número]", _ADDRESS.sub("[endereço]", text))
