"""Parse trade logs and compute performance statistics."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from easy_app.config import PROJECT_ROOT

LOG_PATH = PROJECT_ROOT / "log.txt"
PAPER_PATH = PROJECT_ROOT / "paper_trades.json"

_RESULT_RE = re.compile(
    r"slug_start_ts=(?P<ts>\d+)\s*\|\s*phase=(?P<phase>\w+)\s*\|"
    r".*?Order\s*:\s*(?P<order>UP|DOWN)\s*\|"
    r"\s*(?P<stake>\$[\d.]+)\s*\|"
    r"\s*Result\s*:\s*(?P<result>\w+)",
    re.IGNORECASE,
)
_ASSET_RE = re.compile(r"\basset=(?P<asset>[a-z0-9]+)\s*\|", re.IGNORECASE)
_RATE_RE = re.compile(r"Rate\s*:\s*([0-9]*\.?[0-9]+)", re.IGNORECASE)
_IF_WIN_RE = re.compile(r"If win\s*:\s*\$([0-9]*\.?[0-9]+)", re.IGNORECASE)
_GET_RE = re.compile(r"Get\s*:\s*\$([0-9]*\.?[0-9]+)", re.IGNORECASE)
_PNL_RE = re.compile(r"P&L\s*:\s*([+-]?[0-9]*\.?[0-9]+)", re.IGNORECASE)
_OUTCOME_RE = re.compile(r"Outcome\s*:\s*(WIN|LOSS)", re.IGNORECASE)


@dataclass
class TradeRecord:
    slug_ts: int
    phase: str
    order: str
    stake: str
    result: str
    won: Optional[bool] = None
    asset: str = ""
    outcome_label: str = ""
    order_rate: Optional[float] = None
    if_win_usd: Optional[float] = None
    get_usd: Optional[float] = None
    pnl_usd: Optional[float] = None

    @property
    def is_scored(self) -> bool:
        return self.phase == "result" and self.result.upper() not in ("PENDING", "?")


@dataclass
class PerformanceStats:
    total_scored: int = 0
    wins: int = 0
    losses: int = 0
    pending: int = 0
    win_rate: float = 0.0
    current_streak: int = 0
    streak_type: str = "none"
    up_orders: int = 0
    down_orders: int = 0
    up_wins: int = 0
    down_wins: int = 0
    recent_results: List[str] = field(default_factory=list)
    trades: List[TradeRecord] = field(default_factory=list)
    chart_labels: List[str] = field(default_factory=list)
    chart_cumulative_wins: List[int] = field(default_factory=list)
    pnl_usd: float = 0.0
    priced_trades: int = 0


def _stake_amount(rec: TradeRecord) -> Optional[float]:
    raw = (rec.stake or "").replace("$", "").replace(",", "").strip()
    if not raw or raw == "—":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _pnl_from_rate(rec: TradeRecord) -> Optional[float]:
    """Settled dollars from the fill rate: win pays stake/rate, loss costs the stake."""
    if not rec.is_scored or rec.won is None:
        return None
    stake = _stake_amount(rec)
    if stake is None:
        return None
    if rec.won:
        if rec.get_usd is not None:
            return rec.get_usd - stake
        if rec.order_rate and 0 < rec.order_rate < 1:
            return stake / rec.order_rate - stake
        return None
    if rec.order_rate or rec.get_usd is not None:
        return -stake
    return None


def _fmt_pnl(rec: TradeRecord) -> str:
    if rec.pnl_usd is not None:
        return f"{rec.pnl_usd:+.2f}"
    if rec.if_win_usd is not None and not rec.is_scored:
        return f"win {rec.if_win_usd:.2f}"
    return "—"


def _enrich_from_line(rec: TradeRecord, line: str) -> None:
    am = _ASSET_RE.search(line)
    if am:
        rec.asset = am.group("asset").lower()
    om = _OUTCOME_RE.search(line)
    if om:
        rec.outcome_label = om.group(1).upper()
    elif rec.is_scored and rec.won is not None:
        rec.outcome_label = "WIN" if rec.won else "LOSS"
    rm = _RATE_RE.search(line)
    if rm:
        try:
            rec.order_rate = float(rm.group(1))
        except ValueError:
            pass
    iw = _IF_WIN_RE.search(line)
    if iw:
        try:
            rec.if_win_usd = float(iw.group(1))
        except ValueError:
            pass
    gm = _GET_RE.search(line)
    if gm:
        try:
            rec.get_usd = float(gm.group(1))
        except ValueError:
            pass
    pm = _PNL_RE.search(line)
    if pm:
        try:
            rec.pnl_usd = float(pm.group(1))
        except ValueError:
            pass
    if rec.pnl_usd is None:
        rec.pnl_usd = _pnl_from_rate(rec)


def parse_log_line(line: str) -> Optional[TradeRecord]:
    m = _RESULT_RE.search(line.strip())
    if not m:
        return None
    order = m.group("order").upper()
    result = m.group("result").strip()
    rec = TradeRecord(
        slug_ts=int(m.group("ts")),
        phase=m.group("phase").lower(),
        order=order,
        stake=m.group("stake"),
        result=result,
    )
    if rec.is_scored:
        actual = result.upper()
        if actual in ("UP", "DOWN"):
            rec.won = order == actual
    _enrich_from_line(rec, line)
    return rec


def load_trades(log_path: Path = LOG_PATH) -> List[TradeRecord]:
    if not log_path.exists():
        return []
    trades: List[TradeRecord] = []
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        rec = parse_log_line(line)
        if rec:
            trades.append(rec)
    return trades


def compute_stats(
    trades: Optional[List[TradeRecord]] = None,
    last_n: int = 30,
) -> PerformanceStats:
    if trades is None:
        trades = load_trades()

    decided_rows = [t for t in trades if t.is_scored and t.won is not None]
    stats = PerformanceStats(trades=trades)

    # Submit lines stay "Result : pending" after a separate result line is written.
    scored_keys = {
        (t.slug_ts, t.order.upper(), (t.asset or "").lower()) for t in decided_rows
    }
    flat_keys = {
        (t.slug_ts, t.order.upper(), (t.asset or "").lower())
        for t in trades
        if t.phase == "result" and t.result.upper() == "FLAT"
    }
    pending_keys: set[tuple] = set()
    for t in trades:
        if t.phase != "submit" or t.result.lower() != "pending":
            continue
        key = (t.slug_ts, t.order.upper(), (t.asset or "").lower())
        if key in scored_keys or key in flat_keys or key in pending_keys:
            continue
        pending_keys.add(key)
    stats.pending = len(pending_keys)

    stats.total_scored = len(decided_rows)
    for t in decided_rows:
        if t.won:
            stats.wins += 1
        else:
            stats.losses += 1
        if t.order == "UP":
            stats.up_orders += 1
            if t.won:
                stats.up_wins += 1
        else:
            stats.down_orders += 1
            if t.won:
                stats.down_wins += 1
        if t.pnl_usd is not None:
            stats.pnl_usd += float(t.pnl_usd)
            stats.priced_trades += 1

    decided = stats.wins + stats.losses
    if decided > 0:
        stats.win_rate = round(100.0 * stats.wins / decided, 1)

    recent = decided_rows[-last_n:] if last_n else decided_rows
    stats.recent_results = ["W" if t.won else "L" for t in recent]

    streak = 0
    streak_type = "none"
    for t in reversed(decided_rows):
        if not t.won and streak == 0 and streak_type == "none":
            streak_type = "loss"
            streak = 1
        elif streak_type == "loss" and not t.won:
            streak += 1
        elif streak_type == "loss" and t.won:
            break
        elif t.won and streak == 0 and streak_type == "none":
            streak_type = "win"
            streak = 1
        elif streak_type == "win" and t.won:
            streak += 1
        elif streak_type == "win" and not t.won:
            break
    stats.current_streak = streak
    stats.streak_type = streak_type

    cumulative = 0
    for i, t in enumerate(decided_rows):
        if t.won:
            cumulative += 1
        stats.chart_labels.append(str(i + 1))
        stats.chart_cumulative_wins.append(cumulative)

    return stats


def format_uptime(started_at: Optional[str]) -> str:
    if not started_at:
        return "—"
    try:
        start = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - start
        hours, rem = divmod(int(delta.total_seconds()), 3600)
        mins, secs = divmod(rem, 60)
        if hours:
            return f"{hours}h {mins}m"
        if mins:
            return f"{mins}m {secs}s"
        return f"{secs}s"
    except (ValueError, TypeError):
        return "—"


def trades_to_table(trades: List[TradeRecord], limit: int = 50) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for t in reversed(trades[-limit:]):
        outcome = "—"
        if t.is_scored and t.won is not None:
            outcome = "Win" if t.won else "Loss"
        elif t.is_scored and t.result.upper() == "FLAT":
            outcome = "Flat"
        elif t.result.lower() == "pending":
            outcome = "Pending"
        rows.append(
            {
                "Time (slug)": t.slug_ts,
                "Phase": t.phase,
                "Order": t.order,
                "Stake": t.stake,
                "Result": t.result.upper() if t.result else "—",
                "Outcome": outcome,
                "Rate": f"{t.order_rate:.4f}" if t.order_rate is not None else "—",
                "P&L": _fmt_pnl(t),
            }
        )
    return rows
