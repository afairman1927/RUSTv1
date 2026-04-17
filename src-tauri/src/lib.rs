/// Athena Command Center — Tauri Application Entry Point
///
/// Registers all IPC commands that the React frontend can invoke,
/// manages the execution engine lifecycle, and handles events.
///
/// 3-Module Order Routing Architecture:
///   Module 1: candle_box + volume_detector + greeks_gate → OPRA Scanner
///   Module 2: stealth_bidder → Hidden-intent order placement
///   Module 3: exit_engine (upgraded) → Greeks-informed BOX exit scalper
mod alpaca_executor;
mod candle_box;
mod config;
mod exit_engine;
mod greeks_gate;
mod ib_engine;
mod pivot_strategy;
mod position;
mod process_mgr;
mod signal_rx;
mod stealth_bidder;
mod volume_detector;

use std::sync::Arc;

use config::AthenaConfig;
use ib_engine::{BrokerStatus, EngineEvent, ExecutionEngine};
use position::PositionSummary;
use process_mgr::{ProcessEvent, ProcessManager, ProcessStatus};


use serde_json::Value;
use tauri::{Emitter, State};
use tokio::sync::{mpsc, Mutex};

/// Shared application state accessible from all IPC commands.
struct AppState {
    engine: Arc<Mutex<ExecutionEngine>>,
    process_mgr: Arc<ProcessManager>,
    config: AthenaConfig,
}

// ─── IPC COMMANDS ────────────────────────────────────────────────

/// Connect to the configured broker (Alpaca by default).
#[tauri::command]
async fn connect_ib(state: State<'_, Arc<AppState>>) -> Result<String, String> {
    let mut engine = state.engine.lock().await;
    engine.connect_broker().await?;
    let broker = state.config.broker.to_uppercase();
    Ok(format!("Connected to {}", broker))
}

/// Disconnect from the active broker.
#[tauri::command]
async fn disconnect_ib(state: State<'_, Arc<AppState>>) -> Result<String, String> {
    let mut engine = state.engine.lock().await;
    engine.disconnect_broker().await;
    Ok("Disconnected".into())
}

/// Get broker connection status.
#[tauri::command]
async fn get_ib_status(state: State<'_, Arc<AppState>>) -> Result<BrokerStatus, String> {
    let engine = state.engine.lock().await;
    let status = engine.broker_status.read().clone();
    Ok(status)
}

/// Get all positions (open + closed) with P&L.
#[tauri::command]
async fn get_positions(state: State<'_, Arc<AppState>>) -> Result<PositionSummary, String> {
    let engine = state.engine.lock().await;
    Ok(engine.get_summary())
}

/// Force-close a specific position by ID.
#[tauri::command]
async fn force_exit(state: State<'_, Arc<AppState>>, position_id: String) -> Result<String, String> {
    let engine = state.engine.lock().await;
    let (bid, symbol) = {
        let positions = engine.position_book.positions.read();
        let pos = positions
            .get(&position_id)
            .ok_or_else(|| format!("Position {} not found", position_id))?;
        (pos.current_bid, pos.symbol.clone())
    };

    engine.position_book.close_position(
        &position_id,
        bid,
        position::ExitReason::ManualClose,
    );

    // Close on Alpaca
    if let Some(alpaca) = engine.alpaca_handle() {
        let sym = symbol.clone();
        tokio::spawn(async move {
            match alpaca.close_position(&sym).await {
                Ok(_) => log::info!("[ALPACA] Manual close sent: {}", sym),
                Err(e) => log::error!("[ALPACA] Manual close failed for {}: {}", sym, e),
            }
        });
    }

    Ok(format!("Position {} closed", position_id))
}

/// Emergency liquidate all open positions.
#[tauri::command]
async fn force_exit_all(state: State<'_, Arc<AppState>>) -> Result<String, String> {
    let engine = state.engine.lock().await;
    engine.force_close_all();
    Ok("All positions liquidated".into())
}

/// Start the Python brain engine.
#[tauri::command]
async fn start_brain(state: State<'_, Arc<AppState>>) -> Result<String, String> {
    state.process_mgr.start_brain().await?;
    Ok("Brain started".into())
}

/// Start the Python screener.
#[tauri::command]
async fn start_screener(state: State<'_, Arc<AppState>>) -> Result<String, String> {
    state.process_mgr.start_screener().await?;
    Ok("Screener started".into())
}

/// Stop a named process.
#[tauri::command]
async fn stop_process(
    state: State<'_, Arc<AppState>>,
    name: String,
) -> Result<String, String> {
    state.process_mgr.stop_process(&name).await?;
    Ok(format!("Process '{}' stopped", name))
}

/// Stop all managed processes.
#[tauri::command]
async fn stop_all_processes(state: State<'_, Arc<AppState>>) -> Result<String, String> {
    state.process_mgr.stop_all().await;
    Ok("All processes stopped".into())
}

/// Get process statuses.
#[tauri::command]
fn get_process_status(
    state: State<'_, Arc<AppState>>,
) -> std::collections::HashMap<String, ProcessStatus> {
    state.process_mgr.get_all_status()
}

/// Get current configuration.
#[tauri::command]
fn get_config(state: State<'_, Arc<AppState>>) -> Value {
    serde_json::to_value(&state.config).unwrap_or(Value::Null)
}

/// Run a single exit cycle (for testing / manual trigger).
#[tauri::command]
async fn run_exit_cycle(state: State<'_, Arc<AppState>>) -> Result<PositionSummary, String> {
    let engine = state.engine.lock().await;
    engine.run_exit_cycle();
    Ok(engine.get_summary())
}

// ─── APP ENTRY ───────────────────────────────────────────────────

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // Load config
    let config = AthenaConfig::from_env();

    log::info!(
        "[APP] Athena starting — broker={} paper={} auto_execute={}",
        config.broker,
        if config.is_alpaca() { config.alpaca_paper.to_string() } else { config.ib_paper.to_string() },
        config.auto_execute,
    );

    // Engine event channel
    let (engine_event_tx, mut engine_event_rx) = mpsc::unbounded_channel::<EngineEvent>();

    // Process event channel
    let (process_event_tx, mut process_event_rx) = mpsc::unbounded_channel::<ProcessEvent>();

    // Create execution engine
    let engine = Arc::new(Mutex::new(ExecutionEngine::new(config.clone(), engine_event_tx)));

    // Create process manager
    let process_mgr = Arc::new(ProcessManager::new(config.clone(), process_event_tx));

    // Shared app state
    let app_state = Arc::new(AppState {
        engine: engine.clone(),
        process_mgr: process_mgr.clone(),
        config: config.clone(),
    });

    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .setup(move |app| {
            // Set up logging
            if cfg!(debug_assertions) {
                app.handle().plugin(
                    tauri_plugin_log::Builder::default()
                        .level(log::LevelFilter::Info)
                        .build(),
                )?;
            }

            let handle = app.handle().clone();

            // Forward engine events to the React UI
            let engine_handle = handle.clone();
            tokio::spawn(async move {
                while let Some(event) = engine_event_rx.recv().await {
                    let event_name = match &event {
                        EngineEvent::IbStatus { .. } => "ib_status",
                        EngineEvent::PositionOpened { .. } => "position_opened",
                        EngineEvent::PositionUpdated { .. } => "position_updated",
                        EngineEvent::PositionClosed { .. } => "position_closed",
                        EngineEvent::SignalRejected { .. } => "signal_rejected",
                        EngineEvent::SignalAccepted { .. } => "signal_accepted",
                        EngineEvent::EngineError { .. } => "engine_error",
                    };
                    let _ = engine_handle.emit(event_name, &event);
                }
            });

            // Forward process events to the React UI
            let process_handle = handle.clone();
            tokio::spawn(async move {
                while let Some(event) = process_event_rx.recv().await {
                    let event_name = match &event {
                        ProcessEvent::StatusChanged { .. } => "process_status",
                        ProcessEvent::LogLine { .. } => "process_log",
                    };
                    let _ = process_handle.emit(event_name, &event);
                }
            });

            // Start the UDP signal listener
            let signal_config = config.clone();
            let signal_engine = engine.clone();
            tokio::spawn(async move {
                if let Err(e) = start_signal_listener_with_lock(&signal_config, signal_engine).await {
                    log::error!("[APP] Signal listener failed: {}", e);
                }
            });

            // Start the exit engine evaluation loop (runs every 500ms)
            let exit_engine = engine.clone();
            tokio::spawn(async move {
                loop {
                    {
                        let eng = exit_engine.lock().await;
                        eng.run_exit_cycle();
                    }
                    tokio::time::sleep(tokio::time::Duration::from_millis(500)).await;
                }
            });

            // Alpaca position sync (every 5 seconds) — updates prices without holding engine lock
            let sync_engine = engine.clone();
            tokio::spawn(async move {
                loop {
                    tokio::time::sleep(tokio::time::Duration::from_secs(5)).await;
                    let handles = {
                        let eng = sync_engine.lock().await;
                        eng.alpaca_sync_handles()
                    };
                    if let Some((alpaca, book)) = handles {
                        ib_engine::sync_alpaca_positions(&alpaca, &book).await;
                    }
                }
            });

            log::info!("[APP] Athena Command Center initialized");

            Ok(())
        })
        .manage(app_state)
        .invoke_handler(tauri::generate_handler![
            connect_ib,
            disconnect_ib,
            get_ib_status,
            get_positions,
            force_exit,
            force_exit_all,
            start_brain,
            start_screener,
            stop_process,
            stop_all_processes,
            get_process_status,
            get_config,
            run_exit_cycle,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

/// Signal listener adapted for Mutex-wrapped engine.
async fn start_signal_listener_with_lock(
    config: &AthenaConfig,
    engine: Arc<Mutex<ExecutionEngine>>,
) -> Result<(), String> {
    let bind_addr = format!("{}:{}", config.udp_ip, config.udp_port);
    let socket = tokio::net::UdpSocket::bind(&bind_addr)
        .await
        .map_err(|e| format!("Failed to bind UDP socket on {}: {}", bind_addr, e))?;

    log::info!(
        "[SIGNAL_RX] Listening for trade signals on UDP {}",
        bind_addr
    );

    let mut buf = [0u8; 2048];

    loop {
        match socket.recv_from(&mut buf).await {
            Ok((len, addr)) => {
                let message = String::from_utf8_lossy(&buf[..len]).to_string();
                log::debug!("[SIGNAL_RX] Received from {}: {}", addr, message);

                match signal_rx::TradeSignal::parse(&message) {
                    Ok(signal) => {
                        log::info!(
                            "[SIGNAL_RX] Parsed signal: {} {} @ {:.2} spread={:.4} bid={:.2} ask={:.2}",
                            signal.action, signal.symbol, signal.limit_price,
                            signal.spread_pct, signal.bid, signal.ask
                        );
                        let eng = engine.lock().await;
                        eng.process_signal(signal);
                    }
                    Err(e) => {
                        log::warn!("[SIGNAL_RX] Failed to parse signal: {} — raw: {}", e, message);
                    }
                }
            }
            Err(e) => {
                log::error!("[SIGNAL_RX] UDP recv error: {}", e);
                tokio::time::sleep(tokio::time::Duration::from_secs(1)).await;
            }
        }
    }
}
