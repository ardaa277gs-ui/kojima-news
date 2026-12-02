# Kojima News

Hideo Kojima, Kojima Productions, OD, Death Stranding ve Physint haberlerini RSS üzerinden bulur; başlık ve özetleri Türkçeye çevirmeyi dener; haber sayfasının gerçek görselini bulursa JPEG olarak Discord'a ek dosya halinde yükler.

## Özellikler

- 30 dakikada bir GitHub Actions ile haber taraması.
- Hideo Kojima, Kojima Productions, OD, Death Stranding ve Physint odağı.
- İngilizce haber başlıklarını/özetlerini Türkçeye çevirme. Başlık çevrilemezse İngilizce paylaşmak yerine o tur atlanır.
- Google News ara bağlantılarını mümkün olduğunda yayıncının gerçek haber adresine çözümleme.
- RSS medya alanları, Open Graph, Twitter metaverileri, JSON-LD ve makale içindeki görsel etiketlerinden görsel bulma.
- Görseli sunucudan indirip doğrulama, JPEG'e dönüştürme ve Discord'a dosya eki olarak yükleme. Böylece Discord'un doğrudan uzak görsel URL'sini okuyamaması sorunu azaltılır.
- Varsayılan olarak doğrulanabilir gerçek haber görseli bulunmayan haberler paylaşılmaz; sonraki taramalarda yeniden denenir.
- SQLite ile tekrar paylaşımı engelleme. Var olan `news.db` silinmez; tablo şeması gerekiyorsa mevcut kayıtları koruyarak genişletilir.
- Manuel görsel test modu. Gerçek haberlerden görsel arar ve test çalıştırmasında haber geçmişini değiştirmez.
- Kod doğrulaması ve çevrimdışı birim testleri.

> Not: Her yayıncı bot trafiğini engelleyebilir veya görseli dışarıya açmayabilir. Bu durumda kod uydurma görsel kullanmaz; başarısızlığı loglar ve haber görselsiz paylaşılabilir. Test modu da görsel bulamazsa bunu açıkça raporlar.

## Depodaki dosyalar

```text
kojima-news/
├── kojima_news.py
├── requirements.txt
├── README.md
├── .gitignore
├── tests/
│   └── test_bot.py
└── .github/
    └── workflows/
        └── kojima-news.yml
```

## Var olan GitHub deposunu güncelleme

1. ZIP'i bilgisayarına indir ve klasöre çıkart.
2. GitHub'daki `ardaa277gs-ui/kojima-news` deposunu aç.
3. Depodaki dosyaları bu paketteki aynı isimli dosyalarla güncelle. `tests` klasörünü de ekle; `.github/workflows/kojima-news.yml` dosyasını mutlaka güncelle.
4. `news.db` mevcutsa silme veya değiştirme. Bu paket veritabanını içermiyor.
5. GitHub → **Settings → Secrets and variables → Actions** bölümünde mevcut `DISCORD_WEBHOOK_URL` Secret'ının bulunduğunu kontrol et. Yeniden oluşturman gerekmez.
6. Commit changes yap.

GitHub web arayüzü aynı adlı dosyayı kolayca üzerine yazdırmıyorsa dosyayı açıp kalem simgesiyle düzenleyebilir veya eski dosyayı silip paketteki aynı adlı dosyayı yükleyebilirsin. `news.db` dosyasına dokunma.

## Manuel haber testi

1. Depoda **Actions → Kojima News** sayfasını aç.
2. **Run workflow** menüsünü aç.
3. `Discord'a gerçek haber görseliyle test mesajı gönder` seçeneğini işaretle.
4. **Run workflow** butonuna bas.
5. Test, en yeni 40 adaya kadar haber sayfasını ve görsel adreslerini inceler. Görsel bulursa görseli Discord'a dosya eki olarak yollar. Bulamazsa kaç haber sayfasına ve görsel adresine baktığını loglar.

Test modu SQLite haber geçmişini oluşturmaz veya değiştirmez.

## Normal çalışma

- Workflow her 30 dakikada bir çalışır.
- İlk normal çalışmada en fazla 3 yeni haber paylaşılır; daha eski adaylar tekrar tekrar denenmemesi için geçmişe `posted=0` olarak kaydedilir.
- Sonraki çalıştırmalarda her turda en fazla 5 yeni haber gönderilir.
- Haber, Discord'a başarıyla gönderilmeden `news.db` içinde paylaşılmış olarak işaretlenmez.
- `news.db` değişince workflow dosyayı depoya commit eder.

GitHub zamanlayıcısı yoğunlukta tam dakikasında çalışmayabilir. GitHub Actions ayarlarına/hesap limitlerine bağlı kısıtlamalar da geçerlidir.

## Yerelde çalıştırma

Python 3.11 veya 3.12 önerilir.

```bash
python -m pip install -r requirements.txt
python -m compileall -q kojima_news.py tests
python -m unittest discover -s tests -v
```

Normal çalıştırma için `DISCORD_WEBHOOK_URL` ortam değişkeni tanımlanmalıdır. Webhook URL'sini kaynak koda veya herkese açık dosyalara yazma.

## Gizli bilgiler

- Webhook adresi yalnızca GitHub Actions Secret `DISCORD_WEBHOOK_URL` içinde tutulmalıdır.
- Webhook URL'sini Discord'da, GitHub dosyalarında, issue'larda veya sohbetlerde paylaşma.
- Bu depoda `.env` ve yerel sırlar `.gitignore` ile yok sayılır.

## Yapılandırma

| Değişken | Varsayılan | Açıklama |
|---|---:|---|
| `MAX_POSTS_PER_RUN` | `5` | Bir normal çalıştırmada paylaşılacak en fazla haber |
| `FIRST_RUN_LIMIT` | `3` | Boş veritabanında ilk normal çalıştırmada paylaşılacak haber |
| `MAX_AGE_DAYS` | `14` | Daha eski haberler filtrelenir |
| `TEST_IMAGE_SCAN_LIMIT` | `40` | Görsel testinde incelenecek haber adedi |
| `SEND_TEST_MESSAGE` | `false` | `true` olduğunda görsel testini çalıştırır |
| `DRY_RUN` | `0` | `1` olduğunda Discord'a mesaj göndermeden log basar |
| `REQUIRE_IMAGE` | `true` | `true` olduğunda gerçek görseli doğrulanmayan haberleri paylaşmaz |
| `DB_PATH` | `news.db` | SQLite dosyasının yolu |

## Bilinen sınırlar

- Ücretsiz çeviri servisi üçüncü taraf hizmetidir; hız sınırı veya geçici kesinti olabilir. Başlık çevrilemezse İngilizce paylaşım yapılmaz, haber sonraki tur için bekletilir.
- Google News bağlantı çözücüsü (`googlenewsdecoder` 0.2.2), Google'ın belgelenmemiş bir uç noktasını kullanır. Google bu yöntemi değiştirebilir veya hız sınırı uygulayabilir; çözümleme başarısız olursa özgün bağlantı korunur ve diğer kaynaklar çalışmaya devam eder.
- Bazı haber siteleri otomatik istekleri engelleyebilir. RSS görseli yoksa ve sayfa da erişimi kapatıyorsa görsel bulunamayabilir.
- Bot yalnızca RSS'te yayımlanan veya Google News RSS tarafından indekslenen haberleri bulabilir; her sosyal medya gönderisini anında algılayacağı garanti edilmez.
- Kaynaklarda erişilebilir görsel bulunmazsa uydurma/konuyla ilgisiz görsel eklenmez; `REQUIRE_IMAGE=true` varsayılanı nedeniyle haber o tur paylaşılmaz ve tekrar denenir.
