"""Junta as bases locais e a API, e mantém as bases locais atualizadas."""

import asyncio
import gzip
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

import aiohttp

from ..config import Config
from ..identity import Identity, IdentityStore
from ..models import AircraftInfo, RouteInfo
from .adsbdb import USER_AGENT, AdsbdbClient
from .db import RAB, TAR1090, AircraftDB, normalize_hex

TAR1090_URL = "https://github.com/wiedehopf/tar1090-db/raw/refs/heads/csv/aircraft.csv.gz"
RAB_URL = "https://sistemas.anac.gov.br/dadosabertos/Aeronaves/RAB/dados_aeronaves.csv"
ADSBDB_URL = "https://api.adsbdb.com/v0"

MAX_AGE = 7 * 86400
CHECK_INTERVAL = 3600
RETRY_INTERVAL = 900
MAX_DOWNLOAD_BYTES = 500_000_000
DETAILS_TIMEOUT = 8.0
_BRAZILIAN_HEX = range(0xE40000, 0xE80000)

_log = logging.getLogger(__name__)
_NAMES = {TAR1090: "tar1090-db", RAB: "ANAC"}
_DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=60)


class EnrichmentService:
    def __init__(
        self,
        config: Config,
        session: aiohttp.ClientSession,
        *,
        tar1090_url: str = TAR1090_URL,
        rab_url: str = RAB_URL,
        adsbdb_url: str = ADSBDB_URL,
    ) -> None:
        self._session = session
        self._data_dir = config.data_dir
        self._urls = {TAR1090: tar1090_url, RAB: rab_url}
        self._errors: dict[str, str] = {}
        self._updater: asyncio.Task[None] | None = None
        self._queries: set[asyncio.Task[Any]] = set()
        self._db: AircraftDB | None = None
        self._identity: IdentityStore | None = None
        try:
            self._db = AircraftDB(self._data_dir / "aircraft.sqlite")
        except (sqlite3.Error, OSError) as exc:
            # A recepção deve continuar mesmo sem as bases.
            self._errors["db"] = f"Não foi possível abrir a base de aeronaves: {exc}"
            _log.error("%s", self._errors["db"])
        self._api = AdsbdbClient(
            session, self._data_dir / "adsbdb.sqlite", base_url=adsbdb_url, enabled=config.adsbdb_enabled
        )

    async def start(self) -> None:
        if self._updater is None and self._db is not None:
            self._updater = asyncio.create_task(self._update_loop(self._db))

    async def stop(self) -> None:
        tasks = list(self._queries)
        if self._updater:
            tasks.append(self._updater)
            self._updater = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._api.close()
        if self._db:
            # Em thread: espera uma importação em curso ser desfeita.
            await asyncio.to_thread(self._db.close)

    def set_identity(self, store: IdentityStore | None) -> None:
        """Conecta as correções em memória, depois que a API cria sua base."""
        self._identity = store

    def lookup_local(self, hex: str, flight: str | None = None) -> AircraftInfo | None:
        correction = self._identity.get(hex) if self._identity else None
        if self._db is None:
            return _apply_identity(None, correction, hex)
        try:
            local = self._db.lookup(hex)
            mark = correction.registration if correction and correction.registration_set else None
            if mark is None and (local is None or local.registration is None):
                mark = _flight_mark(hex, flight)
            if mark:
                by_mark = self._db.lookup_mark(mark, hex_code=hex)
                local = _merge(local, by_mark)
            return _apply_identity(local, correction, hex)
        except sqlite3.Error as exc:
            _log.warning("Falha na consulta à base local: %s", exc)
            return None

    async def details(self, hex: str, flight: str | None) -> tuple[AircraftInfo | None, RouteInfo | None]:
        """Dados locais têm precedência; a API completa os que faltam.

        Se a API demorar, retorna o que já existe. A consulta continua e a resposta
        fica no cache para o próximo pedido.
        """
        local = self.lookup_local(hex, flight)
        aircraft = self._query(self._api.aircraft(hex)) if normalize_hex(hex) else None
        route = self._query(self._api.route(flight)) if flight else None
        waiting = [task for task in (aircraft, route) if task]
        if waiting:
            await asyncio.wait(waiting, timeout=DETAILS_TIMEOUT)
        return _merge(local, _result(aircraft)), _result(route)

    def status(self) -> dict[str, Any]:
        updated_at = None
        if self._db:
            try:
                updated_at = self._db.imported_at(TAR1090)
            except sqlite3.Error as exc:
                _log.warning("Falha na consulta à base local: %s", exc)
        return {
            "ready": updated_at is not None,
            "updated_at": updated_at,
            "error": "; ".join(self._errors.values()) or None,
        }

    def _query(self, coroutine: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coroutine)
        self._queries.add(task)
        task.add_done_callback(self._queries.discard)
        return task

    async def _update_loop(self, db: AircraftDB) -> None:
        while True:
            await self._update(db, TAR1090, db.import_tar1090)
            await self._update(db, RAB, db.import_rab)
            await asyncio.sleep(RETRY_INTERVAL if self._errors else CHECK_INTERVAL)

    async def _update(self, db: AircraftDB, source: str, load: Callable[[Path], int]) -> None:
        part = self._data_dir / f"{source}.part"
        try:
            imported_at = db.imported_at(source)
            if imported_at is not None and 0 <= time.time() - imported_at < MAX_AGE:
                return
            await self._download(self._urls[source], part, compress=source == TAR1090)
            count = await asyncio.to_thread(load, part)
        except Exception as exc:  # qualquer falha mantém a base anterior e o laço ativo
            reason = "tempo esgotado" if isinstance(exc, TimeoutError) else str(exc) or type(exc).__name__
            self._errors[source] = f"Falha ao atualizar a base {_NAMES[source]}: {reason}"
            _log.warning("%s", self._errors[source])
        else:
            self._errors.pop(source, None)
            _log.info("Base %s atualizada: %d registros", _NAMES[source], count)
        finally:
            # O arquivo da ANAC contém dados pessoais que não são usados: não o guarda.
            try:
                part.unlink(missing_ok=True)
            except OSError as exc:
                _log.warning("Não foi possível apagar o arquivo temporário: %s", exc)

    async def _download(self, url: str, target: Path, *, compress: bool) -> None:
        async with self._session.get(url, headers={"User-Agent": USER_AGENT}, timeout=_DOWNLOAD_TIMEOUT) as response:
            if response.status != 200:
                raise ValueError(f"o servidor respondeu com o código {response.status}")
            # Com Content-Encoding, o aiohttp já entrega o .gz descompactado.
            unpacked = compress and "gzip" in response.headers.get("Content-Encoding", "").lower()
            size = 0
            with gzip.open(target, "wb", compresslevel=1) if unpacked else open(target, "wb") as file:
                async for chunk in response.content.iter_chunked(65536):
                    size += len(chunk)
                    if size > MAX_DOWNLOAD_BYTES:
                        raise ValueError("arquivo maior que o esperado")
                    file.write(chunk)


def _result(task: asyncio.Task[Any] | None) -> Any:
    if task is None or not task.done() or task.cancelled():
        return None
    if exc := task.exception():
        _log.error("Falha inesperada na consulta à adsbdb", exc_info=exc)
        return None
    return task.result()


def _merge(local: AircraftInfo | None, remote: AircraftInfo | None) -> AircraftInfo | None:
    if local is None or remote is None:
        return local or remote
    missing = {f.name: getattr(remote, f.name) for f in fields(local) if getattr(local, f.name) is None}
    return replace(local, **missing)


def _flight_mark(hex_code: str, flight: str | None) -> str | None:
    """Indicativo que é matrícula brasileira, somente para a faixa ICAO do Brasil."""
    key = normalize_hex(hex_code)
    mark = (flight or "").replace("-", "").strip().upper()
    if key is None or int(key, 16) not in _BRAZILIAN_HEX:
        return None
    return mark if len(mark) == 5 and mark[:2] in {"PP", "PR", "PS", "PT", "PU"} and mark.isalpha() else None


def _apply_identity(info: AircraftInfo | None, correction: Identity | None, hex_code: str) -> AircraftInfo | None:
    if correction is None:
        return info
    result = info or AircraftInfo(normalize_hex(hex_code) or hex_code)
    changes: dict[str, str | None] = {}
    if correction.registration_set:
        changes["registration"] = correction.registration
    if correction.kind_set:
        changes.update(kind=correction.kind, kind_source="admin")
    if correction.agency_set:
        changes.update(agency=correction.agency, agency_name=None)
    return replace(result, **changes)
