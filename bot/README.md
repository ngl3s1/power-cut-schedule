# Telegram-бот графіка відключень

Бот відповідає на команди й кнопки в Telegram:

- `/start` — меню з кнопками черг 1–6 (можна вибрати підчергу);
- `/status 3` або `/status 3.2` — стан черги/підчерги зараз (світло є / без світла,
  до якої години, скільки залишилось), графік на добу та **планові відключення з Telegram**
  (однакові вікна з двох каналів обʼєднуються, як на сайті);
- `/address Соборна` — пошук адреси серед 1027 адрес із чергою/підчергою та станом;
- просто текст `3`, `3.2` або назва вулиці — те саме без слешів.

Дані бот бере з опублікованої сторінки (`SITE_URL`, типово
`https://nglesi.github.io/power-cut-schedule/`), тому окремо оновлювати його не треба.
Якщо сайт тимчасово недоступний — використовує локальні `data/schedule.json` і
`data/telegram.json` (вони входять у функцію Vercel через `vercel.json`).

## ⚠️ Токен

Токен, надісланий у чат, вважається скомпрометованим:

1. Відкрийте **@BotFather** → `/revoke` → виберіть бота → отримайте **новий** токен.
2. Ніколи не комітьте токен у GitHub. У коді його немає — він читається лише зі
   змінної оточення `BOT_TOKEN`.

## Де хостити

### Варіант 1 (рекомендовано): Vercel, безкоштовний Hobby-план, webhook

Vercel не «засинає» надовго, не потребує картки й сам перезапускає функцію на кожне
повідомлення Telegram. Один файл `api/telegram.py` — це serverless-функція за адресою
`/api/telegram`.

1. Запуште гілку `tg-bot` у GitHub (вона вже є) і в Vercel → **Add New Project** →
   імпортуйте `nglesi/power-cut-schedule`, виберіть гілку **`tg-bot`**
   (Framework Preset: Other, Build Command і Output Directory залиште порожніми).
2. У **Settings → Environment Variables** додайте для Production (і Preview, якщо треба):
   - `BOT_TOKEN` — новий токен від @BotFather;
   - `TELEGRAM_WEBHOOK_SECRET` — випадковий рядок (напр., `py -3 -c "import secrets; print(secrets.token_urlsafe(32))"`),
     щоб сторонні не могли слати підроблені оновлення на webhook;
   - `SITE_URL` — необовʼязково, якщо адреса сайту інша (типово
     `https://nglesi.github.io/power-cut-schedule/`).
3. Зробіть **Redeploy** (щоб змінні застосувалися) і скопіюйте домен проєкту, напр.
   `https://power-cut-bot.vercel.app`. Адреса webhook:
   `https://power-cut-bot.vercel.app/api/telegram`.
4. Один раз із будь-якого компʼютера (де є Python 3.10+) встановіть webhook і меню команд:

   ```powershell
   $env:BOT_TOKEN="НОВИЙ_ТОКЕН"
   $env:TELEGRAM_WEBHOOK_SECRET="ТОЙ_САМИЙ_СЕКРЕТ"
   py -3 -m bot.cli init https://power-cut-bot.vercel.app/api/telegram --secret $env:TELEGRAM_WEBHOOK_SECRET
   ```

   Перевірка: `py -3 -m bot.cli webhook-info` — має бути `url` вашого домену й
   `pending_update_count: 0` (без свіжих помилок). Після цього відкрийте бота в Telegram
   і натисніть **Start**.

Перевірити, що функція жива: відкрийте `https://<проєкт>.vercel.app/api/telegram` у
браузері — має відповісти `Power cut schedule bot is running`.

> GitHub Pages workflow `.github/workflows/update.yml` запускається лише на push у
> `main`/`master`, тому push у гілку `tg-bot` не змінює сайт. Коли бот буде готовий,
> гілку можна змержити в `main` через Pull Request — сайт і бот житимуть разом.

### Варіант 2: свій ПК або VPS, long polling (без webhook)

Підходить, якщо компʼютер/VPS увімкнений постійно. Нічого налаштовувати на хостингу не
треба, лише запустити процес:

```powershell
$env:BOT_TOKEN="НОВИЙ_ТОКЕН"
py -3 -m bot.cli delete-webhook   # якщо раніше був webhook
py -3 -m bot.cli poll
```

Можна додати запуск у Windows Task Scheduler «At startup» або зробити systemd-сервіс на
VPS. Для перевірки без Telegram: `py -3 -m unittest discover -s tests -v`.

### Інші варіанти

- **Render / Railway / Koyeb (free web service):** теж можна, але безкоштовні інстанси
  засинають після простою, тож перше повідомлення може чекати 30–60 с; для webhook
  потрібен власний HTTP-сервер (у цій гілці його немає — є лише serverless-функція Vercel
  і long polling).
- **Cloudflare Workers + KV:** безкоштовно й завжди онлайн, але код треба переписати на
  JS/TS (або використати бета Python Workers); для MVP простіше Vercel.
- **GitHub Actions:** не варто для long polling — job має ліміт 6 годин, а cron має
  мінімальний крок 5 хв і може затримуватися.

## Файли

```
api/telegram.py     логіка бота + Vercel webhook-обробник (лише стандартна бібліотека)
bot/cli.py          CLI: poll / init / set-commands / webhook-info / delete-webhook
tests/test_bot.py   тести логіки (без мережі й токена)
vercel.json         конфігурація функції Vercel
```

## Як це працює всередині

- `api/telegram.py` повторює логіку `src/app.js`: `status_at()` для графіка з PDF і
  `group_planned()` для планових вікон з Telegram (однакові вікна з різних каналів
  обʼєднуються в один рядок з обома посиланнями).
- Час рахується за `Europe/Kyiv`, незалежно від часового поясу сервера.
- Кеш даних на теплому інстансі — 120 с (`DATA_CACHE_TTL`), кнопка «Оновити» просто
  перепитує дані; на Vercel це зазвичай займає частки секунди.
- Стан вибору черги не зберігається на сервері: кнопки підчерг і «Оновити» містять
  потрібний вибір у `callback_data`, тому повідомлення-картка в чаті залишається робочою
  й після перезапуску бота.
