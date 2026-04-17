import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config import load_config
from src.sim.paper_engine import PaperEngineConfig, run_paper_engine


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Phase D paper engine once.")
    parser.add_argument("--notional-usd", type=float, default=100.0)
    parser.add_argument("--depth-levels", type=int, default=5)
    parser.add_argument("--edge-threshold", type=float, default=0.01, help="Required net edge ratio")
    parser.add_argument("--stale-threshold-ms", type=int, default=3000)
    parser.add_argument("--poly-fee-rate", type=float, default=0.01)
    parser.add_argument("--hedge-fee-rate", type=float, default=0.005)
    parser.add_argument("--min-mapping-confidence", type=float, default=0.85)
    parser.add_argument("--right-source", default="api_sports")
    parser.add_argument("--chain-exec-ok", action="store_true")
    parser.add_argument("--notify-telegram", action="store_true")
    args = parser.parse_args()

    cfg = load_config()
    engine_cfg = PaperEngineConfig(
        notional_usd=args.notional_usd,
        depth_levels=args.depth_levels,
        edge_threshold=args.edge_threshold,
        stale_threshold_ms=args.stale_threshold_ms,
        poly_fee_rate=args.poly_fee_rate,
        hedge_fee_rate=args.hedge_fee_rate,
        min_mapping_confidence=args.min_mapping_confidence,
        right_source=args.right_source,
        chain_exec_ok=args.chain_exec_ok,
        notify_telegram=args.notify_telegram,
    )
    result = run_paper_engine(cfg, engine_cfg)
    print(json.dumps(result, ensure_ascii=True))
    for line in result["explanations"]:
        print(line)


if __name__ == "__main__":
    main()
