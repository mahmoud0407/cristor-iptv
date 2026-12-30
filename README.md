# Cristor Mini Auto-Updating Free IPTV

نظام مجاني ومؤتمت بالكامل يجمع القنوات المجانية والمفتوحة من موقع **`free-codecs.com`** (ومشروع **`iptv-org`** لقنوات الجزائر والعربية)، يزيل التكرار والروابط المعطلة، وينتج ملفات متوافقة مع أجهزة **كريستور ميني (Cristor Mini)** تتحدّث تلقائياً **كل 6 ساعات** بدون أي تدخل منك.

---

## ماذا يحتوي المشروع؟

| الملف | الوظيفة |
|---|---|
| `config.json` | ملف الإعدادات البسيط لتحديد الدول والتصنيفات وعدد القنوات. |
| `update_playlist.py` | سكربت Python (بدون أي مكتبات خارجية) يجلب القنوات، يزيل التكرار، يفحص القنوات الشغّالة، ويولّد القوائم. |
| `.github/workflows/update.yml` | مهمة **GitHub Actions** تعمل تلقائياً كل 6 ساعات لتحديث الملفات. |
| `worker.js` | سكربت **Cloudflare Worker** اختياري لتشغيل **Xtream Codes** أو الحصول على رابط أقصر. |
| `playlist.m3u` | القائمة الكاملة المنظّفة (مع الشعارات والتصنيفات وترويسة `#EXTM3U` نظيفة). |
| `playlist_lite.m3u` | نسخة خفيفة جداً (بدون شعارات ولا `tvg-id`) لأجهزة كريستور القديمة/محدودة الذاكرة. |
| `channels.json` | فهرس القنوات المستخدم بواسطة `worker.js` لخدمة Xtream Codes. |

---

## الطريقة السريعة (GitHub فقط — مجاني 100%)

### 1. ارفع المشروع إلى حسابك في GitHub
1. أنشئ مستودعاً (Repository) **عاماً (Public)** باسم مثلاً: `cristor-iptv`.
2. ارفع ملفات المشروع إلى المستودع (بما فيها المجلد `.github/workflows/update.yml`).
3. اذهب إلى: **Settings → Actions → General → Workflow permissions** واختر **Read and write permissions** ثم احفظ.
4. اذهب إلى تبويب **Actions** ← اختر **Update Cristor IPTV Playlist** ← اضغط **Run workflow** للتشغيل الأول.

### 2. ضع الرابط الثابت في جهاز الكريستور (مرة واحدة فقط!)
بعد انتهاء التشغيل الأول، ستحصل على رابطين ثابتين يتحدثان تلقائياً كل 6 ساعات:

- **القائمة الكاملة (موصى بها):**
  ```
  https://raw.githubusercontent.com/mahmoud0407/cristor-iptv/main/playlist.m3u
  ```
- **النسخة الخفيفة (إذا كان الجهاز يبطؤ أو لا يقبل القائمة الكاملة):**
  ```
  https://raw.githubusercontent.com/mahmoud0407/cristor-iptv/main/playlist_lite.m3u
  ```

*(استبدل `USERNAME` باسم حسابك و`REPO` باسم المستودع).*

أدخل الرابط داخل الريسيفر في **`M3U URL`** أو **`Net Link`** واحفظه. في كل مرة تفتح التطبيق، سيسحب الريسيفر أحدث قائمة قنوات تلقائياً!

---

## (اختياري) تشغيل **Xtream Codes** + رابط قصير عبر Cloudflare Workers

إذا كنت تفضّل إدخال **Host / Username / Password** في قائمة **Xtream** على الكريستور:

1. أنشئ حساباً مجانياً على [Cloudflare](https://dash.cloudflare.com/) ← **Workers & Pages** ← **Create Worker**.
2. الصق محتوى ملف `worker.js` واضغط **Deploy**.
3. من **Settings → Variables** أضف المتغير التالي:
   - `GITHUB_RAW_BASE` = `https://raw.githubusercontent.com/mahmoud0407/cristor-iptv/main`
   - *(اختياري)* `XTREAM_USER` (الافتراضي: `cristor`)
   - *(اختياري)* `XTREAM_PASS` (الافتراضي: `cristor`)
4. الآن يمكنك استخدام أحد هذه البيانات في الريسيفر:
   - **في Xtream:**
     - **Server / Host:** `https://YOUR-WORKER.workers.dev`
     - **Port:** `443`
     - **Username:** `cristor`
     - **Password:** `cristor`
   - **في M3U URL:**
     - `https://YOUR-WORKER.workers.dev/playlist.m3u`
     - أو النسخة الخفيفة: `https://YOUR-WORKER.workers.dev/lite.m3u`

---

## كيف تعدّل الدول أو التصنيفات؟

افتح ملف `config.json` وعدّل قائمة `sources` أو قيمة `max_channels` أو `total_max_channels` (الافتراضي: 400 قناة حتى يعمل الكريستور ميني بسلاسة وبدون تشنج).

> **تنبيه:** جميع القنوات في هذا المشروع هي بث مفتوح وعام من `free-codecs.com` و`iptv-org`. بعض القنوات المفتوحة قد تتوقف مؤقتاً أو تكون مقيّدة جغرافياً من مصدرها الأصلي.
