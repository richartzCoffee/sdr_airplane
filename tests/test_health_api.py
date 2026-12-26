"""Rotas do painel do receptor: quem vê o quê, reinício e relatório sem dados de pessoas."""

import asyncio
import re

import pytest

from helpers import PASSWORD, wait_until
from sdr_airplane.models import ReceiverStatus
from sdr_airplane.server import create_app
from station import FAULT, URL, computer, config, disk, fast, now, station  # noqa: F401
from test_receiver import status_is

RESTART, REPORT = "/api/receiver/restart", "/api/health/report"


@pytest.mark.parametrize("level", ["visualizacao", "pesquisa"])
async def test_quem_nao_e_admin_ve_so_o_resumo(station, level):
    station.readsb.mode("sai:defeito inventado xk27")
    admin = await station.open()
    bia = await admin.person("bia", level)
    await station.item("decoder")
    data = await bia.json(URL)
    assert data.keys() == {"level", "summary"}
    assert data["level"] in FAULT
    assert data["summary"] and "xk27" not in data["summary"]
    assert (await bia.json(f"{URL}?items=1&failures=1")).keys() == {"level", "summary"}
    for method, path in (("POST", RESTART), ("GET", REPORT)):
        async with bia.request(method, path) as response:
            assert response.status == 403
            assert "xk27" not in await response.text()


async def test_responde_desde_o_inicio(browse, config):
    """O navegador consulta assim que a página abre, talvez antes da primeira coleta."""
    admin = await browse(create_app(config, simulate=True))
    data = await admin.json(URL)
    assert data["level"] in ("ok", "warning", "error") and data["summary"]
    assert isinstance(data["items"], list) and isinstance(data["failures"], list)


async def test_reiniciar_o_receptor(station):
    admin = await station.open()
    receiving = status_is(station.supervisor, ReceiverStatus.RECEIVING)
    await wait_until(receiving, 30)
    [old] = station.readsb.running()
    # Dois cliques, ou dois admins, ao mesmo tempo.
    found = await asyncio.gather(*(admin.status("POST", RESTART) for _ in range(3)))
    assert sorted(found) == [202, 429, 429]
    await wait_until(lambda: old not in station.readsb.running() and station.readsb.running(), 30)
    await wait_until(receiving, 30)
    assert len(station.readsb.running()) == 1
    assert len(station.readsb.events("sigint")) == 1
    assert (await admin.json(RESTART, method="POST", expect=429))["error"]

    station.now.advance(11)

    async def again():
        return await admin.status("POST", RESTART) == 202

    await wait_until(again, timeout=30, interval=0.5)
    entries = (await admin.json("/api/audit"))["entries"]
    assert any(re.search("receptor|reinici", f"{e['action']} {e['detail']}", re.I) for e in entries)


async def test_reinicio_na_simulacao(browse, config):
    admin = await browse(create_app(config, simulate=True))
    for _ in range(2):
        assert (await admin.json(RESTART, method="POST", expect=409))["error"]
    assert (await admin.json("/api/status"))["receiver"]["status"] == "recebendo"


async def private(admin, bia) -> None:
    """Baixa o relatório e procura o que não pode estar nele."""
    async with admin.request("GET", REPORT) as response:
        assert response.status == 200
        assert response.content_type == "text/plain"
        assert "attachment" in response.headers["Content-Disposition"]
        text = await response.text()
    assert len(text) > 100
    secrets = {
        "nome": r"beatriz|\bchefe\b", "senha": f"{PASSWORD}|senha-de-|senha-errada|provisoria-",
        "endereço": r"192[.\-]168|\b(?!0\.0\.0\.0|127\.)\d{1,3}(\.\d{1,3}){3}\b", "antena": r"61[.,]72|38[.,]95",
        "aeronave": r"17[.,]12|57[.,]65",
        "sessão": "|".join(map(re.escape, [*admin.cookies().values(), *bia.cookies().values()])),
    }  # fmt: skip
    for name, pattern in secrets.items():
        assert not re.search(pattern, text, re.I), (name, text)


async def test_relatorio_sem_dados_de_pessoas_nem_posicoes(station):
    # O erro do decodificador também pode trazer endereço e posição.
    station.readsb.mode("sai:erro xk27 em 192.168.0.77 --lat -61.7283945 --lon=-38.9516273")
    admin = await station.open()
    antenna = {"antenna_lat": -61.7283945, "antenna_lon": -38.9516273}
    await admin.json("/api/settings", method="PATCH", json=antenna)
    bia = await admin.person("beatriz-ficticia", "pesquisa")
    for _ in range(3):
        await (await admin.another()).login("beatriz-ficticia", "senha-errada-1", "192.168.0.77", 401)

    async def reported():
        return "xk27" in (await station.item("decoder"))["text"]

    await wait_until(reported, 45, 0.05)
    await private(admin, bia)
    station.readsb.mode("ok")
    await wait_until(status_is(station.supervisor, ReceiverStatus.RECEIVING), 30)
    async with admin.request("GET", "/api/events") as response:  # há uma aeronave com posição
        async with asyncio.timeout(30):
            async for line in response.content:
                if b"-17.123456" in line:
                    break
    await station.settle()

    await private(admin, bia)


async def test_relatorio_na_simulacao_e_com_fontes_ausentes(computer, browse, config, fast):
    computer.clear()
    admin = await browse(create_app(config, simulate=True))
    async with admin.request("GET", REPORT) as response:
        assert response.status == 200 and await response.text()
