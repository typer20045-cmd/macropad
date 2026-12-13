#!/usr/bin/env bash
#
# flash.sh — прошивка Pico через UF2, без Arduino IDE и без sudo.
#
# Зачем: Arduino IDE из Flatpak не видит udisksctl внутри песочницы и падает
# с "No drive to deploy". Этот скрипт работает на хосте: находит диск RPI-RP2,
# монтирует его через udisksctl и копирует готовый UF2.
#
# Использование:
#   ./flash.sh                         # взять самый свежий UF2 из кеша Arduino IDE
#   ./flash.sh path/to/macropad.ino.uf2
#   ./flash.sh --help
#
# Что нужно:
#   1. Скомпилировать скетч в Arduino IDE (Скетч → Экспорт бинарных файлов)
#      или через arduino-cli.
#   2. Перевести плату в BOOTSEL: зажать BOOTSEL, подключить USB, отпустить.
#
# Скрипт не использует sudo. Если udisksctl недоступен, диск можно смонтировать
# вручную через файловый менеджер.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
MOUNT_WAIT="${MOUNT_WAIT:-25}"

say() { printf '%s\n' "$*"; }

usage() {
  cat <<'EOF'
flash.sh — прошивка Pico через UF2, без sudo.

Использование:
  ./flash.sh                         взять firmware/macropad/build/macropad.ino.uf2
  ./flash.sh path/to/macropad.ino.uf2
  ./flash.sh --help

Порядок:
  1. Скомпилируйте скетч (Arduino IDE: Скетч → Экспорт бинарных файлов).
  2. Запустите ./flash.sh — скрипт сам переведёт плату в загрузчик,
     если она уже работает. Кнопка BOOTSEL нужна только если плата
     не определяется.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

UF2="${1:-}"

# --- если путь не задан, ищем свежий UF2 -----------------------------------

if [[ -z "$UF2" ]]; then
  candidates=(
    "$SCRIPT_DIR/firmware/macropad/build/macropad.ino.uf2"
    "$SCRIPT_DIR/firmware/macropad/macropad.ino.uf2"
    "$SCRIPT_DIR/build/macropad.ino.uf2"
  )
  for candidate in "${candidates[@]}"; do
    if [[ -f "$candidate" ]]; then
      UF2="$candidate"
      break
    fi
  done
fi

if [[ -z "$UF2" ]]; then
  # Кеш Arduino IDE 2.x (обычная установка и Flatpak).
  while IFS= read -r candidate; do
    if [[ -n "$candidate" && -f "$candidate" ]]; then
      UF2="$candidate"
      break
    fi
  done < <(
    find \
      "$HOME/.var/app/cc.arduino.IDE2/cache/arduino/sketches" \
      "$HOME/.cache/arduino/sketches" \
      -type f -name 'macropad.ino.uf2' -printf '%T@ %p\n' 2>/dev/null \
      | sort -nr | cut -d' ' -f2-
  )
fi

if [[ -z "$UF2" || ! -f "$UF2" ]]; then
  say "Не найден файл macropad.ino.uf2."
  say ""
  say "Скомпилируйте скетч в Arduino IDE:"
  say "  Скетч → Экспорт бинарных файлов (Sketch → Export Compiled Binary)"
  say "и запустите:"
  say "  ./flash.sh"
  say ""
  say "Либо укажите путь явно:"
  say "  ./flash.sh /путь/к/macropad.ino.uf2"
  exit 1
fi

say "UF2: $UF2"

# Проверяем сигнатуру UF2: первые 4 байта — "UF2\n" (55 46 32 0A).
magic="$(od -An -tx1 -N4 "$UF2" | tr -d ' \n')"
if [[ "$magic" != "5546320a" ]]; then
  say "Ошибка: это не UF2-файл (неверная сигнатура)."
  exit 1
fi

# --- ждём диск RPI-RP2 ------------------------------------------------------

say ""
say "Ищу диск RPI-RP2."
say "Если плата ещё не в режиме загрузчика: зажмите BOOTSEL,"
say "подключите USB и отпустите кнопку."

# Если плата уже работает в обычном режиме, переводим её в загрузчик
# «касанием» 1200 бод — так делает Arduino IDE. Кнопка BOOTSEL не нужна.
pico_tty=""
for tty in /dev/ttyACM*; do
  [[ -e "$tty" ]] || continue
  if udevadm info -q property -n "$tty" 2>/dev/null | grep -q '^ID_VENDOR_ID=2e8a$'; then
    pico_tty="$tty"
    break
  fi
done

if [[ -n "$pico_tty" && ! -L /dev/disk/by-label/RPI-RP2 ]]; then
  say "Плата работает ($pico_tty). Перевожу в режим загрузчика..."
  if stty -F "$pico_tty" 1200 2>/dev/null; then
    say "Ожидаю загрузчик..."
  else
    say "Не удалось перевести автоматически. Зажмите BOOTSEL и переподключите USB."
  fi
fi

DEV=""
for ((i = 1; i <= MOUNT_WAIT; i++)); do
  if [[ -L /dev/disk/by-label/RPI-RP2 ]]; then
    DEV="$(readlink -f /dev/disk/by-label/RPI-RP2)"
    break
  fi
  sleep 1
done

if [[ -z "$DEV" || ! -b "$DEV" ]]; then
  say ""
  say "Диск RPI-RP2 не появился за ${MOUNT_WAIT} секунд."
  say "Проверьте:"
  say "  lsusb | grep -i 2e8a          # должен быть 2e8a:0003"
  say "  lsblk -o NAME,SIZE,LABEL      # должен быть раздел RPI-RP2"
  say "  кабель USB (не только зарядка) и режим BOOTSEL."
  exit 1
fi

say "Раздел: $DEV"

# --- монтируем без sudo -----------------------------------------------------

MOUNT="$(findmnt -n -o TARGET -S "$DEV" 2>/dev/null || true)"

if [[ -z "$MOUNT" ]]; then
  if ! command -v udisksctl >/dev/null 2>&1; then
    say "udisksctl не найден. Смонтируйте RPI-RP2 вручную через файловый менеджер"
    say "и запустите скрипт снова."
    exit 1
  fi

  say "Монтирую $DEV без sudo (udisksctl)..."
  mount_output="$(udisksctl mount -b "$DEV" 2>&1 || true)"
  MOUNT="$(sed -n 's/^Mounted .* at \(.*\)\.$/\1/p' <<<"$mount_output" | head -1)"
  if [[ -z "$MOUNT" ]]; then
    # Бывает "already mounted at ..." — перечитываем через findmnt.
    MOUNT="$(findmnt -n -o TARGET -S "$DEV" 2>/dev/null || true)"
  fi
  if [[ -z "$MOUNT" ]]; then
    say "Не удалось смонтировать автоматически:"
    say "$mount_output"
    say ""
    say "Откройте RPI-RP2 в файловом менеджере (он смонтируется сам)"
    say "и запустите ./flash.sh ещё раз."
    exit 1
  fi
fi

say "Точка монтирования: $MOUNT"

if [[ ! -f "$MOUNT/INFO_UF2.TXT" ]]; then
  say "В $MOUNT нет INFO_UF2.TXT — это не диск Pico?"
  exit 1
fi

# --- копируем ---------------------------------------------------------------

say ""
say "Копирую прошивку на плату..."

if cp -- "$UF2" "$MOUNT/MACROPAD.UF2"; then
  sync 2>/dev/null || true
  say "Файл скопирован. Плата должна перезагрузиться сама."
else
  # При успешной прошивке диск исчезает прямо во время копирования,
  # и cp может вернуть ошибку. Это нормально, если диск уже отключился.
  if [[ ! -f "$MOUNT/INFO_UF2.TXT" ]]; then
    say "Диск исчез во время копирования — вероятно, прошивка уже пошла."
  else
    say "Ошибка копирования. Диск всё ещё на месте."
    exit 1
  fi
fi

# --- проверяем результат ----------------------------------------------------

say ""
say "Жду появления платы в обычном режиме..."
for ((i = 1; i <= 10; i++)); do
  # 000a — обычная прошивка, 000b — прошивка с USB-клавиатурой (HID).
  if lsusb 2>/dev/null | grep -Eq '2e8a:000[ab]'; then
    say "Готово: плата определяется как Raspberry Pi Pico."
    say "Порт: $(ls /dev/ttyACM* 2>/dev/null | tr '\n' ' ')"
    exit 0
  fi
  sleep 1
done

if lsusb 2>/dev/null | grep -q '2e8a:0003'; then
  say "Плата всё ещё в BOOTSEL (2e8a:0003). Прошивка не записалась."
  say "Попробуйте ещё раз или скопируйте MACROPAD.UF2 в $MOUNT вручную."
  exit 1
fi

say "Плата не видна в lsusb. Проверьте USB-кабель и подключение."
exit 1
