"""Classificação da aeronave: helicóptero e segurança pública."""

import re

from .models import Aircraft, AircraftInfo

HELICOPTER_TYPES = frozenset({
    "A109", "A119", "A129", "A139", "A169", "A189", "ALO2",
    "AS32", "AS50", "AS55", "AS65",
    "B06", "B105", "B212", "B222", "B230", "B407", "B412", "B427", "B429", "B430", "B47G", "B47J", "B505", "BK17",
    "EC20", "EC25", "EC30", "EC35", "EC45", "EC55", "EC75",
    "EN28", "EN48", "FH11", "G2CA", "GAZL", "H125", "H130", "H135", "H145", "H155", "H160", "H175", "H215", "H225", "H269", "H500", "H525",
    "KA27", "MD52", "MD60", "MI8", "PSW4", "PUMA", "R22", "R44", "R66",
    "S51", "S55", "S58", "S58T", "S61", "S64", "S65", "S76", "S92", "H60", "SH4", "UH1", "UH60", "W139", "WLW2",
})


def identify(plane: Aircraft, info: AircraftInfo | None) -> Aircraft:
    """Completa `plane` com as bases locais. Altera e devolve o mesmo objeto."""
    if info:
        plane.registration = info.registration or plane.registration
        plane.type = info.type or plane.type
    kind, source = _kind(plane, info)
    plane.kind = kind
    plane.agency = info.agency if info else None
    if info:
        info.kind = kind
        info.kind_source = source
    return plane


def _kind(plane: Aircraft, info: AircraftInfo | None) -> tuple[str | None, str | None]:
    if info and info.kind_source == "admin":
        return info.kind, "admin"
    if info and info.kind_source == "anac" and info.kind == "helicopter":
        return "helicopter", "anac"
    type_code = re.sub(r"[^A-Z0-9]", "", (info.type if info and info.type else plane.type or "").upper())
    if type_code in HELICOPTER_TYPES:
        return "helicopter", "tipo"
    if (plane.category or "").upper() == "A7":
        return "helicopter", "categoria"
    return None, None
