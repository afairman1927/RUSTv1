import os
import socket
from decimal import Decimal, InvalidOperation

import requests
from dotenv import load_dotenv

load_dotenv()

UDP_IP = os.getenv("ATHENA_UDP_IP", "127.0.0.1")
UDP_PORT = int(os.getenv("ATHENA_UDP_PORT", "5005"))
DEFAULT_QTY = int(os.getenv("ATHENA_ORDER_QTY", "1"))

ALPACA_API_KEY = os.getenv("ALPACA_API_KEY", "")
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY", "")
ALPACA_ENDPOINT = os.getenv("ALPACA_ENDPOINT", "https://paper-api.alpaca.markets").rstrip("/")
ALPACA_PAPER = os.getenv("ALPACA_PAPER", "true").strip().lower() in {"1", "true", "yes", "on"}


def alpaca_headers():
    return {
        "APCA-API-KEY-ID": ALPACA_API_KEY,
        "APCA-API-SECRET-KEY": ALPACA_SECRET_KEY,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def authenticate():
    if not ALPACA_API_KEY or not ALPACA_SECRET_KEY:
        print("[SNIPER] Missing Alpaca credentials in .env.")
        return False

    try:
        response = requests.get(
            f"{ALPACA_ENDPOINT}/v2/account",
            headers=alpaca_headers(),
            timeout=10,
        )
        if response.status_code != 200:
            print(f"[SNIPER] Alpaca auth failed: {response.status_code} {response.text}")
            return False

        account = response.json()
        print(
            f"[SNIPER] Authenticated with Alpaca account {account.get('account_number', 'unknown')} "
            f"status={account.get('status', 'unknown')} paper={ALPACA_PAPER}"
        )
        return True
    except Exception as exc:
        print(f"[SNIPER] Alpaca auth error: {exc}")
        return False


def place_option_order(symbol, side, qty, limit_price):
    payload = {
        "symbol": symbol,
        "qty": str(qty),
        "side": side.lower(),
        "type": "limit",
        "limit_price": str(limit_price),
        "time_in_force": "day",
    }

    response = requests.post(
        f"{ALPACA_ENDPOINT}/v2/orders",
        headers=alpaca_headers(),
        json=payload,
        timeout=10,
    )

    if response.status_code not in {200, 201}:
        print(f"[SNIPER] Order failed: {response.status_code} {response.text}")
        return None

    return response.json()


def parse_signal(message):
    parts = message.split(",")
    if len(parts) < 4:
        raise ValueError("Malformed signal")

    action = parts[0].strip().upper()
    symbol = parts[1].strip().upper()

    try:
        limit_price = Decimal(parts[2].strip())
    except InvalidOperation as exc:
        raise ValueError("Invalid price in signal") from exc

    confidence = parts[3].strip()
    return action, symbol, limit_price, confidence


def main():
    print("[SNIPER] Athena Sniper (Alpaca Paper) initializing...")

    if not authenticate():
        return

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((UDP_IP, UDP_PORT))
    sock.settimeout(1.0)
    print(f"[SNIPER] Listening for UDP signals on {UDP_IP}:{UDP_PORT}")
    print("[SNIPER] Press Ctrl+C to stop this listener.")

    try:
        while True:
            try:
                data, addr = sock.recvfrom(1024)
            except socket.timeout:
                continue
            message = data.decode("utf-8")
            print(f"\n[SNIPER] Received signal from {addr}: {message}")

            try:
                action, symbol, limit_price, confidence = parse_signal(message)
            except ValueError as exc:
                print(f"[SNIPER] {exc}")
                continue

            print(
                f"[SNIPER] Ready to submit {action} {DEFAULT_QTY} {symbol} "
                f"@ ${limit_price} confidence={confidence}"
            )

            confirm = input("[SNIPER] Confirm paper order? (y/n): ").strip().lower()
            if confirm != "y":
                print("[SNIPER] Order skipped.")
                continue

            order = place_option_order(
                symbol=symbol,
                side=action,
                qty=DEFAULT_QTY,
                limit_price=limit_price,
            )

            if order:
                print(
                    f"[SNIPER] Paper order accepted: id={order.get('id')} "
                    f"status={order.get('status')} symbol={order.get('symbol')}"
                )
    except KeyboardInterrupt:
        print("\n[SNIPER] Athena Sniper shutting down.")
    finally:
        sock.close()


if __name__ == "__main__":
    main()
