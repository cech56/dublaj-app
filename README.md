# Dublaj App

Yabancı videoları otomatik olarak Türkçeye dublajlayan Android uygulaması ve sunucusu.

- `backend/`: FastAPI sunucusu (dublaj hattı, dakika cüzdanı, Google Play ödeme doğrulaması)
- `android/`: Android uygulaması (`com.vortexapp.dublaj`)
- `voice-engine/`: Hugging Face Space üzerinde çalışan Türkçe ses motoru

Kod ilk olarak `cech56/dub-laj` deposundan taşındı.

## Kullanım modeli

- Her hesaba her ay 10 dakika ücretsiz
- Sonra 100, 500 ve 1000 dakikalık paketler (Google Play Billing)
- Dakikaları sadece sunucu yükler. Uygulama satın alma bilgisini sunucuya gönderir, sunucu Google Play'e doğrulatır.

Ayrıntılı kurulum: `backend/README.md` ve `android/README.md`.
