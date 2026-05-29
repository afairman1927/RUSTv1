use std::collections::HashMap;
use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::Arc;

use parking_lot::RwLock;
use serde::{Deserialize, Serialize};
use tokio::sync::mpsc;

use crate::config::AthenaConfig;
use crate::exit_engine::{evaluate_exit, ExitDecision};
use crate::position::{ExitReason, OpenPosition, PositionStatus, PositionSummary};
use crate::signal_rx::TradeSignal;

// ── IBAPI Imports ──────────────────────────────────────────────────────────
// NOTE: ibapi 2.x natively handles the inner Socket messaging loop asynchronously
// and does not use the Java-esque `EWrapper` trait. It provides a direct channel stream.
use ibapi::client::Client;
use ibapi::contracts::Contract;
use ibapi::orders::{Action, Order};

// ── Types & Events ─────────────────────────────────────────────────────────

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub enum BrokerStatus {
    Disconnected,
    Connecting,
    Connected { broker: String, paper: bool },
    Error(String),
}

pub type IbConnectionStatus = BrokerStatus;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type")]
pub enum EngineEvent {
    IbStatus { status: BrokerStatus },
    PositionOpened { position: OpenPosition },
    PositionUpdated { position: OpenPosition },
    PositionClosed { position: OpenPosition },
    SignalRejected { symbol: String, reason: String },
    SignalAccepted { symbol: String, limit_price: f64 },
    EngineError { message: String },
    PositionTriaged { triage: PositionTriage },
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub enum TriageCategory {
    Flush, // Orphan - Sell now
    Hold,  // Recognized or stable - Keep and manage
    Dig,   // Unknown/Complex - Flag for user
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PositionTriage {
    pub symbol: String,
    pub qty: f64,
    pub avg_cost: f64,
    pub market_price: f64,
    pub category: TriageCategory,
    pub reason: String,
}

#[derive(Debug)]
pub struct PositionBook {
    pub positions: RwLock<HashMap<String, OpenPosition>>,
    pub closed_positions: RwLock<Vec<OpenPosition>>,
}

impl PositionBook {
    pub fn new() -> Self {
        Self {
            positions: RwLock::new(HashMap::new()),
            closed_positions: RwLock::new(Vec::new()),
        }
    }

    pub fn add_position(&self, position: OpenPosition) {
        let id = position.id.clone();
        self.positions.write().insert(id, position);
    }

    pub fn close_position(&self, position_id: &str, exit_price: f64, reason: ExitReason) {
        if let Some(mut pos) = self.positions.write().remove(position_id) {
            pos.close(exit_price, reason);
            self.closed_positions.write().push(pos);
        }
    }

    pub fn get_summary(&self) -> PositionSummary {
        let open = self.positions.read();
        let closed = self.closed_positions.read();

        let all: Vec<OpenPosition> = open.values().cloned().chain(closed.iter().cloned()).collect();

        PositionSummary {
            total_open: open.len(),
            total_closed: closed.len(),
            total_net_pnl: all.iter().map(|p| p.net_pnl()).sum(),
            total_commission: all.iter().map(|p| p.total_commission()).sum(),
            total_gross_pnl: all.iter().map(|p| p.gross_pnl()).sum(),
            positions: all,
        }
    }

    pub fn force_close_all(&self) -> Vec<(String, f64)> {
        let ids_and_bids: Vec<(String, f64)> = self.positions.read().iter()
            .map(|(id, pos)| (id.clone(), pos.current_bid)).collect();

        for (id, bid) in &ids_and_bids {
            self.close_position(id, *bid, ExitReason::ManualClose);
        }
        ids_and_bids
    }
}

// ── Execution Engine ───────────────────────────────────────────────────────

pub struct ExecutionEngine {
    pub config: AthenaConfig,
    pub position_book: Arc<PositionBook>,
    pub broker_status: Arc<RwLock<BrokerStatus>>,
    pub event_tx: mpsc::UnboundedSender<EngineEvent>,
    
    /// Thread-safe sequence tracker mapping to IB's nextValidId
    pub next_order_id: Arc<AtomicI32>,
    pub ib_client: Option<Arc<Client>>,
    pub volume_detector: Arc<RwLock<crate::volume_detector::VolumeDetector>>,
    pub schedules: Arc<RwLock<HashMap<String, crate::schedule::MarketSchedule>>>,
}

impl ExecutionEngine {
    pub fn new(config: AthenaConfig, event_tx: mpsc::UnboundedSender<EngineEvent>) -> Self {
        Self {
            volume_detector: Arc::new(RwLock::new(crate::volume_detector::VolumeDetector::new(
                config.volume_bubble_threshold,
                config.min_open_interest as u64,
                30, // 30 minute window
            ))),
            config,
            position_book: Arc::new(PositionBook::new()),
            broker_status: Arc::new(RwLock::new(BrokerStatus::Disconnected)),
            event_tx,
            next_order_id: Arc::new(AtomicI32::new(1000)),
            ib_client: None,
            schedules: Arc::new(RwLock::new(HashMap::new())),
        }
    }

    pub fn ib_status(&self) -> &Arc<RwLock<BrokerStatus>> {
        &self.broker_status
    }

    pub fn ib_sync_handles(&self) -> Option<(Arc<Client>, Arc<PositionBook>)> {
        self.ib_client.as_ref().map(|c| (c.clone(), self.position_book.clone()))
    }

    pub async fn connect_broker(&mut self) -> Result<(), String> {
        *self.broker_status.write() = BrokerStatus::Connecting;
        self.emit(EngineEvent::IbStatus { status: BrokerStatus::Connecting });

        let host = format!("{}:{}", self.config.ib_host, self.config.ib_port);
        // Explicitly set as per Python Brain standard (101 is brain, 102 is Rust Execution core).
        let client_id = 102; 

        log::info!("[IB] Dialing TCP Socket {} (client_id={}, paper={})", host, client_id, self.config.ib_paper);

        // Subscribing to idiomatic native stream
        match Client::connect(&host, client_id).await {
            Ok(client) => {
                log::info!("[IB] Raw TCP Session Established with IB Gateway!");
                
                // Initialize execution order ID alignment from the live socket (Idiomatic v2.11 nextValidId sync)
                self.next_order_id.store(client.next_order_id(), Ordering::Release);
                
                let client_arc = Arc::new(client);
                self.ib_client = Some(client_arc.clone());

                let status = BrokerStatus::Connected {
                    broker: "IBKR Gateway".into(),
                    paper: self.config.ib_paper,
                };
                *self.broker_status.write() = status.clone();
                self.emit(EngineEvent::IbStatus { status });

                Ok(())
            }
            Err(e) => {
                let err = format!("IBKR TCP connection failed: {:?}", e);
                log::error!("[IB] {}", err);
                *self.broker_status.write() = BrokerStatus::Error(err.clone());
                self.emit(EngineEvent::IbStatus { status: BrokerStatus::Error(err.clone()) });
                Err(err)
            }
        }
    }

    pub async fn disconnect_broker(&mut self) {
        self.ib_client = None;
        *self.broker_status.write() = BrokerStatus::Disconnected;
        self.emit(EngineEvent::IbStatus { status: BrokerStatus::Disconnected });
        log::info!("[IB] Dropped TCP Connection");
    }

    // High performance sequential map bypassing lock congestion
    #[inline]
    fn next_order_id(&self) -> i32 {
        self.next_order_id.fetch_add(1, Ordering::SeqCst)
    }

    /// Critical Path: Receives signal, constructs contract, and instantly pushes to TCP Socket.
    /// Does not block, print heavy logs, or context swap.
    #[inline]
    pub fn process_signal(&self, signal: TradeSignal) {
        if !self.config.auto_execute {
            return;
        }

        let ib = match &self.ib_client {
            Some(client) => client,
            None => return,
        };

        // ── Volume Bubble Validation ──────────────────────────────
        let is_vix_strike = signal.underlying == "VIX";
        let passes_bubble_gate = if is_vix_strike {
            // For VIX, check for Mega-OI or active bubbles
            let detector = self.volume_detector.read();
            let oi = detector.open_interest(&signal.symbol);
            let has_bubble = detector.has_bubble(&signal.symbol);
            let is_mega = crate::volume_detector::is_mega_oi_strike(oi, self.config.min_open_interest_vix);
            
            has_bubble || is_mega
        } else {
            true // Default pass for other instruments for now
        };

        if !passes_bubble_gate && is_vix_strike {
            log::warn!("[ENGINE] Signal rejected: No volume bubble or Mega-OI detected for {}", signal.symbol);
            self.emit(EngineEvent::SignalRejected { 
                symbol: signal.symbol.clone(), 
                reason: "No volume bubble or Mega-OI strike".into() 
            });
            return;
        }

        if signal.action == "QUOTE" {
            // Update volume detector with the quote info
            {
                let mut detector = self.volume_detector.write();
                detector.update(crate::volume_detector::VolumeSnapshot {
                    symbol: signal.symbol.clone(),
                    traded_volume: 0, // Signal doesn't have cumulative volume yet, need to fetch
                    open_interest: 0, // Same here
                    bid_size: signal.bid_size as u32,
                    ask_size: signal.ask_size as u32,
                    timestamp: chrono::Utc::now(),
                });
            }

            let mut positions = self.position_book.positions.write();
            let mut matched = false;
            let mut updated_pos = None;
            for pos in positions.values_mut() {
                if pos.symbol == signal.symbol {
                    pos.update_quote(signal.bid, signal.ask);
                    matched = true;
                    updated_pos = Some(pos.clone());
                    break;
                }
            }
            if matched {
                if let Some(pos) = updated_pos {
                    self.emit(EngineEvent::PositionUpdated { position: pos });
                }
            }
            return;
        }

        let order_id = self.next_order_id();
        
        let contract = match parse_ib_contract(&signal.symbol) {
            Some(c) => c,
            None => {
                log::error!("[ENGINE] Failed to parse IB contract from symbol: {}", signal.symbol);
                return;
            }
        };
        
        let mut order = Order::default();
        order.order_id = order_id;
        order.action = Action::Buy;
        order.total_quantity = self.config.order_qty as f64;
        order.order_type = "LMT".to_string();
        order.limit_price = Some(signal.limit_price);
        order.tif = "DAY".to_string().into(); // changed to resting DAY order for spread scalping
        order.transmit = true;
        
        let mut position = OpenPosition::new(
            signal.symbol.clone(), signal.underlying.clone(), signal.opt_type.clone(),
            signal.source.clone(), self.config.order_qty, signal.bid, signal.bid, signal.ask,
            self.config.exit_commission_per_contract,
        );
        
        position.entry_order_id = Some(order_id);
        position.status = PositionStatus::PendingEntry;
        self.position_book.add_position(position.clone());
        self.emit(EngineEvent::PositionOpened { position });

        // Dispatch raw frame sequentially over Tokio context
        let ib_clone = ib.clone();
        tokio::spawn(async move {
            let _ = ib_clone.place_order(order_id, &contract, &order).await;
        });
    }

    pub fn run_exit_cycle(&self) {
        let position_ids: Vec<String> = self.position_book.positions.read().keys().cloned().collect();

        for position_id in position_ids {
            let decision = {
                let positions = self.position_book.positions.read();
                match positions.get(&position_id) {
                    Some(pos) => evaluate_exit(pos, &self.config),
                    None => continue,
                }
            };

            if let ExitDecision::SellNow { price, reason, net_profit: _ } = decision {
                let exit_order_id = self.next_order_id();
                let symbol = {
                    let positions = self.position_book.positions.read();
                    positions.get(&position_id).map(|p| p.symbol.clone())
                };

                self.position_book.close_position(&position_id, price, reason);

                // Re-draw book
                if let Some(closed_pos) = self.position_book.closed_positions.read().last() {
                    self.emit(EngineEvent::PositionClosed { position: closed_pos.clone() });
                }

                if let (Some(ib), Some(sym)) = (&self.ib_client, symbol) {
                    if let Some(contract) = parse_ib_contract(&sym) {
                        let mut order = Order::default();
                        order.order_id = exit_order_id;
                        order.action = Action::Sell;
                        order.total_quantity = 1.0;
                        order.order_type = "MKT".to_string();
                        order.transmit = true;

                        let ib_clone = ib.clone();
                        tokio::spawn(async move {
                            let _ = ib_clone.place_order(exit_order_id, &contract, &order).await;
                        });
                    }
                }
            }
        }
    }

    pub fn force_close_all(&self) {
        self.position_book.force_close_all();
    }

    pub fn get_summary(&self) -> PositionSummary {
        self.position_book.get_summary()
    }

    /// The "Porta Potty" (Portfolio Janitor).
    /// Triages existing IBKR positions against the internal book.
    pub async fn triage_portfolio(&self, ib_positions: Vec<(String, f64, f64, f64)>) -> Vec<PositionTriage> {
        let mut triages = Vec::new();
        let book = self.position_book.positions.read();

        for (symbol, qty, avg_cost, market_price) in ib_positions {
            // Check if we already have this in our book
            let is_tracked = book.values().any(|p| p.symbol == symbol);

            let (category, reason) = if is_tracked {
                (TriageCategory::Hold, "Already tracked by Athena".into())
            } else if symbol.contains("VIX") {
                // If it's a VIX option, we might want to "Hold" and adopt it
                (TriageCategory::Hold, "VIX Position - Adopting for management".into())
            } else if qty.abs() < 1.0 {
                // Dust positions
                (TriageCategory::Flush, "Fractional/Dust position - Reclaiming buying power".into())
            } else {
                // Unknown orphan
                (TriageCategory::Dig, "Orphan position - Manual review required".into())
            };

            let triage = PositionTriage {
                symbol: symbol.clone(),
                qty,
                avg_cost,
                market_price,
                category,
                reason,
            };

            triages.push(triage.clone());
            self.emit(EngineEvent::PositionTriaged { triage });
        }

        triages
    }

    /// Fetch and update market schedules from IBKR for all active exchanges.
    pub async fn refresh_market_schedules(&self) {
        let ib = match &self.ib_client {
            Some(c) => c,
            None => return,
        };

        for exchange in &self.config.active_exchanges {
            // In a real implementation, we would use reqContractDetails here.
            // ibapi 2.11.0 would return a stream of ContractDetails.
            log::info!("[ENGINE] Refreshing schedule for {}...", exchange);
            
            // Mock schedule update (logic would populate this from the stream)
            let mock_schedule = crate::schedule::MarketSchedule::new(
                exchange.clone(),
                "US/Eastern".into(), // Defaulting to US for now
                "20260422:0400-2000".into(),
                "20260422:0930-1600".into(),
            );
            
            self.schedules.write().insert(exchange.clone(), mock_schedule);
        }
    }

    fn emit(&self, event: EngineEvent) {
        let _ = self.event_tx.send(event);
    }
}

/// Instant OSI string to IBKR Contract translation algorithm string -> Object.
#[inline]
fn parse_ib_contract(symbol_str: &str) -> Option<Contract> {
    // Standard Option OSI format: TQQQ20260417C00063000 -> Symbol 'TQQQ', Expiry '20260417' Right 'C', Strike '63.0'
    let first_digit = symbol_str.find(|c: char| c.is_ascii_digit())?;
    let root = &symbol_str[..first_digit];
    let rest = &symbol_str[first_digit..];

    if rest.len() < 17 { return None; } 

    let expiry = &rest[..8];   
    let right = &rest[8..9];   
    let strike_str = &rest[9..];
    let strike = strike_str.parse::<f64>().ok()? / 1000.0;
    
    let mut contract = Contract::option(root, expiry, strike, right);
    contract.exchange = "SMART".into();
    contract.currency = "USD".into();
    Some(contract)
}
