use chrono::{DateTime, Datelike, NaiveDate, NaiveTime, TimeZone, Utc};
use chrono_tz::Tz;
use serde::{Deserialize, Serialize};
use std::str::FromStr;

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
pub enum MarketRegime {
    Closed,
    PreMarket,
    RegularTradingHours,
    PostMarket,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MarketSchedule {
    pub exchange: String,
    pub timezone: String,
    /// Format: "YYYYMMDD:HHMM-HHMM;..." as per IBKR API
    pub trading_hours: String,
    /// Format: "YYYYMMDD:HHMM-HHMM;..." as per IBKR API
    pub liquid_hours: String,
}

impl MarketSchedule {
    pub fn new(exchange: String, timezone: String, trading_hours: String, liquid_hours: String) -> Self {
        Self {
            exchange,
            timezone,
            trading_hours,
            liquid_hours,
        }
    }

    /// Determine the current regime based on UTC time.
    pub fn get_current_regime(&self, now_utc: DateTime<Utc>) -> MarketRegime {
        let tz: Tz = match self.timezone.parse() {
            Ok(t) => t,
            Err(_) => return MarketRegime::Closed,
        };

        let local_now = now_utc.with_timezone(&tz);
        let date_str = local_now.format("%Y%m%d").to_string();
        let time_val = local_now.time();

        // 1. Check Liquid Hours (RTH)
        if let Some(rth_range) = self.get_range_for_date(&self.liquid_hours, &date_str) {
            if time_val >= rth_range.0 && time_val < rth_range.1 {
                return MarketRegime::RegularTradingHours;
            }
        }

        // 2. Check Trading Hours (Pre/Post)
        if let Some(total_range) = self.get_range_for_date(&self.trading_hours, &date_str) {
            if time_val >= total_range.0 && time_val < total_range.1 {
                // Determine if Pre or Post based on RTH
                if let Some(rth_range) = self.get_range_for_date(&self.liquid_hours, &date_str) {
                    if time_val < rth_range.0 {
                        return MarketRegime::PreMarket;
                    } else {
                        return MarketRegime::PostMarket;
                    }
                }
                // If no RTH defined but in trading hours, call it RTH for simplicity or Pre
                return MarketRegime::RegularTradingHours;
            }
        }

        MarketRegime::Closed
    }

    fn get_range_for_date(&self, schedule_str: &str, date_str: &str) -> Option<(NaiveTime, NaiveTime)> {
        // Schedule format: "20240422:0400-2000;20240423:0400-2000"
        for segment in schedule_str.split(';') {
            let parts: Vec<&str> = segment.split(':').collect();
            if parts.len() == 2 && parts[0] == date_str {
                let times: Vec<&str> = parts[1].split('-').collect();
                if times.len() == 2 {
                    let start = NaiveTime::parse_from_str(times[0], "%H%M").ok()?;
                    let end = NaiveTime::parse_from_str(times[1], "%H%M").ok()?;
                    return Some((start, end));
                }
            }
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::TimeZone;

    #[test]
    fn test_regime_detection() {
        let schedule = MarketSchedule::new(
            "CBOE".into(),
            "US/Eastern".into(),
            "20260422:0400-2000".into(), // 4am to 8pm
            "20260422:0930-1600".into(), // 9:30am to 4pm
        );

        // 9:45 AM ET on 2026-04-22
        let rth_time = Utc.with_ymd_and_hms(2026, 4, 22, 13, 45, 0).unwrap(); // UTC
        assert_eq!(schedule.get_current_regime(rth_time), MarketRegime::RegularTradingHours);

        // 8:00 AM ET on 2026-04-22
        let pre_time = Utc.with_ymd_and_hms(2026, 4, 22, 12, 0, 0).unwrap(); // UTC
        assert_eq!(schedule.get_current_regime(pre_time), MarketRegime::PreMarket);

        // 5:00 PM ET on 2026-04-22
        let post_time = Utc.with_ymd_and_hms(2026, 4, 22, 21, 0, 0).unwrap(); // UTC
        assert_eq!(schedule.get_current_regime(post_time), MarketRegime::PostMarket);

        // 11:00 PM ET on 2026-04-22
        let closed_time = Utc.with_ymd_and_hms(2026, 4, 23, 3, 0, 0).unwrap(); // UTC
        assert_eq!(schedule.get_current_regime(closed_time), MarketRegime::Closed);
    }
}
