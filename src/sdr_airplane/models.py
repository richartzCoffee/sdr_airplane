"""Contratos de dados compartilhados. Não altere sem avisar a integração."""

from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any


class ReceiverStatus(StrEnum):
    SEARCHING = "procurando"
    STARTING = "iniciando"
    RECEIVING = "recebendo"
    NO_SIGNAL = "sem_sinal"
    BUSY = "ocupado"
    ERROR = "erro"


@dataclass
class Aircraft:
    """Estado de voo. None = dado ausente. Tempos em segundos."""

    hex: str  # minúsculas
    flight: str | None = None  # sem espaços nas pontas; vazio vira None
    lat: float | None = None
    lon: float | None = None
    alt_ft: int | None = None
    on_ground: bool = False
    speed_kt: float | None = None
    track: float | None = None
    vrate_fpm: int | None = None
    squawk: str | None = None
    category: str | None = None
    seen_s: float = 0.0
    seen_pos_s: float | None = None
    stale: bool = False  # posição com mais de 15 s
    rssi: float | None = None
    messages: int = 0
    registration: str | None = None
    type: str | None = None
    kind: str | None = None  # "helicopter" ou None: outra aeronave ou desconhecida
    agency: str | None = None  # "police", "fire" ou "security" (secretaria de segurança)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TrailPoint:
    ts: float  # UTC, segundos
    lat: float
    lon: float
    alt_ft: int | None = None


@dataclass
class AircraftInfo:
    """Dados das bases públicas."""

    hex: str
    registration: str | None = None  # com hífen, ex.: PS-ZZA
    type: str | None = None  # designador ICAO, ex.: E295
    model: str | None = None
    manufacturer: str | None = None
    year: int | None = None
    seats: int | None = None
    cva_valid_until: str | None = None  # ISO, AAAA-MM-DD
    operator: str | None = None
    photo_url: str | None = None
    kind: str | None = None  # como em Aircraft
    kind_source: str | None = None  # "anac", "tipo", "categoria" ou "admin"
    agency: str | None = None  # como em Aircraft
    agency_name: str | None = None  # nome do órgão público; nunca de pessoa física


@dataclass
class RouteInfo:
    """Rota provável, obtida pelo indicativo."""

    callsign: str
    airline: str | None = None
    origin_icao: str | None = None
    origin_name: str | None = None
    destination_icao: str | None = None
    destination_name: str | None = None
