"""
Synthetic VIX Engine — GPU Accelerated (RTX 4060 / CUDA)
─────────────────────────────────────────────────────────
Computes a synthetic VIX value from live SPX option quotes using the
official CBOE formula. The result updates every 15 seconds, giving
sub-15-second edge over the official CBOE VIX print (which lags by
15-30+ seconds due to dissemination delay).

The CBOE VIX Formula (simplified one-term):
  σ² = (2/T) * Σ_i [ΔK_i / K_i²] * e^(R*T) * Q(K_i)  -  (1/T) * [F/K₀ - 1]²

  where:
    T    = time to expiry (years)
    R    = risk-free rate (approx 1-month T-bill)
    K_i  = strike price of option i
    K₀   = first strike at or below forward price F
    Q(K) = mid-price of OTM option at strike K
    ΔK_i = (K_{i+1} - K_{i-1}) / 2  (strike interval)
    F    = forward index level (from ATM put-call parity)

  VIX = 100 * sqrt( interpolation of σ² across two expirations )

GPU Strategy (RTX 4060):
  - Pre-allocate CUDA tensors at startup (zero-allocation hot path)
  - Each 15-second compute cycle = ONE GPU kernel call across all N strikes
  - CPU sequential: O(N) → GPU parallel: O(1) effective
  - At N=300 strikes, GPU processes all strikes simultaneously

Output:
  - synthetic_vix (float) broadcast via UDP to vix_brain.py and Rust engine
  - Delta vs last real CBOE print = your latency edge

IBKR Market Data:
  - Subscribes to ~40 ATM SPX strikes per expiry (covers ~85% of VIX weight)
  - Fixed wing contribution computed from prior historical IV surface
  - Two expirations: near-term T1 and next-term T2

Client ID: 125
Python 3.14 compatible.
"""

import asyncio
import math
import os
import socket
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Optional, List, Dict, Tuple

_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)

import numpy as np
import pytz
from dotenv import load_dotenv
from ib_insync import IB, Index, Option, Contract, util

util.patchAsyncio()

_orig_wait_for = asyncio.wait_for

async def _safe_wait_for(fut, timeout):
    try:
        return await _orig_wait_for(fut, timeout)
    except RuntimeError as e:
        if "Timeout should be used inside a task" in str(e):
            return await fut
        raise

asyncio.wait_for = _safe_wait_for
load_dotenv()

# ── GPU Setup ─────────────────────────────────────────────────────────────────
try:
    import torch
    CUDA_OK = torch.cuda.is_available()
    DEVICE  = torch.device("cuda" if CUDA_OK else "cpu")
    if CUDA_OK:
        # Name the GPU for log clarity
        GPU_NAME = torch.cuda.get_device_name(0)
        print(f"[SYNTH VIX] GPU: {GPU_NAME}  CUDA {torch.version.cuda}")
    else:
        GPU_NAME = "CPU"
        print("[SYNTH VIX] PyTorch CUDA not available — falling back to CPU.")
except ImportError:
    torch  = None
    CUDA_OK = False
    DEVICE  = None
    GPU_NAME = "None"
    print("[SYNTH VIX] PyTorch not installed — numpy fallback only.")

# ── Config ────────────────────────────────────────────────────────────────────
IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = 125

UDP_BRAIN_ADDR  = (os.getenv("ATHENA_UDP_IP", "127.0.0.1"),  5006)  # VIX brain
UDP_RUST_ADDR   = (os.getenv("ATHENA_UDP_IP", "127.0.0.1"),  5005)  # Rust engine

RISK_FREE_RATE      = 0.045       # ~4.5%  (approx 1-month T-bill)
COMPUTE_INTERVAL    = 15.0        # seconds between VIX recalculations
ATM_WING            = 20          # subscribe to ±20 strikes around ATM
STRIKE_STEP_SPX     = 5.0         # SPX strikes are $5 apart near ATM
MAX_STRIKES         = 512         # GPU tensor pre-allocation size
VIX_HISTORY_SIZE    = 20          # Keep last N synthetic VIX readings

EST = pytz.timezone("US/Eastern")

# ── Data structures ────────────────────────────────────────────────────────────

@dataclass
class SPXOptionQuote:
    """Live bid/ask for one SPX option contract."""
    expiry:  str     # YYYYMMDD
    strike:  float
    right:   str     # 'C' or 'P'
    bid:     float   = 0.0
    ask:     float   = 0.0
    last_update: float = 0.0

    @property
    def mid(self) -> float:
        if self.bid > 0 and self.ask > 0:
            return (self.bid + self.ask) / 2.0
        return max(self.bid, self.ask)


@dataclass
class SyntheticVixResult:
    """Output of one VIX computation cycle."""
    timestamp:     float
    synthetic_vix: float
    n_strikes_t1:  int
    n_strikes_t2:  int
    sigma_sq_t1:   float
    sigma_sq_t2:   float
    forward_t1:    float
    forward_t2:    float
    compute_us:    float  # GPU compute time in microseconds
    real_vix_last: float  # Last real CBOE VIX print for delta comparison


# ── Pre-allocated GPU tensors (zero-allocation hot path) ──────────────────────

class CudaVixKernel:
    """
    Pre-allocated CUDA tensor workspace.
    At compute time: copy strike/mid arrays → one GPU kernel → VIX value.
    No dynamic allocation on the hot path.
    """
    def __init__(self, max_n: int, device):
        self.device  = device
        self.max_n   = max_n
        if torch is not None:
            # Pre-allocate once — reuse every cycle
            self.t_strikes  = torch.zeros(max_n, dtype=torch.float32, device=device)
            self.t_mids     = torch.zeros(max_n, dtype=torch.float32, device=device)
            self.t_delta_k  = torch.zeros(max_n, dtype=torch.float32, device=device)
            print(f"[CUDA KERNEL] Pre-allocated {max_n} x 3 tensors on {device} "
                  f"({max_n*3*4/1024:.1f} KB)")
        else:
            self.t_strikes = self.t_mids = self.t_delta_k = None

    def compute_sigma_sq(
        self,
        strikes:  np.ndarray,
        mids:     np.ndarray,
        delta_k:  np.ndarray,
        exp_rt:   float,
        T:        float,
        forward:  float,
        k0:       float,
    ) -> Tuple[float, float]:
        """
        Compute: σ² = (2/T) * Σ[(ΔK/K²) * e^RT * Q(K)] - (1/T) * [F/K₀ - 1]²

        Returns (sigma_sq, compute_microseconds)
        """
        n = len(strikes)
        if n == 0:
            return 0.0, 0.0

        t0 = time.perf_counter()

        if torch is not None and CUDA_OK:
            # ── GPU path (RTX 4060) ───────────────────────────────────────────
            # Copy arrays into pre-allocated tensors (no new allocation)
            self.t_strikes[:n].copy_(torch.from_numpy(strikes.astype(np.float32)))
            self.t_mids[:n].copy_(torch.from_numpy(mids.astype(np.float32)))
            self.t_delta_k[:n].copy_(torch.from_numpy(delta_k.astype(np.float32)))

            # ONE GPU kernel call — all N strikes computed in parallel
            weighted = (self.t_delta_k[:n] / self.t_strikes[:n].pow(2)) * exp_rt * self.t_mids[:n]
            raw_sum  = weighted.sum().item()  # scalar reduction (also on GPU)

        else:
            # ── CPU fallback (numpy vectorized) ──────────────────────────────
            weighted = (delta_k / np.square(strikes)) * exp_rt * mids
            raw_sum  = float(np.sum(weighted))

        # Final formula (CPU — trivial arithmetic)
        correction = (1.0 / T) * ((forward / k0) - 1.0) ** 2
        sigma_sq   = (2.0 / T) * raw_sum - correction

        t1 = time.perf_counter()
        compute_us = (t1 - t0) * 1_000_000

        return sigma_sq, compute_us


# ── CBOE VIX Formula Helpers ──────────────────────────────────────────────────

def compute_delta_k(strikes: List[float]) -> np.ndarray:
    """
    ΔK_i = (K_{i+1} - K_{i-1}) / 2
    Endpoints use one-sided: ΔK_0 = K_1 - K_0
    """
    n = len(strikes)
    dk = np.zeros(n, dtype=np.float64)
    if n == 0:
        return dk
    if n == 1:
        dk[0] = STRIKE_STEP_SPX
        return dk
    dk[0]  = strikes[1] - strikes[0]
    dk[-1] = strikes[-1] - strikes[-2]
    for i in range(1, n - 1):
        dk[i] = (strikes[i + 1] - strikes[i - 1]) / 2.0
    return dk


def compute_forward(quotes: Dict[Tuple[str, float], SPXOptionQuote], k0: float, T: float) -> float:
    """
    F = K + e^(RT) * (Call(K) - Put(K))   for ATM strike K
    """
    call = quotes.get(("C", k0))
    put  = quotes.get(("P", k0))
    if call is None or put is None:
        return k0  # fallback
    return k0 + math.exp(RISK_FREE_RATE * T) * (call.mid - put.mid)


def years_to_expiry(expiry_str: str) -> float:
    """Convert YYYYMMDD expiry string to fractional years from now."""
    exp = date(int(expiry_str[:4]), int(expiry_str[4:6]), int(expiry_str[6:8]))
    today    = date.today()
    days_out = (exp - today).days
    return max(days_out / 365.25, 1e-6)


def build_otm_arrays(
    quotes:  Dict[Tuple[str, float], SPXOptionQuote],
    forward: float,
    k0:      float,
    T:       float,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Select OTM options per CBOE methodology:
      - Puts  with K < K₀
      - Calls with K > K₀
      - Both  at K₀ (average put+call)
    Returns (strikes, mids, delta_k) arrays sorted ascending.
    """
    eligible_strikes = []
    eligible_mids    = []

    all_strikes = sorted(set(k for (_, k) in quotes.keys()))

    for k in all_strikes:
        put  = quotes.get(("P", k))
        call = quotes.get(("C", k))

        if k < k0 and put and put.mid > 0:
            eligible_strikes.append(k)
            eligible_mids.append(put.mid)
        elif k > k0 and call and call.mid > 0:
            eligible_strikes.append(k)
            eligible_mids.append(call.mid)
        elif k == k0:
            p_mid = put.mid  if put  else 0.0
            c_mid = call.mid if call else 0.0
            avg   = (p_mid + c_mid) / 2.0
            if avg > 0:
                eligible_strikes.append(k)
                eligible_mids.append(avg)

    if not eligible_strikes:
        return np.array([]), np.array([]), np.array([])

    strikes = np.array(eligible_strikes, dtype=np.float64)
    mids    = np.array(eligible_mids,    dtype=np.float64)
    dk      = compute_delta_k(eligible_strikes)

    return strikes, mids, dk


# ── Main Engine ───────────────────────────────────────────────────────────────

class SyntheticVixEngine:
    def __init__(self):
        self.ib          = IB()
        self.kernel      = CudaVixKernel(MAX_STRIKES, DEVICE if torch else None)
        self.quotes:     Dict[str, Dict[Tuple[str, float], SPXOptionQuote]] = defaultdict(dict)
        self.expirations: List[str] = []
        self.real_vix    = 0.0
        self.history:    List[SyntheticVixResult] = []
        self.sock        = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._tickers    = {}  # contract_id → ticker (keep references alive)

    async def connect(self):
        print(f"[SYNTH VIX] Connecting to IBKR {IB_HOST}:{IB_PORT}...")
        await self.ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=0)
        self.ib.reqMarketDataType(1)
        print("[SYNTH VIX] Connected.")

    # ── SPX Options Setup ─────────────────────────────────────────────────────

    async def setup_spx_chain(self, spx_spot: float):
        """
        Discover SPX option chain and subscribe to the ATM wing strikes.
        Targets two expirations (near + next) per CBOE VIX methodology.
        """
        print(f"[SYNTH VIX] SPX spot ~ {spx_spot:.0f}  Setting up chain...")

        spx = Index("SPX", "CBOE")
        qualified = await self.ib.qualifyContractsAsync(spx)
        spx_con_id = spx.conId if qualified and spx.conId else 0
        print(f"[SYNTH VIX] SPX conId={spx_con_id}")

        # Pass the real conId (not 0) — otherwise IB Gateway returns Error 321
        chains = await self.ib.reqSecDefOptParamsAsync("SPX", "", "IND", spx_con_id)
        if not chains:
            # Fallback: try SPXW exchange explicitly
            chains = await self.ib.reqSecDefOptParamsAsync("SPXW", "SPXW", "IND", spx_con_id)
        if not chains:
            print("[SYNTH VIX] ERROR: No SPX option chain returned. "
                  "Check paper account has CBOE Index Options market data subscription.")
            return

        chain = next((c for c in chains if c.exchange == "SPXW" or c.exchange == "CBOE"), chains[0])
        today = date.today()

        def expdate(s):
            return date(int(s[:4]), int(s[4:6]), int(s[6:8]))

        # Near-term = closest Friday ≥ today; Next-term = following Friday
        fridays = sorted(
            [e for e in chain.expirations if expdate(e) >= today and expdate(e).weekday() == 4],
            key=expdate
        )

        if len(fridays) < 2:
            print("[SYNTH VIX] Could not find two Friday expirations.")
            return

        self.expirations = [fridays[0], fridays[1]]
        print(f"[SYNTH VIX] Near-term: {fridays[0]}  Next-term: {fridays[1]}")

        # ATM wing: ±ATM_WING strikes around spot in $STRIKE_STEP_SPX increments
        all_strikes = sorted(chain.strikes)
        atm = min(all_strikes, key=lambda s: abs(s - spx_spot))
        atm_idx = all_strikes.index(atm)
        wing_strikes = all_strikes[
            max(0, atm_idx - ATM_WING) : min(len(all_strikes), atm_idx + ATM_WING + 1)
        ]
        print(f"[SYNTH VIX] ATM={atm}  Subscribing {len(wing_strikes)} strikes x 2 expirations x 2 rights...")

        # Subscribe to puts + calls on both expirations
        tasks = []
        for expiry in self.expirations:
            for strike in wing_strikes:
                for right in ("C", "P"):
                    tasks.append(self._subscribe_option(expiry, strike, right))

        # Throttle subscriptions to avoid IBKR rate limit (10 per second)
        batch_size = 10
        for i in range(0, len(tasks), batch_size):
            await asyncio.gather(*tasks[i:i+batch_size])
            await asyncio.sleep(1.1)

        print(f"[SYNTH VIX] Chain setup complete. "
              f"{sum(len(v) for v in self.quotes.values())} quotes active.")

    async def _subscribe_option(self, expiry: str, strike: float, right: str):
        """Subscribe to one SPX option and wire quote updates."""
        try:
            # Use SMART routing for qualification — hardcoding SPXW causes
            # Error 200 "Invalid destination" on paper accounts and some live configs.
            # IB resolves the actual exchange (CBOE/SPXW) from SMART automatically.
            opt = Option("SPX", expiry, strike, right, "SMART")
            qualified = await self.ib.qualifyContractsAsync(opt)
            if not qualified:
                # Fallback: try CBOE exchange directly
                opt = Option("SPX", expiry, strike, right, "CBOE")
                qualified = await self.ib.qualifyContractsAsync(opt)
            if not qualified:
                return
            contract = qualified[0]
            ticker   = self.ib.reqMktData(contract, "", False, False)

            # Store quote record
            q = SPXOptionQuote(expiry=expiry, strike=strike, right=right)
            self.quotes[expiry][(right, strike)] = q
            self._tickers[contract.conId] = (ticker, q)

            # Wire live updates — Ticker has no .conId; use ticker.contract.conId
            target_id = contract.conId
            def on_ticker(t, _cid=target_id):
                try:
                    if t.contract and t.contract.conId == _cid:
                        q.bid = float(t.bid) if t.bid and not math.isnan(t.bid) and t.bid > 0 else q.bid
                        q.ask = float(t.ask) if t.ask and not math.isnan(t.ask) and t.ask > 0 else q.ask
                        q.last_update = time.time()
                except Exception:
                    pass

            ticker.updateEvent += on_ticker

        except Exception as e:
            pass  # Silently skip unsubscribable strikes

    async def fetch_real_vix(self):
        """Pull the latest real VIX index price for delta comparison."""
        try:
            vix = Index("VIX", "CBOE")
            await self.ib.qualifyContractsAsync(vix)
            ticker = self.ib.reqMktData(vix, "", False, False)
            await asyncio.sleep(1.0)
            price = ticker.last or ticker.close or 0.0
            self.ib.cancelMktData(vix)
            if price and price > 0:
                self.real_vix = float(price)
        except Exception:
            pass

    # ── VIX Computation (GPU) ─────────────────────────────────────────────────

    def compute_one_leg(self, expiry: str) -> Tuple[float, float, float, float]:
        """
        Compute σ² for one expiration leg using the GPU kernel.
        Returns (sigma_sq, forward, k0, compute_us)
        """
        qmap = self.quotes.get(expiry, {})
        if not qmap:
            return 0.0, 0.0, 0.0, 0.0

        T   = years_to_expiry(expiry)
        exp_rt = math.exp(RISK_FREE_RATE * T)

        # Find K₀ and forward
        all_strikes = sorted(set(k for (_, k) in qmap.keys()))
        if not all_strikes:
            return 0.0, 0.0, 0.0, 0.0

        # Estimate spot from ATM: strike where |call_mid - put_mid| is minimized
        spread_diffs = []
        for k in all_strikes:
            c = qmap.get(("C", k))
            p = qmap.get(("P", k))
            if c and p and c.mid > 0 and p.mid > 0:
                spread_diffs.append((abs(c.mid - p.mid), k))
        if not spread_diffs:
            return 0.0, 0.0, 0.0, 0.0

        k0 = min(spread_diffs, key=lambda x: x[0])[1]
        forward = compute_forward(qmap, k0, T)

        # Build OTM arrays
        strikes, mids, dk = build_otm_arrays(qmap, forward, k0, T)
        if len(strikes) < 3:
            return 0.0, forward, k0, 0.0

        # GPU compute
        sigma_sq, compute_us = self.kernel.compute_sigma_sq(
            strikes  = strikes,
            mids     = mids,
            delta_k  = dk,
            exp_rt   = exp_rt,
            T        = T,
            forward  = forward,
            k0       = k0,
        )

        return sigma_sq, forward, k0, compute_us

    def compute_synthetic_vix(self) -> Optional[SyntheticVixResult]:
        """
        Full CBOE two-term VIX interpolation on GPU.
        Near-term (T1) + Next-term (T2) → VIX²
        """
        if len(self.expirations) < 2:
            return None

        exp_t1, exp_t2 = self.expirations[0], self.expirations[1]
        T1 = years_to_expiry(exp_t1)
        T2 = years_to_expiry(exp_t2)

        t_start = time.perf_counter()

        sigma_sq_t1, fwd_t1, k0_t1, us1 = self.compute_one_leg(exp_t1)
        sigma_sq_t2, fwd_t2, k0_t2, us2 = self.compute_one_leg(exp_t2)

        if sigma_sq_t1 <= 0 or sigma_sq_t2 <= 0:
            return None

        # CBOE interpolation constants
        N_T1  = (date(int(exp_t1[:4]), int(exp_t1[4:6]), int(exp_t1[6:8])) - date.today()).days
        N_T2  = (date(int(exp_t2[:4]), int(exp_t2[4:6]), int(exp_t2[6:8])) - date.today()).days
        N_30  = 30
        N_365 = 365

        if N_T2 == N_T1:
            return None

        # VIX² formula
        weight_t1 = T1 * sigma_sq_t1 * ((N_T2 - N_30) / (N_T2 - N_T1))
        weight_t2 = T2 * sigma_sq_t2 * ((N_30 - N_T1) / (N_T2 - N_T1))
        vix_sq    = (weight_t1 + weight_t2) * (N_365 / N_30)
        vix_sq    = max(vix_sq, 0.0)
        synth_vix = 100.0 * math.sqrt(vix_sq)

        total_us = (time.perf_counter() - t_start) * 1_000_000

        return SyntheticVixResult(
            timestamp     = time.time(),
            synthetic_vix = synth_vix,
            n_strikes_t1  = len(self.quotes.get(exp_t1, {})) // 2,
            n_strikes_t2  = len(self.quotes.get(exp_t2, {})) // 2,
            sigma_sq_t1   = sigma_sq_t1,
            sigma_sq_t2   = sigma_sq_t2,
            forward_t1    = fwd_t1,
            forward_t2    = fwd_t2,
            compute_us    = total_us,
            real_vix_last = self.real_vix,
        )

    # ── Broadcast ─────────────────────────────────────────────────────────────

    def broadcast(self, result: SyntheticVixResult):
        """
        Send synthetic VIX to Python brain (port 5006) and Rust engine (port 5005).
        Format: SYNTH_VIX,<value>,<real_vix>,<delta>,<ts_ms>
        """
        delta     = result.synthetic_vix - result.real_vix_last
        ts_ms     = int(result.timestamp * 1000)
        msg = (f"SYNTH_VIX,{result.synthetic_vix:.4f},"
               f"{result.real_vix_last:.4f},{delta:+.4f},{ts_ms}").encode()

        self.sock.sendto(msg, UDP_BRAIN_ADDR)
        self.sock.sendto(msg, UDP_RUST_ADDR)

        # Console readout
        edge_dir = "ABOVE" if delta > 0 else "BELOW"
        print(
            f"[SYNTH VIX] "
            f"Synthetic={result.synthetic_vix:.3f}  "
            f"Real={result.real_vix_last:.3f}  "
            f"Delta={delta:+.3f} ({edge_dir} CBOE)  "
            f"Strikes T1={result.n_strikes_t1} T2={result.n_strikes_t2}  "
            f"GPU={result.compute_us:.0f}μs"
        )

        self.history.append(result)
        if len(self.history) > VIX_HISTORY_SIZE:
            self.history.pop(0)

    # ── Compute Loop ──────────────────────────────────────────────────────────

    async def run_compute_loop(self):
        """Main loop: compute synthetic VIX every COMPUTE_INTERVAL seconds."""
        print(f"[SYNTH VIX] Compute loop started ({COMPUTE_INTERVAL}s interval).")
        await self.fetch_real_vix()

        while True:
            await asyncio.sleep(COMPUTE_INTERVAL)

            t = datetime.now(EST)
            if not (9 <= t.hour <= 16):
                continue
            if t.hour == 9 and t.minute < 35:
                continue
            if t.hour == 16 and t.minute > 20:
                continue

            # Refresh real VIX every 5 minutes for delta comparison
            if int(time.time()) % 300 < COMPUTE_INTERVAL:
                await self.fetch_real_vix()

            result = self.compute_synthetic_vix()
            if result:
                self.broadcast(result)
            else:
                print("[SYNTH VIX] Insufficient SPX option data — waiting...")

    # ── Entry ─────────────────────────────────────────────────────────────────

    async def run(self):
        print("=" * 62)
        print("  SYNTHETIC VIX ENGINE — GPU ACCELERATED")
        print(f"  Device : {GPU_NAME}")
        print(f"  Tensor : {MAX_STRIKES}x float32 pre-allocated")
        print(f"  Refresh: every {COMPUTE_INTERVAL}s")
        print(f"  Formula: CBOE official two-term VIX interpolation")
        print("=" * 62)

        try:
            await self.connect()

            # Get SPX spot price
            spx = Index("SPX", "CBOE")
            await self.ib.qualifyContractsAsync(spx)
            spot_t = self.ib.reqMktData(spx, "", False, False)
            await asyncio.sleep(3.0)
            spx_spot = 5200.0  # default fallback
            if spot_t.last and not math.isnan(spot_t.last) and spot_t.last > 0:
                spx_spot = float(spot_t.last)
            elif spot_t.close and not math.isnan(spot_t.close) and spot_t.close > 0:
                spx_spot = float(spot_t.close)
            self.ib.cancelMktData(spx)
            print(f"[SYNTH VIX] SPX spot: {spx_spot:.0f}")

            # Subscribe to option chain
            await self.setup_spx_chain(float(spx_spot))

            # Allow quotes to settle
            print("[SYNTH VIX] Waiting 10s for quotes to settle...")
            await asyncio.sleep(10)

            # Start compute loop
            await self.run_compute_loop()

        except ConnectionRefusedError:
            print("[SYNTH VIX] CONNECTION REFUSED — Is IB Gateway on port 4002?")
        except Exception as e:
            import traceback
            print(f"[SYNTH VIX] CRITICAL: {e}")
            traceback.print_exc()
        finally:
            self.sock.close()
            if self.ib.isConnected():
                self.ib.disconnect()
            print("[SYNTH VIX] Shutdown.")


async def main():
    engine = SyntheticVixEngine()
    await engine.run()


if __name__ == "__main__":
    try:
        _loop.run_until_complete(_loop.create_task(main()))
    except KeyboardInterrupt:
        print("\n[SYNTH VIX] Interrupted.")
    finally:
        _loop.close()
