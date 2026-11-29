"""
Pure-Python quantitative math, linear algebra, regression models, and evaluation metrics
for MacroPulse Stage 2 (Walk-Forward Backtesting & Indicator Contribution).

Zero heavy external dependencies (no numpy/scikit-learn/xgboost) so Vercel Python Serverless
stays fast and well within bundle/memory limits.
"""

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple


def mean(vals: Sequence[float]) -> float:
    return sum(vals) / len(vals) if vals else 0.0


def std(vals: Sequence[float], ddof: int = 0) -> float:
    n = len(vals)
    if n <= ddof:
        return 0.0
    m = mean(vals)
    return math.sqrt(sum((v - m) ** 2 for v in vals) / (n - ddof))


def pearson_corr(x: Sequence[float], y: Sequence[float]) -> Optional[float]:
    n = min(len(x), len(y))
    if n < 3:
        return None
    mx = mean(x[:n])
    my = mean(y[:n])
    num = sum((x[i] - mx) * (y[i] - my) for i in range(n))
    dx = math.sqrt(sum((x[i] - mx) ** 2 for i in range(n)))
    dy = math.sqrt(sum((y[i] - my) ** 2 for i in range(n)))
    if dx < 1e-12 or dy < 1e-12:
        return None
    return round(max(-1.0, min(1.0, num / (dx * dy))), 4)


def _rank_array(vals: Sequence[float]) -> List[float]:
    """Compute average ranks (handling ties accurately for Spearman correlation)."""
    indexed = sorted(enumerate(vals), key=lambda kv: kv[1])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_rank
        i = j + 1
    return ranks


def spearman_corr(x: Sequence[float], y: Sequence[float]) -> Optional[float]:
    n = min(len(x), len(y))
    if n < 3:
        return None
    return pearson_corr(_rank_array(x[:n]), _rank_array(y[:n]))


def lagged_correlations(x: Sequence[float], y: Sequence[float], max_lag: int = 2) -> Dict[str, Optional[float]]:
    """
    Compute Pearson correlation between x[t - lag] and y[t] for lag = 0..max_lag.
    Positive lag tests whether indicator x LEADS target y by `lag` periods.
    """
    out: Dict[str, Optional[float]] = {}
    n = min(len(x), len(y))
    for lag in range(0, max_lag + 1):
        if n - lag < 5:
            out[f"lag_{lag}"] = None
        else:
            out[f"lag_{lag}"] = pearson_corr(x[: n - lag], y[lag:n])
    return out


def _solve_linear_system(A: List[List[float]], b: List[float]) -> Optional[List[float]]:
    """Solve Ax = b using Gaussian elimination with partial pivoting."""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]

    for col in range(n):
        pivot_row = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[pivot_row][col]) < 1e-12:
            return None
        M[col], M[pivot_row] = M[pivot_row], M[col]

        pivot_val = M[col][col]
        for j in range(col, n + 1):
            M[col][j] /= pivot_val

        for r in range(n):
            if r != col and abs(M[r][col]) > 1e-15:
                factor = M[r][col]
                for j in range(col, n + 1):
                    M[r][j] -= factor * M[col][j]

    return [M[i][n] for i in range(n)]


class StandardizedRidgeModel:
    """
    Standardized Ridge Regression (L2 regularization) with pure-Python solver.
    - Handles multicollinearity across macro indicators safely.
    - When alpha is very small (e.g. 1e-5), behaves as OLS Linear Regression.
    """

    def __init__(self, alpha: float = 2.0):
        self.alpha = alpha
        self.intercept: float = 0.0
        self.means: List[float] = []
        self.stds: List[float] = []
        self.std_coefs: List[float] = []

    def fit(self, X: List[List[float]], y: List[float]) -> bool:
        n = len(y)
        if n < 3 or not X or not X[0]:
            self.intercept = mean(y)
            self.means = []
            self.stds = []
            self.std_coefs = []
            return False

        p = len(X[0])
        self.intercept = mean(y)
        self.means = [mean([X[i][j] for i in range(n)]) for j in range(p)]
        self.stds = []
        for j in range(p):
            s = std([X[i][j] for i in range(n)], ddof=0)
            self.stds.append(s if s > 1e-9 else 1.0)

        # Standardize features & center target
        Z = [[(X[i][j] - self.means[j]) / self.stds[j] for j in range(p)] for i in range(n)]
        yc = [y[i] - self.intercept for i in range(n)]

        # Normal equations: (Z^T Z + alpha * I) beta = Z^T yc
        XtX = [[0.0] * p for _ in range(p)]
        Xty = [0.0] * p
        for i in range(n):
            zi = Z[i]
            yi = yc[i]
            for j in range(p):
                Xty[j] += zi[j] * yi
                for k in range(j, p):
                    XtX[j][k] += zi[j] * zi[k]

        for j in range(p):
            for k in range(j):
                XtX[j][k] = XtX[k][j]
            XtX[j][j] += self.alpha

        beta = _solve_linear_system(XtX, Xty)
        if beta is None:
            self.std_coefs = [0.0] * p
            return False

        self.std_coefs = beta
        return True

    def predict_one(self, x_row: Sequence[float]) -> float:
        if not self.std_coefs:
            return self.intercept
        total = self.intercept
        for j, b in enumerate(self.std_coefs):
            if j < len(x_row):
                total += b * ((x_row[j] - self.means[j]) / self.stds[j])
        return total


def fit_predict_ar1(train_y: Sequence[float]) -> float:
    """Simple AR(1) baseline: y_t = c + phi * y_{t-1}, predicting next value from train_y[-1]."""
    if len(train_y) < 4:
        return mean(train_y)
    x = list(train_y[:-1])
    y = list(train_y[1:])
    mx = mean(x)
    my = mean(y)
    denom = sum((xi - mx) ** 2 for xi in x)
    if denom < 1e-12:
        return my
    phi = sum((x[i] - mx) * (y[i] - my) for i in range(len(x))) / denom
    # Dampen explosive AR(1) coefficients for stability
    phi = max(-0.95, min(0.95, phi))
    c = my - phi * mx
    return c + phi * train_y[-1]


def evaluate_predictions(
    actuals: Sequence[float],
    preds: Sequence[float],
    prev_actuals: Sequence[Optional[float]],
    interval_lows: Optional[Sequence[float]] = None,
    interval_highs: Optional[Sequence[float]] = None,
) -> Dict[str, Any]:
    """
    Compute complete out-of-sample evaluation suite:
    - Numerical: MAE, RMSE, MAPE (when valid), Mean Bias, R-squared
    - Directional (Up vs Down relative to previous actual): Accuracy, Precision, Recall, F1, Confusion Matrix
    - Interval: Coverage %, Average Width
    """
    n = min(len(actuals), len(preds))
    if n == 0:
        return {"sample_size": 0}

    errors = [preds[i] - actuals[i] for i in range(n)]
    abs_errors = [abs(e) for e in errors]
    sq_errors = [e * e for e in errors]

    mae = round(sum(abs_errors) / n, 4)
    rmse = round(math.sqrt(sum(sq_errors) / n), 4)
    mean_bias = round(sum(errors) / n, 4)

    # MAPE only where |actual| >= 0.5 (avoid division blow-up near 0)
    ape_vals = [abs(preds[i] - actuals[i]) / abs(actuals[i]) * 100.0 for i in range(n) if abs(actuals[i]) >= 0.5]
    mape = round(sum(ape_vals) / len(ape_vals), 2) if len(ape_vals) >= max(3, n // 2) else None

    # R-squared
    y_mean = mean(actuals[:n])
    ss_tot = sum((actuals[i] - y_mean) ** 2 for i in range(n))
    ss_res = sum(sq_errors)
    r_squared = round(1.0 - (ss_res / ss_tot), 4) if ss_tot > 1e-12 else None

    # Directional metrics (predicting whether actual >= previous)
    tp = fp = tn = fn = 0
    for i in range(n):
        prev_v = prev_actuals[i] if i < len(prev_actuals) else None
        if prev_v is None:
            continue
        act_up = (actuals[i] - prev_v) >= 0.0
        pred_up = (preds[i] - prev_v) >= 0.0
        if pred_up and act_up:
            tp += 1
        elif pred_up and not act_up:
            fp += 1
        elif not pred_up and not act_up:
            tn += 1
        else:
            fn += 1

    dir_total = tp + fp + tn + fn
    dir_acc = round((tp + tn) / dir_total * 100.0, 1) if dir_total > 0 else None
    precision = round(tp / (tp + fp) * 100.0, 1) if (tp + fp) > 0 else None
    recall = round(tp / (tp + fn) * 100.0, 1) if (tp + fn) > 0 else None
    f1 = (
        round(2.0 * (precision * recall) / (precision + recall), 1)
        if (precision is not None and recall is not None and (precision + recall) > 0)
        else None
    )

    # Prediction Interval metrics
    coverage_pct: Optional[float] = None
    avg_width: Optional[float] = None
    if interval_lows and interval_highs and len(interval_lows) >= n:
        hits = sum(1 for i in range(n) if interval_lows[i] <= actuals[i] <= interval_highs[i])
        widths = [interval_highs[i] - interval_lows[i] for i in range(n)]
        coverage_pct = round(hits / n * 100.0, 1)
        avg_width = round(mean(widths), 4)

    return {
        "sample_size": n,
        "mae": mae,
        "rmse": rmse,
        "mape": mape,
        "mean_bias": mean_bias,
        "r_squared": r_squared,
        "directional_accuracy_pct": dir_acc,
        "precision_pct": precision,
        "recall_pct": recall,
        "f1_score_pct": f1,
        "confusion_matrix": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
        "interval_coverage_pct": coverage_pct,
        "avg_interval_width": avg_width,
    }
