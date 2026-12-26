"""Acesso pela rede local: quem pode ver o radar e quem pode comandá-lo."""

import asyncio
import os
import re
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import sdr_airplane
from flights import T0
from helpers import Browser, sse_events, wait_event, wait_until
from sdr_airplane.config import Config
from sdr_airplane.models import Aircraft
from sdr_airplane.recording import Recorder, RecordingStore
from sdr_airplane.server import create_app, is_local, is_own_name

HOST = Browser.HOST
PHONE = "192.168.0.50"  # outro aparelho da mesma rede
VPN = "100.80.1.2"  # outro aparelho pelo Tailscale (100.64.0.0/10)
OUTSIDE = ["8.8.8.8", "100.128.0.1"]
others = pytest.mark.parametrize("peer", [PHONE, VPN], ids=["rede", "tailscale"])


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "10.255.255.254", "172.16.0.1", "172.31.255.254", PHONE,
     "192.168.255.254", "100.64.0.0", VPN, "100.127.255.255"],
)  # fmt: skip
def test_enderecos_locais(address):
    assert is_local(address) is True


@pytest.mark.parametrize(
    "address",
    [*OUTSIDE, "1.1.1.1", "9.255.255.255", "11.0.0.1", "172.15.255.255", "172.32.0.1",
     "192.167.255.255", "192.169.0.1", "100.63.255.255", None, "", "texto",
     "192.168.0", "192.168.0.300"],
)  # fmt: skip
def test_enderecos_de_fora(address):
    assert is_local(address) is False


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "127.0.0.1:8080", "192.168.0.10:8080", "100.80.1.2:8080", "[::1]", "[::1]:8080",
     "[fd7a:115c:a1e0::1]:8080", "localhost", "localhost:8080", "LOCALHOST", "meu-pc:8080",
     "meu-pc.local", "meu-pc.local:8080", "Meu-PC.rede.ts.net:8080", "radar.exemplo.invalid",
     "radar.exemplo.invalid:8080"],
)  # fmt: skip
def test_nomes_do_proprio_radar(host):
    assert is_own_name(host, "radar.exemplo.invalid") is True


FOREIGN = [
    "evil.example", "evil.example:8080", "ts.net.evil.com", "local.evil.com", "evilts.net",
    "evil-local.com", "127.0.0.1.evil.com", "localhost.evil.com:8080", "evil.example/.local",
    "", ":8080", "[::1", "[texto]",
]  # fmt: skip


@pytest.mark.parametrize("host", FOREIGN)
@pytest.mark.parametrize("configured", ["0.0.0.0", "radar.exemplo.invalid"])
def test_nomes_de_outros_sites(host, configured):
    assert is_own_name(host, configured) is False


@pytest.fixture
def config(tmp_path):
    return Config(
        host="0.0.0.0", readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip


@pytest.fixture
def recorded(config) -> int:
    config.data_dir.mkdir()
    store = RecordingStore(config.data_dir / "recordings.sqlite")
    recorder = Recorder(store)
    recording_id = recorder.start(T0)
    for t in range(31):
        recorder.add(T0 + t, [Aircraft("e4f001", flight="AZU7305")])
    recorder.stop(T0 + 30)
    store.close()
    return recording_id


@pytest.fixture
def start(browse, config):
    async def _start(host="0.0.0.0"):
        """Navegador que já entrou como admin, no computador do radar."""
        config.host = host
        return await browse(create_app(config, simulate=True))

    return _start


def routes(recording_id):
    return [
        ("GET", "/"),
        ("GET", "/static/app.js"),
        ("GET", "/api/session"),
        ("POST", "/api/setup"),
        ("POST", "/api/login"),
        ("GET", "/api/users"),
        ("GET", "/api/status"),
        ("GET", "/api/events"),
        ("GET", "/api/aircraft/e00002"),
        ("GET", "/tiles/0/0/0.png"),
        ("GET", "/api/recordings"),
        ("POST", "/api/recordings"),
        ("POST", "/api/recordings/stop"),
        ("DELETE", f"/api/recordings/{recording_id}"),
        ("GET", f"/api/replay/{recording_id}/events"),
        ("GET", f"/api/replay/{recording_id}/aircraft/e4f001?at={T0 + 5}"),
    ]


@pytest.mark.parametrize("peer", OUTSIDE)
async def test_fora_da_rede_local_nada_responde(recorded, start, peer):
    radar = await start()
    for method, path in routes(recorded):
        assert await radar.status(method, path, peer) == 403, (method, path)
    [item] = (await radar.json("/api/recordings"))["recordings"]
    assert item["id"] == recorded


@pytest.mark.parametrize("peer", [PHONE, "10.1.2.3", "172.20.0.5", VPN, "127.0.0.1"])
async def test_rede_local_pode_ver_tudo(recorded, start, peer):
    radar = await start()
    replay = f"/api/replay/{recorded}"
    for path in ("/", "/static/app.js", "/api/status", "/api/recordings",
                 f"{replay}/aircraft/e4f001?at={T0 + 5}"):  # fmt: skip
        assert await radar.status("GET", path, peer, header=False) == 200, path
    for path in ("/api/events", f"{replay}/events?at={T0 + 5}"):
        async with radar.request("GET", path, peer, header=False) as response:
            assert response.status == 200
            assert await wait_event(sse_events(response), "aircraft", lambda d: d["aircraft"])


@pytest.mark.parametrize("host", ["127.0.0.1", HOST])
async def test_com_outro_host_o_filtro_nao_se_aplica(recorded, start, host):
    radar = await start(host)
    for path in ("/", "/api/status", "/api/recordings"):
        assert await radar.status("GET", path, "8.8.8.8") == 200, path


# Regra do contrato 2: vale o nível da pessoa, em qualquer aparelho. Antes, só o
# computador do radar gravava e qualquer aparelho da rede excluía.


@others
@pytest.mark.parametrize("host", ["0.0.0.0", HOST])
async def test_admin_comanda_a_gravacao_de_qualquer_aparelho(recorded, start, host, peer):
    radar = await start(host)
    assert await radar.status("POST", "/api/recordings", peer) == 201
    active = (await radar.json("/api/status"))["recording"]["id"]
    # A gravação ativa continua protegida.
    assert await radar.status("DELETE", f"/api/recordings/{active}", peer) == 409
    assert await radar.status("POST", "/api/recordings/stop", peer) == 200
    assert (await radar.json("/api/status"))["recording"] is None
    assert await radar.status("DELETE", f"/api/recordings/{recorded}", peer) == 204


@pytest.mark.parametrize("peer", [PHONE, VPN, "127.0.0.1", HOST])
@pytest.mark.parametrize("level", ["visualizacao", "pesquisa", None])
async def test_quem_nao_e_admin_nao_comanda_a_gravacao(recorded, start, peer, level):
    """Nem no próprio computador do radar."""
    radar = await start()
    person = await radar.person("bia", level) if level else await radar.another()
    refusal = 403 if level else 401
    assert await person.status("POST", "/api/recordings", peer) == refusal
    assert (await radar.json("/api/status"))["recording"] is None
    assert await person.status("DELETE", f"/api/recordings/{recorded}", peer) == refusal
    assert [r["id"] for r in (await radar.json("/api/recordings"))["recordings"]] == [recorded]

    assert await radar.status("POST", "/api/recordings") == 201
    assert await person.status("POST", "/api/recordings/stop", peer) == refusal
    assert (await radar.json("/api/status"))["recording"] is not None


@pytest.mark.parametrize(
    ("peer", "own"),
    [("127.0.0.1", "127.0.0.1"), (HOST, HOST), (PHONE, HOST)],
    ids=["loopback", "endereco-da-rede", "outro-aparelho"],
)
async def test_ser_admin_nao_dispensa_o_cabecalho(recorded, start, peer, own):
    radar = await start()
    url = f"/api/recordings/{recorded}"
    assert await radar.status("POST", "/api/recordings", peer, own=own, header=False) == 403
    assert await radar.status("DELETE", url, peer, own=own, header=False) == 403
    assert await radar.status("POST", "/api/recordings", peer, own=own) == 201
    stop = "/api/recordings/stop"
    assert await radar.status("POST", stop, peer, own=own, header=False) == 403
    assert await radar.status("POST", stop, peer, own=own) == 200
    assert await radar.status("DELETE", url, peer, own=own) == 204


# --- cabeçalho Host: um site não pode usar o navegador da vítima (DNS rebinding) ---


@pytest.mark.parametrize("configured", ["0.0.0.0", "127.0.0.1"])
@pytest.mark.parametrize("name", ["evil.example", "ts.net.evil.com:8080", "", "[::1"])
async def test_nome_de_outro_site_e_recusado_em_tudo(recorded, start, configured, name):
    radar = await start(configured)
    # O pedido viria do próprio computador, com o cabeçalho X-Radar.
    for method, path in routes(recorded):
        status = await radar.status(method, path, "127.0.0.1", own="127.0.0.1", host=name)
        assert status == 403, (method, path)
    assert (await radar.json("/api/status"))["recording"] is None
    [item] = (await radar.json("/api/recordings"))["recordings"]
    assert item["id"] == recorded


async def test_nome_de_outro_site_nao_para_a_gravacao(start):
    radar = await start()
    assert await radar.status("POST", "/api/recordings", "127.0.0.1") == 201
    stop = "/api/recordings/stop"
    assert await radar.status("POST", stop, "127.0.0.1", host="evil.example") == 403
    assert (await radar.json("/api/status"))["recording"] is not None


@pytest.mark.parametrize("name", ["localhost:8080", "meu-pc", "meu-pc.local", "meu-pc.rede.ts.net"])
async def test_nome_do_proprio_radar_e_aceito(start, name):
    radar = await start()
    assert await radar.status("GET", "/api/status", PHONE, host=name) == 200
    assert await radar.status("POST", "/api/recordings", "127.0.0.1", host=name) == 201


async def test_nome_configurado_e_aceito(start):
    radar = await start("radar.exemplo.invalid")
    name = "radar.exemplo.invalid:8080"
    assert await radar.status("GET", "/api/status", "127.0.0.1", host=name) == 200


# --- programa ---------------------------------------------------------------

# Executa o programa real com os dados em uma pasta temporária e uma rede local fictícia.
PROGRAM = """
import ipaddress, runpy, socket, sys
from pathlib import Path
from sdr_airplane.config import Config

base, host, port = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
vpn = sys.argv[4]  # "saida": até a rota padrão passa pelo Tailscale
config = Config(host=host, port=port, readsb_path=str(base / "nao-existe"),
                runtime_dir=base / "run", data_dir=base / "data",
                tile_enabled=False, adsbdb_enabled=False)
Config.load = classmethod(lambda cls, path=None: config)

class Socket(socket.socket):
    # UDP: só informa por qual endereço o destino seria alcançado.
    def connect(self, address):
        if self.type != socket.SOCK_DGRAM:
            raise ConnectionRefusedError("rede bloqueada nos testes")
        tailscale = ipaddress.ip_address(address[0]) in ipaddress.ip_network("100.64.0.0/10")
        by_vpn = vpn == "saida" or (vpn == "vpn" and tailscale)
        self.source = "100.80.1.9" if by_vpn else "192.168.50.7"
    def getsockname(self):
        return (self.source, 9) if self.type == socket.SOCK_DGRAM else super().getsockname()

socket.socket = Socket
sys.argv = ["sdr_airplane", "--simulate"]
runpy.run_module("sdr_airplane", run_name="__main__")
"""


@pytest.mark.parametrize(
    ("host", "vpn"),
    [("0.0.0.0", "vpn"), ("0.0.0.0", "sem-vpn"), ("0.0.0.0", "saida"), ("127.0.0.1", "vpn")],
)
async def test_enderecos_mostrados_ao_iniciar(tmp_path, session, host, vpn):
    browser = tmp_path / "navegador"
    browser.write_text(f'#!/bin/sh\nprintf "%s\\n" "$1" >> "{tmp_path}/aberto"\n')
    browser.chmod(0o755)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    source = Path(sdr_airplane.__file__).parents[1]
    env = os.environ | {"BROWSER": f"{browser} %s", "PYTHONPATH": str(source)}
    output = tmp_path / "saida"
    with output.open("w") as file:
        program = subprocess.Popen(
            [sys.executable, "-c", PROGRAM, str(tmp_path), host, str(port), vpn],
            env=env, stdout=file, stderr=subprocess.STDOUT, cwd=tmp_path,
        )  # fmt: skip
    try:
        opened = tmp_path / "aberto"
        await wait_until(lambda: opened.exists() and opened.read_text().endswith("\n"))
        url = opened.read_text().strip()
        # Se a porta for ocupada nesse meio tempo, o programa usa a próxima.
        port = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/", url)[1]

        async def answers():
            try:
                async with session.get(url) as response:
                    return response.status == 200
            except OSError:
                return False

        await wait_until(answers)
        program.send_signal(signal.SIGINT)
        await asyncio.to_thread(program.wait, 20)
    finally:
        program.kill()
        program.wait()
    shown = re.findall(
        r"(Na mesma rede|Pelo Tailscale): http://([^/]+):(\d+)/", output.read_text()
    )
    expected = []
    if host == "0.0.0.0":
        if vpn != "saida":
            expected.append(("Na mesma rede", "192.168.50.7", port))
        if vpn != "sem-vpn":
            expected.append(("Pelo Tailscale", "100.80.1.9", port))
    assert sorted(shown) == expected
