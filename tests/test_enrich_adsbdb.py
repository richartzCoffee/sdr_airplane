import asyncio
import time

import pytest
from aiohttp import web

from helpers import DAY, drop_connection, wait_until
from sdr_airplane.enrich.adsbdb import AdsbdbClient

PHOTO = "https://exemplo.invalid/foto.jpg"


def aircraft_body(photo, flag_code):
    return {"response": {"aircraft": {
        "type": "E195 E2", "icao_type": "E295", "manufacturer": "Embraer", "mode_s": "E4F001",
        "registration": "PS-ZZA", "registered_owner_country_iso_name": "BR",
        "registered_owner_country_name": "Brazil", "registered_owner_operator_flag_code": flag_code,
        "registered_owner": "Azul Teste", "url_photo": photo, "url_photo_thumbnail": photo,
    }}}  # fmt: skip


def airport(icao, name):
    return {
        "country_iso_name": "BR", "country_name": "Brazil", "elevation": 1, "iata_code": "XXX",
        "icao_code": icao, "latitude": -10.0, "longitude": -40.0, "municipality": "Cidade",
        "name": name,
    }  # fmt: skip


ROUTE = {"response": {"flightroute": {
    "callsign": "AZU7305", "callsign_icao": "AZU7305", "callsign_iata": "AD7305",
    "airline": {"name": "Azul Teste", "icao": "AZU", "iata": "AD", "country": "Brazil",
                "country_iso": "BR", "callsign": "AZUL"},
    "origin": airport("SBXA", "Aeroporto Um"), "destination": airport("SBXB", "Aeroporto Dois"),
}}}  # fmt: skip


class FakeApi:
    def __init__(self):
        self.paths: list[str] = []
        self.times: list[float] = []
        self.failure = None  # função que substitui a resposta normal
        self.photo = PHOTO
        self.flag_code = "AZU"
        self.release = asyncio.Event()
        self.release.set()

    def app(self):
        app = web.Application()
        app.router.add_get("/v0/{kind}/{id}", self._get)
        return app

    async def _get(self, request):
        self.times.append(time.monotonic())
        self.paths.append(request.path)
        await self.release.wait()
        if self.failure:
            return self.failure(request)
        kind, ident = request.match_info["kind"], request.match_info["id"]
        if kind == "aircraft" and ident.upper().startswith("E4F0"):
            return web.json_response(aircraft_body(self.photo, self.flag_code))
        if kind == "callsign" and ident == "AZU7305":
            return web.json_response(ROUTE)
        return web.json_response({"response": f"unknown {kind}"}, status=404)


@pytest.fixture
async def api(aiohttp_server):
    fake = FakeApi()
    fake.server = await aiohttp_server(fake.app())
    return fake


@pytest.fixture
def make(api, session, tmp_path, clock):
    def _make(**options):
        options = {"min_interval": 0, "clock": clock} | options
        base = str(api.server.make_url("/v0"))
        return AdsbdbClient(session, tmp_path / "adsbdb.cache", base_url=base, **options)

    return _make


async def test_aeronave(api, make):
    info = await make().aircraft("e4f001")
    assert api.paths == ["/v0/aircraft/E4F001"]
    assert (info.hex, info.registration, info.type) == ("e4f001", "PS-ZZA", "E295")
    assert (info.manufacturer, info.operator) == ("Embraer", "Azul Teste")
    assert info.photo_url == PHOTO


@pytest.mark.parametrize("flag_code", ["", None])
async def test_dono_sem_codigo_de_operador_e_ignorado(api, make, flag_code):
    """Sem o código, o nome pode ser de uma pessoa física."""
    api.flag_code = flag_code
    client = make()
    for _ in range(2):  # da rede e do cache
        info = await client.aircraft("e4f001")
        assert info.registration == "PS-ZZA"
        assert info.operator is None


@pytest.mark.parametrize("photo", ["http://exemplo.invalid/f.jpg", "javascript:alert(1)", None])
async def test_foto_so_com_https(api, make, photo):
    api.photo = photo
    info = await make().aircraft("e4f001")
    assert info.registration == "PS-ZZA"
    assert info.photo_url is None


async def test_rota(api, make):
    route = await make().route("AZU7305")
    assert api.paths == ["/v0/callsign/AZU7305"]
    assert (route.callsign, route.airline) == ("AZU7305", "Azul Teste")
    assert (route.origin_icao, route.origin_name) == ("SBXA", "Aeroporto Um")
    assert (route.destination_icao, route.destination_name) == ("SBXB", "Aeroporto Dois")


@pytest.mark.parametrize(
    ("metodo", "valor", "validade"),
    [
        ("aircraft", "e4f001", 30 * DAY),
        ("route", "AZU7305", DAY),
        ("aircraft", "aaaaaa", DAY),  # não encontrado
        ("route", "XXX1", DAY),  # não encontrado
    ],
)
async def test_validade_do_cache(api, make, clock, metodo, valor, validade):
    client = make()
    first = await getattr(client, metodo)(valor)
    clock.advance(validade - 60)
    assert await getattr(client, metodo)(valor) == first
    assert len(api.paths) == 1
    clock.advance(120)
    assert await getattr(client, metodo)(valor) == first
    assert len(api.paths) == 2


async def test_cache_persiste_entre_execucoes(api, make):
    first = make()
    info, route = await first.aircraft("e4f001"), await first.route("AZU7305")
    assert await first.aircraft("aaaaaa") is None
    second = make()
    assert await second.aircraft("e4f001") == info
    assert await second.route("AZU7305") == route
    assert await second.aircraft("aaaaaa") is None
    assert len(api.paths) == 3


@pytest.mark.parametrize(
    "failure", [drop_connection, lambda request: web.Response(status=500)], ids=["queda", "500"]
)
async def test_falha_nao_entra_no_cache(api, make, failure):
    client = make()
    api.failure = failure
    assert await client.aircraft("e4f001") is None
    assert await client.route("AZU7305") is None
    api.failure = None
    assert (await client.aircraft("e4f001")).registration == "PS-ZZA"
    assert (await client.route("AZU7305")).origin_icao == "SBXA"


async def test_429_suspende_todas_as_consultas_por_300_s(api, make, clock):
    client = make()
    api.failure = lambda request: web.Response(status=429)
    assert await client.aircraft("e4f001") is None
    api.failure = None
    clock.advance(290)
    assert await client.aircraft("e4f001") is None
    assert await client.route("AZU7305") is None
    assert len(api.paths) == 1
    clock.advance(20)
    assert (await client.aircraft("e4f001")).registration == "PS-ZZA"
    assert (await client.route("AZU7305")).origin_icao == "SBXA"


@pytest.mark.parametrize(("metodo", "valor"), [("aircraft", "e4f001"), ("route", "AZU7305")])
async def test_pedidos_simultaneos_iguais_viram_um(api, make, metodo, valor):
    client = make()
    api.release.clear()
    tasks = [asyncio.create_task(getattr(client, metodo)(valor)) for _ in range(5)]
    await wait_until(lambda: api.paths)
    await asyncio.sleep(0.05)  # dá chance a um eventual pedido repetido
    api.release.set()
    results = await asyncio.wait_for(asyncio.gather(*tasks), 10)
    assert results[0] is not None
    assert all(r == results[0] for r in results)
    assert len(api.paths) == 1


async def test_intervalo_minimo_entre_consultas(api, make):
    client = make(min_interval=0.3, clock=time.time)
    await asyncio.gather(
        client.aircraft("e4f001"), client.route("AZU7305"), client.aircraft("e4f003")
    )
    assert len(api.times) == 3
    # Folga para a variação do instante em que o servidor recebe cada pedido.
    assert api.times[2] - api.times[0] >= 0.5


async def test_desligado_nao_consulta(api, make):
    client = make(enabled=False)
    assert await client.aircraft("e4f001") is None
    assert await client.route("AZU7305") is None
    assert api.paths == []


async def test_endereco_nao_icao_nao_e_consultado(api, make):
    assert await make().aircraft("~e4f001") is None
    assert api.paths == []
