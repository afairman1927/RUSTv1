import socket
import time

# Athena Protocol: UDP Bridge (Sender)
# This script simulates the Brain sending signals to the Sniper.

UDP_IP = "127.0.0.1"
UDP_PORT = 5005

def main():
    print(f"🚀 Athena Brain initializing...")
    print(f"📡 Target UDP: {UDP_IP}:{UDP_PORT}")

    # Create a UDP socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    try:
        # Simulate generating signals
        for i in range(1, 6):
            # Format: ACTION,TICKER,PRICE,CONFIDENCE,TIMESTAMP
            signal = f"BUY,TQQQ,51.50,0.85,{time.time()}"
            
            # Send the signal encoded as UTF-8 bytes
            sock.sendto(bytes(signal, "utf-8"), (UDP_IP, UDP_PORT))
            print(f"[BRAIN] Sent signal: {signal}")
            
            time.sleep(1) # Simulate time between signals
            
    except KeyboardInterrupt:
        print("\n🛑 Athena Brain shutting down.")
    finally:
        sock.close()

if __name__ == "__main__":
    main()
