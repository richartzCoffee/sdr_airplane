"""Simulador de saída JSON compatível com o readsb."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import tempfile
import time
from pathlib import Path


class Simulator:
    """Gera aeronaves determinísticas para uso sem um receptor RTL-SDR."""

    def __init__(
        self,
        out_dir: Path,
        *,
        count: int = 8,
        seed: int = 1,
        center: tuple[float, float] = (-23.5, -46.6),
    ) -> None:
        self.out_dir = Path(out_dir)
        self.count = max(0, int(count))
        self.seed = seed
        self.center = (float(center[0]), float(center[1]))
        self._steps = 0
        randomizer = random.Random(seed)
        self._planes = [
            {
                "hex": f"{0xE00000 + index:06x}",
                "flight": f"SIM{index + 1:04d}",
                "phase": randomizer.uniform(0.0, math.tau),
                "radius": randomizer.uniform(0.03, 0.22),
                "speed": randomizer.uniform(160.0, 470.0),
                "altitude": randomizer.randrange(4_000, 40_000, 500),
            }
            for index in range(self.count)
        ]

    def step(self, now: float) -> dict:
        """Produz uma leitura no formato de ``aircraft.json`` do readsb."""

        timestamp = float(now)
        aircraft: list[dict[str, object]] = []
        for index, plane in enumerate(self._planes):
            entry = self._aircraft(plane, index, timestamp)
            aircraft.append(entry)

        self._steps += 1
        return {
            "now": timestamp,
            "messages": 1_000 + self._steps * max(1, self.count),
            "aircraft": aircraft,
        }

    async def run(self, interval: float = 1.0) -> None:
        """Grava leituras sucessivas de forma atômica até ser cancelado."""

        self.out_dir.mkdir(parents=True, exist_ok=True)
        while True:
            self._write_atomic(self.step(time.time()))
            await asyncio.sleep(interval)

    def _aircraft(
        self,
        plane: dict[str, float | str],
        index: int,
        timestamp: float,
    ) -> dict[str, object]:
        # Voo em círculo, com velocidade angular coerente com a velocidade em nós.
        radians_per_second = float(plane["speed"]) / (float(plane["radius"]) * 60.0) / 3600.0
        phase = (float(plane["phase"]) + timestamp * radians_per_second) % math.tau
        scale = math.cos(math.radians(self.center[0]))
        latitude = self.center[0] + float(plane["radius"]) * math.sin(phase)
        longitude = self.center[1] + float(plane["radius"]) * math.cos(phase) / scale
        track = math.degrees(math.atan2(-math.sin(phase), math.cos(phase))) % 360.0
        if index == 1:  # parada no solo
            latitude, longitude = self.center
        entry: dict[str, object] = {
            "hex": plane["hex"],
            "type": "adsb_icao",
            "flight": plane["flight"] + " ",
            "gs": round(float(plane["speed"]), 1),
            "track": round(track, 1),
            "baro_rate": int(700 * math.sin(phase)),
            "seen": 0.0,
            "messages": 50 + self._steps,
            "rssi": round(-18.0 - index * 1.4, 1),
        }

        if index == 0:
            # A primeira aeronave demonstra o caso sem posição.
            entry["alt_geom"] = int(plane["altitude"])
            return entry
        if index == 1:
            # A segunda demonstra explicitamente o caso em solo do readsb.
            entry.update(
                {
                    "alt_baro": "ground",
                    "gs": 12.0,
                    "track": 90.0,
                    "lat": round(latitude, 6),
                    "lon": round(longitude, 6),
                    "seen_pos": 0.0,
                }
            )
            return entry

        entry.update(
            {
                "alt_baro": int(plane["altitude"]),
                "lat": round(latitude, 6),
                "lon": round(longitude, 6),
                "seen_pos": 0.0,
            }
        )
        return entry

    def _write_atomic(self, payload: dict) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".aircraft-",
            suffix=".json",
            dir=self.out_dir,
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, separators=(",", ":"), allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.out_dir / "aircraft.json")
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gera aircraft.json simulado, sem usar receptor RTL-SDR.",
    )
    parser.add_argument("--out", required=True, type=Path, help="diretório de saída")
    parser.add_argument("--count", type=int, default=8, help="quantidade de aeronaves")
    parser.add_argument("--seed", type=int, default=1, help="semente determinística")
    parser.add_argument("--interval", type=float, default=1.0, help="intervalo em segundos")
    parser.add_argument("--lat", type=float, default=-23.5, help="latitude central")
    parser.add_argument("--lon", type=float, default=-46.6, help="longitude central")
    return parser.parse_args()


def main() -> None:
    """Executa o simulador pela linha de comando."""

    args = _arguments()
    simulator = Simulator(
        args.out,
        count=args.count,
        seed=args.seed,
        center=(args.lat, args.lon),
    )
    try:
        asyncio.run(simulator.run(args.interval))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
