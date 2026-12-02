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
