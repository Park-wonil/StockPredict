"""AI API cost estimation and monthly budget guardrails.

The trading system should never let model usage grow silently.  These helpers
estimate cost before API integration and provide a simple budget status for the
dashboard and CLI.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


MODEL_PRICES_USD_PER_1M: dict[str, dict[str, float]] = {
    "gpt-5.5": {"input": 5.00, "cached_input": 0.50, "output": 30.00},
    "gpt-5.4": {"input": 2.50, "cached_input": 0.25, "output": 15.00},
    "gpt-5.4-mini": {"input": 0.75, "cached_input": 0.075, "output": 4.50},
    "gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.00},
    "gpt-5-mini": {"input": 0.25, "cached_input": 0.025, "output": 2.00},
    "gpt-5-nano": {"input": 0.05, "cached_input": 0.005, "output": 0.40},
}


@dataclass(frozen=True)
class AICallProfile:
    name: str
    model: str
    daily_calls: int
    input_tokens_per_call: int
    output_tokens_per_call: int
    cached_input_ratio: float = 0.0


@dataclass(frozen=True)
class AICostLine:
    name: str
    model: str
    monthly_calls: int
    monthly_input_tokens: int
    monthly_cached_input_tokens: int
    monthly_output_tokens: int
    estimated_cost_usd: float


@dataclass(frozen=True)
class AICostPlan:
    monthly_budget_usd: float
    trading_days: int
    estimated_monthly_cost_usd: float
    budget_usage_pct: float
    status: str
    recommendation: str
    lines: list[AICostLine]

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["lines"] = [asdict(line) for line in self.lines]
        return payload


def estimate_profile_cost(profile: AICallProfile, trading_days: int) -> AICostLine:
    if profile.model not in MODEL_PRICES_USD_PER_1M:
        raise ValueError(f"Unknown AI model price: {profile.model}")
    if not 0 <= profile.cached_input_ratio <= 1:
        raise ValueError("cached_input_ratio must be between 0 and 1")

    prices = MODEL_PRICES_USD_PER_1M[profile.model]
    monthly_calls = max(0, int(profile.daily_calls)) * max(0, int(trading_days))
    input_tokens = monthly_calls * max(0, int(profile.input_tokens_per_call))
    output_tokens = monthly_calls * max(0, int(profile.output_tokens_per_call))
    cached_input = int(input_tokens * profile.cached_input_ratio)
    uncached_input = input_tokens - cached_input

    cost = (
        uncached_input / 1_000_000 * prices["input"]
        + cached_input / 1_000_000 * prices["cached_input"]
        + output_tokens / 1_000_000 * prices["output"]
    )
    return AICostLine(
        name=profile.name,
        model=profile.model,
        monthly_calls=monthly_calls,
        monthly_input_tokens=input_tokens,
        monthly_cached_input_tokens=cached_input,
        monthly_output_tokens=output_tokens,
        estimated_cost_usd=round(cost, 2),
    )


def build_recommended_profiles(
    *,
    universe_size: int,
    finalist_calls_per_day: int,
    screening_model: str = "gpt-5.4-mini",
    finalist_model: str = "gpt-5.5",
) -> list[AICallProfile]:
    """Recommended cost-controlled routing for Top300 trading.

    Top300 is not sent to a frontier model one by one.  The expensive model is
    reserved for final candidates after quant filters.
    """
    top30_calls = min(30, max(0, universe_size))
    return [
        AICallProfile(
            name="market_news_digest",
            model=screening_model,
            daily_calls=3,
            input_tokens_per_call=3_000,
            output_tokens_per_call=600,
            cached_input_ratio=0.30,
        ),
        AICallProfile(
            name="top30_event_risk_tags",
            model=screening_model,
            daily_calls=top30_calls,
            input_tokens_per_call=1_200,
            output_tokens_per_call=250,
            cached_input_ratio=0.10,
        ),
        AICallProfile(
            name="final_candidate_deep_review",
            model=finalist_model,
            daily_calls=max(0, finalist_calls_per_day),
            input_tokens_per_call=4_000,
            output_tokens_per_call=900,
            cached_input_ratio=0.20,
        ),
    ]


def build_cost_plan(
    *,
    monthly_budget_usd: float,
    trading_days: int,
    universe_size: int,
    finalist_calls_per_day: int,
    screening_model: str = "gpt-5.4-mini",
    finalist_model: str = "gpt-5.5",
) -> AICostPlan:
    profiles = build_recommended_profiles(
        universe_size=universe_size,
        finalist_calls_per_day=finalist_calls_per_day,
        screening_model=screening_model,
        finalist_model=finalist_model,
    )
    lines = [estimate_profile_cost(profile, trading_days) for profile in profiles]
    total = round(sum(line.estimated_cost_usd for line in lines), 2)
    usage = round(total / monthly_budget_usd * 100, 1) if monthly_budget_usd > 0 else 999.0
    status, recommendation = _budget_status(usage, finalist_calls_per_day)
    return AICostPlan(
        monthly_budget_usd=round(monthly_budget_usd, 2),
        trading_days=trading_days,
        estimated_monthly_cost_usd=total,
        budget_usage_pct=usage,
        status=status,
        recommendation=recommendation,
        lines=lines,
    )


def should_allow_ai_call(plan: AICostPlan, spent_month_to_date_usd: float) -> tuple[bool, str]:
    if spent_month_to_date_usd >= plan.monthly_budget_usd:
        return False, "AI 월 예산 초과 — 신규 API 호출 차단"
    if plan.status == "BLOCK":
        return False, "예상 월 비용이 예산을 초과 — 호출 설계 조정 필요"
    if spent_month_to_date_usd >= plan.monthly_budget_usd * 0.8:
        return True, "AI 월 예산 80% 이상 사용 — 최종 후보 심층 분석만 허용"
    return True, "AI 예산 정상"


def _budget_status(usage_pct: float, finalist_calls_per_day: int) -> tuple[str, str]:
    if usage_pct > 100:
        return "BLOCK", "월 예산 초과 예상. 최종 후보 수 또는 고가 모델 호출 횟수를 줄이세요."
    if usage_pct > 80:
        return "WARN", "월 예산 80% 이상 사용 예상. 장중 반복 호출을 제한하세요."
    if finalist_calls_per_day > 10:
        return "WATCH", "최종 후보 심층 분석 수가 많습니다. 퀀트 필터로 5~10개까지 압축하세요."
    return "OK", "Top300은 룰/저가 모델, 최종 후보만 고성능 모델로 분석하는 설계가 적정합니다."
