"""API de gravação e reprodução, com o simulador no lugar do receptor."""

import asyncio
from dataclasses import replace

import pytest

from flights import T0, distance, truth
from helpers import RADAR, FakeBases, sse_events, wait_bases, wait_event
from sdr_airplane.config import Config
from sdr_airplane.enrich.service import EnrichmentService
from sdr_airplane.models import Aircraft
from sdr_airplane.recording import Recorder, RecordingStore, Replay
from sdr_airplane.server import create_app

STATUS_KEYS = {"receiver", "last_message_at", "simulated", "enrich", "tiles", "recording"}
LENGTH = 120
LATE = 60  # a segunda aeronave aparece neste segundo
FLIGHT = truth("reto", LENGTH)


@pytest.fixture
def config(tmp_path):
    return Config(
        readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip


@pytest.fixture
def recorded(config) -> int:
    """Gravação sintética de 2 min, feita antes de o servidor iniciar."""
    config.data_dir.mkdir()
    store = RecordingStore(config.data_dir / "recordings.sqlite")
    recorder = Recorder(store)
    recording_id = recorder.start(T0)
    for t, plane in enumerate(FLIGHT):
        planes = [replace(plane, seen_pos_s=0.0)]
        if t >= LATE:
            planes.append(Aircraft("e4f002", flight="TARDE"))
        recorder.add(T0 + t, planes)
    recorder.stop(T0 + LENGTH)
    store.close()
    return recording_id


@pytest.fixture
async def client(radar_client, config):
    return await radar_client(create_app(config, simulate=True))


async def get_json(client, path):
    response = await client.get(path)
    assert response.status == 200
    return await response.json()


async def recordings(client):
    return (await get_json(client, "/api/recordings"))["recordings"]


async def live_frames(client, count):
    async with client.get("/api/events") as response:
        events = sse_events(response)
        for _ in range(count):
            await wait_event(events, "aircraft", lambda d: d["aircraft"])


# --- gravação ---------------------------------------------------------------


async def test_ciclo_completo_com_recepcao_ao_vivo(client):
    assert (await get_json(client, "/api/status"))["recording"] is None
    assert await recordings(client) == []

    response = await client.post("/api/recordings", headers=RADAR)
    assert response.status == 201
    recording_id = (await response.json())["id"]
    assert (await client.post("/api/recordings", headers=RADAR)).status == 409

    active = (await get_json(client, "/api/status"))["recording"]
    assert {"id", "started_at", "bytes"} <= active.keys()
    assert active["id"] == recording_id
    [item] = await recordings(client)
    assert (item["id"], item["ended_at"], item["simulated"]) == (recording_id, None, True)
    url = f"/api/recordings/{recording_id}"
    assert (await client.delete(url, headers=RADAR)).status == 409

    await live_frames(client, 4)  # os dados ao vivo continuam durante a gravação

    for stopped in (True, False):
        response = await client.post("/api/recordings/stop", headers=RADAR)
        assert response.status == 200
        assert await response.json() == {"stopped": stopped}
    assert (await get_json(client, "/api/status"))["recording"] is None
    [item] = await recordings(client)
    assert item["ended_at"] >= item["started_at"]
    assert item["aircraft"] >= 1

    # A gravação recém-feita pode ser reproduzida.
    async with client.get(f"/api/replay/{recording_id}/events?speed=10") as response:
        await wait_event(sse_events(response), "aircraft", lambda d: d["aircraft"])

    assert (await client.delete(url, headers=RADAR)).status == 204
    assert (await client.delete(url, headers=RADAR)).status == 404
    assert await recordings(client) == []


@pytest.mark.parametrize("headers", [{}, {"X-Radar": "0"}], ids=["ausente", "errado"])
async def test_exige_o_cabecalho(recorded, client, headers):
    assert (await client.post("/api/recordings", headers=headers)).status == 403
    assert (await get_json(client, "/api/status"))["recording"] is None
    assert (await client.delete(f"/api/recordings/{recorded}", headers=headers)).status == 403
    assert [r["id"] for r in await recordings(client)] == [recorded]

    assert (await client.post("/api/recordings", headers=RADAR)).status == 201
    assert (await client.post("/api/recordings/stop", headers=headers)).status == 403
    assert (await get_json(client, "/api/status"))["recording"] is not None


async def test_excluir_inexistente(client):
    assert (await client.delete("/api/recordings/999", headers=RADAR)).status == 404


@pytest.mark.parametrize("auto", [True, False])
async def test_encerrar_o_programa_finaliza_a_gravacao(radar_client, config, auto):
    config.record_auto = auto
    client = await radar_client(create_app(config, simulate=True))
    active = (await get_json(client, "/api/status"))["recording"]
    assert (active is not None) is auto
    if not auto:
        assert (await client.post("/api/recordings", headers=RADAR)).status == 201
    await live_frames(client, 4)
    await client.close()

    # Poucos segundos não chegam ao primeiro flush: só a finalização salva os dados.
    store = RecordingStore(config.data_dir / "recordings.sqlite")
    try:
        [item] = store.list()
        assert item["ended_at"] is not None
        assert item["aircraft"] >= 1
        replay = Replay(store, item["id"])
        assert replay.end - replay.start >= 1
        assert replay.frame(replay.end)
    finally:
        store.close()


# --- reprodução -------------------------------------------------------------


async def test_eventos_da_reproducao(recorded, client):
    seen, ats = set(), []
    async with asyncio.timeout(20), client.get(f"/api/replay/{recorded}/events") as response:
        assert response.status == 200
        assert response.content_type == "text/event-stream"
        async for name, data in sse_events(response):
            seen.add(name)
            if name == "status":
                assert STATUS_KEYS <= data.keys()
            elif name == "aircraft":
                assert T0 - 1 <= data["now"] <= T0 + 20  # instante gravado, não o atual
            elif name == "replay":
                assert data["id"] == recorded
                assert (data["speed"], data["ended"]) == (1, False)
                assert data["start"] == pytest.approx(T0, abs=1)
                assert data["end"] == pytest.approx(T0 + LENGTH, abs=1)
                ats.append(data["at"])
            if len(ats) >= 3 and seen >= {"status", "aircraft", "replay"}:
                break
    assert ats[0] == pytest.approx(T0, abs=1)
    assert ats[0] < ats[1] < ats[2] <= T0 + 20


async def test_busca_e_pausa(recorded, client):
    url = f"/api/replay/{recorded}/events?at={T0 + 90}&speed=0"
    async with client.get(url) as response:
        events = sse_events(response)
        for _ in range(3):
            data = await wait_event(events, "aircraft")
            assert data["now"] == pytest.approx(T0 + 90, abs=0.01)
            assert [a["hex"] for a in data["aircraft"]] == ["e4f001", "e4f002"]
            plane, want = data["aircraft"][0], FLIGHT[90]
            assert distance(plane["lat"], plane["lon"], want.lat, want.lon) <= 60
            assert plane["flight"] == "AZU7305"
            assert plane["rssi"] is None
            state = await wait_event(events, "replay")
            assert state["at"] == pytest.approx(T0 + 90, abs=0.01)
            assert (state["speed"], state["ended"]) == (0, False)


async def test_velocidade_alta_ate_o_fim(recorded, client):
    states, frames = [], []
    url = f"/api/replay/{recorded}/events?speed=120"
    async with asyncio.timeout(20), client.get(url) as response:
        async for name, data in sse_events(response):  # termina quando o servidor encerra
            if name == "replay":
                states.append(data)
            elif name == "aircraft":
                frames.append(data["now"])
    assert [s["ended"] for s in states] == [False] * (len(states) - 1) + [True]
    assert states[-1]["at"] == pytest.approx(T0 + LENGTH, abs=1)
    assert states[-1]["speed"] == 120
    for values in ([s["at"] for s in states], frames):
        assert values == sorted(values)
        assert values[-1] <= states[-1]["end"] + 0.01


@pytest.mark.parametrize(("at", "expected"), [(T0 - 5000, T0), (T0 + 5000, T0 + LENGTH)])
async def test_instante_limitado_ao_intervalo(recorded, client, at, expected):
    async with client.get(f"/api/replay/{recorded}/events?at={at}") as response:
        state = await wait_event(sse_events(response), "replay")
    assert state["at"] == pytest.approx(expected, abs=1.5)


@pytest.mark.parametrize(
    "query", ["speed=-1", "speed=121", "speed=abc", "speed=nan", "at=abc", "at=nan"]
)
async def test_parametro_invalido(recorded, client, query):
    assert (await client.get(f"/api/replay/{recorded}/events?{query}")).status == 400


async def test_reproducao_inexistente(client):
    assert (await client.get("/api/replay/999/events")).status == 404
    assert (await client.get(f"/api/replay/999/aircraft/e4f001?at={T0}")).status == 404


async def test_ficha_na_reproducao(recorded, client):
    url = f"/api/replay/{recorded}/aircraft"
    data = await get_json(client, f"{url}/e4f001?at={T0 + 50}")
    assert {"aircraft", "info", "route", "trail"} <= data.keys()
    plane = data["aircraft"]
    assert (plane["hex"], plane["flight"]) == ("e4f001", "AZU7305")
    assert distance(plane["lat"], plane["lon"], FLIGHT[50].lat, FLIGHT[50].lon) <= 60
    assert (data["info"], data["route"]) == (None, None)
    assert data["trail"]
    assert {"ts", "lat", "lon", "alt_ft"} <= data["trail"][0].keys()
    assert all(T0 - 1 <= p["ts"] <= T0 + 50.01 for p in data["trail"])

    # A segunda aeronave só existe a partir de LATE.
    late = f"{url}/e4f002?at="
    assert (await client.get(f"{late}{T0 + LATE - 10}")).status == 404
    assert (await client.get(f"{late}{T0 + LATE + 10}")).status == 200
    assert (await client.get(f"{url}/000000?at={T0 + 50}")).status == 404


async def test_reproducao_gravacao_e_ao_vivo_juntas(recorded, client):
    assert (await client.post("/api/recordings", headers=RADAR)).status == 201
    async with (
        client.get("/api/events") as live,
        client.get(f"/api/replay/{recorded}/events") as replay,
    ):
        live_events, replay_events = sse_events(live), sse_events(replay)
        for _ in range(3):
            now = await wait_event(live_events, "aircraft", lambda d: d["aircraft"])
            old = await wait_event(replay_events, "aircraft", lambda d: d["aircraft"])
            assert "e4f001" not in {a["hex"] for a in now["aircraft"]}
            assert {a["hex"] for a in old["aircraft"]} == {"e4f001"}
    assert (await (await client.post("/api/recordings/stop", headers=RADAR)).json())["stopped"]
    new, old = await recordings(client)
    assert old["id"] == recorded
    assert new["aircraft"] >= 1


async def test_matricula_vem_das_bases_na_reproducao(
    radar_client, aiohttp_server, session, config, recorded
):
    bases = await aiohttp_server(FakeBases().app())
    service = EnrichmentService(
        config, session, tar1090_url=str(bases.make_url("/aircraft.csv.gz")),
        rab_url=str(bases.make_url("/rab.csv")), adsbdb_url=str(bases.make_url("/api")),
    )  # fmt: skip
    await service.start()
    await wait_bases(service, "e4f001")
    await service.stop()

    client = await radar_client(create_app(config, simulate=True))
    async with client.get(f"/api/replay/{recorded}/events?speed=0") as response:
        data = await wait_event(sse_events(response), "aircraft", lambda d: d["aircraft"])
    [plane] = data["aircraft"]
    assert (plane["registration"], plane["type"]) == ("PS-ZZA", "E295")
    details = await get_json(client, f"/api/replay/{recorded}/aircraft/e4f001?at={T0 + 5}")
    assert details["info"]["manufacturer"] == "EMBRAER S.A."
    assert details["aircraft"]["registration"] == "PS-ZZA"
