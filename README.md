# TiboSay → Telegram: монитор массовых сбросов Codex

Монитор [публичного API TiboSay](https://tibosay.com/api/codex/v1/status), проверка каждые 15 минут через GitHub Actions, без Python-зависимостей и LLM. Oracle — **независимый прогноз**, не официальный источник OpenAI.

### Возможности
- Уведомления о **массовых регулярных** анонсах сбросов, изменении срока, подтверждённом сервисом сбросе и прогнозе Oracle >= 80%.
- Не отслеживает персональные лимиты, banked credits и отдельные аккаунты.
- Сообщения на русском, время по Москве, ссылки на первоисточник.
- Дедупликация между запусками в отдельной ветке `tibosay-state` (в т.ч. при повторных опросах). Первый запуск не шлёт историческое подтверждение уже прошедшего сброса.
- Без токенов в коде; хранение Telegram-секретов в GitHub Actions Secrets.

### Настройка
1. Создай бота в [@BotFather](https://t.me/BotFather), сохрани токен и напиши новому боту `/start`.
2. Узнай `chat_id` в PowerShell (не публикуй токен или вывод целиком):
   ```powershell
   $token = Read-Host "Telegram bot token"
   (Invoke-RestMethod "https://api.telegram.org/bot$token/getUpdates").result | ForEach-Object { $_.message.chat.id }
   Remove-Variable token
   ```
3. В **Settings → Secrets and variables → Actions** создай:
   - `TELEGRAM_BOT_TOKEN` — токен бота;
   - `TELEGRAM_CHAT_ID` — числовой chat ID.
4. В **Actions → TiboSay reset monitor → Run workflow** запусти вручную. После первого запуска проверь новую ветку `tibosay-state` и журнал запуска. Включённый scheduled workflow будет повторять опрос каждые 15 минут.
5. Если хочешь проверить саму доставку, можно временно сделать ручную отправку с локальными переменными или дождаться нового сигнала. Скрипт **не шлёт тестовую рекламу/уведомление без события**.

### Проверка локально
```bash
python3 -m unittest discover -s tests -v
python3 monitor.py --fixture tests/api_sample.json --now 2026-12-27T20:20:00Z --dry-run
python3 monitor.py --dry-run
```

Python 3.10+; pip-пакеты не нужны.

### Состояние / надёжность
- Отдельная ветка `tibosay-state` создаётся автоматически. Не удаляй её.
- В workflow настроена блокировка параллельных запусков.
- Если Telegram подтвердил доставку, но сохранение в GitHub прервалось, возможен дубль: Telegram Bot API не поддерживает exactly-once.
- Неактивный 60 дней публичный репозиторий может автоматически отключить расписание; запуски GitHub Actions иногда задерживаются/пропускаются.
- TiboSay может изменить API; проверь журнал Actions при ошибке.
- Публичные GitHub-hosted runners для публичных репозиториев бесплатны согласно [правилам GitHub](https://docs.github.com/en/actions/concepts/billing-and-usage).
- [Справка GitHub schedule](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).

### Как трактовать сообщения
`scheduled_reset` — анонс (не гарантия); `latest_reset` со статусом `executed` — классификация сервисом; `oracle.chance24h` — вероятность по независимой модели. Источник API не является официальным API OpenAI.
