"""Cache persistente, sob demanda, de imagens de mapa."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from aiohttp import ClientSession


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_TOUCH_INTERVAL = 3600.0


class TileInvalid(ValueError):
    """Uma coordenada de imagem não pertence ao mapa solicitado."""


class TileUnavailable(Exception):
    """Não há imagem local e não foi possível obtê-la."""


@dataclass
class TileResult:
    data: bytes
    source: str  # "disk" | "network" | "revalidated" | "stale"


@dataclass
class _DiskTile:
    data: bytes
    image_path: Path
    metadata_path: Path
    metadata: dict[str, Any]
    expires_at: float


class TileCache:
    """Obtém apenas imagens pedidas e conserva-as no disco.

    O diretório é contado uma vez, ao iniciar. Depois, os totais são ajustados a
    cada gravação; o disco só volta a ser percorrido para reduzir um cache que
    ultrapassou o limite.
    """

    def __init__(
        self,
        directory: Path,
        session: ClientSession,
        *,
        upstream: str,
        contact: str = "",
        enabled: bool = True,
        max_bytes: int = 2_000_000_000,
        default_ttl: float = 604800,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._directory = Path(directory)
        self._session = session
        self._upstream = upstream
        self._contact = contact
        self.enabled = enabled
        self._max_bytes = max(0, int(max_bytes))
        self._default_ttl = max(0.0, float(default_ttl))
        self._clock = clock

        self._bytes, self._tiles = _count_cache(self._directory)
        self._write_lock = asyncio.Lock()
        self._inflight: dict[tuple[int, int, int], asyncio.Task[TileResult]] = {}
        self._download_limit = asyncio.Semaphore(2)
        self._last_touch: dict[Path, float] = {}
        self._touch_tasks: set[asyncio.Task[None]] = set()

    async def get(self, z: int, x: int, y: int) -> TileResult:
        """Retorna uma imagem, unindo solicitações simultâneas da mesma chave."""
        self._validate_coordinates(z, x, y)
        key = (z, x, y)

        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._get_one(z, x, y))
            self._inflight[key] = task
            task.add_done_callback(
                lambda completed, request_key=key: self._finish_request(
                    request_key, completed
                )
            )
        # O cancelamento de um navegador não deve cancelar a imagem que os
        # demais navegadores ainda aguardam.
        return await asyncio.shield(task)

    def status(self) -> dict[str, int | bool]:
        """Informa os totais conhecidos sem percorrer o disco."""
        return {"enabled": self.enabled, "bytes": self._bytes, "tiles": self._tiles}

    @staticmethod
    def _validate_coordinates(z: int, x: int, y: int) -> None:
        values = (z, x, y)
        if any(not isinstance(value, int) or isinstance(value, bool) for value in values):
            raise TileInvalid("As coordenadas da imagem devem ser números inteiros.")
        if not 0 <= z <= 19:
            raise TileInvalid("O nível de zoom deve estar entre 0 e 19.")
        coordinate_limit = 1 << z
        if not 0 <= x < coordinate_limit or not 0 <= y < coordinate_limit:
            raise TileInvalid("As coordenadas não existem neste nível de zoom.")

    def _finish_request(
        self, key: tuple[int, int, int], completed: asyncio.Task[TileResult]
    ) -> None:
        if self._inflight.get(key) is completed:
            self._inflight.pop(key, None)
        if not completed.cancelled():
            completed.exception()

    async def _get_one(self, z: int, x: int, y: int) -> TileResult:
        image_path, metadata_path = self._paths(z, x, y)
        # Uma imagem e seu JSON são pequenos: ler direto é mais rápido que usar uma thread.
        tile = _read_tile(image_path, metadata_path, self._default_ttl)
        now = self._clock()

        if tile is not None and tile.expires_at > now:
            self._mark_used(tile.image_path, now)
            return TileResult(tile.data, "disk")

        if not self.enabled:
            if tile is not None:
                self._mark_used(tile.image_path, now)
                return TileResult(tile.data, "stale")
            raise TileUnavailable("A imagem não está salva e o acesso externo está desligado.")

        try:
            response = await self._request(z, x, y, tile)
        except asyncio.CancelledError:
            raise
        except Exception:
            if tile is not None:
                self._mark_used(tile.image_path, now)
                return TileResult(tile.data, "stale")
            raise TileUnavailable("Não foi possível obter a imagem do mapa.") from None

        if response is None:
            if tile is not None:
                self._mark_used(tile.image_path, now)
                return TileResult(tile.data, "stale")
            raise TileUnavailable("O servidor do mapa não forneceu uma imagem.")

        status, headers, data = response
        checked_at = self._clock()
        if status == 304 and tile is not None:
            metadata = dict(tile.metadata)
            metadata["expires_at"] = _expiry_from_headers(
                headers, checked_at, self._default_ttl
            )
            metadata["etag"] = _header(headers, "ETag") or metadata.get("etag")
            metadata["last_modified"] = _header(headers, "Last-Modified") or metadata.get(
                "last_modified"
            )
            try:
                _atomic_json_write(tile.metadata_path, metadata)
            except OSError:
                pass
            self._mark_used(tile.image_path, checked_at)
            return TileResult(tile.data, "revalidated")

        if status == 200 and data is not None and _is_png(data):
            metadata = {
                "expires_at": _expiry_from_headers(
                    headers, checked_at, self._default_ttl
                ),
                "etag": _header(headers, "ETag"),
                "last_modified": _header(headers, "Last-Modified"),
            }
            await self._store(image_path, metadata_path, data, metadata, checked_at)
            return TileResult(data, "network")

        if tile is not None:
            self._mark_used(tile.image_path, checked_at)
            return TileResult(tile.data, "stale")
        raise TileUnavailable("O servidor do mapa não forneceu uma imagem PNG válida.")

    async def _request(
        self, z: int, x: int, y: int, tile: _DiskTile | None
    ) -> tuple[int, Mapping[str, str], bytes | None] | None:
        try:
            url = self._upstream.format(z=z, x=x, y=y)
        except (KeyError, ValueError):
            return None

        user_agent = "sdr-airplane/0.1.0"
        if self._contact:
            user_agent = f"{user_agent} ({self._contact})"
        headers: dict[str, str] = {"User-Agent": user_agent}
        if tile is not None:
            etag = tile.metadata.get("etag")
            modified = tile.metadata.get("last_modified")
            if isinstance(etag, str) and etag:
                headers["If-None-Match"] = etag
            if isinstance(modified, str) and modified:
                headers["If-Modified-Since"] = modified

        async with self._download_limit:
            async with self._session.get(url, headers=headers) as response:
                if response.status == 200:
                    return response.status, response.headers, await response.read()
                return response.status, response.headers, None

    async def _store(
        self,
        image_path: Path,
        metadata_path: Path,
        data: bytes,
        metadata: dict[str, Any],
        used_at: float,
    ) -> None:
        # Escritas são pouco frequentes e podem ser serializadas. Leituras de
        # imagens válidas não passam por este lock.
        async with self._write_lock:
            try:
                old_size, existed = _atomic_tile_write(
                    image_path, metadata_path, data, metadata
                )
            except OSError:
                return

            self._bytes += len(data) - old_size
            if not existed:
                self._tiles += 1
            self._last_touch[image_path] = used_at

            if self._bytes > self._max_bytes:
                self._bytes, self._tiles = await asyncio.to_thread(
                    _evict_to_target,
                    self._directory,
                    self._max_bytes,
                    dict(self._last_touch),
                )

    def _mark_used(self, image_path: Path, used_at: float) -> None:
        """Atualiza a recência sem atrasar uma leitura de cache."""
        previous = self._last_touch.get(image_path)
        self._last_touch[image_path] = used_at
        if previous is not None and 0 <= used_at - previous < _TOUCH_INTERVAL:
            return

        task = asyncio.create_task(asyncio.to_thread(_touch_image, image_path, used_at))
        self._touch_tasks.add(task)
        task.add_done_callback(self._finish_touch)

    def _finish_touch(self, completed: asyncio.Task[None]) -> None:
        self._touch_tasks.discard(completed)
        if not completed.cancelled():
            completed.exception()

    def _paths(self, z: int, x: int, y: int) -> tuple[Path, Path]:
        image_path = self._directory / str(z) / str(x) / f"{y}.png"
        return image_path, image_path.with_suffix(".json")


def _is_png(data: bytes) -> bool:
    return data.startswith(_PNG_SIGNATURE)


def _read_tile(
    image_path: Path, metadata_path: Path, default_ttl: float
) -> _DiskTile | None:
    try:
        data = image_path.read_bytes()
        stat = image_path.stat()
    except OSError:
        return None
    if not _is_png(data):
        return None

    metadata = _read_metadata(metadata_path)
    expires_at = metadata.get("expires_at")
    if not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool):
        expires_at = stat.st_mtime + default_ttl
    return _DiskTile(data, image_path, metadata_path, metadata, float(expires_at))


def _read_metadata(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _count_cache(directory: Path) -> tuple[int, int]:
    total = 0
    tiles = 0
    for _, size, _ in _png_entries(directory):
        total += size
        tiles += 1
    return total, tiles


def _evict_to_target(
    directory: Path, max_bytes: int, recent: Mapping[Path, float]
) -> tuple[int, int]:
    entries = list(_png_entries(directory))
    total = sum(size for _, size, _ in entries)
    if total <= max_bytes:
        return total, len(entries)

    target = int(max_bytes * 0.9)
    entries.sort(key=lambda entry: recent.get(entry[0], entry[2]))
    remaining = len(entries)
    for image_path, size, _ in entries:
        if total <= target:
            break
        try:
            image_path.unlink()
            try:
                image_path.with_suffix(".json").unlink()
            except FileNotFoundError:
                pass
        except OSError:
            continue
        total -= size
        remaining -= 1
    return total, remaining


def _png_entries(directory: Path) -> Iterable[tuple[Path, int, float]]:
    """Percorre somente nomes e metadados; não abre cada imagem do cache."""
    pending = [directory]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                            continue
                        if not entry.is_file(follow_symlinks=False) or not entry.name.endswith(
                            ".png"
                        ):
                            continue
                        stat = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    yield Path(entry.path), stat.st_size, stat.st_mtime
        except OSError:
            continue


def _touch_image(path: Path, used_at: float) -> None:
    try:
        os.utime(path, (used_at, used_at))
    except OSError:
        pass


def _atomic_tile_write(
    image_path: Path,
    metadata_path: Path,
    data: bytes,
    metadata: dict[str, Any],
) -> tuple[int, bool]:
    try:
        previous_size = image_path.stat().st_size
        existed = True
    except OSError:
        previous_size = 0
        existed = False
    image_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(image_path, data)
    _atomic_json_write(metadata_path, metadata)
    return previous_size, existed


def _atomic_json_write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _atomic_write(path, data)


def _atomic_write(path: Path, data: bytes) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as temporary:
            temporary.write(data)
        os.replace(temporary_path, path)
    except BaseException:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass
        raise


def _header(headers: Mapping[str, str], name: str) -> str | None:
    value = headers.get(name)
    return value if isinstance(value, str) else None


def _expiry_from_headers(
    headers: Mapping[str, str], now: float, default_ttl: float
) -> float:
    cache_control = _header(headers, "Cache-Control")
    if cache_control:
        for directive in cache_control.split(","):
            name, separator, value = directive.strip().partition("=")
            if name.lower() != "max-age" or not separator:
                continue
            try:
                return now + max(0, int(value.strip().strip('"')))
            except ValueError:
                continue

    expires = _header(headers, "Expires")
    if expires:
        try:
            expiry = parsedate_to_datetime(expires)
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=UTC)
            return expiry.timestamp()
        except (TypeError, ValueError, IndexError, OverflowError):
            pass
    return now + default_ttl
