"""Rotas dos alertas: validação, limites e separação entre pessoas."""

import asyncio

import pytest

from live import add, arrives, config, events, fast, now, sky, unread  # noqa: F401
from helpers import wait_until

HELI, OTHER = "e4a001", "e4a002"
URL = "/api/alerts"


async def rules(browser) -> list[dict]:
    return (await browser.json(URL))["rules"]


async def test_criar_mudar_e_excluir(sky):
    admin = await sky.open()
    assert await admin.json(URL) == {"rules": [], "antenna": False}
    assert await admin.json(f"{URL}/events") == {"events": [], "unread": 0}
    first = await add(admin, kind="aircraft", match="PR-ABC")
    second = await add(admin, kind="agency")
    found = {r["id"]: r for r in await rules(admin)}
    assert found.keys() == {first, second}
    assert found[first].keys() == {"id", "kind", "match", "max_km", "enabled", "paused"}
    assert found[first]["match"].replace("-", "").upper() == "PRABC"
    assert found[second] == {
        "id": second, "kind": "agency", "match": None, "max_km": None, "enabled": True, "paused": None,
    }  # fmt: skip
    assert found[first]["paused"] is None

    change = {"match": "PS-XYZ", "enabled": False}
    await admin.json(f"{URL}/{first}", method="PATCH", json=change, expect=204)
    changed = {r["id"]: r for r in await rules(admin)}
    assert changed[first]["match"].replace("-", "").upper() == "PSXYZ"
    assert changed[first]["enabled"] is False
    assert changed[second] == found[second]

    await admin.json(f"{URL}/{first}", method="DELETE", expect=204)
    assert [r["id"] for r in await rules(admin)] == [second]
    for method, body in (("DELETE", None), ("PATCH", {"enabled": True})):
        assert await admin.status(method, f"{URL}/{first}", json=body) == 404


BAD = [
    [], None, "texto", {}, {"kind": "balloon"}, {"kind": None}, {"kind": ["helicopter"]},
    {"kind": "aircraft"}, {"kind": "aircraft", "match": ""}, {"kind": "aircraft", "match": " - "},
    {"kind": "aircraft", "match": 123}, {"kind": "aircraft", "match": "A" * 5000},
    {"kind": "helicopter", "desconhecido": 1}, {"kind": "helicopter", "id": 7},
    {"kind": "helicopter", "max_km": 0}, {"kind": "helicopter", "max_km": -5},
    {"kind": "helicopter", "max_km": "5"}, {"kind": "helicopter", "max_km": True},
    {"kind": "helicopter", "max_km": []},
]  # fmt: skip


async def test_pedido_invalido(sky):
    admin = await sky.open()
    await sky.antenna(-23.5, -46.6)
    for body in BAD:
        data = await add(admin, expect=400, **body) if isinstance(body, dict) else await admin.json(
            URL, method="POST", json=body, expect=400
        )  # fmt: skip
        assert data["error"], body
    for text in ("{", "", '{"kind": "helicopter", "max_km": NaN}', '{"kind": "helicopter", "max_km": 1e999}'):
        assert await admin.status("POST", URL, data=text) == 400, text
    assert await rules(admin) == []

    rule = await add(admin, kind="aircraft", match=HELI)
    before = await rules(admin)
    for body in ([], {"kind": "helicopter"}, {"enabled": "sim"}, {"enabled": None}, {"match": ""},
                 {"match": 5}, {"max_km": 0}, {"max_km": "5"}, {"desconhecido": 1},
                 {"enabled": False, "desconhecido": 1}):  # fmt: skip
        assert await admin.status("PATCH", f"{URL}/{rule}", json=body) == 400, body
    assert await rules(admin) == before
    for path in ("abc", "-1", "0", "1.5", "9" * 40):
        assert await admin.status("DELETE", f"{URL}/{path}") in (400, 404, 405), path


async def test_ate_cinquenta_regras_por_pessoa(sky):
    admin = await sky.open()
    bia = await admin.person("bia", "pesquisa")
    for i in range(45):
        await add(bia, kind="aircraft", match=f"PR{i:04d}")
    # Pedidos ao mesmo tempo não passam do limite.
    body = {"kind": "helicopter"}
    found = await asyncio.gather(*(bia.status("POST", URL, json=body) for _ in range(12)))
    assert sorted(found) == [201] * 5 + [409] * 7
    assert (await add(bia, expect=409, **body))["error"]
    assert len(await rules(bia)) == 50
    await add(admin, **body)  # o limite é de cada um
    await bia.json(f"{URL}/{(await rules(bia))[0]['id']}", method="DELETE", expect=204)
    await add(bia, **body)


async def test_regras_e_avisos_sao_de_cada_pessoa(sky):
    """Nem o admin vê ou muda os alertas dos outros."""
    admin = await sky.open()
    bia, caio = [await admin.person(name, "pesquisa") for name in ("bia", "caio")]
    rule = await add(bia, kind="aircraft", match=HELI)
    sky.put(HELI)
    event = await arrives(bia, HELI)
    before = await rules(bia)
    for other in (caio, admin):
        assert await rules(other) == []
        assert await other.json(f"{URL}/events") == {"events": [], "unread": 0}
        for query in ("?after=0", f"?after={event['id'] - 1}", "?limit=200"):
            assert await events(other, query) == []
        assert await other.status("PATCH", f"{URL}/{rule}", json={"enabled": False}) == 404
        assert await other.status("DELETE", f"{URL}/{rule}") == 404
        assert await other.status("POST", f"{URL}/read", json={"until": event["id"]}) == 204
    assert await rules(bia) == before
    assert await unread(bia) == 1


async def test_distancia_so_com_admin_e_antena(sky):
    admin = await sky.open()
    bia = await admin.person("bia", "pesquisa")
    near = {"kind": "helicopter", "max_km": 20}
    assert await admin.status("POST", URL, json=near) in (400, 409)
    before = await bia.request("POST", URL, json=near)
    assert before.status in (400, 403)

    await sky.antenna(-23.5, -46.6)
    assert (await admin.json(URL))["antenna"] is True
    after = await bia.request("POST", URL, json=near)
    assert after.status in (400, 403)
    assert await rules(bia) == []
    own = await add(bia, kind="helicopter")
    assert await bia.status("PATCH", f"{URL}/{own}", json={"max_km": 20}) in (400, 403)
    assert (await rules(bia))[0]["max_km"] is None

    rule = await add(admin, **near)
    assert (await rules(admin))[0]["max_km"] == 20
    await admin.json(f"{URL}/{rule}", method="PATCH", json={"max_km": 7.5}, expect=204)
    assert (await rules(admin))[0]["max_km"] == 7.5
    await admin.json(f"{URL}/{rule}", method="PATCH", json={"max_km": None}, expect=204)
    assert (await rules(admin))[0]["max_km"] is None


async def test_regra_com_raio_parada_diz_o_motivo(sky):
    admin = await sky.open()
    await sky.antenna(-23.5, -46.6)
    ana = await admin.person("ana", "admin")
    ranged = await add(ana, kind="helicopter", max_km=20)
    plain = await add(ana, kind="helicopter")

    async def state():
        found = {r["id"]: r for r in await rules(ana)}
        assert (found[plain]["max_km"], found[plain]["paused"]) == (None, None)
        assert found[ranged]["enabled"] is True  # parada não é desligada
        return found[ranged]["max_km"], found[ranged]["paused"]

    async def level(name):
        user = f"/api/users/{await admin.user_id('ana')}"
        await admin.json(user, method="PATCH", json={"level": name}, expect=204)
        await ana.login("ana", "senha-de-ana")

    assert await state() == (20, None)
    await sky.antenna(None, None)
    assert await state() == (20, "antenna")
    await level("pesquisa")
    assert await state() == (None, "level")  # sem o raio, que é só do admin
    await sky.antenna(-23.5, -46.6)
    assert await state() == (None, "level")
    await level("admin")
    assert await state() == (20, None)  # nada se perdeu


@pytest.fixture
async def three(sky):
    """(admin, ids do mais novo para o mais antigo): três avisos, um por vez."""
    admin = await sky.open()
    await add(admin, kind="helicopter")
    ids = []
    for i in range(1, 4):
        sky.put(f"e4a00{i}", category="A7")
        ids.insert(0, (await arrives(admin, f"e4a00{i}"))["id"])
    return admin, ids


async def test_ordem_e_paginas(three):
    admin, ids = three
    assert ids == sorted(set(ids), reverse=True)

    async def listed(query):
        return [e["id"] for e in await events(admin, query)]

    assert await listed("") == ids
    assert await listed(f"?after={ids[2]}") == ids[:2]
    assert await listed(f"?after={ids[0]}") == []
    assert await listed("?after=0&limit=2") == ids[:2]
    for query in ("limit=0", "limit=-1", "limit=abc", "limit=1.5", "after=abc", "after=nan"):
        assert await admin.status("GET", f"{URL}/events?{query}") == 400, query
    for query in ("limit=" + "9" * 40, "after=" + "9" * 40):
        assert await admin.status("GET", f"{URL}/events?{query}") in (200, 400), query


async def test_lidos(sky, three):
    admin, ids = three
    assert await unread(admin) == 3

    async def read(until, expect=204):
        await admin.json(f"{URL}/read", method="POST", json={"until": until}, expect=expect)

    await read(ids[1])
    assert await unread(admin) == 1
    # `unread` é o total, não só os da página pedida.
    assert (await admin.json(f"{URL}/events?after={ids[0]}"))["unread"] == 1
    await read(ids[2])  # um pedido atrasado não desfaz a leitura
    assert await unread(admin) == 1
    await read(ids[0])
    assert await unread(admin) == 0
    assert [e["id"] for e in await events(admin)] == ids  # continuam no histórico
    for body in ({}, [], {"until": "1"}, {"until": None}, {"until": True}, {"until": 1.5},
                 {"until": ids[0], "outro": 1}):  # fmt: skip
        assert await admin.status("POST", f"{URL}/read", json=body) == 400, body

    admin = await sky.reopen()
    assert await unread(admin) == 0


async def test_marcar_como_lido_nao_engole_avisos_futuros(sky, three):
    admin, ids = three
    for until in (ids[0] + 1000, 10**30):
        assert await admin.status("POST", f"{URL}/read", json={"until": until}) in (204, 400)
    sky.put("e4a009", category="A7")
    await arrives(admin, "e4a009")
    assert await unread(admin) >= 1


async def test_nivel_visualizacao_nao_tem_alertas(sky):
    admin = await sky.open()
    await sky.antenna(-23.5, -46.6)
    bia = await admin.person("bia", "pesquisa")
    await add(bia, kind="helicopter")
    user = f"/api/users/{await admin.user_id('bia')}"
    await admin.json(user, method="PATCH", json={"level": "visualizacao"}, expect=204)
    await bia.login("bia", "senha-de-bia")
    for method, path in (("GET", ""), ("POST", ""), ("GET", "/events"), ("POST", "/read")):
        assert await bia.status(method, URL + path, json={} if method == "POST" else None) == 403


async def test_posicao_da_antena_nao_aparece(sky):
    admin = await sky.open()
    bia = await admin.person("bia", "pesquisa")
    await sky.antenna(-61.7283945, -38.9516273)
    await add(bia, kind="helicopter")
    sky.put(HELI, category="A7", lat=-61.7, lon=-38.9)
    await arrives(bia, HELI)
    near = {"kind": "helicopter", "max_km": 3}
    for method, path, body in (
        ("GET", "", None), ("GET", "/events", None), ("POST", "", near), ("POST", "", {}),
    ):  # fmt: skip
        async with bia.request(method, URL + path, json=body) as response:
            text = await response.text()
        assert "61.72" not in text and "38.95" not in text, (method, path)


async def test_texto_do_radio_e_devolvido_como_dado(sky):
    """A página trata o texto como hostil; a API não pode falhar nem interpretá-lo."""
    admin = await sky.open()
    await add(admin, kind="helicopter")
    flight = "';--<b>\u202e"
    sky.put(HELI, category="A7", flight=flight, t="<img>")
    event = await arrives(admin, HELI)
    assert (event["flight"], event["type"]) == (flight, "<img>")

    async def answered():
        return (await admin.request("GET", f"{URL}/events")).content_type

    assert await wait_until(answered) == "application/json"
