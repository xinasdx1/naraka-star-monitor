
#!/usr/bin/env python3
# NARAKA Star Non-CN new listing monitor

import json
import os
import re
import time
import random
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import requests

APP_ID = 1203220
CURRENCY = 3  # EUR

SEARCH_QUERY = "Star -"
REGION_FILTER = "Non-CN"

MIN_PRICE_EUR = 500.0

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
                    seconds = (
                        retry_time - datetime.now(timezone.utc)
                    ).total_seconds()
                    return min(max(seconds, 1), 180)
                except (ValueError, TypeError):
                    pass

    return min(15 * (2 ** attempt), 120) + random.uniform(0, 3)


def steam_get(session, params):
    last_error = None

    for attempt in range(MAX_RETRIES + 1):
        response = None

        try:
            response = session.get(
                STEAM_URL,
                params=params,
                timeout=30
            )

            if response.status_code == 429 or response.status_code >= 500:
                if attempt < MAX_RETRIES:
                    delay = retry_delay(response, attempt)
                    print(
                        f"Steam HTTP {response.status_code}. "
                        f"Retry {attempt + 1}/{MAX_RETRIES} "
                        f"after {delay:.1f}s."
                    )
                    time.sleep(delay)
                    continue

            response.raise_for_status()
            return response

        except requests.RequestException as exc:
            last_error = exc

            if response is not None and response.status_code not in (429, 500, 502, 503, 504):
                raise

            if attempt < MAX_RETRIES:
                delay = retry_delay(response, attempt)
                print(
                    f"Steam request error. "
                    f"Retry {attempt + 1}/{MAX_RETRIES} "
                    f"after {delay:.1f}s: {exc}"
                )
                time.sleep(delay)
            else:
                raise RuntimeError(
                    f"Steam request failed after retries: {exc}"
                ) from exc

    raise RuntimeError(f"Steam request failed: {last_error}")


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

        time.sleep(PAGE_DELAY)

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
        raise RuntimeError(
            "History file is unreadable. "
            "Stopping to protect existing monitoring history."
        )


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

    # A failed or incomplete scan must never update history.
    current_items, total_count = fetch_star_items(session)
    current_names = set(current_items)

    # First successful run: save baseline without notifications.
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

    sent_count = 0
    skipped_count = 0

    for name in new_names:
        item = current_items[name]
        price = item["price"]

        # Only alert when the price is known and >= €500.
        if price is None or price < MIN_PRICE_EUR:
            skipped_count += 1
            print(
                f"Skipped: {name} "
                f"(price unavailable or below €{MIN_PRICE_EUR:.0f})"
            )
            continue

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

        # Save the notification state only after Telegram confirms delivery.
        send_telegram(session, message)

        previous_names.add(name)
        save_current(previous_names)

        sent_count += 1
        print(f"Telegram notification sent: {name}")

    # Update the full active-item baseline after a successful scan.
    save_current(current_names)

    print(
        f"Monitoring complete. "
        f"New items: {len(new_names)}; "
        f"notifications sent: {sent_count}; "
        f"below threshold/unavailable: {skipped_count}."
    )


if __name__ == "__main__":
    main()

