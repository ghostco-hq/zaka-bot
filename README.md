# بوت زاكا — Zaka Bot

بوت تيليجرام بملف واحد، بيشتغل مع أي API متوافق مع OpenAI (زي `zaka.la`).
الكود كله في `bot.py`، وما في أي مفتاح أو توكن جوّا الملفات.

## الملفات

- `bot.py` — كود البوت كامل (بايثون 3.11+).
- `requirements.txt` — المكتبات المطلوبة.

## متغيرات البيئة

إلزامية:

| الاسم | الوصف |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | التوكن اللي بتاخده من @BotFather |
| `AI_API_KEY` | مفتاح مزوّد الموديل (بيبدأ بـ `sk-`) |

اختيارية:

| الاسم | الافتراضي | الوصف |
| --- | --- | --- |
| `AI_BASE_URL` | `https://zaka.la/v1` | عنوان الـ API |
| `AI_MODEL` | `zaka-standard` | اسم الموديل |
| `REPLY_LANGUAGE` | `auto` | `auto` أو `ar` أو `en` |
| `MAX_HISTORY` | `12` | عدد الرسائل المحفوظة لكل محادثة، `0` = بدون ذاكرة |
| `PORT` | — | تحدده المنصة، بيستخدم لصفحة فحص الصحة فقط |

## التشغيل

```bash
pip install -r requirements.txt
python bot.py
```

على Render:

- Build Command: `pip install -r requirements.txt`
- Start Command: `python bot.py`
- لازم تختار Runtime = Python، وحط المتغيرات في Environment (مش في الملفات).

## ملاحظات

- ما تحط التوكن ولا المفتاح داخل الملفات ولا في الـ repo. حطهم في Environment / Secrets على المنصة.
- البوت بيشتغل بـ long polling، فما بيحتاج Webhook ولا رابط عام.
- الأوامر: `/start` و `/help` و `/clear` و `/test`.
