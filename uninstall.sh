#!/usr/bin/env bash
#
# uninstall.sh — удаление макропада.
#
# По умолчанию удаляются только программа, автозапуск и пункт меню.
# Конфиг ~/.config/macropad и логи ~/.local/state/macropad сохраняются.
#
# Использование:
#   ./uninstall.sh            # спросит подтверждение
#   ./uninstall.sh --yes      # без вопросов
#   ./uninstall.sh --dry-run  # показать, что будет удалено
#   ./uninstall.sh --keep-udev # не удалять /etc/udev/rules.d/99-macropad.rules

set -euo pipefail

USER_NAME="${USER:-$(id -un)}"
HOME_DIR="${HOME:?Переменная HOME не задана}"

PREFIX="${XDG_DATA_HOME:-$HOME_DIR/.local/share}/macropad"
BIN_DIR="$HOME_DIR/.local/bin"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME_DIR/.config}/macropad"
STATE_DIR="${XDG_STATE_HOME:-$HOME_DIR/.local/state}/macropad"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME_DIR/.config}/systemd/user"
UNIT_FILE="$UNIT_DIR/macropad.service"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME_DIR/.local/share}/applications"
DESKTOP_FILE="$DESKTOP_DIR/macropad.desktop"
UDEV_FILE="/etc/udev/rules.d/99-macropad.rules"

ASSUME_YES=0
DRY_RUN=0
KEEP_UDEV=0

say() { printf '%s\n' "$*"; }

usage() {
  cat <<'EOF'
uninstall.sh — удаление макропада.

По умолчанию удаляются только программа, автозапуск и пункт меню.
Конфиг ~/.config/macropad и логи ~/.local/state/macropad сохраняются.

Использование:
  ./uninstall.sh             спросит подтверждение
  ./uninstall.sh --yes       без вопросов
  ./uninstall.sh --dry-run   показать, что будет удалено
  ./uninstall.sh --keep-udev не удалять /etc/udev/rules.d/99-macropad.rules
EOF
}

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

while (($# > 0)); do
  case "$1" in
    -y|--yes) ASSUME_YES=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --keep-udev) KEEP_UDEV=1 ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Неизвестный параметр: $1" >&2
      exit 2
      ;;
  esac
  shift
done

if ((EUID == 0)); then
  echo "Не запускайте uninstall.sh от root." >&2
  exit 1
fi

say "Будет удалено:"
say "  сервис      : macropad.service (stop, disable)"
say "  программа   : $PREFIX"
say "  команды     : $BIN_DIR/macropad-gui, $BIN_DIR/macropad-daemon"
say "  пункт меню  : $DESKTOP_FILE"
if ((KEEP_UDEV)); then
  say "  udev        : оставляю (--keep-udev)"
else
  say "  udev        : $UDEV_FILE (sudo)"
fi
say ""
say "Будет сохранено:"
say "  конфиг      : $CONFIG_DIR"
say "  логи        : $STATE_DIR"
say ""

if ((ASSUME_YES)); then
  say "Флаг --yes: подтверждение не требуется."
else
  read -r -p "Удалить программу? [y/N] " answer
  case "$answer" in
    y|Y|д|Д) ;;
    *) say "Отменено. Ничего не изменено."; exit 0 ;;
  esac
fi

say ""
say "1) Останавливаю сервис"
if command -v systemctl >/dev/null 2>&1; then
  if ((DRY_RUN)); then
    say "  [dry-run] systemctl --user disable --now macropad.service"
    say "  [dry-run] systemctl --user daemon-reload"
  else
    systemctl --user disable --now macropad.service 2>/dev/null || true
    rm -f "$UNIT_FILE"
    systemctl --user daemon-reload 2>/dev/null || true
  fi
else
  say "  systemctl не найден, пропускаю."
fi

say ""
say "2) Удаляю файлы программы"
run rm -rf "$PREFIX"
run rm -f "$BIN_DIR/macropad-gui" "$BIN_DIR/macropad-daemon"
run rm -f "$DESKTOP_FILE"

if ((!DRY_RUN)) && command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi

say ""
say "3) Удаляю udev-правило"
if ((KEEP_UDEV)); then
  say "  Оставлено по флагу --keep-udev."
else
  say "  sudo нужен: файл находится в /etc/udev/rules.d."
  if [[ -e "$UDEV_FILE" ]]; then
    sudo_run rm -f "$UDEV_FILE"
    if command -v udevadm >/dev/null 2>&1; then
      sudo_run udevadm control --reload-rules
      sudo_run udevadm trigger --subsystem-match=tty
    fi
  else
    say "  Файла нет, пропускаю."
  fi
fi

say ""
say "Готово."
say "Сохранены:"
say "  конфиг: $CONFIG_DIR"
say "  логи:   $STATE_DIR"
say "Удалить их вручную (при необходимости):"
say "  rm -rf \"$CONFIG_DIR\" \"$STATE_DIR\""
say "Пользователь остаётся в группе dialout — это не откатывается автоматически."
