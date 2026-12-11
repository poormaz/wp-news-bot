"""Outlets relaying one third-party report are one origin, and the article must say it is a report.

Regression from live dry run 38498950275 (tests/fixtures/dryrun_38498950275.json): "GTA 6's PC release date is
set for "Q1 2027", per a new report" was covered by Eurogamer, VGC, Gematsu, Wccftech and Rock Paper Shotgun,
counted as 3 independent origin groups and passed. The report artifact could not be downloaded, so the source
texts and claims below are stand-ins written for these tests; the headline and outlets are the live ones.
"""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import NOW, make_settings

from newsbot.compose import parse_article, render_article
from newsbot.factcheck import rule_checks
from newsbot.facts import parse_fact_sheet, relayed_report, verify_fact_sheet
from newsbot.models import FeedItem, SourceDoc, Story
from newsbot.quality import decide, source_checks, story_risk
from newsbot.research import ResearchResult

LIVE = json.loads((Path(__file__).parent / "fixtures" / "dryrun_38498950275.json").read_text(encoding="utf-8"))
HEADLINE = LIVE["candidate"]["headline"]

# Stand-in texts: each outlet words the same third-party report differently (no copied text).
TEXTS = {
    "Eurogamer": ("Grand Theft Auto 6 will arrive on PC in Q1 2027, according to a new report from an industry "
                  "analyst. Rockstar said the PC version is being worked on. The console version launched last "
                  "month and Rockstar has not commented on the timing of other platforms."),
    "VGC": ("A fresh report claims that GTA 6 is coming to PC in Q1 2027. The analyst who published the figure "
            "did not say where it came from. Rockstar Games and Take-Two declined to comment when we asked about "
            "the date, and no store listing for the PC version has appeared yet."),
    "Wccftech": ("GTA 6 PC release is set for Q1 2027 according to the latest report circulating today. Fans have "
                 "waited for a PC version since the console launch, and Rockstar said the PC version is being "
                 "worked on. Nothing has been announced by the publisher yet."),
}
AUTHORITY = {"Eurogamer": "high", "VGC": "high", "Wccftech": "medium", "Gamingbolt": "medium"}


def docs_for(*outlets):
    return [SourceDoc(f"S{i}", f"https://{o.lower()}.example/gta6-pc", o, "publication", AUTHORITY[o],
                      HEADLINE, TEXTS.get(o, TEXTS["Wccftech"]), origin_group=i)
            for i, o in enumerate(outlets, start=1)]


def story_for(docs, headline=HEADLINE):
    items = [FeedItem(f"i{d.doc_id}", d.outlet, "publication", d.authority, "primary", d.url, d.url, headline, "",
                      NOW - timedelta(hours=2)) for d in docs]
    return Story("094c9a1dd0167c9b", items, primary_entity="gta 6", primary_display="GTA 6")


def sheet_for(docs, status="confirmed", relayed=""):
    def claim(cid, text, value, quotes, importance):
        return {"id": cid, "text_en": text, "category": "release_window", "subject": "GTA 6", "value": value,
                "status": status, "confidence": "high", "importance": importance,
                "support": [{"source_id": d.doc_id, "quote": q} for d in docs for q in quotes if q in d.text]}
    claims = [
        claim("C1", "GTA 6 is coming to PC in Q1 2027.", "Q1 2027",
              ["arrive on PC in Q1 2027", "coming to PC in Q1 2027", "PC release is set for Q1 2027"], "core"),
        claim("C2", "Rockstar said the PC version is being worked on.", "",
              ["Rockstar said the PC version is being worked on"], "core"),
        claim("C3", "No PC store listing has appeared yet.", "",
              ["no store listing for the PC version has appeared yet"], "supporting"),
    ]
    return verify_fact_sheet(parse_fact_sheet({
        "headline_en": HEADLINE, "event_type": "release_date", "kind": "news",
        "entities": {"games": ["GTA 6"], "companies": ["Rockstar Games"], "platforms": ["PC"], "products": []},
        "claims": claims, "contradictions": [], "sources": [], "newsworthiness": {"is_news": True},
        "open_questions": [], "injection_detected": False}), docs, relayed)


def gate(repo, docs, story, sheet):
    return decide(source_checks(story, sheet, ResearchResult(docs=docs), make_settings(repo, min_verified_claims=2)))


def test_live_headline_is_recognised_as_a_relayed_report(repo):
    assert relayed_report([HEADLINE]) == "per a new report"
    docs = docs_for("Eurogamer", "VGC", "Wccftech")
    risk = story_risk(story_for(docs), sheet_for(docs), make_settings(repo))
    assert "relays a third-party report (per a new report)" in risk


def test_outlets_repeating_one_report_are_one_origin_not_corroboration():
    docs = docs_for("Eurogamer", "VGC", "Wccftech")
    # The live defect: three outlets, three origin groups, so the date counted as corroborated.
    before = sheet_for(docs).claim("C1")
    assert before.verification == "corroborated" and before.independent_groups == 3
    after_docs = docs_for("Eurogamer", "VGC", "Wccftech")
    sheet = sheet_for(after_docs, relayed=relayed_report([HEADLINE]))
    c1, c2 = sheet.claim("C1"), sheet.claim("C2")
    assert c1.verification == "single_source" and c1.independent_groups == 1
    # "Rockstar said ..." in an outlet's copy of a relayed report is not an official confirmation.
    assert c2.status == "reported" and "relays a third-party report" in " ".join(c2.problems)
    assert any("one origin" in n for n in sheet.verification_notes)


def test_relayed_report_needs_a_high_authority_outlet(repo):
    relayed = relayed_report([HEADLINE])
    strong = docs_for("Eurogamer", "Wccftech")
    decision = gate(repo, strong, story_for(strong), sheet_for(strong, relayed=relayed))
    assert decision.passed, decision.reasons
    checks = {c.name: c for c in decision.checks}
    assert "single source with sufficient authority (Eurogamer" in checks["sources.reliability"].detail
    assert checks["sources.risk"].detail.startswith("high-risk story")
    # Medium outlets repeating a report are not enough, however many of them there are.
    weak = docs_for("Wccftech", "Gamingbolt")
    decision = gate(repo, weak, story_for(weak), sheet_for(weak, relayed=relayed))
    assert not decision.passed
    assert any(r.startswith("sources.reliability") for r in decision.reasons)


def test_a_relayed_rumor_is_one_origin(repo):
    docs = docs_for("Eurogamer", "VGC", "Wccftech")
    sheet = sheet_for(docs, status="speculative", relayed=relayed_report([HEADLINE]))
    decision = gate(repo, docs, story_for(docs), sheet)
    assert not decision.passed
    assert any(r.startswith("policy.rumors") and "C1 (1)" in r for r in decision.reasons)


def test_ordinary_corroborated_news_is_unchanged(repo):
    headline = "GTA 6 Is Coming to PC in Q1 2027"
    assert relayed_report([headline]) == ""
    docs = docs_for("Eurogamer", "Wccftech")
    sheet = sheet_for(docs)
    assert sheet.claim("C1").verification == "corroborated"
    decision = gate(repo, docs, story_for(docs, headline), sheet)
    assert decision.passed, decision.reasons
    assert {c.name: c for c in decision.checks}["sources.risk"].detail.startswith("ordinary news")


# ---------------------------------------------------------------------------
# The article must say it is a report: blocking checks, one outlet named is enough
# ---------------------------------------------------------------------------
def article(title, lead):
    body = ("نسخه PC بازی GTA 6 هنوز صفحه فروشگاهی ندارد و Rockstar Games درباره زمان عرضه آن روی سایر پلتفرم‌ها "
            "توضیح بیشتری نداده است.")
    return {"title_fa": title, "meta_title_fa": title[:60], "meta_description_fa": lead[:150],
            "focus_keyword_fa": "GTA 6", "slug_en": "gta-6-pc-q1-2027", "lead": {"text": lead, "claim_ids": ["C1", "C2"]},
            "sections": [{"heading_fa": "", "paragraphs": [{"text": body, "claim_ids": ["C3"]}]}],
            "uncertainties_fa": [], "entity_tags": ["GTA 6"], "content_type": "gaming",
            "coverage": {"what_happened": True, "why_it_matters": False, "who_is_affected": False,
                         "background": False, "uncertainty": True}}


@pytest.fixture
def check(repo):
    settings = make_settings(repo)
    docs = docs_for("Eurogamer", "VGC", "Wccftech")
    story = story_for(docs)
    sheet = sheet_for(docs, relayed=relayed_report([HEADLINE]))

    def run(data):
        rendered = render_article(parse_article(data), story, sheet, docs, [], settings)
        results = rule_checks(rendered, story, sheet, docs, settings, 60, 500, [], {"PC"})
        return {c.name: c for c in results}
    return run


def test_relayed_report_stated_as_fact_is_blocked(check):
    results = check(article("GTA 6 در سه‌ماهه نخست 2027 برای PC منتشر می‌شود",
                            "بازی GTA 6 در سه‌ماهه نخست 2027 (Q1 2027) برای PC عرضه می‌شود و Rockstar Games روی این "
                            "نسخه کار می‌کند."))
    assert results["status.reported_attributed"].blocking and not results["status.reported_attributed"].passed
    assert results["status.title_attributed"].blocking and not results["status.title_attributed"].passed


def test_attributed_relayed_report_passes_the_framing_checks(check):
    results = check(article("گزارش: GTA 6 در سه‌ماهه نخست 2027 برای PC منتشر می‌شود",
                            "به گزارش VGC و به نقل از یک تحلیلگر، بازی GTA 6 در سه‌ماهه نخست 2027 (Q1 2027) برای PC "
                            "عرضه می‌شود؛ به گزارش Eurogamer، Rockstar Games گفته روی این نسخه کار می‌کند."))
    assert results["status.reported_attributed"].passed, results["status.reported_attributed"].detail
    assert results["status.title_attributed"].passed
