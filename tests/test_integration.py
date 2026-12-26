"""Sistema completo: servidor, simulador, bases importadas e imagens do mapa locais."""

import asyncio
import re

import pytest

from helpers import (
    FakeBases,
    FakeTiles,
    rab_bytes,
    sse_events,
    tar1090_bytes,
    wait_bases,
    wait_event,
    wait_until,
)
from sdr_airplane.config import Config
from sdr_airplane.enrich.service import EnrichmentService
from sdr_airplane.server import create_app


@pytest.fixture
async def upstream(aiohttp_server):
    fake = FakeTiles()
    server = await aiohttp_server(fake.app())
    fake.url = f"http://127.0.0.1:{server.port}/{{z}}/{{x}}/{{y}}.png"
    return fake


@pytest.fixture
def config(tmp_path, upstream):
    # web_dir fica no padrão: a interface real do projeto.
    return Config(
        readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_upstream=upstream.url, adsbdb_enabled=False,
    )  # fmt: skip


async def seen_aircraft(client, accept=lambda a: True):
    async with client.get("/api/events") as response:
        data = await wait_event(
            sse_events(response), "aircraft", lambda d: any(accept(a) for a in d["aircraft"])
        )
    return [a for a in data["aircraft"] if accept(a)]


@pytest.fixture
async def simulated(radar_client, aiohttp_server, session, config):
    """(cliente, códigos): servidor simulado com as bases já importadas."""
    # 1. Descobre as aeronaves simuladas (a semente do simulador é fixa).
    probe = await radar_client(create_app(config, simulate=True))
    hexes = [a["hex"] for a in await seen_aircraft(probe) if not a["hex"].startswith("~")]
    await probe.close()
    assert hexes

    # 2. Importa bases pequenas para o mesmo data_dir, pela interface pública.
    tar = [f"{h.upper()};PS-T{i:02d};E295;00;MODELO TAR;;;" for i, h in enumerate(hexes)]
    rab = [
        {
            "MARCAS": f"PST{i:02d}", "DS_MODELO": "ERJ 190-400", "NM_FABRICANTE": "EMBRAER S.A.",
            "NR_ANO_FABRICACAO": "2019", "NR_ASSENTOS": "143", "DT_VALIDADE_CVA": "15032027",
        }
        for i in range(len(hexes))
    ]  # fmt: skip
    bases = await aiohttp_server(FakeBases(tar1090_bytes(tar), rab_bytes(rab)).app())
    service = EnrichmentService(
        config, session, tar1090_url=str(bases.make_url("/aircraft.csv.gz")),
        rab_url=str(bases.make_url("/rab.csv")), adsbdb_url=str(bases.make_url("/api")),
    )  # fmt: skip
    await service.start()
    await wait_bases(service, hexes[0])
    await service.stop()

    # 3. O servidor encontra as bases recentes e não precisa de download.
    client = await radar_client(create_app(config, simulate=True))

    async def base_pronta():
        return (await (await client.get("/api/status")).json())["enrich"]["ready"]

    await wait_until(base_pronta, interval=0.1)
    return client, set(hexes)


async def test_da_simulacao_a_ficha(simulated):
    client, known = simulated
    [aircraft, *_] = await seen_aircraft(
        client, lambda a: a["hex"] in known and a["lat"] is not None
    )
    data = await (await client.get(f"/api/aircraft/{aircraft['hex']}")).json()
    info = data["info"]
    assert info["hex"] == aircraft["hex"]
    assert re.fullmatch(r"PS-T\d\d", info["registration"])
    assert (info["type"], info["model"]) == ("E295", "ERJ 190-400")
    assert (info["manufacturer"], info["year"], info["seats"]) == ("EMBRAER S.A.", 2019, 143)
    assert info["cva_valid_until"] == "2027-03-15"
    assert info["operator"] is None
    assert data["route"] is None  # adsbdb desligada
    assert data["trail"]


async def test_matricula_e_tipo_nos_eventos(simulated):
    """Plano, seção 5: o evento `aircraft` traz `registration` e `type`."""
    client, known = simulated
    [aircraft, *_] = await seen_aircraft(
        client, lambda a: a["hex"] in known and a["registration"]
    )
    assert re.fullmatch(r"PS-T\d\d", aircraft["registration"])
    assert aircraft["type"] == "E295"


async def test_pagina_real_e_recursos(radar_client, config):
    client = await radar_client(create_app(config, simulate=True))
    html = await (await client.get("/")).text()
    refs = set(re.findall(r"""(?:src|href)=["'](/static/[^"'#?]+)""", html))
    assert refs
    for ref in refs:
        assert (await client.get(ref)).status == 200, ref


async def test_mapa_continua_sem_internet(radar_client, config, upstream):
    client = await radar_client(create_app(config, simulate=True))
    paths = [f"/tiles/5/{x}/17.png" for x in (11, 12)]
    images = await asyncio.gather(*(client.get(p) for p in paths))
    assert [r.status for r in images] == [200, 200]
    await client.close()

    config.tile_upstream = "http://127.0.0.1:9/{z}/{x}/{y}.png"  # ninguém atende
    client = await radar_client(create_app(config, simulate=True))
    for path in paths:
        response = await client.get(path)
        assert (response.status, response.headers["X-Tile-Source"]) == (200, "disk")
    assert (await client.get("/tiles/5/13/17.png")).status == 503
    assert await seen_aircraft(client)  # a recepção não depende da rede
    status = await (await client.get("/api/status")).json()
    assert status["tiles"]["tiles"] == 2
    assert upstream.hits == 2
