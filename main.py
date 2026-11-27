#!/usr/bin/env python3
"""Monitor NARAKA: BLADEPOINT Star items on Steam Community Market."""

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests

APP_ID = 1203220
CURRENCY = 3  # EUR
INTERVAL_SECONDS = 300  # 5 minutes
TARGET_PRICE_EUR = 500.00
REGION_FILTER = "Non-CN"
STATE_FILE = Path("naraka_star_prices.json")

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
    s = re.sub(r"[^0-9,.]", "", str(value).replace("\xa0", " ").strip())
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
    params = {
        "query": "Star -",
        "start": 0,
        "count": 100,
        "search_descriptions": 0,
        "sort_column": "popular",
        "sort_dir": "desc",
        "appid": APP_ID,
        "norender": 1,
        "currency": CURRENCY,
    }
    response = session.get(STEAM_URL, params=params, timeout=25)
    response.raise_for_status()
    data = response.json()
    if not data.get("success"):
        raise RuntimeError(f"Steam market returned success={data.get('success')}")

    items = {}
    for item in data.get("results", []):
        name = (item.get("hash_name") or item.get("name") or "").strip()
        if not name.startswith("Star -"):
            continue
        # Only include results whose market name explicitly says Non-CN.
        if REGION_FILTER.casefold() not in name.casefold():
            continue
        price_text = item.get("sell_price_text") or item.get("sell_price")
        price = price_to_number(price_text)
        if price is None:
            continue
        items[name] = {
            "price": price,
            "price_text": price_text,
            "listings": item.get("sell_listings"),
        }
    return items


def send_telegram(message):
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram credentials missing; message not sent.")
        print(message)
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    response = requests.post(
        url, data={"chat_id": CHAT_ID, "text": message}, timeout=20
    )
    response.raise_for_status()
    if not response.json().get("ok"):
        raise RuntimeError("Telegram API returned an unsuccessful response")


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            print("Could not read saved price history; starting fresh.")
    return {}


def main():
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError(
            "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID before starting."
        )

    session = requests.Session()
    session.headers.update(HEADERS)
    state = load_state()
    first_run = not bool(state)

    print(
        f"Monitoring NARAKA Star / {REGION_FILTER}; "
        f"target <= EUR {TARGET_PRICE_EUR:.2f}; every 5 minutes."
    )

    while True:
        try:
            items = fetch_star_items(session)
            now = datetime.now(timezone.utc).astimezone().strftime(
                "%Y-%m-%d %H:%M:%S %Z"
            )
            print(f"[{now}] Found {len(items)} matching items.")
            alerts = []

            for name, item in items.items():
                current = item["price"]
                previous_entry = state.get(name, {})
                previous = previous_entry.get("price")
                already_notified = previous_entry.get(
                    "below_target_notified", False
                )

                if current <= TARGET_PRICE_EUR and not already_notified:
                    alerts.append(
                        "ð¯ NARAKA Star target price reached\n"
                        f"{name}\nCurrent price: {item['price_text']}\n"
                        f"Target: EUR {TARGET_PRICE_EUR:.2f} or lower\n"
                        f"https://steamcommunity.com/market/listings/"
                        f"{APP_ID}/{quote(name)}"
                    )
                    already_notified = True
                elif current > TARGET_PRICE_EUR:
                    already_notified = False

                if previous is not None and current < float(previous) and not first_run:
                    drop = float(previous) - current
                    alerts.append(
                        "ð NARAKA Star price drop\n"
                        f"{name}\nCurrent: {item['price_text']}\n"
                        f"Previous: EUR {float(previous):.2f}\n"
                        f"Drop: EUR {drop:.2f}\n"
                        f"https://steamcommunity.com/market/listings/"
                        f"{APP_ID}/{quote(name)}"
                    )

                state[name] = {
                    "price": current,
                    "price_text": item["price_text"],
                    "checked_at": now,
                    "below_target_notified": already_notified,
                }

            STATE_FILE.write_text(
                json.dumps(state, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            first_run = False

            for alert in alerts:
                send_telegram(alert)
            if not alerts:
                print("No new alerts.")
        except requests.RequestException as exc:
            print(f"Network/Steam request error: {exc}")
        except (ValueError, RuntimeError, KeyError) as exc:
            print(f"Data/configuration error: {exc}")
        except Exception as exc:
            print(f"Unexpected error: {exc}")

        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
