#!/usr/bin/env python3
"""Графическое окно выгрузки слоёв ГИСОГД."""
import os
from pathlib import Path
import platform
from queue import Empty, Queue
import subprocess
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from chrome_session import Chrome, app_home
from parser_core import (
    AccessError, Cancelled, LAYERS, LAYER_GROUPS, MOSCOW_BBOX, compare_tile_zooms, prepare_tiles, run_layer, validate_bbox,
)


WINDOW_TITLE = "ГИС ОГД - Парсер"


class Application:
    def __init__(self, root):
        self.root = root
        self.staging = app_home() / "work"
        self.events = Queue()
        self.cancel = Event()
        self.running = False
        self.close_pending = False
        self.selected = [tk.BooleanVar(value=index == 0) for index in range(len(LAYERS))]
        self.mode = tk.StringVar(value="control")
        self.refresh_tiles = tk.BooleanVar(value=False)
        self.refresh_archives = tk.BooleanVar(value=False)
        self.output = tk.StringVar(value=str(Path.home() / "Documents" / "ГИСОГД"))
        self.bbox = tk.StringVar(value=", ".join(map(str, MOSCOW_BBOX)))
        self.zoom = tk.StringVar()
        self.limit = tk.StringVar()
        self.status = tk.StringVar(value="Парсер подключится к открытой вкладке ГИСОГД при выгрузке.")
        root.title(WINDOW_TITLE)
        root.geometry("840x840")
        root.minsize(650, 670)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.build_window()
        root.after(100, self.poll)

    def build_window(self):
        backdrop = tk.Canvas(self.root, highlightthickness=0, borderwidth=0, background="#1c2a23")
        backdrop.place(relwidth=1, relheight=1)
        background_path = Path(__file__).with_name("background.png")
        try:
            self.background_image = tk.PhotoImage(master=self.root, file=str(background_path))
        except tk.TclError:
            self.background_image = None
        header_height = 72
        if self.background_image is not None:
            image = backdrop.create_image(0, 0, image=self.background_image, anchor="n")
            backdrop.bind("<Configure>", lambda event: backdrop.coords(image, event.width // 2, 0))
            header_height = 104
        title = backdrop.create_text(24, header_height // 2, text=WINDOW_TITLE, anchor="w",
                                     font=("TkDefaultFont", 19, "bold"), fill="white")
        left, top, right, bottom = backdrop.bbox(title)
        title_background = backdrop.create_rectangle(left - 8, top - 4, right + 8, bottom + 4,
                                                     fill="#1c2a23", outline="")
        backdrop.tag_lower(title_background, title)

        panel = ttk.Frame(self.root, padding=(12, 10))
        panel.pack(fill="both", expand=True, padx=16, pady=(header_height, 12))
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(6, weight=1)
        chrome_script = {
            "Windows": "Chrome-Windows.cmd",
            "Darwin": "Chrome-macOS.command",
        }.get(platform.system())
        chrome_window = "открыто новое окно для входа"
        if chrome_script:
            chrome_window += f" через файл {chrome_script}"
        instructions = ttk.Label(
            panel,
            text=(
                "Перед тем, как запустить процесс выгрузки слоев, убедись, что:\n"
                f"1. Все окна браузера Chrome закрыты и {chrome_window}.\n"
                "2. Совершен вход в систему ГИС ОГД.\n"
                "3. Открыта карта Москвы."
            ),
            justify="left",
        )
        instructions.grid(row=1, sticky="ew", pady=(0, 6))
        instructions.bind("<Configure>", lambda event: instructions.configure(wraplength=event.width))

        layers = ttk.LabelFrame(panel, text="Слои", padding=(10, 5))
        layers.grid(row=2, sticky="ew", pady=5)
        tabs = ttk.Notebook(layers)
        tabs.pack(fill="x")
        selection = {layer.id: selected for layer, selected in zip(LAYERS, self.selected)}
        for category, group in LAYER_GROUPS:
            tab = ttk.Frame(tabs, padding=6)
            tabs.add(tab, text=category)
            for layer in group:
                ttk.Checkbutton(tab, text=f"{layer.name} ({layer.id})",
                                variable=selection[layer.id]).pack(anchor="w")

        options = ttk.LabelFrame(panel, text="Параметры выгрузки", padding=(10, 8))
        options.grid(row=3, sticky="ew", pady=5)
        options.columnconfigure(1, weight=1)
        modes = (
            ("Контроль · один известный объект на слой", "control"),
            ("Поиск и выгрузка в заданных границах", "export"),
            ("Подготовить кэш тайлов", "tiles"),
            ("Сравнить масштабы 11 и 12 по кэшу", "compare"),
        )
        for row, (label, mode) in enumerate(modes):
            ttk.Radiobutton(options, text=label, variable=self.mode, value=mode,
                            command=self.update_options).grid(row=row, columnspan=3, sticky="w")
        self.refresh_tiles_button = ttk.Checkbutton(options, text="Обновить ранее сохранённые тайлы",
                                                    variable=self.refresh_tiles)
        self.refresh_tiles_button.grid(row=4, columnspan=3, sticky="w")
        self.refresh_archives_button = ttk.Checkbutton(options, text="Обновить архивы геометрии (ZIP)",
                                                       variable=self.refresh_archives)
        self.refresh_archives_button.grid(row=5, columnspan=3, sticky="w")
        self.entries = []
        settings = (
            ("Широта и долгота границ области\nДолгота запада, широта юга,\nдолгота востока, широта севера", self.bbox),
            ("Масштаб (по умолчанию для слоя)", self.zoom),
            ("Лимит на слой (пусто — все)", self.limit),
            ("Папка GeoJSON", self.output),
        )
        for row, (label, variable) in enumerate(settings, start=6):
            ttk.Label(options, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=2)
            entry = ttk.Entry(options, textvariable=variable)
            entry.grid(row=row, column=1, sticky="ew", pady=2)
            self.entries.append(entry)
        self.choose_button = ttk.Button(options, text="Выбрать…", command=self.choose_output)
        self.choose_button.grid(row=9, column=2, padx=(8, 0))

        actions = ttk.Frame(panel)
        actions.grid(row=4, sticky="ew", pady=6)
        self.start_button = ttk.Button(actions, text="Выгрузить", command=self.start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(actions, text="Остановить", command=self.cancel.set, state="disabled")
        self.stop_button.pack(side="left", padx=6)
        ttk.Button(actions, text="Открыть папку", command=self.reveal_output).pack(side="right")
        self.spinner = ttk.Progressbar(panel, mode="indeterminate")
        self.spinner.grid(row=5, sticky="ew", pady=4)
        activity = ttk.Frame(panel)
        activity.grid(row=6, sticky="nsew", pady=(4, 0))
        activity.rowconfigure(0, weight=1)
        activity.columnconfigure(0, weight=1)
        self.log = tk.Text(activity, height=5, wrap="word", state="disabled")
        self.log.grid(sticky="nsew")
        scroll = ttk.Scrollbar(activity, command=self.log.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=scroll.set)
        ttk.Label(panel, textvariable=self.status, wraplength=770).grid(row=7, sticky="w", pady=(7, 0))
        self.update_options()

    def update_options(self):
        mode = self.mode.get()
        exports_geometry = mode in ("control", "export")
        enabled = (mode != "control", mode in ("export", "tiles"), mode == "export", exports_geometry)
        for entry, active in zip(self.entries, enabled):
            entry.configure(state="normal" if active else "disabled")
        self.choose_button.configure(state="normal" if exports_geometry else "disabled")
        self.refresh_tiles_button.configure(state="disabled" if mode == "compare" else "normal")
        self.refresh_archives_button.configure(state="normal" if exports_geometry else "disabled")
        labels = {"tiles": "Сохранить тайлы", "compare": "Сравнить масштабы"}
        self.start_button.configure(text=labels.get(mode, "Выгрузить"))

    def choose_output(self):
        directory = filedialog.askdirectory(parent=self.root)
        if directory:
            self.output.set(directory)

    def reveal_output(self):
        path = Path(self.output.get()).expanduser().resolve()
        if not path.is_dir():
            messagebox.showinfo("Папка выгрузки", "Папка появится после запуска выгрузки.")
        elif platform.system() == "Windows":
            os.startfile(path)
        else:
            subprocess.Popen(["open" if platform.system() == "Darwin" else "xdg-open", str(path)])

    def start(self):
        if self.running:
            return
        try:
            layers = [layer for layer, selected in zip(LAYERS, self.selected) if selected.get()]
            if not layers:
                raise ValueError("Выбери один или несколько слоёв.")
            mode = self.mode.get()
            refresh = self.refresh_tiles.get()
            output = None
            if mode in ("control", "export"):
                import pyproj
                import shapefile
                import shapely

                if not self.output.get().strip():
                    raise ValueError("Укажи папку для GeoJSON.")
                output = Path(self.output.get().strip()).expanduser().resolve()
            bbox, zoom, limit = MOSCOW_BBOX, None, None
            if mode != "control":
                bbox = tuple(float(x.strip()) for x in self.bbox.get().split(","))
                if len(bbox) != 4:
                    raise ValueError("Укажи четыре координаты: долготу запада, широту юга, "
                                     "долготу востока и широту севера.")
                validate_bbox(bbox)
            if mode in ("export", "tiles") and self.zoom.get().strip():
                zoom = int(self.zoom.get())
                if not 1 <= zoom <= 16:
                    raise ValueError("Масштаб должен быть от 1 до 16.")
            if mode == "export" and self.limit.get().strip():
                limit = int(self.limit.get())
                if limit < 1:
                    raise ValueError("Лимит должен быть положительным.")
            if output is not None:
                existing = [layer.filename for layer in layers if (output / f"{layer.filename}.geojson").exists()]
                if existing:
                    raise ValueError("В папке уже есть GeoJSON для: " + ", ".join(existing) + ". Выбери другую папку.")
                output.mkdir(parents=True, exist_ok=True)
                self.staging.mkdir(parents=True, exist_ok=True)
        except ImportError as exc:
            messagebox.showerror("Зависимости", f"Запусти приложение через установочный файл из архива.\n{exc}")
            return
        except (OSError, ValueError) as exc:
            messagebox.showerror("Параметры выгрузки", str(exc), parent=self.root)
            return
        self.cancel.clear()
        self.running = True
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        statuses = {"tiles": "Сохраняю тайлы…", "compare": "Сравниваю масштабы по кэшу…"}
        self.status.set(statuses.get(mode, "Выгрузка выполняется…"))
        self.spinner.start()
        refresh_archives = self.refresh_archives.get()
        Thread(target=self.work, args=(layers, bbox, zoom, limit, mode, output, refresh, refresh_archives),
               daemon=True).start()

    def work(self, layers, bbox, zoom, limit, mode, output, refresh, refresh_archives=False):
        count = errors = 0
        labels = {"tiles": "Слоёв с готовым кэшем", "compare": "Слоёв сравнено"}
        label = labels.get(mode, "Готовых GeoJSON")

        def log(message):
            self.events.put(("log", message))

        cache_root = self.staging.with_name("tile-cache")
        try:
            if mode == "tiles":
                log(f"Кэш тайлов · {cache_root}")
            with Chrome(self.cancel) as browser:
                for layer in layers:
                    try:
                        if mode == "tiles":
                            prepare_tiles(browser, layer, bbox, zoom, cache_root, self.cancel, log, refresh=refresh)
                            count += 1
                        elif mode == "compare":
                            compare_tile_zooms(layer, bbox, cache_root, self.cancel, log)
                            count += 1
                        else:
                            result = run_layer(browser, layer, bbox, zoom, limit, mode == "control",
                                               output, self.staging, self.cancel, log, refresh=refresh,
                                               refresh_archives=refresh_archives)
                            count += result is not None
                    except (AccessError, Cancelled):
                        raise
                    except Exception as exc:
                        errors += 1
                        log(f"{layer.id} · {exc}")
            summary = f"{label}: {count} · слоёв с ошибками: {errors}"
        except Cancelled:
            summary = f"Остановлено · {label.lower()}: {count}"
        except Exception as exc:
            log(str(exc))
            summary = f"Прервано · {label.lower()}: {count}"
        self.events.put(("done", summary))

    def poll(self):
        while True:
            try:
                kind, message = self.events.get_nowait()
            except Empty:
                break
            self.log.configure(state="normal")
            self.log.insert("end", message + "\n")
            self.log.see("end")
            self.log.configure(state="disabled")
            if kind == "done":
                self.running = False
                self.spinner.stop()
                self.start_button.configure(state="normal")
                self.stop_button.configure(state="disabled")
                self.status.set(message)
                if self.close_pending:
                    self.root.destroy()
                    return
        self.root.after(100, self.poll)

    def close(self):
        if self.running:
            self.close_pending = True
            self.cancel.set()
            self.status.set("Ожидаю завершения текущего запроса…")
        else:
            self.root.destroy()


if __name__ == "__main__":
    if platform.system() == "Windows":
        from ctypes import windll

        windll.shell32.SetCurrentProcessExplicitAppUserModelID("GISOGD.Parser")
    root = tk.Tk()
    if platform.system() == "Windows":
        icon = Path(__file__).with_name("parser.ico")
        if icon.is_file():
            root.iconbitmap(default=str(icon))
    Application(root)
    root.mainloop()
