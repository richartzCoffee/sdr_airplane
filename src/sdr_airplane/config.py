"""Configuração do sistema."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/sdr-airplane-{os.getuid()}"
    return Path(base) / "sdr_airplane"


@dataclass
class Config:
    host: str = "0.0.0.0"  # toda a rede local; "127.0.0.1" limita a este computador
    port: int = 8080
    readsb_path: str = "readsb"
    gain: str = "49.6"  # dB; "auto" falha no RTL-SDR Blog V4
    runtime_dir: Path = field(default_factory=_runtime_dir)
    data_dir: Path = ROOT / "data"
    web_dir: Path = ROOT / "web"
    tile_enabled: bool = True
    tile_contact: str = ""  # opcional
    tile_upstream: str = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    tile_max_bytes: int = 2_000_000_000
    adsbdb_enabled: bool = True
    record_auto: bool = False

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or ROOT / "config.toml"
        cfg = cls()
        if not path.exists():
            return cfg
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        names = {
            ("paths", "data"): "data_dir",
            ("paths", "runtime"): "runtime_dir",
            ("server", "host"): "host",
            ("server", "port"): "port",
            ("receiver", "readsb_path"): "readsb_path",
            ("receiver", "gain"): "gain",
            ("tiles", "enabled"): "tile_enabled",
            ("tiles", "contact"): "tile_contact",
            ("tiles", "upstream"): "tile_upstream",
            ("tiles", "max_bytes"): "tile_max_bytes",
            ("enrich", "adsbdb_enabled"): "adsbdb_enabled",
            ("recording", "auto"): "record_auto",
        }
        for (section, key), attr in names.items():
            if key in raw.get(section, {}):
                value = raw[section][key]
                setattr(cfg, attr, Path(value) if section == "paths" else value)
        return cfg
