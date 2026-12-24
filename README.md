# 🎬 Telegram Kino Bot (Neon PostgreSQL + Render)

Bu bot foydalanuvchilarga kino kodlari orqali kinolarni tez va qulay topib berish, majburiy obuna, statistika va taklif havolalarini (ref) boshqarish uchun mo'ljallangan to'liq funksional Telegram bot.

---

## ✨ Asosiy Imkoniyatlar

- **🎬 Kino qidirish va yuborish:** Foydalanuvchi kino kodini yuborsa (masalan: `1`), bot videoni uning ko'rishlar soni va bot havolasi bilan birga yuboradi.
- **⚡️ Kanalni avtomatik o'qish:** Maxsus kanalingizga post tashlaganingizda (izohiga `1 | Kino nomi` yozsangiz), bot uni avtomatik ravishda bazaga qo'shib qo'yadi.
- **➕ Qo'lda kino qo'shish:** Admin panel orqali ketma-ketlikda kod, nom va medialarni biriktirib saqlash imkoniyati (`/add` yoki tugma orqali).
- **🗄 Neon PostgreSQL Bazasi:** Ma'lumotlar bulutli PostgreSQL bazasida saqlangani uchun Render serveri qayta boshlanganda ham kinolar o'chib ketmaydi.
- **📢 Majburiy Obuna:** Botdan foydalanishdan oldin ko'rsatilgan kanallarga a'zo bo'lishni tekshiradi.
- **👥 Referal tizim va Statistika:** Taklif havolasi orqali do'stlarini chaqirish va umumiy statistikalarni ko'rish.
- **📢 Xabar tarqatish (Broadcast):** Admin barcha foydalanuvchilarga bir vaqtning o'zida xabar yuborishi mumkin.

---

## 🛠 O'rnatish va Sozlash (Environment Variables)

Render.com (yoki boshqa xosting) panelida quyidagi o'zgaruvchilarni (Environment Variables) kiritish majburiy:

1. `BOT_TOKEN` — BotFather'dan olingan bot tokeni.
2. `ADMIN_ID` — Sizning Telegramdagi raqamli ID'ingiz.
3. `DATABASE_URL` — Neon (PostgreSQL) bazasining ulanish havolasi (Connection string).
4. `REQUIRED_CHANNELS` — Majburiy obuna kanallari (masalan: `@kanal1,@kanal2`).

---

## 📦 Talab qilinadigan kutubxonalar (`requirements.txt`)

```text
python-telegram-bot>=20.0
python-dotenv>=1.0.0
psycopg2-binary>=2.9.0

## 🎨 Interfeys yangilanishi

### Ushbu yangilanish

- Haftalik TOP 5 karuseli beshinchi posterдан keyin birinchisiga uzluksiz qaytadi; qo‘lda surish va avtomatik aylanish saqlangan.
- Haftalik TOP kartalari 3D perspektiva, markaziy poster ajratilishi va yumshoq animatsiyalar bilan yangilandi.
- O‘xshash kinolar tavsiyasi endi faqat janrga emas, film nomidagi umumiy franchise/kalit so‘zlarga ham qaraydi; masalan, “Forsaj / Fast & Furious” qismlari bir-biriga yaqin tavsiya qilinadi.
- `music.mp3` loyihaning ildiz papkasida bo‘lishi kerak; brauzer autoplay’ni bloklasa, foydalanuvchining birinchi bosishidan keyin musiqa boshlashga urinadi.


- Premium to‘q ko‘k/oltin rangli, telefon ekranlariga mos katalog.
- Kino posterlari lazy-load bilan yuklanadi; rasm topilmasa nomi ko‘rsatiladigan fallback mavjud.
- Kino tafsilotlarida poster, tavsif/izoh, yil, davlat va qismlar ko‘rsatiladi (bazada mavjud maydonlar asosida).
- Ilova ochilganda musiqa avtomatik ijro etishga urinadi; brauzer autoplay'ni cheklasa, birinchi bosishdan keyin qayta urinadi. Musiqa tugmasi orqali o‘chirib/yoqish mumkin.
- Baza kanaliga kino qo‘shilgach, postga `▶️ Tomosha qilish` inline tugmasi avtomatik ulanadi. Tugma `https://t.me/BOT_USERNAME?start=KOD` formatidan foydalanadi; masalan `?start=1`. Serialda u qism tanlash oynasini ochadi.
- Web katalogdagi yuborish tugmalari ham aynan shu Telegram deep-link usulidan foydalanadi, shuning uchun kino ikki marta yuborilmaydi.
- Qor effekti sozlamadan boshqariladi, animatsiya taxminan 22 FPS bilan cheklangan va ilova fonda bo‘lsa to‘xtaydi.
- Qidiruvda mos natija bo‘lmasa, aloqasiz TOP kinolar ko‘rsatilmaydi.

Eslatma: posterlarning haqiqiy chiqishi bazadagi `poster_url` qiymatlari va Telegram media fayllarining mavjudligiga bog‘liq. Yangilangan interfeys mavjud poster URL'larini ko‘rsatadi, lekin bazada posteri umuman biriktirilmagan kinoga haqiqiy poster yaratmaydi.

## Baza kanaliga kino va poster joylash (yangilangan format)

Kino videosini baza kanaliga quyidagi caption bilan yuboring:

```text
#KINO
Nomi: Film nomi
Kodi: 1025
Janr: Jangari, Drama
Davlat: AQSH
Yil: 2025
Tavsif: Film haqida qisqa ma'lumot.
```

Poster uchun avval kino bazaga qo'shilgan bo'lishi kerak. Keyin poster rasmini alohida xabar qilib yuboring va captioniga yozing:

```text
#POSTER
Kodi: 1025
```

Serial uchun avval serialning birinchi videosini `#SERIAL` tegi va `Nomi`, `Kodi`, `Janr`, `Davlat`, `Yil` maydonlari bilan yuboring. Keyingi qismlarni `#QISM` tegi bilan, `Kodi` maydonida shu serial kodini ko'rsatib yuboring. Eski `kod|nom|janr|davlat|yil` caption formati ham saqlangan.

Botdan kino qo'shish jarayonida ham poster rasmini video bilan birga yuborish mumkin: rasm poster sifatida saqlanadi, video esa ko'rish uchun qism bo'lib qoladi.


## Kanal postidagi “Tomosha qilish” tugmasi

Botni baza kanaliga administrator qilib qo‘ying va kamida postlarni tahrirlash huquqini bering. Kanal postining captionida kino kodi ko‘rsatilgan bo‘lishi kerak. Eski `1 | Kino nomi` formati hamda yangi `#KINO` / `#SERIAL` / `#QISM` formatlari qo‘llab-quvvatlanadi. Post bazaga muvaffaqiyatli saqlangach, bot unga `▶️ Tomosha qilish` tugmasini biriktiradi. Tugma `?start=KOD` parametrini uzatadi; masalan `https://t.me/BOT_USERNAME?start=1`.

Agar kanal postida tugma chiqmasa, botning kanal admin huquqini tekshiring va server logidagi “Kino postiga tomosha tugmasi qo‘shilmadi” xabarini ko‘ring.
