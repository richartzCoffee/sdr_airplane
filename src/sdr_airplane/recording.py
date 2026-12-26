"""Gravação compacta do espaço aéreo e reprodução.

Cada aeronave tem duas séries: posição e voo. De cada série, só são guardados os
pontos necessários para refazer o resto por interpolação linear, dentro de uma
tolerância. Os pontos de cada bloco de tempo viram colunas de diferenças inteiras,
comprimidas com LZMA. Um trajeto protegido usa o mesmo formato, com uma só aeronave.
"""

from __future__ import annotations  # RecordingStore.list esconderia o tipo list no Python 3.13

import logging
import lzma
import math
import os
import shutil
import sqlite3
import threading
import time
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any, NamedTuple

from .models import Aircraft, TrailPoint

log = logging.getLogger(__name__)

MAX_GAP = 60.0  # silêncio máximo que é interpolado; depois disso a aeronave sai
STALE_AFTER = 15.0
TRAIL_MAX = 500
CACHED_CHUNKS = 16

# Unidades inteiras gravadas: tempo 0,1 s; posição 0,0001 grau; altitude 25 pés;
# velocidade 1 nó; proa 1 grau; razão de subida 64 pés/min.
TIME, DEGREE, FEET, RATE = 10, 10_000, 25, 64
GAP = int(MAX_GAP * TIME)
TURN, WORLD = 360, 360 * DEGREE
UNIT_METERS = 111_195 / DEGREE
# Somadas ao arredondamento das unidades, ficam dentro dos limites do contrato.
POSITION_TOLERANCE = 35.0  # metros
STATE_TOLERANCE = (2, 4, 3, 4)  # altitude, velocidade, proa, razão de subida
FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME, "lc": 0, "lp": 0, "pb": 0}]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
    id INTEGER PRIMARY KEY AUTOINCREMENT, started_at REAL NOT NULL, ended_at REAL,
    simulated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS seen (
    recording INTEGER, hex TEXT, PRIMARY KEY (recording, hex)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS chunks (
    recording INTEGER, number INTEGER, first REAL, last REAL, data BLOB,
    PRIMARY KEY (recording, number)
) WITHOUT ROWID;
"""
# Trajetos protegidos, blocos em ordem de tempo e gravações que ainda faltam no índice de passagens.
_SCHEMA_2 = """
BEGIN IMMEDIATE;
CREATE TABLE kept (passage INTEGER, first REAL, last REAL, data BLOB);
CREATE INDEX kept_passage ON kept (passage);
CREATE INDEX kept_time ON kept (last, first);
CREATE INDEX chunks_time ON chunks (last, first);
CREATE TABLE pending_index (recording INTEGER PRIMARY KEY, until REAL);
INSERT INTO pending_index (recording) SELECT id FROM recordings;
COMMIT;
"""
OPEN_PASSAGE = 31 * 60  # uma passagem mais recente que isto ainda pode continuar

Values = tuple[int | None, ...]
Label = tuple[str | None, str | None, str | None, bool]  # flight, squawk, category, on_ground
Point = tuple[int, Values, Label | None]  # tempo, valores, textos


def _turn(delta: float, size: int) -> float:
    """Menor diferença em uma escala circular."""
    return (delta + size / 2) % size - size / 2


def _between(a: Point, b: Point, t: float, wraps: tuple[int, ...]) -> list[float | None]:
    share = (t - a[0]) / (b[0] - a[0])
    result: list[float | None] = []
    for x, y, wrap in zip(a[1], b[1], wraps, strict=True):
        if x is None or y is None:
            result.append(x)
        else:
            result.append(x + (_turn(y - x, wrap) if wrap else y - x) * share)
    return result


POSITION_WRAPS = (0, WORLD)
STATE_WRAPS = (0, 0, TURN, 0)


def _position_fits(guess: list[float | None], real: Values) -> bool:
    north = guess[0] - real[0]
    east = _turn(guess[1] - real[1], WORLD) * math.cos(math.radians(real[0] / DEGREE))
    return math.hypot(north, east) * UNIT_METERS <= POSITION_TOLERANCE


def _state_fits(guess: list[float | None], real: Values) -> bool:
    for x, y, tolerance, wrap in zip(guess, real, STATE_TOLERANCE, STATE_WRAPS, strict=True):
        if y is not None and abs(_turn(x - y, wrap) if wrap else x - y) > tolerance:
            return False
    return True


class _Series:
    """Escolhe os pontos que precisam ser guardados."""

    def __init__(self, wraps: tuple[int, ...], fits: Callable[[list[float | None], Values], bool]) -> None:
        self._wraps = wraps
        self._fits = fits
        self._kept: list[Point] = []
        self._pending: list[Point] = []  # recebidos após o último guardado

    def add(self, point: Point) -> None:
        if not self._kept:
            self._kept.append(point)
            return
        previous = self._pending[-1] if self._pending else self._kept[-1]
        # Silêncio longo, texto diferente ou dado que surgiu ou sumiu: não há o que interpolar.
        if point[0] - previous[0] > GAP or not _same_kind(previous, point):
            if self._pending:
                self._kept.append(previous)
            self._kept.append(point)
            self._pending = []
            return
        if self._pending and not self._reaches(point):
            self._kept.append(previous)
            self._pending = []
        self._pending.append(point)

    def _reaches(self, point: Point) -> bool:
        start = self._kept[-1]
        return point[0] - start[0] <= GAP and all(
            self._fits(_between(start, point, middle[0], self._wraps), middle[1]) for middle in self._pending
        )

    def points(self) -> list[Point]:
        return self._kept + self._pending[-1:]


def _same_kind(a: Point, b: Point) -> bool:
    return a[2] == b[2] and all((x is None) == (y is None) for x, y in zip(a[1], b[1], strict=True))


@dataclass
class _Track:
    position: list[Point] = field(default_factory=list)
    state: list[Point] = field(default_factory=list)


# --- Codificação -------------------------------------------------------------


def _write_ints(values: Iterable[int]) -> bytes:
    """Inteiros com sinal, em 1 byte quando pequenos."""
    out = bytearray()
    for value in values:
        number = value << 1 if value >= 0 else (-value << 1) - 1
        while number > 0x7F:
            out.append(number & 0x7F | 0x80)
            number >>= 7
        out.append(number)
    return bytes(out)


def _read_ints(data: bytes) -> Iterator[int]:
    number = shift = 0
    for byte in data:
        number |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
            continue
        yield number >> 1 if not number & 1 else -((number + 1) >> 1)
        number = shift = 0


def _forecast(older: tuple[int, int] | None, last: tuple[int, int], t: int, wrap: int) -> int:
    """Previsão em linha reta; só a diferença para ela é gravada."""
    if older is None or last[0] == older[0] or t - last[0] > GAP:
        return last[1]
    delta = last[1] - older[1]
    if wrap:
        delta = int(_turn(delta, wrap))
    return last[1] + delta * (t - last[0]) // (last[0] - older[0])


def _encode(tracks: dict[str, _Track], origin: int) -> bytes:
    names: list[str] = []
    columns: list[list[int]] = [[] for _ in range(11)]
    counts, position_times, latitudes, longitudes, state_times, kinds, masks, *numbers = columns
    for hex_code, track in tracks.items():
        labels: list[Label] = []
        counts += (len(track.position), len(track.state))
        before = origin
        history: list[list[tuple[int, int]]] = [[], []]
        for t, values, _ in track.position:
            position_times.append(t - before)
            before = t
            for past, value, column, wrap in zip(history, values, (latitudes, longitudes), POSITION_WRAPS, strict=True):
                guess = _forecast(past[-2] if len(past) > 1 else None, past[-1], t, wrap) if past else 0
                column.append(value - guess)
                past.append((t, value))
        before = origin
        previous = [0, 0, 0, 0]
        for t, values, label in track.state:
            state_times.append(t - before)
            before = t
            if label not in labels:
                labels.append(label)
            kinds.append(labels.index(label))
            masks.append(sum(1 << i for i, value in enumerate(values) if value is None))
            for i, value in enumerate(values):
                if value is not None:
                    delta = value - previous[i]
                    numbers[i].append(int(_turn(delta, TURN)) if STATE_WRAPS[i] else delta)
                    previous[i] = value
        texts = ["\x1e".join([_clean(f), _clean(s), _clean(c), "1" if g else ""]) for f, s, c, g in labels]
        names.append("\x1d".join([hex_code, *texts]))
    parts = ["\x1c".join(names).encode(), *(_write_ints(column) for column in columns)]
    raw = b"".join(_write_ints([len(part)]) + part for part in parts)
    return lzma.compress(raw, lzma.FORMAT_RAW, filters=FILTERS)


def _clean(text: str | None) -> str:
    return "".join(c for c in text or "" if c >= " ")


def _decode(data: bytes, origin: int) -> dict[str, _Track]:
    raw = lzma.decompress(data, lzma.FORMAT_RAW, filters=FILTERS)
    parts = []
    offset = 0
    while offset < len(raw):
        end = offset
        while raw[end] & 0x80:
            end += 1
        size = next(_read_ints(raw[offset : end + 1]))
        parts.append(raw[end + 1 : end + 1 + size])
        offset = end + 1 + size
    counts, position_times, latitudes, longitudes, state_times, kinds, masks, *numbers = map(_read_ints, parts[1:])

    tracks = {}
    for entry in parts[0].decode().split("\x1c"):
        hex_code, *texts = entry.split("\x1d")
        labels: list[Label] = []
        for text in texts:
            flight, squawk, category, ground = text.split("\x1e")
            labels.append((flight or None, squawk or None, category or None, bool(ground)))
        track = tracks[hex_code] = _Track()
        positions, states = next(counts), next(counts)
        t = origin
        history: list[list[tuple[int, int]]] = [[], []]
        for _ in range(positions):
            t += next(position_times)
            for past, column, wrap in zip(history, (latitudes, longitudes), POSITION_WRAPS, strict=True):
                guess = _forecast(past[-2] if len(past) > 1 else None, past[-1], t, wrap) if past else 0
                past.append((t, next(column) + guess))
            track.position.append((t, (history[0][-1][1], history[1][-1][1]), None))
        t = origin
        previous = [0, 0, 0, 0]
        for _ in range(states):
            t += next(state_times)
            label = labels[next(kinds)]
            mask = next(masks)
            values: list[int | None] = []
            for i in range(4):
                if mask >> i & 1:
                    values.append(None)
                    continue
                previous[i] += next(numbers[i])
                if STATE_WRAPS[i]:
                    previous[i] %= TURN
                values.append(previous[i])
            track.state.append((t, tuple(values), label))
    return tracks


def extract(data: bytes, started_at: float, hex: str, start: float, end: float) -> tuple[float, float, bytes] | None:
    """Trajeto de uma aeronave em um bloco, no formato de `kept`: (início, fim, dados).

    Inclui os vizinhos do intervalo, necessários para interpolar nas pontas.
    """
    track = _decode(data, round(started_at * TIME)).get(hex)
    if track is None:
        return None
    first, last = (start - MAX_GAP) * TIME, (end + MAX_GAP) * TIME
    part = _Track(*([p for p in points if first <= p[0] <= last] for points in (track.position, track.state)))
    times = [p[0] for p in (*part.position, *part.state)]
    if not times:
        return None
    return min(times) / TIME, max(times) / TIME, _encode({hex: part}, min(times))


# --- Armazenamento -----------------------------------------------------------


class ProtectedError(Exception):
    """A gravação contém passagens marcadas para não excluir."""

    def __init__(self, count: int) -> None:
        super().__init__(count)
        self.count = count


class Block(NamedTuple):
    """Onde está um bloco. `last` e `size` mudam se ele for regravado."""

    recording: int | None  # None: trajeto protegido
    number: int
    origin: int
    last: float
    size: int


class RecordingStore:
    """Gravações em SQLite. Pode ser usado por várias threads."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._active: int | None = None
        self._known_totals: dict[int, dict[str, int]] = {}  # de gravações encerradas
        self._conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
        self._save_old_version(path)
        # Antes das tabelas: o espaço de uma gravação excluída volta ao disco.
        if self._query("PRAGMA auto_vacuum") != [(1,)]:  # repetir gravaria no disco, que pode estar cheio
            self._conn.execute("PRAGMA auto_vacuum=FULL")
        with self._conn:
            self._conn.executescript(_SCHEMA)
            if not self.has_table("kept"):
                self._conn.executescript(_SCHEMA_2)
        try:
            with self._conn:
                self._close_interrupted()
        except sqlite3.OperationalError as error:  # disco cheio: o radar funciona sem gravar
            log.error("Falha ao encerrar a gravação interrompida: %s", error)

    def _save_old_version(self, path: Path) -> None:
        """Copia o banco da versão anterior antes de mudar as tabelas."""
        copy = path.with_name(path.name + ".antes-v2")
        if copy.exists() or not self.has_table("recordings") or self.has_table("kept"):
            return
        partial = copy.with_name(copy.name + ".tmp")
        try:
            partial.unlink(missing_ok=True)
            if shutil.disk_usage(path.parent).free < path.stat().st_size * 1.1:
                raise OSError("falta espaço no disco")
            target = sqlite3.connect(partial)
            try:
                self._conn.backup(target)
            finally:
                target.close()
            os.replace(partial, copy)
        except (OSError, sqlite3.Error) as error:
            # As tabelas novas não alteram as antigas; sem a cópia, o radar ainda deve funcionar.
            partial.unlink(missing_ok=True)
            log.error("Não foi possível copiar as gravações antes da atualização: %s", error)

    def _close_interrupted(self) -> None:
        """Gravações sem fim: o programa caiu ou o disco encheu. Vale o que já estava no disco."""
        self._conn.execute(
            "UPDATE recordings SET ended_at = (SELECT MAX(last) FROM chunks WHERE recording = id) "
            "WHERE ended_at IS NULL"
        )
        self._conn.execute("DELETE FROM recordings WHERE ended_at IS NULL")

    def list(self) -> list[dict[str, Any]]:
        rows = self._query("SELECT id, started_at, ended_at, simulated FROM recordings ORDER BY id DESC")
        return [
            {
                "id": id_,
                "started_at": started,
                "ended_at": ended,
                **self._totals(id_, keep=ended is not None),
                "simulated": bool(simulated),
            }
            for id_, started, ended, simulated in rows
        ]

    def _totals(self, recording_id: int, keep: bool) -> dict[str, int]:
        """Uma consulta curta por gravação: somar tudo de uma vez atrasaria a gravação ativa."""
        with self._lock:
            totals = self._known_totals.get(recording_id)
            if totals is None:
                aircraft, size = self._query(
                    "SELECT (SELECT COUNT(*) FROM seen WHERE recording = ?1), "
                    "(SELECT COALESCE(SUM(LENGTH(data)), 0) FROM chunks WHERE recording = ?1)",
                    recording_id,
                )[0]
                totals = {"aircraft": aircraft, "bytes": size}
                if keep:
                    self._known_totals[recording_id] = totals
            return totals

    def trimming(self, recording_id: int) -> None:
        """Blocos desta gravação estão sendo excluídos: os totais mudam."""
        self._known_totals.pop(recording_id, None)

    def delete(self, recording_id: int) -> bool:
        with self._lock:
            if recording_id == self._active:
                raise ValueError("A gravação está ativa")
            span = self.span(recording_id)
            if span is None or not self.has_table("passages"):
                return self._remove(recording_id)
            protected = self._query(
                "SELECT COUNT(*) FROM passages WHERE protection > '' AND (recording = ?1 OR ("
                "start <= ?3 AND end >= ?2 AND (protection <> 'track' "
                "OR EXISTS (SELECT 1 FROM seen WHERE recording = ?1 AND hex = passages.hex))))",
                recording_id, span[0] - MAX_GAP, span[1] + MAX_GAP,
            )[0][0]  # fmt: skip
            if protected:
                raise ProtectedError(protected)
            return self._remove(recording_id, span)

    @property
    def active_id(self) -> int | None:
        return self._active

    def has_table(self, name: str) -> bool:
        return bool(self._query("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", name))

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Uma transação no mesmo arquivo, para as tabelas de outros módulos."""
        with self._lock, self._conn:
            yield self._conn

    # Uso interno de Recorder e Replay.

    def begin(self, now: float, simulated: bool) -> int:
        with self._lock:
            with self._conn:
                self._close_interrupted()
                recording_id = self._conn.execute(
                    "INSERT INTO recordings (started_at, simulated) VALUES (?, ?)", (now, int(simulated))
                ).lastrowid
                # O índice segue a ordem do tempo: se há gravações na fila, esta também espera.
                self._conn.execute(
                    "INSERT INTO pending_index (recording) SELECT ? WHERE EXISTS (SELECT 1 FROM pending_index)",
                    (recording_id,),
                )
            self._active = recording_id
            return recording_id

    def finish(self, recording_id: int, now: float) -> None:
        with self._lock:
            self._active = None
            if self.span(recording_id):
                with self._conn:
                    self._conn.execute("UPDATE recordings SET ended_at = ? WHERE id = ?", (now, recording_id))
            else:
                self._remove(recording_id)

    def save_chunk(
        self, recording_id: int, number: int, first: float, last: float, data: bytes, hexes: Iterable[str]
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO chunks VALUES (?, ?, ?, ?, ?)", (recording_id, number, first, last, data)
            )
            self._conn.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?)", [(recording_id, h) for h in hexes])

    def recording(self, recording_id: int) -> tuple[float, float | None] | None:
        rows = self._query("SELECT started_at, ended_at FROM recordings WHERE id = ?", recording_id)
        return rows[0] if rows else None

    def span(self, recording_id: int) -> tuple[float, float] | None:
        first, last = self._query("SELECT MIN(first), MAX(last) FROM chunks WHERE recording = ?", recording_id)[0]
        return None if first is None else (first, last)

    def trimmed(self, recording_id: int) -> bool:
        """O primeiro bloco não existe."""
        return not self._query("SELECT 1 FROM chunks WHERE recording = ? AND number = 0", recording_id)

    def total_span(self) -> tuple[float, float] | None:
        """Início e fim de tudo o que está guardado."""
        first, last = self._query(
            "SELECT MIN(first), MAX(last) FROM (SELECT MIN(first) AS first, MAX(last) AS last FROM chunks "
            "UNION ALL SELECT MIN(first), MAX(last) FROM kept)"
        )[0]
        return None if first is None else (first, last)

    def blocks(self, start: float, end: float, recording_id: int | None = None) -> list[Block]:
        """Blocos com dados no intervalo. Sem gravação, procura em todas e nos trajetos protegidos."""
        sql = "SELECT recording, number, started_at, last, LENGTH(data) FROM chunks JOIN recordings ON id = recording "
        if recording_id is not None:
            rows = self._query(
                sql + "WHERE recording = ? AND last >= ? AND first <= ? ORDER BY number", recording_id, start, end
            )
        else:
            # A subconsulta lê só o índice; sem ela, o SQLite buscaria na tabela cada bloco posterior a `start`.
            rows = self._query(
                sql + "WHERE (recording, number) IN "
                "(SELECT recording, number FROM chunks WHERE last >= ? AND first <= ?) "
                "UNION ALL SELECT NULL, rowid, first, last, LENGTH(data) FROM kept "
                "WHERE last >= ? AND first <= ? ORDER BY last",
                start, end, start, end,
            )  # fmt: skip
        return [Block(id_, number, round(origin * TIME), last, size) for id_, number, origin, last, size in rows]

    def read(self, recording_id: int | None, number: int) -> bytes:
        """KeyError se o bloco foi excluído."""
        if recording_id is None:
            rows = self._query("SELECT data FROM kept WHERE rowid = ?", number)
        else:
            rows = self._query("SELECT data FROM chunks WHERE recording = ? AND number = ?", recording_id, number)
        if not rows:
            raise KeyError((recording_id, number))
        return rows[0][0]

    # Gravações de versões anteriores, que ainda faltam no índice de passagens.

    def pending(self) -> list[tuple[int, float | None, bool]]:
        """(gravação, instante já indexado, simulada), em ordem de tempo."""
        rows = self._query(
            "SELECT recording, until, simulated FROM pending_index "
            "JOIN recordings ON id = recording ORDER BY started_at"
        )
        return [(id_, until, bool(simulated)) for id_, until, simulated in rows]

    def set_indexed(self, recording_id: int, until: float | None) -> None:
        """Anota até onde a gravação foi indexada; None: terminou."""
        with self.connection() as conn:
            if until is None:
                conn.execute("DELETE FROM pending_index WHERE recording = ?", (recording_id,))
            else:
                conn.execute("UPDATE pending_index SET until = ? WHERE recording = ?", (until, recording_id))

    def _query(self, sql: str, *values: Any) -> list[tuple]:
        with self._lock:
            return self._conn.execute(sql, values).fetchall()

    def _remove(self, recording_id: int, span: tuple[float, float] | None = None) -> bool:
        self.trimming(recording_id)
        with self._conn:
            if span:  # as passagens que só existiam nesta gravação
                self._conn.execute(
                    "DELETE FROM passages WHERE recording = ? AND protection IS NULL AND start >= ? AND end <= ? "
                    "AND end < ? AND NOT EXISTS (SELECT 1 FROM kept WHERE passage = passages.id)",
                    (recording_id, span[0] - MAX_GAP, span[1] + MAX_GAP, time.time() - OPEN_PASSAGE),
                )
            self._conn.execute("DELETE FROM pending_index WHERE recording = ?", (recording_id,))
            self._conn.execute("DELETE FROM chunks WHERE recording = ?", (recording_id,))
            self._conn.execute("DELETE FROM seen WHERE recording = ?", (recording_id,))
            return self._conn.execute("DELETE FROM recordings WHERE id = ?", (recording_id,)).rowcount > 0


class Recorder:
    """Recebe o estado a cada segundo e grava blocos compactos."""

    def __init__(self, store: RecordingStore, *, chunk_seconds: float = 600.0, flush_seconds: float = 60.0) -> None:
        self._store = store
        self._chunk_seconds = chunk_seconds
        self._flush_seconds = flush_seconds
        self._lock = threading.RLock()
        self._id: int | None = None
        self._started_at = 0.0
        self._saved_bytes = 0  # blocos concluídos
        self._chunk_bytes = 0  # bloco atual
        self._number = 0
        self._chunk_start = 0.0
        self._flushed_at = 0.0
        self.failing = False  # a última tentativa de salvar falhou
        self._series: dict[str, tuple[_Series, _Series]] = {}
        self._last: dict[str, tuple[int, int]] = {}  # último instante de posição e de voo

    @property
    def active(self) -> dict[str, Any] | None:
        with self._lock:
            if self._id is None:
                return None
            return {
                "id": self._id,
                "started_at": self._started_at,
                "bytes": self._saved_bytes + self._chunk_bytes,
            }

    def start(self, now: float, *, simulated: bool = False) -> int:
        with self._lock:
            if self._id is not None:
                raise RuntimeError("Já existe uma gravação ativa")
            self._id = self._store.begin(now, simulated)
            self._started_at = self._chunk_start = self._flushed_at = now
            self._saved_bytes = self._chunk_bytes = self._number = 0
            self._series, self._last = {}, {}
            self.failing = False
            return self._id

    def add(self, now: float, aircraft: list[Aircraft]) -> None:
        with self._lock:
            if self._id is None:
                return
            for plane in aircraft:
                self._add_plane(now, plane)
            if self.failing and now - self._flushed_at < self._flush_seconds:
                return  # disco cheio: tenta de novo depois, sem perder o que está na memória
            if now - self._chunk_start >= self._chunk_seconds:
                self._flush(now)
                self._number += 1
                self._saved_bytes += self._chunk_bytes
                self._chunk_bytes = 0
                self._series = {}
                self._chunk_start = now
            elif now - self._flushed_at >= self._flush_seconds:
                self._flush(now)

    def stop(self, now: float) -> None:
        with self._lock:
            if self._id is None:
                return
            recording_id = self._id
            try:
                self._flush(now)
            finally:
                self._id = None
                self._series, self._last = {}, {}
                self._store.finish(recording_id, now)

    def _add_plane(self, now: float, plane: Aircraft) -> None:
        last_position, last_state = self._last.get(plane.hex, (-1, -1))
        state_time = round((now - plane.seen_s) * TIME)
        position_time = -1
        if plane.lat is not None and plane.lon is not None:
            age = plane.seen_s if plane.seen_pos_s is None else plane.seen_pos_s
            position_time = round((now - age) * TIME)
        # Dado que já expirou, ou repetido pela leitura seguinte do mesmo arquivo.
        oldest = round((now - MAX_GAP) * TIME)
        new_position = position_time > max(last_position, oldest)
        new_state = state_time > max(last_state, oldest)
        if not new_position and not new_state:
            return
        if plane.hex not in self._series:
            self._series[plane.hex] = (_Series(POSITION_WRAPS, _position_fits), _Series(STATE_WRAPS, _state_fits))
        position, state = self._series[plane.hex]
        if new_position:
            position.add((position_time, (round(plane.lat * DEGREE), round(plane.lon * DEGREE)), None))
            last_position = position_time
        if new_state:
            values = (
                None if plane.alt_ft is None else round(plane.alt_ft / FEET),
                None if plane.speed_kt is None else round(plane.speed_kt),
                None if plane.track is None else round(plane.track) % TURN,
                None if plane.vrate_fpm is None else round(plane.vrate_fpm / RATE),
            )
            state.add((state_time, values, (plane.flight, plane.squawk, plane.category, plane.on_ground)))
            last_state = state_time
        self._last[plane.hex] = (last_position, last_state)

    def _flush(self, now: float) -> None:
        self._flushed_at = now
        if not self._series:
            return
        tracks = {hex_code: _Track(p.points(), s.points()) for hex_code, (p, s) in self._series.items()}
        times = [point[0] for track in tracks.values() for point in (*track.position, *track.state)]
        data = _encode(tracks, round(self._started_at * TIME))
        self.failing = True
        self._store.save_chunk(self._id, self._number, min(times) / TIME, max(times) / TIME, data, tracks)
        self.failing = False
        self._chunk_bytes = len(data)


# --- Reprodução --------------------------------------------------------------


@dataclass
class TrackPoint:
    """Ponto de um trajeto guardado."""

    ts: float  # UTC, segundos
    lat: float
    lon: float
    alt_ft: int | None = None
    speed_kt: float | None = None
    track: float | None = None
    on_ground: bool = False
    gap: bool = False  # mais de 60 s sem sinal antes deste ponto


class _Player:
    """Refaz o espaço aéreo a partir dos blocos. Pode ser usado por várias threads."""

    def __init__(self, store: RecordingStore, recording_id: int | None) -> None:
        self._store = store
        self._id = recording_id
        self._lock = threading.RLock()
        self._decoded: OrderedDict[Block, dict[str, _Track]] = OrderedDict()
        self._window: tuple[list[Block], dict[str, _Track]] = ([], {})

    def frame(self, at: float) -> list[Aircraft]:
        tracks = self._load(at - MAX_GAP, at + MAX_GAP)
        planes = (_plane(hex_code, track, at * TIME) for hex_code, track in sorted(tracks.items()))
        return [plane for plane in planes if plane]

    def trail(self, hex: str, at: float, seconds: float = 1800.0) -> list[TrailPoint]:
        track = self._load(at - seconds, at + MAX_GAP, hex).get(hex)
        if track is None:
            return []
        first, now = (at - seconds) * TIME, at * TIME
        result = []
        for t, values, _ in track.position:
            if first <= t <= now:
                result.append(_trail_point(track, t, values))
        # A ponta do rastro acompanha a posição interpolada.
        i = _index(track.position, now)
        if result and i + 1 < len(track.position) and _joined(track.position[i], track.position[i + 1]):
            if now > track.position[i][0]:
                values = _between(track.position[i], track.position[i + 1], now, POSITION_WRAPS)
                result.append(_trail_point(track, now, values))
        return result[-TRAIL_MAX:]

    def _load(self, start: float, end: float, only: str | None = None) -> dict[str, _Track]:
        """Séries do intervalo, de todas as aeronaves ou de uma, com os blocos vizinhos unidos."""
        for _ in range(5):
            blocks = self._store.blocks(start, end, self._id)
            try:
                with self._lock:
                    if only is not None:
                        return self._merge(blocks, only)
                    if blocks != self._window[0]:
                        self._window = (blocks, self._merge(blocks, None))
                    return self._window[1]
            except KeyError:  # a limpeza excluiu ou trocou um bloco neste instante
                continue
        raise KeyError(self._id)

    def _merge(self, blocks: list[Block], only: str | None) -> dict[str, _Track]:
        merged: dict[str, _Track] = {}
        for block in blocks:
            tracks = self._decode(block)
            for hex_code in tracks if only is None else tracks.keys() & {only}:
                target = merged.setdefault(hex_code, _Track())
                target.position.extend(tracks[hex_code].position)
                target.state.extend(tracks[hex_code].state)
        for track in merged.values():
            track.position, track.state = _ordered(track.position), _ordered(track.state)
        return merged

    def _decode(self, block: Block) -> dict[str, _Track]:
        if block not in self._decoded:
            self._decoded[block] = _decode(self._store.read(block.recording, block.number), block.origin)
        self._decoded.move_to_end(block)
        while len(self._decoded) > CACHED_CHUNKS:
            self._decoded.popitem(last=False)
        return self._decoded[block]


class Replay(_Player):
    """Uma gravação."""

    def __init__(self, store: RecordingStore, recording_id: int) -> None:
        found = store.recording(recording_id)
        if found is None:
            raise KeyError(recording_id)
        super().__init__(store, recording_id)
        span = store.span(recording_id)
        # A limpeza pode ter excluído os primeiros blocos.
        self.start = span[0] if span and store.trimmed(recording_id) else found[0]
        self.end = found[1] if found[1] is not None else max(self.start, span[1] if span else self.start)


class Timeline(_Player):
    """Todas as gravações e os trajetos protegidos, por instante absoluto."""

    def __init__(self, store: RecordingStore) -> None:
        super().__init__(store, None)

    def span(self) -> tuple[float, float] | None:
        return self._store.total_span()

    def points(self, hex: str, start: float, end: float) -> list[TrackPoint]:
        """Trajeto no intervalo, com os pontos em que a posição, a altitude ou a velocidade mudam."""
        track = self._load(start - MAX_GAP, end + MAX_GAP, hex).get(hex)
        if track is None:
            return []
        result: list[TrackPoint] = []
        previous = None
        for t in sorted({point[0] for point in (*track.position, *track.state)}):
            if not start <= t / TIME <= end:
                continue
            position = _sample(track.position, t, POSITION_WRAPS)
            if position is None or position[2] > 0:  # sem posição recebida neste instante
                continue
            point = TrackPoint(t / TIME, *_degrees(position[0]), gap=previous is not None and t - previous > GAP)
            state = _sample(track.state, t, STATE_WRAPS)
            if state:
                point.alt_ft, point.speed_kt, point.track, _ = _measures(state[0])
                point.on_ground = state[1][3]
            result.append(point)
            previous = t
        return result


def _ordered(points: list[Point]) -> list[Point]:
    """Gravações seguidas e trajetos protegidos podem repetir os pontos da borda."""
    if all(a[0] < b[0] for a, b in pairwise(points)):
        return points
    return list({point[0]: point for point in sorted(points, key=lambda point: point[0])}.values())


def _index(points: list[Point], t: float) -> int:
    """Último ponto até o instante t; -1 se não houver."""
    return bisect_right(points, t, key=lambda point: point[0]) - 1


def _joined(a: Point, b: Point) -> bool:
    return b[0] - a[0] <= GAP


def _sample(points: list[Point], t: float, wraps: tuple[int, ...]) -> tuple[list[float | None], Label | None, float] | None:
    """Valores, textos e idade em segundos no instante t."""
    i = _index(points, t)
    if i < 0:
        return None
    point = points[i]
    if i + 1 < len(points) and _joined(point, points[i + 1]):
        return _between(point, points[i + 1], t, wraps), point[2], 0.0
    age = (t - point[0]) / TIME
    return (list(point[1]), point[2], age) if age <= MAX_GAP else None


def _degrees(values: list[float | None] | Values) -> tuple[float, float]:
    lon = _turn(values[1], WORLD)
    return round(values[0] / DEGREE, 5), round(lon / DEGREE, 5)


def _feet(value: float | None) -> int | None:
    return None if value is None else round(value * FEET)


def _measures(values: list[float | None]) -> tuple[int | None, float | None, float | None, int | None]:
    """Altitude, velocidade, proa e razão de subida nas unidades de `Aircraft`."""
    alt, speed, heading, rate = values
    return (
        _feet(alt),
        None if speed is None else round(speed, 1),
        None if heading is None else round(heading % TURN, 1) % TURN,
        None if rate is None else round(rate * RATE),
    )


def _trail_point(track: _Track, t: float, values: list[float | None] | Values) -> TrailPoint:
    state = _sample(track.state, t, STATE_WRAPS)
    return TrailPoint(t / TIME, *_degrees(values), _feet(state[0][0]) if state else None)


def _plane(hex_code: str, track: _Track, t: float) -> Aircraft | None:
    position = _sample(track.position, t, POSITION_WRAPS)
    state = _sample(track.state, t, STATE_WRAPS)
    if position is None and state is None:
        return None
    plane = Aircraft(hex_code, seen_s=min(s[2] for s in (position, state) if s))
    if state:
        values, (plane.flight, plane.squawk, plane.category, plane.on_ground), _ = state
        plane.alt_ft, plane.speed_kt, plane.track, plane.vrate_fpm = _measures(values)
    if position:
        plane.lat, plane.lon = _degrees(position[0])
        plane.seen_pos_s = position[2]
        plane.stale = position[2] > STALE_AFTER
    return plane
