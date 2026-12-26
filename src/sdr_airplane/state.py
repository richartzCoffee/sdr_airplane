"""Leitura e normalização do estado produzido pelo readsb."""

from __future__ import annotations

import asyncio
import json
import math
import time
from pathlib import Path
from typing import Any

from .models import Aircraft, TrailPoint


CLOCK_STEP = 5.0  # um recuo maior que isto é a hora sendo acertada


def _number(value: object) -> float | None:
    """Retorna números do JSON, sem aceitar booleanos, NaN ou infinito."""

    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _integer(value: object) -> int | None:
    number = _number(value)
    if number is None:
        return None
    return int(number)


def _text(value: object, *, strip: bool = False) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() if strip else value


class AircraftState:
    """Mantém aeronaves recentes e os seus rastros em memória."""

    def __init__(
        self,
        json_path: Path,
        *,
        stale_after: float = 15.0,
        drop_after: float = 60.0,
        trail_max: int = 500,
    ) -> None:
        self.json_path = json_path
        self.stale_after = float(stale_after)
        self.drop_after = float(drop_after)
        self.trail_max = max(0, int(trail_max))
        self.last_message_at: float | None = None
        self._aircraft: dict[str, Aircraft] = {}
        self._updated_at: dict[str, float] = {}
        self._trails: dict[str, list[TrailPoint]] = {}
        self._reference = 0.0  # hora da última leitura

    def update(self, raw: dict, received_at: float | None = None) -> None:
        """Atualiza o estado a partir de um objeto ``aircraft.json``.

        O relógio presente em ``raw["now"]`` é a referência do estado. O
        instante de recepção registra quando o arquivo chegou e é usado como
        alternativa se o relógio do JSON estiver ausente ou inválido.
        """

        fallback = _number(received_at)
        reference_now = _number(raw.get("now"))
        if reference_now is None:
            reference_now = fallback if fallback is not None else time.time()

        self._follow_clock(reference_now)
        self._discard_expired(reference_now)

        entries = raw.get("aircraft")
        if not isinstance(entries, list):
            return

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            aircraft = self._aircraft_from_raw(entry)
            if aircraft is None:
                continue

            last_seen_at = reference_now - aircraft.seen_s
            # O arquivo é regravado mesmo sem sinal: vale a hora da mensagem, não a da leitura.
            self.last_message_at = max(self.last_message_at or 0.0, last_seen_at)
            if reference_now - last_seen_at > self.drop_after:
                self._remove(aircraft.hex)
                continue

            self._aircraft[aircraft.hex] = aircraft
            self._updated_at[aircraft.hex] = reference_now
            self._append_trail(aircraft, reference_now)

        self._discard_expired(reference_now)

    def snapshot(self, now: float | None = None) -> list[Aircraft]:
        """Retorna aeronaves ainda recentes, ordenadas pelo hexadecimal."""

        current = _number(now)
        if current is None:
            current = time.time()

        result: list[Aircraft] = []
        for hex_code in sorted(self._aircraft):
            aircraft = self._aircraft[hex_code]
            updated_at = self._updated_at[hex_code]
            elapsed = max(0.0, current - updated_at)
            seen_s = aircraft.seen_s + elapsed
            if seen_s > self.drop_after:
                continue

            seen_pos_s: float | None
            if aircraft.seen_pos_s is None:
                seen_pos_s = None
            else:
                seen_pos_s = aircraft.seen_pos_s + elapsed

            result.append(
                Aircraft(
                    hex=aircraft.hex,
                    flight=aircraft.flight,
                    lat=aircraft.lat,
                    lon=aircraft.lon,
                    alt_ft=aircraft.alt_ft,
                    on_ground=aircraft.on_ground,
                    speed_kt=aircraft.speed_kt,
                    track=aircraft.track,
                    vrate_fpm=aircraft.vrate_fpm,
                    squawk=aircraft.squawk,
                    category=aircraft.category,
                    seen_s=seen_s,
                    seen_pos_s=seen_pos_s,
                    stale=seen_pos_s is not None and seen_pos_s > self.stale_after,
                    rssi=aircraft.rssi,
                    messages=aircraft.messages,
                    registration=aircraft.registration,
                    type=aircraft.type,
                )
            )
        return result

    def get(self, hex: str) -> Aircraft | None:
        """Obtém a última versão recebida de uma aeronave pelo hexadecimal."""

        if not isinstance(hex, str):
            return None
        return self._aircraft.get(hex.strip().lower())

    def trail(self, hex: str) -> list[TrailPoint]:
        """Retorna uma cópia do rastro recente da aeronave."""

        if not isinstance(hex, str):
            return []
        return list(self._trails.get(hex.strip().lower(), ()))

    async def run(self, interval: float = 1.0) -> None:
        """Relê o arquivo de estado até a tarefa ser cancelada."""

        while True:
            try:
                text = self.json_path.read_text(encoding="utf-8")
                raw = json.loads(text)
                if isinstance(raw, dict):
                    self.update(raw, received_at=time.time())
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                # O readsb pode estar criando ou substituindo o arquivo agora.
                pass
            await asyncio.sleep(interval)

    def _follow_clock(self, reference_now: float) -> None:
        """Se a hora do computador voltou, as horas guardadas voltam junto.

        Sem isto, uma aeronave que já saiu ficaria no mapa até a hora alcançar o valor antigo.
        """
        if reference_now < self._reference - CLOCK_STEP:
            step = reference_now - self._reference
            for hex_code in self._updated_at:
                self._updated_at[hex_code] += step
            if self.last_message_at is not None:
                self.last_message_at += step
        self._reference = reference_now

    def _discard_expired(self, reference_now: float) -> None:
        for hex_code, aircraft in list(self._aircraft.items()):
            updated_at = self._updated_at[hex_code]
            age = aircraft.seen_s + max(0.0, reference_now - updated_at)
            if age > self.drop_after:
                self._remove(hex_code)

    def _remove(self, hex_code: str) -> None:
        self._aircraft.pop(hex_code, None)
        self._updated_at.pop(hex_code, None)
        self._trails.pop(hex_code, None)

    def _append_trail(self, aircraft: Aircraft, timestamp: float) -> None:
        if aircraft.lat is None or aircraft.lon is None or self.trail_max == 0:
            return
        trail = self._trails.setdefault(aircraft.hex, [])
        if trail and trail[-1].lat == aircraft.lat and trail[-1].lon == aircraft.lon:
            return
        trail.append(
            TrailPoint(
                ts=timestamp,
                lat=aircraft.lat,
                lon=aircraft.lon,
                alt_ft=aircraft.alt_ft,
            )
        )
        if len(trail) > self.trail_max:
            del trail[: len(trail) - self.trail_max]

    @staticmethod
    def _aircraft_from_raw(entry: dict[str, Any]) -> Aircraft | None:
        raw_hex = entry.get("hex")
        if not isinstance(raw_hex, str):
            return None
        hex_code = raw_hex.strip().lower()
        if not hex_code:
            return None

        alt_baro = entry.get("alt_baro")
        on_ground = alt_baro == "ground"
        if on_ground:
            alt_ft = None
        elif "alt_baro" in entry:
            alt_ft = _integer(alt_baro)
        else:
            alt_ft = _integer(entry.get("alt_geom"))

        baro_rate = _integer(entry.get("baro_rate"))
        vrate_fpm = baro_rate
        if vrate_fpm is None:
            vrate_fpm = _integer(entry.get("geom_rate"))

        flight = _text(entry.get("flight"), strip=True)
        if flight == "":
            flight = None

        seen_s = _number(entry.get("seen"))
        seen_pos_s = _number(entry.get("seen_pos"))
        return Aircraft(
            hex=hex_code,
            flight=flight,
            lat=_number(entry.get("lat")),
            lon=_number(entry.get("lon")),
            alt_ft=alt_ft,
            on_ground=on_ground,
            speed_kt=_number(entry.get("gs")),
            track=_number(entry.get("track")),
            vrate_fpm=vrate_fpm,
            squawk=_text(entry.get("squawk")),
            category=_text(entry.get("category")),
            seen_s=seen_s if seen_s is not None else 0.0,
            seen_pos_s=seen_pos_s,
            rssi=_number(entry.get("rssi")),
            messages=_integer(entry.get("messages")) or 0,
            # No readsb, "type" é a origem do sinal; a aeronave fica em "r" e "t".
            registration=_text(entry.get("r")),
            type=_text(entry.get("t")),
        )
