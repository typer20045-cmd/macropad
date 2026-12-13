# Макропад на RP2040

Самодельный макропад из 6 кнопок с RGB-индикатором состояния микрофона.
Плата работает как USB Serial-устройство, а вся логика действий живёт в
демоне на Debian. GUI на Tkinter позволяет назначить действия без ручного
редактирования JSON.

```
Кнопки ──► Pico (RP2040) ──USB Serial──► Демон на ПК ──► pactl / playerctl / xdg-open / команды
                                              │
RGB ◄──────────── b / g / r / o ──────────────┘
```

- **Синий** — микрофон только что перестали использовать: горит 3 секунды
  и затем гаснет. Синий также загорается на 3 секунды при подключении платы.
- **Зелёный** — микрофон используется и включён.
- **Красный** — микрофон используется, но замьючен.
- **Не горит** — микрофон не используется (после синего).

«Используется» определяется по `pactl list source-outputs`: есть хотя бы один
поток, кроме приложений из списка `ignore`. Это работает и с PipeWire
(через `pipewire-pulse`), и с PulseAudio, потому что используется только `pactl`.

---

## 1. Схема подключения

### Кнопки

| Кнопка | Пин Pico | Второй контакт |
|--------|----------|----------------|
| 1 | GP2 | GND |
| 2 | GP3 | GND |
| 3 | GP4 | GND |
| 4 | GP5 | GND |
| 5 | GP6 | GND |
| 6 | GP7 | GND |

В прошивке включён `INPUT_PULLUP`, внешние резисторы не нужны.
Нажатие замыкает пин на GND, поэтому нажатие читается как `LOW`.

### RGB-светодиод

| Цвет | Пин Pico |
|------|----------|
| Красный | GP14 |
| Зелёный | GP15 |
| Синий | GP13 |

Резисторы уже стоят. По умолчанию прошивка рассчитана на **общий катод**
(высокий уровень зажигает). Если у светодиода общий анод, измените в
`firmware/macropad/macropad.ino`:

```cpp
#define COMMON_ANODE true
```

Питание платы — через USB. Все GND кнопок и светодиода соединяются с GND Pico.

---

## 2. Прошивка

### Что нужно

1. Arduino IDE 2.x.
2. Ядро **earlephilhower/arduino-pico**:
   - `Файл → Настройки → Дополнительные ссылки для менеджера плат`:
     ```
     https://github.com/earlephilhower/arduino-pico/releases/download/global/package_rp2040_index.json
     ```
   - `Инструменты → Плата → Менеджер плат` → установить
     **Raspberry Pi Pico/RP2040**.
3. Открыть `firmware/macropad/macropad.ino` (папка `macropad` должна
   называться так же, как файл `.ino`, — это требование Arduino IDE).
4. Выбрать плату **Raspberry Pi Pico** (подойдёт и клон RP2040).
5. `Инструменты → USB Stack` → **Pico SDK** (значение по умолчанию).
6. Нажать «Загрузить».

Если клон не определяется автоматически: зажмите **BOOTSEL**, подключите
USB, отпустите — появится диск `RPI-RP2`, после этого загружайте прошивку.
Некоторые клоны требуют удерживать BOOTSEL при каждом подключении только
для первой прошивки.

### Если Arduino IDE не прошивает

Самая частая причина — выбран **не тот последовательный порт**. В системе
могут быть другие USB-CDC устройства (RGB-контроллер, Arduino, модем),
которые тоже создают `/dev/ttyACM*`.

Номера портов (`ttyACM0`, `ttyACM1`, …) **не закреплены** за устройствами:
после перезагрузки или переподключения Pico и RGB-контроллер могут
поменяться местами. Поэтому ориентируйтесь не на номер, а на VID/название
устройства: у Pico всегда VID `2e8a`, у контроллера JIGUANG — `1a86`.

Если в `Инструменты → Порт` выбрать порт RGB-контроллера, IDE будет
пытаться шить его, и загрузка упадёт.

Проверьте, где именно Pico:

```bash
lsusb | grep -i 2e8a
# 2e8a:0003 — плата в режиме загрузчика (BOOTSEL)
# 2e8a:000a — прошитая плата без USB-клавиатуры (USE_HID 0)
# 2e8a:000b — прошитая плата с USB-клавиатурой (USE_HID 1)

for p in /dev/ttyACM*; do
  echo "== $p"
  udevadm info -q property -n "$p" | grep -E 'ID_VENDOR_ID|ID_MODEL='
done
```

У Pico будет `ID_VENDOR_ID=2e8a`. В Arduino IDE выбирайте порт с названием
Pico/Raspberry Pi, а не JIGUANG/другое устройство. Номера `ttyACM*` после
переподключения могут меняться, поэтому ориентируйтесь на VID `2e8a`.

### Ошибка «No drive to deploy» (Arduino IDE из Flatpak)

Если IDE установлена как Flatpak (`flatpak list | grep -i arduino`),
в её песочнице нет `udisksctl`, и она не может смонтировать диск `RPI-RP2`:

```
Exception executing udisksctl. Exception: [Errno 2] No such file or directory: 'udisksctl'
No drive to deploy.
```

Компиляция при этом проходит нормально — ломается только поиск диска.
Варианты:

- смонтировать `RPI-RP2` вручную (файловым менеджером или
  `udisksctl mount -b /dev/sdX1`) **до** нажатия «Загрузить»;
- прошить через `./flash.sh` (см. ниже) — он работает на хосте, вне Flatpak;
- либо поставить Arduino IDE не из Flatpak.

### Надёжная прошивка через UF2

Этот способ не зависит от выбора порта в IDE и работает даже если плата
видна только как диск.

> Если демон уже установлен, перед прошивкой остановите его:
> ```bash
> systemctl --user stop macropad.service
> ```
> Иначе он держит `/dev/ttyACM*` открытым. После прошивки запустите снова:
> ```bash
> systemctl --user start macropad.service
> ```

#### Быстрый способ: `./flash.sh`

Скрипт работает на хосте (не внутри Flatpak), сам находит `RPI-RP2`,
монтирует его через `udisksctl` и копирует свежий UF2 из кеша Arduino IDE.
`sudo` не нужен.

```bash
./flash.sh                        # свежий UF2 из кеша Arduino IDE
./flash.sh /путь/к/macropad.ino.uf2
./flash.sh --help
```

Порядок: скомпилировать скетч (`Скетч → Экспорт бинарных файлов`) и запустить
`./flash.sh`. Если плата уже работает, скрипт сам переведёт её в загрузчик
(«касание» 1200 бод) — кнопка **BOOTSEL** не нужна. Если плата вообще не
определяется, зажмите **BOOTSEL**, подключите USB, отпустите и повторите.
Если `udisksctl` в системе нет, скрипт попросит смонтировать диск вручную.

#### Вручную

1. Зажмите **BOOTSEL**, подключите USB, отпустите. Появится диск `RPI-RP2`.
2. Найдите и при необходимости смонтируйте его:

   ```bash
   lsblk -o NAME,SIZE,LABEL,MOUNTPOINT | grep RPI-RP2
   udisksctl mount -b /dev/sdX1   # подставьте свой раздел из вывода выше
   ```

3. Соберите UF2. В Arduino IDE: `Скетч → Экспорт бинарных файлов`
   (`Sketch → Export Compiled Binary`). Либо через arduino-cli:

   ```bash
   arduino-cli compile --fqbn rp2040:rp2040:rpipico \
       --output-dir /tmp/macropad-uf2 firmware/macropad
   ```

4. Скопируйте UF2 на диск платы:

   ```bash
   cp /tmp/macropad-uf2/macropad.ino.uf2 /media/$USER/RPI-RP2/
   sync
   ```

5. Плата сама перезагрузится, диск `RPI-RP2` исчезнет. Проверка:

   ```bash
   lsusb | grep -i 2e8a   # 2e8a:000a или 2e8a:000b (с USB-клавиатурой)
   ```

Если после `cp` диск остался и ошибок нет — подождите пару секунд:
запись UF2 запускает перезагрузку не мгновенно.


### Настройки в прошивке

```cpp
#define USE_HID 1        // 1 — плата умеет нажимать сочетания клавиш
#define COMMON_ANODE false
```

`USE_HID` специально задан числом `0/1`, а не `false/true`: препроцессор C
не понимает `true/false` в `#if`, и HID-код молча не собрался бы.

При `USE_HID 1` плата определяется ещё и как USB-клавиатура
(`2e8a:000b`) и нажимает сочетания клавиш, которые присылает демон.
HID-библиотека `Keyboard` уже входит в ядро arduino-pico, отдельно ставить
ничего не нужно. При `USE_HID 0` сочетания клавиш не работают, а плата
определяется как `2e8a:000a`.

### Проверка прошивки без ПК-демона

1. Подключите плату.
2. Откройте монитор порта Arduino IDE на скорости **115200**.
3. Нажимайте кнопки — должны приходить строки:
   ```
   B1
   B2
   ...
   B6
   ```
   При отпускании строк нет.
4. Введите в монитор `b`, `g`, `r` или `o` (без перевода строки или с ним —
   перевод игнорируется) — цвет переключится, `o` выключит светодиод.
5. При включении платы горит синий. Если запущен демон, через 3 секунды
   он его погасит (микрофон не используется).

Протокол:

| Направление | Данные |
|-------------|--------|
| Плата → ПК | `B1\n` … `B6\n` при нажатии |
| ПК → плата | одиночные символы `b`, `g`, `r`, `o` (выключить) |
| ПК → плата | `K<модиф><клавиша>\n` — сочетание клавиш, по две hex-цифры |

Например, `K0106\n` — это Ctrl+C (модификатор `01` = левый Ctrl,
клавиша `06` = HID-код буквы C). Антидребезг — 20 мс на кнопку, в основном
цикле нет `delay()`. HID-клавиши отпускаются по таймеру в `loop()`.

---

## 3. Установка на Debian

### Быстрый способ

```bash
cd /путь/к/проекту
chmod +x install.sh uninstall.sh
./install.sh
```

Скрипт покажет план и спросит подтверждение. Он:

1. Проверяет пакеты `python3-serial`, `python3-tk`, `playerctl`,
   `pulseaudio-utils` и ставит только недостающие:
   ```bash
   sudo apt-get update
   sudo apt-get install -y --no-install-recommends \
       python3-serial python3-tk playerctl pulseaudio-utils
   ```
   `sudo` нужен, потому что apt ставит пакеты в `/usr`.
2. Копирует программу в `~/.local/share/macropad/`.
3. Создаёт `~/.config/macropad/config.json`, **только если его ещё нет**.
   Существующий конфиг не перезаписывается.
4. Ставит udev-правило (нужен `sudo`, файл в `/etc/udev/rules.d/`):
   ```bash
   sudo install -m 644 udev/99-macropad.rules /etc/udev/rules.d/99-macropad.rules
   sudo udevadm control --reload-rules
   sudo udevadm trigger --subsystem-match=tty
   ```
   Правило использует `TAG+="uaccess"` (доступ активному пользователю) и
   запасной вариант через группу `dialout`. Если пользователя нет в
   `dialout`, скрипт добавит его (нужен повторный вход в сеанс).
5. Создаёт и включает пользовательский сервис:
   ```bash
   systemctl --user daemon-reload
   systemctl --user enable --now macropad.service
   ```
6. Создаёт пункт меню `~/.local/share/applications/macropad.desktop`.
7. Создаёт команды `~/.local/bin/macropad-gui` и `~/.local/bin/macropad-daemon`.

Полезные флаги:

```bash
./install.sh --dry-run        # только показать команды, ничего не менять
./install.sh --yes            # без подтверждения
./install.sh --skip-packages  # не ставить пакеты
./install.sh --skip-udev      # не трогать /etc и группу dialout
./install.sh --skip-service   # не включать сервис
```

Повторный запуск безопасен: пакеты не ставятся заново, конфиг сохраняется,
сервис просто перезапускается.

### Если ставите вручную

```bash
sudo apt-get install -y python3-serial python3-tk playerctl pulseaudio-utils
mkdir -p ~/.local/share/macropad ~/.local/bin \
         ~/.config/macropad ~/.local/state/macropad
install -m 755 macropad_daemon.py macropad_gui.py ~/.local/share/macropad/
install -m 644 macropad_common.py ~/.local/share/macropad/
install -m 644 examples/config.json ~/.config/macropad/config.json
```

Проверка доступа к порту:

```bash
lsusb | grep -i 2e8a
ls -l /dev/ttyACM*
python3 -c "import serial.tools.list_ports as p; print(list(p.comports()))"
```

Если порт доступен только root — установите udev-правило или добавьте себя
в группу:

```bash
sudo usermod -aG dialout "$USER"
# затем полностью выйдите из сеанса и войдите снова
```

### Автозапуск без входа в графический сеанс

Пользовательский сервис обычно стартует при входе. Если демон должен
работать и без активной сессии:

```bash
sudo loginctl enable-linger "$USER"
```

---

## 4. Управление сервисом и логи

```bash
systemctl --user status macropad.service
journalctl --user -u macropad.service -f
tail -f ~/.local/state/macropad/daemon.log
systemctl --user restart macropad.service
systemctl --user stop macropad.service
```

Демон пишет одновременно в stdout (journald) и в
`~/.local/state/macropad/daemon.log` (ротация: 1 МБ × 3 файла).

Ручной запуск с подробным логом:

```bash
python3 ~/.local/share/macropad/macropad_daemon.py --verbose
```

---

## 5. Конфигурация

Файл: `~/.config/macropad/config.json`.

Его можно менять вручную или через GUI. Демон проверяет файл раз в секунду
и перечитывает без перезапуска. Запись атомарная, поэтому наполовину
записанный JSON он не увидит.

Пример со всеми типами действий:

```json
{
  "led": true,
  "buttons": {
    "1": {
      "name": "Микрофон",
      "action": "mic_toggle",
      "param": "",
      "button": 1
    },
    "2": {
      "name": "Звук",
      "action": "volume_mute",
      "param": "",
      "button": 2
    },
    "3": {
      "name": "Музыка",
      "action": "media_play_pause",
      "param": "",
      "button": 3
    },
    "4": {
      "name": "Браузер",
      "action": "open_url",
      "param": "https://example.com",
      "button": 4
    },
    "5": {
      "name": "Терминал",
      "action": "open_app",
      "param": "gnome-terminal",
      "button": 5
    },
    "6": {
      "name": "Заметка",
      "action": "key",
      "param": "ctrl+shift+m",
      "button": 6
    }
  },
  "ignore": [
    "easyeffects",
    "pavucontrol",
    "pulseaudio volume control",
    "peak detect"
  ]
}
```

- `"led": false` полностью выключает RGB-светодиод, даже если микрофон
  используется. Значение по умолчанию — `true`.
- `"button"` — номер **физической** кнопки (`1`–`6`), которая вызывает эту
  строку. По умолчанию совпадает с номером строки. Номера не должны
  повторяться; так можно поменять кнопки местами, если они распаяны
  не по порядку.

### Типы действий

| `action` | Что делает | `param` |
|----------|------------|---------|
| `none` | Ничего | не нужен |
| `command` | Выполняет команду через `/bin/sh -c` | команда |
| `mic_toggle` | `pactl set-source-mute @DEFAULT_SOURCE@ toggle` | не нужен |
| `open_url` | Открывает ссылку в Brave (или `xdg-open`) | ссылка |
| `open_app` | Запускает программу (можно с аргументами) | путь или имя |
| `volume_up` | `pactl set-sink-volume @DEFAULT_SINK@ +5%` | не нужен |
| `volume_down` | `pactl set-sink-volume @DEFAULT_SINK@ -5%` | не нужен |
| `volume_mute` | `pactl set-sink-mute @DEFAULT_SINK@ toggle` | не нужен |
| `media_play_pause` | `playerctl play-pause` | не нужен |
| `media_next` | `playerctl next` | не нужен |
| `media_prev` | `playerctl previous` | не нужен |
| `key` | Нажимает сочетание клавиш через USB-HID платы | сочетание |

`command`, `open_url` и `open_app` запускаются отдельно от демона
(`start_new_session=True`), поэтому долгая программа не мешает читать
кнопки и обновлять индикатор. Вывод таких команд не попадает в лог демона.

Для `key` сочетание записывается через `+`, без пробелов: `ctrl+c`,
`ctrl+shift+m`, `alt+f4`, `ctrl+alt+t`, `win+shift+t`, `super+space`, `f13`.
`win`, `meta` и `super` — одно и то же (левая клавиша Win/Super).
Поддерживаются латинские буквы `a`–`z`, цифры `0`–`9`, `f1`–`f24`,
`enter`, `esc`, `tab`, `space`, `backspace`, `delete`, `insert`, `home`,
`end`, `pageup`, `pagedown`, стрелки (`left`, `right`, `up`, `down`),
`printscreen`, `pause`, `menu` и знаки (`minus`, `equal`, `comma`,
`period`, `slash`, `backslash`, `semicolon`, `quote`, `grave`,
`bracketleft`, `bracketright`). Модификаторы: `ctrl`, `shift`, `alt`,
`super` (`win`/`meta`), а также правые варианты `rctrl`, `rshift`,
`ralt`, `rsuper`.

Сочетания работают только с прошивкой `USE_HID 1`. В отличие от обычных
действий, их выполняет **плата**, поэтому кнопка «Проверить» в GUI только
показывает подсказку — проверяйте реальным нажатием кнопки.

Буквы в сочетании задаются по **физической** клавише (USB HID), поэтому при
русской раскладке `ctrl+c` нажмёт клавишу, которая в данный момент печатает
«с». Для команд вида «копировать/вставить» это обычно не важно (приложения
смотрят на позицию клавиши), но для буквенных горячих клавиш учитывайте
текущую раскладку.

Валидация: пустые обязательные параметры и неизвестные действия считаются
ошибкой. Для `open_url` требуется схема вида `https://`, `http://`, `file://`.
Если JSON сломан, GUI покажет строку и колонку ошибки, а демон продолжит
работать со старым конфигом и запишет ошибку в лог.

Перед перезаписью существующего конфига GUI создаёт копию
`config.json.bak-ГГГГММДД-ЧЧММСС` в той же папке.

### Список `ignore`

`ignore` — подстроки без учёта регистра. Они ищутся в `application.name`,
`application.process.binary` и `media.name` каждого потока
`pactl list source-outputs`. По умолчанию игнорируются EasyEffects,
pavucontrol, PulseAudio Volume Control, Peak Detect, **HushMic** и
**plasmashell** — то есть программы, которые сами открывают микрофон для
индикации/обработки. HushMic создаёт потоки `HushMic internal`, а KDE
Plasma — индикатор `PlasmaPA-VolumeMeter`; без этих исключений светодиод
горел бы зелёным постоянно.

Добавить приложения в список можно вручную или кнопкой
**«Выбрать из приложений...»** в GUI: откроется список установленных
программ (сначала те, что прямо сейчас используют микрофон), с поиском и
выбором нескольких строк.

Если индикатор ведёт себя странно, посмотрите реальные имена:

```bash
pactl list source-outputs | grep -E 'application\.(name|process\.binary)|media\.name'
```

или нажмите в GUI **«Показать, какие приложения сейчас используют микрофон»**.

---

## 6. Графическое приложение

Запуск:

```bash
~/.local/bin/macropad-gui
# или из меню приложений: «Макропад»
```

Что есть в окне:

- 6 строк: номер физической кнопки, название, тип действия, параметр,
  кнопка **«Проверить»**. Поле параметра показывается только для действий,
  которым он нужен. Номер физической кнопки можно менять (1–6), чтобы
  поменять кнопки местами; одинаковые номера сохранить нельзя.
- Для действия **«Нажать сочетание клавиш»** параметр выбирается из списка
  готовых сочетаний (`ctrl+c`, `ctrl+v`, `alt+f4`, `win+shift+t`,
  `win+shift+o`, `super+space` и т. д.).
  При этом поле остаётся редактируемым: можно вписать своё сочетание.
- Для действия **«Запустить программу»** параметр тоже выбирается из списка
  установленных приложений (или кнопкой **«Выбрать...»** открывается окно
  с поиском). Команду по-прежнему можно вписать вручную.
- Флажок **«Светодиод включён»** полностью выключает RGB-подсветку
  (например, если она мешает ночью). Он применяется **сразу**, без кнопки
  «Сохранить»: демон гасит или зажигает светодиод в течение секунды.
- Блок **«Проверка переназначения»**: нажмите **«Начать проверку»**, затем
  нажмите физическую кнопку на макропаде. GUI подсветит её строку и покажет,
  какое действие назначено **сейчас** (с учётом уже сохранённого конфига).
  Так видно, что переназначение реально применилось. Для работы нужен
  запущенный демон: `systemctl --user start macropad`.
- Блок **«Индикатор микрофона»**: список `ignore`, добавление/удаление,
  кнопка **«Выбрать из приложений...»** со списком установленных программ
  (сначала те, что сейчас используют микрофон) и кнопка показа текущих
  потребителей микрофона.
- Статус **«Плата подключена: /dev/ttyACM0»** или **«Плата не найдена»**
  обновляется автоматически.
- **«Сохранить»** проверяет данные, делает бэкап старого файла и атомарно
  записывает новый. Демон подхватывает изменения сам.

GUI не открывает Serial-порт, поэтому не мешает демону. «Проверить»
выполняет выбранное действие сразу, без сохранения (кроме `key` — сочетание
отправляет плата). «Проверка переназначения» наоборот показывает, что демон
делает по **сохранённому** конфигу при реальном нажатии; если кнопки
поменяны местами, в сообщении будет и физический номер, и номер строки.

---

## 7. Диагностика

### Плата не находится

```bash
lsusb | grep -i 2e8a          # VID должен быть 2e8a
python3 -c "import serial.tools.list_ports as p; print(list(p.comports()))"
systemctl --user status macropad.service
journalctl --user -u macropad.service -n 50 --no-pager
```

- `No module named serial` → не установлен `python3-serial`.
- `Permission denied: /dev/ttyACM0` → udev-правило не применилось.
  Переподключите плату; проверьте `groups` (нужен `dialout`) или
  `getfacl /dev/ttyACM0`.
- Порт есть, но плата не в режиме прошивки → проверьте монитор порта
  Arduino IDE, скорость 115200.

Для отладки можно указать порт вручную:

```bash
MACROPAD_PORT=/dev/ttyACM0 python3 ~/.local/share/macropad/macropad_daemon.py -v
```

Автопоиск по VID при этом остаётся основным способом.

### Индикатор не меняет цвет

```bash
pactl get-source-mute @DEFAULT_SOURCE@
pactl list source-outputs
python3 ~/.local/share/macropad/macropad_common.py
```

Последняя команда печатает конфиг, найденный порт, состояние микрофона,
потоки и ошибки. Если `pactl` не отвечает, демон не меняет цвет и пишет
предупреждение не чаще раза в минуту.

Проверить переходы можно по логу:

```bash
tail -f ~/.local/state/macropad/daemon.log
```

В нём видно `g`/`r` при использовании микрофона, затем `b` (синий на 3 секунды)
и `o` (погас).

### Не работают медиа-клавиши

```bash
playerctl status
playerctl play-pause
```

Нужен запущенный MPRIS-плеер (Firefox, Chromium, Spotify, mpv и т.п.).

### Не открываются ссылки/программы из автозапуска

Демон запускается в пользовательской сессии, но без терминала. Проверьте,
что `xdg-open` и программа доступны по `PATH`, а `DISPLAY`/`WAYLAND_DISPLAY`
есть у сервиса. Для команд, которым нужен терминал, используйте явный
запуск эмулятора терминала, например:

```json
{"action": "open_app", "param": "x-terminal-emulator"}
```

### HID не работает

- В прошивке должно быть `#define USE_HID 1`, плата должна определяться
  как `2e8a:000b` и как клавиатура (`Raspberry Pi Pico Keyboard`).
- USB Stack должен быть **Pico SDK**, не Adafruit TinyUSB.
- Сочетание должно быть корректным: `ctrl+shift+m`, а не `Ctrl + Shift + M`.
  Проверить можно в GUI при сохранении — при ошибке он покажет клавишу.
- Демон должен быть запущен: сочетания отправляет он, а не сама кнопка.
- После смены прошивки переподключите плату (или подождите переподключения
  демона).

---

## 8. Как добавить свои действия

1. Откройте GUI, выберите для кнопки **«Команда оболочки»**.
2. Впишите команду, например:
   ```bash
   notify-send "Макропад" "Привет"
   ```
3. Нажмите **«Проверить»**, затем **«Сохранить»**.

Или отредактируйте JSON вручную. Полезные примеры:

| Задача | `action` | `param` |
|--------|----------|---------|
| Скриншот | `command` | `gnome-screenshot -a` |
| Блокнот | `open_app` | `gedit` |
| Следующий трек | `media_next` | — |
| Открыть почту | `open_url` | `https://mail.example.com` |
| Свой скрипт | `command` | `~/bin/my-script.sh` |

Скрипт должен быть исполняемым (`chmod +x`). `~` в `command` раскрывает
`/bin/sh`, в `open_app` путь лучше указывать абсолютным.

---

## 9. Файлы проекта

```
firmware/macropad/macropad.ino  прошивка Arduino
flash.sh                    прошивка через UF2 на хосте (обход Flatpak)
macropad_common.py          общая логика (конфиг, действия, pactl)
macropad_daemon.py          демон
macropad_gui.py             GUI на Tkinter
examples/config.json        стандартный конфиг
udev/99-macropad.rules      доступ к /dev/ttyACM* без sudo
systemd/macropad.service    шаблон пользовательского сервиса
desktop/macropad.desktop    шаблон пункта меню
install.sh                  установка
uninstall.sh                удаление
README.md                   эта инструкция
```

После установки:

```
~/.local/share/macropad/            программа и README
~/.local/bin/macropad-gui           запуск GUI
~/.local/bin/macropad-daemon        запуск демона вручную
~/.config/macropad/config.json      конфиг
~/.local/state/macropad/daemon.log  лог
~/.local/state/macropad/last_button.json  последнее нажатие (для GUI)
~/.config/systemd/user/macropad.service
~/.local/share/applications/macropad.desktop
/etc/udev/rules.d/99-macropad.rules
```

---

## 10. Удаление и откат

```bash
./uninstall.sh            # спросит подтверждение
./uninstall.sh --dry-run  # показать план
./uninstall.sh --keep-udev
```

Скрипт останавливает и удаляет сервис, файлы программы, обёртки и пункт
меню. Конфиг и логи **сохраняются**. Udev-правило удаляется (кроме
`--keep-udev`) с помощью sudo.

Полный ручной откат:

```bash
systemctl --user disable --now macropad.service
rm -f ~/.config/systemd/user/macropad.service
systemctl --user daemon-reload
rm -rf ~/.local/share/macropad
rm -f ~/.local/bin/macropad-gui ~/.local/bin/macropad-daemon
rm -f ~/.local/share/applications/macropad.desktop
sudo rm -f /etc/udev/rules.d/99-macropad.rules
sudo udevadm control --reload-rules
# по желанию:
rm -rf ~/.config/macropad ~/.local/state/macropad
```

Членство в группе `dialout` автоматически не откатывается:

```bash
sudo gpasswd -d "$USER" dialout
```

После этого нужно снова войти в сеанс.
