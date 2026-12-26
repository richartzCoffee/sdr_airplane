"""Quando um aviso é gerado: um por regra e passagem, sem revelar a posição da antena."""

import asyncio
import shutil
import sqlite3
import time

import pytest

from helpers import DAY, wait_until
from live import (  # noqa: F401
    KM, MINUTE, add, arrives, config, events, fast, now, raw, seen, sky, unread,
)  # fmt: skip
from sdr_airplane.enrich.service import EnrichmentService
from sdr_airplane.server import create_app
from sdr_airplane.web_base import RADAR

HELI, OTHER = "e4a001", "e4a002"
ANTENNA = (-23.5, -46.6)
FIELDS = {"id", "rule", "ts", "hex", "flight", "registration", "type", "kind", "agency", "alt_ft",
          "speed_kt", "track", "distance_km"}  # fmt: skip


def near(km: float) -> dict:
    """Posição a `km` quilômetros da antena."""
    return {"lat": ANTENNA[0] + km * KM, "lon": ANTENNA[1]}


# --- quais aeronaves --------------------------------------------------------


async def test_aviso_de_helicoptero(sky):
    admin = await sky.open()
    rule = await add(admin, kind="helicopter")
    sky.put(OTHER, category="A3")
    sky.put(HELI, category="A7", flight="PRABC", r="PR-ABC", t="H125", lat=None, lon=None)
    event = await arrives(admin, HELI)
    assert event.keys() == FIELDS
    assert event["ts"] == pytest.approx(sky.now(), abs=30)
    assert event == event | {
        "rule": rule, "hex": HELI, "flight": "PRABC", "registration": "PR-ABC", "type": "H125",
        "kind": "helicopter", "agency": None, "alt_ft": 1500, "speed_kt": 95.0, "track": 270.0,
        "distance_km": None,
    }  # fmt: skip
    await sky.settle()
    assert [e["hex"] for e in await events(admin)] == [HELI]


async def test_aviso_de_seguranca_publica(sky):
    admin = await sky.open()
    await add(admin, kind="agency")
    await admin.json(f"/api/identity/{HELI}", method="PUT", json={"agency": "police"}, expect=204)
    sky.put(HELI, category="A1")
    sky.put(OTHER, category="A7")  # helicóptero sem órgão público
    assert (await arrives(admin, HELI))["agency"] == "police"
    await sky.settle()
    assert [e["hex"] for e in await events(admin)] == [HELI]


@pytest.mark.parametrize(
    "match", ["PR-ABC", "prabc", "azu-7305", "AZU7305", "E4A001", "e4a001"]
)
async def test_aeronave_escolhida(sky, match):
    admin = await sky.open()
    await add(admin, kind="aircraft", match=match)
    sky.put(HELI, flight="AZU7305 ", r="PR-ABC")
    await arrives(admin, HELI)


async def test_o_codigo_da_regra_vale_inteiro(sky):
    """Pedaços e curingas não avisam sobre a aeronave errada."""
    admin = await sky.open()
    accepted = 0
    for match in ("PRAB", "RABC", "AZU730", "ZU7305", "E4A00", "PR%", "PR____", "%", "*", "AZU73050"):
        status = await admin.status("POST", "/api/alerts", json={"kind": "aircraft", "match": match})
        assert status in (201, 400), match
        accepted += status == 201
    assert accepted >= 5
    sky.put(HELI, flight="AZU7305", r="PR-ABC")
    sky.put(OTHER, flight=None)
    await sky.settle()
    assert await events(admin) == []


async def test_regra_desligada_ou_excluida(sky):
    admin = await sky.open()
    off, gone = [await add(admin, kind="helicopter") for _ in range(2)]
    on = await add(admin, kind="helicopter")
    await admin.json(f"/api/alerts/{off}", method="PATCH", json={"enabled": False}, expect=204)
    await admin.json(f"/api/alerts/{gone}", method="DELETE", expect=204)
    sky.put(HELI, category="A7")
    await sky.settle()
    assert [e["rule"] for e in await events(admin)] == [on]


async def test_identificacao_que_chega_depois(sky):
    """O indicativo e a classificação podem chegar bem depois da primeira mensagem."""
    admin = await sky.open()
    await add(admin, kind="helicopter")
    await add(admin, kind="agency")
    await add(admin, kind="aircraft", match="PRABC")
    sky.put(HELI, flight=None)
    sky.put(OTHER)
    await sky.settle()
    assert await events(admin) == []

    sky.put(HELI, flight="PRABC", category="A7")
    await admin.json(f"/api/identity/{OTHER}", method="PUT", json={"agency": "fire"}, expect=204)
    await arrives(admin, HELI, 2)
    assert (await arrives(admin, OTHER))["agency"] == "fire"


async def test_aviso_em_ate_cinco_segundos(browse, config, monkeypatch):
    """Sem encurtar as esperas do programa e sem página aberta."""
    from sdr_airplane.simulator import Simulator

    monkeypatch.setattr(Simulator, "step", lambda self, at: {"now": at, "messages": 1, "aircraft": []})
    admin = await browse(create_app(config, simulate=True))
    await add(admin, kind="helicopter")
    await asyncio.sleep(2)
    start = time.time()
    admin.app[RADAR].state.update({"now": start, "aircraft": [raw(HELI, category="A7")]})
    assert (await arrives(admin, HELI))["ts"] - start <= 5


# --- um por passagem --------------------------------------------------------


async def test_um_aviso_por_regra_e_pessoa(sky):
    admin = await sky.open()
    bia = await admin.person("bia", "pesquisa")
    rules = {await add(admin, kind="helicopter"), await add(admin, kind="aircraft", match=HELI)}
    hers = await add(bia, kind="helicopter")
    sky.put(HELI, category="A7")
    await sky.settle()
    sky.put(HELI, category="A7", alt_baro=2500, lat=-10.1)
    await sky.settle()
    found = await events(admin)
    assert (len(found), {e["rule"] for e in found}) == (2, rules)
    assert [e["rule"] for e in await events(bia)] == [hers]


async def test_so_repete_apos_trinta_minutos_sem_sinal(sky):
    admin = await sky.open()
    await add(admin, kind="helicopter")
    sky.put(HELI, category="A7")
    first = await arrives(admin, HELI)

    # Sumiu por 25 min, voltou com outro indicativo: a mesma passagem.
    sky.remove(HELI)
    sky.now.advance(25 * MINUTE)
    await sky.settle()
    sky.put(HELI, category="A7", flight="OUTRO1")
    await sky.settle()
    # O prazo conta do último sinal, não do primeiro aviso.
    for _ in range(3):
        sky.now.advance(20 * MINUTE)
        await sky.settle()
    assert await seen(admin, HELI) == [first]

    sky.remove(HELI)
    sky.now.advance(35 * MINUTE)
    await sky.settle()
    sky.put(HELI, category="A7")
    second = await arrives(admin, HELI, 2)
    assert second["id"] != first["id"] and second["ts"] > first["ts"] + 30 * MINUTE


@pytest.mark.parametrize("change", [45 * MINUTE, -45 * MINUTE, 2 * DAY, -2 * DAY])
async def test_acertar_a_hora_nao_repete_nem_cala_avisos(sky, change):
    """Só a hora do computador muda; o tempo decorrido, não."""
    admin = await sky.open()
    await add(admin, kind="helicopter")
    sky.put(HELI, category="A7")
    first = await arrives(admin, HELI)
    sky.now.set_clock(change)  # com a aeronave no ar
    await sky.settle()
    sky.now.set_clock(-change)
    await sky.settle()
    sky.now.set_clock(change)
    await sky.settle()
    assert await seen(admin, HELI) == [first]

    # Os 30 min sem sinal continuam a valer pelo tempo decorrido.
    sky.remove(HELI)
    sky.now.advance(35 * MINUTE)
    await sky.settle()
    sky.put(HELI, category="A7")
    await arrives(admin, HELI, 2)


async def test_reiniciar_nao_repete_o_aviso(sky):
    admin = await sky.open()
    rule = await add(admin, kind="helicopter")
    sky.put(HELI, category="A7")
    first = await arrives(admin, HELI)
    # Uma passagem longa: o último sinal fica bem depois do aviso.
    for _ in range(3):
        sky.now.advance(20 * MINUTE)
        await sky.settle()

    admin = await sky.reopen()
    assert [r["id"] for r in (await admin.json("/api/alerts"))["rules"]] == [rule]
    await sky.settle()
    assert await seen(admin, HELI) == [first]

    # Desligado por mais de 30 min: é outra passagem.
    await sky.close()
    sky.now.advance(35 * MINUTE)
    admin = await sky.open()
    await arrives(admin, HELI, 2)


async def test_queda_do_programa_nao_perde_nem_repete(sky, config, tmp_path):
    """Usa a cópia dos arquivos feita com o programa ainda aberto."""
    admin = await sky.open()
    await add(admin, kind="helicopter")
    sky.put(HELI, category="A7")
    first = await arrives(admin, HELI)
    await sky.settle()
    copy = tmp_path / "depois-da-queda"
    copy.mkdir()
    for path in config.data_dir.glob("*.sqlite"):
        source, target = sqlite3.connect(path), sqlite3.connect(copy / path.name)
        with target:
            source.backup(target)
        source.close()
        target.close()
    for path in config.data_dir.glob("*.json"):
        shutil.copy(path, copy)
    await sky.close()

    config.data_dir = copy
    admin = await sky.open()
    await sky.settle()
    assert await seen(admin, HELI) == [first]


# --- distância --------------------------------------------------------------


async def test_avisa_ao_entrar_no_raio(sky):
    admin = await sky.open()
    await sky.antenna(*ANTENNA)
    await add(admin, kind="helicopter", max_km=20)
    sky.put(OTHER, category="A7", lat=None, lon=None)  # sem posição: a distância é desconhecida
    sky.put(HELI, category="A7", **near(60))
    await sky.settle()
    sky.put(HELI, category="A7", **near(21))
    await sky.settle()
    assert await events(admin) == []

    sky.put(HELI, category="A7", **near(12))
    assert (await arrives(admin, HELI))["distance_km"] == pytest.approx(12, rel=0.02)
    for km in (60, 5):  # sair e voltar é a mesma passagem
        sky.put(HELI, category="A7", **near(km))
        await sky.settle()
    assert [e["hex"] for e in await events(admin)] == [HELI]


async def test_raio_perto_da_longitude_180(sky):
    admin = await sky.open()
    await sky.antenna(0.0, 179.95)
    await add(admin, kind="helicopter", max_km=20)
    sky.put(HELI, category="A7", lat=0.0, lon=-179.95)
    assert (await arrives(admin, HELI))["distance_km"] == pytest.approx(11.12, rel=0.02)


async def test_sem_antena_a_regra_com_raio_para(sky):
    """Apagar a posição não pode transformar "perto" em "qualquer lugar"."""
    admin = await sky.open()
    await sky.antenna(*ANTENNA)
    await add(admin, kind="helicopter", max_km=20)
    await sky.antenna(None, None)
    sky.put(HELI, category="A7", **near(5))
    await sky.settle()
    assert await events(admin) == []


async def test_distancia_so_aparece_para_o_admin(sky):
    admin = await sky.open()
    await sky.antenna(*ANTENNA)
    bia = await admin.person("bia", "pesquisa")
    for person in (admin, bia):
        await add(person, kind="helicopter")
    sky.put(HELI, category="A7", **near(12))
    assert (await arrives(admin, HELI))["distance_km"] == pytest.approx(12, rel=0.02)
    assert (await arrives(bia, HELI))["distance_km"] is None


async def test_quem_deixa_de_ser_admin_nao_recebe_mais_por_distancia(sky):
    admin = await sky.open()
    await sky.antenna(*ANTENNA)
    ana = await admin.person("ana", "admin")
    far = await add(ana, kind="helicopter", max_km=20)
    await add(ana, kind="aircraft", match=OTHER)
    sky.put(OTHER, **near(7))
    assert (await arrives(ana, OTHER))["distance_km"] == pytest.approx(7, rel=0.02)

    user = f"/api/users/{await admin.user_id('ana')}"
    await admin.json(user, method="PATCH", json={"level": "pesquisa"}, expect=204)
    await ana.login("ana", "senha-de-ana")
    # As distâncias já guardadas, com o trajeto gravado, também revelariam a antena.
    assert (await arrives(ana, OTHER))["distance_km"] is None
    sky.put(HELI, category="A7", **near(5))
    await sky.settle()
    assert await seen(ana, HELI) == []
    # Nem mudando a regra que já existia.
    for change in ({"max_km": 5}, {"max_km": 5, "enabled": True}):
        assert await ana.status("PATCH", f"/api/alerts/{far}", json=change) in (400, 403)


# --- pessoas ----------------------------------------------------------------


@pytest.mark.parametrize("how", ["desativada", "excluida"])
async def test_pessoa_fora_do_sistema_nao_gera_avisos(sky, how):
    admin = await sky.open()
    bia = await admin.person("bia", "pesquisa")
    await add(bia, kind="helicopter")
    sky.put(OTHER, category="A7")
    await arrives(bia, OTHER)
    url = f"/api/users/{await admin.user_id('bia')}"
    if how == "desativada":
        await admin.json(url, method="PATCH", json={"active": False}, expect=204)
    else:
        await admin.json(url, method="DELETE", expect=204)
    sky.put(HELI, category="A7")
    await sky.settle()
    if how == "desativada":
        sky.remove(HELI)
        sky.now.advance(2 * MINUTE)  # sai do ar antes de a pessoa voltar
        await sky.settle()
        await admin.json(url, method="PATCH", json={"active": True}, expect=204)
        await bia.login("bia", "senha-de-bia")
        assert len((await bia.json("/api/alerts"))["rules"]) == 1
        assert [e["hex"] for e in await events(bia)] == [OTHER]
    else:
        # Nada passa para quem for cadastrado depois, nem com o mesmo nome.
        for name in ("bia", "caio"):
            other = await admin.person(name, "pesquisa")
            assert (await other.json("/api/alerts"))["rules"] == []
            data = await other.json("/api/alerts/events")
            assert (data["events"], data["unread"]) == ([], 0)


# --- guarda -----------------------------------------------------------------


async def test_avisos_guardados_por_noventa_dias(sky):
    admin = await sky.open()
    await add(admin, kind="helicopter")
    sky.put(HELI, category="A7")
    first = await arrives(admin, HELI)
    sky.remove(HELI)
    await sky.close()

    sky.now.advance(89 * DAY)
    admin = await sky.open()
    await sky.settle()
    assert await events(admin) == [first]
    await sky.close()

    sky.now.advance(2 * DAY)
    admin = await sky.open()

    async def purged():
        data = await admin.json("/api/alerts/events")
        return data["events"] == [] and data["unread"] == 0

    await wait_until(purged, timeout=30, interval=0.1)
    assert len((await admin.json("/api/alerts"))["rules"]) == 1  # a regra não vence


async def test_ate_mil_avisos_por_pessoa(sky):
    """Descarta os mais antigos, e só os daquela pessoa."""
    admin = await sky.open()
    bia = await admin.person("bia", "pesquisa")
    await add(bia, kind="aircraft", match=HELI)
    sky.put(HELI)
    await arrives(bia, HELI)
    await add(admin, kind="helicopter")
    for i in range(1010):
        sky.put(f"e5{i:04x}", category="A7", lat=None, lon=None)
    await wait_until(lambda: unread(admin), timeout=30, interval=0.05)
    await sky.settle()
    sky.remove()
    sky.put(OTHER, category="A7")
    await sky.settle()

    async def limited():
        return await unread(admin) == 1000

    await wait_until(limited, timeout=30, interval=0.1)
    assert (await events(admin))[0]["hex"] == OTHER
    assert [e["hex"] for e in await events(bia)] == [HELI]


# --- simulação --------------------------------------------------------------


@pytest.fixture
def no_receiver(monkeypatch):
    """Modo real sem tocar no receptor USB nem nas bases públicas."""
    import sdr_airplane.radar as radar

    supervisor = radar.ReceiverSupervisor
    monkeypatch.setattr(
        radar, "ReceiverSupervisor", lambda config: supervisor(config, scan_fn=lambda: [], strings_fn=lambda: [])
    )

    async def nothing(self):
        pass

    monkeypatch.setattr(EnrichmentService, "start", nothing)


async def real_radar(sky, browse):
    """O mesmo helicóptero, agora de verdade."""
    admin = await browse(create_app(sky.config))
    state = admin.app[RADAR].state
    state.update({"now": time.time(), "aircraft": [raw(HELI, category="A7")]})
    return admin


async def test_simulacao_nao_esconde_o_aviso_real(sky, browse, no_receiver):
    admin = await sky.open()
    await add(admin, kind="helicopter")
    sky.put(HELI, category="A7")
    fake = await arrives(admin, HELI)
    await sky.close()
    admin = await real_radar(sky, browse)

    async def alerted():
        return [e for e in await seen(admin, HELI) if e["id"] != fake["id"]]

    assert len(await wait_until(alerted, timeout=30, interval=0.05)) == 1


async def test_aviso_simulado_nao_aparece_no_radar_real(sky, browse, no_receiver):
    admin = await sky.open()
    await add(admin, kind="helicopter")
    sky.put(OTHER, category="A7")
    await arrives(admin, OTHER)
    await sky.close()
    admin = await real_radar(sky, browse)
    await arrives(admin, HELI)
    data = await admin.json("/api/alerts/events")
    assert ([e["hex"] for e in data["events"]], data["unread"]) == ([HELI], 1)
