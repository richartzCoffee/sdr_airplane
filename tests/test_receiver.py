"""Supervisor contra um readsb falso: um script criado em tmp_path."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from helpers import wait_until
from sdr_airplane.config import Config
from sdr_airplane.detector import Dongle
from sdr_airplane.models import ReceiverStatus
from sdr_airplane.receiver import ReceiverSupervisor

# Modos (relidos a cada ciclo): ok, parado, mudo, teimoso, ruidoso, ou "sai:<texto>".
SCRIPT = """#!{python} -S
import json, os, signal, sys, time
base = {base!r}
def mode():
    with open(base + "/modo") as f:
        return f.read()
def log(kind, **extra):
    with open(base + "/log", "a") as f:
        f.write(json.dumps(dict(kind=kind, pid=os.getpid(), t=time.monotonic(), **extra)) + "\\n")
args = sys.argv[1:]
out = "."
for i, a in enumerate(args):
    if a == "--write-json":
        out = args[i + 1]
    elif a.startswith("--write-json="):
        out = a.split("=", 1)[1]
target = os.path.join(out, "aircraft.json")
def on_sigint(*_):
    log("sigint")
    if mode() != "teimoso":
        os._exit(0)
signal.signal(signal.SIGINT, on_sigint)
log("inicio", args=args, json_antigo=os.path.exists(target))
m = mode()
if m.startswith("sai:"):
    sys.stderr.write(m[4:] + "\\n")
    sys.exit(1)
if m == "ruidoso":
    for _ in range(5000):
        sys.stderr.write("x" * 99 + "\\n")
    sys.stderr.flush()
parent, limit, messages = os.getppid(), time.monotonic() + 60, 0
while time.monotonic() < limit and os.getppid() == parent:
    m = mode()
    if m != "mudo":
        messages += m != "parado"
        with open(target + ".falso", "w") as f:
            json.dump(dict(now=time.time(), messages=messages, aircraft=[]), f)
        os.replace(target + ".falso", target)
    time.sleep(0.03)
"""


def alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat.rpartition(")")[2].split()[0] not in ("Z", "X")


class FakeReadsb:
    def __init__(self, base: Path):
        self.base = base
        self.path = base / "readsb-falso"
        self.mode("ok")

    def install(self):
        temp = self.base / "novo"
        temp.write_text(SCRIPT.format(python=sys.executable, base=str(self.base)))
        temp.chmod(0o755)
        temp.rename(self.path)
        return self

    def mode(self, text: str):
        temp = self.base / "modo.novo"
        temp.write_text(text)
        temp.rename(self.base / "modo")

    def events(self, kind: str) -> list[dict]:
        try:
            text = (self.base / "log").read_text()
        except FileNotFoundError:
            return []
        lines = [json.loads(x) for x in text.splitlines(keepends=True) if x.endswith("\n")]
        return [x for x in lines if x["kind"] == kind]

    @property
    def starts(self) -> list[dict]:
        return self.events("inicio")

    def running(self) -> list[int]:
        return [e["pid"] for e in self.starts if alive(e["pid"])]


def dongle(dev=4, serial="00000001"):
    return Dongle(
        Path(f"/sys/1-{dev}"), "0bda", "2838", "RTLSDRBlog", "Blog V4", serial, 1, dev
    )


def strings(d):
    return (d.manufacturer, d.product, d.serial)


@pytest.fixture
def readsb(tmp_path):
    base = tmp_path / "falso"
    base.mkdir()
    fake = FakeReadsb(base).install()
    yield fake
    for pid in fake.running():
        os.kill(pid, signal.SIGKILL)


@pytest.fixture
async def start(tmp_path, readsb):
    """Inicia supervisores e garante o encerramento deles."""
    running = []

    def _start(dongles, usb_strings=None, settings=None, **options):
        runtime = tmp_path / "run"
        runtime.mkdir(exist_ok=True)
        config = Config(
            runtime_dir=runtime, data_dir=tmp_path / "data", readsb_path=str(readsb.path),
            **(settings or {}),
        )  # fmt: skip
        names = [strings(d) for d in dongles] if usb_strings is None else usb_strings
        options = {
            "poll_interval": 0.02, "backoff_initial": 0.05, "backoff_max": 0.2,
            "no_signal_after": 30.0,
        } | options  # fmt: skip
        sup = ReceiverSupervisor(
            config, scan_fn=lambda: list(dongles), strings_fn=lambda: list(names), **options
        )
        task = asyncio.create_task(sup.run())
        running.append((sup, task))
        return sup, task

    yield _start
    for sup, task in running:
        await sup.stop()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def status_is(sup, status):
    return lambda: sup.status == status


async def test_comando_do_readsb(start, readsb, tmp_path):
    start([dongle()])
    [event, *_] = await wait_until(lambda: readsb.starts)
    args = [part for a in event["args"] for part in a.split("=", 1)]
    options = {
        "--device-type": "rtlsdr", "--device": "0",
        "--write-json": str(tmp_path / "run"), "--write-json-every": "1",
    }  # fmt: skip
    for name, value in options.items():
        assert args[args.index(name) + 1] == value
    assert "--quiet" in args
    assert "--gain=49.6" in event["args"]
    assert not [a for a in args if a.startswith("--net")]


@pytest.mark.parametrize("gain", ["32.8", "-10"])
async def test_ganho_vem_da_configuracao(start, readsb, gain):
    start([dongle()], settings={"gain": gain})
    [event, *_] = await wait_until(lambda: readsb.starts)
    # Um só argumento: separado, um valor negativo pareceria outra opção.
    assert [a for a in event["args"] if a.startswith("--gain")] == [f"--gain={gain}"]


async def test_indice_vem_da_ordem_da_biblioteca(start, readsb):
    escolhido, outro = dongle(1, "A"), dongle(2, "B")
    start([escolhido, outro], [strings(outro), strings(escolhido)])
    [event, *_] = await wait_until(lambda: readsb.starts)
    args = [part for a in event["args"] for part in a.split("=", 1)]
    assert args[args.index("--device") + 1] == "1"


async def test_procurando_sem_receptor(start, readsb):
    dongles = []
    sup, _ = start(dongles)
    await wait_until(status_is(sup, ReceiverStatus.SEARCHING))
    assert readsb.starts == []
    dongles.append(dongle())  # conectado depois: funciona sem ação do usuário
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))


async def test_recebendo_quando_as_mensagens_aumentam(start, tmp_path):
    d = dongle()
    sup, _ = start([d])
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))
    assert sup.dongle == d
    assert Path(sup.json_path) == tmp_path / "run" / "aircraft.json"


async def test_iniciando_enquanto_nao_ha_mensagens(start, readsb):
    readsb.mode("parado")
    sup, _ = start([dongle()])
    await wait_until(lambda: Path(sup.json_path).exists())
    await wait_until(status_is(sup, ReceiverStatus.STARTING))


async def test_sem_sinal_e_retorno(start, readsb):
    readsb.mode("parado")
    sup, _ = start([dongle()], no_signal_after=0.4)
    await wait_until(status_is(sup, ReceiverStatus.NO_SIGNAL))
    readsb.mode("ok")
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))
    readsb.mode("parado")
    await wait_until(status_is(sup, ReceiverStatus.NO_SIGNAL))


async def test_executavel_ausente_e_instalado_depois(start, readsb):
    readsb.path.unlink()
    sup, _ = start([dongle()])
    await wait_until(status_is(sup, ReceiverStatus.ERROR))
    assert "readsb" in sup.detail.lower()
    readsb.install()
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))


@pytest.mark.parametrize(
    ("saida", "esperado"),
    [
        ("rtlsdr: error opening device: Device or resource busy", ReceiverStatus.BUSY),
        ("usb_claim_interface error -6", ReceiverStatus.BUSY),
        ("falha qualquer", ReceiverStatus.ERROR),
    ],
)
async def test_saida_do_readsb_define_o_estado(start, readsb, saida, esperado):
    readsb.mode(f"sai:{saida}")
    sup, _ = start([dongle()], backoff_initial=0.5, backoff_max=0.5)
    vistos = set()

    def atingiu():
        vistos.add(sup.status)
        return sup.status == esperado

    await wait_until(atingiu)
    assert not vistos & ({ReceiverStatus.BUSY, ReceiverStatus.ERROR} - {esperado})
    readsb.mode("ok")
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))


async def test_espera_dobra_ate_o_maximo(start, readsb):
    readsb.mode("sai:falha")
    start([dongle()], backoff_initial=0.2, backoff_max=0.8)
    await wait_until(lambda: len(readsb.starts) >= 6)
    times = [e["t"] for e in readsb.starts]
    gaps = [b - a for a, b in zip(times, times[1:])]
    for gap, minimum in zip(gaps, [0.2, 0.4, 0.8, 0.8, 0.8]):
        assert gap >= minimum * 0.95
    assert gaps[4] < 2.8  # sem o limite seriam 3,2 s


async def test_receptor_retirado_e_recolocado(start, readsb):
    dongles = [dongle()]
    sup, _ = start(dongles, [strings(dongle())])
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))
    removido = dongles.pop()
    await wait_until(status_is(sup, ReceiverStatus.SEARCHING))
    await wait_until(lambda: not readsb.running())
    dongles.append(removido)
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))
    assert len(readsb.starts) >= 2
    assert len(readsb.running()) == 1


async def test_apaga_json_antigo_antes_de_iniciar(start, readsb, tmp_path):
    readsb.mode("mudo")
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "aircraft.json").write_text('{"now": 1, "messages": 999, "aircraft": []}')
    start([dongle()])
    [event, *_] = await wait_until(lambda: readsb.starts)
    assert event["json_antigo"] is False


async def test_saida_volumosa_nao_trava_o_readsb(start, readsb):
    readsb.mode("ruidoso")
    sup, _ = start([dongle()])
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))


async def test_stop_usa_sigint_e_e_idempotente(start, readsb):
    sup, task = start([dongle()])
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))
    await asyncio.wait_for(sup.stop(), 15)
    assert readsb.running() == []
    assert len(readsb.events("sigint")) == 1
    await asyncio.wait_for(task, 5)  # run() termina
    await asyncio.wait_for(sup.stop(), 5)
    assert len(readsb.starts) == 1


async def test_stop_forca_o_fim_apos_cinco_segundos(start, readsb):
    readsb.mode("teimoso")
    sup, _ = start([dongle()])
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))
    antes = time.monotonic()
    await asyncio.wait_for(sup.stop(), 20)
    assert time.monotonic() - antes >= 4.5
    assert readsb.events("sigint")
    assert readsb.running() == []


async def test_cancelamento_nao_deixa_processo(start, readsb):
    sup, task = start([dongle()])
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))
    task.cancel()
    await asyncio.wait({task}, timeout=15)
    assert task.done()
    await asyncio.wait_for(sup.stop(), 15)
    assert readsb.running() == []


async def test_encerra_so_o_proprio_processo(start, readsb, tmp_path):
    outro_dir = tmp_path / "outro"
    outro_dir.mkdir()
    alheio = subprocess.Popen([readsb.path, "--write-json", str(outro_dir)])
    try:
        await wait_until(lambda: (outro_dir / "aircraft.json").exists())
        sup, _ = start([dongle()])
        await wait_until(status_is(sup, ReceiverStatus.RECEIVING))
        await asyncio.wait_for(sup.stop(), 15)
        assert readsb.running() == [alheio.pid]
    finally:
        alheio.kill()
        alheio.wait()
