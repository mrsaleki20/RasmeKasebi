# -*- coding: utf-8 -*-
"""Offline validation for the 0.17.323 help-center source and generated outputs."""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KB = ROOT / "support_service" / "local_fallback" / "knowledge_base"
APP_KB = ROOT / "src" / "rasme_kasebi_persian" / "assets" / "help_center" / "knowledge_base"
BOT = ROOT / "support_service" / "local_fallback" / "src" / "almas_service" / "bot_runtime.py"
WEB_CONTENT = ROOT / "support_service" / "local_fallback" / "cloudflare_pages" / "content.json"
WEB_INDEX = WEB_CONTENT.parent / "index.html"
MAIN_WINDOW = ROOT / "src" / "rasme_kasebi_persian" / "ui" / "main_window.py"

NOT_READY_GUIDES = {"010-08", "010-10", "010-11"}
STALE_MARKERS = ("0.17.314", "۰٫۱۷٫۳۱۴", "Stage487")
INTERNAL_CUSTOMER_MARKERS = (
    "این متن با سورس یکپارچهٔ Stage",
    "متن این راهنما با ساختار و منطق سورس",
    "متن راهنما با سورس نسخهٔ فعلی بازبینی محتوایی شده است",
    "آزمون تصویری/عملی رابط نهایی",
    "آزمون تصویری/عملی همهٔ صفحه‌ها",
    "همسان‌سازی محتوایی شده‌اند",
)
HELP_TITLE = "مرکز راهنمایی و پشتیبانی"


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _checks():
    errors = []
    menu = _json(KB / "menu_catalog.json")
    faq = _json(KB / "faq_catalog.json")
    app_menu = _json(APP_KB / "menu_catalog.json")
    app_faq = _json(APP_KB / "faq_catalog.json")
    web = _json(WEB_CONTENT)
    version = "0.17.323"

    if str((menu.get("reference_application") or {}).get("version")) != version:
        errors.append("menu_catalog reference version is not 0.17.323")
    if str(faq.get("version")) != version:
        errors.append("faq_catalog version is not 0.17.323")
    if menu != app_menu:
        errors.append("desktop app menu_catalog.json differs from the support source")
    if faq != app_faq:
        errors.append("desktop app faq_catalog.json differs from the support source")

    entries = [a for c in menu.get("categories", []) for a in c.get("articles", [])]
    faq_items = [q for c in faq.get("categories", []) for q in c.get("questions", [])]
    if len(entries) != 64:
        errors.append("expected 64 guide catalog entries, found {}".format(len(entries)))
    if len(faq_items) != 34:
        errors.append("expected 34 FAQs, found {}".format(len(faq_items)))

    referenced = set()
    customer_texts = [json.dumps(menu, ensure_ascii=False), json.dumps(faq, ensure_ascii=False)]
    not_ready_count = 0
    for article in entries:
        ident = str(article.get("id") or "")
        if str(article.get("reference_version") or "") != version:
            errors.append("guide {} has wrong reference_version".format(ident))
        status = str(article.get("publication_status") or "")
        if status != "needs_version_check":
            errors.append("guide {} should remain needs_version_check until Windows GUI acceptance".format(ident))
        relative = str(article.get("content_file") or "").strip()
        if not relative:
            errors.append("guide {} has no content_file".format(ident))
            continue
        candidate = (KB / relative).resolve()
        try:
            candidate.relative_to((KB / "articles").resolve())
        except ValueError:
            errors.append("guide {} points outside articles/: {}".format(ident, relative))
            continue
        if not candidate.is_file():
            errors.append("guide {} missing article file: {}".format(ident, relative))
            continue
        referenced.add(relative)
        content = candidate.read_text(encoding="utf-8")
        app_candidate = APP_KB / relative
        if not app_candidate.is_file():
            errors.append("guide {} missing packaged article: {}".format(ident, relative))
        elif app_candidate.read_text(encoding="utf-8") != content:
            errors.append("guide {} packaged article differs from support source".format(ident))
        if "۰٫۱۷٫۳۲۳" not in content and "0.17.323" not in content:
            errors.append("guide {} does not identify target version 0.17.323".format(ident))
        if len(content.strip()) < 400:
            errors.append("guide {} appears too short ({} chars)".format(ident, len(content.strip())))
        if not article.get("target_page"):
            not_ready_count += 1
            if ident not in NOT_READY_GUIDES:
                errors.append("guide {} has no target page but is not in the not-ready allowlist".format(ident))
        elif ident in NOT_READY_GUIDES:
            errors.append("guide {} is marked not-ready but has a target page".format(ident))
        customer_texts.append(content)
    actual_app_files = {str(p.relative_to(APP_KB)).replace("\\", "/") for p in (APP_KB / "articles").glob("*.txt")}
    if actual_app_files != referenced:
        extra = sorted(actual_app_files - referenced)
        missing = sorted(referenced - actual_app_files)
        errors.append("packaged article set does not equal catalog references; extra={}, missing={}".format(extra, missing))
    if not_ready_count != len(NOT_READY_GUIDES):
        errors.append("expected {} explicitly not-ready independent reports; found {}".format(len(NOT_READY_GUIDES), not_ready_count))

    for item in faq_items:
        if not str(item.get("q") or "").strip() or not str(item.get("a") or "").strip():
            errors.append("FAQ entry has empty question or answer")
    web_index_source = WEB_INDEX.read_text(encoding="utf-8")
    # Ignore executable source code when checking customer-visible copy: the
    # sanitizer intentionally contains marker strings so it can remove them.
    html_visible = re.sub(r"<script\b[^>]*>.*?</script>", "", web_index_source, flags=re.S | re.I)
    customer_texts += [
        WEB_CONTENT.read_text(encoding="utf-8"),
        html_visible,
    ]
    for i, text in enumerate(customer_texts):
        for marker in STALE_MARKERS:
            if marker in text:
                errors.append("stale marker {!r} found in customer/help text set {}".format(marker, i))
                break
        for marker in INTERNAL_CUSTOMER_MARKERS:
            if marker in text:
                errors.append("internal editorial note {!r} leaked into customer/help text set {}".format(marker, i))
                break

    if str(web.get("reference_version")) != version:
        errors.append("web content export version is not 0.17.323")
    if web.get("categories") is None or web.get("faq_categories") is None:
        errors.append("web content is missing guide or FAQ categories")
    try:
        index_text = WEB_INDEX.read_text(encoding="utf-8")
        match = re.search(r'<script id="siteData" type="application/json">(.*?)</script>', index_text, re.S)
        if not match:
            errors.append("web index missing embedded siteData")
        elif json.loads(match.group(1)) != web:
            errors.append("embedded siteData differs from content.json")
    except (OSError, ValueError) as exc:
        errors.append("could not validate embedded web siteData: {}".format(exc))

    bot_text = BOT.read_text(encoding="utf-8")
    if '"📚 مرکز راهنمایی و پشتیبانی"' not in bot_text:
        errors.append("support bot main menu does not use the current Help and Support Center title")
    if '"📚 راهنمای نرم‌افزار"' not in bot_text or '"📚 مرکز راهنمای الماس"' not in bot_text:
        errors.append("support bot does not retain backwards-compatible legacy menu label handling")
    if "۰٫۱۷٫۳۲۳" not in bot_text:
        errors.append("support bot text lacks the current product version")
    if "با سورس رسم کاسبی" in bot_text or "همسان‌سازی محتوایی" in bot_text:
        errors.append("support bot still exposes internal source/editorial language")
    if "def _clean_customer_help_text" not in bot_text:
        errors.append("support bot does not clean article authoring headers/internal notes")
    if 'id="view-home-note"' in web_index_source:
        errors.append("stale internal publication status panel remains in the customer web page")

    if not MAIN_WINDOW.is_file():
        errors.append("main_window.py is missing")
    else:
        main_text = MAIN_WINDOW.read_text(encoding="utf-8")
        if HELP_TITLE not in main_text:
            errors.append("desktop settings/menu does not expose the new Help and Support Center title")
        if '"مرکز راهنمای الماس": "مرکز راهنمایی و پشتیبانی"' not in main_text:
            errors.append("desktop navigation lost the backwards-compatible old title alias")
        tree = ast.parse(main_text)
        literals = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        for article in entries:
            target = str(article.get("target_page") or "")
            if target and target not in literals:
                errors.append("guide {} target_page is not a literal route in main_window.py: {}".format(article.get("id"), target))

    return entries, faq_items, sorted(set(errors))


def validate():
    entries, faq_items, errors = _checks()
    if errors:
        print("Help-center validation FAILED ({} guides, {} FAQs)".format(len(entries), len(faq_items)))
        for error in errors:
            print(" - " + error)
        return False
    print("Help-center validation PASS: 64 guides, 34 FAQs, title/bot/web parity, no editorial-note leakage, version 0.17.323.")
    print("Note: content is source-reconciled; full manual Windows UI acceptance is still required.")
    return True


if __name__ == "__main__":
    raise SystemExit(0 if validate() else 1)
