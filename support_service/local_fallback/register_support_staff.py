# -*- coding: utf-8 -*-
from __future__ import print_function
import json
import os
from pathlib import Path


def main():
    root = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    directory = root / "ALMAS" / "ALMASService"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "staff_ids.json"
    current = []
    if target.exists():
        try:
            current = json.loads(target.read_text(encoding="utf-8")).get("staff_chat_ids", [])
        except Exception:
            current = []
    print("ثبت مسئولان پشتیبانی الماس")
    print("ابتدا مسئول باید در گفت‌وگوی خصوصی با ربات دستور /myid را بفرستد.")
    print("شناسه عددی نمایش داده‌شده را اینجا وارد کنید.")
    print("برای پایان، فقط Enter بزنید.\n")
    ids = set(str(x) for x in current if str(x).isdigit())
    while True:
        value = input("شناسه کارشناس: ").strip()
        if not value:
            break
        if not value.isdigit():
            print("شناسه باید فقط شامل رقم باشد.")
            continue
        ids.add(value)
        print("ثبت شد.")
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps({"staff_chat_ids": sorted(ids)}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(temp), str(target))
    print("\nتعداد کارشناسان ثبت‌شده: {}".format(len(ids)))
    print("فایل تنظیمات در فضای محلی حساب ویندوز ذخیره شد؛ در اختیار مشتری قرار ندهید.")

if __name__ == "__main__":
    main()
