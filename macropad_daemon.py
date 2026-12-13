#!/usr/bin/env python3
"""macropad_daemon.py — демон макропада.

Что делает:
  - находит плату по USB VID 0x2E8A (или по MACROPAD_PORT) и переподключается
    при отключении кабеля;
  - читает строки B1..B6 и выполняет действие из ~/.config/macropad/config.json;
  - перечитывает конфиг при изменении файла, без перезапуска;
  - каждые 0,5 с проверяет микрофон через pactl и отправляет b/g/r при смене;
  - пишет логи в stdout и ~/.local/state/macropad/daemon.log;
  - сохраняет последнее нажатие в ~/.local/state/macropad/last_button.json
    (этот файл читает GUI в режиме «Проверка переназначения»).

Запуск вручную: python3 macropad_daemon.py --verbose
Сервис: systemctl --user status macropad.service
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from logging.handlers import RotatingFileHandler
from typing import Any

import macropad_common as common

LOG = logging.getLogger("macropad")

# Как часто проверять состояние микрофона и конфиг (секунды).
MIC_INTERVAL = 0.5
CONFIG_INTERVAL = 1.0

# Сколько секунд горит синий после того, как микрофон перестали использовать.
BLUE_SECONDS = 3.0

# Как часто повторять предупреждение об ошибке pactl, чтобы не забить лог.
PACTL_WARN_INTERVAL = 60.0


def setup_logging(verbose: bool = False) -> None:
    LOG.setLevel(logging.DEBUG if verbose else logging.INFO)
    LOG.handlers.clear()
    LOG.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(formatter)
    LOG.addHandler(stdout_handler)

    # Файл лога может быть недоступен (нет прав/диска) — тогда работаем без него.
    try:
        common.state_dir().mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            common.log_path(),
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        LOG.addHandler(file_handler)
    except OSError as exc:
        LOG.warning("Не удалось открыть файл лога %s: %s", common.log_path(), exc)


class ConfigWatcher:
    """Хранит конфиг и перезагружает его при изменении файла."""

    def __init__(self) -> None:
        self.data = common.default_config()
        self.signature: tuple[int, int, int] | None = None
        self.loaded_once = False
        self.last_error: str | None = None
        self.reload_if_changed()

    def _file_signature(self) -> tuple[int, int, int] | None:
        try:
            stat = os.stat(common.config_path())
        except FileNotFoundError:
            return None
        except OSError as exc:
            LOG.warning("Не удалось проверить конфиг: %s", exc)
            return self.signature
        return (stat.st_mtime_ns, stat.st_size, stat.st_ino)

    def reload_if_changed(self) -> None:
        signature = self._file_signature()
        if signature is not None and signature == self.signature:
            return

        if signature is None:
            # Конфиг удалили — создаём стандартный, но старый в памяти не теряем.
            LOG.warning("Конфиг не найден, создаю стандартный: %s", common.config_path())
            try:
                common.ensure_config()
            except common.ConfigError as exc:
                LOG.error("Не удалось создать конфиг: %s", exc)
                self.signature = None
                return
            signature = self._file_signature()

        try:
            data = common.load_config()
        except common.ConfigError as exc:
            # Важно: при ошибке продолжаем работать со старым конфигом.
            if str(exc) != self.last_error:
                LOG.error("Ошибка конфига, использую предыдущий: %s", exc)
                self.last_error = str(exc)
            self.signature = signature
            return

        self.data = data
        self.last_error = None
        self.signature = signature
        if self.loaded_once:
            LOG.info("Конфиг перечитан: %s", common.config_path())
        else:
            LOG.info("Конфиг загружен: %s", common.config_path())
            self.loaded_once = True


class MacropadDaemon:
    def __init__(self) -> None:
        self.running = True
        self.config = ConfigWatcher()
        self.current_color: str | None = None
        # До какого момента (time.monotonic) горит синий после микрофона.
        self.blue_until: float | None = None
        self.no_port_logged = False
        self.last_pactl_warning = 0.0

    # --- управление жизненным циклом -------------------------------------

    def request_stop(self, signum: int, _frame: object) -> None:
        LOG.info("Получен сигнал %s, завершаюсь...", signum)
        self.running = False

    def _sleep(self, seconds: float) -> None:
        """Сон маленькими шагами, чтобы быстро реагировать на SIGTERM."""
        end = time.monotonic() + seconds
        while self.running and time.monotonic() < end:
            time.sleep(0.1)

    def run(self) -> int:
        signal.signal(signal.SIGINT, self.request_stop)
        signal.signal(signal.SIGTERM, self.request_stop)

        LOG.info("Демон запущен. Конфиг: %s", common.config_path())
        LOG.info("Лог-файл: %s", common.log_path())

        while self.running:
            try:
                port = common.find_port()
            except Exception as exc:  # noqa: BLE001 — показываем причину и ждём
                LOG.error("Поиск платы не удался: %s", exc)
                self._sleep(5.0)
                continue

            if not port:
                if not self.no_port_logged:
                    LOG.info("Плата не найдена, жду подключения (VID 0x%04X)...", common.USB_VID)
                    self.no_port_logged = True
                self._sleep(1.0)
                continue

            self.no_port_logged = False
            try:
                self._serial_session(port)
            except Exception as exc:  # noqa: BLE001 — любая ошибка = переподключение
                LOG.warning("Соединение с платой потеряно: %s", exc)
                self.current_color = None
                self.blue_until = None
                self._sleep(1.0)

        LOG.info("Демон остановлен.")
        return 0

    # --- работа с платой -------------------------------------------------

    def _serial_session(self, port: str) -> None:
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError(
                "Не установлен pyserial. Установите пакет python3-serial."
            ) from exc

        LOG.info("Подключаюсь к %s ...", port)
        try:
            ser = serial.Serial(port, 115200, timeout=0.2, write_timeout=1.0)
        except (serial.SerialException, OSError) as exc:
            if not os.path.exists(port):
                raise RuntimeError(
                    f"Порт {port} не найден — плата отключена?"
                ) from exc
            raise RuntimeError(
                f"Не удалось открыть {port}: {exc}. "
                "Проверьте udev-правило или группу dialout."
            ) from exc

        LOG.info("Плата подключена: %s", port)
        self.current_color = None
        self.blue_until = None

        try:
            try:
                ser.reset_input_buffer()
            except (serial.SerialException, OSError):
                pass

            # Сразу приводим светодиод к текущему состоянию микрофона.
            # Если pactl недоступен, оставляем синий цвет из прошивки.
            self._update_mic(ser, force=True)

            next_mic = time.monotonic() + MIC_INTERVAL
            next_config = time.monotonic() + CONFIG_INTERVAL

            while self.running:
                now = time.monotonic()

                # --- конфиг ---
                if now >= next_config:
                    led_before = self.config.data.get("led", True)
                    self.config.reload_if_changed()
                    if self.config.data.get("led", True) != led_before:
                        # Светодиод включили/выключили — сразу применяем.
                        self._update_mic(ser, force=True)
                    next_config = now + CONFIG_INTERVAL

                # --- события кнопок ---
                line = ser.readline()
                if line:
                    self._handle_line(line, ser)
                elif not os.path.exists(port):
                    # Порт исчез (выдернули кабель). pyserial на это не всегда
                    # бросает исключение, поэтому проверяем сами.
                    raise ConnectionError("порт исчез")

                # --- индикатор микрофона ---
                now = time.monotonic()
                if now >= next_mic:
                    self._update_mic(ser)
                    next_mic = now + MIC_INTERVAL
        finally:
            try:
                ser.close()
            except (serial.SerialException, OSError):
                pass
            LOG.info("Отключено от %s", port)

    def _handle_line(self, raw: bytes, ser: object) -> None:
        text = raw.decode("utf-8", "replace").strip()
        if not text:
            return

        for token in text.split():
            if len(token) == 2 and token[0] == "B" and token[1] in "123456":
                self._run_button(int(token[1]), ser)
            else:
                LOG.debug("Неизвестная строка от платы: %r", token)

    def _find_button(self, number: int) -> tuple[int | None, dict[str, Any] | None]:
        """Находит строку настроек для физической кнопки number."""
        for slot_text, item in self.config.data["buttons"].items():
            try:
                physical = int(item.get("button", slot_text))
            except (TypeError, ValueError):
                physical = int(slot_text)
            if physical == number:
                return int(slot_text), item
        return None, None

    def _run_button(self, number: int, ser: object) -> None:
        slot, button = self._find_button(number)
        if button is None:
            button = common.default_button(number)
            slot = number

        name = button.get("name") or f"Кнопка {number}"
        action = button.get("action", "none")

        # Сообщаем GUI о нажатии: режим «Проверка переназначения».
        try:
            common.write_last_button(number, button, slot)
        except OSError as exc:
            LOG.debug("Не удалось записать событие кнопки: %s", exc)

        where = f"Кнопка {number}"
        if slot != number:
            where += f" [строка {slot}]"

        if action == "none":
            LOG.info("%s (%s): действие не назначено", where, name)
            return

        LOG.info("%s (%s): %s %s", where, name, action, button.get("param", ""))
        try:
            if action == "key":
                self._send_key(ser, button)
                return
            ok, message = common.run_action(button)
        except ConnectionError:
            # Порт сломался — пусть внешний цикл переподключится.
            raise
        except Exception as exc:  # noqa: BLE001 — демон не должен падать из-за действия
            LOG.exception("Ошибка выполнения действия кнопки %s: %s", number, exc)
            return

        if ok:
            LOG.info("  %s", message)
        else:
            LOG.error("  %s", message)

    def _send_key(self, ser: object, button: dict[str, object]) -> None:
        """Отправляет плата команду нажать сочетание клавиш через USB-HID."""
        param = str(button.get("param") or "").strip()
        try:
            modifiers, keycode = common.parse_combo(param)
        except common.ConfigError as exc:
            LOG.error("  %s", exc)
            return

        try:
            ser.write(f"K{modifiers:02X}{keycode:02X}\n".encode("ascii"))
            ser.flush()
        except Exception as exc:  # noqa: BLE001 — наверх, там переподключение
            raise ConnectionError(f"не удалось отправить сочетание: {exc}") from exc

        LOG.info("  Отправляю сочетание: %s", param)

    def _write_color(self, ser: object, color: str) -> None:
        try:
            ser.write(color.encode("ascii"))
            ser.flush()
        except Exception as exc:  # noqa: BLE001 — наверх, там переподключение
            raise ConnectionError(f"не удалось отправить цвет: {exc}") from exc

    def _update_mic(self, ser: object, force: bool = False) -> None:
        # Светодиод отключён в настройках — гасим его и не дёргаем pactl.
        if not self.config.data.get("led", True):
            self.blue_until = None
            if not force and self.current_color == "o":
                return
            self._write_color(ser, "o")
            self.current_color = "o"
            LOG.info("Индикатор: выключен (в настройках)")
            return

        status = common.get_mic_status(self.config.data.get("ignore"))
        color = common.mic_color(status["in_use"], status["muted"])

        if color is None:
            # pactl не ответил — не показываем неверный цвет, оставляем прежний.
            now = time.monotonic()
            if now - self.last_pactl_warning >= PACTL_WARN_INTERVAL:
                details = status.get("outputs_error") or status.get("mute_error")
                LOG.warning("Не удалось определить состояние микрофона: %s", details)
                self.last_pactl_warning = now
            return

        old = self.current_color
        now = time.monotonic()

        if color == "b":
            # Микрофон не используется: после красного/зелёного показываем
            # синий несколько секунд, затем гасим светодиод полностью.
            if old in ("g", "r"):
                self._write_color(ser, "b")
                self.current_color = "b"
                self.blue_until = now + BLUE_SECONDS
                LOG.info(
                    "Индикатор: %s -> b (микрофон больше не используется, "
                    "синий %.0f с)", old, BLUE_SECONDS,
                )
                return

            if old == "b" and self.blue_until is not None:
                if now < self.blue_until:
                    return
                self._write_color(ser, "o")
                self.current_color = "o"
                self.blue_until = None
                LOG.info("Индикатор: b -> o (погас)")
                return

            if self.blue_until is not None:
                return

            # Старт демона, переподключение платы или включение светодиода
            # в настройках: тоже показываем синий и затем гасим.
            if old == "o" and not force:
                return

            self._write_color(ser, "b")
            self.current_color = "b"
            self.blue_until = now + BLUE_SECONDS
            if old is None:
                LOG.info(
                    "Индикатор: b (не используется, погаснет через %.0f с)",
                    BLUE_SECONDS,
                )
            else:
                LOG.info(
                    "Индикатор: %s -> b (погаснет через %.0f с)",
                    old, BLUE_SECONDS,
                )
            return

        # Микрофон используется: красный при мьюте, зелёный без мьюта.
        if not force and color == old:
            return

        self._write_color(ser, color)
        self.current_color = color
        self.blue_until = None
        meaning = {
            "g": "используется, включён",
            "r": "используется, замьючен",
        }[color]
        if force and old is None:
            LOG.info("Индикатор: %s (%s)", color, meaning)
        else:
            LOG.info("Индикатор: %s -> %s (%s)", old or "—", color, meaning)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Демон макропада на RP2040: кнопки и индикатор микрофона."
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="подробный лог (DEBUG)"
    )
    args = parser.parse_args()

    setup_logging(args.verbose)
    return MacropadDaemon().run()


if __name__ == "__main__":
    sys.exit(main())
