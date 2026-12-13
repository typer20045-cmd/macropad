#!/usr/bin/env python3
"""macropad_gui.py — настройка макропада (Tkinter).

Позволяет назначить действия 6 кнопкам, проверить действие сразу,
настроить список исключений для индикатора микрофона и сохранить config.json.
Демон подхватывает изменения сам, перезапускать его не нужно.

Запуск: python3 macropad_gui.py
"""

from __future__ import annotations

import json
import queue
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import traceback
from tkinter import messagebox, ttk
from typing import Any

import macropad_common as common

# Названия действий для выпадающего списка.
LABEL_TO_ACTION = {label: key for key, label in common.ACTION_TYPES.items()}

# Подсказки для поля параметра (показываются под таблицей).
PARAM_HINTS = {
    "command": "например: notify-send 'Привет'",
    "open_url": "например: https://example.com",
    "open_app": "выберите программу из списка или впишите команду",
    "key": "выберите готовое сочетание или впишите своё, например ctrl+c",
}

# Цвета статуса.
COLOR_OK = "#1a7f37"
COLOR_ERROR = "#b42318"
COLOR_MUTED = "#666666"

GENERIC_HINT = (
    "Параметр нужен только для команды, ссылки, программы и сочетания "
    "клавиш. Название можно оставить пустым."
)


class MacropadGUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.rows: list[dict[str, Any]] = []
        self.ignore_list: tk.Listbox
        self.ignore_entry: ttk.Entry
        self.board_label: ttk.Label
        self.board_var = tk.StringVar(value="Проверяю плату...")
        self.status_var = tk.StringVar(value="")
        self.hint_var = tk.StringVar(value=GENERIC_HINT)
        self.led_var = tk.BooleanVar(value=True)
        # Список приложений для действия «Запустить программу». Заполняется
        # в фоне, чтобы окно открывалось мгновенно.
        self.launch_apps: list[tuple[str, str]] = []
        self._launch_apps_loading = False
        self._launch_apps_ready = False
        self.probe_var = tk.StringVar(
            value="Нажмите «Начать проверку», затем нажмите кнопку на макропаде."
        )
        self._board_after: str | None = None
        self._ui_after: str | None = None
        self._probe_after: str | None = None
        self._probe_active = False
        self._probe_started = 0.0
        self._probe_last_time = 0.0
        self._probe_hint_shown = False
        self._highlighted_row: dict[str, Any] | None = None
        self._closing = False

        # Очередь для результатов фоновых потоков. Tkinter нельзя вызывать
        # из чужих потоков, поэтому потоки кладут сюда функции, а главный
        # поток выполняет их в _drain_ui_queue().
        self.ui_queue: queue.Queue[Any] = queue.Queue()

        self._setup_window()
        self._build_ui()
        self._load_config()
        self._poll_board()
        self._start_launch_apps_load()
        self._ui_after = self.root.after(80, self._drain_ui_queue)

    # ------------------------------------------------------------------
    # Внешний вид
    # ------------------------------------------------------------------

    def _setup_window(self) -> None:
        self.root.title("Макропад — настройка")
        # Высота с запасом: в окне шесть строк кнопок, микрофон и проверка.
        self.root.geometry("1000x860")
        self.root.minsize(900, 820)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        style = ttk.Style()
        # "clam" аккуратнее выглядит на разных темах, но если его нет — не беда.
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Test.TButton", padding=(8, 2))
        style.configure("Save.TButton", padding=(14, 6))
        # Подсветка строки, кнопка которой только что сработала.
        style.configure("Probe.TLabel", background="#ffec99", foreground="#7a4b00")

    def _build_ui(self) -> None:
        title_font = tkfont.nametofont("TkDefaultFont").copy()
        title_font.configure(size=16, weight="bold")

        main = ttk.Frame(self.root, padding=14)
        main.pack(fill=tk.BOTH, expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)

        # --- шапка ---
        header = ttk.Frame(main)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        header.columnconfigure(0, weight=1)

        ttk.Label(header, text="Макропад", font=title_font).grid(
            row=0, column=0, sticky="w"
        )
        self.board_label = ttk.Label(
            header, textvariable=self.board_var, foreground=COLOR_MUTED
        )
        self.board_label.grid(row=0, column=1, sticky="e")

        # --- кнопки ---
        buttons_frame = ttk.LabelFrame(main, text="Кнопки", padding=10)
        buttons_frame.grid(row=1, column=0, sticky="nsew")
        buttons_frame.columnconfigure(2, weight=1)
        buttons_frame.columnconfigure(4, weight=2)

        headers = ["№", "Кнопка", "Название", "Действие", "Параметр", ""]
        for column, text in enumerate(headers):
            ttk.Label(
                buttons_frame, text=text, foreground=COLOR_MUTED
            ).grid(row=0, column=column, sticky="w", padx=4, pady=(0, 6))

        for number in range(1, 7):
            self._create_row(buttons_frame, number)

        ttk.Label(
            buttons_frame,
            textvariable=self.hint_var,
            foreground=COLOR_MUTED,
        ).grid(row=7, column=0, columnspan=6, sticky="w", pady=(8, 0))

        # --- индикатор микрофона ---
        mic_frame = ttk.LabelFrame(main, text="Индикатор микрофона", padding=10)
        mic_frame.grid(row=2, column=0, sticky="nsew", pady=(10, 0))
        mic_frame.columnconfigure(0, weight=1)

        ttk.Label(
            mic_frame,
            text="Приложения из списка не считаются использованием микрофона.",
            foreground=COLOR_MUTED,
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        ttk.Checkbutton(
            mic_frame,
            text="Светодиод включён",
            variable=self.led_var,
            command=self._toggle_led,
        ).grid(row=0, column=1, sticky="e", padx=(12, 0), pady=(0, 6))

        list_wrap = ttk.Frame(mic_frame)
        list_wrap.grid(row=1, column=0, sticky="nsew")
        list_wrap.columnconfigure(0, weight=1)

        self.ignore_list = tk.Listbox(
            list_wrap, height=5, selectmode=tk.EXTENDED, exportselection=False
        )
        self.ignore_list.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(
            list_wrap, orient=tk.VERTICAL, command=self.ignore_list.yview
        )
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.ignore_list.configure(yscrollcommand=scrollbar.set)

        add_wrap = ttk.Frame(mic_frame)
        add_wrap.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        add_wrap.columnconfigure(1, weight=1)

        ttk.Label(add_wrap, text="Приложение:").grid(row=0, column=0, padx=(0, 6))
        self.ignore_entry = ttk.Entry(add_wrap)
        self.ignore_entry.grid(row=0, column=1, sticky="ew")
        self.ignore_entry.bind("<Return>", lambda _event: self._add_ignore())

        ttk.Button(add_wrap, text="Добавить", command=self._add_ignore).grid(
            row=0, column=2, padx=(6, 0)
        )
        ttk.Button(add_wrap, text="Удалить", command=self._remove_ignore).grid(
            row=0, column=3, padx=(6, 0)
        )

        actions_wrap = ttk.Frame(mic_frame)
        actions_wrap.grid(row=3, column=0, sticky="w", pady=(8, 0))
        ttk.Button(
            actions_wrap,
            text="Выбрать из приложений...",
            command=self._pick_apps,
        ).pack(side=tk.LEFT)
        ttk.Button(
            actions_wrap,
            text="Показать, какие приложения сейчас используют микрофон",
            command=self._show_mic_users,
        ).pack(side=tk.LEFT, padx=(8, 0))

        # --- проверка переназначения ---
        probe_frame = ttk.LabelFrame(
            main, text="Проверка переназначения", padding=10
        )
        probe_frame.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        probe_frame.columnconfigure(0, weight=1)

        ttk.Label(
            probe_frame,
            text="Нажмите кнопку на макропаде — подсвечу строку и покажу, "
            "какое действие ей назначено сейчас.",
            foreground=COLOR_MUTED,
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        self.probe_label = ttk.Label(
            probe_frame,
            textvariable=self.probe_var,
            wraplength=720,
            justify="left",
        )
        self.probe_label.grid(row=1, column=0, sticky="w")
        probe_frame.rowconfigure(1, weight=1)

        self.probe_button = ttk.Button(
            probe_frame,
            text="Начать проверку",
            command=self._toggle_probe,
        )
        self.probe_button.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))

        # --- низ окна ---
        bottom = ttk.Frame(main)
        bottom.grid(row=4, column=0, sticky="ew", pady=(12, 0))
        bottom.columnconfigure(0, weight=1)

        ttk.Label(
            bottom,
            textvariable=self.status_var,
            foreground=COLOR_MUTED,
        ).grid(row=0, column=0, sticky="w")

        ttk.Button(
            bottom,
            text="Сохранить",
            style="Save.TButton",
            command=self._save,
        ).grid(row=0, column=1, sticky="e")

    def _create_row(self, parent: ttk.LabelFrame, number: int) -> None:
        row: dict[str, Any] = {
            "number": number,
            "button_var": tk.StringVar(value=str(number)),
            "name_var": tk.StringVar(),
            "action_var": tk.StringVar(),
            "param_var": tk.StringVar(),
        }

        number_label = ttk.Label(parent, text=str(number), width=3, anchor="center")
        number_label.grid(row=number, column=0, padx=(0, 4), pady=3)
        row["number_label"] = number_label
        row["number_style"] = number_label.cget("style") or "TLabel"

        # Физическая кнопка, которая вызывает эту строку. Номера можно
        # менять местами, если кнопки распаяны не по порядку.
        button_combo = ttk.Combobox(
            parent,
            textvariable=row["button_var"],
            values=[str(n) for n in range(1, 7)],
            state="readonly",
            width=3,
        )
        button_combo.grid(row=number, column=1, padx=4, pady=3)
        row["button_combo"] = button_combo

        name_entry = ttk.Entry(parent, textvariable=row["name_var"], width=18)
        name_entry.grid(row=number, column=2, sticky="ew", padx=4, pady=3)
        row["name_entry"] = name_entry

        action_combo = ttk.Combobox(
            parent,
            textvariable=row["action_var"],
            values=list(common.ACTION_TYPES.values()),
            state="readonly",
            width=30,
        )
        action_combo.grid(row=number, column=3, sticky="ew", padx=4, pady=3)
        action_combo.bind(
            "<<ComboboxSelected>>",
            lambda _event, r=row: self._update_param_visibility(r),
        )
        row["action_combo"] = action_combo

        param_wrap = ttk.Frame(parent)
        param_wrap.grid(row=number, column=4, sticky="ew", padx=4, pady=3)
        param_wrap.columnconfigure(0, weight=1)
        row["param_wrap"] = param_wrap

        # Для сочетаний клавиш и программ это выпадающий список с готовыми
        # вариантами; при этом можно вписать своё значение вручную.
        param_combo = ttk.Combobox(
            param_wrap,
            textvariable=row["param_var"],
            state="normal",
            height=12,
        )
        param_combo.grid(row=0, column=0, sticky="ew")
        row["param_combo"] = param_combo

        param_pick = ttk.Button(
            param_wrap,
            text="Выбрать...",
            command=lambda r=row: self._pick_launch_app(r),
        )
        param_pick.grid(row=0, column=1, padx=(6, 0))
        param_pick.grid_remove()
        row["param_pick"] = param_pick

        test_button = ttk.Button(
            parent,
            text="Проверить",
            style="Test.TButton",
            command=lambda r=row: self._test_action(r),
        )
        test_button.grid(row=number, column=5, padx=(8, 0), pady=3)
        row["test_button"] = test_button

        self.rows.append(row)

    # ------------------------------------------------------------------
    # Загрузка / сохранение
    # ------------------------------------------------------------------

    def _load_config(self) -> None:
        try:
            common.ensure_config()
            data = common.load_config()
        except (common.ConfigError, OSError) as exc:
            messagebox.showerror(
                "Ошибка конфигурации",
                f"{exc}\n\n"
                "Показаны настройки по умолчанию. Если нажать «Сохранить», "
                "текущий файл сначала будет скопирован в резервную копию.",
                parent=self.root,
            )
            data = common.default_config()

        self._apply_config(data)
        self.status_var.set(f"Конфиг: {common.config_path()}")

    def _apply_config(self, data: dict[str, Any]) -> None:
        self.led_var.set(bool(data.get("led", True)))
        for row in self.rows:
            button = data["buttons"][str(row["number"])]
            row["button_var"].set(str(button.get("button", row["number"])))
            row["name_var"].set(button.get("name", ""))
            row["action_var"].set(common.ACTION_TYPES.get(button["action"], "Ничего не делать"))
            row["param_var"].set(button.get("param", ""))
            self._update_param_visibility(row)

        self.ignore_list.delete(0, tk.END)
        for item in data.get("ignore", []):
            self.ignore_list.insert(tk.END, item)
        self.ignore_entry.delete(0, tk.END)
        self.hint_var.set(GENERIC_HINT)

    def _collect(self) -> dict[str, Any]:
        buttons: dict[str, Any] = {}
        for row in self.rows:
            number = row["number"]
            label = row["action_var"].get()
            action = LABEL_TO_ACTION.get(label)
            if action is None:
                raise common.ConfigError(
                    f"Кнопка {number}: выберите действие из списка."
                )
            buttons[str(number)] = {
                "name": row["name_var"].get().strip(),
                "action": action,
                "param": row["param_var"].get().strip(),
                "button": int(row["button_var"].get()),
            }

        ignore = [self.ignore_list.get(i) for i in range(self.ignore_list.size())]
        return common.normalize_config(
            {"led": self.led_var.get(), "buttons": buttons, "ignore": ignore}
        )

    def _save(self) -> None:
        try:
            data = self._collect()
            path, backup = common.save_config(data)
        except common.ConfigError as exc:
            messagebox.showerror("Проверьте настройки", str(exc), parent=self.root)
            return
        except OSError as exc:
            messagebox.showerror(
                "Не удалось сохранить", f"Ошибка записи файла: {exc}", parent=self.root
            )
            return

        message = (
            f"Сохранено:\n{path}\n\n"
            "Демон перечитает конфиг в течение секунды."
        )
        if backup:
            message += f"\n\nРезервная копия:\n{backup}"
        self.status_var.set("Сохранено. Демон подхватит изменения автоматически.")
        messagebox.showinfo("Сохранено", message, parent=self.root)

    def _toggle_led(self) -> None:
        """Флажок светодиода применяется сразу, без кнопки «Сохранить»."""
        enabled = self.led_var.get()
        try:
            common.set_led(enabled)
        except (common.ConfigError, OSError) as exc:
            # Возвращаем флажок в прежнее положение, чтобы не показывать
            # настройку, которая на самом деле не сохранилась.
            self.led_var.set(not enabled)
            messagebox.showerror(
                "Светодиод",
                f"Не удалось изменить настройку:\n{exc}",
                parent=self.root,
            )
            return

        if enabled:
            self.status_var.set(
                "Светодиод включён. Демон применит изменение в течение секунды."
            )
        else:
            self.status_var.set(
                "Светодиод выключен. Демон применит изменение в течение секунды."
            )

    def _start_launch_apps_load(self) -> None:
        if self._launch_apps_loading or self._launch_apps_ready:
            return
        self._launch_apps_loading = True

        def worker() -> None:
            try:
                apps = common.list_launch_apps()
            except Exception:  # noqa: BLE001 — без списка останется ручной ввод
                apps = []
            self._run_in_ui(lambda: self._finish_launch_apps_load(apps))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_launch_apps_load(self, apps: list[tuple[str, str]]) -> None:
        self._launch_apps_loading = False
        self._launch_apps_ready = True
        self.launch_apps = apps
        # Обновляем выпадающие списки у строк, где уже выбрано open_app.
        for row in self.rows:
            if self._action_key(row) == "open_app":
                self._configure_param_widget(row, "open_app")

    # ------------------------------------------------------------------
    # Строки кнопок
    # ------------------------------------------------------------------

    def _action_key(self, row: dict[str, Any]) -> str | None:
        return LABEL_TO_ACTION.get(row["action_var"].get())

    def _update_param_visibility(self, row: dict[str, Any]) -> None:
        action = self._action_key(row)
        if action in common.NEEDS_PARAM:
            self._configure_param_widget(row, action)
            row["param_wrap"].grid()
            hint = PARAM_HINTS.get(action or "")
            self.hint_var.set(f"Параметр: {hint}" if hint else "Параметр обязателен.")
        else:
            row["param_wrap"].grid_remove()
            self.hint_var.set(GENERIC_HINT)

    def _configure_param_widget(
        self, row: dict[str, Any], action: str | None
    ) -> None:
        """Настраивает выпадающий список параметра под выбранное действие."""
        combo: ttk.Combobox = row["param_combo"]
        pick: ttk.Button = row["param_pick"]

        if action == "key":
            combo.configure(values=common.COMBO_PRESETS, state="normal")
            pick.grid_remove()
            return

        if action == "open_app":
            if not self._launch_apps_ready:
                self._start_launch_apps_load()
            combo.configure(
                values=[command for _label, command in self.launch_apps],
                state="normal",
            )
            pick.grid()
            return

        combo.configure(values=[], state="normal")
        pick.grid_remove()

    def _row_button(self, row: dict[str, Any]) -> dict[str, str]:
        action = self._action_key(row)
        if action is None:
            raise common.ConfigError(
                f"Кнопка {row['number']}: выберите действие из списка."
            )
        button = {
            "name": row["name_var"].get().strip(),
            "action": action,
            "param": row["param_var"].get().strip(),
            "button": int(row["button_var"].get()),
        }
        # Проверяем только эту кнопку через общий валидатор.
        checked = common.normalize_config(
            {"buttons": {str(row["number"]): button}, "ignore": []}
        )
        return checked["buttons"][str(row["number"])]

    def _test_action(self, row: dict[str, Any]) -> None:
        try:
            button = self._row_button(row)
        except common.ConfigError as exc:
            messagebox.showerror("Проверьте настройки", str(exc), parent=self.root)
            return

        if button["action"] == "none":
            messagebox.showinfo(
                "Проверка", "Для этой кнопки действие не назначено.", parent=self.root
            )
            return

        if button["action"] == "key":
            messagebox.showinfo(
                "Проверка сочетания",
                f"Сочетание «{button.get('param', '')}» отправит плата, "
                "когда вы нажмёте эту кнопку.\n\n"
                "Сохраните настройки и нажмите кнопку на макропаде.",
                parent=self.root,
            )
            return

        test_button = row["test_button"]
        test_button.configure(state="disabled", text="Выполняю...")

        def worker() -> None:
            try:
                ok, message = common.run_action(button)
            except Exception as exc:  # noqa: BLE001 — не оставляем кнопку зависшей
                ok, message = False, f"Ошибка выполнения: {exc}"
            self._run_in_ui(lambda: self._test_done(row, ok, message))

        threading.Thread(target=worker, daemon=True).start()

    def _test_done(self, row: dict[str, Any], ok: bool, message: str) -> None:
        if self._closing:
            return
        row["test_button"].configure(state="normal", text="Проверить")
        if ok:
            messagebox.showinfo("Проверка", message, parent=self.root)
        else:
            messagebox.showerror("Ошибка выполнения", message, parent=self.root)

    # ------------------------------------------------------------------
    # Проверка переназначения: слушаем события демона
    # ------------------------------------------------------------------

    def _toggle_probe(self) -> None:
        if self._probe_active:
            self._stop_probe()
        else:
            self._start_probe()

    def _start_probe(self) -> None:
        self._probe_active = True
        self._probe_started = time.time()
        self._probe_last_time = 0.0
        self._probe_hint_shown = False
        self._highlighted_row = None
        self.probe_var.set("Жду нажатия. Нажмите любую кнопку на макропаде...")
        self.probe_button.configure(text="Остановить проверку")
        self._clear_highlight()
        if self._probe_after is not None:
            try:
                self.root.after_cancel(self._probe_after)
            except tk.TclError:
                pass
        self._probe_after = self.root.after(200, self._poll_probe)

    def _stop_probe(self) -> None:
        self._probe_active = False
        if self._probe_after is not None:
            try:
                self.root.after_cancel(self._probe_after)
            except tk.TclError:
                pass
            self._probe_after = None
        self.probe_button.configure(text="Начать проверку")
        self._clear_highlight()

    def _poll_probe(self) -> None:
        self._probe_after = None
        if not self._probe_active or self._closing:
            return

        data: dict[str, Any] | None = None
        try:
            raw = common.last_button_path().read_text(encoding="utf-8")
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except (OSError, ValueError):
            # Файла ещё нет или демон пишет его прямо сейчас.
            pass

        if data is not None:
            try:
                stamp = float(data.get("time", 0))
            except (TypeError, ValueError):
                stamp = 0.0
            # Реагируем только на нажатия после запуска проверки.
            if stamp > self._probe_started and stamp > self._probe_last_time:
                self._probe_last_time = stamp
                self._show_probe_event(data)

        # Если демон не запущен, событий не будет — подсказываем через 5 секунд.
        if (
            not self._probe_hint_shown
            and self._probe_last_time == 0.0
            and time.time() - self._probe_started > 5
        ):
            self._probe_hint_shown = True
            self.probe_var.set(
                "Нажатий пока нет. Проверьте, что демон запущен: "
                "systemctl --user status macropad"
            )

        self._probe_after = self.root.after(200, self._poll_probe)

    def _show_probe_event(self, data: dict[str, Any]) -> None:
        try:
            number = int(data.get("button", 0))
        except (TypeError, ValueError):
            number = 0

        # Новый демон пишет ещё и номер строки настроек (slot). Старые
        # события без него ищем по выбранному номеру физической кнопки.
        try:
            slot = int(data.get("slot", 0))
        except (TypeError, ValueError):
            slot = 0
        if not 1 <= slot <= 6:
            slot = number
            for row in self.rows:
                try:
                    physical = int(row["button_var"].get())
                except (TypeError, ValueError):
                    continue
                if physical == number:
                    slot = row["number"]
                    break

        action = str(data.get("action", "none"))
        action_label = common.ACTION_TYPES.get(action, action)
        name = str(data.get("name") or f"Кнопка {number}")
        param = str(data.get("param") or "").strip()
        if len(param) > 100:
            param = param[:97] + "..."

        text = f"Кнопка {number} — {name}: {action_label}"
        if slot != number:
            text += f"  [строка {slot}]"
        if param:
            text += f"  ({param})"
        self.probe_var.set(text)
        self._highlight_row(slot)

    def _highlight_row(self, number: int) -> None:
        self._clear_highlight()
        for row in self.rows:
            if row["number"] == number:
                row["number_label"].configure(
                    text=f"> {number}", style="Probe.TLabel"
                )
                self._highlighted_row = row
                break

    def _clear_highlight(self) -> None:
        row = self._highlighted_row
        if row is None:
            return
        row["number_label"].configure(
            text=str(row["number"]), style=row["number_style"]
        )
        self._highlighted_row = None

    # ------------------------------------------------------------------
    # Список игнорируемых приложений
    # ------------------------------------------------------------------

    def _current_ignore(self) -> list[str]:
        return [self.ignore_list.get(i) for i in range(self.ignore_list.size())]

    def _add_ignore(self) -> None:
        value = self.ignore_entry.get().strip()
        if not value:
            messagebox.showwarning(
                "Пустое значение", "Введите название приложения.", parent=self.root
            )
            return
        if value.casefold() in {item.casefold() for item in self._current_ignore()}:
            messagebox.showinfo(
                "Уже есть", "Такое приложение уже есть в списке.", parent=self.root
            )
            return
        self.ignore_list.insert(tk.END, value)
        self.ignore_entry.delete(0, tk.END)
        self.status_var.set("Список изменён. Нажмите «Сохранить».")

    def _remove_ignore(self) -> None:
        selected = list(self.ignore_list.curselection())
        if not selected:
            messagebox.showinfo(
                "Ничего не выбрано",
                "Выделите одну или несколько строк в списке.",
                parent=self.root,
            )
            return
        for index in reversed(selected):
            self.ignore_list.delete(index)
        self.status_var.set("Список изменён. Нажмите «Сохранить».")

    def _pick_launch_app(self, row: dict[str, Any]) -> None:
        """Диалог выбора программы для действия «Запустить программу»."""
        if not self._launch_apps_ready and not self.launch_apps:
            self._start_launch_apps_load()
            messagebox.showinfo(
                "Список программ",
                "Список приложений ещё собирается. Подождите секунду "
                "и нажмите «Выбрать...» ещё раз.",
                parent=self.root,
            )
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("Выбор программы")
        dialog.geometry("760x560")
        dialog.transient(self.root)
        dialog.grab_set()

        top = ttk.Frame(dialog, padding=(12, 12, 12, 4))
        top.pack(fill=tk.X)
        ttk.Label(
            top,
            text="Выберите программу из списка. После выбора останется "
            "нажать «Сохранить» в главном окне.",
            wraplength=700,
            justify="left",
        ).pack(anchor="w")

        ttk.Label(
            top,
            text="Поиск по названию или команде:",
            foreground=COLOR_MUTED,
        ).pack(anchor="w", pady=(8, 0))
        search_var = tk.StringVar()
        search_entry = ttk.Entry(top, textvariable=search_var)
        search_entry.pack(fill=tk.X, pady=(2, 0))

        body = ttk.Frame(dialog, padding=(12, 4))
        body.pack(fill=tk.BOTH, expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        listbox = tk.Listbox(body, exportselection=False)
        listbox.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(body, orient=tk.VERTICAL, command=listbox.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        listbox.configure(yscrollcommand=scrollbar.set)

        status_var = tk.StringVar()
        ttk.Label(
            dialog, textvariable=status_var, padding=(12, 4), foreground=COLOR_MUTED
        ).pack(fill=tk.X)

        bottom = ttk.Frame(dialog, padding=(12, 4, 12, 12))
        bottom.pack(fill=tk.X)
        choose_button = ttk.Button(bottom, text="Выбрать")
        choose_button.pack(side=tk.LEFT)
        ttk.Button(bottom, text="Отмена", command=dialog.destroy).pack(side=tk.RIGHT)

        items = list(self.launch_apps)
        shown: list[tuple[str, str]] = []

        def refresh(*_args: Any) -> None:
            query = search_var.get().strip().casefold()
            listbox.delete(0, tk.END)
            shown.clear()
            for label, command in items:
                display = f"{label} — {command}"
                if query and query not in display.casefold():
                    continue
                listbox.insert(tk.END, display)
                shown.append((label, command))

            if not items:
                status_var.set(
                    "Приложения не найдены. Можно вписать команду вручную "
                    "в главном окне."
                )
                choose_button.configure(state=tk.DISABLED)
                return

            choose_button.configure(state=tk.NORMAL)
            if not shown:
                status_var.set("Ничего не найдено по этому запросу.")
                return
            status_var.set(f"Найдено: {len(shown)}. Выберите программу.")

            # Если в строке уже есть команда, сразу подсвечиваем её.
            current = row["param_var"].get().strip()
            if current:
                for index, (_label, command) in enumerate(shown):
                    if command == current:
                        listbox.selection_clear(0, tk.END)
                        listbox.selection_set(index)
                        listbox.see(index)
                        break

        def choose(*_args: Any) -> None:
            selected = listbox.curselection()
            if not selected:
                status_var.set("Сначала выберите программу в списке.")
                return
            index = selected[0]
            if index >= len(shown):
                return
            _label, command = shown[index]
            row["param_var"].set(command)
            row["action_var"].set(common.ACTION_TYPES["open_app"])
            self._update_param_visibility(row)
            self.status_var.set(
                f"Программа выбрана: {command}. Нажмите «Сохранить»."
            )
            dialog.destroy()

        choose_button.configure(command=choose)
        search_var.trace_add("write", refresh)
        listbox.bind("<Double-Button-1>", choose)
        refresh()
        search_entry.focus_set()

    def _pick_apps(self) -> None:
        """Диалог выбора приложений, которые не должны зажигать зелёный."""
        dialog = tk.Toplevel(self.root)
        dialog.title("Приложения, которые не считаются использованием микрофона")
        dialog.geometry("720x560")
        dialog.transient(self.root)
        dialog.grab_set()

        top = ttk.Frame(dialog, padding=(12, 12, 12, 4))
        top.pack(fill=tk.X)
        ttk.Label(
            top,
            text="Отметьте приложения, которые не должны включать зелёный "
            "индикатор. Можно выбрать несколько (Ctrl или Shift).",
            wraplength=680,
            justify="left",
        ).pack(anchor="w")

        search_var = tk.StringVar()
        ttk.Label(
            top,
            text="Поиск по названию:",
            foreground=COLOR_MUTED,
        ).pack(anchor="w", pady=(8, 0))
        search_entry = ttk.Entry(top, textvariable=search_var)
        search_entry.pack(fill=tk.X, pady=(2, 0))

        body = ttk.Frame(dialog, padding=(12, 4))
        body.pack(fill=tk.BOTH, expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        listbox = tk.Listbox(
            body, selectmode=tk.EXTENDED, exportselection=False
        )
        listbox.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(body, orient=tk.VERTICAL, command=listbox.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        listbox.configure(yscrollcommand=scrollbar.set)

        status_var = tk.StringVar(value="Собираю список приложений...")
        ttk.Label(
            dialog, textvariable=status_var, padding=(12, 4), foreground=COLOR_MUTED
        ).pack(fill=tk.X)

        bottom = ttk.Frame(dialog, padding=(12, 4, 12, 12))
        bottom.pack(fill=tk.X)
        add_button = ttk.Button(bottom, text="Добавить выбранные", state=tk.DISABLED)
        add_button.pack(side=tk.LEFT)
        ttk.Button(bottom, text="Закрыть", command=dialog.destroy).pack(side=tk.RIGHT)

        items: list[tuple[str, bool]] = []       # (значение, использует сейчас)
        shown: list[str] = []                    # значения в текущем фильтре
        existing = {
            self.ignore_list.get(i).casefold()
            for i in range(self.ignore_list.size())
        }

        def refresh() -> None:
            query = search_var.get().strip().casefold()
            listbox.delete(0, tk.END)
            shown.clear()
            for value, active in items:
                marks = []
                if active:
                    marks.append("сейчас использует микрофон")
                if value.casefold() in existing:
                    marks.append("уже в списке")
                display = value
                if marks:
                    display += "  — " + ", ".join(marks)
                if query and query not in display.casefold():
                    continue
                listbox.insert(tk.END, display)
                shown.append(value)

            if not items:
                status_var.set("Приложения не найдены.")
            elif not shown:
                status_var.set("Ничего не найдено по этому запросу.")
            else:
                status_var.set(
                    f"Найдено: {len(shown)}. Выберите нужные и нажмите "
                    "«Добавить выбранные»."
                )

        def add_selected() -> None:
            added = 0
            for index in listbox.curselection():
                if index >= len(shown):
                    continue
                value = shown[index]
                key = value.casefold()
                if key in existing:
                    continue
                self.ignore_list.insert(tk.END, value)
                existing.add(key)
                added += 1
            if added:
                self.status_var.set("Список изменён. Нажмите «Сохранить».")
                status_var.set(
                    f"Добавлено: {added}. Нажмите «Сохранить» в главном окне."
                )
                refresh()
            else:
                status_var.set("Ничего не добавлено: выберите другие приложения.")

        def fill(active: list[str], installed: list[str]) -> None:
            if not dialog.winfo_exists():
                return
            merged: dict[str, tuple[str, bool]] = {}
            for value in active:
                merged[value.casefold()] = (value, True)
            for value in installed:
                key = value.casefold()
                if key not in merged:
                    merged[key] = (value, False)
            items.extend(
                sorted(merged.values(), key=lambda pair: (not pair[1], pair[0].casefold()))
            )
            add_button.configure(
                state=tk.NORMAL if items else tk.DISABLED,
                command=add_selected,
            )
            refresh()

        def worker() -> None:
            try:
                active = common.active_mic_apps()
            except Exception:  # noqa: BLE001 — без pactl покажем только .desktop
                active = []
            try:
                installed = common.list_installed_apps()
            except Exception:  # noqa: BLE001 — список .desktop не критичен
                installed = []
            self._run_in_ui(lambda: fill(active, installed))

        search_var.trace_add("write", lambda *_args: refresh())
        listbox.bind("<Double-Button-1>", lambda _event: add_selected())
        threading.Thread(target=worker, daemon=True).start()
        search_entry.focus_set()

    def _show_mic_users(self) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("Кто использует микрофон")
        dialog.geometry("760x460")
        dialog.transient(self.root)

        text = tk.Text(
            dialog,
            wrap="word",
            font=tkfont.nametofont("TkFixedFont"),
            padx=10,
            pady=10,
            state=tk.DISABLED,
        )
        text.pack(fill=tk.BOTH, expand=True)

        controls = ttk.Frame(dialog, padding=8)
        controls.pack(fill=tk.X)
        ttk.Button(controls, text="Закрыть", command=dialog.destroy).pack(side=tk.RIGHT)

        def set_text(content: str) -> None:
            text.configure(state=tk.NORMAL)
            text.delete("1.0", tk.END)
            text.insert("1.0", content)
            text.configure(state=tk.DISABLED)

        def render(status: dict[str, Any]) -> None:
            if not dialog.winfo_exists():
                return
            if status["in_use"] is None:
                state_text = "не удалось определить"
            elif status["in_use"]:
                state_text = "используется"
            else:
                state_text = "не используется"

            if status["muted"] is None:
                mute_text = "не удалось определить"
            else:
                mute_text = "замьючен" if status["muted"] else "не замьючен"

            lines = [
                f"Состояние: {state_text}",
                f"Микрофон:  {mute_text}",
                "Источник:  @DEFAULT_SOURCE@",
                "",
            ]

            if status["outputs"]:
                lines.append("Потоки, которые сейчас читают микрофон:")
                for output in status["outputs"]:
                    mark = "игнорируется" if output["ignored"] == "1" else "учитывается"
                    name = common.short_app_name(output)
                    details = []
                    if output.get("app"):
                        details.append(f"app: {output['app']}")
                    if output.get("binary"):
                        details.append(f"bin: {output['binary']}")
                    if output.get("media"):
                        details.append(f"media: {output['media']}")
                    extra = ("  (" + ", ".join(details) + ")") if details else ""
                    lines.append(f"  • #{output['id']} {name} — {mark}{extra}")
            else:
                lines.append("Сейчас никто не использует микрофон.")

            for key, title in (
                ("outputs_error", "Ошибка получения списка потоков"),
                ("mute_error", "Ошибка получения состояния мьюта"),
            ):
                if status.get(key):
                    lines.extend(["", f"{title}:", f"  {status[key]}"])

            set_text("\n".join(lines))

        def refresh() -> None:
            set_text("Опрашиваю pactl...")
            # Берём актуальный список в главном потоке перед запуском worker.
            current_ignore = self._current_ignore()

            def worker() -> None:
                status = common.get_mic_status(current_ignore)
                self._run_in_ui(lambda: render(status))

            threading.Thread(target=worker, daemon=True).start()

        ttk.Button(controls, text="Обновить", command=refresh).pack(
            side=tk.RIGHT, padx=(0, 8)
        )
        refresh()

    # ------------------------------------------------------------------
    # Статус платы
    # ------------------------------------------------------------------

    def _run_in_ui(self, callback: Any) -> None:
        """Выполнить callback в главном потоке Tkinter (безопасно из потока)."""
        self.ui_queue.put(callback)

    def _drain_ui_queue(self) -> None:
        if self._closing:
            return
        while True:
            try:
                callback = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except tk.TclError:
                # Окно могли закрыть между постановкой задачи и её выполнением.
                pass
            except Exception:  # noqa: BLE001 — GUI не должен падать из-за callback
                traceback.print_exc()
        self._ui_after = self.root.after(80, self._drain_ui_queue)

    def _poll_board(self) -> None:
        if self._closing:
            return

        def worker() -> None:
            try:
                port = common.find_port()
                error = None
            except Exception as exc:  # noqa: BLE001 — показываем текст ошибки
                port = None
                error = str(exc)
            if not self._closing:
                self._run_in_ui(lambda: self._set_board(port, error))

        threading.Thread(target=worker, daemon=True).start()
        self._board_after = self.root.after(1500, self._poll_board)

    def _set_board(self, port: str | None, error: str | None) -> None:
        if self._closing:
            return
        if error:
            self.board_var.set("Плата не найдена (ошибка поиска)")
            self.board_label.configure(foreground=COLOR_ERROR)
            self.status_var.set(error)
        elif port:
            self.board_var.set(f"Плата подключена: {port}")
            self.board_label.configure(foreground=COLOR_OK)
        else:
            self.board_var.set("Плата не найдена")
            self.board_label.configure(foreground=COLOR_ERROR)

    def _on_close(self) -> None:
        self._closing = True
        for after_id in (self._board_after, self._ui_after, self._probe_after):
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except tk.TclError:
                    pass
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    MacropadGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
