"""Pure-stdlib metrics for the FactThread evaluation harness.

Nothing here reads files, calls a model or touches the network.

Conventions (so every number in docs/evaluation.md is reproducible):

* A *prediction* is one of the verdict labels, or ``None`` when no verdict was
  published. ``None`` is scored as ``"no_verdict"``: it is never correct and it
  is not a class in macro-F1.
* *Abstention* means the system declined to decide: ``insufficient_evidence``
  or no verdict. ``not_verifiable`` is a decision about the claim type, not an
  abstention, and counts as decisive.
* **False-supported rate** = P(pred == supported | gold != supported). This is
  the error the product must not make (a published "supported" that is not).
* **Coverage** = share of items with a decisive prediction. **Selective risk**
  = error rate among those items. A *risk-coverage curve* needs a per-item
  score; where a system publishes none (the verdict judge does not publish a
  numeric confidence on purpose) only the single operating point exists.
* Bootstrap CIs resample items with replacement (seeded, percentile method).
  They are reported with the sample size; with n < 10 they are not meaningful
  and :func:`ci_note` says so. For plain proportions a Wilson interval is also
  given because the bootstrap interval of 0/n or n/n collapses to a point.
"""

from __future__ import annotations

import math
import random
from collections import Counter
from typing import Any, Callable, Iterable, Sequence

NO_VERDICT = "no_verdict"
ABSTAIN = frozenset({"insufficient_evidence", NO_VERDICT})
DEFAULT_SEED = 20261119
DEFAULT_BOOT = 2000


def norm_pred(pred: Any) -> str:
    return NO_VERDICT if pred in (None, "") else str(pred)


def accuracy(gold: Sequence[str], pred: Sequence[Any]) -> float | None:
    if not gold:
        return None
    return sum(1 for g, p in zip(gold, pred) if g == norm_pred(p)) / len(gold)


def label_set(gold: Iterable[str], pred: Iterable[Any]) -> list[str]:
    """Labels used by macro-F1: everything that appears as gold or as a real prediction."""
    found = set(gold) | {norm_pred(p) for p in pred}
    found.discard(NO_VERDICT)
    return sorted(found)


def per_class(gold: Sequence[str], pred: Sequence[Any], labels: Sequence[str]) -> dict[str, dict[str, Any]]:
    preds = [norm_pred(p) for p in pred]
    out: dict[str, dict[str, Any]] = {}
    for label in labels:
        tp = sum(1 for g, p in zip(gold, preds) if g == label and p == label)
        fp = sum(1 for g, p in zip(gold, preds) if g != label and p == label)
        fn = sum(1 for g, p in zip(gold, preds) if g == label and p != label)
        precision = tp / (tp + fp) if tp + fp else None
        recall = tp / (tp + fn) if tp + fn else None
        if tp + fp + fn == 0:
            f1 = None  # label absent from this sample entirely
        elif tp == 0:
            f1 = 0.0
        else:
            f1 = 2 * precision * recall / (precision + recall)  # type: ignore[operator]
        out[label] = {"precision": precision, "recall": recall, "f1": f1, "support": tp + fn, "predicted": tp + fp}
    return out


def macro_f1(gold: Sequence[str], pred: Sequence[Any], labels: Sequence[str] | None = None) -> float | None:
    labels = list(labels) if labels is not None else label_set(gold, pred)
    scores = [row["f1"] for row in per_class(gold, pred, labels).values() if row["f1"] is not None]
    return sum(scores) / len(scores) if scores else None


def confusion(gold: Sequence[str], pred: Sequence[Any]) -> dict[str, dict[str, int]]:
    table: dict[str, Counter] = {}
    for g, p in zip(gold, pred):
        table.setdefault(g, Counter())[norm_pred(p)] += 1
    return {g: dict(sorted(row.items())) for g, row in sorted(table.items())}


def false_supported(gold: Sequence[str], pred: Sequence[Any]) -> tuple[int, int]:
    """(published 'supported' where gold is not supported, items whose gold is not supported)."""
    not_supported = [(g, p) for g, p in zip(gold, pred) if g != "supported"]
    return sum(1 for _, p in not_supported if norm_pred(p) == "supported"), len(not_supported)


def false_supported_rate(gold: Sequence[str], pred: Sequence[Any]) -> float | None:
    bad, total = false_supported(gold, pred)
    return bad / total if total else None


def is_decisive(pred: Any) -> bool:
    return norm_pred(pred) not in ABSTAIN


def coverage(pred: Sequence[Any]) -> float | None:
    return sum(1 for p in pred if is_decisive(p)) / len(pred) if pred else None


def selective_risk(gold: Sequence[str], pred: Sequence[Any]) -> float | None:
    decided = [(g, p) for g, p in zip(gold, pred) if is_decisive(p)]
    if not decided:
        return None
    return sum(1 for g, p in decided if g != norm_pred(p)) / len(decided)


def abstention_profile(gold: Sequence[str], pred: Sequence[Any]) -> dict[str, Any]:
    """How abstention was used: needed (gold is insufficient) vs unnecessary."""
    should = [(g, p) for g, p in zip(gold, pred) if g == "insufficient_evidence"]
    decisive_gold = [(g, p) for g, p in zip(gold, pred) if g != "insufficient_evidence"]
    return {
        "coverage": coverage(pred),
        "selective_risk": selective_risk(gold, pred),
        "abstained_when_gold_insufficient": _ratio(sum(1 for _, p in should if not is_decisive(p)), len(should)),
        "abstained_when_gold_decisive": _ratio(sum(1 for _, p in decisive_gold if not is_decisive(p)), len(decisive_gold)),
    }


def _ratio(k: int, n: int) -> float | None:
    return k / n if n else None


def risk_coverage_curve(gold: Sequence[str], pred: Sequence[Any], score: Sequence[float | None]) -> dict[str, Any]:
    """Selective-risk vs coverage as the abstention threshold on ``score`` is lowered.

    Items with ``score is None`` or a non-decisive prediction are never answered.
    Ties are answered together. ``aurc`` is the area under the risk-coverage
    curve (trapezoid over observed points, anchored at coverage 0 with the first
    point's risk); lower is better. Returns an empty curve when nothing is scored.
    """
    n = len(gold)
    scored = [
        (float(s), g != norm_pred(p))
        for g, p, s in zip(gold, pred, score)
        if s is not None and is_decisive(p)
    ]
    scored.sort(key=lambda item: -item[0])
    points: list[dict[str, Any]] = []
    answered = errors = 0
    index = 0
    while index < len(scored):
        threshold = scored[index][0]
        while index < len(scored) and scored[index][0] == threshold:
            answered += 1
            errors += 1 if scored[index][1] else 0
            index += 1
        points.append({"threshold": threshold, "coverage": answered / n, "risk": errors / answered, "answered": answered})
    aurc = None
    if points:
        xs = [0.0] + [p["coverage"] for p in points]
        ys = [points[0]["risk"]] + [p["risk"] for p in points]
        aurc = sum((xs[i] - xs[i - 1]) * (ys[i] + ys[i - 1]) / 2 for i in range(1, len(xs)))
    return {"n": n, "points": points, "aurc": aurc}


def recall_at_k(ranked: Sequence[Sequence[Any]], relevant: Sequence[Iterable[Any]], k: int) -> float | None:
    """Mean over queries of 1 if any relevant item is in the top k (hit-rate form of recall@k).

    Queries with no relevant item are skipped (they cannot be hit).
    """
    hits: list[int] = []
    for items, gold in zip(ranked, relevant):
        gold = set(gold)
        if not gold:
            continue
        hits.append(1 if any(item in gold for item in list(items)[:k]) else 0)
    return sum(hits) / len(hits) if hits else None


def mean_reciprocal_rank(ranked: Sequence[Sequence[Any]], relevant: Sequence[Iterable[Any]]) -> float | None:
    values: list[float] = []
    for items, gold in zip(ranked, relevant):
        gold = set(gold)
        if not gold:
            continue
        rank = next((i + 1 for i, item in enumerate(items) if item in gold), None)
        values.append(1 / rank if rank else 0.0)
    return sum(values) / len(values) if values else None


def percentile(values: Sequence[float], q: float) -> float | None:
    """Linear-interpolated percentile, q in [0, 100]."""
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q / 100
    low, high = math.floor(pos), math.ceil(pos)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def bootstrap_ci(
    items: Sequence[Any],
    stat: Callable[[Sequence[Any]], float | None],
    *,
    n_boot: int = DEFAULT_BOOT,
    seed: int = DEFAULT_SEED,
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Percentile bootstrap over ``items``. ``stat`` may return None for a degenerate resample."""
    point = stat(items) if items else None
    if not items or point is None:
        return {"point": point, "lo": None, "hi": None, "n": len(items), "n_boot_valid": 0, "ci_note": ci_note(len(items))}
    rng = random.Random(seed)
    draws: list[float] = []
    size = len(items)
    for _ in range(n_boot):
        value = stat([items[rng.randrange(size)] for _ in range(size)])
        if value is not None:
            draws.append(value)
    lo = percentile(draws, 100 * alpha / 2)
    hi = percentile(draws, 100 * (1 - alpha / 2))
    return {"point": point, "lo": lo, "hi": hi, "n": size, "n_boot_valid": len(draws), "ci_note": ci_note(size)}


def paired_diff_ci(
    a: Sequence[float], b: Sequence[float], *, n_boot: int = DEFAULT_BOOT, seed: int = DEFAULT_SEED, alpha: float = 0.05
) -> dict[str, Any]:
    """Bootstrap CI of mean(a) - mean(b) over paired per-item values (resampling items, not values)."""
    pairs = list(zip(a, b))
    return bootstrap_ci(pairs, lambda s: sum(x - y for x, y in s) / len(s), n_boot=n_boot, seed=seed, alpha=alpha)


def wilson_ci(k: int, n: int, z: float = 1.96) -> dict[str, Any]:
    if n <= 0:
        return {"point": None, "lo": None, "hi": None, "n": 0}
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return {"point": p, "lo": max(0.0, centre - half), "hi": min(1.0, centre + half), "n": n, "k": k}


def ci_note(n: int) -> str | None:
    if n < 10:
        return f"n={n}: interval is not meaningful"
    if n < 30:
        return f"n={n}: interval is wide; treat as a smoke result"
    return None


def fmt(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def fmt_ci(ci: dict[str, Any], digits: int = 2) -> str:
    if ci.get("point") is None:
        return "n/a"
    if ci.get("lo") is None:
        return f"{ci['point']:.{digits}f}"
    return f"{ci['point']:.{digits}f} [{ci['lo']:.{digits}f}, {ci['hi']:.{digits}f}]"
