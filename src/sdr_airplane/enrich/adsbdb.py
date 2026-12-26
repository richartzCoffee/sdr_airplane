"""Cliente da API adsbdb, com cache persistente e limite de consultas."""

import asyncio
import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from ..models import AircraftInfo, RouteInfo
from .db import normalize_hex, open_database

USER_AGENT = "sdr-airplane/0.1.0"
AIRCRAFT_TTL = 30 * 86400
ROUTE_TTL = 86400
NOT_FOUND_TTL = 86400
PAUSE_AFTER_429 = 300

_log = logging.getLogger(__name__)
_CALLSIGN = re.compile(r"[A-Z0-9]{3,8}")
_TIMEOUT = aiohttp.ClientTimeout(total=10)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS responses (
    kind TEXT, key TEXT, saved_at REAL NOT NULL, data TEXT, PRIMARY KEY (kind, key)
) WITHOUT ROWID;
"""

type _Result = AircraftInfo | RouteInfo | None


class AdsbdbClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        cache_path: Path,
        *,
        base_url: str = "https://api.adsbdb.com/v0",
        enabled: bool = True,
        min_interval: float = 1.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._enabled = enabled
        self._min_interval = min_interval
        self._clock = clock
        self._last_request: float | None = None
        self._paused_until = 0.0
        self._turn = asyncio.Lock()
        self._pending: dict[tuple[str, str], asyncio.Task[_Result]] = {}
        self._cache: sqlite3.Connection | None = None
        try:
            # Espera curta: o cache é usado dentro do laço assíncrono.
            self._cache = open_database(cache_path, _SCHEMA, timeout=0.1)
        except (sqlite3.Error, OSError) as exc:
            _log.warning("Cache da adsbdb indisponível: %s", exc)

    async def aircraft(self, hex: str) -> AircraftInfo | None:
        key = normalize_hex(hex)
        if key is None:
            return None
        return await self._get("aircraft", key.upper(), _parse_aircraft)

    async def route(self, callsign: str) -> RouteInfo | None:
        key = callsign.strip().upper()
        if not _CALLSIGN.fullmatch(key):
            return None
        return await self._get("callsign", key, _parse_route)

    async def close(self) -> None:
        """Cancela as consultas em curso e fecha o cache."""
        tasks = list(self._pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._cache:
            self._cache.close()
            self._cache = None

    async def _get(self, kind: str, key: str, parse: Callable[[str, Any], _Result]) -> Any:
        found, result = self._read_cache(kind, key)
        if found or not self._enabled or self._clock() < self._paused_until:
            return result
        task = self._pending.get((kind, key))
        if task is None:
            task = asyncio.create_task(self._fetch(kind, key, parse))
            self._pending[kind, key] = task
            task.add_done_callback(lambda _: self._pending.pop((kind, key), None))
        # Se um dos interessados desistir, os outros ainda recebem a resposta.
        return await asyncio.shield(task)

    async def _fetch(self, kind: str, key: str, parse: Callable[[str, Any], _Result]) -> _Result:
        async with self._turn:  # uma consulta por vez
            if self._last_request is not None:
                wait = self._last_request + self._min_interval - self._clock()
                if wait > 0:
                    # O limite protege contra um relógio que voltou no tempo.
                    await asyncio.sleep(min(wait, self._min_interval))
            if self._clock() < self._paused_until:
                return None
            try:
                async with self._session.get(
                    f"{self._base_url}/{kind}/{key}", headers={"User-Agent": USER_AGENT}, timeout=_TIMEOUT
                ) as response:
                    if response.status == 429:
                        self._paused_until = self._clock() + PAUSE_AFTER_429
                        _log.warning("A adsbdb pediu uma pausa; sem consultas por %d s", PAUSE_AFTER_429)
                        return None
                    if response.status == 404:
                        result = None
                    elif response.status == 200:
                        result = parse(key, await response.json(content_type=None))
                    else:
                        _log.warning("A adsbdb respondeu com o código %d", response.status)
                        return None
            except (aiohttp.ClientError, TimeoutError, OSError, RuntimeError, ValueError) as exc:
                # RuntimeError: sessão já fechada. ValueError: JSON fora do formato.
                _log.warning("Falha na consulta à adsbdb: %s", type(exc).__name__)
                return None
            finally:
                self._last_request = self._clock()
            self._write_cache(kind, key, result)
            return result

    def _read_cache(self, kind: str, key: str) -> tuple[bool, _Result]:
        """(True, None) indica um "não encontrado" ainda válido."""
        if self._cache is None:
            return False, None
        try:
            row = self._cache.execute(
                "SELECT saved_at, data FROM responses WHERE kind = ? AND key = ?", (kind, key)
            ).fetchone()
            if row is None:
                return False, None
            saved_at, data = row
            if data is None:
                ttl = NOT_FOUND_TTL
            else:
                ttl = AIRCRAFT_TTL if kind == "aircraft" else ROUTE_TTL
            if not 0 <= self._clock() - saved_at < ttl:
                return False, None
            if data is None:
                return True, None
            model = AircraftInfo if kind == "aircraft" else RouteInfo
            return True, model(**json.loads(data))
        except (sqlite3.Error, ValueError, TypeError) as exc:
            _log.warning("Falha ao ler o cache da adsbdb: %s", exc)
            return False, None

    def _write_cache(self, kind: str, key: str, result: _Result) -> None:
        if self._cache is None:
            return
        data = None if result is None else json.dumps(asdict(result))
        try:
            with self._cache:
                self._cache.execute(
                    "INSERT OR REPLACE INTO responses VALUES (?, ?, ?, ?)", (kind, key, self._clock(), data)
                )
        except sqlite3.Error as exc:
            _log.warning("Falha ao gravar o cache da adsbdb: %s", exc)


def _parse_aircraft(key: str, body: Any) -> AircraftInfo:
    data = _object(_object(body, "response"), "aircraft")
    # Sem o código do operador, registered_owner pode ser o nome de uma pessoa.
    operator = _text(data, "registered_owner") if _text(data, "registered_owner_operator_flag_code") else None
    return AircraftInfo(
        hex=key.lower(),
        registration=_text(data, "registration"),
        type=_text(data, "icao_type"),
        model=_text(data, "type"),
        manufacturer=_text(data, "manufacturer"),
        operator=operator,
        photo_url=_https(data, "url_photo") or _https(data, "url_photo_thumbnail"),
    )


def _parse_route(key: str, body: Any) -> RouteInfo:
    data = _object(_object(body, "response"), "flightroute")
    origin, destination = _object(data, "origin"), _object(data, "destination")
    airline = data.get("airline")  # null quando o indicativo não é de uma empresa
    return RouteInfo(
        callsign=key,
        airline=_text(airline, "name") if isinstance(airline, dict) else None,
        origin_icao=_text(origin, "icao_code"),
        origin_name=_text(origin, "name"),
        destination_icao=_text(destination, "icao_code"),
        destination_name=_text(destination, "name"),
    )


def _object(body: Any, name: str) -> dict[str, Any]:
    value = body.get(name) if isinstance(body, dict) else None
    if not isinstance(value, dict):
        raise ValueError(f"resposta sem o objeto {name}")
    return value


def _text(data: dict[str, Any], name: str) -> str | None:
    value = data.get(name)
    return value.strip() or None if isinstance(value, str) else None


def _https(data: dict[str, Any], name: str) -> str | None:
    url = _text(data, name)
    if url is None:
        return None
    parts = urlsplit(url)
    return url if parts.scheme == "https" and parts.netloc else None
