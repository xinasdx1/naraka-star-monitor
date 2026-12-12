#!/usr/bin/env python3
# NARAKA Star Non-CN new item monitor
# Compatible with the existing naraka_star_seen.json format:
# {"active_item_names": [...]}

import json
import os
import re
import time
import random
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import requests

APP_ID = 1203220
CURRENCY = 3  # EUR

SEARCH_QUERY = "Star -"
REGION_FILTER = "Non-CN"

PAGE_SIZE = 100
MAX_RESULTS = 1000
MAX_RETRIES = 4
PAGE_DELAY = 2

STATE_FILE = Path("naraka_star_seen.json")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

STEAM_URL = "https://steamcommunity.com/market/search/render/"
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Referer": "https://steamcommunity.com/market/search?appid=1203220",
}


def price_to_number(value):
    if value is None:
        return None
    s = re.sub(r"[^0-9,.]", "", str(value).strip())
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def retry_delay(response, attempt):
    if response is not None:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return min(max(float(retry_after), 1), 180)
            except ValueError:
                try:
                    retry_time = parsedate_to_datetime(retry_after)
                    seconds = (retry_time - datetime.now(timezone.utc)).total_seconds()
                    return min(max(seconds, 1), 180)
                except (ValueError, TypeError):
                    pass
    return min(15 * (2 ** attempt), 120) + random.uniform(0, 3)


def steam_get(session, params):
    for attempt in range(MAX_RETRIES + 1):
        response = None
        try:
            response = session.get(STEAM_URL, params=params, timeout=30)
            if response.status_code == 429 or response.status_code >= 500:
                if attempt < MAX_RETRIES:
                    delay = retry_delay(response, attempt)
                    print(
                        f"Steam HTTP {response.status_code}; "
                        f"retry {attempt + 1}/{MAX_RETRIES} after {delay:.1f}s"
                    )
                    time.sleep(delay)
                    continue
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            if response is not None and response.status_code not in (429, 500, 502, 503, 504):
                raise
            if attempt < MAX_RETRIES:
                delay = retry_delay(response, attempt)
                print(f"Steam request error; retry after {delay:.1f}s: {exc}")
                time.sleep(delay)
            else:
                raise RuntimeError(f"Steam request failed after retries: {exc}") from exc
    raise RuntimeError("Steam request failed after retries.")


def fetch_star_items(session):
    found = {}
    total_count = 0

    for start in range(0, MAX_RESULTS, PAGE_SIZE):
        params = {
            "query": SEARCH_QUERY,
            "start": start,
            "count": PAGE_SIZE,
            "search_descriptions": 0,
            "sort_column": "name",
            "sort_dir": "asc",
            "appid": APP_ID,
            "norender": 1,
            "currency": CURRENCY,
        }
        print(f"Fetching Steam results: {start}")
        response = steam_get(session, params)
        data = response.json()

        if not data.get("success"):
            raise RuntimeError("Steam market search returned unsuccessful response.")

        total_count = int(data.get("total_count", total_count))
        results = data.get("results", [])
        if not results:
            break

        for item in results:
            name = (item.get("hash_name") or item.get("name") or "").strip()
            if not name.startswith("Star -"):
                continue
            if REGION_FILTER.casefold() not in name.casefold():
                continue

            listings = item.get("sell_listings")
            if listings is not None:
                try:
                    if int(listings) <= 0:
                        continue
                except (TypeError, ValueError):
                    pass

            price_text = (
                item.get("sell_price_text")
                or item.get("sell_price")
                or "价格暂不可用"
            )
            found[name] = {
                "price_text": str(price_text),
                "price": price_to_number(price_text),
                "listings": listings,
            }

        if start + PAGE_SIZE >= total_count:
            break
        time.sleep(PAGE_DELAY)

    return found, total_count


def load_previous():
    if not STATE_FILE.exists():
        return None
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        # Support both the user's existing file and the previous package format.
        if "active_item_names" in data:
            return set(data.get("active_item_names", []))
        if "seen" in data:
            return set(data.get("seen", []))
        raise ValueError("Unrecognized history format")
    except (json.JSONDecodeError, OSError, AttributeError, TypeError, ValueError) as exc:
        raise RuntimeError(
            "History file is unreadable or has an unknown format. "
            "Stopping to protect existing monitoring history."
        ) from exc


def save_current(names):
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "active_item_names": sorted(names),
    }
    STATE_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def send_telegram(session, message):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID.")
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    response = session.post(
        url,
        data={
            "chat_id": CHAT_ID,
            "text": message,
            "disable_web_page_preview": True,
        },
        timeout=20,
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(f"Telegram notification failed: {result}")


def main():
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("GitHub Secrets TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are missing.")

    session = requests.Session()
    session.headers.update(HEADERS)

    previous_names = load_previous()

    # Do not change history if Steam scan fails or returns an incomplete response.
    current_items, total_count = fetch_star_items(session)
    current_names = set(current_items)

    # First successful run: establish a baseline without mass notifications.
    if previous_names is None:
        save_current(current_names)
        print(
            f"Baseline saved: {len(current_names)} existing Star Non-CN items. "
            "No alerts sent on first run."
        )
        send_telegram(
            session,
            "✅ NARAKA Star Monitor 已启动。\n"
            f"首次扫描记录了 {len(current_names)} 个现有 Star Non-CN 商品。\n"
            "从下一次检查开始，只通知新出现的商品；没有 €500 价格门槛。"
        )
        return

    new_names = sorted(current_names - previous_names)
    print(
        f"Steam results: {total_count}; matching items: {len(current_names)}; "
        f"new items: {len(new_names)}."
    )

    sent_count = 0
    for name in new_names:
        item = current_items[name]
        listings = item["listings"]
        listing_text = f"\n在售数量：{listings}" if listings is not None else ""
        price_text = item["price_text"] or "价格暂不可用"

        message = (
            "🆕 NARAKA Star 新商品上架提醒\n"
            f"商品：{name}\n"
            f"当前最低价：{price_text}"
            f"{listing_text}\n"
            "版本筛选：Non-CN\n"
            f"https://steamcommunity.com/market/listings/"
            f"{APP_ID}/{quote(name, safe='')}"
        )

        # Only mark an item as notified after Telegram confirms successful delivery.
        send_telegram(session, message)
        previous_names.add(name)
        save_current(previous_names)
        sent_count += 1
        print(f"Telegram notification sent: {name}")
        time.sleep(1)

    # Keep only currently active names, matching the original script's behavior.
    save_current(current_names)

    print(
        f"Monitoring complete. New items: {len(new_names)}; "
        f"notifications sent: {sent_count}. No price threshold is used."
    )


if __name__ == "__main__":
    main()
