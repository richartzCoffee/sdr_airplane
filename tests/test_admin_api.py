"""Opções, prazo, espaço, relógio, proteção e linha do tempo pela API."""

import asyncio
import json
import time

import pytest

from airspace import Flight, Sky
from flights import distance
from helpers import DAY, sse_events, wait_event, wait_until
from sdr_airplane.config import Config
from sdr_airplane.server import create_app

NOW = float(int(time.time()))
OLD, RECENT = NOW - 10 * DAY, NOW - DAY
HEX, OTHER = "e4f001", "e4f002"
SETTINGS = "/api/settings"
DEFAULTS = {"record_always": False, "retention_days": None, "min_free_gb": 1.0,
            "antenna_lat": None, "antenna_lon": None}  # fmt: skip


@pytest.fixture
def config(tmp_path):
    return Config(
        readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip


@pytest.fixture
def recorded(config):
    """Duas gravações: há 10 dias (HEX e OTHER) e ontem (HEX)."""
    sky = Sky(config.data_dir / "recordings.sqlite")
    ids = [
        sky.record(OLD, 600, [Flight(HEX), Flight(OTHER, first=200, lat=-22)], simulated=True),
        sky.record(RECENT, 600, [Flight(HEX)], simulated=True),
    ]
    passages = {(p["hex"], p["recording"]): p["id"] for p in sky.passages()}
    sky.close()
    return ids, passages


@pytest.fixture
async def radar(browse, config):
    return await browse(create_app(config, simulate=True))


async def patch(radar, body, expect=200):
    return await radar.json(SETTINGS, method="PATCH", json=body, expect=expect)


# --- opções -----------------------------------------------------------------


async def test_ler_e_mudar_opcoes(radar):
    assert await radar.json(SETTINGS) == DEFAULTS
    changed = await patch(radar, {"min_free_gb": 5, "antenna_lat": -10.5, "antenna_lon": -40.5})
    want = DEFAULTS | {"min_free_gb": 5, "antenna_lat": -10.5, "antenna_lon": -40.5}
    assert changed == want == await radar.json(SETTINGS)


@pytest.mark.parametrize(
    "body",
    [[], None, {"desconhecida": 1}, {"retention_days": 0, "confirm": True},
     {"retention_days": "5", "confirm": True}, {"retention_days": 1.5, "confirm": True},
     {"record_always": "sim"}, {"min_free_gb": 0}, {"antenna_lat": 10},
     {"record_always": True, "min_free_gb": -1}],
    ids=str,
)  # fmt: skip
async def test_opcao_invalida(radar, body):
    data = await patch(radar, body, 400)
    assert data["error"]
    assert await radar.json(SETTINGS) == DEFAULTS


async def test_primeiro_prazo_exige_confirmacao(recorded, radar, config):
    data = await patch(radar, {"retention_days": 5, "min_free_gb": 3}, 409)
    assert data["error"]
    assert data["preview"].keys() == {"passages", "days", "bytes", "before"}
    assert data["preview"]["passages"] == 2
    assert await radar.json(SETTINGS) == DEFAULTS  # nem as outras opções mudam
    # Só `true` confirma.
    for value in (False, "true", 1, None):
        body = {"retention_days": 5, "confirm": value}
        assert await radar.status("PATCH", SETTINGS, json=body) in (400, 409), value
    assert len((await radar.json("/api/passages"))["passages"]) == 3

    data = await patch(radar, {"retention_days": 5, "confirm": True})
    assert data == DEFAULTS | {"retention_days": 5}
    assert "confirm" not in json.loads((config.data_dir / "settings.json").read_text())


async def test_so_diminuir_o_prazo_exige_confirmacao(radar):
    await patch(radar, {"retention_days": 30, "confirm": True})
    await patch(radar, {"retention_days": 30})
    await patch(radar, {"retention_days": 60})
    await patch(radar, {"retention_days": 59}, 409)
    await patch(radar, {"min_free_gb": 2})
    await patch(radar, {"retention_days": None})
    await patch(radar, {"retention_days": 60}, 409)
    assert (await radar.json(SETTINGS))["retention_days"] is None


# A gravação vencida dura dez minutos: a segunda atravessa a meia-noite local.
@pytest.mark.parametrize(("start", "days"), [("12:00", 1), ("23:55", 2)])
async def test_previa(recorded, radar, local_time, start, days):
    local_time(OLD, start)
    data = await radar.json("/api/retention/preview?days=5")
    assert (data["passages"], data["days"]) == (2, days)
    assert data["bytes"] > 0
    assert data["before"] == pytest.approx(time.time() - 5 * DAY, abs=300)
    assert (await radar.json("/api/retention/preview?days=30"))["passages"] == 0
    for query in ("", "?days=", "?days=0", "?days=-1", "?days=abc", "?days=1.5", "?days=nan"):
        assert await radar.status("GET", f"/api/retention/preview{query}") == 400, query


async def test_espaco(recorded, radar):
    data = await radar.json("/api/storage")
    assert data.keys() == {"bytes", "free", "start", "end", "passages", "protected", "clock_ok",
                           "problem", "last_cleanup", "now"}  # fmt: skip
    assert data["now"] == pytest.approx(time.time(), abs=5)  # o admin confere a hora do radar
    assert data["bytes"] > 0 and data["free"] > 0
    assert data["start"] == pytest.approx(OLD, abs=1)
    assert data["end"] == pytest.approx(RECENT + 600, abs=1)
    assert (data["passages"], data["protected"]) == (3, 0)
    assert (data["clock_ok"], data["problem"]) == (True, None)


async def test_gravacao_continua_nao_para_pela_pagina(radar):
    await patch(radar, {"record_always": True})

    async def recording():
        return (await radar.json("/api/status"))["recording"]

    active = await wait_until(recording, interval=0.2)
    data = await radar.json("/api/recordings/stop", method="POST", expect=409)
    assert data["error"]
    assert (await recording())["id"] == active["id"]
    await patch(radar, {"record_always": False})
    await asyncio.sleep(1.2)
    assert await radar.status("POST", "/api/recordings/stop") == 200
    assert await recording() is None


# --- proteção ---------------------------------------------------------------


async def test_excluir_gravacao_com_passagem_protegida(recorded, radar):
    (old, recent), ids = recorded
    url = f"/api/passages/{ids[HEX, old]}/protection"
    await radar.json(url, method="PUT", json={"scope": "track"}, expect=204)
    data = await radar.json(f"/api/recordings/{old}", method="DELETE", expect=409)
    assert data["error"] and data["protected"] == 1
    assert [r["id"] for r in (await radar.json("/api/recordings"))["recordings"]] == [recent, old]
    assert await radar.json(f"/api/timeline/aircraft/{HEX}?at={OLD + 300}")
    assert (await radar.json("/api/storage"))["protected"] == 1

    await radar.json(f"/api/recordings/{recent}", method="DELETE", expect=204)
    await radar.json(url, method="DELETE", expect=204)
    await radar.json(f"/api/recordings/{old}", method="DELETE", expect=204)
    assert await radar.json("/api/timeline") == {"start": None, "end": None}


# --- linha do tempo ---------------------------------------------------------


async def test_linha_do_tempo_vazia(radar):
    assert await radar.json("/api/timeline") == {"start": None, "end": None}
    assert await radar.status("GET", f"/api/timeline/aircraft/{HEX}?at={OLD}") == 404


async def test_intervalo(recorded, radar):
    data = await radar.json("/api/timeline")
    assert data == {"start": pytest.approx(OLD, abs=1), "end": pytest.approx(RECENT + 600, abs=1)}


async def test_eventos_da_linha_do_tempo(recorded, radar):
    url = f"/api/timeline/events?at={OLD + 300}&speed=0"
    async with radar.request("GET", url) as response:
        assert response.status == 200
        assert response.content_type == "text/event-stream"
        events = sse_events(response)
        state = await wait_event(events, "replay")
        assert state["id"] is None
        assert state["at"] == pytest.approx(OLD + 300, abs=0.01)
        assert (state["speed"], state["ended"]) == (0, False)
        assert state["start"] == pytest.approx(OLD, abs=1)
        assert state["end"] == pytest.approx(RECENT + 600, abs=1)
        data = await wait_event(events, "aircraft")
    assert data["now"] == pytest.approx(OLD + 300, abs=0.01)
    assert [a["hex"] for a in data["aircraft"]] == sorted([HEX, OTHER])
    plane = next(a for a in data["aircraft"] if a["hex"] == HEX)
    want = Flight(HEX).at(300)
    assert distance(plane["lat"], plane["lon"], want.lat, want.lon) <= 60


async def test_linha_do_tempo_anda_e_termina(recorded, radar):
    async with asyncio.timeout(20):
        url = f"/api/timeline/events?at={RECENT + 500}&speed=120"
        async with radar.request("GET", url) as response:
            states = [data async for name, data in sse_events(response) if name == "replay"]
    assert [s["ended"] for s in states] == [False] * (len(states) - 1) + [True]
    assert states[-1]["at"] == pytest.approx(RECENT + 600, abs=1)


@pytest.mark.parametrize("query", ["speed=-1", "speed=121", "speed=nan", "at=abc", "at=inf"])
async def test_linha_do_tempo_com_parametro_invalido(recorded, radar, query):
    assert await radar.status("GET", f"/api/timeline/events?{query}") == 400


async def test_ficha_na_linha_do_tempo(recorded, radar):
    data = await radar.json(f"/api/timeline/aircraft/{HEX}?at={RECENT + 300}")
    assert {"aircraft", "info", "route", "trail"} <= data.keys()
    assert data["aircraft"]["hex"] == HEX
    assert data["trail"] and all(RECENT - 1 <= p["ts"] <= RECENT + 300.1 for p in data["trail"])
    late = f"/api/timeline/aircraft/{OTHER}?at="
    assert await radar.status("GET", f"{late}{OLD + 100}") == 404
    assert await radar.status("GET", f"{late}{OLD + 300}") == 200
    assert await radar.status("GET", f"/api/timeline/aircraft/{HEX}?at=abc") == 400


async def test_sessao_encerrada_derruba_a_reproducao(recorded, radar):
    (old, _), _ = recorded
    bia = await radar.person("bia", "pesquisa")
    url = f"/api/users/{await radar.user_id('bia')}"
    async with (
        bia.request("GET", f"/api/timeline/events?at={OLD}") as first,
        bia.request("GET", f"/api/replay/{old}/events?at={OLD}&speed=0") as second,
    ):
        streams = [sse_events(first), sse_events(second)]
        for events in streams:
            await wait_event(events, "aircraft")
        assert await radar.status("PATCH", url, json={"level": "visualizacao"}) == 204
        async with asyncio.timeout(7):
            for events in streams:
                async for _ in events:
                    pass
