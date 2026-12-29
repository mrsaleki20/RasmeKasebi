# -*- coding: utf-8 -*-
"""Small, dependency-free Bale Bot API client for ALMAS Service."""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://tapi.bale.ai/bot{}"


class BaleAPIError(RuntimeError):
    def __init__(self, message, error_code=None):
        super().__init__(message)
        self.error_code = error_code


class BaleClient:
    def __init__(self, token, timeout=40, opener=None):
        if not token:
            raise ValueError("توکن بله ثبت نشده است.")
        self._token = token
        self.timeout = max(5, min(int(timeout), 60))
        self._opener = opener or urllib.request.urlopen
        self._ssl_context = ssl.create_default_context()

    def _request(self, method, params=None, http_method="POST"):
        url = BASE_URL.format(self._token) + "/" + method
        params = params or {}
        try:
            if http_method == "GET":
                query = urllib.parse.urlencode(params)
                if query:
                    url += "?" + query
                request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
                response = self._opener(request, timeout=self.timeout, context=self._ssl_context)
            else:
                body = json.dumps(params, ensure_ascii=False).encode("utf-8")
                request = urllib.request.Request(
                    url, data=body,
                    headers={"Content-Type": "application/json; charset=utf-8", "Accept": "application/json"},
                    method="POST",
                )
                response = self._opener(request, timeout=self.timeout, context=self._ssl_context)
            with response as handle:
                payload = json.loads(handle.read().decode("utf-8-sig") or "{}")
        except urllib.error.HTTPError as exc:
            code = getattr(exc, "code", None)
            if code == 401:
                raise BaleAPIError("توکن بله معتبر نیست یا دسترسی آن لغو شده است.", code)
            if code == 403:
                raise BaleAPIError("بله اجازه انجام این عملیات را نداد.", code)
            raise BaleAPIError("خطای ارتباط با بله (HTTP {}).".format(code), code)
        except (urllib.error.URLError, ssl.SSLError, OSError, TimeoutError, ValueError):
            raise BaleAPIError("ارتباط امن با بله برقرار نشد؛ اینترنت، پراکسی و ساعت ویندوز را بررسی کنید.")
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            code = payload.get("error_code") if isinstance(payload, dict) else None
            raise BaleAPIError("بله درخواست را نپذیرفت (کد {}).".format(code or "نامشخص"), code)
        return payload.get("result")

    def get_me(self):
        return self._request("getMe", {}, "GET")

    def delete_webhook(self):
        return self._request("deleteWebhook", {})

    def get_updates(self, offset=None, timeout=30, limit=50):
        params = {"timeout": max(1, min(int(timeout), 50)), "limit": max(1, min(int(limit), 100))}
        if offset is not None:
            params["offset"] = int(offset)
        return self._request("getUpdates", params, "GET") or []

    def send_message(self, chat_id, text, reply_markup=None, reply_to_message_id=None):
        payload = {"chat_id": chat_id, "text": str(text)[:4096]}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = int(reply_to_message_id)
        return self._request("sendMessage", payload)

    def copy_message(self, chat_id, from_chat_id, message_id, caption=None):
        payload = {"chat_id": chat_id, "from_chat_id": from_chat_id, "message_id": int(message_id)}
        if caption:
            payload["caption"] = str(caption)[:1024]
        return self._request("copyMessage", payload)

    def send_chat_action(self, chat_id, action="typing"):
        return self._request("sendChatAction", {"chat_id": chat_id, "action": action})

    def answer_callback_query(self, callback_query_id, text=None):
        payload = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = str(text)[:200]
        return self._request("answerCallbackQuery", payload)
