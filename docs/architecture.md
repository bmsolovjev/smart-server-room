# Архитектура и форматы

Три самостоятельные ESP32 ↔ Mosquitto MQTT ↔ FastAPI ↔ SQLite (исходные данные, журнал, команды, конфигурации). VictoriaMetrics опрашивает /metrics каждые 5 секунд, Grafana использует её как Prometheus datasource. Jupyter получает CSV из API. В Docker Compose запускаются Mosquitto, Backend, VictoriaMetrics, Grafana; симуляторы отдельно в Wokwi.

## MQTT

Все сообщения JSON UTF-8, кроме availability (строка online/offline). QoS 1; доступ по ACL. Availability и конфигурация retained. Команды не retained; доставка по MQTT не заменяет ACK исполнения.

| Топик | Отправитель → получатель | Данные |
|---|---|---|
| serverroom/{device}/telemetry | ESP32 → Backend | измерения |
| serverroom/{device}/availability | ESP32 → Backend | online/offline, LWT |
| serverroom/security/commands | Backend → security | команда охлаждения и сигнализации |
| serverroom/security/state | security → Backend | ACK |
| serverroom/{climate,power}/config | Backend → датчик | настройки |
| serverroom/{climate,power}/config_ack | датчик → Backend | ACK настроек |

Пример телеметрии climate:
```json
{"device_id":"climate","boot_id":"1a2b3c4d","seq":42,"uptime_ms":210000,"temperature_c":28.5,"humidity_pct":45,"mode":"FAST","interval_ms":2000}
```
`boot_id` случайный при запуске, seq монотонный в пределах запуска, uptime_ms относительная временная метка с начала загрузки. Сервер записывает `ts` — Unix timestamp UTC (секунды) при приёме, поскольку часы ESP32 не синхронизируются с NTP. Уникальность — device + boot_id + seq. У power вместо температуры/влажности `current_a`; сервер рассчитывает power_w и energy_kwh. Security содержит `motion` (bool), периодический отчёт каждые 5 с и при изменении.

Команда: `{"command_id":"uuid","fan":true,"alarm":false,"status":"WARNING"}`. ACK имеет тот же формат, содержит применённые значения. При отсутствии ACK 10 с команда помечается TIMEOUT и формируется новая команда для актуального состояния (если контроллер доступен). В API видны desired и actual. Повторные и некорректные данные не записываются.

Конфигурация: `{"config_id":"uuid","normal_interval_ms":8000,"alarm_interval_ms":2000,"threshold":28.0}`. ACK возвращает все поля и `applied: true/false`. Интервалы в миллисекундах, 2000 ≤ alarm < normal ≤ 20000. Сервер сохраняет желаемые настройки и повторно отправляет retained конфигурацию при восстановлении MQTT. Подтверждение сохраняется в истории. Отсутствие ACK оставляет PENDING, ошибочный ACK → REJECTED, новая настройка заменяет предыдущую ожидающую.

## Логика

Приоритет CRITICAL > WARNING > NORMAL. Температура ≥27 включает охлаждение, ≤24 выключает; 24–27 сохраняется прежнее состояние. ≥35 — CRITICAL. Влажность вне 40–60% — WARNING. Ток ≥12 — WARNING, ≥16 — CRITICAL. Движение в ARMED — CRITICAL, в MAINTENANCE — INFO. При температуре ≥27 и токе ≥12 одновременно — COMBINED_LOAD. Недоступность устройств — WARNING, отсутствие climate запрашивает охлаждение. Переходы условий регистрируются в SQLite как события с отметкой времени. Физическая модель: P=230 I, энергия E += P_prev × dt / 3600000, кВт·ч. Пробелы в данных и перезапуск не интегрируются.

## REST API

`X-API-Key` требуется для операций кроме /, /health, /docs, /metrics.

| Метод | Путь | Результат |
|---|---|---|
| GET | /health | Backend, соединение MQTT |
| GET | /status | состояние, условия, режим, желаемые/подтверждённые команды, телеметрия |
| GET | /devices | устройства и последние данные |
| PUT | /mode | `{"armed":false}` или true |
| PUT | /devices/{device}/config | normal_interval_ms, alarm_interval_ms, threshold |
| GET | /history/{table} | telemetry/events/commands/configurations, limit |
| GET | /export/{table}.csv | CSV тех же таблиц |
| GET | /metrics | метрики для VictoriaMetrics |

## Хранение

SQLite, постоянный Docker volume room_data. telemetry — первичный ключ device/boot_id/seq; events — переходы состояний; commands — исходящие команды и статус подтверждения; configurations — история настройки; settings — текущая конфигурация, режим охраны и накопленная энергия. Все времена Backend хранятся как Unix seconds. Grafana отображает текущие данные, временные ряды и число событий по уровню. Подробный журнал доступен через API/CSV.
