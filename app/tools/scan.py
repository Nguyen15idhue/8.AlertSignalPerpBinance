"""CLI quét/backfill ad-hoc duy nhất — bắt buộc qua Gateway (v1.2 §4.8).

Ví dụ:
  python -m app.tools.scan --symbols BTCUSDT,ETHUSDT --interval 1m --limit 3
  python -m app.tools.scan --symbols BTCUSDT --limit 241 --dry-run

Nguyên tắc:
- Không bao giờ gọi fapi trực tiếp; dùng BinanceRestClient + RateLimiter (bucket adhoc).
- Kiểm tra api_state.blocked_until (fail-closed nếu DB lỗi) và khóa DB chống chạy song song.
- Ước lượng weight/ETA trước; giới hạn ADHOC_MAX_WEIGHT_PER_RUN và chừa ngân sách/phút.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from sqlalchemy import text

from app.binance.ratelimit import RateLimiter, klines_weight
from app.binance.rest import (
    ApiStateUnavailable,
    BinanceBlockedError,
    BinanceHttpError,
    BinanceNetworkError,
    BinanceRestClient,
    DBApiStateStore,
    now_ms,
)
from app.config import Settings
from app.db import Database

SCAN_LOCK_NAME = "pump_short_scan"


def plan_scan(
    symbols: list[str],
    *,
    limit: int,
    adhoc_budget_per_min: int,
    max_weight_per_run: int,
) -> dict[str, Any]:
    """Tính weight/ETA; không gọi mạng."""
    per_symbol = klines_weight(limit)
    total = per_symbol * len(symbols)
    if total > max_weight_per_run:
        raise ValueError(
            f"Tổng weight {total} vượt ADHOC_MAX_WEIGHT_PER_RUN={max_weight_per_run}; "
            "hãy chia nhỏ danh sách symbol."
        )
    if adhoc_budget_per_min <= 0:
        eta_sec = float("inf")
    else:
        eta_sec = total / adhoc_budget_per_min * 60.0
    return {
        "symbols": len(symbols),
        "weight_per_symbol": per_symbol,
        "total_weight": total,
        "adhoc_budget_per_min": adhoc_budget_per_min,
        "eta_sec": eta_sec,
        "min_run_sec": eta_sec,
    }


def _parse_symbols(raw: str) -> list[str]:
    items = [part.strip().upper() for part in raw.split(",") if part.strip()]
    # giữ thứ tự, bỏ trùng
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    if not result:
        raise ValueError("Cần ít nhất 1 symbol")
    return result


async def run_scan(
    symbols: list[str],
    *,
    interval: str,
    limit: int,
    out_path: str | None,
    dry_run: bool,
) -> int:
    settings = Settings()
    plan = plan_scan(
        symbols,
        limit=limit,
        adhoc_budget_per_min=settings.adhoc_weight_budget_per_min,
        max_weight_per_run=settings.adhoc_max_weight_per_run,
    )
    print(
        "Kế hoạch scan: "
        f"{plan['symbols']} symbol, weight/symbol={plan['weight_per_symbol']}, "
        f"tổng={plan['total_weight']}, ETA tối thiểu={plan['eta_sec']:.1f}s "
        f"(ngân sách adhoc {plan['adhoc_budget_per_min']}/phút)"
    )
    if dry_run:
        print(json.dumps(plan, ensure_ascii=False))
        return 0

    db = Database(settings)
    limiter = RateLimiter(lambda: settings, clock=lambda: now_ms())
    client = BinanceRestClient(
        lambda: settings,
        limiter,
        DBApiStateStore(db.session_factory),
        worker="scan",
    )
    try:
        async with db.engine.connect() as conn:
            got = await conn.scalar(
                text("SELECT GET_LOCK(:name, 0)"), {"name": SCAN_LOCK_NAME}
            )
            if got != 1:
                print(
                    "Đang có scan ad-hoc khác chạy; không chạy song song. Dừng.",
                    file=sys.stderr,
                )
                return 2
            try:
                outputs: list[dict[str, Any]] = []
                for symbol in symbols:
                    try:
                        data = await client.get_klines(
                            symbol,
                            interval=interval,
                            limit=limit,
                            priority="ADHOC",
                            bucket="adhoc",
                        )
                    except BinanceBlockedError as exc:
                        print(
                            f"Bị chặn REST ({exc.reason}); còn {exc.remaining_ms / 1000:.1f}s. "
                            "Dừng scan, KHÔNG thử lại.",
                            file=sys.stderr,
                        )
                        return 3
                    except ApiStateUnavailable as exc:
                        print(
                            f"Không đọc được api_state (fail-closed): {exc}. Dừng.",
                            file=sys.stderr,
                        )
                        return 3
                    except (BinanceHttpError, BinanceNetworkError) as exc:
                        print(f"Lỗi {symbol}: {exc}", file=sys.stderr)
                        continue
                    outputs.append(
                        {
                            "symbol": symbol,
                            "interval": interval,
                            "limit": limit,
                            "bars": len(data),
                            "data": data,
                        }
                    )
                text_out = json.dumps(outputs, ensure_ascii=False)
                if out_path:
                    with open(out_path, "w", encoding="utf-8") as fh:
                        fh.write(text_out)
                    print(f"Đã ghi {len(outputs)} symbol vào {out_path}")
                else:
                    print(text_out)
                return 0
            finally:
                try:
                    await conn.scalar(
                        text("SELECT RELEASE_LOCK(:name)"), {"name": SCAN_LOCK_NAME}
                    )
                except Exception as exc:
                    print(f"Cảnh báo: không release được lock: {exc}", file=sys.stderr)
    finally:
        await client.aclose()
        await db.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.tools.scan",
        description="Scan/backfill ad-hoc qua Gateway Binance (bucket adhoc, tôn trọng api_state).",
    )
    parser.add_argument("--symbols", required=True, help="Danh sách symbol cách nhau dấu phẩy")
    parser.add_argument("--interval", default="1m", help="Khung thời gian (mặc định 1m)")
    parser.add_argument("--limit", type=int, default=3, help="Số nến mỗi symbol (1..1500)")
    parser.add_argument("--out", default=None, help="Ghi JSON ra file thay vì stdout")
    parser.add_argument(
        "--dry-run", action="store_true", help="Chỉ in kế hoạch weight/ETA, không gọi mạng"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    args = build_parser().parse_args(argv)
    try:
        symbols = _parse_symbols(args.symbols)
        if args.limit < 1 or args.limit > 1500:
            raise ValueError("--limit phải trong 1..1500")
        return asyncio.run(
            run_scan(
                symbols,
                interval=args.interval,
                limit=args.limit,
                out_path=args.out,
                dry_run=args.dry_run,
            )
        )
    except ValueError as exc:
        print(f"Lỗi tham số: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
