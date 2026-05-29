#!/usr/bin/env python3
"""
Athena Command Center API
==========================

FastAPI backend for backtest driver orchestration.
Provides REST endpoints for:
  - Running backtests (single/grid_search modes)
  - Fetching results and logs
  - Genetic algorithm parameter optimization
  - Configuration management
"""

import os
import sys

# Fix Windows console encoding for Unicode characters
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
if sys.stdout and hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

import asyncio
import json
import uuid
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Optional
from dataclasses import asdict, dataclass

from fastapi import FastAPI, BackgroundTasks, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import logging

# Import backtest modules (adjust path as needed)
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "brain"))

from backtest_config import BacktestConfig, VixMeanRevertParams, ChandelierParams
from backtest_driver import run_backtest_with_config
from data_loaders import load_all_data
from learning_engine import GeneticAlgorithmOptimizer

# ─────────────────────────────────────────────────────────────────────────────
# Configuration & Setup
# ─────────────────────────────────────────────────────────────────────────────

app = FastAPI(title="Athena Command Center API", version="1.0.0")

# Enable CORS for localhost development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Logging setup
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Results storage
RESULTS_DIR = Path(__file__).parent.parent / "backtest_results"
RESULTS_DIR.mkdir(exist_ok=True)

# In-memory task tracking
active_tasks: Dict[str, Dict] = {}


# ─────────────────────────────────────────────────────────────────────────────
# Pydantic Request Models
# ─────────────────────────────────────────────────────────────────────────────


class VixParamsRequest(BaseModel):
    bb_period: int = 20
    bb_std_multiplier: float = 2.0
    exit_band_tol: float = 1.0
    stop_loss_pct: float = -0.40
    peak_give_back_frac: float = 0.55
    revert_ticks_default: int = 3


class ChandelierParamsRequest(BaseModel):
    atr_period: int = 14
    atr_multiplier: float = 3.5
    use_chandelier: bool = True


class BacktestRequest(BaseModel):
    start_date: str = "2026-03-01"
    end_date: str = "2026-05-06"
    mode: str = "single"  # "single" or "grid_search"
    tickers: List[str] = ["VIX", "SPX"]
    use_gpu: bool = False
    vix_params: Optional[VixParamsRequest] = None
    chandelier_params: Optional[ChandelierParamsRequest] = None


class LearningRequest(BaseModel):
    start_date: str = "2026-03-01"
    end_date: str = "2026-05-06"
    generations: int = 50
    population_size: int = 100
    mutation_rate: float = 0.05
    use_gpu: bool = False


# ─────────────────────────────────────────────────────────────────────────────
# Response Models
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class TaskStatus:
    run_id: str
    status: str  # "queued", "running", "completed", "failed"
    progress: float  # 0.0 to 1.0
    message: Optional[str] = None


# ─────────────────────────────────────────────────────────────────────────────
# Background Task Handlers
# ─────────────────────────────────────────────────────────────────────────────


async def run_backtest_task(
    run_id: str,
    start_date: str,
    end_date: str,
    mode: str,
    vix_params: VixParamsRequest,
    chandelier_params: ChandelierParamsRequest,
    use_gpu: bool
):
    """Background task: Run backtest and save results"""
    try:
        active_tasks[run_id]["status"] = "running"
        active_tasks[run_id]["progress"] = 0.1
        logger.info(f"[{run_id}] Loading historical data ({start_date} to {end_date})")

        # Load data (with 60-second timeout to prevent hanging)
        try:
            data = await asyncio.wait_for(
                load_all_data(start_date, end_date, use_cache=True),
                timeout=60.0
            )
        except asyncio.TimeoutError:
            raise Exception(
                "Data loading timed out after 60s. "
                "Ensure IB Gateway is running and not overloaded, "
                "or pre-download cached parquets via: python data_loaders.py"
            )
        if not data:
            raise Exception(
                "No data available. Cached parquets not found and IB Gateway "
                "fetch failed. Run 'python data_loaders.py' with IB Gateway "
                "connected to download historical data first."
            )

        active_tasks[run_id]["progress"] = 0.3
        logger.info(f"[{run_id}] Data loaded successfully")

        # Build config
        vix_cfg = VixMeanRevertParams(
            bb_period=vix_params.bb_period,
            bb_std_multiplier=vix_params.bb_std_multiplier,
            exit_band_tol=vix_params.exit_band_tol,
            stop_loss_pct=vix_params.stop_loss_pct,
            peak_give_back_frac=vix_params.peak_give_back_frac,
            revert_ticks_default=vix_params.revert_ticks_default,
        )

        chand_cfg = ChandelierParams(
            atr_period=chandelier_params.atr_period,
            atr_multiplier=chandelier_params.atr_multiplier,
            use_chandelier=chandelier_params.use_chandelier,
        )

        config = BacktestConfig(
            vix_params=vix_cfg,
            chandelier_params=chand_cfg,
            use_gpu=use_gpu,
        )

        active_tasks[run_id]["progress"] = 0.5
        logger.info(f"[{run_id}] Running {mode} backtest...")

        # Run backtest
        results = run_backtest_with_config(config, data)

        active_tasks[run_id]["progress"] = 0.9
        logger.info(f"[{run_id}] Backtest completed")

        # Save results
        results_file = RESULTS_DIR / f"backtest_{run_id}.json"
        with open(results_file, "w") as f:
            json.dump(results, f, indent=2, default=str)

        active_tasks[run_id]["progress"] = 1.0
        active_tasks[run_id]["status"] = "completed"
        active_tasks[run_id]["results_file"] = str(results_file)
        logger.info(f"[{run_id}] Results saved to {results_file}")

    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        active_tasks[run_id]["status"] = "failed"
        active_tasks[run_id]["message"] = str(e)
        logger.error(f"[{run_id}] Backtest failed: {e}\n{tb}")


async def run_learning_task(
    learning_id: str,
    start_date: str,
    end_date: str,
    generations: int,
    population_size: int,
    mutation_rate: float,
    use_gpu: bool
):
    """Background task: Run genetic algorithm optimization"""
    try:
        active_tasks[learning_id]["status"] = "running"
        logger.info(
            f"[{learning_id}] Starting genetic algorithm ({generations} generations, "
            f"{population_size} population)"
        )

        # Load data (with 60-second timeout)
        try:
            data = await asyncio.wait_for(
                load_all_data(start_date, end_date, use_cache=True),
                timeout=60.0
            )
        except asyncio.TimeoutError:
            raise Exception(
                "Data loading timed out. Ensure IB Gateway is available "
                "or pre-download cached parquets."
            )
        if not data:
            raise Exception("No data available. Run data_loaders.py first.")

        active_tasks[learning_id]["progress"] = 0.1
        logger.info(f"[{learning_id}] Data loaded")

        # Initialize optimizer
        optimizer = GeneticAlgorithmOptimizer(
            generations=generations,
            population_size=population_size,
            mutation_rate=mutation_rate,
        )

        # Run evolution
        evolution_history = []
        for gen_result in optimizer.evolve(data):
            active_tasks[learning_id]["progress"] = min(
                0.9, 0.1 + (gen_result["generation"] / generations) * 0.8
            )
            active_tasks[learning_id]["current_generation"] = gen_result["generation"]
            active_tasks[learning_id]["best_fitness"] = gen_result.get("best_fitness", 0)
            evolution_history.append(gen_result)

            logger.info(
                f"[{learning_id}] Generation {gen_result['generation']}: "
                f"best_fitness={gen_result.get('best_fitness', 0):.2f}"
            )

        active_tasks[learning_id]["progress"] = 1.0
        active_tasks[learning_id]["status"] = "completed"
        active_tasks[learning_id]["evolution_history"] = evolution_history

        # Save evolution results
        results_file = RESULTS_DIR / f"learning_evolution_{learning_id}.json"
        with open(results_file, "w") as f:
            json.dump(
                {"learning_id": learning_id, "evolution": evolution_history},
                f,
                indent=2,
                default=str,
            )

        logger.info(f"[{learning_id}] Learning completed")

    except Exception as e:
        active_tasks[learning_id]["status"] = "failed"
        active_tasks[learning_id]["message"] = str(e)
        logger.error(f"[{learning_id}] Learning failed: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# REST Endpoints
# ─────────────────────────────────────────────────────────────────────────────


@app.get("/")
async def root():
    """Root endpoint — confirms API is running"""
    return {
        "name": "Athena Command Center API",
        "version": "1.0.0",
        "status": "running",
        "dashboard": "http://localhost:5173",
        "docs": "http://localhost:8000/docs",
        "endpoints": [
            "GET  /health",
            "GET  /api/config-defaults",
            "GET  /api/tickers",
            "POST /api/run-backtest",
            "GET  /api/results/{run_id}",
            "POST /api/learn",
            "GET  /api/learn/{learning_id}",
        ],
    }


@app.get("/api/config-defaults")
async def get_config_defaults():
    """Get default backtest configuration"""
    default_config = BacktestConfig.default()
    return {
        "vix_params": asdict(default_config.vix_params),
        "chandelier_params": asdict(default_config.chandelier_params),
        "tickers": ["VIX", "SPX", "VX"],
    }


@app.get("/api/tickers")
async def get_available_tickers():
    """Get list of available tickers for backtesting"""
    return {
        "tickers": [
            {"symbol": "VIX", "name": "Volatility Index", "enabled": True},
            {"symbol": "SPX", "name": "S&P 500", "enabled": True},
            {"symbol": "VX", "name": "VIX Futures", "enabled": False},
        ]
    }


@app.post("/api/run-backtest")
async def run_backtest(request: BacktestRequest, background_tasks: BackgroundTasks):
    """Submit a backtest job (runs in background)"""
    run_id = str(uuid.uuid4())[:8]

    # Use defaults if not provided
    vix_params = request.vix_params or VixParamsRequest()
    chandelier_params = request.chandelier_params or ChandelierParamsRequest()

    # Track task
    active_tasks[run_id] = {
        "status": "queued",
        "progress": 0.0,
        "started_at": datetime.now().isoformat(),
        "mode": request.mode,
        "start_date": request.start_date,
        "end_date": request.end_date,
    }

    # Spawn background task
    background_tasks.add_task(
        run_backtest_task,
        run_id,
        request.start_date,
        request.end_date,
        request.mode,
        vix_params,
        chandelier_params,
        request.use_gpu,
    )

    return {
        "run_id": run_id,
        "status": "queued",
        "message": "Backtest queued for execution",
    }


@app.get("/api/results/{run_id}")
async def get_results(run_id: str):
    """Get backtest results"""
    if run_id not in active_tasks:
        raise HTTPException(status_code=404, detail="Run ID not found")

    task = active_tasks[run_id]

    # If completed, load from file
    if task["status"] == "completed":
        results_file = RESULTS_DIR / f"backtest_{run_id}.json"
        if results_file.exists():
            with open(results_file) as f:
                results = json.load(f)
            return {
                "status": "completed",
                "results": results,
                "run_id": run_id,
            }

    # Otherwise return task status
    return {
        "status": task["status"],
        "progress": task["progress"],
        "message": task.get("message"),
        "run_id": run_id,
    }


@app.get("/api/logs/{run_id}")
async def get_logs(run_id: str):
    """Get task logs (simplified; in production use WebSocket)"""
    if run_id not in active_tasks:
        raise HTTPException(status_code=404, detail="Run ID not found")

    task = active_tasks[run_id]
    logs = [
        f"[{task.get('started_at')}] Task started",
        f"[{datetime.now().isoformat()}] Status: {task['status']} (Progress: {task['progress']*100:.0f}%)",
    ]

    if task.get("message"):
        logs.append(f"[{datetime.now().isoformat()}] Message: {task['message']}")

    return {"logs": logs}


@app.post("/api/learn")
async def start_learning(request: LearningRequest, background_tasks: BackgroundTasks):
    """Submit a genetic algorithm optimization job"""
    learning_id = str(uuid.uuid4())[:8]

    # Track task
    active_tasks[learning_id] = {
        "status": "queued",
        "progress": 0.0,
        "started_at": datetime.now().isoformat(),
        "current_generation": 0,
        "best_fitness": 0.0,
    }

    # Spawn background task
    background_tasks.add_task(
        run_learning_task,
        learning_id,
        request.start_date,
        request.end_date,
        request.generations,
        request.population_size,
        request.mutation_rate,
        request.use_gpu,
    )

    return {
        "learning_id": learning_id,
        "status": "queued",
        "message": "Learning algorithm queued",
    }


@app.get("/api/learn/{learning_id}")
async def get_learning_status(learning_id: str):
    """Get genetic algorithm optimization progress"""
    if learning_id not in active_tasks:
        raise HTTPException(status_code=404, detail="Learning ID not found")

    task = active_tasks[learning_id]

    # If completed, return evolution history
    if task["status"] == "completed":
        evolution = task.get("evolution_history", [])
        if evolution:
            return {
                "status": "completed",
                "generation": evolution[-1]["generation"],
                "best_fitness": evolution[-1].get("best_fitness", 0),
                "top_10": evolution[-1].get("top_10_configs", []),
                "evolution_history": evolution,
                "learning_id": learning_id,
            }

    # Otherwise return progress
    return {
        "status": task["status"],
        "progress": task["progress"],
        "current_generation": task.get("current_generation", 0),
        "best_fitness": task.get("best_fitness", 0),
        "learning_id": learning_id,
    }


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {"status": "healthy", "timestamp": datetime.now().isoformat()}


# ─────────────────────────────────────────────────────────────────────────────
# Entry Point
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000, reload=True)
