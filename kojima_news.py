#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kojima News: Kojima evreni haberlerini Türkçe Discord Embed olarak paylaşır.

Gerekli ortam değişkeni:
  DISCORD_WEBHOOK_URL       Discord webhook URL'si (GitHub Secret olarak saklayın)

İsteğe bağlı ortam değişkenleri:
  DB_PATH                  SQLite yolu (varsayılan: news.db)
  MAX_POSTS_PER_RUN        Çalıştırma başına en fazla haber (varsayılan: 5)
  FIRST_RUN_LIMIT          İlk normal çalıştırmada paylaşılacak haber (varsayılan: 3)
  MAX_AGE_DAYS             En fazla haber yaşı (varsayılan: 14)
  SEND_TEST_MESSAGE        true/1 ise görsel testi gönderir; veritabanını değiştirmez
  TEST_IMAGE_SCAN_LIMIT    Görsel testinde incelenecek haber sayısı (varsayılan: 40)
  DRY_RUN                  1 ise Discord'a göndermeden çalışır
"""
from __future__ import annotations

import hashlib
import html
import io
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, quote_plus, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageOps, UnidentifiedImageError

try:
    from deep_translator import GoogleTranslator
except ImportError:  # testlerde veya yerel ortamda eksik olabilir
    GoogleTranslator = None

try:
    from googlenewsdecoder import gnewsdecoder
except ImportError:  # Google News çözücüsü yoksa diğer kaynaklar çalışmaya devam eder
    gnewsdecoder = None

BOT_NAME = "Kojima News"
WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
DB_PATH = os.environ.get("DB_PATH", "news.db")
MAX_POSTS = max(1, int(os.environ.get("MAX_POSTS_PER_RUN", "5")))
FIRST_RUN_LIMIT = max(0, int(os.environ.get("FIRST_RUN_LIMIT", "3")))
MAX_AGE_DAYS = max(1, int(os.environ.get("MAX_AGE_DAYS", "14")))
TEST_IMAGE_SCAN_LIMIT = max(1, int(os.environ.get("TEST_IMAGE_SCAN_LIMIT", "40")))
SEND_TEST_MESSAGE = os.environ.get("SEND_TEST_MESSAGE", "false").strip().lower() in {"1", "true", "yes"}
DRY_RUN = os.environ.get("DRY_RUN", "").strip() == "1"
REQUIRE_IMAGE = os.environ.get("REQUIRE_IMAGE", "true").strip().lower() in {"1", "true", "yes"}

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 KojimaNewsBot/2.0"
)
REQUEST_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.8,tr;q=0.7",
}
EMBED_COLOR = 0xE60012
MAX_IMAGE_DOWNLOAD = 8 * 1024 * 1024
DISCORD_IMAGE_TARGET = 7 * 1024 * 1024
MIN_IMAGE_WIDTH = 400
MIN_IMAGE_HEIGHT = 200
ARTICLE_TIMEOUT = (5, 10)
IMAGE_TIMEOUT = (5, 10)


def google_news(query: str, lang: str = "en-US", country: str = "US") -> str:
    lang_code = lang.split("-")[0]
    q = quote_plus(f"{query} when:{MAX_AGE_DAYS}d")
    return (
        "https://news.google.com/rss/search?q=" + q
        + f"&hl={lang}&gl={country}&ceid={country}:{lang_code}"
    )


# Google News sorgularına ek olarak birkaç yayıncının genel RSS akışı taranır.
# Genel akışlar aşağıda Kojima anahtar kelimeleriyle süzülür.
FEEDS: list[tuple[str, str, str]] = [
    ("Google News: Hideo Kojima", google_news('"Hideo Kojima"'), "google"),
    ("Google News: Kojima Productions", google_news('"Kojima Productions"'), "google"),
    ("Google News: Death Stranding", google_news('"Death Stranding" Kojima'), "google"),
    ("Google News: OD", google_news('OD Kojima horror game'), "od"),
    ("Google News: Physint", google_news('Physint Kojima'), "google"),
    ("Google News: Kojima Xbox", google_news('Kojima Xbox game'), "google"),
    ("Google News TR: Kojima", google_news('"Hideo Kojima"', "tr-TR", "TR"), "google"),
    ("Google News: Kojima Productions resmi", google_news('site:kojimaproductions.jp Kojima'), "google"),
    ("Gematsu", "https://www.gematsu.com/feed", "publisher"),
    ("VGC", "https://www.videogameschronicle.com/feed/", "publisher"),
    ("IGN", "https://feeds.ign.com/ign/all", "publisher"),
]

KOJIMA_TERMS = re.compile(
    r"hideo\s+kojima|kojima|death\s*stranding|physint|kojima\s+productions",
    re.IGNORECASE,
)
OD_CONTEXT_TERMS = re.compile(r"kojima|hideo|xbox", re.IGNORECASE)
TRACKING_KEYS = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid")
BAD_IMAGE_WORDS = re.compile(r"logo|avatar|favicon|sprite|icon|badge|pixel|tracking|adsystem", re.I)


@dataclass
class ImageAsset:
    data: bytes
    filename: str
    width: int
    height: int


@dataclass
class ArticlePage:
    final_url: str
    description: str
    image_urls: list[str]
    page_error: str = ""


def clean_html(raw: Any) -> str:
    if raw is None:
        return ""
    soup = BeautifulSoup(str(raw), "html.parser")
    return re.sub(r"\s+", " ", html.unescape(soup.get_text(" ", strip=True))).strip()


def canonical_link(url: str) -> str:
    if not url:
        return ""
    p = urlparse(url.strip())
    query = [
        (key, value) for key, value in parse_qsl(p.query, keep_blank_values=True)
        if not key.lower().startswith(TRACKING_KEYS)
    ]
    return urlunparse((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), "", urlencode(query), ""))


def normalized_title(title: str) -> str:
    text = unicodedata.normalize("NFKC", title or "").casefold()
    text = re.sub(r"\s+[|–—-]\s+[^|–—-]{2,50}$", "", text)
    text = re.sub(r"[^\wğüşıöç]+", "", text, flags=re.UNICODE)
    return text


def title_key(title: str, source: str = "") -> str:
    value = title or ""
    if source:
        value = re.sub(rf"\s+[-|–—]\s+{re.escape(source)}\s*$", "", value, flags=re.I)
    return hashlib.sha1(normalized_title(value).encode("utf-8")).hexdigest()


def link_id(url: str) -> str:
    return hashlib.sha1(canonical_link(url).encode("utf-8")).hexdigest()


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].split(":")[-1].lower()


def _child_text(node: ET.Element, names: set[str]) -> str:
    for child in list(node):
        if _local_name(child.tag) in names:
            return "".join(child.itertext()).strip()
    return ""


def parse_feed(xml_bytes: bytes) -> list[dict[str, Any]]:
    """RSS 2.0 ve Atom akışlarını standart kütüphaneyle parse eder."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"RSS/XML ayrıştırılamadı: {exc}") from exc

    nodes = [node for node in root.iter() if _local_name(node.tag) in {"item", "entry"}]
    items: list[dict[str, Any]] = []
    for node in nodes:
        values: dict[str, Any] = {
            "title": _child_text(node, {"title"}),
            "link": "",
            "summary": _child_text(node, {"summary", "description", "encoded"}),
            "published": parse_datetime(
                _child_text(node, {"pubdate", "published", "updated", "date", "issued"})
            ),
            "source": "",
            "source_url": "",
            "media_content": [],
            "media_thumbnail": [],
            "enclosures": [],
            "content": [],
        }
        for child in node.iter():
            name = _local_name(child.tag)
            attrs = {str(k).lower(): str(v) for k, v in child.attrib.items()}
            if name == "link":
                href = attrs.get("href")
                rel = attrs.get("rel", "alternate")
                if href and rel in {"alternate", ""} and not values["link"]:
                    values["link"] = href
                elif not href and child.text and not values["link"]:
                    values["link"] = child.text.strip()
            elif name == "source":
                values["source"] = "".join(child.itertext()).strip() or attrs.get("title", "")
                values["source_url"] = attrs.get("url", "")
            elif name == "content":
                if attrs.get("url"):
                    values["media_content"].append({"url": attrs["url"], "type": attrs.get("type", "")})
                elif child.text and _local_name(child.tag) == "content":
                    values["content"].append({"value": child.text})
            elif name == "thumbnail" and attrs.get("url"):
                values["media_thumbnail"].append({"url": attrs["url"], "type": attrs.get("type", "")})
            elif name == "enclosure" or (name == "link" and attrs.get("rel") == "enclosure"):
                values["enclosures"].append({
                    "href": attrs.get("url", attrs.get("href", "")),
                    "type": attrs.get("type", ""),
                })
        if values["link"] and values["title"]:
            items.append(values)
    return items


def is_relevant(title: str, summary: str, feed_kind: str = "publisher") -> bool:
    text = f"{title} {summary}"
    if feed_kind == "od":
        return bool(re.search(r"\bod\b", text, re.I) and OD_CONTEXT_TERMS.search(text))
    return bool(KOJIMA_TERMS.search(text))


def resolve_google_links(items: list[dict[str, Any]]) -> int:
    """Google News'in ara bağlantılarını topluca yayıncı adreslerine çevirmeyi dener.

    Çözücü Google'ın belgelenmemiş dahili uç noktasını kullandığı için zamanla
    bozulabilir veya hız sınırına takılabilir. Başarısızlıkta özgün URL korunur.
    """
    google_items = [
        item for item in items
        if item.get("is_google") and "news.google.com" in urlparse(item.get("link", "")).netloc.lower()
        and not item.get("google_resolved")
    ]
    if not google_items:
        return 0
    if gnewsdecoder is None:
        print("! googlenewsdecoder kurulu değil; Google News ara bağlantıları çözülemedi.", file=sys.stderr)
        return 0

    urls = [item["link"] for item in google_items]
    try:
        # Paket liste alabiliyor: tek toplu çözümleme isteği, tek tek çağırmaktan daha az yük.
        results = gnewsdecoder(urls, interval=0.35, timeout=12.0)
    except Exception as exc:
        print(f"! Google News bağlantı çözümleme başarısız: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0

    decoded_count = 0
    if isinstance(results, dict) and "success" in results:
        results = [results]
    if isinstance(results, dict):
        result_list = [
            {"success": bool(results.get(url)), "decoded_url": results.get(url)}
            for url in urls
        ]
    elif isinstance(results, list):
        result_list = results
    else:
        print("! Google News çözücüsü beklenmeyen yanıt verdi; özgün bağlantılar korunuyor.", file=sys.stderr)
        return 0

    for item, result in zip(google_items, result_list):
        if not isinstance(result, dict) or not result.get("success"):
            message = result.get("message", "çözüm bulunamadı") if isinstance(result, dict) else "geçersiz yanıt"
            print(f"  ! Google News bağlantısı çözülemedi: {message}")
            continue
        decoded_url = str(result.get("decoded_url", "")).strip()
        parsed = urlparse(decoded_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            print("  ! Google News çözücüsü geçersiz bir adres döndürdü; özgün bağlantı korundu.")
            continue
        if parsed.netloc.lower().endswith("news.google.com"):
            print("  ! Google News bağlantısı hâlâ Google alan adında; özgün bağlantı korundu.")
            continue
        item["google_url"] = item["link"]
        item["link"] = decoded_url
        item["id"] = link_id(decoded_url)
        item["google_resolved"] = True
        decoded_count += 1
        print(f"  ✓ Google News → yayıncı adresi: {parsed.netloc}")
    print(f"Google News bağlantıları: {decoded_count}/{len(google_items)} çözüldü")
    return decoded_count


def deduplicate_resolved(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Google linkleri çözüldükten sonra aynı yayıncı URL'sini tekilleştirir."""
    output: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_titles: set[str] = set()
    for item in items:
        if item["id"] in seen_ids or item["tkey"] in seen_titles:
            continue
        seen_ids.add(item["id"])
        seen_titles.add(item["tkey"])
        output.append(item)
    return output


def translate_to_turkish(text: str, retries: int = 2) -> str:
    text = clean_html(text)
    if not text:
        return ""
    if GoogleTranslator is None:
        print("! deep-translator kurulu değil; çeviri yapılamadı.", file=sys.stderr)
        return ""
    # Deep-translator/Google ücretsiz arayüzüdür; kota veya ağ hatası olursa İngilizce paylaşma.
    for attempt in range(retries + 1):
        try:
            translated = GoogleTranslator(source="auto", target="tr").translate(text[:4500])
            if translated and translated.strip():
                return clean_html(translated)
            print("! Çeviri servisi boş yanıt verdi.", file=sys.stderr)
        except Exception as exc:  # servis geçici olarak erişilemiyor olabilir
            print(f"! Türkçe çeviri denemesi {attempt + 1}/{retries + 1} başarısız: {exc}", file=sys.stderr)
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    return ""


def rss_image_candidates(entry: dict[str, Any], article_url: str) -> list[str]:
    candidates: list[str] = []
    for field in ("media_content", "media_thumbnail"):
        for media in entry.get(field, []) or []:
            url = media.get("url", "")
            media_type = str(media.get("type", "")).lower()
            if url and (not media_type or media_type.startswith("image")):
                candidates.append(urljoin(article_url, html.unescape(url)))
    for enclosure in entry.get("enclosures", []) or []:
        url = enclosure.get("href") or enclosure.get("url") or ""
        if url and str(enclosure.get("type", "")).lower().startswith("image"):
            candidates.append(urljoin(article_url, html.unescape(url)))
    blobs = [entry.get("summary", "")]
    blobs.extend(x.get("value", "") for x in entry.get("content", []) or [])
    for blob in blobs:
        soup = BeautifulSoup(str(blob), "html.parser")
        for image in soup.find_all("img"):
            for attr in ("src", "data-src", "data-original", "data-lazy-src"):
                url = image.get(attr)
                if url:
                    candidates.append(urljoin(article_url, html.unescape(url)))
            srcset = image.get("srcset") or image.get("data-srcset")
            if srcset:
                candidates.extend(_srcset_urls(srcset, article_url))
    return _unique_urls(candidates)


def _srcset_urls(srcset: str, base_url: str) -> list[str]:
    choices: list[tuple[int, str]] = []
    for part in (srcset or "").split(","):
        bits = part.strip().split()
        if not bits:
            continue
        score = 0
        if len(bits) > 1:
            match = re.match(r"(\d+)(w|x)", bits[1])
            if match:
                score = int(match.group(1))
        choices.append((score, urljoin(base_url, bits[0])))
    return [url for _, url in sorted(choices, key=lambda x: x[0], reverse=True)]


def _unique_urls(urls: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in urls:
        url = html.unescape((raw or "").strip())
        if url.startswith("//"):
            url = "https:" + url
        if not url.startswith(("https://", "http://")):
            continue
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _jsonld_image_values(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, str) and value.startswith(("http://", "https://", "/")):
        found.append(value)
    elif isinstance(value, list):
        for part in value:
            found.extend(_jsonld_image_values(part))
    elif isinstance(value, dict):
        for key in ("url", "contentUrl", "thumbnailUrl"):
            if key in value:
                found.extend(_jsonld_image_values(value[key]))
    return found


def inspect_article(item: dict[str, Any]) -> ArticlePage:
    """Haber sayfasından açıklama ve gerçek görsel adaylarını çıkarır."""
    article_url = item["link"]
    candidates = rss_image_candidates(item["entry"], article_url)
    description = clean_html(item["entry"].get("summary", ""))
    page_error = ""
    try:
        response = requests.get(article_url, headers=REQUEST_HEADERS, timeout=ARTICLE_TIMEOUT, allow_redirects=True)
        response.raise_for_status()
        final_url = response.url or article_url
        content_type = response.headers.get("content-type", "").lower()
        if "html" not in content_type and response.text[:100].lstrip().startswith(("<", "<!")) is False:
            return ArticlePage(final_url, description, candidates, "Haber sayfası HTML döndürmedi")
        page = response.text[:1_000_000]
        soup = BeautifulSoup(page, "html.parser")

        # Meta açıklaması; önce Open Graph/Twitter, sonra klasik description.
        for selector in (
            'meta[property="og:description"]', 'meta[name="twitter:description"]',
            'meta[name="description"]',
        ):
            tag = soup.select_one(selector)
            if tag and tag.get("content"):
                description = clean_html(tag.get("content"))
                if description:
                    break

        # Görsel adayları: og:image / twitter:image önceliklidir.
        meta_candidates: list[str] = []
        for tag in soup.find_all("meta"):
            key = (tag.get("property") or tag.get("name") or "").lower()
            if key in {"og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"}:
                content = tag.get("content") or tag.get("value")
                if content:
                    meta_candidates.append(urljoin(final_url, content.strip()))

        jsonld_candidates: list[str] = []
        for script in soup.find_all("script", attrs={"type": re.compile("ld\\+json", re.I)}):
            try:
                data = json.loads(script.string or script.get_text() or "null")
            except (json.JSONDecodeError, TypeError):
                continue
            stack = [data]
            while stack:
                part = stack.pop()
                if isinstance(part, dict):
                    if "image" in part:
                        jsonld_candidates.extend(_jsonld_image_values(part["image"]))
                    if "thumbnailUrl" in part:
                        jsonld_candidates.extend(_jsonld_image_values(part["thumbnailUrl"]))
                    if not description and isinstance(part.get("description"), str):
                        description = clean_html(part["description"])
                    stack.extend(v for v in part.values() if isinstance(v, (dict, list)))
                elif isinstance(part, list):
                    stack.extend(part)

        body_candidates: list[str] = []
        container = soup.find("article") or soup.find("main") or soup.body or soup
        for img in container.find_all("img"):
            alt = (img.get("alt") or "").strip()
            raw_path = " ".join([img.get("src", ""), img.get("data-src", ""), alt])
            if BAD_IMAGE_WORDS.search(raw_path):
                continue
            width = img.get("width")
            height = img.get("height")
            try:
                if width and int(re.sub(r"\D", "", str(width)) or 0) < 180:
                    continue
                if height and int(re.sub(r"\D", "", str(height)) or 0) < 90:
                    continue
            except ValueError:
                pass
            for attr in ("data-src", "data-lazy-src", "data-original", "src"):
                value = img.get(attr)
                if value:
                    body_candidates.append(urljoin(final_url, value))
            srcset = img.get("srcset") or img.get("data-srcset")
            if srcset:
                body_candidates.extend(_srcset_urls(srcset, final_url))

        # Google News URL'si yönlendirme yapmazsa sayfadaki yayıncı linklerini dene.
        if urlparse(final_url).netloc.lower().endswith("news.google.com"):
            for anchor in soup.find_all("a", href=True):
                external = urljoin(final_url, anchor["href"])
                host = urlparse(external).netloc.lower()
                if host and not (host.endswith("google.com") or host.endswith("googleusercontent.com") or host.endswith("gstatic.com")):
                    body_candidates.append(external)

        jsonld_candidates = [urljoin(final_url, candidate) for candidate in jsonld_candidates]
        candidates = _unique_urls(meta_candidates + jsonld_candidates + body_candidates + candidates)
        return ArticlePage(final_url, description, candidates[:30], "")
    except requests.RequestException as exc:
        page_error = f"Haber sayfasına erişilemedi: {type(exc).__name__}: {exc}"
        print(f"  ! {page_error}", file=sys.stderr)
        return ArticlePage(article_url, description, candidates, page_error)
    except Exception as exc:
        page_error = f"Haber sayfası incelenemedi: {type(exc).__name__}: {exc}"
        print(f"  ! {page_error}", file=sys.stderr)
        return ArticlePage(article_url, description, candidates, page_error)


def download_image(url: str) -> ImageAsset | None:
    """Uzak görseli indirir, doğrular ve Discord'a uygun JPEG'e dönüştürür."""
    if BAD_IMAGE_WORDS.search(urlparse(url).path):
        return None
    try:
        response = requests.get(url, headers=REQUEST_HEADERS, timeout=IMAGE_TIMEOUT, allow_redirects=True, stream=True)
        response.raise_for_status()
        declared = response.headers.get("content-length")
        if declared and int(declared) > MAX_IMAGE_DOWNLOAD:
            print(f"  ! Görsel çok büyük, atlandı: {url[:140]}")
            return None
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_IMAGE_DOWNLOAD:
                print(f"  ! Görsel indirme sınırını aştı, atlandı: {url[:140]}")
                return None
            chunks.append(chunk)
        raw = b"".join(chunks)
        if not raw:
            return None
        Image.MAX_IMAGE_PIXELS = 40_000_000
        with Image.open(io.BytesIO(raw)) as source:
            source.verify()
        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            width, height = image.size
            if width < MIN_IMAGE_WIDTH or height < MIN_IMAGE_HEIGHT:
                print(f"  ! Görsel çözünürlüğü küçük ({width}x{height}), atlandı.")
                return None
            ratio = width / max(height, 1)
            if ratio > 3.8 or ratio < 0.5:
                print(f"  ! Görsel oranı uygun değil ({width}x{height}), atlandı.")
                return None
            image.thumbnail((1600, 1000), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            quality = 88
            image.save(output, format="JPEG", quality=quality, optimize=True, progressive=True)
            while output.tell() > DISCORD_IMAGE_TARGET and quality > 68:
                quality -= 6
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=quality, optimize=True, progressive=True)
            data = output.getvalue()
            if len(data) > DISCORD_IMAGE_TARGET:
                image.thumbnail((1200, 750), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=70, optimize=True)
                data = output.getvalue()
            if len(data) > DISCORD_IMAGE_TARGET:
                return None
            return ImageAsset(data=data, filename="kojima-news-image.jpg", width=image.width, height=image.height)
    except (requests.RequestException, UnidentifiedImageError, OSError, ValueError) as exc:
        print(f"  ! Görsel kullanılamadı ({type(exc).__name__}): {url[:160]}", file=sys.stderr)
        return None


def get_item_image(item: dict[str, Any], page: ArticlePage | None = None) -> tuple[ImageAsset | None, ArticlePage]:
    page = page or inspect_article(item)
    for image_url in page.image_urls:
        asset = download_image(image_url)
        if asset:
            return asset, page
    return None, page


def category_for(item: dict[str, Any]) -> str:
    text = f"{item.get('title', '')} {item.get('source', '')}".casefold()
    if "physint" in text:
        return "Physint"
    if re.search(r"\bod\b", text):
        return "OD"
    if "death stranding" in text:
        return "Death Stranding"
    if "kojima production" in text:
        return "Kojima Productions"
    return "Hideo Kojima"


def format_date(value: datetime | None) -> str:
    if not value:
        return "Tarih belirtilmedi"
    return value.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def build_embed(item: dict[str, Any]) -> tuple[dict[str, Any] | None, ImageAsset | None, str]:
    """Haber metnini Türkçeye çevirir, sayfayı inceler ve Discord Embed'i hazırlar."""
    title = clean_html(item.get("title", ""))
    source = item.get("source", "")
    if source:
        title = re.sub(rf"\s+[-|–—]\s+{re.escape(source)}\s*$", "", title, flags=re.I)
    title_tr = translate_to_turkish(title)
    if not title_tr:
        return None, None, "Başlık Türkçeye çevrilemedi; haber atlandı ve sonraki taramaya bırakıldı."

    page = inspect_article(item)
    summary = page.description or clean_html(item["entry"].get("summary", ""))
    summary = re.sub(r"\s*(\[…\]|\[\.\.\.\]|…|\.\.\.)\s*$", "", summary).strip()
    if summary:
        summary_tr = translate_to_turkish(summary[:1200])
    else:
        summary_tr = "Haberin ayrıntıları için kaynak bağlantısını inceleyebilirsin."
    if not summary_tr:
        summary_tr = "Haberin ayrıntıları için kaynak bağlantısını inceleyebilirsin."

    article_url = page.final_url if page.final_url and not page.final_url.startswith("https://news.google.com/") else item["link"]
    if page.final_url and urlparse(page.final_url).netloc.lower().endswith("news.google.com"):
        article_url = item["link"]
    item["resolved_link"] = article_url
    embed: dict[str, Any] = {
        "title": title_tr[:250],
        "url": article_url,
        "description": summary_tr[:900],
        "color": EMBED_COLOR,
        "timestamp": (item["published"] or datetime.now(timezone.utc)).isoformat(),
        "fields": [
            {"name": "📂 Kategori", "value": category_for(item), "inline": True},
            {"name": "📰 Kaynak", "value": (source or "Haber kaynağı")[:100], "inline": True},
            {"name": "🕒 Yayın tarihi", "value": format_date(item.get("published")), "inline": True},
        ],
        "footer": {"text": "KOJIMA NEWS • Otomatik haber takibi"},
    }
    asset, _ = get_item_image(item, page)
    if not asset and REQUIRE_IMAGE:
        return None, None, "Doğrulanabilir haber görseli bulunamadı; haber paylaşılmadı ve sonraki taramaya bırakıldı."
    if asset:
        embed["image"] = {"url": f"attachment://{asset.filename}"}
    return embed, asset, ""


def send_discord(embed: dict[str, Any], image: ImageAsset | None = None) -> bool:
    if DRY_RUN:
        print(f"[DRY_RUN] {embed.get('title', '(başlıksız)')} | görsel={'var' if image else 'yok'}")
        return True
    if not WEBHOOK:
        print("! DISCORD_WEBHOOK_URL tanımlı değil.", file=sys.stderr)
        return False

    payload = {
        "username": BOT_NAME,
        "embeds": [embed],
        "allowed_mentions": {"parse": []},
    }
    for attempt in range(4):
        try:
            if image:
                response = requests.post(
                    WEBHOOK,
                    data={"payload_json": json.dumps(payload, ensure_ascii=False)},
                    files={"files[0]": (image.filename, image.data, "image/jpeg")},
                    timeout=25,
                )
            else:
                response = requests.post(WEBHOOK, json=payload, timeout=25)
        except requests.RequestException as exc:
            print(f"! Discord bağlantı hatası: {exc}", file=sys.stderr)
            time.sleep(2 + attempt)
            continue

        if response.status_code == 429:
            try:
                delay = float(response.json().get("retry_after", 2))
            except (ValueError, TypeError):
                delay = 2
            time.sleep(min(delay + 0.5, 15))
            continue
        if response.status_code in (200, 204):
            return True
        if image and response.status_code in (400, 413):
            print(
                f"! Discord görsel ekini kabul etmedi ({response.status_code}); haber görselsiz paylaşılmadı.",
                file=sys.stderr,
            )
            return False
        print(f"! Discord hata {response.status_code}: {response.text[:500]}", file=sys.stderr)
        return False
    return False


def _entry_datetime(entry: dict[str, Any]) -> datetime | None:
    value = entry.get("published")
    return value if isinstance(value, datetime) else None


def collect() -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=MAX_AGE_DAYS)
    gathered: list[dict[str, Any]] = []
    batch_ids: set[str] = set()
    batch_titles: set[str] = set()

    for feed_name, feed_url, kind in FEEDS:
        try:
            response = requests.get(feed_url, headers=REQUEST_HEADERS, timeout=(5, 18))
            response.raise_for_status()
            entries = parse_feed(response.content)
        except Exception as exc:
            print(f"! {feed_name} akışı alınamadı: {type(exc).__name__}: {exc}", file=sys.stderr)
            continue

        count = 0
        for entry in entries:
            title = clean_html(entry.get("title", ""))
            link = entry.get("link", "").strip()
            if not title or not link or not link.startswith(("https://", "http://")):
                continue
            summary = clean_html(entry.get("summary", ""))
            if kind == "publisher" and not is_relevant(title, summary, kind):
                continue
            if kind == "od" and not is_relevant(title, summary, kind):
                continue

            published = _entry_datetime(entry) or now
            if published < cutoff:
                continue
            source = entry.get("source") or feed_name
            item = {
                "id": link_id(link),
                "tkey": title_key(title, source),
                "title": title,
                "link": link,
                "source": source,
                "source_url": entry.get("source_url", ""),
                "published": min(published, now),
                "entry": entry,
                "feed": feed_name,
                "is_google": "news.google.com" in feed_url,
            }
            if item["id"] in batch_ids or item["tkey"] in batch_titles:
                continue
            batch_ids.add(item["id"])
            batch_titles.add(item["tkey"])
            gathered.append(item)
            count += 1
        print(f"- {feed_name}: {count} uygun haber adayı / {len(entries)} toplam kayıt")
    gathered.sort(key=lambda row: row["published"], reverse=True)
    print(f"Toplam benzersiz ve ilgili aday: {len(gathered)}")
    return gathered


# -------------------------------------------------------------------- SQLite DB
def open_db() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute(
        """CREATE TABLE IF NOT EXISTS seen (
            id TEXT PRIMARY KEY,
            title_key TEXT,
            title TEXT,
            link TEXT,
            source TEXT,
            published TEXT,
            posted INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    # Önceki sürümlerde oluşturulmuş veritabanlarını silmeden uyumlu tut.
    existing = {row[1] for row in db.execute("PRAGMA table_info(seen)").fetchall()}
    migrations = {
        "title_key": "ALTER TABLE seen ADD COLUMN title_key TEXT",
        "title": "ALTER TABLE seen ADD COLUMN title TEXT",
        "link": "ALTER TABLE seen ADD COLUMN link TEXT",
        "source": "ALTER TABLE seen ADD COLUMN source TEXT",
        "published": "ALTER TABLE seen ADD COLUMN published TEXT",
        "posted": "ALTER TABLE seen ADD COLUMN posted INTEGER DEFAULT 1",
        "created_at": "ALTER TABLE seen ADD COLUMN created_at TEXT",
    }
    for column, statement in migrations.items():
        if column not in existing:
            db.execute(statement)
    db.execute("UPDATE seen SET created_at=CURRENT_TIMESTAMP WHERE created_at IS NULL")
    db.execute("CREATE INDEX IF NOT EXISTS idx_title_key ON seen(title_key)")
    db.commit()
    return db


def is_seen(db: sqlite3.Connection, item: dict[str, Any]) -> bool:
    row = db.execute(
        "SELECT 1 FROM seen WHERE id=? OR title_key=? LIMIT 1",
        (item["id"], item["tkey"]),
    ).fetchone()
    return row is not None


def mark_seen(db: sqlite3.Connection, item: dict[str, Any], posted: bool) -> None:
    db.execute(
        "INSERT OR IGNORE INTO seen (id,title_key,title,link,source,published,posted,created_at) "
        "VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP)",
        (
            item["id"], item["tkey"], item["title"], item.get("resolved_link", item["link"]),
            item["source"], item["published"].isoformat() if item.get("published") else None,
            int(posted),
        ),
    )
    db.commit()


def send_test_message() -> None:
    """Gerçek bir haber görselini Discord'a yüklemeyi dener; SQLite'a dokunmaz."""
    print("=== TEST MODU: Haber görseli aranıyor; haber geçmişi değiştirilmeyecek ===")
    candidates = collect()
    candidates.sort(key=lambda row: row["published"], reverse=True)
    test_candidates = candidates[:TEST_IMAGE_SCAN_LIMIT]
    resolve_google_links(test_candidates)
    test_candidates = deduplicate_resolved(test_candidates)
    checked = 0
    image_attempts = 0
    chosen: dict[str, Any] | None = None
    chosen_page: ArticlePage | None = None
    chosen_asset: ImageAsset | None = None
    source_failures: dict[str, int] = {}

    for item in test_candidates:
        checked += 1
        page = inspect_article(item)
        if page.page_error:
            source_failures[item["source"]] = source_failures.get(item["source"], 0) + 1
        for image_url in page.image_urls[:4]:
            image_attempts += 1
            asset = download_image(image_url)
            if asset:
                chosen, chosen_page, chosen_asset = item, page, asset
                break
        if chosen_asset:
            break
        if checked % 10 == 0:
            print(f"... {checked} haber sayfası incelendi, {image_attempts} görsel adresi denendi.")

    if chosen and chosen_page and chosen_asset:
        source = chosen.get("source") or "Haber kaynağı"
        translated_title = translate_to_turkish(chosen["title"], retries=1)
        description = "Gerçek bir haber sayfasından görsel alındı ve Discord'a dosya eki olarak yüklendi."
        if translated_title:
            description += f"\n\n**İlgili haber:** {translated_title[:300]}"
        embed = {
            "title": "🧪 Kojima News | Görsel testi başarılı",
            "url": chosen_page.final_url or chosen["link"],
            "description": description,
            "color": EMBED_COLOR,
            "fields": [
                {"name": "📰 Kaynak", "value": source[:100], "inline": True},
                {"name": "🔎 İncelenen haber", "value": str(checked), "inline": True},
            ],
            "image": {"url": f"attachment://{chosen_asset.filename}"},
            "footer": {"text": "KOJIMA NEWS • TEST MESAJI • Haber geçmişine kaydedilmedi"},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        if send_discord(embed, chosen_asset):
            print(f"✓ Gerçek haber görseli Discord'a dosya eki olarak gönderildi. Kaynak: {source}")
            return
        raise SystemExit("HATA: Görsel test mesajı Discord'a gönderilemedi.")

    diagnostic_lines = [
        "Webhook bağlantısı çalışıyor ancak incelenen haber sayfalarında doğrulanabilir bir görsel bulunamadı.",
        f"İncelenen haber: {checked}/{len(candidates)} (üst sınır: {TEST_IMAGE_SCAN_LIMIT})",
        f"Denenecek görsel adresi: {image_attempts}",
        "Kaynak sayfası erişim hataları: " + (", ".join(f"{name}: {count}" for name, count in source_failures.items()) or "kaydedilmedi"),
        "Bu test haber geçmişini değiştirmedi. Bir sonraki denemede diğer güncel haberler taranabilir.",
    ]
    print("\n".join(diagnostic_lines))
    embed = {
        "title": "🧪 Kojima News | Görsel testi sonucu",
        "description": "\n".join(diagnostic_lines)[:4000],
        "color": 0xF39C12,
        "footer": {"text": "KOJIMA NEWS • TEST MESAJI"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if not send_discord(embed):
        raise SystemExit("HATA: Test sonucu Discord'a gönderilemedi.")


def main() -> None:
    if not WEBHOOK and not DRY_RUN:
        raise SystemExit("HATA: DISCORD_WEBHOOK_URL tanımlı değil. GitHub Secret ayarını kontrol edin.")

    if SEND_TEST_MESSAGE:
        send_test_message()
        return

    db = open_db()
    try:
        is_first_run = db.execute("SELECT COUNT(*) FROM seen").fetchone()[0] == 0
        candidates = collect()
        new_items = [item for item in candidates if not is_seen(db, item)]
        new_items.sort(key=lambda item: item["published"])  # eskiden yeniye gönder
        print(f"Yeni haber: {len(new_items)} | İlk normal çalışma: {is_first_run}")

        if is_first_run and len(new_items) > FIRST_RUN_LIMIT:
            skipped = new_items[:-FIRST_RUN_LIMIT] if FIRST_RUN_LIMIT else new_items
            for item in skipped:
                mark_seen(db, item, posted=False)
            new_items = new_items[-FIRST_RUN_LIMIT:] if FIRST_RUN_LIMIT else []
            print(f"İlk çalışmada kanal dolmasın diye {len(skipped)} eski aday sessizce geçmişe kaydedildi.")

        posted = 0
        resolve_google_links(new_items[:MAX_POSTS])
        new_items = [item for item in deduplicate_resolved(new_items) if not is_seen(db, item)]

        for item in new_items[:MAX_POSTS]:
            embed, image, error = build_embed(item)
            if embed is None:
                print(f"! Haber şimdilik atlandı: {error}")
                continue  # başarıyla paylaşılmış sayma; sonraki tur tekrar dener
            if send_discord(embed, image):
                mark_seen(db, item, posted=True)
                posted += 1
                print(f"✓ Paylaşıldı: {item['title'][:100]} | görsel={'var' if image else 'yok'}")
                time.sleep(1.2)
            else:
                print(f"✗ Gönderilemedi; sonraki çalıştırmada tekrar denenecek: {item['title'][:100]}")
        print(f"Paylaşılan haber: {posted}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
