# -*- coding: utf-8 -*-
"""Sync the 0.17.323 help source into the offline desktop app and web content export.

The local-fallback knowledge base is the single source of truth. This script makes
no network calls and never opens or changes application databases.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KB = ROOT / "support_service" / "local_fallback" / "knowledge_base"
PACKAGE_KB = ROOT / "src" / "rasme_kasebi_persian" / "assets" / "help_center" / "knowledge_base"
WEB_CONTENT = ROOT / "support_service" / "local_fallback" / "cloudflare_pages" / "content.json"
WEB_INDEX = WEB_CONTENT.parent / "index.html"
DEPLOYMENT_PUBLIC_INDEX = ROOT / "deployment" / "ALMAS_Service_Cloudflare_FullStack" / "public" / "index.html"


def load_json(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


INTERNAL_PUBLICATION_MARKERS = (
    "این متن با سورس یکپارچهٔ Stage",
    "این متن با سورس یکپارچه",
    "محتوای راهنما بر اساس سورس یکپارچه",
    "متن این راهنما با ساختار و منطق سورس",
    "متن این راهنما با سورس",
    "آزمون تصویری/عملی رابط نهایی",
    "آزمون تصویری/عملی همهٔ صفحه‌ها",
    "نیازمند تطبیق با نسخه نصب‌شده",
    "نیازمند تطبیق با نسخهٔ نصب‌شده",
)


def clean_customer_text(value, remove_headers=True):
    """Prepare help text for end users without changing the source article files."""
    lines = []
    skip_note_paragraph = False
    for raw_line in str(value or "").splitlines():
        line = raw_line.strip()
        if not line:
            skip_note_paragraph = False
            lines.append("")
            continue
        if remove_headers and line.startswith(("📚 راهنمای", "نسخهٔ راهنما:", "نسخه مرجع:")):
            continue
        if any(marker in line for marker in INTERNAL_PUBLICATION_MARKERS):
            skip_note_paragraph = True
            continue
        if skip_note_paragraph:
            continue
        lines.append(raw_line.rstrip())
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    cleaned = cleaned.replace("نسخه مرجع", "نسخه فعلی برنامه")
    cleaned = cleaned.replace("نسخهٔ مرجع", "نسخهٔ فعلی برنامه")
    return cleaned


def article_entries(menu):
    for category in menu.get("categories", []):
        for article in category.get("articles", []):
            yield category, article


def sync_package_assets(menu, faq):
    articles_root = PACKAGE_KB / "articles"
    if articles_root.exists():
        shutil.rmtree(str(articles_root))
    articles_root.mkdir(parents=True, exist_ok=True)
    for name in ("menu_catalog.json", "faq_catalog.json"):
        shutil.copy2(str(KB / name), str(PACKAGE_KB / name))
    missing = []
    copied = set()
    for _category, article in article_entries(menu):
        relative = str(article.get("content_file") or "").strip()
        if not relative:
            continue
        source = (KB / relative).resolve()
        try:
            source.relative_to((KB / "articles").resolve())
        except ValueError:
            missing.append("unsafe article path: {}".format(relative))
            continue
        if not source.is_file():
            missing.append("missing article: {}".format(relative))
            continue
        relative_target = Path(relative)
        target = (PACKAGE_KB / relative_target).resolve()
        try:
            target.relative_to(articles_root.resolve())
        except ValueError:
            missing.append("unsafe destination path: {}".format(relative))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(source), str(target))
        copied.add(relative)
    if missing:
        raise RuntimeError("Help-center sync failed:\n- " + "\n- ".join(missing))
    return len(copied)


def build_web_content(menu, faq):
    categories = []
    for category in menu.get("categories", []):
        out_articles = []
        for article in category.get("articles", []):
            relative = str(article.get("content_file") or "").strip()
            content = ""
            if relative:
                content = clean_customer_text((KB / relative).read_text(encoding="utf-8"))
            out_articles.append({
                "id": str(article.get("id") or ""),
                "title": str(article.get("title") or ""),
                "reference_version": str(article.get("reference_version") or "0.17.323"),
                "content": content,
                "target_page": str(article.get("target_page") or ""),
            })
        categories.append({"title": str(category.get("category") or ""), "articles": out_articles})
    faq_categories = []
    for category in faq.get("categories", []):
        faq_categories.append({
            "title": str(category.get("title") or ""),
            "questions": [
                {"q": str(item.get("q") or ""), "a": clean_customer_text(item.get("a") or "", remove_headers=False)}
                for item in category.get("questions", [])
            ],
        })
    reference = menu.get("reference_application") or {}
    return {
        "brand": "گروه تجاری الماس",
        "brand_slogan": "همراه هوشمند تجارت امروز",
        "product": "رسم کاسبی",
        "product_slogan": "فراتر از حسابداری، همراه کسب‌وکار شما",
        "reference_version": str(reference.get("version") or faq.get("version") or "0.17.323"),
        "bot_url": "https://ble.ir/almas_servicebot",
        "categories": categories,
        "faq_categories": faq_categories,
    }


def sync_web_index(web_payload):
    import re
    if not WEB_INDEX.is_file():
        raise RuntimeError("Cloudflare Pages index.html is missing")
    html = WEB_INDEX.read_text(encoding="utf-8")
    embedded = json.dumps(web_payload, ensure_ascii=False, separators=(",", ":"))
    pattern = r'(<script id="siteData" type="application/json">).*?(</script>)'
    html, count = re.subn(pattern, lambda match: match.group(1) + embedded + match.group(2), html, count=1, flags=re.S)
    if count != 1:
        raise RuntimeError("Could not find exactly one siteData JSON block in index.html")
    html = html.replace("مرکز راهنمای الماس", "مرکز راهنمایی و پشتیبانی")
    html = html.replace("مرکز راهنمای نرم‌افزار رسم کاسبی و پشتیبانی گروه تجاری الماس",
                        "مرکز راهنمایی و پشتیبانی رسم کاسبی و پشتیبانی گروه تجاری الماس")
    html = html.replace("راهنمای رسم کاسبی · نسخه مرجع ", "راهنمای رسم کاسبی · نسخه ")
    # Never show the internal publication/QA panel in the customer-facing site.
    html = re.sub(r'<section id="view-home-note"[^>]*>.*?</section>\s*', '', html, flags=re.S)
    html = html.replace("    const note = $('view-home-note'); if (note) note.hidden = name !== 'home';\n", "")
    html = html.replace("if(line.startsWith('📚 راهنمای')||line.startsWith('نسخهٔ راهنما:'))return;",
                        "if(line.startsWith('📚 راهنمای')||line.startsWith('نسخهٔ راهنما:')||line.startsWith('نسخه مرجع:'))return;")
    WEB_INDEX.write_text(html, encoding="utf-8")
    if DEPLOYMENT_PUBLIC_INDEX.parent.is_dir():
        DEPLOYMENT_PUBLIC_INDEX.write_text(html, encoding="utf-8")


def main():
    menu = load_json(KB / "menu_catalog.json")
    faq = load_json(KB / "faq_catalog.json")
    version = str((menu.get("reference_application") or {}).get("version") or "")
    if version != "0.17.323" or str(faq.get("version") or "") != version:
        raise SystemExit("The help source must target version 0.17.323; menu/FAQ versions do not match.")
    copied = sync_package_assets(menu, faq)
    web_payload = build_web_content(menu, faq)
    write_json(WEB_CONTENT, web_payload)
    sync_web_index(web_payload)
    guide_count = sum(len(c.get("articles", [])) for c in menu.get("categories", []))
    faq_count = sum(len(c.get("questions", [])) for c in faq.get("categories", []))
    print("Help center synchronized: version={}, guides={}, copied_article_files={}, faqs={}".format(version, guide_count, copied, faq_count))
    print("Desktop assets: {}".format(PACKAGE_KB.relative_to(ROOT)))
    print("Web content export: {}".format(WEB_CONTENT.relative_to(ROOT)))
    print("Web single-file app: {}".format(WEB_INDEX.relative_to(ROOT)))


if __name__ == "__main__":
    main()
