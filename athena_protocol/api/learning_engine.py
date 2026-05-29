#!/usr/bin/env python3
"""
Genetic Algorithm Optimizer for Parameter Evolution
======================================================

Automatically discovers optimal backtest parameters through evolutionary search.
- Fitness function: Profit Factor × √(Trade Count) × Win Rate × (1 + Return %)
- Breeding: Crossover parent parameters
- Mutation: ±5% random parameter perturbations
- Elitism: Top 10 configs survive to next generation
"""

import random
from typing import Dict, List, Optional, Generator
from dataclasses import asdict, dataclass
from pathlib import Path
import logging
import sys

sys.path.insert(0, str(Path(__file__).parent.parent / "brain"))

from backtest_config import BacktestConfig, VixMeanRevertParams, ChandelierParams
from backtest_driver import run_backtest_with_config

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Parameter Ranges for Evolution
# ─────────────────────────────────────────────────────────────────────────────

PARAM_RANGES = {
    "bb_period": (15, 25),
    "bb_std_multiplier": (1.5, 2.5),
    "exit_band_tol": (0.5, 1.5),
    "stop_loss_pct": (-0.6, -0.2),
    "peak_give_back_frac": (0.3, 0.7),
    "revert_ticks_default": (2, 4),
    "atr_multiplier": (2.0, 5.0),
    "atr_period": (10, 20),
}


# ─────────────────────────────────────────────────────────────────────────────
# Data Classes for Evolution Results
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class EvolutionConfig:
    """A candidate configuration in the population"""

    bb_period: int
    bb_std_multiplier: float
    exit_band_tol: float
    stop_loss_pct: float
    peak_give_back_frac: float
    revert_ticks_default: int
    atr_multiplier: float
    atr_period: int

    def to_backtest_config(self) -> BacktestConfig:
        """Convert to BacktestConfig for evaluation"""
        vix_params = VixMeanRevertParams(
            bb_period=self.bb_period,
            bb_std_multiplier=self.bb_std_multiplier,
            exit_band_tol=self.exit_band_tol,
            stop_loss_pct=self.stop_loss_pct,
            peak_give_back_frac=self.peak_give_back_frac,
            revert_ticks_default=self.revert_ticks_default,
        )
        chandelier_params = ChandelierParams(
            atr_period=self.atr_period,
            atr_multiplier=self.atr_multiplier,
            use_chandelier=True,
        )
        return BacktestConfig(
            vix_params=vix_params, chandelier_params=chandelier_params
        )

    @staticmethod
    def random():
        """Generate a random configuration"""
        return EvolutionConfig(
            bb_period=random.randint(*PARAM_RANGES["bb_period"]),
            bb_std_multiplier=random.uniform(*PARAM_RANGES["bb_std_multiplier"]),
            exit_band_tol=random.uniform(*PARAM_RANGES["exit_band_tol"]),
            stop_loss_pct=random.uniform(*PARAM_RANGES["stop_loss_pct"]),
            peak_give_back_frac=random.uniform(*PARAM_RANGES["peak_give_back_frac"]),
            revert_ticks_default=random.randint(*PARAM_RANGES["revert_ticks_default"]),
            atr_multiplier=random.uniform(*PARAM_RANGES["atr_multiplier"]),
            atr_period=random.randint(*PARAM_RANGES["atr_period"]),
        )


# ─────────────────────────────────────────────────────────────────────────────
# Genetic Algorithm Optimizer
# ─────────────────────────────────────────────────────────────────────────────


class GeneticAlgorithmOptimizer:
    """Evolve parameters using genetic algorithm"""

    def __init__(
        self,
        generations: int = 50,
        population_size: int = 100,
        mutation_rate: float = 0.05,
        crossover_rate: float = 0.7,
        elite_size: int = 10,
    ):
        self.generations = generations
        self.population_size = population_size
        self.mutation_rate = mutation_rate
        self.crossover_rate = crossover_rate
        self.elite_size = elite_size

    def evaluate_fitness(
        self, config: EvolutionConfig, data: Dict
    ) -> float:
        """
        Run backtest and compute fitness score.

        Fitness = Profit Factor × √(Trade Count) × Win Rate × (1 + Return %)
        """
        try:
            backtest_config = config.to_backtest_config()
            results = run_backtest_with_config(backtest_config, data)

            metrics = results.get("metrics", {})
            summary = results.get("summary", {})

            pf = metrics.get("profit_factor", 1.0) or 1.0
            trade_count = max(1, metrics.get("total_trades", 0))
            win_rate = max(0, metrics.get("win_rate_pct", 0) / 100.0)
            return_pct = summary.get("return_pct", 0) / 100.0

            # Composite score (penalize configs with low trade counts)
            fitness = pf * (trade_count ** 0.5) * win_rate * (1 + return_pct)
            return fitness

        except Exception as e:
            logger.error(f"Fitness evaluation failed: {e}")
            return 0.0  # Penalize failed configs

    def select_parents(
        self,
        population: List[EvolutionConfig],
        fitness_scores: List[float],
        num_parents: int = None,
    ) -> List[EvolutionConfig]:
        """Tournament selection: keep top N configs"""
        if num_parents is None:
            num_parents = self.elite_size

        # Sort by fitness
        ranked = sorted(
            zip(population, fitness_scores), key=lambda x: x[1], reverse=True
        )

        # Return top N
        return [config for config, _ in ranked[:num_parents]]

    def crossover(
        self, parent1: EvolutionConfig, parent2: EvolutionConfig
    ) -> EvolutionConfig:
        """Breed two parents by combining their parameters"""
        child_dict = {}

        for param in [
            "bb_period",
            "bb_std_multiplier",
            "exit_band_tol",
            "stop_loss_pct",
            "peak_give_back_frac",
            "revert_ticks_default",
            "atr_multiplier",
            "atr_period",
        ]:
            p1_val = getattr(parent1, param)
            p2_val = getattr(parent2, param)

            # Random choice between parents
            child_dict[param] = p1_val if random.random() < 0.5 else p2_val

        return EvolutionConfig(**child_dict)

    def mutate(self, config: EvolutionConfig) -> EvolutionConfig:
        """Mutate parameters by ±5%"""
        mutated_dict = asdict(config)

        for param in mutated_dict:
            if random.random() < self.mutation_rate:
                value = mutated_dict[param]
                min_val, max_val = PARAM_RANGES[param]

                # Apply ±5% mutation
                if isinstance(value, int):
                    delta = int((max_val - min_val) * 0.05)
                    mutated_dict[param] = max(
                        min_val, min(max_val, value + random.randint(-delta, delta))
                    )
                else:
                    delta = (max_val - min_val) * 0.05
                    mutated_dict[param] = max(
                        min_val, min(max_val, value + random.uniform(-delta, delta))
                    )

        return EvolutionConfig(**mutated_dict)

    def evolve(self, data: Dict) -> Generator:
        """
        Run full genetic algorithm.
        Yields generation results after each iteration.
        """
        logger.info(
            f"Starting GA: {self.generations} generations, "
            f"{self.population_size} population"
        )

        # Initialize random population
        population = [EvolutionConfig.random() for _ in range(self.population_size)]

        for gen in range(self.generations):
            # Evaluate fitness for all configs
            fitness_scores = [
                self.evaluate_fitness(config, data) for config in population
            ]

            # Get statistics
            best_idx = fitness_scores.index(max(fitness_scores))
            best_config = population[best_idx]
            best_fitness = fitness_scores[best_idx]

            avg_fitness = sum(fitness_scores) / len(fitness_scores)
            std_fitness = (
                sum((f - avg_fitness) ** 2 for f in fitness_scores)
                / len(fitness_scores)
            ) ** 0.5

            logger.info(
                f"Generation {gen}: best_fitness={best_fitness:.2f}, "
                f"avg={avg_fitness:.2f}, std={std_fitness:.2f}"
            )

            # Select elite parents
            parents = self.select_parents(population, fitness_scores)

            # Create offspring
            offspring = []
            while len(offspring) < self.population_size - self.elite_size:
                p1, p2 = random.sample(parents, 2)
                child = self.crossover(p1, p2)

                if random.random() < self.mutation_rate:
                    child = self.mutate(child)

                offspring.append(child)

            # New population = elite + offspring
            population = parents + offspring[:self.population_size - self.elite_size]

            # Yield generation result
            yield {
                "generation": gen,
                "best_fitness": best_fitness,
                "best_config": asdict(best_config),
                "avg_fitness": avg_fitness,
                "std_fitness": std_fitness,
                "population_stats": {
                    "mean_fitness": avg_fitness,
                    "std_fitness": std_fitness,
                    "max_fitness": best_fitness,
                },
                "top_10_configs": [
                    {
                        "config": asdict(population[i]),
                        "fitness": fitness_scores[i],
                    }
                    for i in sorted(
                        range(len(fitness_scores)),
                        key=lambda i: fitness_scores[i],
                        reverse=True,
                    )[:10]
                ],
            }

        logger.info("GA completed")
