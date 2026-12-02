#!/usr/bin/env python3
"""Kojima News - Hideo Kojima haberlerini RSS'ten toplayıp Discord'a Türkçe paylaşır.

Ortam değişkenleri:
  DISCORD_WEBHOOK_URL  (zorunlu) Discord webhook adresi
  DB_PATH              SQLite dosyası (varsayılan: news.db)
  MAX_POSTS_PER_RUN    Bir çalışmada en fazla kaç haber (varsayılan: 8)
  FIRST_RUN_LIMIT      İlk çalışmada paylaşılacak haber sayısı (varsayılan: 3)
  MAX_AGE_DAYS         Bu günden eski haberleri yoksay (varsayılan: 7)
  DRY_RUN=1            Discord'a göndermeden ekrana yazdır (test için)
"""
import hashlib
import html
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, quote_plus, urlencode, urlparse, urlunparse

import feedparser
import requests

try:
    from deep_translator import GoogleTranslator
except ImportError:  # çeviri olmadan da çalışsın
    GoogleTranslator = None

WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
DB_PATH = os.environ.get("DB_PATH", "news.db")
MAX_POSTS = int(os.environ.get("MAX_POSTS_PER_RUN", "8"))
FIRST_RUN_LIMIT = int(os.environ.get("FIRST_RUN_LIMIT", "3"))
MAX_AGE_DAYS = int(os.environ.get("MAX_AGE_DAYS", "7"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"
SEND_TEST_MESSAGE = os.environ.get("SEND_TEST_MESSAGE", "false").strip().lower() in {"1", "true", "yes"}

UA = {"User-Agent": "Mozilla/5.0 (compatible; KojimaNewsBot/1.0)"}
EMBED_COLOR = 0xE60012


def google_news(query, lang="en-US", country="US"):
    lang_code = lang.split("-")[0]
    q = quote_plus(f"{query} when:7d")
    return (
        f"https://news.google.com/rss/search?q={q}"
        f"&hl={lang}&gl={country}&ceid={country}:{lang_code}"
    )


# (ad, url, filtre_gerekli_mi)  -> genel akışlar anahtar kelimeyle süzülür
FEEDS = [
    ("Google News: Hideo Kojima", google_news('"Hideo Kojima"'), False),
    ("Google News: Death Stranding", google_news('"Death Stranding"'), False),
    ("Google News: OD", google_news('"Kojima" "OD" Xbox'), False),
    ("Google News: Physint", google_news('"Physint" Kojima'), False),
    ("Google News: Kojima Productions", google_news('"Kojima Productions"'), False),
    ("Google News TR: Kojima", google_news('"Hideo Kojima"', "tr", "TR"), False),
    ("Gematsu", "https://www.gematsu.com/feed", True),
    ("Eurogamer", "https://www.eurogamer.net/feed", True),
    ("VGC", "https://www.videogameschronicle.com/feed/", True),
    ("IGN", "https://feeds.ign.com/ign/all", True),
]

KEYWORDS_CI = re.compile(r"kojima|death stranding|physint|hideo", re.I)
KEYWORDS_CS = re.compile(r"\bOD\b")  # büyük harfli "OD" oyunu


# ---------------------------------------------------------------- yardımcılar
def clean_html(raw):
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def canonical_link(url):
    p = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(p.query)
         if not k.lower().startswith(("utm_", "fbclid", "gclid"))]
    return urlunparse((p.scheme, p.netloc.lower(), p.path.rstrip("/"), "", urlencode(q), ""))


def title_key(title, source=""):
    t = title
    if source and t.endswith(f" - {source}"):
        t = t[: -len(source) - 3]
    t = re.sub(r"\s+-\s+[^-]{2,40}$", "", t) if " - " in t else t  # "Başlık - Site"
    return hashlib.sha1(re.sub(r"[^a-z0-9ğüşıöçİ]+", "", t.lower()).encode()).hexdigest()


def link_id(url):
    return hashlib.sha1(canonical_link(url).encode()).hexdigest()


def entry_datetime(entry):
    for key in ("published_parsed", "updated_parsed"):
        st = entry.get(key)
        if st:
            return datetime(*st[:6], tzinfo=timezone.utc)
    return None


def translate(text):
    """Metni Türkçeye çevirir. Çeviri başarısızsa İngilizce metni kullanmaz."""
    if not text:
        return ""
    if GoogleTranslator is None:
        print("  ! deep-translator kurulu değil; Türkçe çeviri yapılamadı.", file=sys.stderr)
        return ""
    try:
        out = GoogleTranslator(source="auto", target="tr").translate(text[:4500])
        if out and out.strip():
            return out.strip()
        print("  ! Türkçe çeviri servisi boş yanıt verdi; haber Türkçe kalması için atlandı.", file=sys.stderr)
        return ""
    except Exception as e:
        print(f"  ! Türkçe çeviri hatası: {e}", file=sys.stderr)
        return ""


def make_summary(entry, is_google):
    """Kısa (en fazla ~280 karakter) özet. Google News'te açıklama işe yaramaz."""
    if is_google:
        return ""
    text = clean_html(entry.get("summary", ""))
    text = re.sub(r"The post .*? appeared first on .*$", "", text).strip()
    text = re.sub(r"\s*(\[…\]|\[\.\.\.\]|…|\.\.\.)\s*$", "", text)
    out = ""
    for s in re.split(r"(?<=[.!?])\s+", text):
        if len(out) + len(s) > 280:
            break
        out += (" " if out else "") + s
    return out or text[:280]


def find_image(entry, link, is_google):
    """RSS görselini bulur; yoksa haber sayfasındaki OG/Twitter görselini dener."""
    # 1) RSS'in kendi medya alanları
    for key in ("media_content", "media_thumbnail"):
        for media in entry.get(key, []) or []:
            image_url = media.get("url")
            media_type = str(media.get("type", ""))
            if image_url and (not media_type or media_type.startswith("image")):
                return image_url

    for enclosure in entry.get("enclosures", []) or []:
        image_url = enclosure.get("href") or enclosure.get("url")
        if image_url and str(enclosure.get("type", "")).startswith("image"):
            return image_url

    # 2) RSS açıklamasının içindeki img etiketi
    blob = entry.get("summary", "") + " ".join(
        content.get("value", "") for content in entry.get("content", []) or []
    )
    match = re.search(r'<img[^>]+src=["\']([^"\']+)', blob, re.I)
    if match and match.group(1).startswith(("http://", "https://", "//")):
        from urllib.parse import urljoin
        return urljoin(link, html.unescape(match.group(1)))

    # 3) Haber sayfasının Open Graph / Twitter görseli.
    # Google News bağlantıları da denenir; mümkünse haberin asıl sayfasına yönelir.
    try:
        response = requests.get(link, headers=UA, timeout=12, allow_redirects=True)
        response.raise_for_status()
        page = response.text[:300000]
        from urllib.parse import urljoin

        for tag in re.findall(r'<meta\b[^>]*>', page, re.I):
            attrs = dict(
                (name.lower(), html.unescape(value))
                for name, value in re.findall(
                    r"([\w:-]+)\s*=\s*['\"]([^'\"]*)['\"]", tag, re.I
                )
            )
            image_key = (attrs.get("property") or attrs.get("name") or "").lower()
            if image_key in (
                "og:image", "og:image:url", "og:image:secure_url",
                "twitter:image", "twitter:image:src"
            ):
                image_url = attrs.get("content", "").strip()
                if image_url:
                    image_url = urljoin(response.url, image_url)
                    if image_url.startswith(("http://", "https://")):
                        return image_url
    except Exception as error:
        print(f"  ! Haber görseli alınamadı: {error}", file=sys.stderr)

    return None


# --------------------------------------------------------------------- veritabanı
def open_db():
    db = sqlite3.connect(DB_PATH)
    db.execute(
        """CREATE TABLE IF NOT EXISTS seen (
               id TEXT PRIMARY KEY,
               title_key TEXT,
               title TEXT,
               link TEXT,
               source TEXT,
               published TEXT,
               posted INTEGER DEFAULT 1,
               created_at TEXT DEFAULT CURRENT_TIMESTAMP)"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_title_key ON seen(title_key)")
    db.commit()
    return db


def is_seen(db, item):
    row = db.execute(
        "SELECT 1 FROM seen WHERE id=? OR title_key=? LIMIT 1", (item["id"], item["tkey"])
    ).fetchone()
    return row is not None


def mark_seen(db, item, posted):
    db.execute(
        "INSERT OR IGNORE INTO seen (id,title_key,title,link,source,published,posted) "
        "VALUES (?,?,?,?,?,?,?)",
        (item["id"], item["tkey"], item["title"], item["link"], item["source"],
         item["published"].isoformat() if item["published"] else None, int(posted)),
    )
    db.commit()


# ----------------------------------------------------------------------- toplama
def collect():
    items, batch_seen = [], set()
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=MAX_AGE_DAYS)

    for feed_name, url, needs_filter in FEEDS:
        try:
            resp = requests.get(url, headers=UA, timeout=20)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
        except Exception as e:
            print(f"! {feed_name} alınamadı: {e}", file=sys.stderr)
            continue

        is_google = "news.google.com" in url
        count = 0
        for e in parsed.entries:
            title = clean_html(e.get("title", ""))
            link = e.get("link", "")
            if not title or not link:
                continue
            if needs_filter:
                hay = title + " " + clean_html(e.get("summary", ""))
                if not (KEYWORDS_CI.search(hay) or KEYWORDS_CS.search(title)):
                    continue
            published = entry_datetime(e) or now
            if published < cutoff:
                continue

            source = feed_name
            if is_google:
                src = e.get("source")
                source = (src.get("title") if src else None) or feed_name
            item = {
                "id": link_id(link),
                "tkey": title_key(title, source),
                "title": title,
                "link": link,
                "source": source,
                "published": min(published, now),
                "entry": e,
                "is_google": is_google,
            }
            if item["id"] in batch_seen or item["tkey"] in batch_seen:
                continue
            batch_seen.update((item["id"], item["tkey"]))
            items.append(item)
            count += 1
        print(f"- {feed_name}: {count} aday")
    return items


# ----------------------------------------------------------------------- Discord
def build_embed(item):
    title_clean = item["title"]
    if item["is_google"]:  # "Başlık - Site" sonekini at
        title_clean = re.sub(rf"\s+-\s+{re.escape(item['source'])}$", "", title_clean)

    title_tr = translate(title_clean)
    if not title_tr:
        print("  ! Başlık Türkçeye çevrilemedi; İngilizce paylaşmamak için haber atlandı.", file=sys.stderr)
        return None

    summary = make_summary(item["entry"], item["is_google"])
    summary_tr = translate(summary) if summary else ""
    if not summary_tr:
        summary_tr = "Özet Türkçeye çevrilemedi. Ayrıntılar için kaynak haberi açın."

    embed = {
        "title": title_tr[:250],
        "url": item["link"],
        "description": summary_tr[:600],
        "color": EMBED_COLOR,
        "timestamp": item["published"].isoformat(),
        "fields": [{"name": "Kaynak", "value": f"[{item['source']}]({item['link']})", "inline": True}],
        "footer": {"text": "Kojima News"},
    }
    image = find_image(item["entry"], item["link"], item["is_google"])
    if image:
        embed["image"] = {"url": image}
    return embed


def send_discord(embed):
    if DRY_RUN:
        print("  [DRY_RUN]", embed["title"], "|", embed["url"])
        return True
    payload = {"username": "Kojima News", "embeds": [embed]}
    for _ in range(4):
        try:
            r = requests.post(WEBHOOK, json=payload, timeout=20)
        except requests.RequestException as e:
            print(f"  ! Discord bağlantı hatası: {e}", file=sys.stderr)
            time.sleep(3)
            continue
        if r.status_code == 429:
            wait = float(r.json().get("retry_after", 2)) if r.content else 2
            time.sleep(wait + 0.5)
            continue
        if r.status_code in (200, 204):
            return True
        if "image" in embed and r.status_code == 400:  # görsel sorunluysa görselsiz dene
            payload["embeds"][0].pop("image", None)
            continue
        print(f"  ! Discord hata {r.status_code}: {r.text[:200]}", file=sys.stderr)
        return False
    return False


def send_test_message():
    """Webhook ve görsel alma işlevini, haber geçmişine dokunmadan test eder."""
    print("=== TEST MODU: Discord'a görselli örnek paylaşım hazırlanıyor ===")
    candidates = collect()
    candidates.sort(key=lambda item: item["published"], reverse=True)

    chosen_item = None
    chosen_image = None
    checked = 0

    # Test sırasında çeviri servisine bağlı kalma: doğrudan haber görsellerini ara.
    # Böylece çeviri servisi geçici olarak çalışmasa bile görsel testi yapılabilir.
    for item in candidates[:15]:
        checked += 1
        image = find_image(item["entry"], item["link"], item["is_google"])
        if image:
            chosen_item = item
            chosen_image = image
            break

    if chosen_item:
        source = chosen_item["source"] or "Haber kaynağı"
        embed = {
            "title": "🧪 Kojima News | Görsel testi",
            "url": chosen_item["link"],
            "description": (
                "Bu test, gerçek bir haber sayfasından görsel alınıp Discord'da "
                "gösterilebildiğini kontrol eder. Bu bir haber duyurusu değildir."
            ),
            "color": EMBED_COLOR,
            "timestamp": chosen_item["published"].isoformat(),
            "fields": [
                {"name": "Kaynak", "value": f"[{source}]({chosen_item['link']})", "inline": True},
                {"name": "Görsel testi", "value": "Başarılı: haber görseli bulundu.", "inline": True},
            ],
            "image": {"url": chosen_image},
            "footer": {"text": "Kojima News • TEST MESAJI"},
        }
    else:
        embed = {
            "title": "🧪 Kojima News | Görsel testi",
            "description": (
                f"Webhook bağlantısı çalışıyor. {len(candidates)} haber adayı bulundu; "
                f"en yeni {checked} haberin sayfasından görsel alınamadı. "
                "Görsel bulma adımını ayrıca incelememiz gerekiyor."
            ),
            "color": EMBED_COLOR,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {"text": "Kojima News • TEST MESAJI"},
        }

    if send_discord(embed):
        if chosen_image:
            print(f"✓ Test mesajı görselle Discord'a gönderildi. Kaynak: {chosen_item['source']}")
        else:
            print("✓ Test mesajı Discord'a gönderildi; görsel bulunamadı.")
    else:
        raise SystemExit("HATA: Test mesajı Discord'a gönderilemedi. Webhook ve Actions kayıtlarını kontrol et.")


# --------------------------------------------------------------------------- ana
def main():
    if not WEBHOOK and not DRY_RUN:
        sys.exit("HATA: DISCORD_WEBHOOK_URL ortam değişkeni tanımlı değil.")

    if SEND_TEST_MESSAGE:
        send_test_message()
        return

    db = open_db()
    first_run = db.execute("SELECT COUNT(*) FROM seen").fetchone()[0] == 0

    new_items = [i for i in collect() if not is_seen(db, i)]
    new_items.sort(key=lambda i: i["published"])  # eskiden yeniye
    print(f"Yeni haber: {len(new_items)} (ilk çalışma: {first_run})")

    if first_run and len(new_items) > FIRST_RUN_LIMIT:
        # kanalı sel altında bırakma: eskileri sessizce "görüldü" say
        for item in new_items[:-FIRST_RUN_LIMIT] if FIRST_RUN_LIMIT else new_items:
            mark_seen(db, item, posted=False)
        new_items = new_items[-FIRST_RUN_LIMIT:] if FIRST_RUN_LIMIT else []

    posted = 0
    for item in new_items[:MAX_POSTS]:
        embed = build_embed(item)
        if embed is None:
            # İngilizce başlık paylaşmamak için haber sonraki taramada yeniden denenir.
            continue
        if send_discord(embed):
            mark_seen(db, item, posted=True)
            posted += 1
            print(f"  ✓ {item['title'][:80]}")
            time.sleep(1.5)
        else:
            print(f"  ✗ gönderilemedi, sonraki çalışmada denenecek: {item['title'][:60]}")
    print(f"Paylaşılan: {posted}")
    db.close()


if __name__ == "__main__":
    main()
