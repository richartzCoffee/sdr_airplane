import asyncio
import json
import time

import pytest

from helpers import wait_until
from sdr_airplane.simulator import Simulator
from sdr_airplane.state import AircraftState

NOW = 1_798_200_031.0


def test_formato_do_readsb(tmp_path):
    data = Simulator(tmp_path).step(NOW)
    json.dumps(data)
    assert data["now"] == pytest.approx(NOW, abs=0.01)
    assert isinstance(data["messages"], int)
    hexes = [a["hex"] for a in data["aircraft"]]
    assert len(set(hexes)) == len(hexes)
    for a in data["aircraft"]:
        int(a["hex"].removeprefix("~"), 16)
        assert a["seen"] >= 0
        assert ("lat" in a) == ("lon" in a)


@pytest.mark.parametrize("count", [3, 8])
def test_quantidade(tmp_path, count):
    assert len(Simulator(tmp_path, count=count).step(NOW)["aircraft"]) == count


def test_sempre_ha_uma_sem_posicao_e_uma_no_solo(tmp_path):
    sim = Simulator(tmp_path)
    for i in range(30):
        aircraft = sim.step(NOW + i)["aircraft"]
        assert any(a.get("lat") is None for a in aircraft)
        assert any(a.get("alt_baro") == "ground" for a in aircraft)


def test_mesma_semente_mesmo_resultado(tmp_path):
    a, b = Simulator(tmp_path, seed=7), Simulator(tmp_path, seed=7)
    for i in range(5):
        assert a.step(NOW + i) == b.step(NOW + i)


def test_aeronaves_se_movem_perto_do_centro(tmp_path):
    sim = Simulator(tmp_path, center=(10.0, 20.0))

    def positions(data):
        return {a["hex"]: (a["lat"], a["lon"]) for a in data["aircraft"] if "lat" in a}

    first = positions(sim.step(NOW))
    data = None
    for i in range(1, 61):
        data = sim.step(NOW + i)
    last = positions(data)
    assert any(last[h] != first[h] for h in first.keys() & last.keys())
    for lat, lon in [*first.values(), *last.values()]:
        assert abs(lat - 10) < 5 and abs(lon - 20) < 5


def test_estado_le_o_simulador(tmp_path):
    sim, state = Simulator(tmp_path), AircraftState(tmp_path / "aircraft.json")
    for i in range(10):
        state.update(sim.step(NOW + i))
    aircraft = state.snapshot(NOW + 9)
    assert any(a.on_ground and a.alt_ft is None for a in aircraft)
    assert any(a.lat is None for a in aircraft)
    assert any(len(state.trail(a.hex)) > 1 for a in aircraft)


async def test_run_grava_de_forma_atomica(tmp_path):
    path = tmp_path / "aircraft.json"
    task = asyncio.create_task(Simulator(tmp_path).run(interval=0.02))
    try:
        await wait_until(path.exists)
        with path.open() as antigo:
            texto = antigo.read()
            primeiro = json.loads(texto)
            assert primeiro["now"] == pytest.approx(time.time(), abs=30)
            await wait_until(lambda: json.loads(path.read_text())["now"] > primeiro["now"])
            # Quem já tinha aberto o arquivo ainda lê a versão antiga inteira.
            antigo.seek(0)
            assert antigo.read() == texto
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
