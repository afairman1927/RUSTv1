import socket
import sys
import os
import requests

# Add the root directory to the Python path so we can import public_client.py
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from public_client import PublicAPIClient

UDP_IP = "127.0.0.1"
UDP_PORT = 5005
DEFAULT_QTY = 1  # ⚠️ SAFETY FIRST: Hardcoded to 1 share for initial live testing

# Telegram Bot Settings (Set these in your .env file or environment)
TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "")
TG_CHAT_ID = os.getenv("TG_CHAT_ID", "")

def send_telegram_message(message):
    """Sends a notification via Telegram Bot API."""
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("   -> [TG] Telegram credentials not set in .env. Skipping notification.")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TG_CHAT_ID, "text": message, "parse_mode": "HTML"}
    try:
        requests.post(url, json=payload, timeout=5)
    except Exception as e:
        print(f"   -> [TG] Failed to send Telegram message: {e}")

def main():
    print("🎯 Athena Sniper (Public.com Edition) initializing...")
    
    # Initialize the Public.com API Client
    client = PublicAPIClient()
    if not client.authenticate():
        print("❌ Failed to authenticate with Public.com. Check your .env file.")
        return
        
    print("✅ Successfully authenticated with Public.com API.")
    
    # Set up the UDP listener
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((UDP_IP, UDP_PORT))
    print(f"👂 Listening for UDP signals on {UDP_IP}:{UDP_PORT}...")

    try:
        while True:
            # Wait for a UDP packet from the Brain
            data, addr = sock.recvfrom(1024)
            msg = data.decode('utf-8')
            print(f"\n[SNIPER] Received signal from {addr}: {msg}")
            
            # Parse the signal: BUY,TQQQ,51.50,0.85,TIMESTAMP
            parts = msg.split(',')
            if len(parts) >= 4:
                action = parts[0].upper()  # BUY or SELL
                ticker = parts[1].upper()
                limit_price = float(parts[2])
                
                print(f"   -> Preparing to execute {action} {DEFAULT_QTY} {ticker} @ ${limit_price} on Public.com...")
                
                # 🛑 EXPLICIT USER CONFIRMATION
                confirm = input(f"⚠️ CONFIRM TRADE: {action} {DEFAULT_QTY} {ticker} @ ${limit_price}? (y/n): ")
                if confirm.lower() != 'y':
                    print("   -> 🛑 Trade cancelled by user.")
                    continue
                
                # 🚀 EXECUTE THE REAL TRADE
                response = client.place_order(
                    symbol=ticker,
                    side=action,
                    qty=DEFAULT_QTY,
                    limit_price=limit_price
                )
                
                if response:
                    print(f"   -> 🟢 Order Placed Successfully!")
                    print(f"   -> Details: {response}")
                    
                    # 📱 TELEGRAM NOTIFICATION AFTER TRADE
                    tg_msg = (
                        f"🟢 <b>ATHENA PROTOCOL: TRADE EXECUTED</b>\n\n"
                        f"<b>Action:</b> {action}\n"
                        f"<b>Ticker:</b> {ticker}\n"
                        f"<b>Quantity:</b> {DEFAULT_QTY}\n"
                        f"<b>Limit Price:</b> ${limit_price}\n"
                        f"<b>Broker:</b> Public.com"
                    )
                    send_telegram_message(tg_msg)
                else:
                    print(f"   -> 🔴 Order Failed.")
            else:
                print("   -> ⚠️ Malformed signal received.")
                
    except KeyboardInterrupt:
        print("\n🛑 Athena Sniper shutting down.")
    finally:
        sock.close()

if __name__ == "__main__":
    main()
