"""Командная строка парсера ГИС ОГД для macOS и Windows."""
import argparse
from pathlib import Path
import sys
from threading import Event

from chrome_session import Chrome, app_home
from parser_core import AccessError, LAYERS, LAYER_GROUPS, MOSCOW_BBOX, discover, prepare_tiles, run_layer, validate_bbox

CATALOG = {layer.id: layer for layer in LAYERS}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="показать список слоёв")
    join = commands.add_parser("join-egrkn", help="локально привязать центроиды ЕГРОКН к полигонам ОКН")
    join.add_argument("polygons", type=Path, help="полигональный GeoJSON ГИС ОГД")
    join.add_argument("centroids", type=Path, help="точечный GeoJSON ЕГРОКН")
    join.add_argument("--output", type=Path, required=True, metavar="DIR")
    for mode, help_text in (
        ("probe", "проверить ID объектов и коды экспорта на контрольных тайлах"),
        ("test", "выгрузить один объект на слой"),
        ("export", "выгрузить GeoJSON для выбранной области"),
        ("tiles", "подготовить кэш тайлов"),
    ):
        command = commands.add_parser(mode, help=help_text)
        command.add_argument("layers", nargs="+", choices=CATALOG.keys(), metavar="ID")
        command.add_argument("--refresh-tiles", action="store_true", help="обновить тайлы")
        if mode in ("export", "tiles"):
            command.add_argument("--bbox", nargs=4, type=float, default=MOSCOW_BBOX,
                                 metavar=("WEST", "SOUTH", "EAST", "NORTH"))
            command.add_argument("--zoom", type=int, choices=range(1, 17), metavar="Z")
        if mode in ("test", "export"):
            command.add_argument("--output", type=Path, required=True, metavar="DIR")
            command.add_argument("--refresh-archives", action="store_true")
        if mode == "export":
            command.add_argument("--limit", type=int, metavar="N", help="лимит объектов на слой")
    args = parser.parse_args()
    if args.command == "list":
        for category, layers in LAYER_GROUPS:
            print(f"\n{category}")
            for layer in layers:
                print(f"{layer.id}\t{layer.name}\tz={layer.zoom}")
        return 0
    if args.command == "join-egrkn":
        from heritage_join import join_heritage

        try:
            geojson, report, stats, review = join_heritage(args.polygons, args.centroids, args.output)
        except (ImportError, OSError, ValueError) as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f"Однозначно связаны: {stats['matched']} · точек для проверки: {review}")
        print(geojson)
        print(report)
        return 0
    bbox = getattr(args, "bbox", MOSCOW_BBOX)
    try:
        validate_bbox(bbox)
    except ValueError as exc:
        parser.error(str(exc))
    limit = getattr(args, "limit", None)
    if limit is not None and limit < 1:
        parser.error("--limit должен быть положительным")
    zoom = getattr(args, "zoom", None)
    output = getattr(args, "output", None)
    root = app_home()
    staging = root / "work"
    tile_cache = root / "tile-cache"
    cancel = Event()
    failed = False
    try:
        if output is not None:
            output.mkdir(parents=True, exist_ok=True)
            staging.mkdir(parents=True, exist_ok=True)
        with Chrome(cancel) as browser:
            for layer_id in dict.fromkeys(args.layers):
                layer = CATALOG[layer_id]
                try:
                    if args.command == "probe":
                        if layer.sample_tile is None:
                            print(f"{layer.id} · контрольный объект {layer.sample_id} · код {layer.code}")
                            continue
                        objects = discover(browser, layer, [layer.sample_tile], tile_cache, cancel, print,
                                           refresh=args.refresh_tiles)
                        if not objects:
                            raise ValueError("Контрольный тайл не содержит объектов этого слоя.")
                        for code in sorted({obj.code for obj in objects}):
                            ids = [obj.id for obj in objects if obj.code == code]
                            sample = ", ".join(map(str, ids[:5]))
                            print(f"{layer.id} · код {code} · объектов {len(ids)} · первые ID {sample}")
                    elif args.command == "tiles":
                        prepare_tiles(browser, layer, bbox, zoom, tile_cache, cancel, print,
                                      refresh=args.refresh_tiles)
                    else:
                        run_layer(browser, layer, bbox, zoom, limit, args.command == "test", output,
                                  staging, cancel, print, refresh=args.refresh_tiles,
                                  refresh_archives=args.refresh_archives)
                except AccessError:
                    raise
                except (ValueError, RuntimeError, OSError) as exc:
                    print(f"{layer.id} · {exc}", file=sys.stderr)
                    failed = True
    except (AccessError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
