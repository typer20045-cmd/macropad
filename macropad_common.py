#!/usr/bin/env python3
"""Общие функции макропада: конфиг, поиск платы, действия, состояние микрофона.

Модуль специально не зависит от tkinter и не открывает Serial-порт сам.
Им пользуются и демон (macropad_daemon.py), и графическое приложение
(macropad_gui.py), чтобы логика действий была в одном месте.

Все пути можно переопределить через XDG_CONFIG_HOME / XDG_STATE_HOME,
а порт — через переменную окружения MACROPAD_PORT (удобно для отладки).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# USB VID Raspberry Pi (RP2040). Плата Pico в arduino-pico использует его.
USB_VID = 0x2E8A

# Человекочитаемые названия действий. Ключ — то, что хранится в config.json.
ACTION_TYPES: dict[str, str] = {
    "none": "Ничего не делать",
    "command": "Команда оболочки",
    "mic_toggle": "Переключить мьют микрофона",
    "open_url": "Открыть ссылку",
    "open_app": "Запустить программу",
    "volume_up": "Громкость выше",
    "volume_down": "Громкость ниже",
    "volume_mute": "Выключить/включить звук",
    "media_play_pause": "Плей/пауза",
    "media_next": "Следующий трек",
    "media_prev": "Предыдущий трек",
    "key": "Нажать сочетание клавиш",
}

# Действия, которым нужен параметр (команда, ссылка, программа, сочетание).
NEEDS_PARAM = {"command", "open_url", "open_app", "key"}

# ---------------------------------------------------------------------------
# Сочетания клавиш (USB HID)
# ---------------------------------------------------------------------------
# Демон отправляет плата команду "K<модификаторы><клавиша>\n" (по две
# шестнадцатеричные цифры). Прошивка превращает это в нажатие HID-клавиатуры.
# Здесь — разбор человекочитаемой записи вроде "ctrl+shift+m".

# Битовая маска модификаторов в том же порядке, что в USB HID.
MODIFIER_BITS: dict[str, int] = {
    "ctrl": 0x01,
    "control": 0x01,
    "shift": 0x02,
    "alt": 0x04,
    "option": 0x04,
    "super": 0x08,
    "win": 0x08,
    "windows": 0x08,
    "meta": 0x08,
    "cmd": 0x08,
    "rctrl": 0x10,
    "rshift": 0x20,
    "ralt": 0x40,
    "rsuper": 0x80,
    "rwin": 0x80,
}

# HID usage ID обычных (не модификаторных) клавиш.
HID_KEYS: dict[str, int] = {
    "enter": 0x28,
    "return": 0x28,
    "esc": 0x29,
    "escape": 0x29,
    "backspace": 0x2A,
    "tab": 0x2B,
    "space": 0x2C,
    "minus": 0x2D,
    "-": 0x2D,
    "equal": 0x2E,
    "=": 0x2E,
    "bracketleft": 0x2F,
    "[": 0x2F,
    "bracketright": 0x30,
    "]": 0x30,
    "backslash": 0x31,
    "\\": 0x31,
    "semicolon": 0x33,
    ";": 0x33,
    "quote": 0x34,
    "'": 0x34,
    "grave": 0x35,
    "`": 0x35,
    "comma": 0x36,
    ",": 0x36,
    "period": 0x37,
    ".": 0x37,
    "slash": 0x38,
    "/": 0x38,
    "capslock": 0x39,
    "printscreen": 0x46,
    "print": 0x46,
    "scrolllock": 0x47,
    "pause": 0x48,
    "insert": 0x49,
    "home": 0x4A,
    "pageup": 0x4B,
    "delete": 0x4C,
    "del": 0x4C,
    "end": 0x4D,
    "pagedown": 0x4E,
    "right": 0x4F,
    "left": 0x50,
    "down": 0x51,
    "up": 0x52,
    "numlock": 0x53,
    "menu": 0x65,
}


def _hid_key_table() -> dict[str, int]:
    table = dict(HID_KEYS)
    for index, letter in enumerate("abcdefghijklmnopqrstuvwxyz"):
        table[letter] = 0x04 + index
    # Верхний ряд цифр: 1..9 идут подряд, 0 — в конце.
    for number in range(1, 10):
        table[str(number)] = 0x1E + number - 1
    table["0"] = 0x27
    # F1..F12 идут подряд (0x3A..0x45), а F13..F24 — отдельным блоком
    # (0x68..0x73), между ними служебные клавиши.
    for number in range(1, 13):
        table[f"f{number}"] = 0x3A + number - 1
    for number in range(13, 25):
        table[f"f{number}"] = 0x68 + number - 13
    return table


HID_KEY_TABLE = _hid_key_table()


def parse_combo(text: str) -> tuple[int, int]:
    """Разбирает «ctrl+shift+m» в (модификаторы, HID-код клавиши).

    Бросает ConfigError с понятным текстом, если запись некорректна.
    """
    if not isinstance(text, str) or not text.strip():
        raise ConfigError("Пустое сочетание клавиш.")

    parts = [part.strip().lower() for part in text.split("+")]
    if any(not part for part in parts):
        raise ConfigError(
            f"Не удалось разобрать сочетание «{text}». "
            "Пример: ctrl+shift+m"
        )

    modifiers = 0
    key = 0
    for part in parts:
        if part in MODIFIER_BITS:
            modifiers |= MODIFIER_BITS[part]
            continue
        if part in HID_KEY_TABLE:
            if key:
                raise ConfigError(
                    f"В сочетании «{text}» больше одной обычной клавиши. "
                    "Оставьте одну, например ctrl+alt+t."
                )
            key = HID_KEY_TABLE[part]
            continue
        raise ConfigError(
            f"Неизвестная клавиша «{part}» в сочетании «{text}». "
            "Можно использовать латинские буквы, цифры, f1..f24, "
            "enter, tab, esc, space, стрелки и т. п."
        )

    if not key:
        raise ConfigError(
            f"В сочетании «{text}» нет обычной клавиши — только модификаторы."
        )

    return modifiers, key


def combo_hint() -> str:
    return "например: ctrl+shift+m, alt+f4, ctrl+alt+t"


# Готовые сочетания для выпадающего списка в GUI. Можно выбрать любое
# из них или вписать своё — список не ограничивает ввод.
COMBO_PRESETS: list[str] = [
    "ctrl+c",
    "ctrl+v",
    "ctrl+x",
    "ctrl+z",
    "ctrl+a",
    "ctrl+s",
    "ctrl+shift+s",
    "ctrl+f",
    "ctrl+p",
    "ctrl+alt+t",
    "ctrl+shift+m",
    "alt+f4",
    "alt+tab",
    "alt+shift+tab",
    "win+shift+t",
    "win+shift+o",
    "super+space",
    "super+d",
    "super+e",
    "super+l",
    "super+r",
    "printscreen",
]

# Приложения, которые не считаем «использованием микрофона».
DEFAULT_IGNORE = [
    "easyeffects",
    "pavucontrol",
    "pulseaudio volume control",
    "peak detect",
    # HushMic создаёт свои потоки «HushMic internal» и не должен зажигать
    # зелёный: это шумоподавитель, а не разговор в микрофон.
    "hushmic",
    # KDE Plasma держит поток-индикатор громкости «PlasmaPA-VolumeMeter».
    "plasmashell",
]


class ConfigError(ValueError):
    """Понятная ошибка в config.json."""


# ---------------------------------------------------------------------------
# Пути
# ---------------------------------------------------------------------------

def _xdg_dir(env_name: str, default: Path) -> Path:
    value = os.environ.get(env_name)
    return Path(value) if value else default


def config_dir() -> Path:
    return _xdg_dir("XDG_CONFIG_HOME", Path.home() / ".config") / "macropad"


def config_path() -> Path:
    return config_dir() / "config.json"


def state_dir() -> Path:
    return _xdg_dir("XDG_STATE_HOME", Path.home() / ".local" / "state") / "macropad"


def log_path() -> Path:
    return state_dir() / "daemon.log"


def last_button_path() -> Path:
    """Файл с последним нажатием кнопки (его читает GUI в режиме проверки)."""
    return state_dir() / "last_button.json"


def write_last_button(
    number: int, button: dict[str, Any], slot: int | None = None
) -> None:
    """Сохранить событие кнопки для GUI. Ошибки записи не критичны.

    number — физическая кнопка (то, что прислала плата), slot — строка
    в настройках (может не совпадать, если кнопки переназначены).
    """
    path = last_button_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "button": number,
        "slot": slot if slot is not None else number,
        "name": button.get("name", ""),
        "action": button.get("action", "none"),
        "param": button.get("param", ""),
        "time": time.time(),
    }
    # Пишем через временный файл, чтобы GUI не прочитал половину JSON.
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)



# ---------------------------------------------------------------------------
# Конфиг
# ---------------------------------------------------------------------------

def default_button(number: int) -> dict[str, Any]:
    return {
        "name": f"Кнопка {number}",
        "action": "none",
        "param": "",
        "button": number,
    }


def default_config() -> dict[str, Any]:
    return {
        "led": True,
        "buttons": {str(n): default_button(n) for n in range(1, 7)},
        "ignore": list(DEFAULT_IGNORE),
    }


def _clean_ignore(values: Any) -> list[str]:
    if not isinstance(values, list):
        raise ConfigError("Поле «ignore» должно быть списком строк.")

    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            raise ConfigError("В списке «ignore» должны быть только строки.")
        value = value.strip()
        if not value:
            continue
        key = value.casefold()
        if key not in seen:
            seen.add(key)
            result.append(value)
    return result


def normalize_config(raw: Any) -> dict[str, Any]:
    """Проверяет конфиг и возвращает его нормализованную копию.

    Недостающие кнопки заполняются значениями по умолчанию, но неизвестные
    действия и пустые обязательные параметры считаются ошибкой.
    """
    if not isinstance(raw, dict):
        raise ConfigError("Корень config.json должен быть объектом {...}.")

    buttons_raw = raw.get("buttons", {})
    if not isinstance(buttons_raw, dict):
        raise ConfigError("Поле «buttons» должно быть объектом с кнопками 1..6.")

    known = {str(n) for n in range(1, 7)}
    extra = sorted(set(buttons_raw) - known)
    if extra:
        raise ConfigError(
            "Неизвестные кнопки в конфиге: " + ", ".join(extra) +
            ". Допустимы только 1..6."
        )

    led = raw.get("led", True)
    if not isinstance(led, bool):
        raise ConfigError("Поле «led» должно быть true или false.")

    buttons: dict[str, dict[str, Any]] = {}
    used_buttons: dict[int, int] = {}
    for number in range(1, 7):
        item = buttons_raw.get(str(number), {})
        if not isinstance(item, dict):
            raise ConfigError(f"Кнопка {number}: значение должно быть объектом.")

        name = item.get("name", f"Кнопка {number}")
        if not isinstance(name, str):
            raise ConfigError(f"Кнопка {number}: название должно быть строкой.")

        action = item.get("action", "none")
        if not isinstance(action, str) or action not in ACTION_TYPES:
            raise ConfigError(
                f"Кнопка {number}: неизвестное действие «{action}». "
                "Допустимые: " + ", ".join(ACTION_TYPES)
            )

        param = item.get("param", "")
        if param is None:
            param = ""
        if not isinstance(param, str):
            raise ConfigError(f"Кнопка {number}: параметр должен быть строкой.")
        param = param.strip()

        if action in NEEDS_PARAM and not param:
            raise ConfigError(
                f"Кнопка {number}: для действия "
                f"«{ACTION_TYPES[action]}» нужен параметр."
            )

        if action == "open_url" and param:
            if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", param):
                raise ConfigError(
                    f"Кнопка {number}: ссылка должна начинаться со схемы, "
                    "например https://example.com"
                )

        if action == "key" and param:
            try:
                parse_combo(param)
            except ConfigError as exc:
                raise ConfigError(f"Кнопка {number}: {exc}") from exc

        # Номер физической кнопки (1..6), которая вызывает эту строку.
        # По умолчанию совпадает с номером строки.
        physical = item.get("button", number)
        if isinstance(physical, str) and physical.strip().isdigit():
            physical = int(physical.strip())
        if (
            not isinstance(physical, int)
            or isinstance(physical, bool)
            or not 1 <= physical <= 6
        ):
            raise ConfigError(
                f"Кнопка {number}: номер физической кнопки должен быть "
                "целым числом от 1 до 6."
            )
        if physical in used_buttons:
            raise ConfigError(
                f"Физическая кнопка {physical} назначена дважды: "
                f"строкам {used_buttons[physical]} и {number}."
            )
        used_buttons[physical] = number

        buttons[str(number)] = {
            "name": name.strip(),
            "action": action,
            "param": param,
            "button": physical,
        }

    ignore = _clean_ignore(raw.get("ignore", DEFAULT_IGNORE))
    return {"led": led, "buttons": buttons, "ignore": ignore}


def load_config() -> dict[str, Any]:
    """Читает и проверяет config.json. Бросает ConfigError с понятным текстом."""
    path = config_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"Файл конфигурации не найден: {path}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Не удалось прочитать {path}: {exc}") from exc

    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"Ошибка JSON в {path}, строка {exc.lineno}, колонка {exc.colno}: "
            f"{exc.msg}"
        ) from exc

    return normalize_config(raw)


def ensure_config() -> Path:
    """Создаёт стандартный конфиг, только если файла ещё нет."""
    path = config_path()
    if not path.exists():
        save_config(default_config(), make_backup=False)
    return path


def save_config(data: Any, make_backup: bool = True) -> tuple[Path, Path | None]:
    """Проверяет и атомарно сохраняет конфиг.

    Возвращает (путь_конфига, путь_бэкапа_или_None). Перед перезаписью
    существующего файла создаётся копия config.json.bak-ГГГГММДД-ЧЧММСС.
    """
    normalized = normalize_config(data)
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    backup: Path | None = None
    if make_backup and path.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        candidate = path.with_name(f"{path.name}.bak-{stamp}")
        counter = 1
        while candidate.exists():
            candidate = path.with_name(f"{path.name}.bak-{stamp}-{counter}")
            counter += 1
        try:
            shutil.copy2(path, candidate)
            backup = candidate
        except OSError as exc:
            raise ConfigError(f"Не удалось сделать резервную копию: {exc}") from exc

    # Пишем во временный файл в той же папке и переименовываем:
    # демон никогда не увидит наполовину записанный JSON.
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=".config-", delete=False
        ) as tmp:
            tmp_name = tmp.name
            json.dump(normalized, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_name, path)
    except OSError as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise ConfigError(f"Не удалось сохранить {path}: {exc}") from exc

    return path, backup


# ---------------------------------------------------------------------------
# Плата
# ---------------------------------------------------------------------------

def find_port() -> str | None:
    """Ищет порт платы по USB VID 0x2E8A.

    MACROPAD_PORT позволяет вручную указать порт (полезно для отладки).
    Возвращает путь вида /dev/ttyACM0 или None.
    """
    override = os.environ.get("MACROPAD_PORT")
    if override:
        return override

    try:
        from serial.tools import list_ports
    except ImportError as exc:
        raise RuntimeError(
            "Не установлен pyserial. Установите пакет python3-serial."
        ) from exc

    ports = list(list_ports.comports())
    matches = [p for p in ports if p.vid == USB_VID]

    # Предпочитаем «обычный» ttyACM, если устройств несколько.
    matches.sort(key=lambda p: (not p.device.startswith("/dev/ttyACM"), p.device))
    return matches[0].device if matches else None


# ---------------------------------------------------------------------------
# Состояние микрофона (только pactl — работает и с PipeWire, и с PulseAudio)
# ---------------------------------------------------------------------------

def _pactl(*args: str, timeout: float = 3.0) -> subprocess.CompletedProcess[str]:
    if not shutil.which("pactl"):
        raise RuntimeError("Команда pactl не найдена (пакет pulseaudio-utils).")
    return subprocess.run(
        ["pactl", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def parse_source_outputs(text: str) -> list[dict[str, str]]:
    """Разбирает вывод `pactl list source-outputs`.

    Возвращает список потоков: id, app, binary, media.
    """
    outputs: list[dict[str, str]] = []
    current: dict[str, str] | None = None

    for line in text.splitlines():
        if line.startswith("Source Output #"):
            if current is not None:
                outputs.append(current)
            current = {
                "id": line.split("#", 1)[1].strip(),
                "app": "",
                "binary": "",
                "media": "",
            }
            continue

        if current is None:
            continue

        match = re.match(
            r'^\s*(application\.name|application\.process\.binary|media\.name)\s*=\s*"?(.*?)"?\s*$',
            line,
        )
        if not match:
            continue

        key, value = match.groups()
        if key == "application.name":
            current["app"] = value
        elif key == "application.process.binary":
            current["binary"] = value
        else:
            current["media"] = value

    if current is not None:
        outputs.append(current)

    return outputs


def list_source_outputs() -> list[dict[str, str]]:
    result = _pactl("list", "source-outputs")
    if result.returncode != 0:
        error = (result.stderr or result.stdout).strip()
        raise RuntimeError(error or "pactl list source-outputs завершился с ошибкой")
    return parse_source_outputs(result.stdout)


def is_ignored(output: dict[str, str], ignore: list[str]) -> bool:
    haystack = " ".join(
        (output.get("app", ""), output.get("binary", ""), output.get("media", ""))
    ).casefold()
    return any(term.casefold() in haystack for term in ignore if term.strip())


def active_mic_apps(outputs: list[dict[str, str]] | None = None) -> list[str]:
    """Приложения, которые прямо сейчас читают микрофон (для списка выбора)."""
    if outputs is None:
        outputs = list_source_outputs()
    names: dict[str, str] = {}
    for output in outputs:
        if not any(
            output.get(key, "").strip() for key in ("app", "binary", "media")
        ):
            continue
        name = short_app_name(output).strip()
        if name and name.casefold() not in names:
            names[name.casefold()] = name
    return sorted(names.values(), key=str.casefold)


def _application_dirs() -> list[Path]:
    """Каталоги с .desktop-файлами (включая Flatpak)."""
    data_home = Path(
        os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")
    )
    data_dirs = os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share")
    directories = [data_home / "applications"]
    for item in data_dirs.split(":"):
        if item.strip():
            directories.append(Path(item) / "applications")
    # Flatpak тоже экспортирует .desktop в эти каталоги.
    directories.append(
        Path.home() / ".local" / "share" / "flatpak" / "exports" / "share" / "applications"
    )
    directories.append(Path("/var/lib/flatpak/exports/share/applications"))
    # Не повторяем один и тот же каталог дважды.
    result: list[Path] = []
    seen: set[str] = set()
    for directory in directories:
        key = str(directory)
        if key not in seen:
            seen.add(key)
            result.append(directory)
    return result


def list_installed_apps() -> list[str]:
    """Названия и исполняемые файлы приложений из .desktop.

    Возвращает строки, которые можно положить в `ignore`: имя приложения
    («HushMic», «Firefox») и имя бинарника («firefox»). Поиск в ignore
    регистронезависимый и подстроковый, поэтому этого достаточно.
    """
    directories = _application_dirs()

    apps: dict[str, str] = {}

    def add(value: str) -> None:
        value = value.strip()
        if value and value.casefold() not in apps:
            apps[value.casefold()] = value

    skip_exec = {"env", "sh", "bash", "flatpak", "run", "sudo", "nohup"}

    for directory in directories:
        try:
            files = sorted(directory.glob("*.desktop"))
        except OSError:
            continue
        for path in files:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            name = ""
            exec_line = ""
            for line in text.splitlines():
                if not name and line.startswith("Name="):
                    name = line[5:].strip()
                elif not exec_line and line.startswith("Exec="):
                    exec_line = line[5:].strip()
                if name and exec_line:
                    break
            if not name:
                continue

            add(name)
            try:
                parts = shlex.split(exec_line)
            except ValueError:
                parts = exec_line.split()
            for part in parts:
                if part.startswith("%") or part.startswith("-"):
                    continue
                if "=" in part and not part.startswith("/"):
                    continue
                binary = os.path.basename(part)
                if binary and binary.casefold() not in skip_exec:
                    add(binary)
                    break

    return sorted(apps.values(), key=str.casefold)


def list_launch_apps() -> list[tuple[str, str]]:
    """Приложения из .desktop, которые можно запустить действием open_app.

    Возвращает список пар (название, команда). Команда — это строка Exec
    без field-code (`%U`, `%F` и т. п.), её можно сразу записать в `param`.
    Служебные записи (Hidden/NoDisplay) пропускаются.
    """
    apps: dict[str, tuple[str, str]] = {}

    for directory in _application_dirs():
        try:
            files = sorted(directory.glob("*.desktop"))
        except OSError:
            continue
        for path in files:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            name = ""
            exec_line = ""
            entry_type = ""
            hidden = False
            no_display = False
            for line in text.splitlines():
                if line.startswith("Name="):
                    if not name:
                        name = line[5:].strip()
                elif line.startswith("Exec="):
                    if not exec_line:
                        exec_line = line[5:].strip()
                elif line.startswith("Type="):
                    entry_type = line[5:].strip()
                elif line.startswith("Hidden="):
                    hidden = line[7:].strip().casefold() == "true"
                elif line.startswith("NoDisplay="):
                    no_display = line[10:].strip().casefold() == "true"

            if not name or not exec_line:
                continue
            if entry_type and entry_type.casefold() != "application":
                continue
            if hidden or no_display:
                continue

            try:
                parts = shlex.split(exec_line)
            except ValueError:
                continue
            # Field-code вида %U/%f — это не аргумент, а подстановка.
            # Flatpak дополнительно оборачивает их в @@u ... @@.
            parts = [
                part
                for part in parts
                if not part.startswith("%")
                and not part.startswith("@@")
                and part != "--file-forwarding"
            ]
            if not parts:
                continue

            command = shlex.join(parts)
            key = command.casefold()
            if key not in apps:
                apps[key] = (name, command)

    return sorted(apps.values(), key=lambda pair: (pair[0].casefold(), pair[1].casefold()))


def set_led(enabled: bool, make_backup: bool = False) -> Path:
    """Быстро включает/выключает светодиод, не трогая остальные настройки."""
    data = load_config()
    data["led"] = bool(enabled)
    path, _backup = save_config(normalize_config(data), make_backup=make_backup)
    return path


def source_is_muted() -> bool:
    result = _pactl("get-source-mute", "@DEFAULT_SOURCE@")
    if result.returncode != 0:
        error = (result.stderr or result.stdout).strip()
        raise RuntimeError(error or "pactl get-source-mute завершился с ошибкой")
    # Вывод: "Mute: yes" или "Mute: no". Ищем именно yes.
    return "yes" in result.stdout.casefold()


def get_mic_status(ignore: list[str] | None = None) -> dict[str, Any]:
    """Возвращает состояние микрофона.

    in_use / muted могут быть None, если pactl не смог ответить: в этом случае
    демон лучше оставить текущий цвет, чем показать неверный.
    """
    ignore = list(ignore or DEFAULT_IGNORE)
    status: dict[str, Any] = {
        "in_use": None,
        "muted": None,
        "outputs": [],
        "outputs_error": None,
        "mute_error": None,
    }

    try:
        outputs = list_source_outputs()
        for output in outputs:
            output["ignored"] = "1" if is_ignored(output, ignore) else "0"
        status["outputs"] = outputs
        status["in_use"] = any(o["ignored"] == "0" for o in outputs)
    except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
        status["outputs_error"] = str(exc)

    try:
        status["muted"] = source_is_muted()
    except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
        status["mute_error"] = str(exc)

    return status


def mic_color(in_use: bool | None, muted: bool | None) -> str | None:
    """Цвет для платы: b — не используется, g — используется, r — замьючен."""
    if in_use is None or muted is None:
        return None
    if not in_use:
        return "b"
    return "r" if muted else "g"


# ---------------------------------------------------------------------------
# Действия
# ---------------------------------------------------------------------------

def session_environment() -> dict[str, str]:
    """Окружение графического сеанса для запускаемых программ.

    Демон стартует вместе с user-менеджером systemd, иногда раньше, чем
    Plasma импортирует DISPLAY/WAYLAND_DISPLAY/XAUTHORITY и пользовательский
    PATH. Поэтому перед запуском программы забираем актуальное окружение
    у `systemctl --user show-environment`, а если это не удалось — ищем
    Wayland-сокет и Xauthority самостоятельно.
    """
    env = dict(os.environ)

    try:
        result = subprocess.run(
            ["systemctl", "--user", "show-environment"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                key, separator, value = line.partition("=")
                # Служебные переменные оболочки нам не нужны.
                if separator and key and not key.startswith("_"):
                    env[key] = value
    except (OSError, subprocess.SubprocessError):
        pass

    runtime = Path(env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")

    if not env.get("WAYLAND_DISPLAY"):
        for socket in sorted(runtime.glob("wayland-*")):
            if socket.suffix != ".lock":
                env["WAYLAND_DISPLAY"] = socket.name
                break

    if not env.get("DISPLAY"):
        for number in (0, 1, 2):
            if Path(f"/tmp/.X11-unix/X{number}").exists():
                env["DISPLAY"] = f":{number}"
                break

    if not env.get("XAUTHORITY"):
        xauths = sorted(
            runtime.glob("xauth_*"),
            key=lambda path: path.stat().st_mtime,
        )
        if xauths:
            env["XAUTHORITY"] = str(xauths[-1])

    # Пользовательские программы часто лежат в ~/.local/bin.
    local_bin = str(Path.home() / ".local" / "bin")
    path_parts = env.get("PATH", "").split(":")
    if local_bin not in path_parts:
        env["PATH"] = local_bin + (":" + env["PATH"] if env.get("PATH") else "")

    return env


def _start_detached(argv: list[str] | str, shell: bool = False) -> None:
    """Запускает процесс/команду, не блокируя демон и не привязывая к нему."""
    subprocess.Popen(
        argv,
        shell=shell,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
        env=session_environment(),
    )


def _run_quick(args: list[str], timeout: float = 5.0) -> tuple[bool, str]:
    """Быстрая команда (pactl/playerctl) с захватом ошибок."""
    name = args[0]
    if not shutil.which(name):
        return False, f"Команда {name} не найдена."

    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"Команда {name} не ответила за {timeout:.0f} с."
    except OSError as exc:
        return False, f"Не удалось запустить {name}: {exc}"

    if result.returncode != 0:
        error = (result.stderr or result.stdout).strip()
        return False, error or f"{name} завершился с кодом {result.returncode}."
    return True, "Готово."


def run_action(button: dict[str, Any]) -> tuple[bool, str]:
    """Выполняет действие кнопки. Возвращает (успех, сообщение).

    command/open_url/open_app запускаются отдельно и не блокируют демон.
    """
    action = button.get("action", "none")
    param = (button.get("param") or "").strip()

    try:
        if action == "none":
            return True, "Действие не назначено."

        if action == "command":
            if not param:
                return False, "Пустая команда."
            _start_detached(param, shell=True)
            return True, f"Команда запущена: {param}"

        if action == "open_url":
            if not param:
                return False, "Пустая ссылка."
            # В Debian бинарник Brave называется brave-browser, а не brave.
            browser = next(
                (name for name in ("brave-browser", "brave") if shutil.which(name)),
                None,
            )
            if browser:
                _start_detached([browser, param])
                return True, f"Открываю ссылку: {param} (через Brave)"
            if not shutil.which("xdg-open"):
                return False, "Команда xdg-open не найдена."
            _start_detached(["xdg-open", param])
            return True, f"Открываю ссылку: {param} (через системный браузер)"

        if action == "key":
            if not param:
                return False, "Пустое сочетание клавиш."
            try:
                parse_combo(param)
            except ConfigError as exc:
                return False, str(exc)
            # Сочетание отправляет прошивка через USB-HID; демон делает это
            # сам, когда получает событие кнопки. Из GUI проверить нельзя.
            return False, (
                "Сочетание клавиш отправляет плата при нажатии кнопки. "
                "Проверьте кнопкой на макропаде."
            )

        if action == "open_app":
            if not param:
                return False, "Не указана программа."
            try:
                argv = shlex.split(param)
            except ValueError as exc:
                return False, f"Ошибка в пути/аргументах программы: {exc}"
            if not argv:
                return False, "Не указана программа."
            argv[0] = os.path.expanduser(argv[0])
            if "/" in argv[0] and not Path(argv[0]).exists():
                return False, f"Файл не найден: {argv[0]}"
            _start_detached(argv)
            return True, f"Запускаю: {param}"

        if action == "mic_toggle":
            return _run_quick(
                ["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle"]
            )

        if action == "volume_up":
            return _run_quick(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+5%"])

        if action == "volume_down":
            return _run_quick(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-5%"])

        if action == "volume_mute":
            return _run_quick(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])

        if action == "media_play_pause":
            return _run_quick(["playerctl", "play-pause"])

        if action == "media_next":
            return _run_quick(["playerctl", "next"])

        if action == "media_prev":
            return _run_quick(["playerctl", "previous"])

        return False, f"Неизвестное действие: {action}"
    except OSError as exc:
        return False, f"Ошибка запуска: {exc}"


# ---------------------------------------------------------------------------
# Мелочи
# ---------------------------------------------------------------------------

def short_app_name(output: dict[str, str]) -> str:
    """Название приложения для логов и окна GUI."""
    return (
        output.get("app")
        or output.get("binary")
        or output.get("media")
        or "неизвестное приложение"
    )


if __name__ == "__main__":
    # Небольшая диагностика: python3 macropad_common.py
    print("Конфиг:", config_path())
    print("Лог:   ", log_path())
    try:
        port = find_port()
        print("Плата: ", port or "не найдена")
    except Exception as exc:  # noqa: BLE001 — это диагностический вывод
        print("Плата:  ошибка:", exc)

    status = get_mic_status()
    print("Микрофон:", "используется" if status["in_use"] else "не используется",
          "| замьючен" if status["muted"] else "| не замьючен")
    for item in status["outputs"]:
        mark = "игнорируется" if item["ignored"] == "1" else "учитывается"
        print(f"  - #{item['id']} {short_app_name(item)} ({mark})")
    for key in ("outputs_error", "mute_error"):
        if status[key]:
            print(f"  ошибка {key}: {status[key]}")
