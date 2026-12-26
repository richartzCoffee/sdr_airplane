from pathlib import Path

from sdr_airplane.config import Config

ROOT = Path(__file__).resolve().parents[1]


def test_padroes_seguros_sem_arquivo(tmp_path):
    cfg = Config.load(tmp_path / "nao-existe.toml")
    assert cfg == Config()
    assert (cfg.host, cfg.port) == ("0.0.0.0", 8080)  # aberto só para a rede local
    assert (cfg.tile_enabled, cfg.tile_contact) == (True, "")  # o contato é opcional
    assert cfg.gain == "49.6"  # o ganho "auto" não recebe nada no Blog V4
    assert cfg.record_auto is False


def test_le_todas_as_opcoes(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        """
        [server]
        host = "127.0.0.2"
        port = 9000
        [receiver]
        readsb_path = "/opt/readsb"
        gain = "32.8"
        [tiles]
        enabled = false
        contact = "https://exemplo.invalid/projeto"
        upstream = "http://127.0.0.1:1/{z}/{x}/{y}.png"
        max_bytes = 123
        [enrich]
        adsbdb_enabled = false
        [recording]
        auto = true
        """,
        encoding="utf-8",
    )
    cfg = Config.load(path)
    assert (cfg.host, cfg.port, cfg.readsb_path) == ("127.0.0.2", 9000, "/opt/readsb")
    assert cfg.tile_contact == "https://exemplo.invalid/projeto"
    assert cfg.tile_upstream == "http://127.0.0.1:1/{z}/{x}/{y}.png"
    assert cfg.tile_max_bytes == 123
    assert cfg.tile_enabled is False
    assert cfg.gain == "32.8"
    assert cfg.adsbdb_enabled is False
    assert cfg.record_auto is True


def test_arquivo_parcial_mantem_os_demais_padroes(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[server]\nport = 9000\n", encoding="utf-8")
    cfg = Config.load(path)
    assert cfg.port == 9000
    assert cfg.host == "0.0.0.0"
    assert cfg.adsbdb_enabled is True


def test_exemplo_versionado_equivale_aos_padroes():
    assert Config.load(ROOT / "config.example.toml") == Config()


def test_runtime_dir_usa_xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "r"))
    assert Config().runtime_dir.is_relative_to(tmp_path / "r")
