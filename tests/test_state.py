import asyncio
import json
import time

import pytest

from helpers import FIXTURE, wait_until
from sdr_airplane.state import AircraftState

NOW = 1_798_200_031.0


def raw(*aircraft, now=NOW, messages=1000):
    return {"now": now, "messages": messages, "aircraft": list(aircraft)}


def plane(hex="e4f001", **fields):
    return {"hex": hex, "messages": 10, "seen": 0.0, "rssi": -20.0} | fields


def located(lat=-10.0, lon=-40.0, **fields):
    return plane(**{"lat": lat, "lon": lon, "seen_pos": 0.0, "alt_baro": 1000} | fields)


@pytest.fixture
def state(tmp_path):
    return AircraftState(tmp_path / "aircraft.json")


def one(state, now=NOW):
    [aircraft] = state.snapshot(now)
    return aircraft


def test_estado_inicial(state):
    assert state.snapshot(NOW) == []
    assert state.get("e4f001") is None
    assert state.trail("e4f001") == []
    assert state.last_message_at is None


def test_mapeia_o_exemplo_do_readsb(state):
    state.update(json.loads(FIXTURE.read_text()))
    solo, em_voo, sem_posicao = state.snapshot(NOW)
    assert [solo.hex, em_voo.hex, sem_posicao.hex] == ["e40002", "e4f001", "e4f002"]

    assert em_voo.flight == "AZU7305"
    assert (em_voo.lat, em_voo.lon) == (-10.0, -40.0)
    assert (em_voo.alt_ft, em_voo.on_ground) == (8275, False)
    assert (em_voo.speed_kt, em_voo.track, em_voo.vrate_fpm) == (262.2, 180.0, -900)
    assert (em_voo.squawk, em_voo.category) == ("3464", "A3")
    assert (em_voo.rssi, em_voo.messages) == (-24.3, 74)
    assert em_voo.seen_s == pytest.approx(0.4)
    assert em_voo.seen_pos_s == pytest.approx(0.6)
    assert em_voo.stale is False

    assert (solo.on_ground, solo.alt_ft) == (True, None)

    assert sem_posicao.flight is None
    assert (sem_posicao.lat, sem_posicao.lon, sem_posicao.seen_pos_s) == (None, None, None)
    assert (sem_posicao.track, sem_posicao.vrate_fpm, sem_posicao.squawk) == (None, None, None)


@pytest.mark.parametrize(
    ("campos", "altitude"),
    [
        ({"alt_baro": 1000, "alt_geom": 1200}, 1000),
        ({"alt_baro": 0, "alt_geom": 300}, 0),
        ({"alt_geom": 1200}, 1200),
        ({}, None),
    ],
)
def test_altitude(state, campos, altitude):
    state.update(raw(plane(**campos)))
    assert one(state).alt_ft == altitude
    assert one(state).on_ground is False


def test_no_solo_nao_usa_altitude_geometrica(state):
    state.update(raw(plane(alt_baro="ground", alt_geom=2500)))
    assert one(state).on_ground is True
    assert one(state).alt_ft is None


@pytest.mark.parametrize(
    ("campos", "razao"),
    [
        ({"baro_rate": -64, "geom_rate": 128}, -64),
        ({"baro_rate": 0, "geom_rate": 128}, 0),
        ({"geom_rate": 128}, 128),
        ({}, None),
    ],
)
def test_razao_de_subida(state, campos, razao):
    state.update(raw(plane(**campos)))
    assert one(state).vrate_fpm == razao


def test_hex_minusculo_e_prefixo_nao_icao(state):
    state.update(raw(plane("E4F001"), plane("~2A1b3c")))
    assert {a.hex for a in state.snapshot(NOW)} == {"e4f001", "~2a1b3c"}


def test_voo_em_branco_vira_none(state):
    state.update(raw(plane(flight="        ")))
    assert one(state).flight is None


@pytest.mark.parametrize(
    "ruim", [{"messages": 1, "seen": 0}, {"hex": 123}, {"hex": None}, None, "texto", 7, []]
)
def test_entrada_invalida_nao_derruba_as_demais(state, ruim):
    state.update(raw(plane("aaaaaa"), ruim, plane("bbbbbb")))
    assert [a.hex for a in state.snapshot(NOW)] == ["aaaaaa", "bbbbbb"]


@pytest.mark.parametrize(
    "campo", [{"lat": "x", "lon": "y"}, {"gs": "rapido"}, {"seen": "ontem"}, {"flight": 5}]
)
def test_campo_com_tipo_invalido_nao_derruba_as_demais(state, campo):
    state.update(raw(plane("aaaaaa"), plane("cccccc", **campo), plane("bbbbbb")))
    assert {"aaaaaa", "bbbbbb"} <= {a.hex for a in state.snapshot(NOW)}


def test_snapshot_soma_a_idade(state):
    state.update(raw(located(seen=0.4, seen_pos=0.6)))
    a = one(state, NOW + 10)
    assert a.seen_s == pytest.approx(10.4)
    assert a.seen_pos_s == pytest.approx(10.6)
    assert one(state, NOW).seen_s == pytest.approx(0.4)  # não acumula entre chamadas


def test_posicao_ausente_continua_ausente(state):
    state.update(raw(plane()))
    assert one(state, NOW + 10).seen_pos_s is None


def test_posicao_antiga_apos_15_s(state):
    state.update(raw(located(seen=0.0, seen_pos=0.6)))
    assert one(state, NOW + 14).stale is False
    assert one(state, NOW + 15).stale is True


def test_omite_apos_60_s_sem_mensagem(state):
    state.update(raw(plane(seen=0.4)))
    assert len(state.snapshot(NOW + 59)) == 1
    assert state.snapshot(NOW + 60) == []


def test_limites_configuraveis(tmp_path):
    state = AircraftState(tmp_path / "a.json", stale_after=2, drop_after=5)
    state.update(raw(located()))
    assert one(state, NOW + 1).stale is False
    assert one(state, NOW + 3).stale is True
    assert state.snapshot(NOW + 6) == []


def test_update_esquece_as_vencidas_e_o_rastro(state):
    state.update(raw(located(), located(hex="aaaaaa")))
    assert state.get("e4f001").hex == "e4f001"
    assert len(state.trail("e4f001")) == 1
    state.update(raw(located(hex="aaaaaa"), now=NOW + 100))
    assert state.get("e4f001") is None
    assert state.trail("e4f001") == []
    assert state.get("aaaaaa") is not None

    # Se voltar, o rastro começa de novo.
    state.update(raw(located(lat=-11.0), now=NOW + 101))
    assert [p.lat for p in state.trail("e4f001")] == [-11.0]


def test_hora_da_ultima_mensagem(state):
    state.update(raw(plane("aaaaaa", seen=3.0), plane("bbbbbb", seen=0.4)))
    assert state.last_message_at == pytest.approx(NOW - 0.4, abs=0.01)
    # Mesmo arquivo, e depois um arquivo novo sem mensagens novas: não avança.
    state.update(raw(plane("aaaaaa", seen=3.0), plane("bbbbbb", seen=0.4)))
    assert state.last_message_at == pytest.approx(NOW - 0.4, abs=0.01)
    state.update(raw(plane("aaaaaa", seen=8.0), plane("bbbbbb", seen=5.4), now=NOW + 5))
    assert state.last_message_at == pytest.approx(NOW - 0.4, abs=0.01)
    state.update(raw(plane("aaaaaa", seen=0.0), plane("bbbbbb", seen=6.4), now=NOW + 6))
    assert state.last_message_at == pytest.approx(NOW + 6, abs=0.01)


BACK = NOW - 7200  # a mesma leitura, depois de a hora do computador voltar 2 h


def test_hora_volta_e_a_aeronave_some(state):
    """Sem novas mensagens, ela sai no prazo normal, e não quando a hora alcançar a antiga."""
    state.update(raw(located()))
    state.update(raw(now=BACK + 1))
    assert one(state, BACK + 1).hex == "e4f001"
    state.update(raw(now=BACK + 50))
    assert one(state, BACK + 50).seen_s == pytest.approx(50, abs=2)
    assert state.snapshot(BACK + 65) == []  # também sem nova leitura
    state.update(raw(now=BACK + 65))
    assert state.snapshot(BACK + 65) == []
    assert state.get("e4f001") is None
    assert state.trail("e4f001") == []


def test_hora_volta_com_a_aeronave_no_ar(state):
    state.update(raw(located()))
    for second in range(1, 100, 7):
        now = BACK + second
        state.update(raw(located(lat=-10.0 - second / 1000), now=now))
        aircraft = one(state, now)
        assert (aircraft.seen_s, aircraft.seen_pos_s, aircraft.stale) == (0.0, 0.0, False)
        assert aircraft.lat == -10.0 - second / 1000


def test_hora_volta_e_a_ultima_mensagem_nao_fica_no_futuro(state):
    state.update(raw(located()))
    state.update(raw(now=BACK + 1))
    assert BACK - 5 <= state.last_message_at <= BACK + 1
    state.update(raw(located(seen=0.4), now=BACK + 10))
    assert state.last_message_at == pytest.approx(BACK + 9.6, abs=0.01)


@pytest.mark.parametrize("seconds", [1, 2])
def test_recuo_pequeno_nao_muda_nada(state, seconds):
    """Ajuste fino da hora, ou leituras fora de ordem."""
    state.update(raw(located()))
    state.update(raw(now=NOW - seconds))
    assert state.last_message_at == NOW
    assert one(state, NOW - seconds).seen_s == 0
    assert one(state, NOW + 55).seen_s == pytest.approx(55)
    assert state.snapshot(NOW + 61) == []


def test_rastro_so_cresce_quando_a_posicao_muda(state):
    state.update(raw(located(-10.0, -40.0, alt_baro=1000)))
    state.update(raw(located(-10.0, -40.0, alt_baro=1100, seen_pos=1.0), now=NOW + 1))
    state.update(raw(located(-10.1, -40.0, alt_baro=1200), now=NOW + 2))
    state.update(raw(plane(), now=NOW + 3))  # sem posição
    trail = state.trail("e4f001")
    assert [(p.lat, p.lon) for p in trail] == [(-10.0, -40.0), (-10.1, -40.0)]
    assert trail[1].alt_ft == 1200
    assert trail[0].ts == pytest.approx(NOW, abs=0.01)
    assert trail[1].ts == pytest.approx(NOW + 2, abs=0.01)


def test_rastro_tem_limite_e_guarda_os_mais_recentes(tmp_path):
    state = AircraftState(tmp_path / "a.json", trail_max=3)
    for i in range(6):
        state.update(raw(located(lat=float(i)), now=NOW + i))
    assert [p.lat for p in state.trail("e4f001")] == [3.0, 4.0, 5.0]


async def test_run_tolera_arquivo_ausente_parcial_e_se_recupera(tmp_path):
    path = tmp_path / "aircraft.json"
    state = AircraftState(path)
    task = asyncio.create_task(state.run(interval=0.01))

    def gravar(texto):
        temp = tmp_path / "novo"
        temp.write_text(texto)
        temp.replace(path)

    async def ciclos():
        await asyncio.sleep(0.1)  # tempo para o laço ler o arquivo; não é condição de sucesso
        assert not task.done()

    try:
        await ciclos()  # ausente
        for ruim in ("", '{"now": 1, "aircr'):
            gravar(ruim)
            await ciclos()
        gravar(json.dumps(raw(plane("aaaaaa"), now=time.time())))
        await wait_until(lambda: state.get("aaaaaa"))
        gravar('{"now": 1, "aircr')
        await ciclos()
        assert state.get("aaaaaa") is not None  # mantém o último estado válido
        path.unlink()
        await ciclos()
        gravar(json.dumps(raw(plane("bbbbbb"), now=time.time())))
        await wait_until(lambda: state.get("bbbbbb"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
