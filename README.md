# Kojima News

Hideo Kojima, Death Stranding, OD, Physint ve Kojima Productions haberlerini RSS'ten toplayıp
Türkçe ve kısa şekilde Discord'a Embed olarak paylaşan, GitHub Actions ile ücretsiz çalışan bot.

## Dosyalar

```
kojima-news/
├── kojima_news.py                   # ana betik
├── requirements.txt                 # bağımlılıklar
├── .gitignore
└── .github/workflows/kojima-news.yml   # 30 dakikalık zamanlayıcı
```

`news.db` (SQLite haber geçmişi) ilk çalışmada otomatik oluşur ve repoya geri kaydedilir.

## Kurulum

### 1) Discord Webhook URL'si al
1. Discord'da haberlerin gideceği kanala gel → kanal adının yanındaki **⚙ Kanalı Düzenle**.
2. **Entegrasyonlar → Webhooklar → Yeni Webhook**.
3. İsmini "Kojima News" yap, **Webhook URL'sini Kopyala**.
   (Bu URL gizlidir; kimseyle paylaşma, koda yazma.)

### 2) GitHub'da repo oluştur
1. github.com → **New repository** → ad: `kojima-news`.
2. **Public** seçersen Actions tamamen sınırsız ve ücretsizdir.
   **Private** seçersen ayda 2000 dakika ücretsiz hakkın vardır; bu bot için genelde yeter ama sınıra yakın olabilir.
3. Repo'yu oluştur.

### 3) Dosyaları yükle
**Web arayüzüyle:** repo sayfasında **Add file → Upload files** ile
`kojima_news.py`, `requirements.txt` ve `.gitignore` dosyalarını yükle.
Workflow dosyası için **Add file → Create new file** de, ad kısmına tam olarak
`.github/workflows/kojima-news.yml` yaz (klasörler otomatik oluşur) ve içeriği yapıştır.

**Ya da git ile:**
```bash
cd kojima-news
git init && git add . && git commit -m "ilk sürüm"
git branch -M main
git remote add origin https://github.com/KULLANICI_ADIN/kojima-news.git
git push -u origin main
```

### 4) Webhook'u gizli anahtar (Secret) olarak ekle
1. Repo → **Settings → Secrets and variables → Actions → New repository secret**.
2. **Name:** `DISCORD_WEBHOOK_URL`
3. **Secret:** kopyaladığın webhook URL'si → **Add secret**.

### 5) Actions'ı çalıştır
1. Repo → **Actions** sekmesi (gerekirse "I understand my workflows, enable them" de).
2. Soldan **Kojima News** → **Run workflow** ile ilk kez elle çalıştır.
3. Yeşil tik gelirse Discord'da haberler görünür. Bundan sonra her 30 dakikada bir kendiliğinden çalışır.

> İlk çalışmada kanal dolmasın diye sadece en yeni 3 haber paylaşılır, eskiler "görüldü" sayılır.

## Önemli notlar

- **Zamanlama:** GitHub'ın cron'u UTC'dir ve yoğunlukta birkaç dakika gecikebilir. Bu normaldir.
- **60 gün kuralı:** Public repolarda 60 gün boyunca repo hareketi olmazsa GitHub zamanlanmış
  workflow'ları durdurur. Bot yeni haber bulunca `news.db` commit'lediği için genelde sorun olmaz;
  durursa Actions sekmesinden tekrar etkinleştir.
- **Çeviri:** `deep-translator` (ücretsiz Google Translate arayüzü) kullanılır, API anahtarı gerekmez.
  Çeviri başarısız olursa haber İngilizce orijinaliyle paylaşılır.
- **Aynı haber iki kere paylaşılmaz:** hem bağlantıya (utm gibi izleme parametreleri atılarak)
  hem de başlığa göre kontrol edilir; farklı sitelerde çıkan aynı başlık da tekrar edilmez.

## Ayarlar (isteğe bağlı)

Workflow dosyasındaki `env:` bölümüne ekleyebilirsin:

| Değişken | Varsayılan | Anlamı |
|---|---|---|
| `MAX_POSTS_PER_RUN` | 8 | Bir çalışmada en fazla kaç haber |
| `FIRST_RUN_LIMIT` | 3 | İlk çalışmada paylaşılacak haber sayısı |
| `MAX_AGE_DAYS` | 7 | Bundan eski haberler yok sayılır |

## Kaynakları değiştirmek

`kojima_news.py` içindeki `FEEDS` listesine yeni bir satır ekle:
```python
("Kaynak Adı", "https://ornek.com/feed", True),   # True: anahtar kelimeyle süz
```

## Yerelde test

```bash
pip install -r requirements.txt
DRY_RUN=1 python kojima_news.py     # Discord'a göndermeden ekrana yazar
```
