use std::env;
use std::io;
use std::sync::Arc;
use tokio::net::UdpSocket;

use ibapi::Client;
use ibapi::contracts::{Contract, Currency, Exchange, SecurityType, Symbol};
use ibapi::orders::{order_builder, Action};

// ─── Constants ────────────────────────────────────────────────────────────────
const UDP_PORT: u16 = 25005;
const DEFAULT_QTY: f64 = 1.0;

// ─── Broker Mode ──────────────────────────────────────────────────────────────
#[derive(Clone, Debug, PartialEq)]
enum BrokerMode {
    Ibkr,
    Public,
}

// ─── Entry Point ──────────────────────────────────────────────────────────────
#[tokio::main]
async fn main() -> io::Result<()> {
    let _ = dotenvy::dotenv();

    let broker_str = env::var("BROKER").unwrap_or_else(|_| "IBKR".to_string());
    let mode = match broker_str.trim().to_uppercase().as_str() {
        "PUBLIC" => BrokerMode::Public,
        _        => BrokerMode::Ibkr,
    };

    println!("╔══════════════════════════════════════════╗");
    println!("║     ATHENA SNIPER  —  EXECUTION ENGINE   ║");
    println!("╚══════════════════════════════════════════╝");
    println!("  Broker Mode : {:?}", mode);
    println!("  UDP Port    : {}", UDP_PORT);
    println!();

    // ── IBKR: open a persistent connection to IB Gateway ──────────────────────
    let ibkr_client: Option<Arc<Client>> = if mode == BrokerMode::Ibkr {
        let gw_host = env::var("IB_GATEWAY_HOST").unwrap_or_else(|_| "127.0.0.1".to_string());
        let gw_port = env::var("IB_GATEWAY_PORT").unwrap_or_else(|_| "4002".to_string());
        let addr    = format!("{}:{}", gw_host.trim(), gw_port.trim());

        println!("  Connecting to IB Gateway @ {} …", addr);
        match Client::connect(&addr, 100).await {
            Ok(client) => {
                println!("  ✅  Connected to IB Gateway!\n");
                Some(Arc::new(client))
            }
            Err(e) => {
                eprintln!("  ❌  IB Gateway connection failed: {}", e);
                eprintln!("      Is Gateway/TWS running with API enabled on port {}?", gw_port);
                eprintln!("      (Live Gateway = 4001 | Paper Gateway = 4002 | Live TWS = 7496 | Paper TWS = 7497)");
                return Err(io::Error::new(io::ErrorKind::ConnectionRefused, e.to_string()));
            }
        }
    } else {
        println!("  PUBLIC.COM mode — Rust sniper in standby.");
        println!("  Start public_sniper.py in another terminal.\n");
        None
    };

    // ── Bind UDP socket with resilience loop ────────────────────────────────────
    let bind_addr = format!("127.0.0.1:{}", UDP_PORT);
    let mut retry_count = 0;
    let mut retry_delay_ms = 100u64;

    loop {
        match UdpSocket::bind(&bind_addr).await {
            Ok(sock) => {
                println!("👂  Listening for Brain signals on {} …\n", bind_addr);
                signal_receive_loop(&sock, &ibkr_client, &mode).await;
                // If signal loop ends (shouldn't in normal operation), rebind
                println!("[SNIPER] Signal loop ended, attempting to rebind socket...");
                retry_count = 0;
                retry_delay_ms = 100;
            }
            Err(e) => {
                retry_count += 1;
                eprintln!("[SNIPER] 🔴 Failed to bind socket: {} (attempt {})", e, retry_count);
                eprintln!("         Retrying in {}ms...", retry_delay_ms);

                tokio::time::sleep(tokio::time::Duration::from_millis(retry_delay_ms)).await;

                // Exponential backoff: cap at 30 seconds between retries
                retry_delay_ms = std::cmp::min(retry_delay_ms * 2, 30000);
            }
        }
    }
}

// ─── Signal Receive Loop (resilient to transient errors) ─────────────────────
async fn signal_receive_loop(sock: &UdpSocket, ibkr_client: &Option<Arc<Client>>, mode: &BrokerMode) {
    let mut buf = [0u8; 1024];
    let mut consecutive_errors = 0;

    loop {
        match sock.recv_from(&mut buf).await {
            Ok((len, addr)) => {
                consecutive_errors = 0;  // Reset error counter on success
                let msg = String::from_utf8_lossy(&buf[..len]).trim().to_string();
                if msg.is_empty() { continue; }

                println!("[SNIPER] ⚡  Signal from {:?} → {}", addr, msg);

                // Format: ACTION,OSI_SYMBOL,LIMIT_PRICE,CONFIDENCE,TIMESTAMP
                //   e.g.  BUY,VIX   260521P00020000,1.35,1.0,1716123456.789
                let parts: Vec<&str> = msg.splitn(6, ',').collect();
                if parts.len() < 4 {
                    println!("   -> ⚠️   Malformed signal — skipping.\n");
                    continue;
                }

                let action      = parts[0].trim().to_uppercase();
                let symbol      = parts[1].trim().to_string();
                let limit_price: f64 = parts[2].trim().parse().unwrap_or(0.0);
                let confidence: f64  = parts[3].trim().parse().unwrap_or(0.0);
                // QTY: optional field 6 from the brain. Clamp [1,10], floor to
                // whole contracts (IBKR options cannot be fractional). Missing
                // field -> DEFAULT_QTY, preserving old single-contract behavior.
                let qty_raw: f64 = if parts.len() >= 6 {
                    parts[5].trim().parse::<f64>().unwrap_or(DEFAULT_QTY).max(1.0).min(10.0)
                } else {
                    DEFAULT_QTY
                };
                let qty: i64 = qty_raw.floor() as i64;
                let qty: i64 = if qty < 1 { 1 } else { qty };

                println!("   -> Action     : {}", action);
                println!("   -> Symbol     : {}", symbol);
                println!("   -> Limit      : ${:.4}", limit_price);
                println!("   -> Confidence : {:.3}", confidence);
                println!("   -> Qty        : {} contracts", qty);

                match mode {
                    BrokerMode::Ibkr => {
                        if let Some(ref client) = ibkr_client {
                            let client_ref = Arc::clone(client);
                            tokio::spawn(async move {
                                execute_ibkr(client_ref, action, symbol, limit_price, qty as f64).await;
                            });
                        }
                    }
                    BrokerMode::Public => {
                        println!("   -> [INFO] BROKER=PUBLIC set — stop this and run public_sniper.py.\n");
                    }
                }
            }
            Err(e) => {
                consecutive_errors += 1;
                eprintln!("[SNIPER] 🟠 Receive error: {} (error #{} in a row)", e, consecutive_errors);

                // If we're getting hammered with errors, back off briefly
                if consecutive_errors > 5 {
                    eprintln!("[SNIPER] Too many consecutive errors, brief backoff...");
                    tokio::time::sleep(tokio::time::Duration::from_millis(500)).await;
                    consecutive_errors = 0;  // Reset after backoff
                }
                // Continue listening — don't give up!
            }
        }
    }
}

// ─── IBKR Order Execution ─────────────────────────────────────────────────────
async fn execute_ibkr(client: Arc<Client>, action: String, symbol: String, limit_price: f64, qty: f64) {
    println!("   -> [IBKR] 🚀  Routing {} x{} {} @ ${:.4} …", action, qty, symbol, limit_price);

    // OSI/local symbol (>10 chars or has spaces) → VIX options on CBOE
    // Short ticker → equity fallback via SMART routing
    let contract = if symbol.len() > 10 || symbol.contains(' ') {
        Contract {
            local_symbol:  symbol.clone(),
            security_type: SecurityType::Other("OPT".to_string()),
            exchange:      Exchange("CBOE".to_string()),
            currency:      Currency("USD".to_string()),
            ..Contract::default()
        }
    } else {
        Contract {
            symbol:        Symbol(symbol.clone()),
            security_type: SecurityType::Other("STK".to_string()),
            exchange:      Exchange("SMART".to_string()),
            currency:      Currency("USD".to_string()),
            ..Contract::default()
        }
    };

    let order_action = match action.as_str() {
        "BUY"  => Action::Buy,
        "SELL" => Action::Sell,
        other  => {
            println!("   -> [IBKR] ⚠️   Unknown action '{}' — skipping.\n", other);
            return;
        }
    };

    let mut order = order_builder::limit_order(order_action, qty, limit_price);
    // CRITICAL for GTH (8:15 PM-9:25 AM ET): without outside_rth=true, IBKR
    // HOLDS the order until 9:30 AM RTH and the overnight fill never happens.
    // VIX options trade GTH + Curb + RTH, so we always allow outside-RTH fills.
    order.outside_rth = true;
    let order_id = client.next_order_id();

    match client.place_order(order_id, &contract, &order).await {
        Ok(_)  => println!("   -> [IBKR] ✅  Order #{} placed: {} {} @ ${:.4}\n", order_id, action, symbol, limit_price),
        Err(e) => println!("   -> [IBKR] ❌  place_order failed: {}\n", e),
    }
}
