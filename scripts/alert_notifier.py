import argparse
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path


def load_dotenv(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def send_webhook(webhook_url: str, message: str) -> None:
    payload = json.dumps({"text": message}, ensure_ascii=True).encode("utf-8")
    req = urllib.request.Request(
        url=webhook_url,
        method="POST",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as _:
        return


def send_telegram(bot_token: str, chat_id: str, message: str) -> None:
    query = urllib.parse.urlencode({"chat_id": chat_id, "text": message})
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage?{query}"
    req = urllib.request.Request(url=url, method="GET")
    with urllib.request.urlopen(req, timeout=10) as _:
        return


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Send alert via webhook or Telegram.")
    parser.add_argument("--message", required=True)
    parser.add_argument("--webhook-url", default=os.getenv("ALERT_WEBHOOK_URL", ""))
    parser.add_argument("--telegram-bot-token", default=os.getenv("TELEGRAM_BOT_TOKEN", ""))
    parser.add_argument("--telegram-chat-id", default=os.getenv("TELEGRAM_CHAT_ID", ""))
    args = parser.parse_args()

    if args.webhook_url:
        send_webhook(args.webhook_url, args.message)
        print("sent_via=webhook")
        return
    if args.telegram_bot_token and args.telegram_chat_id:
        send_telegram(args.telegram_bot_token, args.telegram_chat_id, args.message)
        print("sent_via=telegram")
        return

    raise SystemExit("No valid channel configured. Provide --webhook-url or Telegram token+chat_id.")


if __name__ == "__main__":
    main()
