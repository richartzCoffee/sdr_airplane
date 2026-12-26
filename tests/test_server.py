import asyncio
import dataclasses
import json
import re
import time

import pytest
from yarl import URL

from helpers import FakeTiles, sse_events, wait_event
from sdr_airplane.config import Config
from sdr_airplane.models import Aircraft, ReceiverStatus
from sdr_airplane.server import create_app
from sdr_airplane.simulator import Simulator

STATUS_KEYS = {"receiver", "last_message_at", "simulated", "enrich", "tiles"}


@pytest.fixture
async def upstream(aiohttp_server):
    fake = FakeTiles()
    server = await aiohttp_server(fake.app())
    fake.url = f"http://127.0.0.1:{server.port}/{{z}}/{{x}}/{{y}}.png"
    return fake


@pytest.fixture
def config(tmp_path, upstream):
    """Tudo em tmp_path. O readsb configurado só registra que foi chamado."""
    web_dir = tmp_path / "web"
    (web_dir / "vendor").mkdir(parents=True)
    (web_dir / "index.html").write_text("<!doctype html><title>pagina de teste</title>")
    (web_dir / "app.js").write_text("// codigo de teste")
    (web_dir / "vendor" / "lib.css").write_text("/* estilo de teste */")
    (tmp_path / "segredo.txt").write_text("conteudo secreto")
    readsb = tmp_path / "readsb"
    readsb.write_text(f"#!/bin/sh\ntouch '{tmp_path}/readsb-chamado'\n")
    readsb.chmod(0o755)
    return Config(
        readsb_path=str(readsb), runtime_dir=tmp_path / "run", data_dir=tmp_path / "data",
        web_dir=web_dir, tile_upstream=upstream.url, tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip


@pytest.fixture
async def client(radar_client, config, tmp_path):
    yield await radar_client(create_app(config, simulate=True))
    assert not (tmp_path / "readsb-chamado").exists(), "a simulação não usa o receptor"


async def first_aircraft(client):
    async with client.get("/api/events") as response:
        data = await wait_event(sse_events(response), "aircraft", lambda d: d["aircraft"])
    return data["aircraft"]


async def test_pagina_inicial(client):
    response = await client.get("/")
    assert response.status == 200
    assert response.content_type == "text/html"
    assert "pagina de teste" in await response.text()


async def test_arquivos_estaticos(client):
    for path, text in [("app.js", "codigo de teste"), ("vendor/lib.css", "estilo de teste")]:
        response = await client.get(f"/static/{path}")
        assert response.status == 200
        assert text in await response.text()
    assert (await client.get("/static/nao-existe.js")).status == 404


@pytest.mark.parametrize("path", ["/static/%2e%2e/segredo.txt", "/static/..%2fsegredo.txt"])
async def test_estatico_nao_sai_da_pasta(client, path):
    url = URL(f"http://127.0.0.1:{client.port}{path}", encoded=True)
    async with client.session.get(url) as response:
        assert "secreto" not in await response.text()


async def test_status(client):
    response = await client.get("/api/status")
    assert response.status == 200
    data = await response.json()
    assert STATUS_KEYS <= data.keys()
    assert data["simulated"] is True
    assert {"status", "detail", "device"} <= data["receiver"].keys()
    assert data["receiver"]["status"] in set(ReceiverStatus)
    assert {"ready", "updated_at", "error"} <= data["enrich"].keys()
    assert data["tiles"] == {"enabled": False, "bytes": 0, "tiles": 0}


async def test_eventos(client):
    async with asyncio.timeout(20), client.get("/api/events") as response:
        assert response.status == 200
        assert response.content_type == "text/event-stream"
        names, moments = set(), []
        async for name, data in sse_events(response):
            names.add(name)
            if name == "aircraft":
                moments.append(data["now"])
                assert isinstance(data["aircraft"], list)
            elif name == "status":
                assert STATUS_KEYS <= data.keys()
            if len(moments) >= 3 and names >= {"aircraft", "status"}:
                break
    assert names >= {"aircraft", "status"}
    assert moments[0] < moments[1] < moments[2]


async def test_aeronaves_simuladas_nos_eventos(client):
    aircraft = await first_aircraft(client)
    fields = {f.name for f in dataclasses.fields(Aircraft)}
    for item in aircraft:
        assert fields <= item.keys()
        assert re.fullmatch(r"~?[0-9a-f]{6}", item["hex"])
    assert any(a["lat"] is None for a in aircraft)
    assert any(a["on_ground"] for a in aircraft)
    status = await (await client.get("/api/status")).json()
    assert status["last_message_at"] > 0


async def test_dados_da_execucao_anterior_sao_apagados(radar_client, config, monkeypatch):
    async def sem_dados_novos(self, interval=1.0):
        await asyncio.Event().wait()

    # Sem dados novos, só um arquivo antigo poderia gerar aeronaves.
    monkeypatch.setattr(Simulator, "run", sem_dados_novos)
    config.runtime_dir.mkdir()
    antiga = {"hex": "abcdef", "messages": 5, "seen": 0.0, "rssi": -20.0}
    (config.runtime_dir / "aircraft.json").write_text(
        json.dumps({"now": time.time(), "messages": 5, "aircraft": [antiga]})
    )
    client = await radar_client(create_app(config, simulate=True))
    async with client.get("/api/events") as response:
        events = sse_events(response)
        for _ in range(3):
            assert (await wait_event(events, "aircraft"))["aircraft"] == []


async def test_varios_navegadores_ao_mesmo_tempo(client):
    async with client.get("/api/events") as um, client.get("/api/events") as dois:
        assert await wait_event(sse_events(um), "aircraft")
        events = sse_events(dois)
        assert await wait_event(events, "aircraft")
        um.close()  # a saída de um não afeta o outro
        for _ in range(2):
            name, _ = await asyncio.wait_for(anext(events), 15)
            assert name in ("aircraft", "status")


async def test_ficha_da_aeronave(client):
    located = next(a for a in await first_aircraft(client) if a["lat"] is not None)
    response = await client.get(f"/api/aircraft/{located['hex']}")
    assert response.status == 200
    data = await response.json()
    assert {"aircraft", "info", "route", "trail"} <= data.keys()
    assert data["aircraft"]["hex"] == located["hex"]
    assert data["info"] is None  # bases vazias
    assert data["route"] is None
    assert data["trail"]
    assert {"ts", "lat", "lon", "alt_ft"} <= data["trail"][0].keys()


async def test_aeronave_desconhecida(client):
    assert (await client.get("/api/aircraft/000000")).status == 404


@pytest.mark.parametrize("path", ["20/0/0", "0/1/0", "0/0/1", "3/8/0"])
async def test_imagem_invalida(client, path):
    assert (await client.get(f"/tiles/{path}.png")).status == 400


async def test_imagem_indisponivel_com_o_mapa_desligado(client, upstream):
    assert (await client.get("/tiles/0/0/0.png")).status == 503
    assert upstream.hits == 0


async def test_imagem_da_rede_e_depois_do_disco(radar_client, config, upstream):
    config.tile_enabled = True  # sem contato: ele é opcional
    client = await radar_client(create_app(config, simulate=True))
    for source in ("network", "disk"):
        response = await client.get("/tiles/3/2/1.png")
        assert response.status == 200
        assert response.content_type == "image/png"
        assert response.headers["X-Tile-Source"] == source
        assert await response.read() == upstream.png("/3/2/1.png")
    assert upstream.hits == 1
