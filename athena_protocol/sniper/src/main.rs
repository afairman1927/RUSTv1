use tokio::net::UdpSocket;
use std::io;

#[tokio::main]
async fn main() -> io::Result<()> {
    // Bind the UDP socket to localhost on port 5005
    let sock = UdpSocket::bind("127.0.0.1:5005").await?;
    println!("🎯 Athena Sniper listening on {}", sock.local_addr()?);

    let mut buf = [0; 1024];

    loop {
        // Asynchronously wait for an incoming UDP packet
        let (len, addr) = sock.recv_from(&mut buf).await?;
        
        // Decode the UTF-8 payload
        let msg = String::from_utf8_lossy(&buf[..len]);
        println!("\n[SNIPER] Received packet from {:?}: {}", addr, msg);
        
        // Parse the comma-separated string: BUY,TQQQ,51.5,0.85,TIMESTAMP
        let parts: Vec<&str> = msg.split(',').collect();
        if parts.len() >= 4 {
            let action = parts[0];
            let ticker = parts[1];
            let price = parts[2];
            let confidence = parts[3];
            
            println!("   -> Action: {}", action);
            println!("   -> Ticker: {}", ticker);
            println!("   -> Target Price: {}", price);
            println!("   -> AI Confidence: {}", confidence);
            
            // TODO: Route to IBKR SmartRouting via ibapi
            println!("   -> [ACTION] Routing {} order for {} to IB Gateway...", action, ticker);
        } else {
            println!("   -> [WARNING] Malformed signal received.");
        }
    }
}
