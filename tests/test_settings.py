"""Opções do admin. Um arquivo danificado nunca pode causar a exclusão de dados."""

import json
import math
from concurrent.futures import ThreadPoolExecutor

import pytest

from sdr_airplane.settings import Settings, Values


@pytest.fixture
def path(tmp_path):
    return tmp_path / "data" / "settings.json"


def test_padroes(path):
    values = Settings(path).values
    assert values == Values()
    assert (values.record_always, values.retention_days, values.min_free_gb) == (False, None, 1.0)
    assert (values.antenna_lat, values.antenna_lon) == (None, None)
    assert not path.exists()  # ler não grava


def test_alterar_e_reabrir(path):
    settings = Settings(path)
    changed = settings.update(record_always=True, retention_days=30)
    assert changed == settings.values
    settings.update(antenna_lat=-23.5, antenna_lon=-46.6, min_free_gb=2)
    again = Settings(path).values
    assert again == settings.values
    assert (again.record_always, again.retention_days, again.min_free_gb) == (True, 30, 2)
    assert (again.antenna_lat, again.antenna_lon) == (-23.5, -46.6)
    settings.update(retention_days=None)
    assert Settings(path).values.retention_days is None
    assert [f.name for f in path.parent.iterdir()] == [path.name]  # sem temporários


@pytest.mark.parametrize(
    "changes",
    [
        {"retention_days": 0}, {"retention_days": -1}, {"retention_days": 36501},
        {"retention_days": 1.5}, {"retention_days": "30"}, {"retention_days": True},
        {"record_always": 1}, {"record_always": None}, {"record_always": "true"},
        {"min_free_gb": 0}, {"min_free_gb": -1}, {"min_free_gb": math.nan},
        {"min_free_gb": math.inf}, {"min_free_gb": "1"}, {"min_free_gb": True},
        {"min_free_gb": None}, {"antenna_lat": 10}, {"antenna_lon": 10},
        {"antenna_lat": 91, "antenna_lon": 0}, {"antenna_lat": 0, "antenna_lon": -181},
        {"antenna_lat": math.nan, "antenna_lon": 0}, {"antenna_lat": "1", "antenna_lon": "1"},
        {"desconhecida": 1},
    ],
    ids=str,
)  # fmt: skip
def test_valor_invalido_nao_muda_nada(path, changes):
    settings = Settings(path)
    before = settings.update(retention_days=90)
    with pytest.raises(ValueError) as error:
        settings.update(**{"record_always": True} | changes)
    assert str(error.value)
    assert settings.values == before == Settings(path).values


@pytest.mark.parametrize("days", [1, 36500])
def test_limites_do_prazo(path, days):
    assert Settings(path).update(retention_days=days).retention_days == days


DAMAGED = {
    "vazio": b"",
    "cortado": b'{"record_always": true, "retention_days": 1',
    "binario": b"\xff\xfe\x00\x01",
    "nulo": b"null",
    "lista": b"[]",
    "texto": b'"retention_days"',
    "prazo-texto": b'{"retention_days": "1"}',
    "prazo-zero": b'{"retention_days": 0}',
    "prazo-negativo": b'{"retention_days": -5}',
    "prazo-booleano": b'{"retention_days": true}',
    "prazo-e-lixo": b'{"retention_days": 1, "min_free_gb": "x"}',
    "opcao-estranha": b'{"retention_days": 1, "outra": 2}',
}


@pytest.mark.parametrize("content", DAMAGED.values(), ids=DAMAGED)
def test_arquivo_danificado_guarda_para_sempre(path, content):
    path.parent.mkdir()
    path.write_bytes(content)
    assert Settings(path).values.retention_days is None


def test_arquivo_ilegivel_guarda_para_sempre(path):
    path.mkdir(parents=True)  # uma pasta no lugar do arquivo
    assert Settings(path).values.retention_days is None


def test_falha_ao_gravar_mantem_o_valor_anterior(path, monkeypatch):
    settings = Settings(path)
    before = settings.update(retention_days=90)

    def disk_full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("os.replace", disk_full)
    with pytest.raises(OSError):
        settings.update(retention_days=1)
    assert settings.values == before
    assert json.loads(path.read_text())["retention_days"] == 90
    assert [f.name for f in path.parent.iterdir()] == [path.name]


def test_alteracoes_simultaneas_nao_se_perdem(path):
    settings = Settings(path)
    with ThreadPoolExecutor(3) as pool:
        for i in range(1, 30):
            jobs = [
                pool.submit(settings.update, retention_days=i),
                pool.submit(settings.update, min_free_gb=float(i)),
                pool.submit(settings.update, record_always=bool(i % 2)),
            ]
            for job in jobs:
                job.result()
            values = Settings(path).values
            assert values == settings.values
            assert values == Values(bool(i % 2), i, float(i))
