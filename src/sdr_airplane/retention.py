"""Apaga o que passou do prazo, sem perder o que foi protegido.

A exclusão não pode ser desfeita. Por isso cada bloco é apagado na mesma transação que
guarda os trajetos protegidos dele, e o prazo e as proteções são relidos em cada transação.
"""

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any, NamedTuple

from .recording import MAX_GAP, RecordingStore, extract
from .settings import Settings

log = logging.getLogger(__name__)

DAY = 86_400
BATCH_ROWS = 1000  # passagens lidas por transação
BATCH_BLOCKS = 32
BATCH_BYTES = 500_000  # mais que isto por transação atrasaria a gravação
REST = 0.02  # intervalo mínimo entre transações, em segundos


class _Protected(NamedTuple):
    id: int
    hex: str
    start: float
    end: float
    scope: str

    def crosses(self, first: float, last: float) -> bool:
        return self.start - MAX_GAP <= last and self.end + MAX_GAP >= first


class _Block(NamedTuple):
    recording: int
    number: int
    started_at: float
    first: float
    last: float
    size: int


class Retention:
    def __init__(self, store: RecordingStore, settings: Settings, clock_ok: Callable[[], bool]) -> None:
        self._store = store
        self._settings = settings
        self._clock_ok = clock_ok
        self._busy = threading.Lock()
        self._stop = threading.Event()
        self.last: dict[str, Any] | None = None  # última limpeza feita

    def preview(self, days: int) -> dict[str, Any]:
        """O que seria apagado agora com este prazo."""
        before = time.time() - days * DAY
        with self._store.connection() as conn:
            passages = conn.execute(
                "SELECT COUNT(*) FROM passages WHERE end < ? AND protection IS NULL", (before,)
            ).fetchone()[0]
            guards = [p for p in _protected(conn, before) if p.scope != "track"]
            rows = conn.execute("SELECT first, last, LENGTH(data) FROM chunks WHERE last < ?", (before,)).fetchall()
        rows = [row for row in rows if not any(p.crosses(row[0], row[1]) for p in guards)]
        dates = {datetime.fromtimestamp(ts).date() for row in rows for ts in row[:2]}
        return {"passages": passages, "days": len(dates), "bytes": sum(row[2] for row in rows), "before": before}

    def run(self, now: float) -> dict[str, Any]:
        """Apaga em lotes curtos. Pode ser interrompida em qualquer ponto e repetida."""
        with self._busy:
            result = {"at": now, "passages": 0, "blocks": 0, "bytes": 0}
            # Gravações fora do índice ainda não puderam ser protegidas por ninguém.
            if self._before(now) is None or not self._clock_ok() or self._store.pending():
                return result
            # Primeiro as passagens: depois disto, ninguém marca uma cujo trajeto já foi apagado.
            self._delete_passages(now, result)
            self._delete_blocks(now, result)
            self.last = result
            if result["blocks"] or result["passages"]:
                log.info("Limpeza: %(passages)d passagens e %(blocks)d blocos (%(bytes)d bytes)", result)
            return result

    def close(self) -> None:
        """Interrompe a limpeza e espera o lote atual."""
        self._stop.set()
        with self._busy:
            pass

    def _before(self, now: float) -> float | None:
        days = self._settings.values.retention_days
        return None if days is None or self._stop.is_set() else now - days * DAY

    def _rest(self, began: float) -> None:
        # A trava não é justa: sem esta pausa, a gravação poderia esperar vários lotes.
        self._stop.wait(max(REST, time.monotonic() - began))

    def _delete_passages(self, now: float, result: dict[str, Any]) -> None:
        position = 0
        while True:
            began = time.monotonic()
            with self._store.connection() as conn:
                before = self._before(now)
                top = conn.execute(
                    "SELECT MAX(id) FROM (SELECT id FROM passages WHERE id > ? ORDER BY id LIMIT ?)",
                    (position, BATCH_ROWS),
                ).fetchone()[0]
                if before is None or top is None:
                    return
                expired = conn.execute(
                    "SELECT id FROM passages WHERE id > ? AND id <= ? AND end < ? AND protection IS NULL",
                    (position, top, before),
                ).fetchall()
                conn.executemany("DELETE FROM kept WHERE passage = ?", expired)
                conn.executemany("DELETE FROM passages WHERE id = ?", expired)
            result["passages"] += len(expired)
            position = top
            self._rest(began)

    def _delete_blocks(self, now: float, result: dict[str, Any]) -> None:
        seen = (float("-inf"), 0.0, 0, 0)  # segue adiante dos blocos que ficam
        while (before := self._before(now)) is not None:
            began = time.monotonic()
            with self._store.connection() as conn:
                blocks = _expired(conn, before, seen)
                protected = _protected(conn, before)
            if not blocks:
                return
            copies = [(block, self._copies(block, protected)) for block in blocks]
            with self._store.connection() as conn:
                # Uma proteção marcada ou desfeita desde a leitura: refaz o lote.
                if _protected(conn, before) != protected or self._before(now) != before:
                    continue
                for block, tracks in copies:
                    if tracks is None:
                        continue
                    key = block.recording, block.number
                    if not conn.execute("DELETE FROM chunks WHERE recording = ? AND number = ?", key).rowcount:
                        continue  # a gravação foi excluída enquanto isso
                    conn.executemany("INSERT INTO kept VALUES (?, ?, ?, ?)", tracks)
                    result["blocks"] += 1
                    result["bytes"] += block.size
                for recording in {block.recording for block in blocks}:
                    self._store.trimming(recording)
                    self._delete_empty(conn, recording)
            seen = (blocks[-1].last, blocks[-1].first, blocks[-1].recording, blocks[-1].number)
            self._rest(began)

    def _copies(self, block: _Block, protected: list[_Protected]) -> list[tuple] | None:
        """Trajetos a guardar antes de apagar o bloco. None: o bloco fica."""
        crossing = [p for p in protected if p.crosses(block.first, block.last)]
        if any(p.scope != "track" for p in crossing):
            return None
        if not crossing:
            return []
        try:
            data = self._store.read(block.recording, block.number)
            tracks = [(p.id, extract(data, block.started_at, p.hex, p.start, p.end)) for p in crossing]
        except KeyError:
            return None
        except Exception:
            log.exception("Bloco ilegível com trajeto protegido; não será apagado: %s", block)
            return None
        return [(passage, *track) for passage, track in tracks if track]

    def _delete_empty(self, conn: sqlite3.Connection, recording: int) -> None:
        if recording == self._store.active_id:
            return
        if conn.execute("SELECT 1 FROM chunks WHERE recording = ? LIMIT 1", (recording,)).fetchone():
            return
        conn.execute("DELETE FROM seen WHERE recording = ?", (recording,))
        conn.execute("DELETE FROM recordings WHERE id = ?", (recording,))


def _protected(conn: sqlite3.Connection, before: float) -> list[_Protected]:
    """Passagens protegidas que podem ter dados vencidos."""
    rows = conn.execute(
        "SELECT id, hex, start, end, protection FROM passages "
        "WHERE protection > '' AND start < ? ORDER BY id",  # com IS NOT NULL, o SQLite não usaria o índice
        (before + MAX_GAP,),
    )
    return [_Protected(*row) for row in rows]


def _expired(conn: sqlite3.Connection, before: float, seen: tuple[float, float, int, int]) -> list[_Block]:
    rows = conn.execute(
        "SELECT recording, number, started_at, first, last, LENGTH(data) FROM chunks JOIN recordings ON id = recording "
        "WHERE last < ? AND (last, first, recording, number) > (?, ?, ?, ?) "
        "ORDER BY last, first, recording, number LIMIT ?",
        (before, *seen, BATCH_BLOCKS),
    )
    result: list[_Block] = []
    size = 0
    for row in rows:
        block = _Block(*row)
        size += block.size
        if result and size > BATCH_BYTES:
            break
        result.append(block)
    return result
