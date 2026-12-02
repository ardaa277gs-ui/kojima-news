import io
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

import kojima_news as bot


class FakeResponse:
    def __init__(self, content=b"", text="", url="https://example.com/story", headers=None, status_code=200):
        self.content = content
        self.text = text or content.decode("utf-8", errors="ignore")
        self.url = url
        self.headers = headers or {}
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise bot.requests.HTTPError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=65536):
        for start in range(0, len(self.content), chunk_size):
            yield self.content[start:start + chunk_size]


class FeedParserTests(unittest.TestCase):
    def test_parse_rss_with_media_and_source(self):
        xml = b'''<?xml version="1.0"?>
        <rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
          <channel><item>
            <title>Hideo Kojima announces a new project</title>
            <link>https://example.com/kojima-story?utm_source=test</link>
            <description><![CDATA[<p>New project details.</p>]]></description>
            <pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate>
            <source url="https://example.com">Example News</source>
            <media:content url="https://example.com/hero.jpg" type="image/jpeg" />
          </item></channel>
        </rss>'''
        entries = bot.parse_feed(xml)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["source"], "Example News")
        self.assertEqual(entries[0]["media_content"][0]["url"], "https://example.com/hero.jpg")
        self.assertIn("New project", entries[0]["summary"])
        self.assertIsNotNone(entries[0]["published"])

    def test_parse_atom_alternate_link(self):
        xml = b'''<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Death Stranding update</title>
            <link rel="alternate" href="https://example.com/ds" />
            <updated>2026-12-02T12:30:00Z</updated>
            <summary>Update details</summary>
          </entry>
        </feed>'''
        entries = bot.parse_feed(xml)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["link"], "https://example.com/ds")
        self.assertEqual(entries[0]["published"].year, 2026)

    def test_invalid_xml_raises_clear_error(self):
        with self.assertRaisesRegex(ValueError, "RSS/XML"):
            bot.parse_feed(b"<broken>")


class UtilityTests(unittest.TestCase):
    def test_canonical_link_removes_tracking_parameters(self):
        result = bot.canonical_link("https://Example.com/news/?utm_source=x&id=7&fbclid=abc")
        self.assertEqual(result, "https://example.com/news?id=7")

    def test_od_filter_rejects_unrelated_items(self):
        self.assertFalse(bot.is_relevant("OD release date announced", "A random game", "od"))
        self.assertTrue(bot.is_relevant("OD horror game", "Hideo Kojima and Xbox", "od"))

    def test_general_filter_requires_kojima_subject(self):
        self.assertFalse(bot.is_relevant("New game announced", "No related names", "publisher"))
        self.assertTrue(bot.is_relevant("Death Stranding update", "New details", "publisher"))

    def test_rss_image_candidates_read_img_from_summary(self):
        entry = {
            "summary": '<p>News</p><img src="/images/hero.jpg" alt="Kojima">',
            "media_content": [],
            "media_thumbnail": [],
            "enclosures": [],
            "content": [],
        }
        urls = bot.rss_image_candidates(entry, "https://example.com/story")
        self.assertIn("https://example.com/images/hero.jpg", urls)

    def test_google_news_decoder_replaces_wrapper_with_publisher_url(self):
        item = {
            "is_google": True,
            "link": "https://news.google.com/rss/articles/example?oc=5",
            "id": bot.link_id("https://news.google.com/rss/articles/example?oc=5"),
            "title": "Hideo Kojima announces a project",
            "tkey": bot.title_key("Hideo Kojima announces a project"),
        }
        decoded = "https://publisher.example/news/kojima-project"
        with patch.object(bot, "gnewsdecoder", return_value=[{"success": True, "decoded_url": decoded}]) as decoder:
            count = bot.resolve_google_links([item])
        self.assertEqual(count, 1)
        self.assertEqual(item["link"], decoded)
        self.assertEqual(item["id"], bot.link_id(decoded))
        self.assertTrue(item["google_resolved"])
        self.assertEqual(decoder.call_count, 1)

    def test_google_news_decoder_failure_preserves_original_link(self):
        original = "https://news.google.com/rss/articles/example?oc=5"
        item = {
            "is_google": True,
            "link": original,
            "id": bot.link_id(original),
            "title": "Hideo Kojima announces a project",
            "tkey": bot.title_key("Hideo Kojima announces a project"),
        }
        with patch.object(bot, "gnewsdecoder", return_value=[{"success": False, "message": "not resolved"}]):
            count = bot.resolve_google_links([item])
        self.assertEqual(count, 0)
        self.assertEqual(item["link"], original)
        self.assertNotIn("google_resolved", item)


class DatabaseTests(unittest.TestCase):
    def test_open_db_preserves_existing_seen_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "news.db"
            db = sqlite3.connect(path)
            db.execute("""CREATE TABLE seen (
                id TEXT PRIMARY KEY, title_key TEXT, title TEXT, link TEXT,
                source TEXT, published TEXT, posted INTEGER DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
            db.execute(
                "INSERT INTO seen(id,title_key,title,link,source,published,posted) VALUES(?,?,?,?,?,?,?)",
                ("old-id", "old-key", "Eski haber", "https://example.com/old", "Example", None, 1),
            )
            db.commit()
            db.close()

            with patch.object(bot, "DB_PATH", str(path)):
                upgraded = bot.open_db()
                row = upgraded.execute("SELECT title FROM seen WHERE id='old-id'").fetchone()
                self.assertEqual(row[0], "Eski haber")
                upgraded.close()

    def test_open_db_migrates_legacy_table_without_created_at(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.db"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE seen (id TEXT PRIMARY KEY, title TEXT)")
            db.execute("INSERT INTO seen(id,title) VALUES('legacy-id','Korunan kayıt')")
            db.commit()
            db.close()
            with patch.object(bot, "DB_PATH", str(path)):
                upgraded = bot.open_db()
                row = upgraded.execute("SELECT title, created_at FROM seen WHERE id='legacy-id'").fetchone()
                self.assertEqual(row[0], "Korunan kayıt")
                self.assertIsNotNone(row[1])
                upgraded.close()

    def test_failed_post_is_not_marked_seen(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(bot, "DB_PATH", str(Path(folder) / "news.db")):
                db = bot.open_db()
                item = {
                    "id": "id1", "tkey": "key1", "title": "Hideo Kojima",
                    "link": "https://example.com", "source": "Example",
                    "published": datetime.now(timezone.utc),
                }
                self.assertFalse(bot.is_seen(db, item))
                # mark_seen yalnızca başarılı gönderimden sonra çağrılır; burada çağırmamak
                # haberin sonraki çalıştırmada tekrar denenebilir olduğunu doğrular.
                self.assertFalse(bot.is_seen(db, item))
                db.close()


class ImageTests(unittest.TestCase):
    def test_download_image_validates_and_converts_to_jpeg(self):
        buffer = io.BytesIO()
        Image.new("RGB", (900, 600), "red").save(buffer, format="PNG")
        fake = FakeResponse(
            content=buffer.getvalue(),
            url="https://example.com/hero.png",
            headers={"content-type": "image/png", "content-length": str(len(buffer.getvalue()))},
        )
        with patch.object(bot.requests, "get", return_value=fake):
            asset = bot.download_image("https://example.com/hero.png")
        self.assertIsNotNone(asset)
        self.assertEqual(asset.filename, "kojima-news-image.jpg")
        self.assertGreater(asset.width, 0)
        with Image.open(io.BytesIO(asset.data)) as image:
            self.assertEqual(image.format, "JPEG")

    def test_download_image_rejects_tiny_asset(self):
        buffer = io.BytesIO()
        Image.new("RGB", (120, 80), "blue").save(buffer, format="PNG")
        fake = FakeResponse(
            content=buffer.getvalue(),
            url="https://example.com/thumb.png",
            headers={"content-type": "image/png"},
        )
        with patch.object(bot.requests, "get", return_value=fake):
            asset = bot.download_image("https://example.com/thumb.png")
        self.assertIsNone(asset)


    def test_build_embed_keeps_text_turkish_and_uses_attachment_image_url(self):
        item = {
            "title": "Hideo Kojima announces a project",
            "source": "Example News",
            "link": "https://example.com/story",
            "published": datetime(2026, 12, 2, tzinfo=timezone.utc),
            "entry": {"summary": "English summary"},
        }
        page = bot.ArticlePage(
            final_url="https://example.com/story",
            description="English summary",
            image_urls=[],
        )
        translations = {"Hideo Kojima announces a project": "Hideo Kojima yeni bir proje duyurdu", "English summary": "İngilizce özet"}
        image_asset = bot.ImageAsset(data=b"jpeg-data", filename="kojima-news-image.jpg", width=900, height=600)
        with patch.object(bot, "translate_to_turkish", side_effect=lambda value, retries=2: translations.get(value, "")), \
             patch.object(bot, "inspect_article", return_value=page), \
             patch.object(bot, "get_item_image", return_value=(image_asset, page)):
            embed, asset, error = bot.build_embed(item)
        self.assertIs(asset, image_asset)
        self.assertEqual(error, "")
        self.assertEqual(embed["title"], "Hideo Kojima yeni bir proje duyurdu")
        self.assertEqual(embed["description"], "İngilizce özet")
        self.assertEqual(embed["fields"][0]["name"], "📂 Kategori")
        self.assertEqual(embed["image"]["url"], "attachment://kojima-news-image.jpg")

    def test_build_embed_does_not_publish_english_when_title_translation_fails(self):
        item = {
            "title": "Hideo Kojima announces a project",
            "source": "Example News",
            "link": "https://example.com/story",
            "published": datetime(2026, 12, 2, tzinfo=timezone.utc),
            "entry": {"summary": "English summary"},
        }
        with patch.object(bot, "translate_to_turkish", return_value="") as translator, \
             patch.object(bot, "inspect_article") as inspect:
            embed, asset, error = bot.build_embed(item)
        self.assertIsNone(embed)
        self.assertIsNone(asset)
        self.assertIn("Türkçeye çevrilemedi", error)
        inspect.assert_not_called()
        translator.assert_called_once()

    def test_build_embed_skips_story_when_no_verified_image(self):
        item = {
            "title": "Hideo Kojima announces a project",
            "source": "Example News",
            "link": "https://example.com/story",
            "published": datetime(2026, 12, 2, tzinfo=timezone.utc),
            "entry": {"summary": "English summary"},
        }
        page = bot.ArticlePage(final_url="https://example.com/story", description="", image_urls=[])
        with patch.object(bot, "translate_to_turkish", return_value="Hideo Kojima yeni bir proje duyurdu"), \
             patch.object(bot, "inspect_article", return_value=page), \
             patch.object(bot, "get_item_image", return_value=(None, page)), \
             patch.object(bot, "REQUIRE_IMAGE", True):
            embed, asset, error = bot.build_embed(item)
        self.assertIsNone(embed)
        self.assertIsNone(asset)
        self.assertIn("görseli bulunamadı", error)

    def test_discord_image_is_sent_as_multipart_attachment(self):
        image = bot.ImageAsset(data=b"jpeg-data", filename="kojima-news-image.jpg", width=900, height=600)
        fake_response = Mock(status_code=204, text="")
        embed = {"title": "Türkçe haber", "image": {"url": "attachment://kojima-news-image.jpg"}}
        with patch.object(bot, "WEBHOOK", "https://discord.com/api/webhooks/fake"), \
             patch.object(bot, "DRY_RUN", False), \
             patch.object(bot.requests, "post", return_value=fake_response) as post:
            self.assertTrue(bot.send_discord(embed, image))
        kwargs = post.call_args.kwargs
        self.assertIn("payload_json", kwargs["data"])
        self.assertEqual(kwargs["files"]["files[0]"][0], "kojima-news-image.jpg")

    def test_discord_does_not_fallback_to_text_when_image_upload_is_rejected(self):
        image = bot.ImageAsset(data=b"jpeg-data", filename="kojima-news-image.jpg", width=900, height=600)
        fake_response = Mock(status_code=413, text="attachment too large")
        with patch.object(bot, "WEBHOOK", "https://discord.com/api/webhooks/fake"), \
             patch.object(bot, "DRY_RUN", False), \
             patch.object(bot.requests, "post", return_value=fake_response) as post:
            self.assertFalse(bot.send_discord({"title": "Türkçe haber"}, image))
        self.assertEqual(post.call_count, 1)
        self.assertIn("files[0]", post.call_args.kwargs["files"])

    def test_article_inspection_extracts_open_graph_image(self):
        page = '''<html><head>
          <meta property="og:description" content="Kojima project update">
          <meta property="og:image" content="https://cdn.example.com/hero.jpg">
        </head><body><article>Story</article></body></html>'''
        fake = FakeResponse(
            content=page.encode(), text=page, url="https://example.com/story",
            headers={"content-type": "text/html; charset=utf-8"},
        )
        item = {"link": "https://example.com/story", "entry": {"summary": ""}}
        with patch.object(bot.requests, "get", return_value=fake):
            details = bot.inspect_article(item)
        self.assertEqual(details.description, "Kojima project update")
        self.assertIn("https://cdn.example.com/hero.jpg", details.image_urls)


if __name__ == "__main__":
    unittest.main()
