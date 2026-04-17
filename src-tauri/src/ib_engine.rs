/// Execution Engine — manages broker connections and order routing.
///
/// Supports two brokers:
/// - **Alpaca (default)** — paper trading via REST API, no PFOF
/// - **IB (future)** — production trading via TWS/Gateway API
///
/// The broker is selected via ATHENA_BROKER env var (default: "alpaca").
/// The engine handles order placement, position monitoring, and the exit strategy loop.
use std::collections::HashMap;
use std::sync::Arc;

use parking_lot::RwLock;
use serde::{Deserialize, Serialize};
use tokio::sync::mpsc;

use crate::alpaca_executor::{AlpacaExecutor, OrderSide};
use crate::config::AthenaConfig;
use crate::exit_engine::{evaluate_exit, passes_commission_gate, ExitDecision};
use crate::position::{ExitReason, OpenPosition, PositionStatus, PositionSummary};
use crate::signal_rx::TradeSignal;

/// Connection status for the active broker.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub enum BrokerStatus {
    Disconnected,
    Connecting,
    Connected { broker: String, paper: bool },
    Error(String),
}

// Keep the old name as an alias for frontend compatibility
pub type IbConnectionStatus = BrokerStatus;

/// Events emitted by the execution engine to the UI.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type")]
pub enum EngineEvent {
    /// Broker connection status changed.
    IbStatus { status: BrokerStatus },
    /// A new position was opened.
    PositionOpened { position: OpenPosition },
    /// A position's quote was updated.
    PositionUpdated { position: OpenPosition },
    /// A position was closed.
    PositionClosed { position: OpenPosition },
    /// A signal was received from the brain but rejected.
    SignalRejected {
        symbol: String,
        reason: String,
    },
    /// A signal was received and an entry order placed.
    SignalAccepted {
        symbol: String,
        limit_price: f64,
    },
    /// Error in the engine.
    EngineError { message: String },
}

/// Shared state for all positions, accessible from multiple tasks.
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

    pub fn update_quote(&self, position_id: &str, bid: f64, ask: f64) {
        if let Some(pos) = self.positions.write().get_mut(position_id) {
            pos.update_quote(bid, ask);
        }
    }

    pub fn close_position(&self, position_id: &str, exit_price: f64, reason: ExitReason) {
        let removed = {
            let mut positions = self.positions.write();
            positions.remove(position_id)
        };

        if let Some(mut pos) = removed {
            pos.close(exit_price, reason);
            self.closed_positions.write().push(pos);
        }
    }

    pub fn get_summary(&self) -> PositionSummary {
        let open = self.positions.read();
        let closed = self.closed_positions.read();

        let all: Vec<OpenPosition> = open
            .values()
            .cloned()
            .chain(closed.iter().cloned())
            .collect();

        let total_net_pnl: f64 = all.iter().map(|p| p.net_pnl()).sum();
        let total_commission: f64 = all.iter().map(|p| p.total_commission()).sum();
        let total_gross_pnl: f64 = all.iter().map(|p| p.gross_pnl()).sum();

        PositionSummary {
            total_open: open.len(),
            total_closed: closed.len(),
            total_net_pnl,
            total_commission,
            total_gross_pnl,
            positions: all,
        }
    }

    pub fn force_close_all(&self) -> Vec<(String, f64)> {
        let ids_and_bids: Vec<(String, f64)> = self
            .positions
            .read()
            .iter()
            .map(|(id, pos)| (id.clone(), pos.current_bid))
            .collect();

        for (id, bid) in &ids_and_bids {
            self.close_position(id, *bid, ExitReason::ManualClose);
        }

        ids_and_bids
    }
}

/// The main execution engine that ties everything together.
pub struct ExecutionEngine {
    pub config: AthenaConfig,
    pub position_book: Arc<PositionBook>,
    pub broker_status: Arc<RwLock<BrokerStatus>>,
    pub event_tx: mpsc::UnboundedSender<EngineEvent>,
    next_order_id: Arc<RwLock<i32>>,
    alpaca: Option<Arc<AlpacaExecutor>>,
}

// Keep the old field name accessible for frontend compatibility
impl ExecutionEngine {
    pub fn ib_status(&self) -> &Arc<RwLock<BrokerStatus>> {
        &self.broker_status
    }
}

impl ExecutionEngine {
    pub fn new(
        config: AthenaConfig,
        event_tx: mpsc::UnboundedSender<EngineEvent>,
    ) -> Self {
        Self {
            config,
            position_book: Arc::new(PositionBook::new()),
            broker_status: Arc::new(RwLock::new(BrokerStatus::Disconnected)),
            event_tx,
            next_order_id: Arc::new(RwLock::new(1000)),
            alpaca: None,
        }
    }

    /// Get a handle to the Alpaca executor for async operations outside the engine lock.
    pub fn alpaca_handle(&self) -> Option<Arc<AlpacaExecutor>> {
        self.alpaca.clone()
    }

    /// Get handles needed for position sync (Alpaca executor + position book).
    pub fn alpaca_sync_handles(&self) -> Option<(Arc<AlpacaExecutor>, Arc<PositionBook>)> {
        self.alpaca.as_ref().map(|a| (a.clone(), self.position_book.clone()))
    }

    /// Connect to the configured broker (Alpaca by default, IB when ready).
    pub async fn connect_broker(&mut self) -> Result<(), String> {
        *self.broker_status.write() = BrokerStatus::Connecting;
        self.emit(EngineEvent::IbStatus {
            status: BrokerStatus::Connecting,
        });

        if self.config.is_alpaca() {
            self.connect_alpaca().await
        } else if self.config.is_ib() {
            self.connect_ib_stub().await
        } else {
            let err = format!("Unknown broker: {}. Use 'alpaca' or 'ib'.", self.config.broker);
            *self.broker_status.write() = BrokerStatus::Error(err.clone());
            self.emit(EngineEvent::IbStatus {
                status: BrokerStatus::Error(err.clone()),
            });
            Err(err)
        }
    }

    /// Connect to Alpaca paper trading.
    async fn connect_alpaca(&mut self) -> Result<(), String> {
        log::info!(
            "[ALPACA] Connecting to {} (paper={})",
            self.config.alpaca_endpoint,
            self.config.alpaca_paper
        );

        let executor = AlpacaExecutor::new(&self.config);

        // Authenticate
        match executor.authenticate().await {
            Ok(account) => {
                log::info!(
                    "[ALPACA] Authenticated: account={} status={} equity=${} buying_power=${}",
                    account.account_number.as_deref().unwrap_or("?"),
                    account.status.as_deref().unwrap_or("?"),
                    account.equity.as_deref().unwrap_or("?"),
                    account.buying_power.as_deref().unwrap_or("?"),
                );
                self.alpaca = Some(Arc::new(executor));

                let status = BrokerStatus::Connected {
                    broker: "Alpaca".into(),
                    paper: self.config.alpaca_paper,
                };
                *self.broker_status.write() = status.clone();
                self.emit(EngineEvent::IbStatus { status });

                Ok(())
            }
            Err(e) => {
                let err = format!("Alpaca authentication failed: {}", e);
                log::error!("[ALPACA] {}", err);
                *self.broker_status.write() = BrokerStatus::Error(err.clone());
                self.emit(EngineEvent::IbStatus {
                    status: BrokerStatus::Error(err.clone()),
                });
                Err(err)
            }
        }
    }

    /// IB connection stub — will be replaced with ibapi crate when ready.
    async fn connect_ib_stub(&self) -> Result<(), String> {
        let host = &self.config.ib_host;
        let port = self.config.ib_port;
        let client_id = self.config.ib_client_id;

        log::info!(
            "[IB] Connecting to {}:{} (client_id={}, paper={})",
            host, port, client_id, self.config.ib_paper
        );

        // ──────────────────────────────────────────────────────
        // STUB: In production, this becomes:
        //
        //   let client = ibapi::Client::connect(
        //       &format!("{}:{}", host, port),
        //       client_id,
        //   ).await.map_err(|e| format!("IB connect failed: {}", e))?;
        //
        //   self.ib_client = Some(client);
        // ──────────────────────────────────────────────────────

        tokio::time::sleep(tokio::time::Duration::from_millis(500)).await;

        let status = BrokerStatus::Connected {
            broker: "IB".into(),
            paper: self.config.ib_paper,
        };
        *self.broker_status.write() = status.clone();
        self.emit(EngineEvent::IbStatus { status });
        log::info!("[IB] Connected successfully (STUB MODE — IB API not yet integrated)");

        Ok(())
    }

    /// Disconnect from the active broker.
    pub async fn disconnect_broker(&mut self) {
        self.alpaca = None;
        *self.broker_status.write() = BrokerStatus::Disconnected;
        self.emit(EngineEvent::IbStatus {
            status: BrokerStatus::Disconnected,
        });
        log::info!("[ENGINE] Disconnected from broker");
    }

    // Keep old names for lib.rs compatibility
    pub async fn connect_ib(&mut self) -> Result<(), String> {
        self.connect_broker().await
    }

    pub async fn disconnect_ib(&mut self) {
        self.disconnect_broker().await
    }

    /// Process an incoming trade signal from the brain.
    pub fn process_signal(&self, signal: TradeSignal) {
        let is_connected = matches!(*self.broker_status.read(), BrokerStatus::Connected { .. });
        if !is_connected {
            self.emit(EngineEvent::SignalRejected {
                symbol: signal.symbol.clone(),
                reason: "Broker not connected".into(),
            });
            return;
        }

        // ── Commission gate (only applies when commission > 0) ──
        if self.config.exit_commission_per_contract > 0.0 {
            if !passes_commission_gate(
                signal.bid,
                signal.ask,
                self.config.order_qty,
                self.config.exit_commission_per_contract,
                self.config.exit_min_net_profit,
            ) {
                self.emit(EngineEvent::SignalRejected {
                    symbol: signal.symbol.clone(),
                    reason: format!(
                        "Spread too tight — insufficient edge after ${:.2}/contract commission. bid={:.2} ask={:.2}",
                        self.config.exit_commission_per_contract, signal.bid, signal.ask
                    ),
                });
                log::warn!(
                    "[ENGINE] Rejected {} — spread too thin for commission",
                    signal.symbol
                );
                return;
            }
        }

        // ── Check auto-execute ───────────────────────────────
        if !self.config.auto_execute {
            log::info!(
                "[ENGINE] Signal received but auto_execute=false. Logging only: {} {} @ {:.2}",
                signal.action, signal.symbol, signal.bid
            );
            self.emit(EngineEvent::SignalAccepted {
                symbol: signal.symbol.clone(),
                limit_price: signal.bid,
            });
            return;
        }

        // ── Create position ──────────────────────────────────
        let entry_price = signal.bid; // Buy at the BID (low end of wide spread)
        let mut position = OpenPosition::new(
            signal.symbol.clone(),
            signal.underlying.clone(),
            signal.opt_type.clone(),
            signal.source.clone(),
            self.config.order_qty,
            entry_price,
            signal.bid,
            signal.ask,
            self.config.exit_commission_per_contract,
        );

        // ── Assign order ID ─────────────────────────────────
        let order_id = {
            let mut id = self.next_order_id.write();
            let current = *id;
            *id += 1;
            current
        };
        position.entry_order_id = Some(order_id);

        let broker_name = self.config.broker.to_uppercase();
        log::info!(
            "[ENGINE] ENTRY via {}: {} {} {:.2} bid={:.2} ask={:.2} spread={:.4} qty={} order_id={}",
            broker_name,
            signal.symbol,
            signal.opt_type,
            entry_price,
            signal.bid,
            signal.ask,
            signal.spread_pct,
            self.config.order_qty,
            order_id
        );

        // Start as PendingEntry — broker confirmation promotes to Open
        position.status = PositionStatus::PendingEntry;

        self.emit(EngineEvent::SignalAccepted {
            symbol: signal.symbol.clone(),
            limit_price: entry_price,
        });

        self.position_book.add_position(position.clone());
        self.emit(EngineEvent::PositionOpened { position: position.clone() });

        // ── Route to broker asynchronously ───────────────────
        if self.config.is_alpaca() {
            if let Some(alpaca) = &self.alpaca {
                let alpaca = alpaca.clone();
                let book = self.position_book.clone();
                let event_tx = self.event_tx.clone();
                let pos_id = position.id.clone();
                let symbol = signal.symbol.clone();
                let qty = self.config.order_qty;

                tokio::spawn(async move {
                    match alpaca.place_order(&symbol, OrderSide::Buy, qty, entry_price).await {
                        Ok(order) => {
                            if let Some(pos) = book.positions.write().get_mut(&pos_id) {
                                pos.status = PositionStatus::Open;
                            }
                            log::info!(
                                "[ALPACA] BUY confirmed: id={} status={} symbol={}",
                                order.id.as_deref().unwrap_or("?"),
                                order.status.as_deref().unwrap_or("?"),
                                order.symbol.as_deref().unwrap_or("?"),
                            );
                            if let Some(pos) = book.positions.read().get(&pos_id) {
                                let _ = event_tx.send(EngineEvent::PositionUpdated {
                                    position: pos.clone(),
                                });
                            }
                        }
                        Err(e) => {
                            log::error!("[ALPACA] BUY failed for {}: {}", symbol, e);
                            book.positions.write().remove(&pos_id);
                            let _ = event_tx.send(EngineEvent::EngineError {
                                message: format!("Alpaca order failed for {}: {}", symbol, e),
                            });
                        }
                    }
                });
            }
        } else {
            // IB stub — mark as open immediately
            if let Some(pos) = self.position_book.positions.write().get_mut(&position.id) {
                pos.status = PositionStatus::Open;
            }
        }
    }

    /// Run the exit engine evaluation for all open positions.
    /// Call this on every quote update cycle.
    pub fn run_exit_cycle(&self) {
        let position_ids: Vec<String> = self
            .position_book
            .positions
            .read()
            .keys()
            .cloned()
            .collect();

        for position_id in position_ids {
            let decision = {
                let positions = self.position_book.positions.read();
                match positions.get(&position_id) {
                    Some(pos) => evaluate_exit(pos, &self.config),
                    None => continue,
                }
            };

            match decision {
                ExitDecision::SellNow {
                    price,
                    reason,
                    net_profit,
                } => {
                    let reason_str = format!("{:?}", reason);

                    let exit_order_id = {
                        let mut id = self.next_order_id.write();
                        let current = *id;
                        *id += 1;
                        current
                    };

                    // Grab the symbol before closing (needed for broker close call)
                    let symbol = {
                        let positions = self.position_book.positions.read();
                        positions.get(&position_id).map(|p| p.symbol.clone())
                    };

                    log::info!(
                        "[ENGINE] EXIT: {} @ {:.2} reason={} net_pnl={:.2} exit_order_id={}",
                        position_id,
                        price,
                        reason_str,
                        net_profit,
                        exit_order_id
                    );

                    // Close the position in the book
                    self.position_book
                        .close_position(&position_id, price, reason);

                    // Notify UI
                    if let Some(closed_pos) = self
                        .position_book
                        .closed_positions
                        .read()
                        .last()
                    {
                        self.emit(EngineEvent::PositionClosed {
                            position: closed_pos.clone(),
                        });
                    }

                    // Close on broker asynchronously
                    if self.config.is_alpaca() {
                        if let (Some(alpaca), Some(sym)) = (&self.alpaca, symbol) {
                            let alpaca = alpaca.clone();
                            let event_tx = self.event_tx.clone();
                            tokio::spawn(async move {
                                match alpaca.close_position(&sym).await {
                                    Ok(order) => {
                                        log::info!(
                                            "[ALPACA] EXIT confirmed: {} status={}",
                                            sym,
                                            order.status.as_deref().unwrap_or("?")
                                        );
                                    }
                                    Err(e) => {
                                        log::error!("[ALPACA] EXIT failed for {}: {}", sym, e);
                                        let _ = event_tx.send(EngineEvent::EngineError {
                                            message: format!("Failed to close {} on Alpaca: {}", sym, e),
                                        });
                                    }
                                }
                            });
                        }
                    }
                }
                ExitDecision::Hold => {}
            }
        }
    }

    /// Force-close all positions (emergency liquidation).
    pub fn force_close_all(&self) {
        let closed = self.position_book.force_close_all();
        for (id, bid) in &closed {
            log::warn!("[ENGINE] FORCE CLOSE: {} @ {:.2}", id, bid);
        }

        let summary = self.position_book.get_summary();
        log::info!(
            "[ENGINE] All positions closed. Net P&L: ${:.2}",
            summary.total_net_pnl
        );

        // Liquidate all on broker
        if self.config.is_alpaca() {
            if let Some(alpaca) = &self.alpaca {
                let alpaca = alpaca.clone();
                let event_tx = self.event_tx.clone();
                tokio::spawn(async move {
                    if let Err(e) = alpaca.close_all_positions().await {
                        log::error!("[ALPACA] Emergency liquidation on broker failed: {}", e);
                        let _ = event_tx.send(EngineEvent::EngineError {
                            message: format!("Alpaca emergency liquidation failed: {}", e),
                        });
                    }
                });
            }
        }
    }

    /// Get position summary for the UI.
    pub fn get_summary(&self) -> PositionSummary {
        self.position_book.get_summary()
    }

    fn emit(&self, event: EngineEvent) {
        let _ = self.event_tx.send(event);
    }
}

/// Sync the position book with Alpaca's actual position data.
/// Call this outside the engine lock to avoid blocking the exit engine.
pub async fn sync_alpaca_positions(
    alpaca: &AlpacaExecutor,
    book: &PositionBook,
) {
    match alpaca.get_positions().await {
        Ok(alpaca_positions) => {
            let mut positions = book.positions.write();
            for (_, pos) in positions.iter_mut() {
                if let Some(ap) = alpaca_positions.iter().find(|ap| ap.symbol == pos.symbol) {
                    if let Some(price_str) = &ap.current_price {
                        if let Ok(current_price) = price_str.parse::<f64>() {
                            if current_price > 0.0 {
                                pos.current_bid = current_price;
                                pos.current_ask = current_price;
                                pos.current_spread = 0.0;
                            }
                        }
                    }
                }
            }
            log::debug!(
                "[SYNC] Alpaca position sync — {} broker positions",
                alpaca_positions.len()
            );
        }
        Err(e) => {
            log::warn!("[SYNC] Alpaca position sync failed: {}", e);
        }
    }
}
