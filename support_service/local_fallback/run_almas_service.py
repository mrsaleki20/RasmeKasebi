# -*- coding: utf-8 -*-
from __future__ import print_function
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from almas_service.bot_runtime import AlmasServiceBot
from almas_service.bale_api import BaleAPIError
from almas_service.almas_connect_credentials import CredentialStoreError
from almas_service.instance_lock import InstanceLock, AlreadyRunningError


def main():
    log_dir = Path.home() / "AppData" / "Local" / "ALMAS" / "ALMASService" / "logs"
    try:
        import os
        local = os.environ.get("LOCALAPPDATA")
        if local:
            log_dir = Path(local) / "ALMAS" / "ALMASService" / "logs"
    except Exception:
        pass
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(str(log_dir / "service.log"), encoding="utf-8")
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[file_handler, console])
    print("\nالماس سرویس — اجرای آزمایشی ربات بله")
    print("برای توقف سرویس، Ctrl+C را بزنید.\n")
    try:
        lock = InstanceLock(log_dir.parent / "service.lock")
        lock.acquire()
        try:
            bot = AlmasServiceBot()
            bot.startup()
            print("اتصال موفق به بله: @{}".format(bot.bot_username))
            print("اکنون به ربات پیام /start بدهید.")
            bot.run_forever()
        finally:
            lock.release()
        return 0
    except AlreadyRunningError as exc:
        print(str(exc))
        return 4
    except (CredentialStoreError, BaleAPIError) as exc:
        print("سرویس اجرا نشد: {}".format(exc))
        return 2
    except KeyboardInterrupt:
        print("سرویس متوقف شد.")
        return 0
    except Exception as exc:
        print("خطای داخلی: {}".format(type(exc).__name__))
        logging.exception("service startup failed")
        return 3

if __name__ == "__main__":
    sys.exit(main())
