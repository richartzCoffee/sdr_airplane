"""Voos sintéticos com a imperfeição dos dados reais: atraso, falhas e arredondamento."""

import math
import random
from dataclasses import dataclass, replace

from sdr_airplane.models import Aircraft

T0 = 1_798_206_000.0
KNOT = 1852 / 3600  # m/s
DEGREE = 111_195.0  # metros por grau de latitude
LIMITS = {"alt_ft": 75, "speed_kt": 5, "vrate_fpm": 320}


def distance(lat1, lon1, lat2, lon2) -> float:
    a, b = math.radians(lat1), math.radians(lat2)
    h = (
        math.sin((b - a) / 2) ** 2
        + math.cos(a) * math.cos(b) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


def angle(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


# Cada perfil devolve (velocidade, proa, razão de subida, no solo) no segundo t.
PROFILES = {
    "reto": lambda t: (450, 45, 0, False),
    "curva": lambda t: (250, 3 * t, 0, False),
    "subida-descida": lambda t: (300, 120, 1800 if t < 200 else -1500, False),
    "ondulacao": lambda t: (300, 120, 2000 * math.sin(t / 30), False),
    "proa-0-360": lambda t: (220, 12 * math.sin(t / 25), 0, False),
    "longitude-180": lambda t: (480, 90, 0, False),
    "latitude-alta": lambda t: (420, 60 + t / 10, 0, False),
    "no-solo": lambda t: (0 if 150 < t < 230 else 15, 90 * ((t // 60) % 4), 0, True),
    "pouso": lambda t: (140 if t < 200 else 40, 200, -800 if t < 200 else 0, t >= 200),
}
ORIGINS = {"longitude-180": (5.0, 179.85), "latitude-alta": (82.0, 15.0)}


def truth(name: str, seconds: int) -> list[Aircraft]:
    """Estado exato da aeronave a cada segundo."""
    lat, lon = ORIGINS.get(name, (-23.5, -46.6))
    alt = 35_000.0 if name in ("reto", "longitude-180", "latitude-alta") else 4_000.0
    result = []
    for t in range(seconds + 1):
        speed, track, rate, ground = PROFILES[name](t)
        result.append(
            Aircraft(
                hex="e4f001", flight="AZU7305", squawk="3464", category="A3", lat=lat,
                lon=(lon + 180) % 360 - 180, alt_ft=None if ground else round(alt),
                on_ground=ground, speed_kt=float(speed), track=track % 360,
                vrate_fpm=None if ground else round(rate),
            )
        )  # fmt: skip
        step = speed * KNOT / DEGREE
        lat += step * math.cos(math.radians(track))
        lon += step * math.sin(math.radians(track)) / math.cos(math.radians(lat))
        alt += rate / 60
    return result


def quantized(a: Aircraft, rng: random.Random) -> Aircraft:
    """Arredonda como o ADS-B: 25 pés, 1 nó, 64 pés/min e alguns metros na posição."""
    return replace(
        a,
        lat=round(a.lat + rng.uniform(-3, 3) / DEGREE, 6),
        lon=round(a.lon + rng.uniform(-3, 3) / DEGREE, 6),
        alt_ft=None if a.alt_ft is None else 25 * round((a.alt_ft + rng.uniform(-12, 12)) / 25),
        speed_kt=max(0.0, float(round(a.speed_kt + rng.uniform(-0.5, 0.5)))),
        track=round(a.track + rng.uniform(-0.2, 0.2), 1) % 360,
        vrate_fpm=(
            None if a.vrate_fpm is None else 64 * round((a.vrate_fpm + rng.uniform(-32, 32)) / 64)
        ),
    )


@dataclass
class Received:
    """O que o programa viu (`snapshots`) e os instantes em que cada dado chegou."""

    snapshots: list[tuple[float, Aircraft]]
    data: list[tuple[float, Aircraft]]
    positions: list[tuple[float, float, float]]


def receive(states: list[Aircraft], seed: int = 1, *, silence=range(0), all_messages=False):
    """Simula a recepção: nem todo segundo traz mensagem, e menos ainda traz posição."""
    rng = random.Random(seed)
    out = Received([], [], [])
    current, seen_at, pos_at = None, 0.0, None
    for t, state in enumerate(states):
        now = T0 + t
        if t not in silence and (all_messages or t == 0 or rng.random() < 0.8):
            noisy = quantized(state, rng)
            seen_at = now
            if all_messages or t == 0 or rng.random() < 0.7:
                pos_at = now
                out.positions.append((now, noisy.lat, noisy.lon))
            else:
                noisy = replace(noisy, lat=current.lat, lon=current.lon)
            current = noisy
            out.data.append((now, current))
        if now - seen_at <= 60:  # depois disso o estado ao vivo já a removeu
            pos_age = now - pos_at
            plane = replace(
                current, seen_s=now - seen_at, seen_pos_s=pos_age, stale=pos_age > 15
            )
            out.snapshots.append((now, plane))
    return out
