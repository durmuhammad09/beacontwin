"""
Demand forecasting.

Model choice depends on how much history is available:

    >= 2 seasons (14 days)  Holt-Winters additive, damped trend, weekly season
    >= 4 points             Holt linear, damped trend
    1-3 points              Mean of the history

Smoothing parameters are chosen by grid search on one-step-ahead
squared error. Damping (phi < 1) stops the trend from running away,
which plain linear regression on a short window does.

Prediction intervals are approximate: Â±1.96Â·ÏƒÂ·âˆšh, where Ïƒ is the
standard deviation of the one-step-ahead errors.
"""

from itertools import product as grid
from typing import Optional, Sequence

import numpy as np


SEASON_LENGTH = 7
DAMPING = 0.9
Z_95 = 1.96

ALPHAS = (0.1, 0.2, 0.3, 0.5, 0.7, 0.9)
BETAS = (0.01, 0.05, 0.1, 0.2)
GAMMAS = (0.05, 0.1, 0.2, 0.4)


def _validate(history: Sequence[float]) -> np.ndarray:
    if history is None:
        raise ValueError("historical_demand cannot be None.")

    try:
        y = np.asarray(list(history), dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("historical_demand must contain numeric values.") from exc

    if y.size == 0:
        raise ValueError("At least 1 historical demand value is required.")

    if not np.all(np.isfinite(y)):
        raise ValueError("historical_demand contains invalid numeric values.")

    if np.any(y < 0):
        raise ValueError("historical_demand cannot contain negative values.")

    return y


# ============================================================
# MODELS
# ============================================================

def _holt(y: np.ndarray, alpha: float, beta: float, horizon: int):
    level = y[0]
    trend = y[1] - y[0]
    errors = []

    for t in range(1, len(y)):
        predicted = level + DAMPING * trend
        errors.append(y[t] - predicted)

        new_level = alpha * y[t] + (1 - alpha) * (level + DAMPING * trend)
        trend = beta * (new_level - level) + (1 - beta) * DAMPING * trend
        level = new_level

    forecasts = []
    damp_sum = 0.0

    for h in range(1, horizon + 1):
        damp_sum += DAMPING ** h
        forecasts.append(level + damp_sum * trend)

    return np.array(forecasts), np.array(errors)


def _holt_winters(
    y: np.ndarray,
    alpha: float,
    beta: float,
    gamma: float,
    horizon: int,
    m: int = SEASON_LENGTH,
):
    level = y[:m].mean()
    trend = (y[m:2 * m].mean() - y[:m].mean()) / m
    seasonals = list(y[:m] - level)
    errors = []

    for t in range(m, len(y)):
        season = seasonals[t - m]
        predicted = level + DAMPING * trend + season
        errors.append(y[t] - predicted)

        new_level = alpha * (y[t] - season) + (1 - alpha) * (level + DAMPING * trend)
        trend = beta * (new_level - level) + (1 - beta) * DAMPING * trend
        seasonals.append(gamma * (y[t] - new_level) + (1 - gamma) * season)
        level = new_level

    n = len(y)
    forecasts = []
    damp_sum = 0.0

    for h in range(1, horizon + 1):
        damp_sum += DAMPING ** h
        season = seasonals[n - m + ((h - 1) % m)]
        forecasts.append(level + damp_sum * trend + season)

    return np.array(forecasts), np.array(errors)


MODELS = ("holt_winters", "holt", "mean", "seasonal_naive")


def model_usable(model: str, n: int) -> bool:
    """Whether `model` can be fitted on n points."""

    return {
        "holt_winters": n >= 2 * SEASON_LENGTH,
        "holt": n >= 4,
        "mean": n >= 1,
        "seasonal_naive": n >= SEASON_LENGTH,
    }.get(model, False)


def fit_model(y: np.ndarray, horizon: int, model: str):
    """
    Return (forecasts, one-step errors) for one named model. ValueError if
    the model needs more history than given.

        holt_winters    additive, damped trend, weekly season (grid search)
        holt            damped linear trend (grid search)
        mean            mean of the history
        seasonal_naive  the value 7 days earlier, repeated
    """

    n = len(y)

    if not model_usable(model, n):
        raise ValueError(f"Model {model} needs more history than {n} points.")

    if model == "mean":
        mean = float(y.mean())
        return np.full(horizon, mean), (y - mean if n > 1 else np.array([0.0]))

    if model == "seasonal_naive":
        m = SEASON_LENGTH
        return np.array([y[n - m + ((h - 1) % m)] for h in range(1, horizon + 1)]), y[m:] - y[:-m]

    best = None

    if model == "holt_winters":
        candidates = ((a, b, g) for a, b, g in grid(ALPHAS, BETAS, GAMMAS))
        run = lambda p: _holt_winters(y, p[0], p[1], p[2], horizon)  # noqa: E731
    else:
        candidates = ((a, b) for a, b in grid(ALPHAS, BETAS))
        run = lambda p: _holt(y, p[0], p[1], horizon)  # noqa: E731

    for params in candidates:
        forecasts, errors = run(params)
        sse = float(np.sum(errors ** 2))

        if best is None or sse < best[0]:
            best = (sse, forecasts, errors)

    return best[1], best[2]


def _best_fit(y: np.ndarray, horizon: int):
    """
    Return (method, forecasts, errors) for the automatically chosen model.
    """

    n = len(y)
    method = "mean" if n < 4 else ("holt_winters" if n >= 2 * SEASON_LENGTH else "holt")
    forecasts, errors = fit_model(y, horizon, method)
    return method, forecasts, errors

# ============================================================
# PUBLIC API
# ============================================================

def forecast_series(
    historical_demand: Sequence[float],
    forecast_days: int = 7,
    model: Optional[str] = None,
) -> dict:
    """
    Forecast future daily demand (`model`: one of MODELS, else chosen automatically).

    Returns:
        {
            "method": "holt_winters" | "holt" | "mean" | "seasonal_naive",
            "mae": float | None,          # in-sample one-step error
            "forecast": [
                {"day": 1, "predicted_demand": 101.3,
                 "lower": 80.1, "upper": 122.5},
                ...
            ],
        }
    """

    if forecast_days < 1:
        raise ValueError("forecast_days must be at least 1.")

    y = _validate(historical_demand)
    # A named model (see MODELS) is used when the history allows it; otherwise the automatic choice.
    if model is not None and model_usable(model, y.size):
        method = model
        forecasts, errors = fit_model(y, forecast_days, model)
    else:
        method, forecasts, errors = _best_fit(y, forecast_days)

    sigma = float(np.std(errors)) if errors.size > 1 else 0.0
    mae = float(np.mean(np.abs(errors))) if errors.size > 1 else None

    rows = []

    for index, value in enumerate(forecasts, start=1):
        point = max(0.0, float(value))
        width = Z_95 * sigma * np.sqrt(index)

        rows.append(
            {
                "day": index,
                "predicted_demand": round(point, 2),
                "lower": round(max(0.0, point - width), 2),
                "upper": round(point + width, 2),
            }
        )

    return {
        "method": method,
        "mae": round(mae, 2) if mae is not None else None,
        "history_points": int(y.size),
        "forecast": rows,
    }


def forecast_demand(
    historical_demand: Sequence[float],
    forecast_days: int = 7,
) -> list:
    """
    Backward-compatible wrapper: returns only the forecast rows.
    """

    return forecast_series(historical_demand, forecast_days)["forecast"]


def demand_statistics(history: Sequence[float]) -> Optional[dict]:
    """
    Mean and standard deviation of daily demand, or None when
    there is too little history to estimate variability.
    """

    if history is None or len(history) < 7:
        return None

    y = np.asarray(list(history), dtype=float)

    return {
        "mean": float(y.mean()),
        "std": float(y.std(ddof=1)),
        "points": int(y.size),
    }

