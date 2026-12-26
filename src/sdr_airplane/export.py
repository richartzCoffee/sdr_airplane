"""Exportação de trajetos ADS-B para formatos portáveis."""

from __future__ import annotations

import csv
import html
import io
import json
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .models import AircraftInfo, RouteInfo
    from .recording import TrackPoint


SOURCE = "ADS-B captado por este radar"
ACCURACY_METERS = 60
ROUTE_NOTICE = "Rota estimada pelo indicativo, não é plano de voo."
_XML_FORBIDDEN = re.compile("[^\t\n\r -\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
KML_NAMESPACE = "http://www.opengis.net/kml/2.2"
GX_NAMESPACE = "http://www.google.com/kml/ext/2.2"


@dataclass
class Track:
    passage: dict
    points: list[TrackPoint]
    info: AircraftInfo | None
    route: RouteInfo | None


@dataclass(frozen=True)
class _Position:
    ts: float
    lat: float
    lon: float
    alt_ft: float | int | None
    on_ground: bool


def export(format: str, tracks: list[Track]) -> tuple[bytes, str, str]:
    """Devolve conteúdo, tipo MIME e extensão para os trajetos pedidos."""
    formats = {
        "csv": (_csv, "text/csv", "csv"),
        "geojson": (_geojson, "application/geo+json", "geojson"),
        "kml": (_kml, "application/vnd.google-earth.kml+xml", "kml"),
    }
    try:
        writer, mime, extension = formats[format.lower()]
    except (AttributeError, KeyError) as exc:
        raise ValueError("Formato de exportação desconhecido") from exc
    return writer(tracks), mime, extension


def _csv(tracks: list[Track]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=";", lineterminator="\r\n")
    writer.writerow(
        (
            "passage_id",
            "hex",
            "flight",
            "registration",
            "type",
            "kind",
            "agency",
            "timestamp_utc",
            "lat",
            "lon",
            "alt_ft",
            "alt_m",
            "speed_kt",
            "track",
            "on_ground",
            "source",
            "accuracy_m",
            "route_estimated",
        )
    )
    for track in tracks:
        passage = track.passage
        for point in track.points:
            writer.writerow(
                _csv_cell(value)
                for value in (
                    passage.get("id"),
                    passage.get("hex"),
                    passage.get("flight"),
                    _detail(track, "registration"),
                    _detail(track, "type"),
                    _detail(track, "kind"),
                    _detail(track, "agency"),
                    _iso(getattr(point, "ts", None)),
                    getattr(point, "lat", None),
                    getattr(point, "lon", None),
                    getattr(point, "alt_ft", None),
                    _meters(getattr(point, "alt_ft", None)),
                    getattr(point, "speed_kt", None),
                    getattr(point, "track", None),
                    getattr(point, "on_ground", None),
                    SOURCE,
                    ACCURACY_METERS,
                    _route_text(track.route),
                )
            )
    return stream.getvalue().encode("utf-8-sig")


def _geojson(tracks: list[Track]) -> bytes:
    features: list[dict[str, Any]] = []
    for track in tracks:
        properties = _properties(track)
        segments = _split_antimeridian(_position_segments(track.points))
        if not segments:
            features.append({"type": "Feature", "properties": properties, "geometry": None})
            continue
        for number, segment in enumerate(segments, start=1):
            feature_properties = dict(properties)
            feature_properties["segment"] = number
            coordinates = [_coordinates(point) for point in segment]
            geometry: dict[str, Any]
            if len(coordinates) == 1:
                geometry = {"type": "Point", "coordinates": coordinates[0]}
            else:
                geometry = {"type": "LineString", "coordinates": coordinates}
            features.append({"type": "Feature", "properties": feature_properties, "geometry": geometry})
    content = {
        "type": "FeatureCollection",
        "name": "Trajetos ADS-B",
        "source": SOURCE,
        "accuracy_m": ACCURACY_METERS,
        "route_notice": ROUTE_NOTICE,
        "features": features,
    }
    return json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _kml(tracks: list[Track]) -> bytes:
    ET.register_namespace("", KML_NAMESPACE)
    ET.register_namespace("gx", GX_NAMESPACE)
    root = ET.Element(_kml_tag("kml"))
    document = ET.SubElement(root, _kml_tag("Document"))
    ET.SubElement(document, _kml_tag("name")).text = "Trajetos ADS-B"
    ET.SubElement(document, _kml_tag("description")).text = _kml_description(None)
    metadata = ET.SubElement(document, _kml_tag("ExtendedData"))
    _kml_data(metadata, "source", SOURCE)
    _kml_data(metadata, "accuracy_m", str(ACCURACY_METERS))
    _kml_data(metadata, "route_notice", ROUTE_NOTICE)

    for track in tracks:
        segments = _split_antimeridian(_position_segments(track.points))
        if not segments:
            placemark = ET.SubElement(document, _kml_tag("Placemark"))
            ET.SubElement(placemark, _kml_tag("name")).text = _name(track, 1)
            ET.SubElement(placemark, _kml_tag("description")).text = _kml_description(track.route)
            extended = ET.SubElement(placemark, _kml_tag("ExtendedData"))
            for key, value in _properties(track).items():
                if value is not None:
                    _kml_data(extended, key, str(value))
        for number, segment in enumerate(segments, start=1):
            placemark = ET.SubElement(document, _kml_tag("Placemark"))
            ET.SubElement(placemark, _kml_tag("name")).text = _name(track, number)
            ET.SubElement(placemark, _kml_tag("description")).text = _kml_description(track.route)
            extended = ET.SubElement(placemark, _kml_tag("ExtendedData"))
            for key, value in _properties(track).items():
                if value is not None:
                    _kml_data(extended, key, str(value))
            line = ET.SubElement(placemark, _gx_tag("Track"))
            mode = "clampToGround" if all(point.on_ground for point in segment) else "absolute"
            ET.SubElement(line, _kml_tag("altitudeMode")).text = mode
            for point in segment:
                ET.SubElement(line, _kml_tag("when")).text = _iso(point.ts)
            # Sem altitude, repete a conhecida mais próxima: zero levaria o trajeto ao nível do mar.
            known = [_meters(point.alt_ft) for point in segment]
            altitude = next((value for value in known if value is not None), 0.0)
            for point, value in zip(segment, known, strict=True):
                altitude = altitude if value is None else value
                ET.SubElement(line, _gx_tag("coord")).text = f"{point.lon:.6f} {point.lat:.6f} {altitude:.1f}"
    for element in root.iter():
        if element.text:
            element.text = _XML_FORBIDDEN.sub("", element.text)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _detail(track: Track, name: str) -> Any:
    if track.info is not None:
        value = getattr(track.info, name, None)
        if value is not None:
            return value
    return track.passage.get(name)


def _route_text(route: RouteInfo | None) -> str:
    if route is None:
        return ROUTE_NOTICE
    origin = _airport(route.origin_icao, route.origin_name)
    destination = _airport(route.destination_icao, route.destination_name)
    if origin or destination:
        return f"{origin or '?'} → {destination or '?'}; {ROUTE_NOTICE}"
    return ROUTE_NOTICE


def _airport(icao: str | None, name: str | None) -> str | None:
    if icao and name:
        return f"{icao} ({name})"
    return icao or name


def _properties(track: Track) -> dict[str, Any]:
    passage = track.passage
    route = track.route
    return {
        "passage_id": passage.get("id"),
        "hex": passage.get("hex"),
        "flight": passage.get("flight"),
        "registration": _detail(track, "registration"),
        "type": _detail(track, "type"),
        "kind": _detail(track, "kind"),
        "agency": _detail(track, "agency"),
        "source": SOURCE,
        "accuracy_m": ACCURACY_METERS,
        "route_estimated": True,
        "route_notice": ROUTE_NOTICE,
        "route_callsign": getattr(route, "callsign", None),
        "route_airline": getattr(route, "airline", None),
        "route_origin": _airport(getattr(route, "origin_icao", None), getattr(route, "origin_name", None)),
        "route_destination": _airport(
            getattr(route, "destination_icao", None), getattr(route, "destination_name", None)
        ),
    }


def _description(route: RouteInfo | None) -> str:
    return f"Origem dos dados: {SOURCE}. Precisão: até {ACCURACY_METERS} m. {_route_text(route)}"


def _kml_description(route: RouteInfo | None) -> str:
    """O Google Earth mostra a descrição como HTML, e os nomes dos aeroportos vêm da internet."""
    return html.escape(_description(route), quote=False)


def _name(track: Track, number: int) -> str:
    identifier = track.passage.get("flight") or track.passage.get("registration") or track.passage.get("hex")
    return f"{identifier or 'Aeronave'} — trecho {number}"


def _position_segments(points: list[TrackPoint]) -> list[list[_Position]]:
    segments: list[list[_Position]] = []
    current: list[_Position] = []
    for point in points:
        position = _position(point)
        if position is None:
            if current:
                segments.append(current)
                current = []
            continue
        if current and getattr(point, "gap", False):
            segments.append(current)
            current = []
        current.append(position)
    if current:
        segments.append(current)
    return segments


def _position(point: TrackPoint) -> _Position | None:
    lat = getattr(point, "lat", None)
    lon = getattr(point, "lon", None)
    ts = getattr(point, "ts", None)
    if not _finite(lat) or not _finite(lon) or not _finite(ts):
        return None
    return _Position(
        float(ts),
        float(lat),
        float(lon),
        getattr(point, "alt_ft", None),
        bool(getattr(point, "on_ground", False)),
    )


def _split_antimeridian(segments: list[list[_Position]]) -> list[list[_Position]]:
    result: list[list[_Position]] = []
    for segment in segments:
        current = [segment[0]]
        for previous, point in zip(segment, segment[1:]):
            delta = point.lon - previous.lon
            if delta < -180:
                boundary, opposite, unwrapped = 180.0, -180.0, point.lon + 360
            elif delta > 180:
                boundary, opposite, unwrapped = -180.0, 180.0, point.lon - 360
            else:
                current.append(point)
                continue
            fraction = (boundary - previous.lon) / (unwrapped - previous.lon)
            if fraction <= 0 or fraction >= 1:
                result.append(current)
                current = [point]
                continue
            crossing = _interpolate(previous, point, fraction)
            current.append(replace(crossing, lon=boundary))
            result.append(current)
            current = [replace(crossing, lon=opposite), point]
        result.append(current)
    return result


def _interpolate(first: _Position, second: _Position, fraction: float) -> _Position:
    altitude: float | int | None
    if first.alt_ft is None or second.alt_ft is None:
        altitude = None
    else:
        altitude = first.alt_ft + (second.alt_ft - first.alt_ft) * fraction
    return _Position(
        first.ts + (second.ts - first.ts) * fraction,
        first.lat + (second.lat - first.lat) * fraction,
        first.lon + (second.lon - first.lon) * fraction,
        altitude,
        first.on_ground if fraction < 0.5 else second.on_ground,
    )


def _coordinates(point: _Position) -> list[float]:
    coordinates = [point.lon, point.lat]
    altitude = _meters(point.alt_ft)
    if altitude is not None:
        coordinates.append(altitude)
    return coordinates


def _meters(feet: Any) -> float | None:
    if not _finite(feet):
        return None
    return round(float(feet) * 0.3048, 1)


def _iso(value: Any) -> str:
    if not _finite(value):
        return ""
    return datetime.fromtimestamp(float(value), UTC).isoformat().replace("+00:00", "Z")


def _number(value: Any) -> str:
    if not _finite(value):
        return ""
    return str(value)


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if _finite(value):
        return _number(value)
    text = str(value)
    if text.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _kml_tag(name: str) -> str:
    return f"{{{KML_NAMESPACE}}}{name}"


def _gx_tag(name: str) -> str:
    return f"{{{GX_NAMESPACE}}}{name}"


def _kml_data(parent: ET.Element, name: str, value: str) -> None:
    data = ET.SubElement(parent, _kml_tag("Data"), name=name)
    ET.SubElement(data, _kml_tag("value")).text = value
