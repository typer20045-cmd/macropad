#!/usr/bin/env bash
#
# install.sh — установка макропада для текущего пользователя.
#
# Скрипт идемпотентный: повторный запуск не ломает уже сделанное.
# Перед изменениями показывает план и спрашивает подтверждение.
#
# Использование:
#   ./install.sh                 # обычная установка (спросит подтверждение)
#   ./install.sh --yes           # без вопросов
#   ./install.sh --dry-run       # только показать, что будет сделано
#   ./install.sh --skip-packages # не устанавливать системные пакеты
#   ./install.sh --skip-udev     # не трогать /etc/udev и группу dialout
#   ./install.sh --skip-service  # не включать systemd-сервис
#
# sudo используется только для системных изменений:
#   - установка пакетов apt;
#   - файл /etc/udev/rules.d/99-macropad.rules;
#   - добавление пользователя в группу dialout.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

USER_NAME="${USER:-$(id -un)}"
HOME_DIR="${HOME:?Переменная HOME не задана}"

PREFIX="${XDG_DATA_HOME:-$HOME_DIR/.local/share}/macropad"
BIN_DIR="$HOME_DIR/.local/bin"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME_DIR/.config}/macropad"
CONFIG_FILE="$CONFIG_DIR/config.json"
STATE_DIR="${XDG_STATE_HOME:-$HOME_DIR/.local/state}/macropad"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME_DIR/.config}/systemd/user"
UNIT_FILE="$UNIT_DIR/macropad.service"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME_DIR/.local/share}/applications"
DESKTOP_FILE="$DESKTOP_DIR/macropad.desktop"
UDEV_FILE="/etc/udev/rules.d/99-macropad.rules"

PACKAGES=(python3-serial python3-tk playerctl pulseaudio-utils)
MISSING_PACKAGES=()

ASSUME_YES=0
DRY_RUN=0
SKIP_PACKAGES=0
SKIP_UDEV=0
SKIP_SERVICE=0
NEED_RELOGIN=0
SERVICE_OK=0

usage() {
  cat <<'EOF'
install.sh — установка макропада для текущего пользователя.

Использование:
  ./install.sh                 обычная установка (спросит подтверждение)
  ./install.sh --yes           без вопросов
  ./install.sh --dry-run       только показать, что будет сделано
  ./install.sh --skip-packages не устанавливать системные пакеты
  ./install.sh --skip-udev     не трогать /etc/udev и группу dialout
  ./install.sh --skip-service  не включать systemd-сервис

sudo используется только для системных изменений:
  - установка пакетов apt;
  - файл /etc/udev/rules.d/99-macropad.rules;
  - добавление пользователя в группу dialout.
EOF
}

while (($# > 0)); do
  case "$1" in
    -y|--yes) ASSUME_YES=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --skip-packages) SKIP_PACKAGES=1 ;;
    --skip-udev) SKIP_UDEV=1 ;;
    --skip-service) SKIP_SERVICE=1 ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "Неизвестный параметр: $1" >&2
      echo "Запустите $0 --help" >&2
      exit 2
      ;;
  esac
  shift
done

say() { printf '%s\n' "$*"; }

# run/sudo_run печатают команду в dry-run и выполняют в обычном режиме.
run() {
  if ((DRY_RUN)); then
    printf '  [dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

sudo_run() {
  if ((DRY_RUN)); then
    printf '  [dry-run] sudo %s\n' "$*"
  else
    sudo "$@"
  fi
}

sed_escape() {
  printf '%s' "$1" | sed -e 's/[&|\\]/\\&/g'
}

render_template() {
  local template="$1" destination="$2"
  if ((DRY_RUN)); then
    say "  [dry-run] создать $destination из $(basename "$template")"
    return
  fi
  sed \
    -e "s|@PYTHON@|$(sed_escape "$PYTHON")|g" \
    -e "s|@PREFIX@|$(sed_escape "$PREFIX")|g" \
    "$template" > "$destination"
  chmod 644 "$destination"
}

# ---------------------------------------------------------------------------
# Проверки до изменений
# ---------------------------------------------------------------------------

if ((EUID == 0)); then
  echo "Не запускайте install.sh от root: файлы должны принадлежать вашему" >&2
  echo "пользователю. sudo скрипт вызовет сам, когда это действительно нужно." >&2
  exit 1
fi

PYTHON="$(command -v python3 || true)"
if [[ -z "$PYTHON" ]]; then
  echo "Не найден python3. Установите его: sudo apt-get install python3" >&2
  exit 1
fi

for required in \
  macropad_common.py macropad_daemon.py macropad_gui.py README.md \
  examples/config.json udev/99-macropad.rules \
  systemd/macropad.service desktop/macropad.desktop
do
  if [[ ! -f "$SCRIPT_DIR/$required" ]]; then
    echo "Не найден файл: $SCRIPT_DIR/$required" >&2
    echo "Запускайте install.sh из папки проекта." >&2
    exit 1
  fi
done

# Каких пакетов не хватает? Проверяем через dpkg-query (Debian/Ubuntu).
if command -v dpkg-query >/dev/null 2>&1; then
  for package in "${PACKAGES[@]}"; do
    if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null \
        | grep -q 'install ok installed'; then
      MISSING_PACKAGES+=("$package")
    fi
  done
else
  say "dpkg-query не найден: проверка пакетов пропущена (не Debian-система?)."
fi

# ---------------------------------------------------------------------------
# План и подтверждение
# ---------------------------------------------------------------------------

say "План установки макропада"
say "========================"
say "Пользователь : $USER_NAME"
say "Программа    : $PREFIX"
say "Конфиг       : $CONFIG_FILE"
say "Логи         : $STATE_DIR"
say "Сервис       : $UNIT_FILE"
say "Меню         : $DESKTOP_FILE"
say ""

if ((${#MISSING_PACKAGES[@]} > 0)); then
  say "Не хватает пакетов: ${MISSING_PACKAGES[*]}"
  say "Команды установки (sudo нужен, чтобы поставить пакеты в /usr):"
  say "  sudo apt-get update"
  say "  sudo apt-get install -y --no-install-recommends ${MISSING_PACKAGES[*]}"
else
  say "Все системные пакеты уже установлены."
fi

if [[ -f "$CONFIG_FILE" ]]; then
  say "Конфиг уже существует и будет оставлен без изменений."
else
  say "Будет создан стандартный конфиг (все кнопки — «Ничего не делать»)."
fi

if ((SKIP_UDEV)); then
  say "udev-правило: пропускаю (--skip-udev)."
else
  say "udev-правило: $UDEV_FILE (sudo, файл в /etc)."
  say "Группа dialout: добавлю $USER_NAME, если его там нет (sudo)."
fi

if ((SKIP_SERVICE)); then
  say "systemd-сервис: пропускаю (--skip-service)."
else
  say "systemd-сервис: включу и запущу macropad.service."
fi

say ""
if ((DRY_RUN)); then
  say "Режим --dry-run: подтверждение не требуется, изменения не вносятся."
elif ((ASSUME_YES)); then
  say "Флаг --yes: подтверждение не требуется."
else
  read -r -p "Продолжить? [y/N] " answer
  case "$answer" in
    y|Y|д|Д) ;;
    *) say "Отменено. Ничего не изменено."; exit 0 ;;
  esac
fi

# ---------------------------------------------------------------------------
# 1. Пакеты
# ---------------------------------------------------------------------------

say ""
say "1) Системные пакеты"

if ((${#MISSING_PACKAGES[@]} == 0)); then
  say "   Всё уже установлено."
elif ((SKIP_PACKAGES)); then
  say "   Пропускаю установку пакетов (--skip-packages)."
  say "   Учтите: без python3-serial демон не сможет открыть плату."
else
  say "   sudo нужен, потому что apt ставит пакеты в системные каталоги."
  say "   Команды:"
  say "     sudo apt-get update"
  say "     sudo apt-get install -y --no-install-recommends ${MISSING_PACKAGES[*]}"
  if ((DRY_RUN)); then
    say "   [dry-run] пакеты не устанавливаю."
  else
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends "${MISSING_PACKAGES[@]}"
  fi
fi

# ---------------------------------------------------------------------------
# 2. Файлы программы
# ---------------------------------------------------------------------------

say ""
say "2) Файлы программы в $PREFIX"

run install -d -m 755 "$PREFIX" "$BIN_DIR" "$CONFIG_DIR" "$STATE_DIR" \
  "$UNIT_DIR" "$DESKTOP_DIR"

run install -m 755 "$SCRIPT_DIR/macropad_daemon.py" "$PREFIX/macropad_daemon.py"
run install -m 755 "$SCRIPT_DIR/macropad_gui.py" "$PREFIX/macropad_gui.py"
run install -m 644 "$SCRIPT_DIR/macropad_common.py" "$PREFIX/macropad_common.py"
run install -m 644 "$SCRIPT_DIR/README.md" "$PREFIX/README.md"
run install -m 644 "$SCRIPT_DIR/examples/config.json" "$PREFIX/config.example.json"

# Обёртки для ручного запуска из терминала.
make_wrapper() {
  local destination="$1" script_name="$2"
  if ((DRY_RUN)); then
    say "  [dry-run] создать $destination"
    return
  fi
  cat > "$destination" <<EOF
#!/bin/sh
# Создано install.sh макропада.
exec "$PYTHON" "$PREFIX/$script_name" "\$@"
EOF
  chmod 755 "$destination"
}

say "   Создаю команды ~/.local/bin/macropad-gui и macropad-daemon."
make_wrapper "$BIN_DIR/macropad-gui" "macropad_gui.py"
make_wrapper "$BIN_DIR/macropad-daemon" "macropad_daemon.py"

# ---------------------------------------------------------------------------
# 3. Конфиг
# ---------------------------------------------------------------------------

say ""
say "3) Конфиг"

if [[ -f "$CONFIG_FILE" ]]; then
  say "   Существующий конфиг не трогаю: $CONFIG_FILE"
  say "   (GUI при сохранении сам делает резервную копию .bak-ГГГГММДД-ЧЧММСС.)"
else
  say "   Создаю стандартный конфиг: $CONFIG_FILE"
  run install -m 644 "$SCRIPT_DIR/examples/config.json" "$CONFIG_FILE"
fi

# ---------------------------------------------------------------------------
# 4. udev и группа dialout
# ---------------------------------------------------------------------------

say ""
say "4) Доступ к USB-плате"

if ((SKIP_UDEV)); then
  say "   Пропущено (--skip-udev). Плата может требовать sudo или группу dialout."
else
  say "   sudo нужен: правило кладётся в /etc/udev/rules.d."
  say "   Команда: sudo install -m 644 $SCRIPT_DIR/udev/99-macropad.rules $UDEV_FILE"
  sudo_run install -m 644 "$SCRIPT_DIR/udev/99-macropad.rules" "$UDEV_FILE"

  if command -v udevadm >/dev/null 2>&1; then
    sudo_run udevadm control --reload-rules
    sudo_run udevadm trigger --subsystem-match=tty
  else
    say "   udevadm не найден: перезагрузите компьютер или переподключите плату."
  fi

  if getent group dialout >/dev/null 2>&1 \
     && ! id -nG "$USER_NAME" | tr ' ' '\n' | grep -qx dialout; then
    say "   Добавляю $USER_NAME в группу dialout (sudo: изменение групп)."
    say "   Это запасной способ доступа, если ACL от uaccess не сработает."
    sudo_run usermod -aG dialout "$USER_NAME"
    NEED_RELOGIN=1
  fi
fi

# ---------------------------------------------------------------------------
# 5. systemd user-сервис
# ---------------------------------------------------------------------------

say ""
say "5) Автозапуск демона"

if ((SKIP_SERVICE)); then
  say "   Пропущено (--skip-service)."
  say "   Ручной запуск: $BIN_DIR/macropad-daemon"
else
  say "   Создаю $UNIT_FILE"
  render_template "$SCRIPT_DIR/systemd/macropad.service" "$UNIT_FILE"

  if command -v systemctl >/dev/null 2>&1; then
    if ((DRY_RUN)); then
      say "  [dry-run] systemctl --user daemon-reload"
      say "  [dry-run] systemctl --user enable --now macropad.service"
      SERVICE_OK=1
    else
      if systemctl --user daemon-reload \
         && systemctl --user enable --now macropad.service; then
        SERVICE_OK=1
      else
        say "   Не удалось включить сервис (нет пользовательской сессии systemd?)."
        say "   Запустите вручную:"
        say "     systemctl --user daemon-reload"
        say "     systemctl --user enable --now macropad.service"
      fi
    fi
  else
    say "   systemctl не найден: автозапуск не настроен."
  fi
fi

# ---------------------------------------------------------------------------
# 6. Пункт меню
# ---------------------------------------------------------------------------

say ""
say "6) Пункт меню"

say "   Создаю $DESKTOP_FILE"
render_template "$SCRIPT_DIR/desktop/macropad.desktop" "$DESKTOP_FILE"

if ((!DRY_RUN)) && command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------------------
# Итог
# ---------------------------------------------------------------------------

say ""
say ""
# --- автозапуск демона при входе в сеанс ---
say "7) Автозапуск демона при входе в систему"

# XDG-автозапуск читается из ~/.config/autostart, а не из
# ~/.local/share/applications/autostart.
DESKTOP_DIR_AUTOSTART="${XDG_CONFIG_HOME:-$HOME_DIR/.config}/autostart"
run install -d -m 755 "$DESKTOP_DIR_AUTOSTART"

AUTOSTART_FILE="$DESKTOP_DIR_AUTOSTART/macropad-daemon.desktop"
if ((DRY_RUN)); then
  say "  [dry-run] создать $AUTOSTART_FILE"
else
  cat > "$AUTOSTART_FILE" <<'EOF'
[Desktop Entry]
Type=Application
Name=Макропад: демон
Exec=systemctl --user start macropad.service
X-GNOME-Autostart=true
X-GNOME-Autostart-Phase=Prelogin
EOF
  chmod 644 "$AUTOSTART_FILE"
  say "  Создан файл автозапуска: $AUTOSTART_FILE"
fi

say "Демон будет запускаться автоматически после перезагрузки ПК при входе в графический сеанс."

say "Готово."
say ""

if ((DRY_RUN)); then
  say "Это был --dry-run: реальных изменений нет."
  exit 0
fi

say "Проверка:"
say "  systemctl --user status macropad.service"
say "  journalctl --user -u macropad -f"
say "  tail -f $STATE_DIR/daemon.log"
say "  $BIN_DIR/macropad-gui"
say ""

if ((SERVICE_OK)); then
  say "Сервис включён и запущен. Плату можно подключать."
else
  say "Сервис не запущен — выполните команды из пункта 5 вручную."
fi

say "Если плата не видна: переподключите её после установки udev."
if ((NEED_RELOGIN)); then
  say "Вы добавлены в группу dialout — изменения групп вступят в силу"
  say "после полного выхода из сеанса и повторного входа."
fi
say "Если ~/.local/bin не в PATH, GUI запускается так:"
say "  $PYTHON $PREFIX/macropad_gui.py"
