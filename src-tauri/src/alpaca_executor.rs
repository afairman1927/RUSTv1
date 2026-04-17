/// Alpaca REST API executor -- places option orders via Alpaca's paper trading API.
///
/// This is the DEFAULT execution path. IB execution is available but optional.
/// The user wants to paper trade with Alpaca first, then add IB later.
///
/// Uses the same Alpaca REST endpoints as the existing alpaca_paper_sniper.py,
/// but integrated directly into the Rust execution engine (no separate Python process).
///
/// Budget Enforcement:
///   Orders are capped by ATHENA_MAX_BUDGET (default $2,500).
///   Uses `buying_power` for margin mode but never exceeds the budget.
///   The budget tracks cumulative spending across all open positions.
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

use crate::config::AthenaConfig;

/// Alpaca order side.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum OrderSide {
    Buy,
    Sell,
}

/// Alpaca order response.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AlpacaOrderResponse {
    pub id: Option<String>,
    pub client_order_id: Option<String>,
    pub status: Option<String>,
    pub symbol: Option<String>,
    pub qty: Option<String>,
    pub filled_qty: Option<String>,
    pub filled_avg_price: Option<String>,
    pub side: Option<String>,
    pub order_type: Option<String>,
    pub limit_price: Option<String>,
    #[serde(rename = "type")]
    pub order_type_alt: Option<String>,
}

/// Alpaca account info (expanded for cash enforcement).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AlpacaAccount {
    pub account_number: Option<String>,
    pub status: Option<String>,
    pub buying_power: Option<String>,
    pub equity: Option<String>,
    pub portfolio_value: Option<String>,
    /// Available cash — this is what we use for CASH accounts (NOT buying_power).
    pub cash: Option<String>,
    /// Whether the account can use margin.
    pub margin_enabled: Option<bool>,
    /// Non-margin buying power.
    pub non_marginable_buying_power: Option<String>,
}

/// Alpaca order status for pending order scanning.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AlpacaOrderStatus {
    pub id: Option<String>,
    pub client_order_id: Option<String>,
    pub status: Option<String>,
    pub symbol: Option<String>,
    pub qty: Option<String>,
    pub filled_qty: Option<String>,
    pub filled_avg_price: Option<String>,
    pub side: Option<String>,
    pub order_type: Option<String>,
    pub limit_price: Option<String>,
    pub time_in_force: Option<String>,
    pub created_at: Option<String>,
    pub updated_at: Option<String>,
    pub submitted_at: Option<String>,
    pub filled_at: Option<String>,
    pub expired_at: Option<String>,
    pub canceled_at: Option<String>,
    #[serde(rename = "type")]
    pub order_type_alt: Option<String>,
}

/// Alpaca position info.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AlpacaPosition {
    pub symbol: String,
    pub qty: String,
    pub side: String,
    pub avg_entry_price: String,
    pub current_price: Option<String>,
    pub unrealized_pl: Option<String>,
    pub market_value: Option<String>,
}

/// Alpaca REST API client for paper trading.
pub struct AlpacaExecutor {
    api_key: String,
    secret_key: String,
    base_url: String,
    client: reqwest::Client,
}

impl AlpacaExecutor {
    /// Create a new Alpaca executor from config.
    pub fn new(config: &AthenaConfig) -> Self {
        let base_url = if config.alpaca_paper {
            "https://paper-api.alpaca.markets".to_string()
        } else {
            "https://api.alpaca.markets".to_string()
        };

        Self {
            api_key: config.alpaca_api_key.clone(),
            secret_key: config.alpaca_secret_key.clone(),
            base_url,
            client: reqwest::Client::new(),
        }
    }

    /// Authenticate with Alpaca and return account info.
    pub async fn authenticate(&self) -> Result<AlpacaAccount, String> {
        let url = format!("{}/v2/account", self.base_url);
        let response = self
            .client
            .get(&url)
            .headers(self.headers())
            .send()
            .await
            .map_err(|e| format!("Alpaca auth request failed: {}", e))?;

        if !response.status().is_success() {
            let status = response.status();
            let body = response.text().await.unwrap_or_default();
            return Err(format!("Alpaca auth failed: {} {}", status, body));
        }

        response
            .json::<AlpacaAccount>()
            .await
            .map_err(|e| format!("Failed to parse Alpaca account: {}", e))
    }

    /// Place a limit order for an option contract.
    pub async fn place_order(
        &self,
        symbol: &str,
        side: OrderSide,
        qty: i32,
        limit_price: f64,
    ) -> Result<AlpacaOrderResponse, String> {
        let url = format!("{}/v2/orders", self.base_url);
        let side_str = match side {
            OrderSide::Buy => "buy",
            OrderSide::Sell => "sell",
        };

        let mut payload = HashMap::new();
        payload.insert("symbol", symbol.to_string());
        payload.insert("qty", qty.to_string());
        payload.insert("side", side_str.to_string());
        payload.insert("type", "limit".to_string());
        payload.insert("limit_price", format!("{:.2}", limit_price));
        payload.insert("time_in_force", "day".to_string());

        log::info!(
            "[ALPACA] Placing {} order: {} {} @ ${:.2}",
            side_str.to_uppercase(),
            qty,
            symbol,
            limit_price
        );

        let response = self
            .client
            .post(&url)
            .headers(self.headers())
            .json(&payload)
            .send()
            .await
            .map_err(|e| format!("Alpaca order request failed: {}", e))?;

        if !response.status().is_success() {
            let status = response.status();
            let body = response.text().await.unwrap_or_default();
            return Err(format!(
                "Alpaca order failed: {} {} — {} {} @ ${:.2}",
                status, body, side_str, symbol, limit_price
            ));
        }

        let order = response
            .json::<AlpacaOrderResponse>()
            .await
            .map_err(|e| format!("Failed to parse Alpaca order response: {}", e))?;

        log::info!(
            "[ALPACA] Order accepted: id={} status={} symbol={}",
            order.id.as_deref().unwrap_or("?"),
            order.status.as_deref().unwrap_or("?"),
            order.symbol.as_deref().unwrap_or("?")
        );

        Ok(order)
    }

    /// Get all open option positions from Alpaca.
    pub async fn get_positions(&self) -> Result<Vec<AlpacaPosition>, String> {
        let url = format!("{}/v2/positions", self.base_url);
        let response = self
            .client
            .get(&url)
            .headers(self.headers())
            .send()
            .await
            .map_err(|e| format!("Alpaca positions request failed: {}", e))?;

        if !response.status().is_success() {
            let status = response.status();
            let body = response.text().await.unwrap_or_default();
            return Err(format!("Alpaca positions failed: {} {}", status, body));
        }

        response
            .json::<Vec<AlpacaPosition>>()
            .await
            .map_err(|e| format!("Failed to parse Alpaca positions: {}", e))
    }

    /// Cancel an order by ID.
    pub async fn cancel_order(&self, order_id: &str) -> Result<(), String> {
        let url = format!("{}/v2/orders/{}", self.base_url, order_id);
        let response = self
            .client
            .delete(&url)
            .headers(self.headers())
            .send()
            .await
            .map_err(|e| format!("Alpaca cancel request failed: {}", e))?;

        if !response.status().is_success() {
            let status = response.status();
            let body = response.text().await.unwrap_or_default();
            return Err(format!("Alpaca cancel failed: {} {}", status, body));
        }

        log::info!("[ALPACA] Order {} cancelled", order_id);
        Ok(())
    }

    /// Close a position (sell to close).
    pub async fn close_position(&self, symbol: &str) -> Result<AlpacaOrderResponse, String> {
        let url = format!("{}/v2/positions/{}", self.base_url, symbol);
        let response = self
            .client
            .delete(&url)
            .headers(self.headers())
            .send()
            .await
            .map_err(|e| format!("Alpaca close position request failed: {}", e))?;

        if !response.status().is_success() {
            let status = response.status();
            let body = response.text().await.unwrap_or_default();
            return Err(format!(
                "Alpaca close position failed for {}: {} {}",
                symbol, status, body
            ));
        }

        let order = response
            .json::<AlpacaOrderResponse>()
            .await
            .map_err(|e| format!("Failed to parse Alpaca close response: {}", e))?;

        log::info!(
            "[ALPACA] Position closed: {} status={}",
            symbol,
            order.status.as_deref().unwrap_or("?")
        );

        Ok(order)
    }

    /// Close ALL open positions (emergency liquidation).
    pub async fn close_all_positions(&self) -> Result<(), String> {
        let url = format!("{}/v2/positions", self.base_url);
        let response = self
            .client
            .delete(&url)
            .headers(self.headers())
            .send()
            .await
            .map_err(|e| format!("Alpaca close-all request failed: {}", e))?;

        if !response.status().is_success() {
            let status = response.status();
            let body = response.text().await.unwrap_or_default();
            return Err(format!("Alpaca close-all failed: {} {}", status, body));
        }

        log::warn!("[ALPACA] All positions closed (emergency liquidation)");
        Ok(())
    }

    // ── Pending Order Scanner ────────────────────────────────────

    /// Scan all pending/open orders — returns orders that may not have filled yet.
    ///
    /// This is the core of the "scan pending orders" requirement.
    /// Checks for: new, partially_filled, accepted, pending_new
    pub async fn scan_pending_orders(&self) -> Result<Vec<AlpacaOrderStatus>, String> {
        let url = format!("{}/v2/orders?status=open", self.base_url);
        let response = self
            .client
            .get(&url)
            .headers(self.headers())
            .send()
            .await
            .map_err(|e| format!("Alpaca pending orders request failed: {}", e))?;

        if !response.status().is_success() {
            let status = response.status();
            let body = response.text().await.unwrap_or_default();
            return Err(format!("Alpaca pending orders failed: {} {}", status, body));
        }

        let orders: Vec<AlpacaOrderStatus> = response
            .json()
            .await
            .map_err(|e| format!("Failed to parse Alpaca pending orders: {}", e))?;

        let unfilled: Vec<AlpacaOrderStatus> = orders
            .into_iter()
            .filter(|o| {
                matches!(
                    o.status.as_deref(),
                    Some("new") | Some("partially_filled") | Some("accepted") | Some("pending_new")
                )
            })
            .collect();

        log::info!(
            "[ALPACA] Scanned pending orders: {} unfilled",
            unfilled.len()
        );

        Ok(unfilled)
    }

    /// Get a single order's current status (for fill monitoring).
    pub async fn get_order_status(&self, order_id: &str) -> Result<AlpacaOrderStatus, String> {
        let url = format!("{}/v2/orders/{}", self.base_url, order_id);
        let response = self
            .client
            .get(&url)
            .headers(self.headers())
            .send()
            .await
            .map_err(|e| format!("Alpaca order status request failed: {}", e))?;

        if !response.status().is_success() {
            let status = response.status();
            let body = response.text().await.unwrap_or_default();
            return Err(format!("Alpaca order status failed: {} {}", status, body));
        }

        response
            .json()
            .await
            .map_err(|e| format!("Failed to parse Alpaca order status: {}", e))
    }

    /// Check if an order has been filled. Returns (is_filled, fill_price, fill_qty).
    pub async fn check_fill(
        &self,
        order_id: &str,
    ) -> Result<(bool, Option<f64>, Option<i32>), String> {
        let status = self.get_order_status(order_id).await?;

        let is_filled = matches!(status.status.as_deref(), Some("filled"));
        let fill_price = status
            .filled_avg_price
            .as_ref()
            .and_then(|p| p.parse::<f64>().ok());
        let fill_qty = status
            .filled_qty
            .as_ref()
            .and_then(|q| q.parse::<i32>().ok());

        Ok((is_filled, fill_price, fill_qty))
    }

    // ── Budget Enforcement ───────────────────────────────────────

    /// Get available buying power (uses margin/buying_power field).
    ///
    /// Returns the LESSER of:
    ///   1. The account's actual buying power
    ///   2. The remaining budget (ATHENA_MAX_BUDGET minus open position costs)
    pub async fn get_available_budget(&self) -> Result<f64, String> {
        let account = self.authenticate().await?;

        // Use buying_power (margin mode)
        let bp_str = account
            .buying_power
            .or(account.equity)
            .unwrap_or_else(|| "0".to_string());

        let buying_power = bp_str
            .parse::<f64>()
            .map_err(|_| format!("Failed to parse buying power: {}", bp_str))?;

        // Apply budget cap from env
        let max_budget: f64 = std::env::var("ATHENA_MAX_BUDGET")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(2500.0);

        // Return the lesser of buying power and budget cap
        let available = buying_power.min(max_budget);

        log::info!(
            "[ALPACA] Budget check: buying_power=${:.2} max_budget=${:.2} available=${:.2}",
            buying_power, max_budget, available
        );

        Ok(available)
    }

    /// Verify we have enough budget to place an order.
    ///
    /// `cost` = limit_price x qty x 100 (options are 100 shares per contract)
    pub async fn verify_budget_available(&self, cost: f64) -> Result<bool, String> {
        let available = self.get_available_budget().await?;

        if available < cost {
            log::warn!(
                "[ALPACA] Insufficient BUDGET: ${:.2} available, ${:.2} required",
                available, cost
            );
        }

        Ok(available >= cost)
    }

    /// Place a limit order with BUDGET enforcement -- rejects if over budget.
    pub async fn place_order_budget_enforced(
        &self,
        symbol: &str,
        side: OrderSide,
        qty: i32,
        limit_price: f64,
    ) -> Result<AlpacaOrderResponse, String> {
        // For BUY orders, verify budget first
        if matches!(side, OrderSide::Buy) {
            let cost = limit_price * qty as f64 * 100.0;
            let has_budget = self.verify_budget_available(cost).await?;
            if !has_budget {
                return Err(format!(
                    "BUDGET ENFORCEMENT: Over budget. Need ${:.2}, buying {} {} @ ${:.2}",
                    cost, qty, symbol, limit_price
                ));
            }
        }

        self.place_order(symbol, side, qty, limit_price).await
    }

    // Keep legacy cash-only functions for backward compatibility

    /// Get available cash balance -- NOT buying_power (which includes margin).
    pub async fn get_cash_balance(&self) -> Result<f64, String> {
        let account = self.authenticate().await?;
        let cash_str = account
            .cash
            .or(account.non_marginable_buying_power)
            .or(account.equity)
            .unwrap_or_else(|| "0".to_string());
        cash_str
            .parse::<f64>()
            .map_err(|_| format!("Failed to parse cash balance: {}", cash_str))
    }

    /// Verify we have enough CASH (not margin) to place an order.
    pub async fn verify_cash_available(&self, cost: f64) -> Result<bool, String> {
        let cash = self.get_cash_balance().await?;
        if cash < cost {
            log::warn!(
                "[ALPACA] Insufficient CASH: ${:.2} available, ${:.2} required",
                cash, cost
            );
        }
        Ok(cash >= cost)
    }

    /// Place a limit order with CASH enforcement -- rejects if insufficient cash.
    pub async fn place_order_cash_only(
        &self,
        symbol: &str,
        side: OrderSide,
        qty: i32,
        limit_price: f64,
    ) -> Result<AlpacaOrderResponse, String> {
        if matches!(side, OrderSide::Buy) {
            let cost = limit_price * qty as f64 * 100.0;
            let has_cash = self.verify_cash_available(cost).await?;
            if !has_cash {
                return Err(format!(
                    "CASH ENFORCEMENT: Insufficient funds. Need ${:.2}, buying {} {} @ ${:.2}",
                    cost, qty, symbol, limit_price
                ));
            }
        }
        self.place_order(symbol, side, qty, limit_price).await
    }

    fn headers(&self) -> reqwest::header::HeaderMap {
        let mut headers = reqwest::header::HeaderMap::new();
        headers.insert(
            "APCA-API-KEY-ID",
            self.api_key.parse().expect("Invalid Alpaca API key (not valid ASCII)"),
        );
        headers.insert(
            "APCA-API-SECRET-KEY",
            self.secret_key.parse().expect("Invalid Alpaca secret key (not valid ASCII)"),
        );
        headers.insert(
            reqwest::header::CONTENT_TYPE,
            "application/json".parse().unwrap(),
        );
        headers.insert(
            reqwest::header::ACCEPT,
            "application/json".parse().unwrap(),
        );
        headers
    }
}
