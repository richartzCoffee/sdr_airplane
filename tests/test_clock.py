"""Hora sincronizada: sem ela, o programa não grava sozinho nem apaga."""

import inspect
import os
import sys

import pytest

from helpers import Module, wait_until
from sdr_airplane.config import Config
from sdr_airplane.server import create_app

clock = Module("clock")


@pytest.fixture(autouse=True)
def hora_certa():
    """Troca a de conftest.py: aqui a função real é usada."""


@pytest.fixture(autouse=True)
def restore_confirmation(monkeypatch):
    """A confirmação do admin vale para o processo: desfaz ao fim de cada teste."""
    module = sys.modules.get("sdr_airplane.clock")
    for name, value in list(vars(module).items()) if module else ():
        if not name.startswith("__") and not callable(value) and not inspect.ismodule(value):
            monkeypatch.setattr(module, name, value)


def programs(tmp_path, monkeypatch, *, synced: bool, chrony=False):
    """timedatectl e chronyc falsos, antes dos reais no PATH."""
    folder = tmp_path / "bin"
    folder.mkdir()
    word = "yes" if synced and not chrony else "no"
    timedatectl = folder / "timedatectl"
    timedatectl.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        f'  *--value*) echo {word};;\n'
        f'  *show*) echo "NTPSynchronized={word}";;\n'
        f'  *) echo "System clock synchronized: {word}";;\nesac\n'
    )
    chronyc = folder / "chronyc"
    leap = "Normal" if chrony and synced else "Not synchronised"
    stratum = 3 if chrony and synced else 0
    chronyc.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        f'  *-c*) echo "A,h,{stratum},0,0,0,0,0,0,0,0,0,0,{leap}";;\n'
        f'  *) echo "Stratum         : {stratum}"; echo "Leap status     : {leap}";;\nesac\n'
    )
    for file in (timedatectl, chronyc):
        file.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def test_marcador_do_timesyncd(tmp_path, monkeypatch):
    programs(tmp_path, monkeypatch, synced=False)
    marker = tmp_path / "synchronized"
    assert clock.clock_ok(marker=marker) is False
    marker.touch()
    assert clock.clock_ok(marker=marker) is True


def test_timedatectl(tmp_path, monkeypatch):
    programs(tmp_path, monkeypatch, synced=True)
    assert clock.clock_ok(marker=tmp_path / "nao-existe") is True


def test_sem_nenhum_programa(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert clock.clock_ok(marker=tmp_path / "nao-existe") is False


def without_marker(monkeypatch, tmp_path):
    """O marcador padrão fica em /run; aponta para um arquivo que não existe."""
    clock.clock_ok  # noqa: B018  importa o módulo
    parameter = inspect.signature(clock.clock_ok).parameters["marker"]
    missing = tmp_path / "nao-existe"
    if parameter.kind is parameter.KEYWORD_ONLY:
        monkeypatch.setitem(clock.clock_ok.__kwdefaults__, "marker", missing)
    else:
        monkeypatch.setattr(clock.clock_ok, "__defaults__", (missing,))


async def test_admin_confirma_a_hora(browse, tmp_path, monkeypatch):
    programs(tmp_path, monkeypatch, synced=False)
    without_marker(monkeypatch, tmp_path)
    config = Config(
        readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip
    radar = await browse(create_app(config, simulate=True))
    assert (await radar.json("/api/storage"))["clock_ok"] is False
    await radar.json("/api/settings", method="PATCH", json={"record_always": True})

    async def problem():
        return (await radar.json("/api/storage"))["problem"]

    assert "hora" in (await wait_until(problem, interval=0.2)).lower()
    assert (await radar.json("/api/status"))["recording"] is None
    await radar.json("/api/clock/confirm", method="POST", expect=204)
    assert (await radar.json("/api/storage"))["clock_ok"] is True

    async def recording():
        return (await radar.json("/api/status"))["recording"]

    assert await wait_until(recording, interval=0.2)
    assert (await radar.json("/api/storage"))["problem"] is None
