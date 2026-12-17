// secrets.h - налаштування, які НЕ можна показувати у звіті, на скріншотах чи в репозиторії.
// Підставте свої значення Adafruit IO (io.adafruit.com -> My Key). Не публікуйте AIO Key.
#pragma once

// Wokwi: відкрита мережа Wokwi-GUEST без пароля, канал 6.
#define WIFI_SSID "Wokwi-GUEST"
#define WIFI_PASS ""
#define WIFI_CHANNEL 6  // 0 = автоматичний пошук (для реальної плати)

#define AIO_USERNAME "YOUR_AIO_USERNAME"
#define AIO_KEY "YOUR_AIO_KEY"
