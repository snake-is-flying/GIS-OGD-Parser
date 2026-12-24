"""Обнаружение объектов UTFGrid, скачивание ZIP и сборка GeoJSON."""
from __future__ import annotations

import base64
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import random
import re
from shutil import rmtree
import tempfile
from urllib.parse import urlencode
import zipfile

SITE = "https://gisogd.mos.ru"
TILE_ENDPOINT = SITE + "/gis/tms/gisogd/isogd/"
EXPORT_ENDPOINT = SITE + "/isogd/front/api/orbisclient/export"
MOSCOW_BBOX = (36.80, 55.10, 37.98, 56.02)
GRID_FIELDS = "orbis_id_ru,name_ru,linelineco_ru,type,doc_ru,airport_name_ru,num_utv_ru,text_ru,histobject_ru"
POINTS_PER_OBJECT = 5


@dataclass(frozen=True)
class Tile:
    z: int
    x: int
    y: int  # TMS


@dataclass(frozen=True)
class Layer:
    id: str
    code: str | None
    name: str
    filename: str
    sample_id: int | None
    sample_tile: Tile | None
    zoom: int = 12
    grid_fields: str | None = None


SUPPLIED_GRID_FIELDS = "orbis_id_ru,name_ru,linelineco_ru,airport_name_ru,num_utv_ru,doc_ru,text_ru,histobject_ru"


def catalog_layer(layer_id, name, filename, tile):
    return Layer(layer_id, None, name, filename, None, tile,
                 zoom=tile.z, grid_fields=SUPPLIED_GRID_FIELDS)


LAYER_GROUPS = (
    ("Планирование и строительство", (
        Layer("3851", "pzz_krt_virtual", "Комплексное развитие территорий", "КРТ", 1770, None),
        Layer("3209", "pmtgk", "Границы кварталов", "Границы_кварталов", 19506, Tile(11, 1237, 1408)),
        catalog_layer("3277", "Красные линии", "Красные_линии", Tile(13, 4954, 5625)),
        catalog_layer("3213", "Градостроительные планы земельных участков", "ГПЗУ", Tile(10, 620, 704)),
        catalog_layer("3218", "Объекты с разрешением на строительство",
                      "Разрешения_на_строительство", Tile(15, 19809, 22523)),
        catalog_layer("3221", "Объекты с разрешением на ввод в эксплуатацию",
                      "Разрешения_на_ввод", Tile(12, 2476, 2815)),
        catalog_layer("3826", "Объекты капитального строительства, предполагаемые к сносу",
                      "ОКС_к_сносу", Tile(12, 2478, 2812)),
    )),
    ("Культурное наследие", (
        Layer("3447", "virtual1534", "Границы и режимы использования территорий ОКН",
              "ОКН", 1163, Tile(11, 1239, 1407)),
        Layer("3854", "virtual994", "Объекты археологии", "Объекты_археологии", 8870, Tile(11, 1238, 1407)),
        Layer("4444", "virtual995", "Объекты, исключённые из единого реестра",
              "Исключённые_из_реестра_ОКН", 6985, Tile(11, 1238, 1407)),
        catalog_layer("3440", "Территория зоны строгого регулирования застройки",
                      "Зоны_строгого_регулирования_застройки", Tile(10, 617, 704)),
        catalog_layer("3857", "Территория зоны регулирования застройки и хозяйственной деятельности",
                      "Зоны_регулирования_застройки_и_хоздеятельности", Tile(10, 617, 703)),
    )),
    ("Инфраструктура", (
        catalog_layer("3563", "Границы охранных зон объектов электроэнергетики",
                      "Охранные_зоны_электроэнергетики", Tile(10, 619, 703)),
        catalog_layer("4379", "Границы охранных зон гидроэнергетических объектов",
                      "Охранные_зоны_гидроэнергетики", Tile(10, 618, 703)),
        catalog_layer("3562", "Границы охранных зон трубопроводов",
                      "Охранные_зоны_трубопроводов", Tile(10, 618, 703)),
    )),
    ("Водные ограничения", (
        catalog_layer("3553", "Границы водоохранных зон", "Водоохранные_зоны", Tile(10, 617, 703)),
        catalog_layer("3552", "Границы прибрежных защитных полос",
                      "Прибрежные_защитные_полосы", Tile(10, 618, 704)),
        catalog_layer("3551", "Границы береговых полос", "Береговые_полосы", Tile(12, 2476, 2816)),
    )),
)
LAYERS = tuple(layer for _, layers in LAYER_GROUPS for layer in layers)


@dataclass(frozen=True)
class Object:
    id: int
    code: str


class Cancelled(Exception):
    pass


class AccessError(RuntimeError):
    pass


def checkpoints(cancel, minimum=0, maximum=0):
    if cancel.wait(random.uniform(minimum, maximum)):
        raise Cancelled("Выгрузка остановлена.")


def validate_bbox(bbox):
    west, south, east, north = bbox
    if not (-180 <= west < east <= 180 and -85.05112878 <= south < north <= 85.05112878):
        raise ValueError("Укажите границы как запад, юг, восток, север в градусах WGS 84.")


def bbox_tiles(bbox, z):
    validate_bbox(bbox)
    west, south, east, north = bbox
    n = 2**z

    def x(lon):
        return max(0, min(n - 1, math.floor((lon + 180) * n / 360)))

    def y(lat):
        return max(0, min(n - 1, math.floor(
            (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) * n / 2
        )))

    columns = range(x(west), x(east) + 1)
    rows = range(y(north), y(south) + 1)
    if len(columns) * len(rows) > 100_000:
        raise ValueError("Расчёт охватывает больше 100 000 тайлов. Уменьши масштаб или область.")
    return [Tile(z, col, n - 1 - row) for col in columns for row in rows]


def tile_url(layer, tile):
    return TILE_ENDPOINT + "?" + urlencode({
        "layers": layer.id, "x": tile.x, "y": tile.y, "z": tile.z,
        "lng": "ru", "grid": 1, "grid_fields": layer.grid_fields or GRID_FIELDS,
    })


def parse_tile(payload, tile, layer):
    """Повторяет декодирование UTFGrid и выбор центров ячеек из блокнота."""
    if not isinstance(payload, dict):
        raise ValueError("Ответ сервера имеет формат, отличный от UTFGrid.")
    grid, keys, data = (payload.get(key) for key in ("grid", "keys", "data"))
    if data in (None, []) and isinstance(keys, list) and len(keys) <= 1:
        data = {}
    if not isinstance(grid, list) or not isinstance(keys, list) or not isinstance(data, dict):
        raise ValueError("В ответе отсутствуют поля grid, keys или data.")
    if not all(isinstance(row, str) for row in grid):
        raise ValueError("Некорректные строки UTFGrid.")
    cols = max(map(len, grid), default=0)
    n = 2**tile.z
    result = defaultdict(list)
    for row, line in enumerate(grid):
        for col, char in enumerate(line):
            code = ord(char)
            index = code - (code >= 93) - (code >= 35) - 32
            if not 0 < index < len(keys):
                continue
            item = data.get(str(keys[index]))
            if not isinstance(item, dict) or str(item.get("layer_id")) != layer.id:
                continue
            raw_id = str(item.get("orbis_id", ""))
            code = item.get("layer") or layer.code
            if not re.fullmatch(r"[0-9]+", raw_id) or not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_]+", code):
                raise ValueError(f"Некорректный ID объекта или отсутствует код экспорта в слое {layer.id}.")
            obj = Object(int(raw_id), code)
            if len(result[obj]) < POINTS_PER_OBJECT:
                lon = (tile.x + (col + 0.5) / cols) / n * 360 - 180
                y_xyz = n - 1 - tile.y + (row + 0.5) / len(grid)
                lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y_xyz / n))))
                result[obj].append((round(lon, 8), round(lat, 8)))
    return result


def atomic_json(path, value):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".json-", suffix=".tmp", delete=False,
        ) as file:
            temporary = Path(file.name)
            json.dump(value, file, ensure_ascii=False, allow_nan=False)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def tile_cache_path(cache_root, layer, tile, url):
    # Полный URL учитывает все параметры запроса, включая список полей.
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return cache_root / layer.id / str(tile.z) / str(tile.x) / f"{tile.y}-{digest[:20]}.json"


def read_cached_tile(path, tile, layer):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload, parse_tile(payload, tile, layer)
    except (OSError, ValueError, TypeError):
        return None


def discover(browser, layer, tiles, cache_root, cancel, log, *, refresh=False, work=None):
    found = defaultdict(list)
    cached_count = downloaded = errors = consecutive = 0
    try:
        for index, tile in enumerate(tiles, 1):
            checkpoints(cancel)
            url = tile_url(layer, tile)
            cache = tile_cache_path(cache_root, layer, tile, url)
            try:
                local = None if refresh else read_cached_tile(cache, tile, layer)
                if local is None and not refresh and work is not None:
                    legacy = work / f"z{tile.z}_x{tile.x}_y{tile.y}.json"
                    local = read_cached_tile(legacy, tile, layer)
                    if local is not None:
                        cache.parent.mkdir(parents=True, exist_ok=True)
                        atomic_json(cache, local[0])
                if local is not None:
                    _, objects = local
                    cached_count += 1
                else:
                    payload = json.loads(browser.fetch(url))
                    objects = parse_tile(payload, tile, layer)
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    atomic_json(cache, payload)
                    downloaded += 1
                    checkpoints(cancel, 2, 4)
                for obj, points in objects.items():
                    found[obj] = list(dict.fromkeys(found[obj] + points))[:POINTS_PER_OBJECT]
                consecutive = 0
            except (Cancelled, AccessError):
                raise
            except Exception as exc:
                errors += 1
                consecutive += 1
                log(f"z{tile.z} x{tile.x} y{tile.y}: {exc}")
                if consecutive >= 5:
                    break
            if index % 20 == 0 and index < len(tiles):
                log(f"Тайлы {index}/{len(tiles)} · кэш {cached_count} · скачано {downloaded}")
    finally:
        log(f"Тайлы · из кэша {cached_count} · скачано {downloaded} · ошибок {errors} · запланировано {len(tiles)}")

    if work is not None:
        atomic_json(work / "discovery.json", [
            {"orbis_id": obj.id, "layer": obj.code, "points": points} for obj, points in found.items()
        ])
    if errors:
        raise RuntimeError(f"Поиск неполный. Ошибок тайлов: {errors}. Повтори запуск для этого слоя.")
    return sorted(found, key=lambda obj: (obj.id, obj.code))


def prepare_tiles(browser, layer, bbox, zoom, cache_root, cancel, log, *, refresh=False):
    tiles = bbox_tiles(bbox, zoom or layer.zoom)
    log(f"{layer.id} · {layer.name} · тайлов для подготовки: {len(tiles)}")
    discover(browser, layer, tiles, cache_root, cancel, log, refresh=refresh)


def compare_tile_zooms(layer, bbox, cache_root, cancel, log):
    log(f"{layer.id} · {layer.name}")
    ids = {}
    complete = True
    for zoom in (11, 12):
        tiles = bbox_tiles(bbox, zoom)
        found = set()
        available = 0
        for tile in tiles:
            checkpoints(cancel)
            url = tile_url(layer, tile)
            cached = read_cached_tile(tile_cache_path(cache_root, layer, tile, url), tile, layer)
            if cached is not None:
                available += 1
                found.update(obj.id for obj in cached[1])
        ids[zoom] = found
        log(f"Масштаб {zoom} · тайлы в кэше {available}/{len(tiles)} · ID объектов {len(found)}")
        complete = complete and available == len(tiles)
    if not complete:
        raise ValueError("Для сравнения подготовь кэш обоих масштабов для этой области.")
    log(f"Общих ID: {len(ids[11] & ids[12])}")
    for zoom, other in ((11, 12), (12, 11)):
        difference = sorted(ids[zoom] - ids[other])
        log(f"Только на масштабе {zoom}: {len(difference)}")
        for start in range(0, len(difference), 25):
            log(", ".join(map(str, difference[start:start + 25])))


def shapefile_sets(archive):
    members = {}
    for item in archive.infolist():
        if item.is_dir():
            continue
        entry = PurePosixPath(item.filename)
        suffix = entry.suffix.lower()
        if suffix not in {".shp", ".dbf", ".shx", ".prj", ".cpg"}:
            continue
        files = members.setdefault(str(entry.with_suffix("")).casefold(), {})
        if suffix in files:
            raise ValueError("Архив содержит повторяющееся имя компонента SHP.")
        files[suffix] = item
    result = [files for files in members.values() if ".shp" in files]
    if not result or any(not {".shp", ".shx", ".dbf", ".prj"} <= files.keys() for files in result):
        raise ValueError("В ZIP отсутствует комплект SHP, SHX, DBF и PRJ.")
    return result


def validate_zip(content):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        shapefile_sets(archive)
        if archive.testzip() is not None:
            raise ValueError("Ошибка CRC в архиве SHP.")


def read_cached_zip(path):
    try:
        content = path.read_bytes()
        validate_zip(content)
        return content
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile):
        return None


def save_archive(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".archive-", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def download_objects(browser, objects, work, archive_cache, cancel, log, *, refresh=False):
    archives = []
    failed = []
    cached_count = downloaded = consecutive = 0
    try:
        for index, obj in enumerate(objects, 1):
            checkpoints(cancel)
            name = f"{obj.code}_{obj.id}.zip"
            path = archive_cache / name
            try:
                content = None if refresh else read_cached_zip(path)
                if content is None and not refresh:
                    content = read_cached_zip(work / name)
                    if content is not None:
                        save_archive(path, content)
                if content is not None:
                    cached_count += 1
                else:
                    log(f"ZIP {index}/{len(objects)} · скачиваю ID {obj.id}")
                    content = base64.b64decode(
                        browser.fetch(f"{EXPORT_ENDPOINT}/{obj.code}/{obj.id}", binary=True), validate=True
                    )
                    validate_zip(content)
                    save_archive(path, content)
                    downloaded += 1
                    checkpoints(cancel, 2.5, 5)
                archives.append((obj, path))
                consecutive = 0
            except (AccessError, Cancelled):
                raise
            except Exception as exc:
                failed.append(f"{obj.id}: {exc}")
                log(f"Ошибка ZIP · {failed[-1]}")
                consecutive += 1
                if consecutive >= 5:
                    break
    finally:
        log(f"ZIP · из кэша {cached_count} · скачано {downloaded} · ошибок {len(failed)} · запланировано {len(objects)}")
    if failed:
        atomic_json(work / "download_errors.json", failed)
        raise RuntimeError(f"Готово {len(archives)} из {len(objects)} ZIP. Итоговый слой не записан.")
    return archives


@contextmanager
def job_lock(path):
    # Блокировка снимается ОС, в том числе после аварийного выхода.
    with path.open("a+b") as file:
        if file.tell() == 0:
            file.write(b"0")
            file.flush()
        file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Эта выгрузка уже запущена в другом окне.") from exc
        yield


def run_layer(browser, layer, bbox, zoom, limit, control, output, staging, cancel, log,
              *, refresh=False, refresh_archives=False):
    target = output / f"{layer.filename}.geojson"
    output_key = hashlib.sha256(str(target.resolve()).encode("utf-8")).hexdigest()[:24]
    settings = json.dumps([layer.id, bbox, zoom, limit, control, layer.grid_fields or GRID_FIELDS])
    settings_key = hashlib.sha256(settings.encode("utf-8")).hexdigest()[:12]
    job = staging / f"{layer.id}-{output_key}-{settings_key}"
    with job_lock(staging / f"{output_key}.lock"):
        if target.exists():
            raise FileExistsError(f"{target.name} уже существует. Выбери другую папку.")
        if job.exists():
            log(f"{layer.id} · продолжаю сохранённую выгрузку")
        job.mkdir(exist_ok=True)
        return process_layer(browser, layer, bbox, zoom, limit, control, target, job,
                             staging.with_name("tile-cache"), staging.with_name("object-cache") / layer.id,
                             cancel, log, refresh=refresh, refresh_archives=refresh_archives)


def process_layer(browser, layer, bbox, zoom, limit, control, target, job, cache_root, archive_cache,
                  cancel, log, *, refresh=False, refresh_archives=False):
    from gis_merge import merge_archives

    log(f"{layer.id} · {layer.name}")
    try:
        if control and layer.sample_id is None:
            objects = discover(browser, layer, [layer.sample_tile], cache_root, cancel, log,
                               refresh=refresh, work=job)[:1]
            if not objects:
                raise ValueError(f"Контрольный тайл не содержит объектов слоя {layer.id}.")
        elif control:
            obj = Object(layer.sample_id, layer.code)
            if layer.sample_tile:
                found = discover(browser, layer, [layer.sample_tile], cache_root, cancel, log,
                                 refresh=refresh, work=job)
                if obj not in found:
                    raise ValueError(f"Контрольный объект {obj.id} отсутствует в ответе карты.")
            objects = [obj]
        else:
            tiles = bbox_tiles(bbox, zoom or layer.zoom)
            log(f"Тайлов для проверки: {len(tiles)}")
            objects = discover(browser, layer, tiles, cache_root, cancel, log, refresh=refresh, work=job)
            log(f"Найдено уникальных объектов: {len(objects)}")
            if limit:
                objects = objects[:limit]
        if not objects:
            log("В границах поиска объекты не найдены.")
            rmtree(job)
            return None
        archives = download_objects(browser, objects, job, archive_cache, cancel, log,
                                    refresh=refresh_archives)
        count = merge_archives(archives, layer, target, cancel, log)
        try:
            rmtree(job)
        except OSError as exc:
            log(f"GeoJSON готов. Не удалось удалить временную папку {job}: {exc}")
        log(f"Готово · {target.name} · ZIP {len(archives)}/{len(objects)} · геометрий {count}")
        return target
    except Exception:
        log(f"Материалы незавершённой выгрузки: {job}")
        raise
