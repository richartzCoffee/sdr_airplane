"""Falhas simuladas uma a uma: cada item mostra o nível, a causa provável e a ação."""

import asyncio
import subprocess

import pytest

import sdr_airplane.recording_service as recording_service
from helpers import DAY, set_clock, wait_until
from live import HOUR, MINUTE
from sdr_airplane.models import ReceiverStatus
from station import FAULT, ITEMS, computer, config, disk, fast, now, restart, station  # noqa: F401
from test_receiver import dongle, readsb, start, status_is  # noqa: F401

RANK = {"unknown": 0, "ok": 0, "warning": 1, "error": 2}
HOT = "temperatura|quente|°C|calor"


def complete(item: dict) -> str:
    """Confere o item com falha e devolve todo o texto dele."""
    assert item.keys() == {"id", "title", "level", "text", "cause", "action"}
    for name in ("title", "text", "cause", "action"):
        assert isinstance(item[name], str) and item[name].strip(), (item["id"], name)
    return " ".join(item[name] for name in ("title", "text", "cause", "action")).lower()


async def fault(station, id: str) -> str:
    item = await station.item(id)
    data = await station.health()
    levels = {i["id"]: i["level"] for i in data["items"]}
    if levels[id] in FAULT:  # pode ter mudado entre os dois pedidos
        assert RANK[data["level"]] == max(RANK[level] for level in levels.values())
        assert data["summary"]
    return complete(item)


async def test_tudo_certo(station):
    await station.open()

    async def fine():
        data = await station.health()
        ready = {i["id"] for i in data.get("items") or [] if i["level"] == "ok"}
        return data if ready >= ITEMS - {"recording"} and data["level"] == "ok" else None

    data = await wait_until(fine, timeout=45, interval=0.05)
    assert data.keys() == {"level", "summary", "items", "failures"}
    assert data["summary"]
    levels = {i["id"]: i["level"] for i in data["items"]}
    assert levels.keys() == ITEMS and len(data["items"]) == len(ITEMS)
    assert levels["recording"] in ("ok", "unknown")  # nenhuma gravação foi pedida


# --- receptor USB e decodificador -------------------------------------------


async def test_receptor_ausente(station):
    station.dongles.clear()
    await station.open()
    assert "usb" in await fault(station, "usb")
    station.dongles.append(dongle())  # resolve sozinho
    await station.item("usb", {"ok"})


@pytest.mark.parametrize(
    ("output", "word"),
    [("usb_claim_interface error -6", "uso|ocupad"), ("usb_open error -3", "permiss")],
)
async def test_receptor_ocupado_ou_sem_permissao(station, output, word):
    station.readsb.mode(f"sai:{output}")
    await station.open()

    async def explained():
        text = complete(await station.item("usb"))
        return any(w in text for w in word.split("|"))

    await wait_until(explained, timeout=45, interval=0.05)


async def test_reconexoes_frequentes(station):
    """O receptor funciona, mas o cabo ou a porta falha a toda hora."""
    await station.open()
    for _ in range(12):
        await wait_until(status_is(station.supervisor, ReceiverStatus.RECEIVING), 30)
        removed = station.dongles.pop()
        await wait_until(status_is(station.supervisor, ReceiverStatus.SEARCHING), 30)
        station.dongles.append(removed)
    await wait_until(status_is(station.supervisor, ReceiverStatus.RECEIVING), 30)
    await station.settle()
    assert station.supervisor.status == ReceiverStatus.RECEIVING
    await fault(station, "usb")


async def test_decodificador_ausente(station):
    station.readsb.path.unlink()
    await station.open()
    assert "readsb" in await fault(station, "decoder")


async def test_decodificador_reiniciando_mostra_a_ultima_mensagem(station):
    station.readsb.mode("sai:defeito inventado xk27")
    await station.open()

    async def explained():
        return "defeito inventado xk27" in complete(await station.item("decoder"))

    await wait_until(explained, timeout=45, interval=0.05)


# --- sinal ------------------------------------------------------------------


async def test_sem_sinal_traz_as_duas_hipoteses(station):
    station.readsb.mode("parado")
    station.stats["last1min"].update(messages=0, messages_valid=0)
    station.stats.update(aircraft_with_pos=0, aircraft_without_pos=0)
    await station.open()

    async def explained():
        text = complete(await station.item("signal"))
        return "antena" in text and any(w in text for w in ("avião", "aviões", "aeronave"))

    await wait_until(explained, timeout=45, interval=0.05)


@pytest.mark.parametrize(
    ("values", "word"),
    [
        ({"strong_signals": 2700, "peak_signal": -0.3, "signal": -1.5}, "forte"),
        ({"samples_dropped": 90_000_000, "samples_lost": 90_000_000}, "amostra|perdid"),
    ],
    ids=["forte-demais", "amostras-perdidas"],
)
async def test_recepcao_ruim(station, values, word):
    station.stats["last1min"]["local"].update(values)
    await station.open()
    text = await fault(station, "signal")
    assert any(w in text for w in word.split("|")), text


# --- computador, relógio, gravação e internet -------------------------------


async def test_pouco_disco(station, disk):
    disk["free"] = 50 * 10**6
    await station.open()
    text = await fault(station, "computer")
    assert "disco" in text or "espaço" in text


async def test_temperatura_alta(station):
    station.computer.temperature(93)
    await station.open()
    assert "93" in await fault(station, "computer")


@pytest.mark.parametrize("source", ["arquivo", "vcgencmd"])
async def test_energia_insuficiente_no_raspberry(station, monkeypatch, tmp_path, source):
    station.computer.raspberry("50005" if source == "arquivo" else "")
    if source == "vcgencmd":
        folder = tmp_path / "bin"
        folder.mkdir()
        (folder / "vcgencmd").write_text("#!/bin/sh\necho throttled=0x50005\n")
        (folder / "vcgencmd").chmod(0o755)
        monkeypatch.setenv("PATH", str(folder), prepend=":")
    await station.open()
    text = await fault(station, "computer")
    assert any(w in text for w in ("energia", "tensão", "fonte", "alimentação")), text


async def test_raspberry_com_energia_normal(station):
    station.computer.raspberry("0")
    await station.open()
    await station.settle()
    await station.item("computer", {"ok"})


async def test_hora_nao_sincronizada(station, monkeypatch):
    set_clock(monkeypatch, False)
    await station.open()
    assert "hora" in await fault(station, "clock")


async def test_problema_na_gravacao(station, monkeypatch):
    text = "Falha ao gravar em disco: motivo inventado xk27"
    monkeypatch.setattr(recording_service.RecordingService, "problem", property(lambda self: text))
    await station.open()
    assert "motivo inventado xk27" in await fault(station, "recording")


async def test_internet_nunca_passa_de_atencao(station):
    station.enrich.update(ready=False, updated_at=None, error="Falha de rede nas duas bases")
    await station.open()
    await station.item("usb", {"ok"})
    await station.item("signal", {"ok", "unknown"})
    item = await station.item("internet")
    complete(item)
    assert item["level"] == "warning"
    assert (await station.health())["level"] == "warning"


@pytest.mark.parametrize("stats", [None, "{", "[]", '{"now": 1, "last1min": null}'], ids=repr)
async def test_fonte_ausente_ou_ilegivel_nao_e_falha(station, stats):
    station.stats = stats
    if stats is None:
        station.computer.clear()
    else:
        station.computer.write(f"{station.computer.THERMAL}/temp", "ilegível")
        station.computer.raspberry("xyz")
    await station.open()
    await station.settle()
    await wait_until(status_is(station.supervisor, ReceiverStatus.RECEIVING), 30)
    await station.settle()
    levels = {i["id"]: i["level"] for i in (await station.health())["items"]}
    assert levels.keys() == ITEMS
    assert levels["computer"] in ("ok", "unknown") and levels["signal"] in ("ok", "unknown")


# --- falhas dos últimos dias ------------------------------------------------


async def heat(station, on: bool) -> None:
    station.computer.temperature(93 if on else 48)
    await station.item("computer", FAULT if on else {"ok"})
    await station.settle()


async def test_falha_repetida_e_uma_so_com_contagem(station):
    await station.open()
    await heat(station, True)
    [ongoing] = await station.failures(HOT)
    assert ongoing.keys() == {"id", "title", "text", "start", "end", "count"}
    assert (ongoing["end"], ongoing["count"]) == (None, 1)
    assert ongoing["start"] == pytest.approx(station.now(), abs=40)
    await heat(station, False)
    [ended] = await station.failures(HOT)
    assert ended["start"] <= ended["end"] <= station.now() + 1
    for _ in range(2):
        station.now.advance(3 * MINUTE)
        await heat(station, True)
        await heat(station, False)
    [failure] = await station.failures(HOT)
    assert failure["count"] == 3
    assert failure["start"] == pytest.approx(ongoing["start"], abs=1)
    assert failure["end"] >= ended["end"] + 5 * MINUTE

    station.now.advance(15 * MINUTE)
    await heat(station, True)
    failures = await station.failures(HOT)
    assert sorted(f["count"] for f in failures) == [1, 3]
    assert [f["count"] for f in failures if f["end"] is None] == [1]


async def test_falha_em_curso_termina_no_ultimo_instante_conhecido(station, tmp_path):
    await station.open()
    await heat(station, True)
    [before] = await station.failures(HOT)
    station.now.advance(5 * MINUTE)
    await station.settle()
    crash = station.now()
    station.copy_data(tmp_path / "depois-da-queda")
    await station.close()

    station.config.data_dir = tmp_path / "depois-da-queda"
    station.now.advance(2 * HOUR)
    station.computer.temperature(48)
    await station.open()
    await station.settle()
    [failure] = await station.failures(HOT)
    assert failure["start"] == pytest.approx(before["start"], abs=1)
    assert failure["end"] == pytest.approx(crash, abs=60)


async def test_mostra_so_os_ultimos_sete_dias(station):
    await station.open()
    await heat(station, True)
    await heat(station, False)
    await station.close()
    station.now.advance(6 * DAY)
    await station.open()
    await station.settle()
    assert len(await station.failures(HOT)) == 1
    station.now.advance(1.5 * DAY)
    await station.settle()

    async def gone():
        return not await station.failures(HOT)

    await wait_until(gone, timeout=30, interval=0.1)


# --- ReceiverSupervisor.restart() -------------------------------------------


async def test_reiniciar_troca_o_processo(start, readsb):
    sup, _ = start([dongle()], backoff_initial=60.0, backoff_max=60.0)
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING))
    [old] = readsb.running()
    await restart(sup)
    await wait_until(lambda: readsb.running() and old not in readsb.running(), 30)
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING), 30)
    assert len(readsb.running()) == 1
    assert readsb.events("sigint")[0]["pid"] == old  # encerra do jeito normal


async def test_reiniciar_nao_espera_a_pausa_de_erro(start, readsb):
    readsb.mode("sai:falha")
    sup, _ = start([dongle()], backoff_initial=120.0, backoff_max=120.0)
    await wait_until(status_is(sup, ReceiverStatus.ERROR), 30)
    readsb.mode("ok")
    await restart(sup)
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING), 30)


async def test_reiniciar_nao_mexe_em_outro_readsb(start, readsb, tmp_path):
    folder = tmp_path / "outro"
    folder.mkdir()
    other = subprocess.Popen([readsb.path, "--write-json", str(folder)])
    try:
        await wait_until(lambda: (folder / "aircraft.json").exists(), 30)
        sup, _ = start([dongle()])
        await wait_until(status_is(sup, ReceiverStatus.RECEIVING), 30)
        started = len(readsb.starts)
        await restart(sup)
        await wait_until(lambda: len(readsb.starts) > started, 30)
        assert other.poll() is None and other.pid not in [e["pid"] for e in readsb.events("sigint")]
    finally:
        other.kill()
        other.wait()


async def test_reiniciar_sem_receptor_ou_depois_de_encerrar(start, readsb):
    dongles = []
    sup, _ = start(dongles, [("RTLSDRBlog", "Blog V4", "00000001")])
    await wait_until(status_is(sup, ReceiverStatus.SEARCHING))
    await restart(sup)
    dongles.append(dongle())
    await wait_until(status_is(sup, ReceiverStatus.RECEIVING), 30)
    await asyncio.wait_for(sup.stop(), 15)
    started = len(readsb.starts)
    try:
        await restart(sup)
    except RuntimeError:
        pass  # recusar também serve
    await asyncio.sleep(0.5)
    assert (len(readsb.starts), readsb.running()) == (started, [])
