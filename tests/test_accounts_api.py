"""Entrar, sair e cuidar das contas pela API."""

import asyncio
import hashlib
import logging
import re
import threading
import time

import pytest
from aiohttp import web

from helpers import ADMIN, DAY, PASSWORD, Module, sse_events, wait_event
from sdr_airplane.config import Config
from sdr_airplane.server import create_app

accounts = Module("accounts")
api_accounts = Module("api_accounts")
PHONE, VPN, OUTSIDE = "192.168.0.50", "100.80.1.2", "8.8.8.8"
NEW = "senha-nova-456"


@pytest.fixture
def config(tmp_path):
    return Config(
        readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip


@pytest.fixture
async def fresh(browse, config):
    """Instalação nova, ainda sem admin."""
    return await browse(create_app(config, simulate=True), login=False)


@pytest.fixture
async def radar(browse, config):
    return await browse(create_app(config, simulate=True))


@pytest.fixture
def fake_time(clock, monkeypatch):
    """O relógio das contas anda só com advance(). Use antes de abrir a aplicação."""
    monkeypatch.setitem(accounts.Accounts.__init__.__kwdefaults__, "clock", clock)
    return clock


def setup_code(browser) -> str:
    return browser.app[api_accounts.ACCOUNTS].setup_code()


def person(name="bia", level="pesquisa", password="provisoria-1") -> dict:
    return {"name": name, "level": level, "password": password}


async def post(browser, path, body, expect, peer="127.0.0.1"):
    return await browser.json(path, peer, method="POST", json=body, expect=expect)


# --- primeiro acesso --------------------------------------------------------


async def test_primeiro_acesso_no_proprio_computador(fresh):
    assert await fresh.json("/api/session") == {
        "setup": True, "code_required": False, "user": None,
    }  # fmt: skip
    await post(fresh, "/api/setup", {"name": ADMIN, "password": PASSWORD}, 201)
    data = await fresh.json("/api/session")  # já entrou
    assert data["setup"] is False
    assert data["user"].keys() == {"id", "name", "level", "must_change"}
    assert (data["user"]["name"], data["user"]["level"]) == (ADMIN, "admin")
    assert data["user"]["must_change"] is False
    assert (await (await fresh.another()).json("/api/session"))["user"] is None


@pytest.mark.parametrize("peer", [PHONE, VPN])
async def test_outro_aparelho_precisa_do_codigo(fresh, peer):
    body = {"name": ADMIN, "password": PASSWORD}
    assert (await fresh.json("/api/session", peer))["code_required"] is True
    for extra in ({}, {"code": ""}, {"code": "AAAA-AAAA"}):
        await post(fresh, "/api/setup", body | extra, 403, peer)
    assert (await fresh.json("/api/session", peer))["setup"] is True
    await post(fresh, "/api/setup", body | {"code": setup_code(fresh)}, 201, peer)
    assert (await fresh.json("/api/session", peer))["user"]["level"] == "admin"
    assert setup_code(fresh) is None


@pytest.mark.parametrize(
    "headers", [{"X-Forwarded-For": PHONE}, {"Forwarded": f"for={PHONE}"}], ids=["x", "padrao"]
)
async def test_por_um_proxy_local_o_codigo_e_exigido(fresh, headers):
    """Com um proxy neste computador, todo pedido parece vir daqui."""
    async with fresh.request("GET", "/api/session", headers=headers) as response:
        assert (await response.json())["code_required"] is True
    body = {"name": ADMIN, "password": PASSWORD}
    assert await fresh.status("POST", "/api/setup", headers=headers, json=body) == 403
    assert (await fresh.json("/api/session"))["setup"] is True


async def test_codigo_tem_limite_de_tentativas(fresh):
    body = {"name": ADMIN, "password": PASSWORD}
    codes = [f"{a}{b}AA-AAAA" for a in "ABCDE" for b in "ABCDEF"]
    found = [
        await fresh.status("POST", "/api/setup", PHONE, json=body | {"code": code})
        for code in codes
    ]
    assert set(found) <= {403, 429}
    assert 429 in found
    right = body | {"code": setup_code(fresh)}
    assert await fresh.status("POST", "/api/setup", PHONE, json=right) == 429
    # O dono, no próprio computador, não é prejudicado.
    await post(fresh, "/api/setup", body, 201)


async def test_depois_do_primeiro_admin(radar):
    stranger = await radar.another()
    await post(stranger, "/api/setup", {"name": "invasor", "password": PASSWORD}, 409)
    data = await stranger.json("/api/session", PHONE)
    assert (data["setup"], data["user"]) == (False, None)
    users = (await radar.json("/api/users"))["users"]
    assert [u["name"] for u in users] == [ADMIN]


async def test_dois_cadastros_ao_mesmo_tempo(fresh):
    other = await fresh.another()
    found = await asyncio.gather(*(
        browser.status("POST", "/api/setup", json={"name": name, "password": PASSWORD})
        for browser, name in ((fresh, "primeiro"), (other, "segundo"))
    ))  # fmt: skip
    assert sorted(found) == [201, 409]


# --- entrar e sair ----------------------------------------------------------


async def test_entrar_e_sair(radar):
    browser = await radar.another()
    user = (await browser.login(ADMIN.upper(), PASSWORD))["user"]
    assert (user["name"], user["level"]) == (ADMIN, "admin")
    assert await browser.status("GET", "/api/users") == 200
    cookies = browser.cookies()
    await post(browser, "/api/logout", None, 204)
    assert await browser.status("GET", "/api/status") == 401
    # O cookie antigo não volta a valer, mesmo guardado por alguém.
    header = {"Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}
    thief = await radar.another()
    assert await thief.status("GET", "/api/status", headers=header) == 401
    await post(browser, "/api/logout", None, 204)
    assert await radar.status("GET", "/api/users") == 200  # a outra sessão continua


async def test_mesmo_texto_para_nome_ou_senha_errados(radar):
    browser = await radar.another()
    known = await browser.login(ADMIN, "senha-errada-1", expect=401)
    assert known["error"]
    assert await browser.login("ninguem", "senha-errada-1", expect=401) == known
    assert browser.cookies() == {}


async def test_conta_desativada_nao_entra(radar):
    await radar.person("bia", "pesquisa")
    url = f"/api/users/{await radar.user_id('bia')}"
    await radar.json(url, method="PATCH", json={"active": False}, expect=204)
    browser = await radar.another()
    data = await browser.login("bia", "senha-de-bia", expect=401)
    assert data == await browser.login("ninguem", "senha-de-bia", expect=401)
    await radar.json(url, method="PATCH", json={"active": True}, expect=204)
    await browser.login("bia", "senha-de-bia")


async def login_cookies(browser) -> list[str]:
    body = {"name": ADMIN, "password": PASSWORD}
    async with browser.request("POST", "/api/login", json=body) as response:
        assert response.status == 200
        return response.headers.getall("Set-Cookie")


@pytest.mark.parametrize("https", [False, True], ids=["http", "https"])
async def test_atributos_do_cookie(radar, monkeypatch, https):
    if https:
        monkeypatch.setattr(web.BaseRequest, "scheme", "https")
        monkeypatch.setattr(web.BaseRequest, "secure", True)
    [cookie] = await login_cookies(await radar.another())
    parts = [part.strip().lower() for part in cookie.split(";")]
    assert "httponly" in parts
    assert "samesite=strict" in parts
    assert "path=/" in parts
    assert ("secure" in parts) is https
    assert not any(part.startswith("domain=") for part in parts)


async def test_cada_entrada_cria_uma_sessao_nova(radar):
    """Uma sessão plantada no navegador da vítima não passa a valer."""
    [cookie] = await login_cookies(await radar.another())
    name, value = cookie.split(";")[0].split("=", 1)
    planted = {"Cookie": f"{name}={'a' * len(value)}"}
    browser = await radar.another()
    body = {"name": ADMIN, "password": PASSWORD}
    async with browser.request("POST", "/api/login", json=body, headers=planted) as response:
        assert response.status == 200
        assert "a" * len(value) not in response.headers["Set-Cookie"]
    assert await (await radar.another()).status("GET", "/api/status", headers=planted) == 401


BAD_BODIES = [
    b"", b"{", b"[]", b"null", b'"texto"', b"\xff\xfe", b"{}", b'{"name": "chefe"}',
    b'{"name": 5, "password": "senha-do-chefe-1"}',
    b'{"name": "chefe", "password": ["senha-do-chefe-1"]}',
    b'{"name": null, "password": null}',
    b'{"name": "chefe", "password": "senha-do-chefe-1", "level": "admin"}',
]  # fmt: skip


@pytest.mark.parametrize("body", BAD_BODIES, ids=repr)
async def test_corpo_invalido(radar, body):
    browser = await radar.another()
    async with browser.request("POST", "/api/login", data=body) as response:
        assert response.status == 400
        assert (await response.json())["error"]
    # O último exemplo é um cadastro bem formado, mas com um nome que já existe.
    for path, expected in (("/api/users", 409 if b"level" in body else 400), ("/api/password", 400)):
        async with radar.request("POST", path, data=body) as response:
            assert response.status == expected, path
    assert len((await radar.json("/api/users"))["users"]) == 1


async def test_login_de_fora_da_rede(browse, config):
    config.host = "0.0.0.0"
    radar = await browse(create_app(config, simulate=True))
    # Nem quem já entrou usa o radar pela internet.
    assert await radar.status("GET", "/api/status", OUTSIDE) == 403
    body = {"name": ADMIN, "password": PASSWORD}
    stranger = await radar.another()
    assert await stranger.status("POST", "/api/login", OUTSIDE, json=body) == 403
    assert await stranger.status("POST", "/api/login", host="evil.example", json=body) == 403
    assert stranger.cookies() == {}


# --- tentativas erradas -----------------------------------------------------


@pytest.mark.parametrize("name", [ADMIN, "ninguem"])
async def test_forca_bruta_em_um_nome(radar, name):
    """O bloqueio também não revela se o nome existe."""
    browser = await radar.another()
    body = {"name": name, "password": "senha-errada-1"}
    found = [await browser.status("POST", "/api/login", PHONE, json=body) for _ in range(5)]
    assert found == [401] * 5
    body["password"] = PASSWORD
    async with browser.request("POST", "/api/login", PHONE, json=body) as response:
        assert response.status == 429
        assert int(response.headers["Retry-After"]) >= 1
        assert (await response.json())["error"]
    assert await radar.status("GET", "/api/users") == 200  # quem já entrou continua


async def test_espera_crescente_e_nao_definitiva(browse, config, fake_time):
    radar = await browse(create_app(config, simulate=True))
    browser = await radar.another()
    waits = []
    for _ in range(80):
        body = {"name": ADMIN, "password": "senha-errada-1"}
        async with browser.request("POST", "/api/login", PHONE, json=body) as response:
            if response.status == 401:
                continue
            assert response.status == 429
            waits.append(int(response.headers["Retry-After"]))
        if len(waits) == 5:
            break
        fake_time.advance(waits[-1] + 1)
    assert len(waits) == 5
    assert waits == sorted(waits) and waits[-1] > waits[0]
    # Depois de esperar o que foi pedido, a senha certa entra.
    fake_time.advance(waits[-1] + 1)
    await browser.login(ADMIN, PASSWORD, PHONE)


async def test_forca_bruta_por_endereco(radar):
    browser = await radar.another()
    for i in range(20):
        body = {"name": f"nome{i}", "password": "senha-errada-1"}
        assert await browser.status("POST", "/api/login", PHONE, json=body) == 401
    await browser.login(ADMIN, PASSWORD, PHONE, expect=429)
    # Trocar um cabeçalho não muda o endereço contado.
    forged = {"X-Forwarded-For": "192.168.0.99", "Forwarded": "for=192.168.0.99"}
    body = {"name": ADMIN, "password": PASSWORD}
    assert await browser.status("POST", "/api/login", PHONE, json=body, headers=forged) == 429
    await browser.login(ADMIN, PASSWORD, "192.168.0.51")


async def test_calculo_da_senha_fora_do_laco_e_no_maximo_dois(radar, monkeypatch):
    active, peak, threads = 0, 0, set()
    lock = threading.Lock()
    original = hashlib.scrypt

    def slow(*args, **options):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            threads.add(threading.get_ident())
        try:
            time.sleep(0.05)
            return original(*args, **options)
        finally:
            with lock:
                active -= 1

    import sdr_airplane.accounts as module

    monkeypatch.setattr(hashlib, "scrypt", slow)
    if getattr(module, "scrypt", None) is original:
        monkeypatch.setattr(module, "scrypt", slow)
    browsers = [await radar.another() for _ in range(8)]
    found = await asyncio.gather(*(
        b.status("POST", "/api/login", json={"name": f"nome{i}", "password": "senha-errada"})
        for i, b in enumerate(browsers)
    ))  # fmt: skip
    assert set(found) == {401}
    assert peak == 2
    assert threading.get_ident() not in threads


# --- senha ------------------------------------------------------------------


async def test_trocar_a_senha_encerra_as_outras_sessoes(radar):
    other = await radar.another()
    await other.login(ADMIN, PASSWORD)
    for wrong in ("senha-errada-1", ""):
        body = {"current": wrong, "new": NEW}
        assert await radar.status("POST", "/api/password", json=body) in (400, 401, 403)
    assert await other.status("GET", "/api/status") == 200
    for bad in ("curta", "s" * 201):
        await post(radar, "/api/password", {"current": PASSWORD, "new": bad}, 400)
    await post(radar, "/api/password", {"current": PASSWORD, "new": NEW}, 204)
    assert await radar.status("GET", "/api/status") == 200
    assert await other.status("GET", "/api/status") == 401
    await other.login(ADMIN, PASSWORD, expect=401)
    await other.login(ADMIN, NEW)


# --- pessoas ----------------------------------------------------------------


async def test_cadastrar_e_listar(radar):
    created = await post(radar, "/api/users", person("Bia"), 201)
    users = (await radar.json("/api/users"))["users"]
    fields = {"id", "name", "level", "active", "must_change", "created_at", "last_login_at"}
    assert [u.keys() for u in users] == [fields] * 2  # nada além disso, como a senha
    bia = next(u for u in users if u["id"] == created["id"])
    assert (bia["name"], bia["level"], bia["active"], bia["must_change"]) == (
        "Bia", "pesquisa", True, True,
    )  # fmt: skip
    assert bia["created_at"] == pytest.approx(time.time(), abs=60)
    assert bia["last_login_at"] is None
    await (await radar.another()).login("bia", "provisoria-1")
    users = (await radar.json("/api/users"))["users"]
    bia = next(u for u in users if u["id"] == created["id"])
    assert bia["last_login_at"] == pytest.approx(time.time(), abs=60)
    for name in ("Bia", "BIA", ADMIN.upper()):
        await post(radar, "/api/users", person(name), 409)


@pytest.mark.parametrize(
    "change",
    [
        {"name": "a"}, {"name": "a" * 41}, {"name": "ana maria"}, {"name": "ana\n"},
        {"name": "<script>alert(1)</script>"}, {"name": None},
        {"level": "root"}, {"level": 3}, {"level": "ADMIN"}, {"level": None}, {"level": True},
        {"password": "curta"}, {"password": "s" * 201}, {"password": 1234567890},
        {"active": True}, {"id": 1},
    ],
    ids=str,
)  # fmt: skip
async def test_cadastro_invalido(radar, change):
    data = await post(radar, "/api/users", person() | change, 400)
    assert data["error"]
    assert len((await radar.json("/api/users"))["users"]) == 1


async def test_alteracao_invalida(radar):
    created = await post(radar, "/api/users", person(), 201)
    url = f"/api/users/{created['id']}"
    before = await radar.json("/api/users")
    for body in ({"level": "root"}, {"active": "não"}, {"active": 0}, {"password": "curta"},
                 {"must_change": False}, {"name": "outro"}, [], None,
                 {"level": "admin", "password": "curta"}):  # fmt: skip
        assert await radar.status("PATCH", url, json=body) == 400, body
    assert await radar.json("/api/users") == before
    assert await radar.status("PATCH", "/api/users/999999", json={"active": False}) == 404
    assert await radar.status("DELETE", "/api/users/999999") == 404


@pytest.mark.parametrize("action", ["nivel", "desativar", "senha", "excluir"])
async def test_mudar_a_conta_encerra_as_sessoes(radar, action):
    bia = await radar.person("bia", "pesquisa")
    url = f"/api/users/{await radar.user_id('bia')}"
    changes = {"nivel": {"level": "visualizacao"}, "desativar": {"active": False},
               "senha": {"password": "provisoria-2"}}  # fmt: skip
    if action == "excluir":
        assert await radar.status("DELETE", url) == 204
    else:
        assert await radar.status("PATCH", url, json=changes[action]) == 204
    assert await bia.status("GET", "/api/status") == 401
    if action == "senha":
        await bia.login("bia", "senha-de-bia", expect=401)
        assert (await bia.login("bia", "provisoria-2"))["user"]["must_change"] is True
    elif action == "nivel":
        assert (await bia.login("bia", "senha-de-bia"))["user"]["level"] == "visualizacao"
        assert await bia.status("GET", "/api/recordings") == 403
    elif action == "excluir":
        assert [u["name"] for u in (await radar.json("/api/users"))["users"]] == [ADMIN]
        # O nome fica livre, e a conta nova não herda nada.
        await post(radar, "/api/users", person(), 201)
        await bia.login("bia", "senha-de-bia", expect=401)


async def test_sempre_ha_um_admin(radar):
    url = f"/api/users/{await radar.user_id(ADMIN)}"
    assert await radar.status("PATCH", url, json={"level": "visualizacao"}) == 409
    assert await radar.status("PATCH", url, json={"active": False}) == 409
    assert await radar.status("DELETE", url) == 409
    # Um admin desativado não conta.
    await radar.person("bia", "admin")
    other = f"/api/users/{await radar.user_id('bia')}"
    assert await radar.status("PATCH", other, json={"active": False}) == 204
    assert await radar.status("DELETE", url) == 409
    [chief] = [u for u in (await radar.json("/api/users"))["users"] if u["name"] == ADMIN]
    assert (chief["level"], chief["active"]) == ("admin", True)


async def test_ninguem_se_rebaixa_nem_se_exclui(radar):
    await radar.person("bia", "admin")  # haveria outro admin
    url = f"/api/users/{await radar.user_id(ADMIN)}"
    assert await radar.status("PATCH", url, json={"level": "pesquisa"}) in (400, 403, 409)
    assert await radar.status("DELETE", url) in (400, 403, 409)
    assert (await radar.json("/api/session"))["user"]["level"] == "admin"


async def test_dois_admins_se_removem_ao_mesmo_tempo(radar):
    bia = await radar.person("bia", "admin")
    ids = [await radar.user_id(name) for name in (ADMIN, "bia")]
    await asyncio.gather(
        radar.status("DELETE", f"/api/users/{ids[1]}"),
        bia.status("DELETE", f"/api/users/{ids[0]}"),
    )
    alive = [b for b in (radar, bia) if (await b.json("/api/session"))["user"]]
    assert alive, "o sistema ficou sem admin"
    assert await alive[0].status("GET", "/api/users") == 200


# --- fluxo ao vivo ----------------------------------------------------------


@pytest.mark.parametrize("cause", ["sair", "nivel", "desativar", "excluir", "senha", "troca"])
async def test_sessao_encerrada_derruba_o_fluxo(radar, cause):
    bia = await radar.person("bia", "pesquisa")
    url = f"/api/users/{await radar.user_id('bia')}"
    async with bia.request("GET", "/api/events") as response:
        events = sse_events(response)
        await wait_event(events, "aircraft")
        if cause == "sair":
            await post(bia, "/api/logout", None, 204)
        elif cause == "excluir":
            assert await radar.status("DELETE", url) == 204
        elif cause == "troca":  # a própria pessoa troca a senha em outro aparelho
            other = await radar.another()
            await other.login("bia", "senha-de-bia")
            await post(other, "/api/password", {"current": "senha-de-bia", "new": NEW}, 204)
        else:
            change = {"nivel": {"level": "admin"}, "desativar": {"active": False},
                      "senha": {"password": "provisoria-2"}}[cause]  # fmt: skip
            assert await radar.status("PATCH", url, json=change) == 204
        async with asyncio.timeout(6):  # contrato: até 5 s
            async for _ in events:
                pass


async def test_fluxo_de_quem_continua_nao_cai(radar):
    bia = await radar.person("bia", "visualizacao")
    async with bia.request("GET", "/api/events") as response:
        events = sse_events(response)
        await wait_event(events, "aircraft")
        await post(radar, "/api/users", person("caio"), 201)
        await post(radar, "/api/logout", None, 204)
        for _ in range(3):
            await wait_event(events, "aircraft")


# --- registro de ações e sigilo ---------------------------------------------


async def test_registro_de_acoes(radar):
    async def entries(limit=100):
        return (await radar.json(f"/api/audit?limit={limit}"))["entries"]

    before = len(await entries())
    await radar.person("bia", "pesquisa")
    url = f"/api/users/{await radar.user_id('bia')}"
    assert await radar.status("PATCH", url, json={"level": "visualizacao"}) == 204
    assert await radar.status("DELETE", url) == 204
    found = await entries()
    assert all(e.keys() == {"ts", "user", "action", "detail"} for e in found)
    assert [e["ts"] for e in found] == sorted((e["ts"] for e in found), reverse=True)
    # Criar, entrar, mudar e excluir. Trocar a própria senha pode ou não constar.
    assert len(found) >= before + 4
    text = str(found).lower()
    assert "bia" in text and ADMIN in text
    assert len(await entries(2)) == 2


async def test_falhas_em_serie_ficam_no_registro(radar):
    before = (await radar.json("/api/audit?limit=100"))["entries"]
    browser = await radar.another()
    for _ in range(6):
        body = {"name": ADMIN, "password": "senha-errada-1"}
        await browser.status("POST", "/api/login", PHONE, json=body)
    after = (await radar.json("/api/audit?limit=100"))["entries"]
    assert len(after) > len(before)


@pytest.mark.parametrize("limit", ["0", "-1", "abc", "1e9", "99999999"])
async def test_limite_invalido_no_registro(radar, limit):
    assert await radar.status("GET", f"/api/audit?limit={limit}") in (200, 400)


async def test_registro_guarda_um_ano(browse, config, fake_time):
    start = fake_time()
    radar = await browse(create_app(config, simulate=True))
    await radar.person("antiga", "pesquisa")
    fake_time.advance(300 * DAY)
    await radar.login(ADMIN, PASSWORD)
    assert "antiga" in str(await radar.json("/api/audit?limit=100"))
    fake_time.advance(100 * DAY)
    await radar.client.close()
    radar = await browse(create_app(config, simulate=True))  # a limpeza pode ser só ao iniciar
    entries = (await radar.json("/api/audit?limit=100"))["entries"]
    assert entries
    assert min(e["ts"] for e in entries) >= start + 400 * DAY - 366 * DAY


async def test_nada_sensivel_nos_registros(browse, config, caplog, capfd):
    """Senhas, código e sessões não aparecem no log, no registro de ações nem no disco."""
    caplog.set_level(logging.DEBUG)
    fresh = await browse(create_app(config, simulate=True), login=False)
    code = setup_code(fresh)
    body = {"name": ADMIN, "password": PASSWORD}
    await post(fresh, "/api/setup", body | {"code": "AAAA-BBBB"}, 403, PHONE)
    await post(fresh, "/api/setup", body | {"code": code}, 201, PHONE)
    bia = await fresh.person("bia", "pesquisa")
    other = await fresh.another()
    for _ in range(6):
        await other.status("POST", "/api/login", json={"name": ADMIN, "password": "errada-secreta"})
    for bad in (b'{"name": "x", "password": "corpo-secreto', b'{"password": "corpo-secreto"}'):
        async with other.request("POST", "/api/login", data=bad) as response:
            assert "corpo-secreto" not in await response.text()
    url = f"/api/users/{await fresh.user_id('bia')}"
    tokens = [*fresh.cookies().values(), *bia.cookies().values()]
    assert await fresh.status("PATCH", url, json={"password": "provisoria-2"}) == 204
    audit = str(await fresh.json("/api/audit?limit=100"))
    await fresh.client.close()

    out, err = capfd.readouterr()
    shown = caplog.text + audit + out + err
    disk = b"".join(p.read_bytes() for p in config.data_dir.rglob("*") if p.is_file())
    secrets = [PASSWORD, "provisoria-bia", "senha-de-bia", "provisoria-2", "errada-secreta",
               "corpo-secreto", *tokens]  # fmt: skip
    assert len(tokens) >= 2
    for secret in secrets:
        assert secret not in shown, secret
        assert secret.encode() not in disk, secret
    assert code not in shown
    # O código tentado por engano também não é repetido.
    assert not re.search("AAAA-?BBBB", shown)
