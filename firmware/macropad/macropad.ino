/*
 * macropad.ino — прошивка самодельного макропада на RP2040 (клон Raspberry Pi Pico).
 *
 * Что делает плата:
 *   - опрашивает 6 кнопок с антидребезгом ~20 мс;
 *   - при нажатии отправляет в USB Serial строку "B1\n" ... "B6\n";
 *   - принимает по Serial символы 'b', 'g', 'r' и зажигает нужный цвет RGB,
 *     а 'o' — выключает светодиод;
 *   - при старте горит синий;
 *   - по команде ПК нажимает сочетания клавиш через USB-HID
 *     (команда "K<модификаторы><клавиша>\n", по две hex-цифры).
 *
 * Плата НЕ решает, когда микрофон используется — это делает демон на ПК.
 * Плата только показывает цвет, который ей прислали.
 *
 * Плата в Arduino IDE: "Raspberry Pi Pico" (ядро earlephilhower/arduino-pico).
 * USB Stack: "Pico SDK" (по умолчанию). Для USE_HID = 1 дополнительных
 * библиотек не нужно: в ядре arduino-pico уже есть Keyboard.
 * При USE_HID 1 плата определяется как 2e8a:000b (Serial + клавиатура).
 */

// ============================ НАСТРОЙКИ ============================

// Использовать ли HID-клавиатуру вместе с Serial.
// 1 — плата умеет нажимать сочетания клавиш, которые присылает демон;
// 0 — только Serial (сочетания работать не будут).
// Здесь именно 0/1, а не false/true: препроцессор C не понимает true/false
// в #if, и код HID молча не собрался бы.
#define USE_HID 1

// true — RGB с общим анодом, false — с общим катодом.
#define COMMON_ANODE false

// Пины RGB-светодиода.
#define PIN_LED_R 14
#define PIN_LED_G 15
#define PIN_LED_B 13

// Кнопки: один контакт на пин, второй на GND. Нажатие = LOW.
const uint8_t BUTTON_COUNT = 6;
const uint8_t BUTTON_PINS[BUTTON_COUNT] = {2, 3, 4, 5, 6, 7};

// Время антидребезга, мс.
const uint16_t DEBOUNCE_MS = 20;

// Яркость светодиода (0..255). Если свет слишком яркий — уменьшите.
const uint8_t LED_LEVEL = 255;

// ============================ HID (опционально) ============================

#if USE_HID
#include <Keyboard.h>

// Клавиши, которые сейчас удерживаем (модификаторы + обычная клавиша),
// и время их отпускания. Отпускаем в loop(), без delay().
uint8_t hidKeys[8];
uint8_t hidCount = 0;
uint32_t hidReleaseAt = 0;

void releaseHidKeys() {
  for (uint8_t i = 0; i < hidCount; i++) {
    Keyboard.release(hidKeys[i]);
  }
  hidCount = 0;
}
#endif

// Объявления функций, чтобы не зависеть от автопрототипов Arduino.
int hexDigit(char c);
int hexByte(char hi, char lo);
void sendCombo(uint8_t modifiers, uint8_t key);

// ============================ СОСТОЯНИЕ КНОПОК ============================

struct ButtonState {
  bool lastReading;    // последнее прочитанное значение (нажато = true)
  bool stable;         // стабильное состояние после антидребезга
  uint32_t lastChange; // когда последний раз изменилось lastReading
};

ButtonState buttons[BUTTON_COUNT];

// Текущий цвет: 'b', 'g', 'r' или 'o' (выключен). 0 — ещё не установлен.
char currentColor = 0;

// ============================ НАСТРОЙКА ============================

void setup() {
  // Кнопки подтянуты к питанию: нажатие замыкает на GND.
  for (uint8_t i = 0; i < BUTTON_COUNT; i++) {
    pinMode(BUTTON_PINS[i], INPUT_PULLUP);
  }

  // Светодиод.
  pinMode(PIN_LED_R, OUTPUT);
  pinMode(PIN_LED_G, OUTPUT);
  pinMode(PIN_LED_B, OUTPUT);

  Serial.begin(115200);

#if USE_HID
  Keyboard.begin();
#endif

  // Сразу после старта — синий.
  setColor('b');

  // Запоминаем начальное состояние кнопок, чтобы не отправлять событие,
  // если кнопка зажата в момент включения.
  for (uint8_t i = 0; i < BUTTON_COUNT; i++) {
    bool pressed = (digitalRead(BUTTON_PINS[i]) == LOW);
    buttons[i].lastReading = pressed;
    buttons[i].stable = pressed;
    buttons[i].lastChange = millis();
  }
}

// ============================ ОСНОВНОЙ ЦИКЛ ============================

void loop() {
  uint32_t now = millis();

  pollButtons(now);
  pollSerial();

#if USE_HID
  // Отпускаем HID-клавиши по таймеру, без delay().
  if (hidCount > 0 && (int32_t)(now - hidReleaseAt) >= 0) {
    releaseHidKeys();
  }
#endif
}

// ============================ КНОПКИ ============================

void pollButtons(uint32_t now) {
  for (uint8_t i = 0; i < BUTTON_COUNT; i++) {
    bool pressed = (digitalRead(BUTTON_PINS[i]) == LOW);

    // Дребезг: фиксируем момент изменения «сырого» чтения.
    if (pressed != buttons[i].lastReading) {
      buttons[i].lastReading = pressed;
      buttons[i].lastChange = now;
    }

    // Состояние считается стабильным, только если оно продержалось DEBOUNCE_MS.
    if (pressed != buttons[i].stable && (now - buttons[i].lastChange) >= DEBOUNCE_MS) {
      buttons[i].stable = pressed;

      if (pressed) {
        // Отправляем событие только при нажатии, при отпускании — ничего.
        sendButton(i + 1);
      }
    }
  }
}

void sendButton(uint8_t number) {
  // Ровно "B1\n" ... "B6\n", как ждёт демон.
  Serial.print('B');
  Serial.print(number);
  Serial.write('\n');
}

// ============================ SERIAL ============================

// Буфер команды сочетания клавиш: "K" + 4 hex-цифры + "\n".
char comboBuf[4];
uint8_t comboLen = 0;
bool comboActive = false;

void pollSerial() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();

    if (c == 'K') {
      comboActive = true;
      comboLen = 0;
      continue;
    }

    if (comboActive) {
      if (c == '\n' || c == '\r') {
        if (comboLen == 4) {
          int mods = hexByte(comboBuf[0], comboBuf[1]);
          int key = hexByte(comboBuf[2], comboBuf[3]);
          if (mods >= 0 && key > 0) {
            sendCombo((uint8_t)mods, (uint8_t)key);
          }
        }
        comboActive = false;
      } else if (comboLen < sizeof(comboBuf)) {
        comboBuf[comboLen++] = c;
      } else {
        // Слишком длинная команда — сбрасываем, чтобы не застрять.
        comboActive = false;
      }
      continue;
    }

    if (c == 'b' || c == 'g' || c == 'r' || c == 'o') {
      setColor(c);
    }
    // Переводы строк и прочие символы просто игнорируем.
  }
}

int hexDigit(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

int hexByte(char hi, char lo) {
  int h = hexDigit(hi);
  int l = hexDigit(lo);
  if (h < 0 || l < 0) return -1;
  return h * 16 + l;
}

void sendCombo(uint8_t modifiers, uint8_t key) {
#if USE_HID
  releaseHidKeys();

  uint8_t count = 0;
  // Биты модификаторов USB HID совпадают с порядком KEY_LEFT_CTRL..
  // KEY_RIGHT_GUI (0x80..0x87) в Arduino-клавиатуре.
  for (uint8_t bit = 0; bit < 8; bit++) {
    if (modifiers & (1 << bit)) {
      hidKeys[count++] = (uint8_t)(0x80 + bit);
    }
  }

  // В Arduino-клавиатуре обычные HID-коды передаются как 136 + usage.
  hidKeys[count++] = (uint8_t)(136 + key);

  for (uint8_t i = 0; i < count; i++) {
    Keyboard.press(hidKeys[i]);
  }
  hidCount = count;
  hidReleaseAt = millis() + 40;  // держим 40 мс, отпустим в loop()
#else
  (void)modifiers;
  (void)key;
#endif
}

// ============================ СВЕТОДИОД ============================

void setColor(char color) {
  if (color == currentColor) {
    return; // ничего не изменилось — не дёргаем PWM
  }
  currentColor = color;

  bool red = false;
  bool green = false;
  bool blue = false;

  switch (color) {
    case 'r':
      red = true;
      break;
    case 'g':
      green = true;
      break;
    case 'o':
      // Светодиод выключен — все каналы в ноль.
      break;
    case 'b':
    default:
      blue = true;
      break;
  }

  writeLed(PIN_LED_R, red);
  writeLed(PIN_LED_G, green);
  writeLed(PIN_LED_B, blue);
}

void writeLed(uint8_t pin, bool on) {
  // Общий катод: HIGH зажигает. Общий анод: наоборот.
  bool level = COMMON_ANODE ? !on : on;
  analogWrite(pin, level ? LED_LEVEL : 0);
}
