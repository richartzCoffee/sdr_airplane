"""Opções alteradas pelo admin na página. As demais ficam em config.toml."""

import json
import logging
import math
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Values:
    record_always: bool = False
    retention_days: int | None = None  # None: guardar para sempre
    min_free_gb: float = 1.0
    antenna_lat: float | None = None  # nunca sai deste computador, exceto para o admin
    antenna_lon: float | None = None


class Settings:
    """Pode ser usada por várias threads."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._values = self._read()

    @property
    def values(self) -> Values:
        return self._values

    def update(self, **changes: Any) -> Values:
        """Valida, grava e devolve as opções. ValueError, com texto para o usuário, se algo for inválido."""
        with self._lock:
            values = checked(self._values, changes)
            self._write(values)
            self._values = values
            return values

    def _read(self) -> Values:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            return checked(Values(), raw)
        except FileNotFoundError:
            return Values()
        except (OSError, ValueError, TypeError) as error:
            # Nunca apaga gravações por causa de um arquivo danificado: o padrão guarda para sempre.
            log.error("Opções ilegíveis em %s; valem os padrões: %s", self._path, error)
            return Values()

    def _write(self, values: Values) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=".settings.", dir=self._path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                json.dump(asdict(values), file, indent=1)
                file.flush()
                os.fsync(file.fileno())
            os.replace(name, self._path)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise


def checked(current: Values, changes: dict[str, Any]) -> Values:
    if not isinstance(changes, dict) or not changes.keys() <= asdict(current).keys():
        raise ValueError("Opção desconhecida.")
    values = replace(current, **changes)
    if not isinstance(values.record_always, bool):
        raise ValueError("Informe se a gravação é contínua.")
    days = values.retention_days
    if days is not None and (type(days) is not int or not 1 <= days <= 36500):
        raise ValueError("O prazo deve ser de 1 a 36500 dias, ou vazio para guardar para sempre.")
    if not _number(values.min_free_gb, 0.1, 100_000):
        raise ValueError("O espaço livre mínimo deve ser de pelo menos 0,1 GB.")
    if (values.antenna_lat is None) != (values.antenna_lon is None):
        raise ValueError("Informe a latitude e a longitude da antena.")
    if values.antenna_lat is not None and not (
        _number(values.antenna_lat, -90, 90) and _number(values.antenna_lon, -180, 180)
    ):
        raise ValueError("A posição da antena é inválida.")
    return values


def _number(value: Any, low: float, high: float) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high
