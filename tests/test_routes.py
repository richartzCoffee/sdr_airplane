"""Nível de acesso de todas as rotas. A tabela vem do contrato, não do programa."""

import re

import pytest
from aiohttp import web

from flights import T0
from sdr_airplane.config import Config
from sdr_airplane.server import create_app

PUBLIC, VIEWER, RESEARCH, ADMIN = range(4)
LEVELS = {"visualizacao": VIEWER, "pesquisa": RESEARCH, "admin": ADMIN}

# (método, rota): (nível, pedido de exemplo). Os exemplos não mudam o que os demais usam.
# Rota nova: acrescente aqui o nível que o contrato define.
ROUTES = {
    ("GET", "/"): (PUBLIC, "/"),
    ("GET", "/static"): (PUBLIC, "/static/app.js"),
    ("GET", "/api/session"): (PUBLIC, "/api/session"),
    ("POST", "/api/setup"): (PUBLIC, "/api/setup"),
    ("POST", "/api/login"): (PUBLIC, "/api/login"),
    ("POST", "/api/logout"): (PUBLIC, "/api/logout"),
    # ao vivo
    ("GET", "/api/events"): (VIEWER, "/api/events"),
    ("GET", "/api/status"): (VIEWER, "/api/status"),
    ("GET", "/api/aircraft/{}"): (VIEWER, "/api/aircraft/e00002"),
    ("GET", "/tiles/{}/{}/{}.png"): (VIEWER, "/tiles/20/0/0.png"),
    ("POST", "/api/password"): (VIEWER, "/api/password"),
    # pessoas
    ("GET", "/api/users"): (ADMIN, "/api/users"),
    ("POST", "/api/users"): (ADMIN, "/api/users"),
    ("PATCH", "/api/users/{}"): (ADMIN, "/api/users/999999"),
    ("DELETE", "/api/users/{}"): (ADMIN, "/api/users/999999"),
    ("GET", "/api/audit"): (ADMIN, "/api/audit?limit=5"),
    # gravações
    ("GET", "/api/recordings"): (RESEARCH, "/api/recordings"),
    ("POST", "/api/recordings"): (ADMIN, "/api/recordings"),
    ("POST", "/api/recordings/stop"): (ADMIN, "/api/recordings/stop"),
    ("DELETE", "/api/recordings/{}"): (ADMIN, "/api/recordings/999999"),
    ("GET", "/api/replay/{}/events"): (RESEARCH, "/api/replay/999999/events"),
    ("GET", "/api/replay/{}/aircraft/{}"): (RESEARCH, "/api/replay/999999/aircraft/e4f001"),
    ("GET", "/api/timeline"): (RESEARCH, "/api/timeline"),
    ("GET", "/api/timeline/events"): (RESEARCH, f"/api/timeline/events?at={T0}&speed=0"),
    ("GET", "/api/timeline/aircraft/{}"): (RESEARCH, f"/api/timeline/aircraft/e4f001?at={T0}"),
    ("GET", "/api/settings"): (ADMIN, "/api/settings"),
    ("PATCH", "/api/settings"): (ADMIN, "/api/settings"),
    ("GET", "/api/retention/preview"): (ADMIN, "/api/retention/preview?days=30"),
    ("GET", "/api/storage"): (ADMIN, "/api/storage"),
    ("POST", "/api/clock/confirm"): (ADMIN, "/api/clock/confirm"),
    # histórico
    ("GET", "/api/passages"): (RESEARCH, "/api/passages"),
    ("GET", "/api/passages/{}"): (RESEARCH, "/api/passages/999999"),
    ("PUT", "/api/passages/{}/protection"): (RESEARCH, "/api/passages/999999/protection"),
    ("DELETE", "/api/passages/{}/protection"): (RESEARCH, "/api/passages/999999/protection"),
    ("GET", "/api/passages/export"): (RESEARCH, "/api/passages/export?ids=999999&format=csv"),
    # identificação
    ("GET", "/api/identity"): (ADMIN, "/api/identity"),
    ("PUT", "/api/identity/{}"): (ADMIN, "/api/identity/e49999"),
    ("DELETE", "/api/identity/{}"): (ADMIN, "/api/identity/e49999"),
    # receptor
    ("GET", "/api/health"): (VIEWER, "/api/health"),
    ("GET", "/api/health/report"): (ADMIN, "/api/health/report"),
    ("POST", "/api/receiver/restart"): (ADMIN, "/api/receiver/restart"),
    # alertas
    ("GET", "/api/alerts"): (RESEARCH, "/api/alerts"),
    ("POST", "/api/alerts"): (RESEARCH, "/api/alerts"),
    ("PATCH", "/api/alerts/{}"): (RESEARCH, "/api/alerts/999999"),
    ("DELETE", "/api/alerts/{}"): (RESEARCH, "/api/alerts/999999"),
    ("GET", "/api/alerts/events"): (RESEARCH, "/api/alerts/events?after=0&limit=5"),
    ("POST", "/api/alerts/read"): (RESEARCH, "/api/alerts/read"),
}
WRITES = [key for key in ROUTES if key[0] != "GET"]


def registered(app) -> set[tuple[str, str]]:
    found = set()
    for route in app.router.routes():
        path = re.sub(r"\{[^{}]*\}", "{}", route.resource.canonical)
        if route.method == "HEAD":  # acompanha o GET; conferido à parte
            continue
        found.add((route.method, path))
    return found


@pytest.fixture
def config(tmp_path):
    return Config(
        readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip


async def undeclared(request):
    return web.Response(text="rota sem nível")


@pytest.fixture
async def radar(browse, config):
    app = create_app(config, simulate=True)
    app.router.add_get("/api/teste-sem-nivel", undeclared)
    return await browse(app)


async def answers(browser, routes=ROUTES, **options) -> dict[tuple[str, str], int]:
    """Código de cada rota. `logout` fica por último: encerra a sessão."""
    result = {}
    for key in sorted(routes, key=lambda key: key[1] == "/api/logout"):
        method, path = key[0], ROUTES[key][1]
        body = {} if method in ("POST", "PUT", "PATCH") else None
        result[key] = await browser.status(method, path, json=body, **options)
    return result


def test_toda_rota_esta_na_tabela(config):
    found = registered(create_app(config, simulate=True))
    assert found - ROUTES.keys() == set(), "rota sem nível definido nesta tabela"
    assert ROUTES.keys() - found == set(), "rota do contrato ausente no programa"


async def test_sem_login(radar):
    stranger = await radar.another()
    for key, status in (await answers(stranger)).items():
        if ROUTES[key][0] == PUBLIC:
            # O login e o cadastro recusam o corpo vazio, não a pessoa.
            assert status < 500 and status != 401, (key, status)
        else:
            assert status == 401, (key, status)


async def test_sem_login_o_cabecalho_nao_muda_nada(radar):
    stranger = await radar.another()
    for key, status in (await answers(stranger, header=False)).items():
        if ROUTES[key][0] != PUBLIC:
            assert status in (401, 403), (key, status)


@pytest.mark.parametrize("name", LEVELS)
async def test_cada_nivel(radar, name):
    level = LEVELS[name]
    person = radar if level == ADMIN else await radar.person("bia", name)
    for key, status in (await answers(person)).items():
        if key == ("POST", "/api/setup"):
            assert status in (400, 403, 409), status
        elif ROUTES[key][0] <= level:
            assert status not in (401, 403) and status < 500, (key, status)
        else:
            assert status == 403, (key, status)


async def test_quem_nao_pode_nao_causa_efeito(radar):
    """O nível é conferido antes de qualquer alteração."""
    person = await radar.person("bia", "pesquisa")
    before = [await radar.json(path) for path in ("/api/settings", "/api/users", "/api/identity")]
    victim = await radar.user_id("chefe")
    attempts = [
        ("PATCH", "/api/settings", {"retention_days": 1, "confirm": True}),
        ("POST", "/api/users", {"name": "novo", "level": "admin", "password": "senha-bem-longa"}),
        ("PATCH", f"/api/users/{await radar.user_id('bia')}", {"level": "admin"}),
        ("PATCH", f"/api/users/{victim}", {"password": "senha-do-invasor"}),
        ("DELETE", f"/api/users/{victim}", None),
        ("PUT", "/api/identity/e49999", {"kind": "helicopter"}),
        ("POST", "/api/recordings", None),
        ("POST", "/api/receiver/restart", None),
    ]
    for method, path, body in attempts:
        assert await person.status(method, path, json=body) == 403, (method, path)
    after = [await radar.json(path) for path in ("/api/settings", "/api/users", "/api/identity")]
    assert after == before
    assert (await radar.json("/api/status"))["recording"] is None


async def test_escrita_exige_o_cabecalho(radar):
    """Outro site não consegue enviar X-Radar. Vale até para o admin e para entrar ou sair."""
    for headers in ({}, {"X-Radar": "0"}):
        found = await answers(radar, WRITES, header=False, headers=headers)
        assert set(found.values()) == {403}, found
    assert (await radar.json("/api/session"))["user"]


@pytest.mark.parametrize("name", ["visualizacao", "pesquisa"])
async def test_rota_sem_nivel_declarado_e_so_do_admin(radar, name):
    path = "/api/teste-sem-nivel"
    assert await (await radar.another()).status("GET", path) == 401
    assert await (await radar.person("bia", name)).status("GET", path) == 403
    assert await radar.status("GET", path) == 200


async def test_rota_inexistente(radar):
    stranger = await radar.another()
    for path in ("/api/nao-existe", "/nao-existe", "/api/users/1/nao-existe"):
        assert await stranger.status("GET", path) == 401, path
        assert await radar.status("GET", path) == 404, path


async def test_head_segue_o_get(radar):
    stranger = await radar.another()
    for method, path in ROUTES:
        if method == "GET" and ROUTES[method, path][0] != PUBLIC:
            assert await stranger.status("HEAD", ROUTES[method, path][1]) in (401, 405), path


async def test_variacoes_do_endereco_nao_escapam_do_login(radar):
    stranger = await radar.another()
    for path in ("/api//users", "/api/users/", "/API/users", "/api/%75sers",
                 "/static/../api/users", "/static/%2e%2e/api/users"):  # fmt: skip
        async with stranger.request("GET", path) as response:
            assert response.status in (401, 403, 404), (path, response.status)
            assert "chefe" not in await response.text()


async def test_antes_do_primeiro_admin(browse, config):
    radar = await browse(create_app(config, simulate=True), login=False)
    for key, status in (await answers(radar)).items():
        if key[1] in ("/", "/static", "/api/session"):
            assert status == 200, key
        elif key[1] == "/api/setup":
            assert status == 400, key
        else:
            assert status == 401, (key, status)


async def test_senha_provisoria_so_permite_trocar_a_senha(radar):
    await radar.json(
        "/api/users", method="POST", expect=201,
        json={"name": "bia", "level": "admin", "password": "provisoria-1"},
    )  # fmt: skip
    person = await radar.another()
    user = (await person.login("bia", "provisoria-1"))["user"]
    assert user["must_change"] is True
    for (method, path), (level, url) in ROUTES.items():
        if level == PUBLIC or path == "/api/password":
            continue
        async with person.request(method, url, json={} if method != "GET" else None) as response:
            assert response.status == 403, path
            data = await response.json()
            assert data["must_change"] is True and data["error"], path
    assert (await person.json("/api/session"))["user"]["must_change"] is True
    change = {"current": "provisoria-1", "new": "definitiva-1"}
    await person.json("/api/password", method="POST", expect=204, json=change)
    assert (await person.json("/api/session"))["user"]["must_change"] is False
    assert await person.status("GET", "/api/users") == 200


async def test_posicao_da_antena_so_para_o_admin(radar):
    """Vale também para o que outros módulos venham a mostrar."""
    antenna = {"antenna_lat": -12.3456789, "antenna_lon": -45.6789123}
    await radar.json("/api/settings", method="PATCH", json=antenna)
    assert (await radar.json("/api/settings"))["antenna_lat"] == -12.3456789
    person = await radar.person("bia", "pesquisa")
    for (method, path), (level, url) in ROUTES.items():
        if method != "GET" or level == PUBLIC:
            continue
        async with person.request("GET", url) as response:
            if response.content_type == "text/event-stream":  # não termina
                live = path == "/api/events"  # a linha do tempo está vazia e não envia nada
                text = (await response.content.read(4096)).decode() if live else ""
            else:
                text = await response.text()
        assert "12.345" not in text and "45.678" not in text, path


