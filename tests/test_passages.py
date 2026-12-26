"""Índice de passagens: quando uma passagem começa, continua e termina."""

import itertools
import time

import pytest

from airspace import passages
from flights import T0
from sdr_airplane.models import Aircraft
from sdr_airplane.recording import RecordingStore

HEX = "e4f001"
MINUTE = 60


@pytest.fixture
def path(tmp_path):
    return tmp_path / "recordings.sqlite"


@pytest.fixture
def store(path):
    result = RecordingStore(path)
    yield result
    result.close()


@pytest.fixture
def index(store):
    return passages.PassageIndex(store)


def plane(hex=HEX, **fields) -> Aircraft:
    base = {"lat": -23.5, "lon": -46.6, "alt_ft": 5000, "seen_pos_s": 0.0}
    return Aircraft(hex, **base | fields)


def rows(store, index) -> list[dict]:
    index.flush()
    with store.connection() as conn:
        cursor = conn.execute("SELECT * FROM passages ORDER BY start, id")
        names = [c[0] for c in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def feed(index, start, seconds, make=plane, step=10, recording=1, **options):
    for t in range(0, seconds + 1, step):
        index.add(start + t, [make()], recording, **options)


def test_passagem_completa(store, index):
    states = [
        plane(flight="AZU7305", registration="PS-ZZA", type="E295", kind="helicopter",
              agency="police", lat=-23.0 - i / 100, lon=-46.0 + i / 50, alt_ft=1000 * i)
        for i in (3, 1, 5, 2)
    ]  # fmt: skip
    for i, state in enumerate(states):
        index.add(T0 + 10 * i, [state], 7)
    [found] = rows(store, index)
    assert (found["hex"], found["flight"], found["registration"]) == (HEX, "AZU7305", "PS-ZZA")
    assert (found["type"], found["kind"], found["agency"]) == ("E295", "helicopter", "police")
    assert (found["start"], found["end"]) == pytest.approx((T0, T0 + 30), abs=1)
    assert (found["min_alt"], found["max_alt"]) == (1000, 5000)
    limits = [found[k] for k in ("min_lat", "max_lat", "min_lon", "max_lon")]
    assert limits == pytest.approx([-23.05, -23.01, -45.98, -45.90], abs=1e-6)
    assert (found["recording"], found["simulated"]) == (7, 0)
    assert [found[k] for k in ("protection", "protected_by", "protected_at")] == [None] * 3
    got = index.get(found["id"])
    assert {k: got[k] for k in found} == found | {"simulated": got["simulated"]}
    assert index.get(999) is None


def test_simulada(store, index):
    feed(index, T0, 20, simulated=True)
    assert rows(store, index)[0]["simulated"] == 1


@pytest.mark.parametrize(("silence", "count"), [(1, 1), (29, 1), (32, 2), (600, 2)])
def test_trinta_minutos_sem_sinal(store, index, silence, count):
    feed(index, T0, 60)
    # Enquanto isso, outras aeronaves continuam a ser recebidas.
    again = T0 + 60 + silence * MINUTE
    feed(index, T0 + 60, silence * MINUTE - 10, lambda: plane("aaaaaa"), step=30)
    feed(index, again, 60)
    found = [p for p in rows(store, index) if p["hex"] == HEX]
    assert len(found) == count
    assert found[0]["start"] == pytest.approx(T0, abs=1)
    assert found[-1]["end"] == pytest.approx(again + 60, abs=1)
    if count == 2:
        assert found[0]["end"] == pytest.approx(T0 + 60, abs=1)
        assert found[1]["start"] == pytest.approx(again, abs=1)


def test_ultimo_sinal_e_o_da_aeronave(store, index):
    """O estado ao vivo repete o último dado por 60 s, com `seen_s` crescente."""
    index.add(T0, [plane()], 1)
    for age in range(10, 61, 10):
        index.add(T0 + age, [plane(seen_s=float(age), seen_pos_s=float(age), stale=age > 15)], 1)
    [found] = rows(store, index)
    assert found["end"] == pytest.approx(T0, abs=61)
    assert found["end"] >= found["start"]


@pytest.mark.parametrize("reopen", [False, True], ids=["aberto", "reiniciado"])
def test_mudanca_de_indicativo(store, index, reopen):
    calls = [None, "AZU1111", None, "AZU1111", "AZU2222", None, "AZU2222"]
    for i, flight in enumerate(calls):
        if reopen:
            index.flush()
            index = passages.PassageIndex(store)
        index.add(T0 + 10 * i, [plane(flight=flight)], 1)
    found = rows(store, index)
    assert [p["flight"] for p in found] == ["AZU1111", "AZU2222"]
    assert found[0]["start"] == pytest.approx(T0, abs=1)  # o indicativo chegou depois
    assert found[1]["start"] == pytest.approx(T0 + 40, abs=1)


def test_dados_que_chegam_depois_completam(store, index):
    index.add(T0, [Aircraft(HEX)], 1)
    index.add(T0 + 10, [Aircraft(HEX, registration="PS-ZZA", type="E295")], 1)
    index.add(T0 + 20, [plane(alt_ft=900, kind="helicopter", agency="fire")], 1)
    index.add(T0 + 30, [Aircraft(HEX)], 1)  # perder o dado não o apaga
    [found] = rows(store, index)
    assert (found["registration"], found["type"]) == ("PS-ZZA", "E295")
    assert (found["kind"], found["agency"]) == ("helicopter", "fire")
    assert (found["min_alt"], found["max_alt"], found["min_lat"]) == (900, 900, -23.5)


def test_sem_posicao_nem_altitude(store, index):
    feed(index, T0, 30, lambda: Aircraft("~2a1b3c"))
    [found] = rows(store, index)
    assert found["hex"] == "~2a1b3c"
    names = ("flight", "min_alt", "max_alt", "min_lat", "max_lat", "min_lon", "max_lon")
    assert [found[k] for k in names] == [None] * 7


def test_reiniciar_antes_de_30_min_continua_a_passagem(store, path):
    first = passages.PassageIndex(store)
    feed(first, T0, 60)
    first.flush()
    store.close()
    again = RecordingStore(path)
    second = passages.PassageIndex(again)
    feed(second, T0 + 25 * MINUTE, 60, recording=2)
    [found] = rows(again, second)
    assert found["start"] == pytest.approx(T0, abs=1)
    assert found["end"] == pytest.approx(T0 + 26 * MINUTE, abs=1)
    third = passages.PassageIndex(again)
    feed(third, T0 + 60 * MINUTE, 60, recording=3)
    assert len(rows(again, third)) == 2
    again.close()


def test_grava_sozinho_a_cada_30_s(store, index):
    """Em uma queda, perde-se no máximo cerca de 30 s do índice."""
    feed(index, T0, 100, step=1)
    with store.connection() as conn:
        [(end,)] = conn.execute('SELECT "end" FROM passages').fetchall()
    assert T0 + 65 <= end <= T0 + 100


def test_aeronave_parada_nao_regrava_o_disco_a_cada_segundo(store, index):
    index.add(T0, [plane()], 1)
    index.flush()
    with store.connection() as conn:
        before = conn.total_changes
    for t in range(1, 25):
        index.add(T0 + t, [plane()], 1)
    with store.connection() as conn:
        assert conn.total_changes - before <= 2


def test_muitas_aeronaves(store, index):
    hexes = [f"e4{i:04x}" for i in range(300)]
    began = time.perf_counter()
    for t in range(60):
        index.add(T0 + t, [plane(h) for h in hexes], 1)
    assert time.perf_counter() - began < 6  # roda a cada segundo, também no Raspberry Pi
    assert [p["hex"] for p in rows(store, index)] == hexes


def test_proteger(store, index):
    feed(index, T0, 60)
    [found] = rows(store, index)
    for scope, user in (("track", "ana"), ("airspace", "bia")):
        assert index.protect(found["id"], scope, user) is True
        got = index.get(found["id"])
        assert (got["protection"], got["protected_by"]) == (scope, user)
        assert got["protected_at"] == pytest.approx(time.time(), abs=60)
    # A passagem ainda aberta continua a crescer sem perder a marca.
    feed(index, T0 + 70, 60)
    [found] = rows(store, index)
    assert found["protection"] == "airspace"
    assert found["end"] == pytest.approx(T0 + 130, abs=1)
    assert index.protect(found["id"], None, "bia") is True
    [found] = rows(store, index)
    assert [found[k] for k in ("protection", "protected_by", "protected_at")] == [None] * 3
    assert index.protect(999, "track", "ana") is False


def test_proteger_sobrevive_ao_reabrir(store, index):
    feed(index, T0, 60)
    [found] = rows(store, index)
    index.protect(found["id"], "track", "ana")
    again = passages.PassageIndex(store)
    feed(again, T0 + 100, 60)
    [found] = rows(store, again)
    assert (found["protection"], found["protected_by"]) == ("track", "ana")


def test_varias_aeronaves_intercaladas(store, index):
    for t, name in itertools.product(range(0, 100, 10), ("aaaaaa", "bbbbbb", "cccccc")):
        index.add(T0 + t, [plane(name)], 1)
    assert [p["hex"] for p in rows(store, index)] == ["aaaaaa", "bbbbbb", "cccccc"]
