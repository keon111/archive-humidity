Контроль вологості архіву (ESP32-C3 + Adafruit IO)

Варіант: №12 · Маршрут: А (симулятор Wokwi)

Призначення та правило керування

Система реалізує повний цикл контролю відносної вологості в архіві: вимірювання → подія → валідація → рішення → команда → виконання → ACK.

Старт осушення (dehumidify_on): агрегована вологість строго > 65 % безперервно не менше 300 с за observed_at (рівно 65,0 % не запускає).

Стоп осушення (dehumidify_off): два послідовні значення строго < 55 % (рівно 55,0 % не зупиняє).

Гістерезис: у діапазоні 55–65 % стан не змінюється.

Відмови та відновлення: розрив даних понад 45 с, no_data і невалідні події переривають вікно відліку; повторні event_id та command_id не викликають повторних дій; після перезапуску вузол стартує у безпечному стані OFF.

Архітектура

3×DHT22 (GPIO 4, 6, 7) ─► ESP32-C3 (Wokwi) ──MQTT/TLS──► Adafruit IO ──MQTT/TLS──► Обробник (Python)
                             ▲  LED (GPIO10)              feeds:                     │ валідація → SQLite → правило 65/55
                             │                            archive-telemetry          │ команди (TTL 30 с) → ACK / unknown
                             └──── команда ◄───────────── archive-command ◄──────────┤ HTTP API + вебпанель (127.0.0.1:8080)
                             └──── ACK ─────────────────► archive-ack ───────────────┘
                                                          archive-humidity, archive-dehumidifier


Вузол відповідає лише за достовірність вимірювань (медіана трьох валідних датчиків) та безпечне виконання команд. Правило, ідемпотентність, історія в SQLite і таймаути ACK реалізовані в обробнику.

Структура проєкту

firmware/        прошивка Wokwi: sketch.ino, logic.h, secrets.h, diagram.json, libraries.txt
processor/       обробник подій: config.py, contract.py, rule.py, store.py, processor.py, api.py, main.py, tests/
tests_native/    нативні C++-тести чистої логіки вузла (test_logic.cpp)
docs/            документація проєкту
run_tests.sh     запуск усіх автоматичних тестів


Швидкий запуск

1. Adafruit IO

Створіть 5 фідів із ключами: archive-telemetry, archive-humidity, archive-command, archive-ack, archive-dehumidifier.

(Усі JSON-повідомлення передаються в конверті {"value":"<JSON>"} через особливість обробки ключа value в Adafruit IO).

2. Вузол у Wokwi

Створіть проєкт ESP32-C3 (Arduino) на wokwi.com.

Додайте файли з firmware/ (sketch.ino, logic.h, diagram.json, libraries.txt, secrets.h).

Вкажіть власні AIO_USERNAME та AIO_KEY у secrets.h (у репозиторії зберігаються лише заповнювачі).

Запустіть симуляцію — у Serial Monitor мають з'явитися [WIFI] connected, [MQTT] connected та [SAMPLE] ... [PUB] ....

3. Обробник подій (Python 3.11+)

cd processor
py -m pip install paho-mqtt
$env:AIO_USERNAME="<ваш_логін>"
$env:AIO_KEY="<ваш_ключ>"
py main.py


Вебпанель: http://127.0.0.1:8080/

API: /api/devices/archive-12/{latest|events?limit=30|commands|state}, /api/rejected.

Тестування

Усі автоматичні тести працюють локально без мережі та обладнання:

# Усі тести разом (Git Bash / MSYS2)
./run_tests.sh

# Окремо: Python-тести обробника (43 тести)
cd processor && python -m unittest discover -s tests -v

# Окремо: нативні C++-тести логіки вузла (36 перевірок)
g++ -std=c++17 -Wall -Wextra -o test_logic tests_native/test_logic.cpp && ./test_logic


Перевірені результати

Обробник (Python): 43/43 тестів пройдено (правило, межі 65,0 / 55,0 %, дедуплікація, валідація, таймаут ACK, перезапуск, API).

Логіка вузла (C++): 36/36 перевірок пройдено (валідація показів, медіана/деградація, ISO-8601 UTC, валідація команд, кільцевий буфер дедуплікації).

Наскрізний запуск у Wokwi + Adafruit IO: перевірено повні цикли dehumidify_on та dehumidify_off зі статусом applied (затримка «подія → ACK»: 674 мс і 977 мс), відмову всіх датчиків (no_data) та узгодження стану після перезапуску вузла.

Обмеження

Дані є модельними (source="simulated" у Wokwi); похибка й дрейф реальних датчиків DHT22 не досліджувалися.

TLS на вузлі працює без перевірки сертифіката сервера (setInsecure()).

Локальне HTTP API (127.0.0.1:8080) не має автентифікації.

Симулятор Wokwi працює повільніше за реальний час, через що виникає відставання годинника вузла (clock_lag_s), яке компенсовано в обробнику.
