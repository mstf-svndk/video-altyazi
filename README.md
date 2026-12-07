# Video Altyazı Stüdyosu

İnternetteki herhangi bir videoyu kısa bir önyükleme süresiyle tam cümlelere bölerek senkronize Türkçe altyazıya dönüştüren yerel servis ve tarayıcı eklentisi.

## Nasıl çalışır

1. Açık bir videoda **Altyazıyı Başlat** düğmesine bastığınızda oynatıcı kısa süreliğine duraklar.
2. Videoda hazır yabancı altyazı varsa doğrudan o altyazıyı çeker ve toplu olarak Türkçeye çevirir.
3. Hazır altyazı yoksa ilk 60 saniyelik ses akışı hızlıca çıkarılır, metne dökülür, cümle bütünlüğü bozulmadan Türkçeye çevrilir ve video otomatik başlar.
4. Siz ilk bölümü izlerken arka planda kalan dakikalar sırayla hazırlanır. İleri sararsanız sarılan dakikaya öncelik verilir.
5. Şifreli (DRM) oynatıcılarda akış çekilemezse eklenti açılır penceresindeki **Canlı Sekme Sesi Modu** devreye girer.

## Çalışma modları

* **Yarı yerel (`hybrid`):** Ses çözme bilgisayarınızda `faster-whisper` (CUDA veya CPU) ile ücretsiz çalışır; metin çevirisi seçtiğiniz bulut API (Gemini, Groq veya OpenAI) üzerinden yapılır.
* **Tam API (`cloud`):** Hem ses çözme (Gemini 3.5 Transcribe, Groq Whisper Turbo veya OpenAI Whisper) hem çeviri bulut üzerinden yapılır. Ekran kartı olmayan bilgisayarlar için uygundur.
* **Tam yerel (`local`):** Hem ses çözme hem çeviri (`Ollama`) bilgisayarınızda çalışır. 4 GB ekran kartı belleğine sahip sistemlerde iki modeli aynı anda yüklemek donmaya yol açabileceğinden Yarı yerel mod önerilir.

## İsteğe bağlı Türkçe seslendirme

* **Yalnız Altyazı (`off`):** Yalnızca senkronize altyazı gösterir.
* **Ücretsiz Ses (`free`):** Kurulu `edge-tts` (`Ahmet` / `Emel` sesleri) ile veya tamamen internetsiz yerel **EMA Lightning** (`ema:local`) modeliyle ek API maliyeti olmadan seslendirir. EMA Lightning ayrı bir Python sanal ortamında kuruluysa Gelişmiş Ayarlardan `Yerel EMA Python Yolu` alanına o `python.exe` yolunu girebilirsiniz.
* **API Ses (`api`):** `Gemini 3.8 Flash-Lite TTS` veya `OpenRouter TTS` üzerinden seslendirir (ücretli API kotası kullanır).
* Seslendirme açıkken video orijinal sesi arka planda otomatik olarak kısılır (`%15`) ve konuşma hızı görüntüyle dengelenir (`1.25x` tavanıyla, gerekirse videoyu hafifçe yavaşlatarak).

## Kurulum (tek tıkla, otomatik başlangıçlı)

1. `ffmpeg` sistem yolunda kurulu olmalıdır (`winget install Gyan.FFmpeg`).
2. **`Kurulum.cmd`** dosyasına çift tıklayın:
   * Eksik Python paketlerini (`requirements.txt`) kurar.
   * Windows Başlangıç klasörüne kısayol ekleyerek her bilgisayar açılışında servisin arka planda siyah konsol penceresi olmadan sessizce (`pythonw.exe`) başlamasını sağlar.
   * Kontrol panelini (`http://127.0.0.1:8765`) açar.
3. Otomatik başlatmayı kaldırmak isterseniz **`Kaldir.cmd`** dosyasına çift tıklamanız yeterlidir.

Manuel çalıştırmak isterseniz:

```bash
pip install -r requirements.txt
python -m uvicorn backend.server:app --host 127.0.0.1 --port 8765
```

API anahtarlarını paneldeki **Gelişmiş Ayarlar ve API Anahtarları** bölümünden kaydedebilir veya `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY` ortam değişkenlerinden okutabilirsiniz.

## Tarayıcı eklentisini yükleme (Chrome / Edge)

1. Adres çubuğuna `chrome://extensions` (Edge için `edge://extensions`) yazın.
2. Sağ üstten **Geliştirici modu** seçeneğini açın.
3. **Paketlenmemiş öğe yükle** düğmesine tıklayıp bu deponun içindeki `extension` klasörünü seçin.
4. Video sayfasında sağ üstteki **Altyazıyı Başlat** düğmesini veya `Alt+S` kısayolunu kullanın.
