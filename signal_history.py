"""Persistent signal/alert history for ViaChart (JSON, backward compatible)."""
import json
import logging
import os
from datetime import datetime, timezone

log = logging.getLogger(__name__)
HISTORY_FILE = os.getenv("VIACHART_HISTORY_FILE", "state/signal_history.json")
os.makedirs(os.path.dirname(HISTORY_FILE) or ".", exist_ok=True)


def load_history():
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        log.error("Cannot read signal history: %s", exc)
        return {}


def save_history(history):
    os.makedirs(os.path.dirname(HISTORY_FILE) or ".", exist_ok=True)
    temp = HISTORY_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)
    os.replace(temp, HISTORY_FILE)


def add_signal(symbol, analysis):
    history = load_history()
    history.setdefault(symbol, [])
    record = {
        "date": datetime.now(timezone.utc).isoformat(),
        "kind": "SPOT_ENTRY",
        "price_at_signal": analysis["price"], "score": analysis["score"],
        "entry_low": analysis["entry_low"], "entry_high": analysis["entry_high"],
        "stop": analysis["stop"], "tp1": analysis["tp1"],
        "tp2": analysis["tp2"], "tp3": analysis["tp3"],
        "signal_type": analysis.get("signal_type"),
        "qualified_paths": analysis.get("qualified_paths", []),
        "path_scores": analysis.get("path_scores", {}),
        "futures": analysis.get("futures", {}),
        "market_positioning": analysis.get("market_positioning", {}),
        "entry_checks": analysis.get("entry_checks", {}),
        "reward_risk": analysis.get("reward_risk"),
        "entry_confirmed": analysis.get("entry_confirmed", False),
        "reasons": analysis.get("reasons", []),
        "result": "OPEN", "result_price": None, "result_date": None,
    }
    history[symbol].append(record)
    save_history(history)
    return record


def add_alert(symbol, analysis):
    history = load_history()
    history.setdefault(symbol, [])
    record = {
        "date": datetime.now(timezone.utc).isoformat(), "kind": "EARLY_ALERT",
        "price_at_signal": analysis["price"], "score": analysis["score"],
        "signal_type": analysis.get("signal_type"),
        "qualified_paths": analysis.get("qualified_paths", []),
        "path_scores": analysis.get("path_scores", {}),
        "reasons": analysis.get("reasons", []), "result": "ALERT_ONLY",
    }
    history[symbol].append(record)
    save_history(history)
    return record


def get_all_signals(symbol):
    return load_history().get(symbol, [])


def update_result(symbol, current_price):
    history = load_history()
    signals = history.get(symbol, [])
    entry_records = [r for r in signals if r.get("kind", "SPOT_ENTRY") == "SPOT_ENTRY"]
    if not entry_records:
        return None
    last = entry_records[-1]
    if last.get("result") and not str(last.get("result")).startswith("OPEN"):
        return last
    tp1, tp2, tp3 = (last.get(k) or 0 for k in ("tp1", "tp2", "tp3"))
    stop, entry = last.get("stop") or 0, last.get("price_at_signal") or 0
    # OHLC path is unavailable here; conservative status checks use current price only.
    if tp3 and current_price >= tp3: last["result"] = "TP3_HIT"
    elif tp2 and current_price >= tp2: last["result"] = "TP2_HIT"
    elif tp1 and current_price >= tp1: last["result"] = "TP1_HIT"
    elif stop and current_price <= stop: last["result"] = "STOPPED"
    else:
        change = ((current_price / entry) - 1) * 100 if entry else 0
        last["result"] = f"OPEN ({change:+.1f}%)"
    last["result_price"] = current_price
    last["result_date"] = datetime.now(timezone.utc).isoformat()
    save_history(history)
    return last
