"""News Bot 2.3: the live BioShock post (WordPress 8166, draft run 48718128303, published by hand on
2026-12-11) was a 60-word stub with a paragraph of questions, no featured image and no tag. These tests pin
the fixes: a real word floor (the question checks are in test_factcheck.py), bot v1's image behaviour (copy the source image, official
source first, never publish without one) and bot v1's tag creation."""

from __future__ import annotations

import struct
from types import SimpleNamespace

from conftest import OFFICIAL_PAGE, OFFICIAL_URL, WCCF_PAGE, build, make_settings

from newsbot.compose import word_budget
from newsbot.images import choose_featured_image
from newsbot.models import SourceDoc
from newsbot.wordpress import WordPressError


def jpeg(width: int = 1280, height: int = 720) -> bytes:
    """Smallest JPEG header images.image_dimensions understands (SOI + SOF0)."""
    sof = b"\xff\xc0" + struct.pack(">H", 17) + b"\x08" + struct.pack(">HH", height, width) + b"\x03" + b"\x00" * 9
    return b"\xff\xd8" + sof + b"\x00" * 32


def test_production_defaults_follow_bot_v1(repo, clean_env):
    for key in ("NEWSBOT_IMAGE_POLICY", "NEWSBOT_REQUIRE_IMAGE", "NEWSBOT_MIN_WORDS"):
        clean_env.delenv(key, raising=False)
    s = make_settings(repo, "publish")
    assert s.image_policy == "legacy" and s.require_image is True
    assert s.min_words == 200 and s.tag_create_policy == "always"


def test_word_floor_does_not_shrink_with_few_claims(repo, clean_env):
    clean_env.delenv("NEWSBOT_MIN_WORDS", raising=False)
    s = make_settings(repo)
    few = SimpleNamespace(usable_claims=[object()] * 4)            # post 8166 had 4 usable claims
    many = SimpleNamespace(usable_claims=[object()] * 12)
    assert word_budget(few, s) == (200, 420)
    assert word_budget(many, s) == (200, 900)


def _image_http(images: dict[str, bytes]):
    def get(url, **kwargs):
        data = images.get(url)
        return SimpleNamespace(ok=data is not None, content=data or b"", content_type="image/jpeg")
    return SimpleNamespace(get=get)


def test_legacy_policy_prefers_the_official_image():
    outlet = SourceDoc("S1", "https://vgc.example/a", "VGC", "publication", "high", "t", "x" * 300,
                       image_url="https://vgc.example/thumb.jpg")
    official = SourceDoc("S2", "https://news.xbox.example/b", "Xbox Wire", "official", "high", "t", "x" * 300,
                         image_url="https://news.xbox.example/key-art.jpg")
    http = _image_http({"https://vgc.example/thumb.jpg": jpeg(), "https://news.xbox.example/key-art.jpg": jpeg()})
    choice = choose_featured_image("legacy", [outlet, official], None, {}, True, http)
    assert choice.source_url == "https://news.xbox.example/key-art.jpg" and choice.upload
    # Without an official image it copies an outlet's, like bot v1.
    choice = choose_featured_image("legacy", [outlet], None, {}, True, http)
    assert choice.source_url == "https://vgc.example/thumb.jpg"
    # Too small or missing images are not used.
    small = _image_http({"https://vgc.example/thumb.jpg": jpeg(300, 200)})
    assert not choose_featured_image("legacy", [outlet], None, {}, True, small).upload


def test_story_without_an_image_is_skipped_before_composing(repo):
    pipeline, web, fake_wp, ai = build(repo, "publish", image_policy="safe", require_image=True)
    report = pipeline.run()
    assert fake_wp.posts == {} and report.published == []
    ironvale = next(s for s in report.stories if "Ironvale" in s["headline"])
    assert ironvale["decision"] == "rejected" and any("image.available" in r for r in ironvale["reasons"])
    assert "article" not in ai.schema_calls()                        # no compose call was paid for


def _serve_images(web):
    official_img = "https://northlightforge.com/media/ironvale-key-art.jpg"
    outlet_img = "https://wccftech.example/wp-content/ironvale.jpg"
    web.add(OFFICIAL_URL, OFFICIAL_PAGE.replace(
        "<head>", f"<head><meta property=\"og:image\" content=\"{official_img}\">", 1))
    web.add("https://wccftech.example/ironvale-date", WCCF_PAGE.replace(
        "<head>", f"<head><meta property=\"og:image\" content=\"{outlet_img}\">", 1))
    for url in (official_img, outlet_img):
        web.add(url, jpeg(), headers={"Content-Type": "image/jpeg"})
    return official_img


def test_published_post_gets_the_copied_official_image(repo):
    pipeline, web, fake_wp, _ = build(repo, "publish", image_policy="legacy", require_image=True)
    official_img = _serve_images(web)
    report = pipeline.run()
    post = next(iter(fake_wp.posts.values()))
    assert post["status"] == "publish" and post["featured_media"] == 9000
    story = next(s for s in report.stories if s["decision"] == "published")
    assert story["image"]["upload_from"] == official_img
    assert any(w.endswith("/wp-json/wp/v2/media") for w in web.writes())


def test_failed_image_upload_keeps_the_post_a_draft(repo):
    pipeline, web, fake_wp, _ = build(repo, "publish", image_policy="legacy", require_image=True)
    _serve_images(web)

    def broken_upload(*args, **kwargs):
        raise WordPressError("upload failed", 500)

    pipeline.wp.upload_media = broken_upload
    report = pipeline.run()
    post = next(iter(fake_wp.posts.values()))
    assert post["status"] == "draft" and not post.get("featured_media")
    assert report.published[0]["status"] == "draft"
    assert any("no featured image" in w for w in report.warnings)
