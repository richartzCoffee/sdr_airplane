"""Gravação e reprodução, sem servidor. Todo o tempo é sintético."""

import random
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from flights import LIMITS, PROFILES, T0, angle, distance, receive, truth
from sdr_airplane.models import Aircraft
from sdr_airplane.recording import Recorder, RecordingStore, Replay

EPS = 0.001  # consulta logo após o instante, sem depender do arredondamento do float


@pytest.fixture
def path(tmp_path):
    folder = tmp_path / "gravacoes"
    folder.mkdir()
    return folder / "recordings.sqlite"


@pytest.fixture
def store(path):
    s = RecordingStore(path)
    yield s
    s.close()


def record(store, snapshots, *, stop=True, simulated=False, **options) -> int:
    """`snapshots`: pares (instante, aeronave ou lista), em qualquer ordem."""
    frames: dict[float, list] = {}
    for now, planes in snapshots:
        frames.setdefault(now, []).extend(planes if isinstance(planes, list) else [planes])
    recorder = Recorder(store, **options)
    times = sorted(frames)
    recording_id = recorder.start(times[0], simulated=simulated)
    for now in times:
        recorder.add(now, frames[now])
    if stop:
        recorder.stop(times[-1])
    return recording_id


def at(replay, now, hex="e4f001"):
    return next((a for a in replay.frame(now) if a.hex == hex), None)


def assert_data(got: Aircraft | None, want: Aircraft, when: float):
    assert got is not None, when
    for name in ("flight", "squawk", "category", "on_ground"):
        assert getattr(got, name) == getattr(want, name), (name, when)
    for name, limit in LIMITS.items():
        a, b = getattr(got, name), getattr(want, name)
        assert (a is None) == (b is None), (name, when)
        if b is not None:
            assert abs(a - b) <= limit, (name, when)
    assert (got.track is None) == (want.track is None), when
    if want.track is not None:
        assert 0 <= got.track <= 360
        assert angle(got.track, want.track) <= 4 + EPS * 10, when
    assert got.seen_s < 1, when


def assert_position(got: Aircraft | None, lat: float, lon: float, when: float):
    assert got is not None and got.lat is not None, when
    assert -180 <= got.lon <= 180
    assert distance(got.lat, got.lon, lat, lon) <= 60.5, when
    assert not got.stale, when


def assert_faithful(replay, received, until=float("inf")):
    for now, want in received.data:
        if now <= until:
            assert_data(at(replay, now + EPS), want, now - T0)
    for now, lat, lon in received.positions:
        if now <= until:
            assert_position(at(replay, now + EPS), lat, lon, now - T0)


# --- fidelidade -------------------------------------------------------------


@pytest.mark.parametrize("options", [{}, {"chunk_seconds": 20, "flush_seconds": 5}],
                         ids=["bloco-padrao", "blocos-curtos"])  # fmt: skip
@pytest.mark.parametrize("name", PROFILES)
def test_reproducao_fiel(store, name, options):
    received = receive(truth(name, 400))
    replay = Replay(store, record(store, received.snapshots, **options))
    assert replay.start == pytest.approx(T0, abs=1)
    assert replay.end == pytest.approx(T0 + 400, abs=1)
    assert_faithful(replay, received)


@pytest.mark.parametrize("name", ["reto", "curva", "longitude-180"])
def test_sem_buraco_nem_salto_entre_blocos(store, name):
    states = truth(name, 200)
    received = receive(states)
    replay = Replay(store, record(store, received.snapshots, chunk_seconds=15, flush_seconds=4))
    last = received.positions[-1][0]
    speed = states[0].speed_kt * 1852 / 3600
    previous, now = None, T0 + EPS
    while now <= last:
        plane = at(replay, now)
        assert plane is not None and plane.lat is not None, now - T0
        if previous:
            step = distance(previous.lat, previous.lon, plane.lat, plane.lon)
            assert step <= speed * 0.5 + 60, now - T0
        previous, now = plane, now + 0.5


def test_aeronave_parada_continua_presente(store):
    parked = Aircraft("e40002", lat=-23.5, lon=-46.6, on_ground=True, speed_kt=0.0, seen_pos_s=0.0)
    snapshots = [(T0 + t, parked) for t in range(301)]
    replay = Replay(store, record(store, snapshots, chunk_seconds=40, flush_seconds=10))
    for t in range(0, 300, 7):
        plane = at(replay, T0 + t + EPS, "e40002")
        assert plane is not None and not plane.stale, t
        assert distance(plane.lat, plane.lon, -23.5, -46.6) <= 60


def test_varias_aeronaves_em_ordem_e_so_depois_do_primeiro_dado(store):
    base = truth("reto", 100)
    snapshots = [(T0 + t, replace(a, hex="ffffff", seen_pos_s=0.0)) for t, a in enumerate(base)]
    snapshots += [
        (T0 + t, replace(a, hex="~2a1b3c", seen_pos_s=0.0)) for t, a in enumerate(base) if t >= 50
    ]
    snapshots += [
        (T0 + t, replace(a, hex="aaaaaa", seen_pos_s=0.0)) for t, a in enumerate(base) if t >= 80
    ]
    replay = Replay(store, record(store, snapshots))
    assert [a.hex for a in replay.frame(T0 + 49)] == ["ffffff"]
    assert {a.hex for a in replay.frame(T0 + 60)} == {"ffffff", "~2a1b3c"}
    hexes = [a.hex for a in replay.frame(T0 + 90)]
    assert hexes == sorted(["ffffff", "~2a1b3c", "aaaaaa"])
    assert replay.frame(T0 - 10) == []


@pytest.mark.parametrize("options", [{}, {"chunk_seconds": 7, "flush_seconds": 3}],
                         ids=["bloco-padrao", "blocos-curtos"])  # fmt: skip
def test_mudancas_de_codigo_sao_exatas(store, options):
    snapshots = []
    for t, state in enumerate(truth("reto", 90)):
        plane = replace(
            state,
            seen_pos_s=0.0,
            flight=None if t < 20 else "AZU7305" if t < 50 else "AZU9999",
            squawk=None if t < 10 else "3464" if t < 33 else "7700" if t < 34 else "7600",
            category=None if t < 5 else "A3",
        )
        snapshots.append((T0 + t, plane))
    replay = Replay(store, record(store, snapshots, **options))
    for now, want in snapshots:
        got = at(replay, now + EPS)
        for name in ("flight", "squawk", "category"):
            assert getattr(got, name) == getattr(want, name), (name, now - T0)


def test_campos_ausentes(store):
    snapshots = [(T0 + t, Aircraft("e4f002")) for t in range(31)]
    # Altitude e velocidade chegam no segundo 15.
    snapshots = [
        (now, replace(a, alt_ft=37000, speed_kt=451.0) if now >= T0 + 15 else a)
        for now, a in snapshots
    ]
    replay = Replay(store, record(store, snapshots))
    before, after = at(replay, T0 + 10, "e4f002"), at(replay, T0 + 20, "e4f002")
    empty = ("flight", "lat", "lon", "track", "vrate_fpm", "squawk", "category", "seen_pos_s")
    for plane in (before, after):
        assert [getattr(plane, name) for name in empty] == [None] * len(empty)
        assert (plane.on_ground, plane.stale) == (False, False)
    assert (before.alt_ft, before.speed_kt) == (None, None)
    assert abs(after.alt_ft - 37000) <= 75
    assert abs(after.speed_kt - 451) <= 5


def test_posicao_que_chega_depois_do_voo(store):
    snapshots = []
    for t, state in enumerate(truth("reto", 60)):
        located = replace(state, seen_pos_s=0.0)
        snapshots.append((T0 + t, located if t >= 30 else replace(state, lat=None, lon=None)))
    replay = Replay(store, record(store, snapshots))
    early = at(replay, T0 + 25)
    assert (early.lat, early.lon, early.seen_pos_s) == (None, None, None)
    assert early.flight == "AZU7305"
    late = snapshots[40][1]
    assert_position(at(replay, T0 + 40 + EPS), late.lat, late.lon, 40)


def test_campos_que_nao_sao_gravados(store):
    plane = replace(truth("reto", 0)[0], seen_pos_s=0.0, rssi=-20.0, messages=500,
                    registration="PS-ZZA", type="E295")  # fmt: skip
    replay = Replay(store, record(store, [(T0 + t, plane) for t in range(10)]))
    got = at(replay, T0 + 5)
    assert (got.rssi, got.messages, got.registration, got.type) == (None, 0, None, None)


# --- silêncio ---------------------------------------------------------------

BLOCKS = pytest.mark.parametrize("chunk", [600, 25], ids=["bloco-padrao", "blocos-curtos"])


@BLOCKS
@pytest.mark.parametrize("gap", [30, 55])
def test_silencio_curto_e_interpolado(store, gap, chunk):
    states = truth("reto", 250)
    received = receive(states, silence=range(101, 100 + gap), all_messages=True)
    replay = Replay(store, record(store, received.snapshots, chunk_seconds=chunk, flush_seconds=5))
    assert_faithful(replay, received)
    for t in range(101, 100 + gap):  # voo reto: a interpolação refaz o trecho perdido
        plane = at(replay, T0 + t)
        assert distance(plane.lat, plane.lon, states[t].lat, states[t].lon) <= 70, t


@BLOCKS
@pytest.mark.parametrize("gap", [65, 90])
def test_silencio_longo_some_e_volta(store, gap, chunk):
    states = truth("reto", 300)
    received = receive(states, silence=range(101, 100 + gap), all_messages=True)
    replay = Replay(store, record(store, received.snapshots, chunk_seconds=chunk, flush_seconds=5))
    assert_faithful(replay, received)
    last = states[100]
    for age in (10, 20, 40, 58):
        plane = at(replay, T0 + 100 + age)
        assert distance(plane.lat, plane.lon, last.lat, last.lon) <= 65, age  # não avança
        assert plane.seen_s == pytest.approx(age, abs=1)
        assert plane.seen_pos_s == pytest.approx(age, abs=1)
        assert plane.stale is (age > 15)
    for age in range(62, gap, 3):
        assert replay.frame(T0 + 100 + age) == [], age


@BLOCKS
def test_so_a_posicao_fica_em_silencio(store, chunk):
    states = truth("reto", 200)
    snapshots = []
    for t, state in enumerate(states):
        lost = 60 < t < 150
        source = states[60] if lost else state
        snapshots.append(
            (T0 + t, replace(state, lat=source.lat, lon=source.lon,
                             seen_pos_s=float(t - 60) if lost else 0.0, stale=lost and t > 75))
        )  # fmt: skip
    replay = Replay(store, record(store, snapshots, chunk_seconds=chunk, flush_seconds=5))
    for t in (90, 110):
        plane = at(replay, T0 + t + EPS)
        assert plane.seen_s < 1  # o voo continua a ser recebido
        assert plane.seen_pos_s == pytest.approx(t - 60, abs=1)
        assert plane.stale is True
        assert distance(plane.lat, plane.lon, states[60].lat, states[60].lon) <= 60.5
    assert at(replay, T0 + 140) is not None
    assert_position(at(replay, T0 + 160 + EPS), states[160].lat, states[160].lon, 160)


def test_dado_repetido_nao_vira_dado_novo(store):
    """O estado ao vivo repete o último dado, com `seen_s` crescente e arredondado."""
    rng = random.Random(3)
    fixed = replace(truth("reto", 0)[0], seen_pos_s=0.0)
    snapshots = [(T0 + t, replace(fixed, hex="ffffff")) for t in range(56)]
    for t in range(56):
        age = max(0.0, round(t + rng.uniform(-0.05, 0.05), 1))
        snapshots.append((T0 + t, replace(fixed, seen_s=age, seen_pos_s=age, stale=age > 15)))
    replay = Replay(store, record(store, snapshots))
    for t in (10, 30, 50):
        plane = at(replay, T0 + t)
        assert plane.seen_s == pytest.approx(t, abs=1)
        assert plane.seen_pos_s == pytest.approx(t, abs=1)
        assert plane.stale is (t > 15)
        assert at(replay, T0 + t, "ffffff").seen_s < 1
    assert len(replay.trail("e4f001", T0 + 50)) <= 2


# --- rastro -----------------------------------------------------------------


def test_rastro(store):
    states = truth("curva", 600)
    received = receive(states, all_messages=True)
    replay = Replay(store, record(store, received.snapshots, chunk_seconds=100))
    trail = replay.trail("e4f001", T0 + 400)
    times = [p.ts for p in trail]
    assert times == sorted(times)
    assert times[0] <= T0 + 5
    assert T0 + 340 <= times[-1] <= T0 + 400 + EPS  # nada do futuro
    assert len(trail) >= 10
    for p in trail:
        near = states[round(p.ts - T0)]
        assert distance(p.lat, p.lon, near.lat, near.lon) <= 65 + 0.5 * 250 * 1852 / 3600
        assert abs(p.alt_ft - 4000) <= 90

    recent = replay.trail("e4f001", T0 + 400, seconds=120)
    assert recent
    assert all(T0 + 280 - EPS <= p.ts <= T0 + 400 + EPS for p in recent)
    assert replay.trail("e4f001", T0 - 10) == []
    assert replay.trail("000000", T0 + 400) == []


# --- armazenamento ----------------------------------------------------------


def test_meta_de_espaco(store):
    """Menos de 5 KB por hora de voo em rota estável, sem perder a fidelidade."""
    flights = []
    for i in range(4):
        states = [replace(a, hex=f"e4000{i}") for a in truth("reto", 3600)]
        flights.append(receive(states, seed=i))
    recording_id = record(store, [s for f in flights for s in f.snapshots])
    [item] = store.list()
    assert item["bytes"] / len(flights) < 5 * 1024
    replay = Replay(store, recording_id)
    for i, flight in enumerate(flights):
        for now, lat, lon in flight.positions[::200]:
            assert_position(at(replay, now + EPS, f"e4000{i}"), lat, lon, now - T0)


def disk_usage(path) -> int:
    return sum(f.stat().st_size for f in path.parent.iterdir() if not f.name.endswith("-shm"))


def test_exclusao_devolve_o_espaco(store, path):
    rng = random.Random(5)
    small = receive(truth("reto", 60))
    keep = record(store, small.snapshots)
    snapshots = [
        (T0 + 1000 + t, [
            Aircraft(f"a000{i:02d}", lat=rng.uniform(-80, 80), lon=rng.uniform(-179, 179),
                     alt_ft=rng.randrange(0, 40000, 25), speed_kt=rng.uniform(0, 500),
                     track=rng.uniform(0, 359), seen_pos_s=0.0)
            for i in range(20)
        ])
        for t in range(300)
    ]  # fmt: skip
    big = record(store, snapshots)
    size = next(r["bytes"] for r in store.list() if r["id"] == big)
    before = disk_usage(path)
    assert store.delete(big) is True
    assert disk_usage(path) <= before - size * 0.8
    assert [r["id"] for r in store.list()] == [keep]
    assert_faithful(Replay(store, keep), small)
    with pytest.raises(KeyError):
        Replay(store, big)


def test_lista_de_gravacoes(store):
    first = record(store, receive(truth("reto", 30)).snapshots)
    second = record(
        store,
        [(T0 + 1000 + t, [Aircraft("aaaaaa"), Aircraft("bbbbbb")]) for t in range(21)],
        simulated=True,
    )
    newest, oldest = store.list()
    assert (newest["id"], oldest["id"]) == (second, first)
    assert (newest["aircraft"], oldest["aircraft"]) == (2, 1)
    assert (newest["simulated"], oldest["simulated"]) == (True, False)
    assert newest["started_at"] == pytest.approx(T0 + 1000, abs=1)
    assert newest["ended_at"] == pytest.approx(T0 + 1020, abs=1)
    assert newest["bytes"] > 0 and isinstance(newest["bytes"], int)


def test_dados_persistem(path):
    received = receive(truth("reto", 60))
    store = RecordingStore(path)
    recording_id = record(store, received.snapshots)
    items = store.list()
    store.close()
    store = RecordingStore(path)
    assert store.list() == items
    assert_faithful(Replay(store, recording_id), received)
    store.close()


def test_ciclo_do_gravador(store):
    plane = Aircraft("e4f001")
    recorder = Recorder(store)
    assert recorder.active is None
    recorder.add(T0, [plane])  # sem gravação ativa: nada acontece
    recorder.stop(T0)
    assert store.list() == []

    recording_id = recorder.start(T0)
    assert recorder.active["id"] == recording_id
    assert recorder.active["started_at"] == pytest.approx(T0, abs=0.01)
    assert isinstance(recorder.active["bytes"], int)
    with pytest.raises(RuntimeError):
        recorder.start(T0 + 1)
    recorder.add(T0 + 1, [plane])
    [item] = store.list()
    assert (item["id"], item["ended_at"]) == (recording_id, None)
    with pytest.raises(ValueError):
        store.delete(recording_id)

    recorder.stop(T0 + 2)
    recorder.stop(T0 + 3)
    assert recorder.active is None
    [item] = store.list()
    assert item["ended_at"] is not None
    assert store.delete(recording_id) is True
    assert store.delete(recording_id) is False
    assert store.list() == []


@pytest.mark.parametrize("adds", [0, 5])
def test_gravacao_vazia_e_descartada(store, adds):
    recorder = Recorder(store)
    recording_id = recorder.start(T0)
    for t in range(adds):
        recorder.add(T0 + t, [])
    recorder.stop(T0 + 5)
    assert store.list() == []
    with pytest.raises(KeyError):
        Replay(store, recording_id)
    assert isinstance(recorder.start(T0 + 6), int)


@pytest.mark.parametrize("chunk", [600, 45])
def test_queda_do_programa(store, path, tmp_path, chunk):
    received = receive(truth("curva", 200))
    recording_id = record(
        store, received.snapshots, stop=False, chunk_seconds=chunk, flush_seconds=10
    )
    # A cópia dos arquivos equivale ao disco após uma queda: ninguém chamou stop nem close.
    shutil.copytree(path.parent, tmp_path / "queda")
    recovered = RecordingStore(tmp_path / "queda" / path.name)
    try:
        [item] = recovered.list()
        assert item["id"] == recording_id
        assert item["ended_at"] is not None
        assert (item["aircraft"], item["bytes"] > 0) == (1, True)
        replay = Replay(recovered, recording_id)
        assert replay.end >= T0 + 185
        assert_faithful(replay, received, until=T0 + 185)
        recorder = Recorder(recovered)  # nada ficou ativo
        assert recorder.active is None
        recorder.start(T0 + 500)
        recorder.stop(T0 + 501)
        assert recovered.delete(recording_id) is True
    finally:
        recovered.close()


def test_gravador_em_outra_thread(store):
    received = receive(truth("reto", 120))
    recorder = Recorder(store, chunk_seconds=30, flush_seconds=5)
    recording_id = recorder.start(T0)
    with ThreadPoolExecutor(1) as pool:

        def work():
            for now, plane in received.snapshots:
                recorder.add(now, [plane])

        future = pool.submit(work)
        while not future.done():
            assert [r["id"] for r in store.list()] == [recording_id]
        future.result()
        pool.submit(recorder.stop, T0 + 120).result()
    assert_faithful(Replay(store, recording_id), received)
