import asyncio
from email.utils import formatdate

import pytest
from aiohttp import web

from helpers import DAY, FakeTiles, drop_connection, make_png, wait_until
from sdr_airplane.tiles import TileCache, TileInvalid, TileUnavailable

CONTACT = "https://exemplo.invalid/projeto"


@pytest.fixture
async def upstream(aiohttp_server, clock):
    fake = FakeTiles(clock)
    server = await aiohttp_server(fake.app())
    fake.url = f"http://127.0.0.1:{server.port}/{{z}}/{{x}}/{{y}}.png"
    return fake


@pytest.fixture
def make(upstream, session, tmp_path, clock):
    def _make(**options):
        return TileCache(
            tmp_path / "tiles",
            session,
            upstream=upstream.url,
            clock=clock,
            **options,
        )

    return _make


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize(
    "zxy",
    [(-1, 0, 0), (20, 0, 0), (0, 1, 0), (0, 0, 1), (3, -1, 0), (3, 0, -1), (3, 8, 0), (3, 0, 8)],
)
async def test_coordenada_invalida(make, upstream, enabled, zxy):
    with pytest.raises(TileInvalid):
        await make(enabled=enabled).get(*zxy)
    assert upstream.hits == 0


@pytest.mark.parametrize("zxy", [(0, 0, 0), (3, 7, 7), (19, 2**19 - 1, 2**19 - 1)])
async def test_limites_validos(make, upstream, zxy):
    result = await make().get(*zxy)
    path = "/{}/{}/{}.png".format(*zxy)
    assert (result.source, result.data) == ("network", upstream.png(path))
    assert [p for p, _ in upstream.requests] == [path]


async def test_segunda_visita_nao_faz_download(make, upstream):
    cache = make()
    first = await cache.get(5, 11, 17)
    second = await cache.get(5, 11, 17)
    assert (first.source, second.source) == ("network", "disk")
    assert second.data == first.data
    after_restart = await make().get(5, 11, 17)
    assert (after_restart.source, after_restart.data) == ("disk", first.data)
    assert upstream.hits == 1


@pytest.mark.parametrize(
    ("options", "agent"),
    [
        ({}, "sdr-airplane/0.1.0"),
        ({"contact": ""}, "sdr-airplane/0.1.0"),
        ({"contact": CONTACT}, f"sdr-airplane/0.1.0 ({CONTACT})"),
    ],
    ids=["padrao", "sem-contato", "com-contato"],
)
async def test_cabecalhos_seguem_a_politica(make, upstream, options, agent):
    await make(**options).get(0, 0, 0)
    [(_, headers)] = upstream.requests
    assert headers["user-agent"] == agent
    assert "referer" not in headers
    assert "no-cache" not in headers.get("cache-control", "")
    assert "pragma" not in headers


async def test_desligado_nao_faz_pedido_externo(make, upstream):
    cache = make(enabled=False, contact=CONTACT)  # o contato não liga o cache
    assert cache.enabled is False
    assert make().enabled is True  # ligado por padrão
    with pytest.raises(TileUnavailable):
        await cache.get(0, 0, 0)
    assert upstream.hits == 0


async def test_desligado_entrega_o_que_ja_foi_salvo(make, upstream, clock):
    data = (await make().get(0, 0, 0)).data
    cache = make(enabled=False)
    assert (await cache.get(0, 0, 0)).data == data
    clock.advance(365 * DAY)  # mesmo vencida
    assert (await cache.get(0, 0, 0)).data == data
    assert upstream.hits == 1


@pytest.mark.parametrize("regra", ["max-age", "expires", "max-age-vence-expires", "padrao"])
async def test_validade(make, upstream, clock, regra):
    upstream.headers = {
        "max-age": {"Cache-Control": "public, max-age=1000"},
        "expires": {"Expires": formatdate(clock() + 1000, usegmt=True)},
        "max-age-vence-expires": {
            "Cache-Control": "max-age=1000",
            "Expires": formatdate(clock() + 9000, usegmt=True),
        },
        "padrao": {},
    }[regra]
    cache = make(default_ttl=1000 if regra == "padrao" else 5000)
    await cache.get(0, 0, 0)
    clock.advance(990)
    assert (await cache.get(0, 0, 0)).source == "disk"
    assert upstream.hits == 1
    clock.advance(20)
    assert (await cache.get(0, 0, 0)).source == "network"
    assert upstream.hits == 2


async def test_validade_padrao_e_7_dias(make, upstream, clock):
    cache = make()
    await cache.get(0, 0, 0)
    clock.advance(7 * DAY - 10)
    assert (await cache.get(0, 0, 0)).source == "disk"
    clock.advance(20)
    assert (await cache.get(0, 0, 0)).source == "network"


@pytest.mark.parametrize(
    ("resposta", "pedido"),
    [("ETag", "if-none-match"), ("Last-Modified", "if-modified-since")],
)
async def test_revalida_quando_vence(make, upstream, clock, resposta, pedido):
    valor = '"abc"' if resposta == "ETag" else formatdate(clock() - DAY, usegmt=True)
    upstream.headers = {resposta: valor, "Cache-Control": "max-age=100"}
    cache = make()
    data = (await cache.get(0, 0, 0)).data
    clock.advance(110)
    upstream.reply = lambda request: web.Response(status=304, headers=upstream.headers)
    result = await cache.get(0, 0, 0)
    assert (result.source, result.data) == ("revalidated", data)
    assert upstream.requests[1][1][pedido] == valor
    # O 304 renova a validade.
    clock.advance(90)
    assert (await cache.get(0, 0, 0)).source == "disk"
    assert upstream.hits == 2


async def test_imagem_alterada_substitui_a_antiga(make, upstream, clock):
    upstream.headers = {"ETag": '"1"', "Cache-Control": "max-age=100"}
    cache = make()
    await cache.get(0, 0, 0)
    clock.advance(110)
    nova = make_png("nova")
    upstream.reply = lambda request: web.Response(
        body=nova, content_type="image/png", headers={"ETag": '"2"'}
    )
    result = await cache.get(0, 0, 0)
    assert (result.source, result.data) == ("network", nova)
    assert (await cache.get(0, 0, 0)).data == nova


async def truncated(request):
    response = web.StreamResponse(headers={"Content-Type": "image/png", "Content-Length": "5000"})
    await response.prepare(request)
    await response.write(make_png())
    request.transport.close()
    return response


FAILURES = {
    "queda": drop_connection,
    "cortada": truncated,
    "500": lambda r: web.Response(status=500),
    "404-com-png": lambda r: web.Response(status=404, body=make_png(), content_type="image/png"),
    "html": lambda r: web.Response(text="<html>bloqueado</html>", content_type="text/html"),
    "html-como-png": lambda r: web.Response(body=b"<html></html>", content_type="image/png"),
}


@pytest.mark.parametrize("falha", FAILURES)
async def test_falha_sem_arquivo(make, upstream, falha):
    cache = make()
    upstream.reply = FAILURES[falha]
    with pytest.raises(TileUnavailable):
        await cache.get(0, 0, 0)
    assert cache.status()["tiles"] == 0  # nada inválido foi salvo
    upstream.reply = upstream.ok
    assert (await cache.get(0, 0, 0)).source == "network"


@pytest.mark.parametrize("falha", FAILURES)
async def test_falha_com_arquivo_vencido(make, upstream, clock, falha):
    cache = make(default_ttl=100)
    data = (await cache.get(0, 0, 0)).data
    clock.advance(110)
    upstream.reply = FAILURES[falha]
    result = await cache.get(0, 0, 0)
    assert (result.source, result.data) == ("stale", data)


async def test_pedidos_simultaneos_iguais_viram_um(make, upstream):
    cache = make()
    upstream.release.clear()
    tasks = [asyncio.create_task(cache.get(4, 5, 6)) for _ in range(10)]
    await wait_until(lambda: upstream.hits)
    await asyncio.sleep(0.05)  # dá chance a um eventual pedido repetido
    upstream.release.set()
    results = await asyncio.wait_for(asyncio.gather(*tasks), 10)
    assert {r.data for r in results} == {upstream.png("/4/5/6.png")}
    assert upstream.hits == 1


async def test_no_maximo_dois_downloads(make, upstream):
    cache = make()
    upstream.release.clear()
    tasks = [asyncio.create_task(cache.get(4, x, 0)) for x in range(8)]
    await wait_until(lambda: upstream.active == 2)
    await asyncio.sleep(0.1)  # dá chance a um eventual terceiro download
    upstream.release.set()
    results = await asyncio.wait_for(asyncio.gather(*tasks), 10)
    assert all(r.source == "network" for r in results)
    assert upstream.max_active == 2
    assert upstream.hits == 8


async def test_remove_as_usadas_ha_mais_tempo(make, upstream, clock):
    upstream.png_size = 10_000
    cache = make(max_bytes=35_000)
    for x in range(3):
        await cache.get(4, x, 0)
        clock.advance(10)
    assert (await cache.get(4, 0, 0)).source == "disk"  # a mais antiga volta a ser usada
    clock.advance(10)
    await cache.get(4, 3, 0)
    await wait_until(lambda: cache.status()["bytes"] <= 35_000)
    offline = make(enabled=False)
    for x in (0, 3):
        assert (await offline.get(4, x, 0)).data == upstream.png(f"/4/{x}/0.png")
    with pytest.raises(TileUnavailable):
        await offline.get(4, 1, 0)


async def test_status(make, upstream):
    cache = make()
    assert cache.status() == {"enabled": True, "bytes": 0, "tiles": 0}
    total = 0
    for x in range(2):
        total += len((await cache.get(4, x, 0)).data)
    status = cache.status()
    assert status["tiles"] == 2
    assert status["bytes"] >= total
    assert make(enabled=False).status()["enabled"] is False
    assert make().status()["tiles"] == 2  # após reiniciar
