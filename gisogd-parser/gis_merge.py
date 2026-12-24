"""Объединяет отдельные SHP в GeoJSON WGS 84, сохраняя атрибуты."""
from datetime import date
import io
import json
import math
import os
from pathlib import Path
import tempfile
import zipfile

from parser_core import Cancelled, checkpoints, shapefile_sets


def properties(record):
    return {key: (value.isoformat() if isinstance(value, date) else
                  None if isinstance(value, float) and not math.isfinite(value) else value)
            for key, value in record.as_dict().items()}


def geometry_to_wgs84(geometry, transformer):
    from shapely.geometry import MultiPolygon
    from shapely.geometry.polygon import orient
    from shapely.ops import transform
    from shapely.validation import make_valid

    polygon_input = geometry.geom_type in ("Polygon", "MultiPolygon")
    if geometry.is_empty:
        raise ValueError("Пустая геометрия SHP.")
    if not geometry.is_valid:
        geometry = make_valid(geometry)
    geometry = transform(transformer.transform, geometry)
    if not geometry.is_valid:
        geometry = make_valid(geometry)

    def polygons(item):
        if item.geom_type == "Polygon":
            return [orient(item, sign=1.0)]
        if item.geom_type in ("MultiPolygon", "GeometryCollection"):
            return [polygon for part in item.geoms for polygon in polygons(part)]
        return []

    parts = polygons(geometry)
    if polygon_input and not parts:
        raise ValueError("Полигон выродился при исправлении геометрии.")
    if parts:
        geometry = parts[0] if len(parts) == 1 else MultiPolygon(parts)
    if geometry.is_empty or not geometry.is_valid:
        raise ValueError("Не удалось получить корректную геометрию.")
    west, south, east, north = geometry.bounds
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        raise ValueError("Геометрия выходит за границы WGS 84. Проверь систему координат SHP.")
    return geometry


def archive_features(path, obj, layer, transformers, log):
    from pyproj import CRS, Transformer
    import shapefile
    from shapely.geometry import mapping, shape

    with zipfile.ZipFile(path) as archive:
        for files in shapefile_sets(archive):
            wkt = archive.read(files[".prj"]).decode("utf-8-sig").strip()
            encoding = "utf-8"
            if ".cpg" in files:
                encoding = archive.read(files[".cpg"]).decode("utf-8-sig").strip()
                encoding = f"cp{encoding}" if encoding.isdecimal() else encoding
                encoding = encoding or "utf-8"
            if wkt not in transformers:
                crs = CRS.from_wkt(wkt)
                transformer = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
                if "ballpark" in transformer.description.lower():
                    log(f"CRS {crs.name} · приближённое преобразование в WGS 84 по параметрам PRJ.")
                transformers[wkt] = transformer
            reader = shapefile.Reader(
                shp=io.BytesIO(archive.read(files[".shp"])),
                shx=io.BytesIO(archive.read(files[".shx"])),
                dbf=io.BytesIO(archive.read(files[".dbf"])),
                encoding=encoding,
            )
            with reader:
                for entry in reader.iterShapeRecords():
                    if entry.shape.shapeType == shapefile.NULL:
                        raise ValueError("В архиве есть запись без геометрии.")
                    geometry = geometry_to_wgs84(shape(entry.shape.__geo_interface__), transformers[wkt])
                    values = properties(entry.record)
                    values.update(gisogd_layer_id=layer.id, gisogd_orbis_id=obj.id, gisogd_layer_code=obj.code)
                    yield {"type": "Feature", "properties": values, "geometry": mapping(geometry)}


def merge_archives(archives, layer, target, cancel, log):
    count = 0
    transformers = {}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, prefix=".gisogd-", suffix=".tmp", delete=False
        ) as out:
            temporary = Path(out.name)
            out.write('{"type":"FeatureCollection","features":[\n')
            for obj, archive in archives:
                checkpoints(cancel)
                first = count
                try:
                    for feature in archive_features(archive, obj, layer, transformers, log):
                        checkpoints(cancel)
                        if count:
                            out.write(",\n")
                        json.dump(feature, out, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                        count += 1
                    if count == first:
                        raise ValueError("В архиве отсутствуют геометрии.")
                except Cancelled:
                    raise
                except Exception as exc:
                    raise ValueError(f"Не удалось объединить объект {obj.id}: {exc}") from exc
            if not count:
                raise ValueError("Слой пуст.")
            out.write("\n]}\n")
            out.flush()
            os.fsync(out.fileno())
        checkpoints(cancel)
        if target.exists():
            raise FileExistsError(f"{target.name} уже существует.")
        os.replace(temporary, target)
        return count
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
