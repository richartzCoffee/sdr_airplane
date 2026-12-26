"""Índice pesquisável das passagens recebidas."""

from __future__ import annotations

import base64
import math
import threading
import time
from dataclasses import dataclass
from typing import Any

from .models import Aircraft
from .recording import RecordingStore

GAP_SECONDS = 30 * 60
FLUSH_SECONDS = 30

_COLUMNS = (
    "id, hex, flight, registration, type, kind, agency, start, end, min_alt, max_alt, "
    "min_lat, max_lat, min_lon, max_lon, recording, protection, protected_by, protected_at, simulated"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS passages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hex TEXT NOT NULL,
    flight TEXT,
    registration TEXT,
    type TEXT,
    kind TEXT,
    agency TEXT,
    start REAL NOT NULL,
    end REAL NOT NULL,
    min_alt INTEGER,
    max_alt INTEGER,
    min_lat REAL,
    max_lat REAL,
    min_lon REAL,
    max_lon REAL,
    recording INTEGER NOT NULL,
    protection TEXT CHECK(protection IN ('track', 'airspace')),
    protected_by TEXT,
    protected_at REAL,
    simulated INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS passages_order ON passages(end DESC, id DESC);
CREATE INDEX IF NOT EXISTS passages_hex ON passages(hex, end DESC, id DESC);
CREATE INDEX IF NOT EXISTS passages_flight_key ON passages(replace(lower(flight), '-', ''));
CREATE INDEX IF NOT EXISTS passages_registration_key ON passages(replace(lower(registration), '-', ''));
CREATE INDEX IF NOT EXISTS passages_type_order ON passages(lower(type), end DESC, id DESC);
CREATE INDEX IF NOT EXISTS passages_kind_order ON passages(kind, end DESC, id DESC);
CREATE INDEX IF NOT EXISTS passages_agency_order ON passages(agency, end DESC, id DESC);
CREATE INDEX IF NOT EXISTS passages_protection_order ON passages(protection, end DESC, id DESC);
CREATE INDEX IF NOT EXISTS passages_start ON passages(start);
CREATE INDEX IF NOT EXISTS passages_max_alt ON passages(max_alt);
CREATE INDEX IF NOT EXISTS passages_min_alt ON passages(min_alt);
CREATE INDEX IF NOT EXISTS passages_lat ON passages(min_lat, max_lat);
"""


class PassageQuery:
    """Filtros da pesquisa. ``start`` e ``end`` são os limites do período em UTC."""

    def __init__(
        self,
        q: str | None = None,
        *,
        start: float | None = None,
        end: float | None = None,
        from_: float | None = None,
        to: float | None = None,
        type: str | None = None,
        kind: str | None = None,
        agency: str | None = None,
        min_alt: float | None = None,
        max_alt: float | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        protected: bool = False,
        limit: int = 50,
        cursor: str | None = None,
        **extra: Any,
    ) -> None:
        # Permite construir a consulta a partir de um dicionário da API, cujo nome
        # do campo é "from" e não pode ser usado como parâmetro Python.
        if "from" in extra:
            if from_ is not None or start is not None:
                raise TypeError("Período inicial repetido")
            from_ = extra.pop("from")
        if extra:
            name = next(iter(extra))
            raise TypeError(f"Campo desconhecido: {name}")
        if start is not None and from_ is not None:
            raise TypeError("Período inicial repetido")
        if end is not None and to is not None:
            raise TypeError("Período final repetido")
        self.q = q
        self.start = start if start is not None else from_
        self.end = end if end is not None else to
        self.type = type
        self.kind = kind
        self.agency = agency
        self.min_alt = min_alt
        self.max_alt = max_alt
        self.bbox = bbox
        self.protected = protected
        self.limit = limit
        self.cursor = cursor

    @property
    def from_(self) -> float | None:
        return self.start

    @property
    def to(self) -> float | None:
        return self.end


@dataclass
class _OpenPassage:
    id: int
    hex: str
    flight: str | None
    registration: str | None
    type: str | None
    kind: str | None
    agency: str | None
    start: float
    end: float
    min_alt: int | None
    max_alt: int | None
    min_lat: float | None
    max_lat: float | None
    min_lon: float | None
    max_lon: float | None
    recording: int
    simulated: bool
    dirty: bool = False


class PassageIndex:
    def __init__(self, store: RecordingStore) -> None:
        self._store = store
        self._open: dict[str, _OpenPassage] = {}
        self._lock = threading.RLock()
        self._last_flush: float | None = None
        self._last_seen: float | None = None
        with self._store.connection() as connection:
            connection.executescript(_SCHEMA)

    def add(self, now: float, planes: list[Aircraft], recording_id: int, *, simulated: bool = False) -> None:
        """Acrescenta o quadro atual ao índice, sem gravar uma linha por segundo."""
        if not math.isfinite(now):
            return
        with self._lock:
            went_back = self._last_seen is not None and now < self._last_seen
            self._last_seen = now
            for plane in planes:
                # A aeronave continua na lista por até 60 s depois do último sinal.
                self._add_plane(now - plane.seen_s, plane, recording_id, simulated)
            if went_back or self._last_flush is None or now >= self._last_flush + FLUSH_SECONDS:
                self._flush_locked()
                self._last_flush = now

    def flush(self) -> None:
        with self._lock:
            self._flush_locked()

    def search(self, query: PassageQuery) -> tuple[list[dict[str, Any]], str | None]:
        """Procura por passagens em ordem estável, da mais recente para a mais antiga."""
        where, values = self._filters(query)
        cursor = _decode_cursor(query.cursor) if query.cursor else None
        if cursor:
            where.append("(end < ? OR (end = ? AND id < ?))")
            values.extend((cursor[0], cursor[0], cursor[1]))
        limit = _limit(query.limit)
        sql = f"SELECT {_COLUMNS} FROM passages"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY end DESC, id DESC LIMIT ?"
        values.append(limit + 1)
        with self._store.connection() as connection:
            rows = connection.execute(sql, values).fetchall()
        results = [_row(row) for row in rows[:limit]]
        next_cursor = _encode_cursor(results[-1]) if len(rows) > limit else None
        return results, next_cursor

    def get(self, passage_id: int) -> dict[str, Any] | None:
        with self._store.connection() as connection:
            row = connection.execute(f"SELECT {_COLUMNS} FROM passages WHERE id = ?", (passage_id,)).fetchone()
        return _row(row) if row else None

    def protect(self, passage_id: int, scope: str | None, user: str, *, any_owner: bool = True) -> bool:
        """Marca ou desmarca. Sem `any_owner`, não muda a marca de outra pessoa."""
        if scope not in (None, "track", "airspace"):
            raise ValueError("Proteção inválida")
        mark = (scope, user, time.time()) if scope else (None, None, None)
        with self._store.connection() as connection:
            changed = connection.execute(
                "UPDATE passages SET protection = ?, protected_by = ?, protected_at = ? "
                "WHERE id = ? AND (? OR protection IS NULL OR protected_by = ?)",
                (*mark, passage_id, any_owner, user),
            ).rowcount
        return bool(changed)

    def _add_plane(self, now: float, plane: Aircraft, recording_id: int, simulated: bool) -> None:
        hex_code = plane.hex.lower()
        flight = _flight(plane.flight)
        current = self._open.get(hex_code)
        if current is None:
            current = self._latest(hex_code)
            if current is not None:
                self._open[hex_code] = current
        # Antes do início por mais que o intervalo: o relógio foi corrigido para trás.
        if current and (now - current.end > GAP_SECONDS or current.start - now > GAP_SECONDS):
            self._flush_locked()
            self._open.pop(hex_code, None)
            current = None
        # Um indicativo que apareceu completa a mesma passagem. Só dois valores
        # diferentes abrem outra, para que uma leitura temporariamente vazia não a corte.
        if current and current.flight and flight and _key(current.flight) != _key(flight):
            self._flush_locked()
            self._open.pop(hex_code, None)
            current = None
        if current is None:
            current = self._insert(now, plane, recording_id, simulated)
            self._open[hex_code] = current
        self._update(current, now, plane, flight)

    def _latest(self, hex_code: str) -> _OpenPassage | None:
        with self._store.connection() as connection:
            row = connection.execute(
                f"SELECT {_COLUMNS} FROM passages WHERE hex = ? ORDER BY end DESC, id DESC LIMIT 1", (hex_code,)
            ).fetchone()
        return _open_from_row(row) if row else None

    def _insert(self, now: float, plane: Aircraft, recording_id: int, simulated: bool) -> _OpenPassage:
        flight = _flight(plane.flight)
        lat, lon = _position(plane)
        min_alt = max_alt = plane.alt_ft
        with self._store.connection() as connection:
            cursor = connection.execute(
                """INSERT INTO passages (
                    hex, flight, registration, type, kind, agency, start, end, min_alt, max_alt,
                    min_lat, max_lat, min_lon, max_lon, recording, simulated
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    plane.hex.lower(), flight, plane.registration, plane.type, plane.kind, plane.agency,
                    now, now, min_alt, max_alt, lat, lat, lon, lon, recording_id, int(simulated),
                ),
            )
            passage_id = cursor.lastrowid
        return _OpenPassage(
            passage_id, plane.hex.lower(), flight, plane.registration, plane.type, plane.kind, plane.agency,
            now, now, min_alt, max_alt, lat, lat, lon, lon, recording_id, simulated,
        )

    def _update(self, current: _OpenPassage, now: float, plane: Aircraft, flight: str | None) -> None:
        # Relógio corrigido para trás não reduz uma passagem que já foi indexada.
        current.start = min(current.start, now)
        current.end = max(current.end, now)
        if current.flight is None and flight is not None:
            current.flight = flight
        for name in ("registration", "type", "kind", "agency"):
            value = getattr(plane, name)
            if value is not None:
                setattr(current, name, value)
        if plane.alt_ft is not None:
            current.min_alt = plane.alt_ft if current.min_alt is None else min(current.min_alt, plane.alt_ft)
            current.max_alt = plane.alt_ft if current.max_alt is None else max(current.max_alt, plane.alt_ft)
        lat, lon = _position(plane)
        if lat is not None and lon is not None:
            current.min_lat = lat if current.min_lat is None else min(current.min_lat, lat)
            current.max_lat = lat if current.max_lat is None else max(current.max_lat, lat)
            current.min_lon, current.max_lon = _extend_longitudes(current.min_lon, current.max_lon, lon)
        current.dirty = True

    def _flush_locked(self) -> None:
        dirty = [passage for passage in self._open.values() if passage.dirty]
        if not dirty:
            return
        with self._store.connection() as connection:
            for passage in dirty:
                found = connection.execute(
                    """UPDATE passages SET
                        flight = ?, registration = ?, type = ?, kind = ?, agency = ?, start = ?, end = ?,
                        min_alt = ?, max_alt = ?, min_lat = ?, max_lat = ?, min_lon = ?, max_lon = ?
                    WHERE id = ?""",
                    (
                        passage.flight, passage.registration, passage.type, passage.kind, passage.agency,
                        passage.start, passage.end, passage.min_alt, passage.max_alt, passage.min_lat,
                        passage.max_lat, passage.min_lon, passage.max_lon, passage.id,
                    ),
                ).rowcount
                if not found:  # a passagem foi excluída: o próximo sinal abre outra
                    self._open.pop(passage.hex, None)
        for passage in dirty:
            passage.dirty = False
        newest = max(passage.end for passage in dirty)
        self._open = {key: p for key, p in self._open.items() if newest - p.end <= GAP_SECONDS}

    def _filters(self, query: PassageQuery) -> tuple[list[str], list[Any]]:
        where: list[str] = []
        values: list[Any] = []
        q = _key(query.q)
        if q:
            # Intervalo em vez de LIKE: usa os índices, e nenhum caractere é especial.
            columns = ("replace(lower(registration), '-', '')", "replace(lower(flight), '-', '')", "hex")
            where.append("(" + " OR ".join(f"({column} >= ? AND {column} < ?)" for column in columns) + ")")
            values.extend((q, q + "\U0010ffff") * 3)
        start = _finite(query.start, "from")
        end = _finite(query.end, "to")
        if start is not None and end is not None and start > end:
            raise ValueError("Período inválido")
        if start is not None:
            where.append("end >= ?")
            values.append(start)
        if end is not None:
            where.append("start <= ?")
            values.append(end)
        for column, value in (("type", query.type), ("kind", query.kind), ("agency", query.agency)):
            if value is not None and value != "":
                if column == "type":
                    where.append("lower(type) = ?")
                    values.append(str(value).lower())
                else:
                    where.append(f"{column} = ?")
                    values.append(value)
        min_alt = _finite(query.min_alt, "min_alt")
        max_alt = _finite(query.max_alt, "max_alt")
        if min_alt is not None and max_alt is not None and min_alt > max_alt:
            raise ValueError("Altitude inválida")
        if min_alt is not None:
            where.append("max_alt >= ?")
            values.append(min_alt)
        if max_alt is not None:
            where.append("min_alt <= ?")
            values.append(max_alt)
        if query.bbox is not None:
            try:
                south, west, north, east = (float(value) for value in query.bbox)
            except (TypeError, ValueError):
                raise ValueError("Área inválida") from None
            if not all(math.isfinite(value) for value in (south, west, north, east)):
                raise ValueError("Área inválida")
            if not -90 <= south <= north <= 90 or not -180 <= west <= 180 or not -180 <= east <= 180:
                raise ValueError("Área inválida")
            where.append("min_lat IS NOT NULL AND max_lat >= ? AND min_lat <= ?")
            values.extend((south, north))
            where.append(_longitude_overlap(west, east))
            values.extend((west, east, west, east) if west <= east else (west, east))
        if query.protected:
            where.append("protection IS NOT NULL")
        return where, values


def _position(plane: Aircraft) -> tuple[float | None, float | None]:
    if plane.lat is None or plane.lon is None:
        return None, None
    if (
        not math.isfinite(plane.lat)
        or not math.isfinite(plane.lon)
        or not -90 <= plane.lat <= 90
        or not -180 <= plane.lon <= 180
    ):
        return None, None
    return plane.lat, _longitude(plane.lon)


def _longitude(value: float) -> float:
    """Normaliza 180 para -180, evitando duas representações do mesmo meridiano."""
    value = (value + 180) % 360 - 180
    return -180.0 if value == 180 else value


def _extend_longitudes(minimum: float | None, maximum: float | None, value: float) -> tuple[float, float]:
    if minimum is None or maximum is None:
        return value, value
    span = (maximum - minimum) % 360
    inside = (value - minimum) % 360 <= span
    if inside:
        return minimum, maximum
    west_span = (maximum - value) % 360
    east_span = (value - minimum) % 360
    return (value, maximum) if west_span <= east_span else (minimum, value)


def _longitude_overlap(west: float, east: float) -> str:
    """SQL para a interseção de dois intervalos de longitude, inclusive no antimeridiano."""
    if west <= east:
        return "((min_lon <= max_lon AND max_lon >= ? AND min_lon <= ?) OR (min_lon > max_lon AND (max_lon >= ? OR min_lon <= ?)))"
    return "((min_lon <= max_lon AND (max_lon >= ? OR min_lon <= ?)) OR min_lon > max_lon)"


def _flight(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def _key(value: object) -> str:
    return "" if value is None else str(value).strip().lower().replace("-", "")


def _finite(value: object, name: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"Parâmetro inválido: {name}") from None
    if not math.isfinite(number):
        raise ValueError(f"Parâmetro inválido: {name}")
    return number


def _limit(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("Limite inválido")
    try:
        limit = int(value)
    except (TypeError, ValueError):
        raise ValueError("Limite inválido") from None
    if not 1 <= limit <= 200:
        raise ValueError("Limite inválido")
    return limit


def _decode_cursor(value: str) -> tuple[float, int]:
    try:
        padded = value + "=" * (-len(value) % 4)
        raw = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True).decode("ascii")
        end, passage_id = raw.split(":", 1)
        result = float(end), int(passage_id)
    except (UnicodeError, ValueError, TypeError):
        raise ValueError("Cursor inválido") from None
    if not math.isfinite(result[0]) or result[1] <= 0:
        raise ValueError("Cursor inválido")
    return result


def _encode_cursor(passage: dict[str, Any]) -> str:
    raw = f"{passage['end']:.17g}:{passage['id']}".encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _row(row: tuple[Any, ...]) -> dict[str, Any]:
    keys = _COLUMNS.split(", ")
    result = dict(zip(keys, row, strict=True))
    result["simulated"] = bool(result["simulated"])
    return result


def _open_from_row(row: tuple[Any, ...]) -> _OpenPassage:
    value = _row(row)
    return _OpenPassage(
        value["id"], value["hex"], value["flight"], value["registration"], value["type"], value["kind"],
        value["agency"], value["start"], value["end"], value["min_alt"], value["max_alt"], value["min_lat"],
        value["max_lat"], value["min_lon"], value["max_lon"], value["recording"], value["simulated"],
    )
