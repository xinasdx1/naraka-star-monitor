
#!/usr/bin/env python3
# NARAKA Star Non-CN new listing monitor

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests

APP_ID = 1203220
CURRENCY = 3  # EUR
SEARCH_QUERY = "Star -"
REGION_FILTER = "Non-CN"
PAGE_SIZE = 100
MAX_RESULTS = 1000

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

        response = session.get(
            STEAM_URL,
            params=params,
            timeout=30
        )
        response.raise_for_status()

        data = response.json()

        if not data.get("success"):
            raise RuntimeError("Steam market search failed.")

        total_count = int(data.get("total_count", total_count))
        results = data.get("results", [])

        if not results:
            break

        for item in results:
            name = (
                item.get("hash_name")
                or item.get("name")
                or ""
            ).strip()

            # Only explicitly marked Star Non-CN items
            if not name.startswith("Star -"):
                continue

            if REGION_FILTER.casefold() not in name.casefold():
                continue

            listings = item.get("sell_listings")

            if listings is not None and int(listings) <= 0:
                continue

            price_text = (
                item.get("sell_price_text")
                or item.get("sell_price")
                or "价格暂不可用"
            )

            found[name] = {
                "price_text": price_text,
                "price": price_to_number(price_text),
                "listings": listings,
            }

        if start + PAGE_SIZE >= total_count:
            break

    return found, total_count


def load_previous():
    if not STATE_FILE.exists():
        return None

    try:
        data = json.loads(
            STATE_FILE.read_text(encoding="utf-8")
        )
        return set(data.get("active_item_names", []))

    except (json.JSONDecodeError, OSError, AttributeError):
        print("History file unreadable. Starting a new baseline.")
        return None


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
        raise RuntimeError(
            "Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID."
        )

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

    if not response.json().get("ok"):
        raise RuntimeError("Telegram notification failed.")


def main():
    session = requests.Session()
    session.headers.update(HEADERS)

    previous_names = load_previous()

    current_items, total_count = fetch_star_items(session)
    current_names = set(current_items)

    # First run: save existing items without sending alerts
    if previous_names is None:
        save_current(current_names)
        print(
            f"Baseline saved: {len(current_names)} existing "
            "Star Non-CN items. No alerts sent."
        )
        return

    new_names = sorted(current_names - previous_names)

    print(
        f"Steam results: {total_count}; "
        f"matching items: {len(current_names)}; "
        f"new items: {len(new_names)}."
    )

    for name in new_names:
        item = current_items[name]

        listing_text = ""
        if item["listings"] is not None:
            listing_text = f"\n在售数量：{item['listings']}"

        message = (
            "🆕 NARAKA Star 新商品上架提醒\n"
            f"商品：{name}\n"
            f"当前价格：{item['price_text']}"
            f"{listing_text}\n"
            "版本筛选：Non-CN\n"
            f"https://steamcommunity.com/market/listings/"
            f"{APP_ID}/{quote(name, safe='')}"
        )

        # Save only after Telegram confirms successful delivery
        send_telegram(session, message)

        previous_names.add(name)
        save_current(previous_names)

        print(f"Telegram notification sent: {name}")

    if not new_names:
        print("No newly detected items.")


if __name__ == "__main__":
    main()
