"""Локальное сопоставление центроидов ЕГРОКН с полигонами ГИС ОГД."""
from collections import Counter, defaultdict
import json

from parser_core import atomic_json


def load_features(path, types):
    from pyproj import CRS
    from shapely.geometry import shape

    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        raise ValueError(f"{path.name}: ожидается GeoJSON FeatureCollection.")
    if data.get("crs"):
        definition = data["crs"]
        if definition.get("type") != "name" or not CRS.from_user_input(
            definition["properties"]["name"]
        ).equals(CRS.from_epsg(4326), ignore_axis_order=True):
            raise ValueError(f"{path.name}: преобразуй координаты в WGS 84.")
    features = data.get("features")
    if not isinstance(features, list) or not features:
        raise ValueError(f"{path.name}: нет объектов для сопоставления.")
    geometries = []
    for row, feature in enumerate(features, 1):
        try:
            geometry = shape(feature["geometry"])
            if geometry.geom_type not in types or geometry.is_empty or not geometry.is_valid:
                raise ValueError("проверь тип и корректность геометрии")
            west, south, east, north = geometry.bounds
            if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
                raise ValueError("координаты вне диапазона WGS 84")
            if feature.get("properties") is not None and not isinstance(feature["properties"], dict):
                raise ValueError("некорректные поля properties")
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{path.name}, запись {row}: {exc}.") from exc
        geometries.append(geometry)
    return data, geometries


def join_heritage(polygons_path, points_path, output):
    from shapely import STRtree

    output = output.expanduser().resolve()
    geojson = output / "ОКН_с_ЕГРОКН.geojson"
    report = output / "Сверка_ЕГРОКН.json"
    if geojson.exists() or report.exists():
        raise FileExistsError("В папке уже есть результаты привязки. Выбери другую папку.")
    polygon_data, polygons = load_features(polygons_path, {"Polygon", "MultiPolygon"})
    point_data, points = load_features(points_path, {"Point"})
    polygon_features, point_features = polygon_data["features"], point_data["features"]
    if any("egrkn_match" in (feature.get("properties") or {}) for feature in polygon_features):
        raise ValueError("Выбери исходный слой ГИС ОГД без поля egrkn_match.")

    tree = STRtree(polygons)
    by_polygon = defaultdict(list)
    by_point = []
    on_boundary = set()
    for point_index, point in enumerate(points):
        candidates = sorted(map(int, tree.query(point, predicate="intersects")))
        by_point.append(candidates)
        for polygon_index in candidates:
            by_polygon[polygon_index].append(point_index)
            if not polygons[polygon_index].contains(point):
                on_boundary.add((point_index, polygon_index))

    polygon_stats = Counter()
    for polygon_index, feature in enumerate(polygon_features):
        candidates = by_polygon[polygon_index]
        match = {"point_rows": [index + 1 for index in candidates]}
        if not candidates:
            match["status"] = "no_point"
        elif len(candidates) > 1 or len(by_point[candidates[0]]) > 1:
            match["status"] = "ambiguous"
        elif (candidates[0], polygon_index) in on_boundary:
            match["status"] = "boundary"
        else:
            match["status"] = "matched"
            match["record"] = point_features[candidates[0]].get("properties") or {}
        polygon_stats[match["status"]] += 1
        feature["properties"] = {**(feature.get("properties") or {}), "egrkn_match": match}

    point_stats = Counter()
    review = []
    for point_index, candidates in enumerate(by_point):
        if not candidates:
            status = "no_polygon"
        elif len(candidates) > 1 or len(by_polygon[candidates[0]]) > 1:
            status = "ambiguous"
        elif (point_index, candidates[0]) in on_boundary:
            status = "boundary"
        else:
            status = "matched"
        point_stats[status] += 1
        if status != "matched":
            feature = point_features[point_index]
            review.append({
                "point_row": point_index + 1,
                "status": status,
                "polygon_rows": [index + 1 for index in candidates],
                "geometry": feature["geometry"],
                "properties": feature.get("properties") or {},
            })

    output.mkdir(parents=True, exist_ok=True)
    atomic_json(geojson, polygon_data)
    atomic_json(report, {"polygons": polygon_stats, "points": point_stats, "review": review})
    return geojson, report, polygon_stats, len(review)
