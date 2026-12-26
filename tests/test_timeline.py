"""Linha do tempo: todas as gravações como uma só."""

from dataclasses import replace

import pytest

from airspace import Flight, Sky, recording
from flights import T0, angle, distance, receive, truth
from helpers import DAY
from sdr_airplane.recording import Recorder, Replay

HEX = "e4f001"


@pytest.fixture
def sky(tmp_path):
    result = Sky(tmp_path / "gravacoes" / "recordings.sqlite")
    yield result
    result.close()


def test_sem_gravacoes(sky):
    timeline = sky.timeline()
    assert timeline.span() is None
    assert timeline.frame(T0) == []
    assert timeline.trail(HEX, T0) == []
    assert timeline.points(HEX, T0, T0 + 100) == []


def test_igual_a_reproducao_de_cada_gravacao(sky):
    first = sky.record(T0, 600, [Flight(HEX), Flight("e4f002", first=200, lat=-22)])
    second = sky.record(T0 + DAY, 600, [Flight(HEX, lat=-20)])
    timeline = sky.timeline()
    assert timeline.span() == pytest.approx((T0, T0 + DAY + 600), abs=1)
    for recording_id, start in ((first, T0), (second, T0 + DAY)):
        replay = Replay(sky.store, recording_id)
        for t in range(0, 600, 47):
            assert timeline.frame(start + t) == replay.frame(start + t), t
            assert timeline.trail(HEX, start + t) == replay.trail(HEX, start + t), t
    assert timeline.frame(T0 + DAY / 2) == []  # entre as gravações
    assert timeline.frame(T0 - DAY) == timeline.frame(T0 + 9 * DAY) == []


def test_troca_de_gravacao_no_meio_do_voo(sky):
    """À meia-noite começa outra gravação: o voo continua inteiro."""
    whole = Flight(HEX)
    sky.record(T0, 600, [whole])
    # Continuação do mesmo voo, com o tempo contado desde a primeira gravação.
    recorder = Recorder(sky.store)
    recorder.start(T0 + 602)
    for t in range(605, 1201, 5):
        recorder.add(T0 + t, [whole.at(t)])
    recorder.stop(T0 + 1200)
    timeline = sky.timeline()
    for t in range(570, 640, 3):
        [plane] = timeline.frame(T0 + t)
        want = whole.at(t)
        assert distance(plane.lat, plane.lon, want.lat, want.lon) <= 120, t
        assert not plane.stale
    points = timeline.points(HEX, T0, T0 + 1200)
    assert points[0].ts == pytest.approx(T0, abs=1)
    assert points[-1].ts == pytest.approx(T0 + 1200, abs=1)
    assert not any(p.gap for p in points[1:])
    times = [p.ts for p in points]
    assert times == sorted(set(times))
    trail = timeline.trail(HEX, T0 + 900)
    assert trail[0].ts < T0 + 100 and trail[-1].ts > T0 + 800


@pytest.mark.parametrize("name", ["curva", "subida-descida", "longitude-180", "pouso", "no-solo"])
def test_pontos_fieis(sky, name):
    states = truth(name, 400)
    received = receive(states, all_messages=True)
    recorder = Recorder(sky.store, chunk_seconds=90, flush_seconds=20)
    recorder.start(T0)
    for now, plane in received.snapshots:
        recorder.add(now, [plane])
    recorder.stop(T0 + 400)
    points = sky.points(HEX, T0, T0 + 400)
    assert all(isinstance(p, recording.TrackPoint) for p in points)
    assert points[0].ts <= T0 + 1 and points[-1].ts >= T0 + 398
    for p in points:
        want = states[round(p.ts - T0)]
        assert distance(p.lat, p.lon, want.lat, want.lon) <= 70, p.ts - T0
        assert -180 <= p.lon <= 180
        assert (p.alt_ft is None) == (want.alt_ft is None)
        if want.alt_ft is not None:
            assert abs(p.alt_ft - want.alt_ft) <= 90
        assert abs(p.speed_kt - want.speed_kt) <= 6
        assert angle(p.track, want.track) <= 6
        assert p.on_ground is want.on_ground
        assert p.gap is False or p is points[0]


def test_pontos_so_do_intervalo_e_da_aeronave(sky):
    sky.record(T0, 1200, [Flight(HEX), Flight("e4f002", lat=-10.0)])
    points = sky.points(HEX, T0 + 300, T0 + 600)
    assert points
    assert all(T0 + 300 <= p.ts <= T0 + 600 and p.lat < -20 for p in points)
    assert sky.points("000000", T0, T0 + 1200) == []
    assert sky.points(HEX, T0 + 600, T0 + 300) == []


@pytest.mark.parametrize(("silence", "gap"), [(50, False), (75, True), (900, True)])
def test_falha_de_sinal_marcada(sky, silence, gap):
    flight = Flight(HEX, silent=range(301, 300 + silence))
    sky.record(T0, 1800, [flight])
    points = sky.points(HEX, T0, T0 + 1800)
    [after] = [i for i, p in enumerate(points) if p.ts > T0 + 301 and points[i - 1].ts <= T0 + 301]
    assert points[after].gap is gap
    assert [p.gap for p in points[1:]].count(True) == int(gap)


def test_aeronave_sem_posicao_nao_tem_pontos(sky):
    recorder = Recorder(sky.store)
    recorder.start(T0)
    for t in range(60):
        recorder.add(T0 + t, [replace(Flight(HEX).at(t), lat=None, lon=None)])
    recorder.stop(T0 + 60)
    assert sky.points(HEX, T0, T0 + 60) == []
    assert [p.hex for p in sky.timeline().frame(T0 + 30)] == [HEX]


def test_gravacao_excluida_sai_da_linha_do_tempo(sky):
    first = sky.record(T0, 300, [Flight(HEX)])
    sky.record(T0 + DAY, 300, [Flight(HEX)])
    timeline = sky.timeline()
    assert timeline.frame(T0 + 100)
    sky.store.delete(first)
    assert timeline.frame(T0 + 100) == []
    assert timeline.span()[0] == pytest.approx(T0 + DAY, abs=1)
