#!/usr/bin/env python3
"""Operational diagnostics for the paper/live trading event log.

This is intentionally separate from quant validation. It answers the practical
question: "Did the bot scan, evaluate, and place/cancel orders?"
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from datetime import datetime, time
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "trading_bot" / "data" / "trading_bot.sqlite3"
PIPELINE_EVENTS = {
    "strategy_signal",
    "market_regime",
    "market_environment",
    "risk_assessment",
    "ai_trade_confirm",
    "buy_skip",
    "order_unfilled",
    "order",
    "broker_order",
}


def _load_events(db_path: Path, limit: int) -> list[dict[str, Any]]:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT id, created_at, event_type, source, severity, payload_json
            FROM events
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    events: list[dict[str, Any]] = []
    for row in rows:
        payload = json.loads(row["payload_json"])
        events.append({
            "id": row["id"],
            "created_at": row["created_at"],
            "event_type": row["event_type"],
            "source": row["source"],
            "severity": row["severity"],
            "payload": payload,
        })
    return events


def _latest(events: list[dict[str, Any]], event_type: str) -> dict[str, Any] | None:
    return next((event for event in events if event["event_type"] == event_type), None)


def _candidate_names(signal: dict[str, Any] | None) -> str:
    if not signal:
        return "-"
    candidates = (signal.get("payload") or {}).get("candidates") or []
    if not candidates:
        return "-"
    names = []
    for candidate in candidates[:8]:
        names.append(f"{candidate.get('ticker')}:{candidate.get('name') or ''}")
    suffix = "" if len(candidates) <= 8 else f" 외 {len(candidates) - 8}개"
    return ", ".join(names) + suffix


def _event_time(event: dict[str, Any] | None) -> time | None:
    if not event:
        return None
    value = event.get("created_at")
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)).time()
    except ValueError:
        return None


def _is_buy_window(event: dict[str, Any] | None) -> bool:
    t = _event_time(event)
    if t is None:
        return False
    return time(9, 0) <= t <= time(15, 0)


def build_report(db_path: Path = DEFAULT_DB, limit: int = 500) -> dict[str, Any]:
    if not db_path.exists():
        return {
            "ok": False,
            "db_path": str(db_path),
            "diagnosis": "이벤트 DB가 없습니다.",
            "next_action": "봇을 한 번 실행해 이벤트 로그를 생성하세요.",
        }

    events = _load_events(db_path, limit)
    counts = Counter(event["event_type"] for event in events)
    latest_signal = _latest(events, "strategy_signal")
    latest_order = _latest(events, "order")
    latest_broker_order = _latest(events, "broker_order")
    latest_skip = _latest(events, "buy_skip")
    latest_risk = _latest(events, "risk_assessment")
    latest_unfilled = _latest(events, "order_unfilled")
    latest_kis = _latest(events, "kis_check")
    latest_offhours_status = _latest(events, "offhours_status")
    latest_offhours_plan = _latest(events, "offhours_plan")

    signal_payload = (latest_signal or {}).get("payload") or {}
    candidate_count = int(signal_payload.get("candidate_count") or 0)
    gap_passed = int(signal_payload.get("gap_passed") or 0)
    reject_reasons = signal_payload.get("reject_reasons") or {}
    signal_in_buy_window = _is_buy_window(latest_signal)

    if latest_order or latest_broker_order:
        diagnosis = "주문 이벤트가 있습니다. 최근 주문 상태와 체결 수량을 확인하세요."
        next_action = "대시보드 주문/체결 로그와 KIS 체결 내역을 대조하세요."
    elif latest_unfilled:
        diagnosis = "주문은 나갔지만 미체결/취소 기록이 있습니다."
        next_action = "시장가/지정가 유형, 주문 가능 수량, 장 상태, 호가 스프레드를 확인하세요."
    elif latest_skip:
        payload = latest_skip.get("payload") or {}
        diagnosis = f"최근 매수 스킵: {payload.get('ticker')} / {payload.get('reason')}"
        next_action = "buy_skip details와 risk_assessment를 같이 확인하세요."
    elif latest_offhours_plan:
        payload = latest_offhours_plan.get("payload") or {}
        diagnosis = f"장외 준비 완료: 후보 {payload.get('candidate_count', 0)}개"
        next_action = f"다음 매수창({payload.get('next_buy_start', '-')})에 후보를 재검증한 뒤 주문합니다."
    elif latest_offhours_status:
        payload = latest_offhours_status.get("payload") or {}
        diagnosis = f"장외 대기: {payload.get('label') or payload.get('phase')}"
        next_action = payload.get("action") or "장중 자동매수 가능 시간에 재확인하세요."
    elif latest_risk:
        payload = latest_risk.get("payload") or {}
        if payload.get("allowed") is False:
            diagnosis = "리스크 엔진에서 매수가 차단됐습니다."
            next_action = payload.get("summary") or "blocking_checks를 확인하세요."
        else:
            diagnosis = "리스크 평가는 통과했지만 이후 주문 이벤트가 없습니다."
            next_action = "AI 확인 또는 execution.submit_order 전후 예외 로그를 확인하세요."
    elif candidate_count > 0 and not signal_in_buy_window:
        diagnosis = "후보는 생성됐지만 매수 가능 시간대 밖의 스캔입니다."
        next_action = "장중 09:00~15:00에 --run-all --paper-orders 또는 자동 스케줄러 상태를 확인하세요."
    elif candidate_count > 0:
        diagnosis = "후보는 생성됐지만 매수 평가/주문 단계 이벤트가 없습니다."
        next_action = "스케줄러에서 screener 이후 trader.evaluate_and_buy가 호출되는지 확인하세요."
    elif latest_signal:
        diagnosis = "스캔은 실행됐지만 최종 후보가 없습니다."
        next_action = "reject_reasons를 보고 갭/거래량/섹터 제한을 조정할지 검토하세요."
    else:
        diagnosis = "최근 스캔 이벤트가 없습니다."
        next_action = "장중 스케줄러 실행 여부와 KIS 연결 상태를 확인하세요."

    return {
        "ok": True,
        "db_path": str(db_path),
        "events_scanned": len(events),
        "event_counts": {k: counts[k] for k in sorted(counts)},
        "latest": {
            "strategy_signal_at": (latest_signal or {}).get("created_at"),
            "strategy_signal_in_buy_window": signal_in_buy_window,
            "candidate_count": candidate_count,
            "gap_passed": gap_passed,
            "candidates": _candidate_names(latest_signal),
            "reject_reasons": reject_reasons,
            "risk_assessment_at": (latest_risk or {}).get("created_at"),
            "buy_skip_at": (latest_skip or {}).get("created_at"),
            "order_at": (latest_order or {}).get("created_at"),
            "broker_order_at": (latest_broker_order or {}).get("created_at"),
            "order_unfilled_at": (latest_unfilled or {}).get("created_at"),
            "kis_check_at": (latest_kis or {}).get("created_at"),
            "offhours_status_at": (latest_offhours_status or {}).get("created_at"),
            "offhours_plan_at": (latest_offhours_plan or {}).get("created_at"),
        },
        "diagnosis": diagnosis,
        "next_action": next_action,
    }


def print_report(report: dict[str, Any]) -> None:
    print("=== StockPredict 운영 진단 ===")
    print(f"DB: {report.get('db_path')}")
    if not report.get("ok"):
        print(f"진단: {report.get('diagnosis')}")
        print(f"다음: {report.get('next_action')}")
        return

    latest = report["latest"]
    print(f"최근 스캔: {latest.get('strategy_signal_at')}")
    print(f"갭 통과/최종 후보: {latest.get('gap_passed')} / {latest.get('candidate_count')}")
    print(f"후보: {latest.get('candidates')}")
    print(f"최근 리스크 평가: {latest.get('risk_assessment_at') or '-'}")
    print(f"최근 매수 스킵: {latest.get('buy_skip_at') or '-'}")
    print(f"최근 주문: {latest.get('order_at') or latest.get('broker_order_at') or '-'}")
    print(f"최근 미체결: {latest.get('order_unfilled_at') or '-'}")
    print(f"최근 장외 상태/준비: {latest.get('offhours_status_at') or '-'} / {latest.get('offhours_plan_at') or '-'}")
    print(f"진단: {report.get('diagnosis')}")
    print(f"다음: {report.get('next_action')}")

    rejects = latest.get("reject_reasons") or {}
    if rejects:
        print("탈락 사유:")
        for reason, count in sorted(rejects.items(), key=lambda item: item[1], reverse=True)[:8]:
            print(f"  - {reason}: {count}")


def main() -> int:
    parser = argparse.ArgumentParser(description="StockPredict 운영 이벤트 진단")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="trading_bot.sqlite3 경로")
    parser.add_argument("--limit", type=int, default=500, help="최근 이벤트 조회 개수")
    parser.add_argument("--json", action="store_true", help="JSON으로 출력")
    args = parser.parse_args()

    report = build_report(Path(args.db), args.limit)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report)
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
