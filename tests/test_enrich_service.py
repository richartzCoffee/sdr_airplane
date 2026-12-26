import asyncio
import threading
import time

import pytest
from aiohttp import web

from helpers import FakeBases, wait_bases, wait_until
from sdr_airplane.config import Config
from sdr_airplane.enrich.db import AircraftDB
from sdr_airplane.enrich.service import EnrichmentService


@pytest.fixture
async def bases(aiohttp_server):
    fake = FakeBases()
    fake.server = await aiohttp_server(fake.app())
    return fake


@pytest.fixture
async def api(aiohttp_server):
    paths = []

    async def get(request):
        paths.append(request.path)
        if "/aircraft/" in request.path:
            body = {"aircraft": {
                "type": "OUTRO MODELO", "icao_type": "E295", "manufacturer": "OUTRO FABRICANTE",
                "mode_s": request.path[-6:], "registration": "PS-ZZA",
                "registered_owner": "Azul Teste", "registered_owner_operator_flag_code": "AZU",
                "registered_owner_country_iso_name": "BR", "registered_owner_country_name": "Brazil",
                "url_photo": "https://exemplo.invalid/f.jpg",
                "url_photo_thumbnail": "https://exemplo.invalid/f.jpg",
            }}  # fmt: skip
        else:
            airport = {"icao_code": "SBXA", "name": "Aeroporto Um", "municipality": "Cidade"}
            body = {"flightroute": {
                "callsign": "AZU7305", "callsign_icao": "AZU7305", "callsign_iata": "AD7305",
                "airline": {"name": "Azul Teste", "icao": "AZU", "iata": "AD"},
                "origin": airport, "destination": airport | {"icao_code": "SBXB"},
            }}  # fmt: skip
        return web.json_response({"response": body})

    app = web.Application()
    app.router.add_get("/v0/{kind}/{id}", get)
    server = await aiohttp_server(app)
    return server, paths


@pytest.fixture
async def make(bases, api, session, tmp_path):
    services = []

    def _make(adsbdb_enabled=False):
        config = Config(
            runtime_dir=tmp_path / "run", data_dir=tmp_path / "data", adsbdb_enabled=adsbdb_enabled
        )
        service = EnrichmentService(
            config,
            session,
            tar1090_url=str(bases.server.make_url("/aircraft.csv.gz")),
            rab_url=str(bases.server.make_url("/rab.csv")),
            adsbdb_url=str(api[0].make_url("/v0")),
        )
        services.append(service)
        return service

    yield _make
    bases.release.set()
    for service in services:
        await service.stop()


async def ready(service):
    await asyncio.wait_for(service.start(), 10)
    await wait_bases(service, "e4f001")


async def test_start_nao_espera_o_download(make, bases):
    bases.release.clear()
    service = make()
    await asyncio.wait_for(service.start(), 5)
    assert service.status()["ready"] is False
    assert service.lookup_local("e4f001") is None
    bases.release.set()
    await wait_bases(service, "e4f001")
    info = service.lookup_local("E4F001")
    assert (info.registration, info.manufacturer) == ("PS-ZZA", "EMBRAER S.A.")
    assert (info.year, info.seats) == (2019, 143)
    status = service.status()
    assert status["updated_at"] == pytest.approx(time.time(), abs=60)
    assert status["error"] is None


async def test_base_recente_nao_e_baixada_de_novo(make, bases):
    first = make()
    await ready(first)
    await first.stop()
    assert sorted(bases.hits) == ["/aircraft.csv.gz", "/rab.csv"]
    second = make()
    await ready(second)
    assert second.lookup_local("e4f001").registration == "PS-ZZA"
    assert second.status()["updated_at"] == pytest.approx(time.time(), abs=60)
    await asyncio.sleep(0.3)  # dá chance a um eventual download em segundo plano
    assert len(bases.hits) == 2


@pytest.mark.parametrize("caso", ["http-500", "arquivo-invalido"])
async def test_falha_na_atualizacao_e_informada(make, bases, caso):
    if caso == "http-500":
        bases.status = 500
    else:
        bases.files = dict.fromkeys(bases.files, b"<html>erro</html>")
    service = make()
    await asyncio.wait_for(service.start(), 10)
    error = await wait_until(lambda: service.status()["error"])
    assert isinstance(error, str)
    assert service.status()["ready"] is False
    assert service.lookup_local("e4f001") is None


async def test_stop_durante_o_download(make, bases):
    bases.release.clear()
    service = make()
    await service.start()
    await wait_until(lambda: bases.hits)
    await asyncio.wait_for(service.stop(), 10)


async def test_importacao_roda_fora_do_laco(make, monkeypatch):
    threads = {}
    for name in ("import_tar1090", "import_rab"):
        original = getattr(AircraftDB, name)

        def wrapper(self, *args, _original=original, _name=name, **kwargs):
            threads[_name] = threading.get_ident()
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(AircraftDB, name, wrapper)
    await ready(make())
    await wait_until(lambda: len(threads) == 2)
    assert threading.get_ident() not in threads.values()


async def test_details_sem_api(make, api):
    service = make()
    await ready(service)
    info, route = await service.details("e4f001", "AZU7305")
    assert info == service.lookup_local("e4f001")
    assert info.operator is None  # o operador só vem da adsbdb
    assert route is None
    assert await service.details("000001", None) == (None, None)
    assert api[1] == []


async def test_details_completa_so_o_que_falta(make, api):
    service = make(adsbdb_enabled=True)
    await ready(service)
    info, route = await asyncio.wait_for(service.details("e4f001", "AZU7305"), 15)
    assert (info.manufacturer, info.seats) == ("EMBRAER S.A.", 143)  # base local prevalece
    assert info.model == "ERJ 190-400"
    assert info.operator == "Azul Teste"
    assert info.photo_url == "https://exemplo.invalid/f.jpg"
    assert (route.origin_icao, route.destination_icao) == ("SBXA", "SBXB")


async def test_details_de_aeronave_fora_da_base_local(make, api):
    service = make(adsbdb_enabled=True)
    await ready(service)
    info, route = await asyncio.wait_for(service.details("e40001", None), 15)
    assert (info.hex, info.operator) == ("e40001", "Azul Teste")
    assert route is None
    assert not [p for p in api[1] if "/callsign/" in p]


async def test_details_nao_consulta_endereco_nao_icao(make, api):
    service = make(adsbdb_enabled=True)
    await ready(service)
    info, _ = await service.details("~e4f001", None)
    assert info is None
    assert api[1] == []
