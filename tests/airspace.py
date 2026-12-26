"""Espaço aéreo sintético gravado e indexado, para limpeza, linha do tempo e pesquisa."""

import math
from dataclasses import dataclass, field

import pytest

from flights import distance
from helpers import Module
from sdr_airplane.models import Aircraft
from sdr_airplane.recording import Recorder, RecordingStore

passages = Module("passages")
recording = Module("recording")
STEP = 5


@dataclass
class Flight:
    """Voo em curva suave, de `first` a `last` segundos após o início da gravação."""

    hex: str
    first: int = 0
    last: int = 10**9
    lat: float = -23.5
    lon: float = -46.6
    alt: int = 5000
    silent: range = range(0)
    fields: dict = field(default_factory=dict)

    def at(self, t: float) -> Aircraft | None:
        if not self.first <= t <= self.last or int(t) in self.silent:
            return None
        s = t - self.first
        return Aircraft(
            self.hex, lat=round(self.lat + 0.05 * math.sin(s / 90), 6),
            lon=round(self.lon + 0.001 * s, 6), alt_ft=self.alt + 25 * int(s / 10),
            speed_kt=250.0, track=90.0, vrate_fpm=128, seen_pos_s=0.0,
            **{"flight": self.hex.upper()} | self.fields,
        )  # fmt: skip


class Sky:
    def __init__(self, path):
        self.path = path
        self.store = RecordingStore(path)
        self.index = passages.PassageIndex(self.store)

    def record(self, start: float, seconds: int, flights: list[Flight], *, chunk=120,
               step=STEP, simulated=False) -> int:  # fmt: skip
        recorder = Recorder(self.store, chunk_seconds=chunk, flush_seconds=chunk)
        recording_id = recorder.start(start, simulated=simulated)
        for t in range(0, seconds + 1, step):
            planes = [plane for f in flights if (plane := f.at(t))]
            recorder.add(start + t, planes)
            again = [plane for f in flights if (plane := f.at(t))]
            self.index.add(start + t, again, recording_id, simulated=simulated)
        recorder.stop(start + seconds)
        self.index.flush()
        return recording_id

    def rows(self, sql: str, *values) -> list[dict]:
        with self.store.connection() as conn:
            cursor = conn.execute(sql, values)
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def passages(self, hex: str | None = None) -> list[dict]:
        found = self.rows("SELECT * FROM passages ORDER BY start, id")
        return [p for p in found if hex in (None, p["hex"])]

    def timeline(self):
        """Nova a cada vez: sem nada guardado em memória."""
        return recording.Timeline(self.store)

    def points(self, hex: str, start: float, end: float) -> list:
        return self.timeline().points(hex, start, end)

    def frame(self, at: float) -> dict[str, Aircraft]:
        return {plane.hex: plane for plane in self.timeline().frame(at)}

    def close(self):
        self.store.close()


def assert_same_points(got: list, want: list) -> None:
    """O mesmo trajeto, ponto a ponto."""
    assert len(got) == len(want) > 0
    for a, b in zip(got, want, strict=True):
        assert a.ts == pytest.approx(b.ts, abs=0.05)
        assert (a.lat, a.lon) == pytest.approx((b.lat, b.lon), abs=1e-4)
        assert (a.alt_ft, a.on_ground, a.gap) == (b.alt_ft, b.on_ground, b.gap), a.ts
        for name in ("speed_kt", "track"):
            assert getattr(a, name) == pytest.approx(getattr(b, name), abs=1), (name, a.ts)


def assert_same_plane(got: Aircraft | None, want: Aircraft) -> None:
    assert got is not None
    assert distance(got.lat, got.lon, want.lat, want.lon) <= 15
    assert (got.hex, got.flight, got.squawk, got.category) == (
        want.hex, want.flight, want.squawk, want.category,
    )  # fmt: skip
    assert got.alt_ft == pytest.approx(want.alt_ft, abs=25)
