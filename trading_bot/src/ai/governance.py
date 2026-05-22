"""Institutional AI investment committee governance.

These definitions are intentionally deterministic.  They are used by the
dashboard and later by the AI consensus layer so every recommendation carries
role ownership, uncertainty, validation requirements, and model-risk controls.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class CommitteeRole:
    role_id: str
    title: str
    mandate: str
    horizon: str
    risk_posture: str
    primary_questions: tuple[str, ...]
    blocks_trade_when: tuple[str, ...]
    required_evidence: tuple[str, ...]

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ModelRiskControl:
    control_id: str
    name: str
    purpose: str
    pass_condition: str
    failure_action: str

    def to_dict(self) -> dict:
        return asdict(self)


committee_roles: tuple[CommitteeRole, ...] = (
    CommitteeRole(
        role_id="kr_equity_research",
        title="한국주식 리서치 애널리스트",
        mandate="실적, 밸류에이션, 산업 경쟁력, 한국시장 특수성을 검증한다.",
        horizon="3-12개월",
        risk_posture="중립",
        primary_questions=(
            "실적 방향성이 가격에 충분히 반영됐는가",
            "밸류에이션이 업종 내 상대적으로 방어 가능한가",
            "공시/재무 데이터 품질이 판단 가능한 수준인가",
        ),
        blocks_trade_when=(
            "핵심 재무 데이터가 결측이거나 출처가 불명확할 때",
            "투자 논거가 단일 이벤트나 확인되지 않은 뉴스에 의존할 때",
        ),
        required_evidence=("최근 가격/거래량", "밸류에이션", "재무 품질", "산업/섹터 맥락"),
    ),
    CommitteeRole(
        role_id="quant_trader",
        title="퀀트 트레이더",
        mandate="신호의 통계적 안정성, 체결 가능성, 슬리피지, 레짐별 성과를 검증한다.",
        horizon="분-수주",
        risk_posture="엄격",
        primary_questions=(
            "이 신호는 표본 밖에서도 작동했는가",
            "거래비용과 슬리피지를 반영해도 기대값이 남는가",
            "현재 레짐에서 같은 전략의 손실 꼬리가 커지지 않았는가",
        ),
        blocks_trade_when=(
            "백테스트/워크포워드 검증이 없을 때",
            "거래량 대비 주문 크기가 과도할 때",
            "최근 변동성 급증으로 모델 가정이 깨졌을 때",
        ),
        required_evidence=("OOS 성과", "MDD", "Profit Factor", "Exposure Time", "유동성 지표"),
    ),
    CommitteeRole(
        role_id="ai_modeling_phd",
        title="AI 모델링 전문가",
        mandate="모델 환각, 데이터 누수, 과최적화, 설명 가능성, 재현성을 검증한다.",
        horizon="모델 수명 전체",
        risk_posture="매우 엄격",
        primary_questions=(
            "AI가 제공되지 않은 데이터를 추론하거나 생성하지 않았는가",
            "신호 산출 과정이 재현 가능한 로그로 남는가",
            "모델 신뢰도와 불확실성이 수치로 분리되어 있는가",
        ),
        blocks_trade_when=(
            "근거 문장과 입력 데이터가 연결되지 않을 때",
            "confidence가 높지만 데이터 품질이 낮을 때",
            "프롬프트/모델 변경 후 회귀 검증이 없을 때",
        ),
        required_evidence=("입력 데이터 스냅샷", "프롬프트 버전", "모델 버전", "파싱 결과", "불확실성 요인"),
    ),
    CommitteeRole(
        role_id="risk_cio",
        title="리스크 총괄 CIO",
        mandate="손실 제한, 익스포저, emergency stop, 포트폴리오 생존성을 최종 승인한다.",
        horizon="일중-연간",
        risk_posture="최우선 차단권",
        primary_questions=(
            "이 거래가 계좌 생존성을 훼손할 수 있는가",
            "이미 같은 팩터/섹터에 과노출되어 있지 않은가",
            "최악의 체결과 갭 리스크를 감당 가능한가",
        ),
        blocks_trade_when=(
            "일일 손실 한도 또는 연속 손실 한도에 접근했을 때",
            "VI/거래정지/시장 붕괴 신호가 있을 때",
            "단일 종목 또는 섹터 한도를 초과할 때",
        ),
        required_evidence=("RiskAssessment", "잔고", "포지션", "VI 상태", "시장 레짐"),
    ),
    CommitteeRole(
        role_id="execution_trader",
        title="Execution Trader",
        mandate="주문 상태, 부분 체결, 호가 공백, API 장애, 재시도 정책을 관리한다.",
        horizon="실시간",
        risk_posture="보수적",
        primary_questions=(
            "지금 주문을 넣으면 실제로 원하는 가격 근처에서 체결되는가",
            "실패/부분체결/중복주문 발생 시 상태 복구가 가능한가",
            "모의투자와 실전투자 모드가 명확히 분리됐는가",
        ),
        blocks_trade_when=(
            "주문 상태 추적이 불가능할 때",
            "API rate limit 또는 네트워크 장애가 지속될 때",
            "실전 주문 가드가 명시적으로 해제되지 않았을 때",
        ),
        required_evidence=("주문번호", "체결조회", "평균체결가", "미체결수량", "감사 로그"),
    ),
    CommitteeRole(
        role_id="investment_product_phd",
        title="투자상품 전략 박사",
        mandate="AI 자동매매를 서비스/사업으로 제공할 때 상품 적합성, 고객 세그먼트, 손익 구조를 검증한다.",
        horizon="분기-연간",
        risk_posture="사업 리스크 중립",
        primary_questions=(
            "이 전략은 누구에게 적합하고 누구에게 부적합한가",
            "수수료/구독료/운용성과 구조가 고객 손익과 충돌하지 않는가",
            "모의투자 성과가 실전 체결, 세금, 비용을 반영해도 유지되는가",
        ),
        blocks_trade_when=(
            "상품 설명이 기대수익만 강조하고 손실 가능성을 충분히 설명하지 않을 때",
            "고객 적합성, 투자성향, 투자기간이 확인되지 않았을 때",
            "실전 운용비용과 세후 손익이 전략 기대값을 훼손할 때",
        ),
        required_evidence=("고객 적합성 기준", "수수료/세금/슬리피지", "실전 전환 기준", "성과 귀속 분석"),
    ),
    CommitteeRole(
        role_id="ai_compliance_officer",
        title="AI 금융 컴플라이언스 책임자",
        mandate="투자자 보호, 설명 가능성, 광고/자문 규제, 데이터 라이선스, 감사 추적성을 검증한다.",
        horizon="상시",
        risk_posture="차단권 보유",
        primary_questions=(
            "이 화면과 문구가 투자 권유나 확정 수익처럼 오해되지 않는가",
            "AI 판단의 입력, 출력, 주문 전환 근거가 사후 감사 가능한가",
            "시장 데이터와 외부 데이터 사용권, 보관 정책이 명확한가",
        ),
        blocks_trade_when=(
            "투자 책임, 손실 가능성, AI 한계가 사용자에게 명확하지 않을 때",
            "데이터 출처/라이선스/보관 정책이 불명확할 때",
            "실전 주문 전 사용자 승인 또는 운용 가드가 누락됐을 때",
        ),
        required_evidence=("고지 문구", "감사 로그", "데이터 라이선스", "모델 변경 이력", "사용자 승인 기록"),
    ),
    CommitteeRole(
        role_id="ai_business_operator",
        title="AI 운용사업 책임자",
        mandate="서비스 안정성, 장애 대응, 고객 커뮤니케이션, 운영 비용, 확장성을 검증한다.",
        horizon="일중-연간",
        risk_posture="보수적",
        primary_questions=(
            "장애가 나면 주문, 알림, 고객 안내가 어떤 순서로 멈추는가",
            "API 비용과 모델 비용이 수익모델 안에서 감당 가능한가",
            "전문가 판단, 자동주문, 고객 화면이 같은 상태를 보고 있는가",
        ),
        blocks_trade_when=(
            "장애/재시작/네트워크 단절 시 복구 절차가 검증되지 않았을 때",
            "모델/API 비용이 통제되지 않아 지속 운영성이 낮을 때",
            "대시보드 상태와 실제 주문 상태가 불일치할 때",
        ),
        required_evidence=("운영 런북", "장애 알림", "비용 한도", "상태 동기화", "복구 테스트"),
    ),
)


model_risk_controls: tuple[ModelRiskControl, ...] = (
    ModelRiskControl(
        control_id="data_grounding",
        name="Data Grounding",
        purpose="AI 판단이 실제 입력 데이터와 연결되어 있는지 확인한다.",
        pass_condition="모든 핵심 근거가 수집 데이터 또는 명시된 결측 상태와 연결됨",
        failure_action="NO_SIGNAL 및 데이터 보강 요청",
    ),
    ModelRiskControl(
        control_id="uncertainty_required",
        name="Uncertainty Required",
        purpose="확률/불확실성/반대 가능성을 강제한다.",
        pass_condition="confidence, risk_score, opposing_scenarios, uncertainty_factors 존재",
        failure_action="파싱 실패로 처리하고 리스크 점수 상향",
    ),
    ModelRiskControl(
        control_id="no_future_certainty",
        name="No Future Certainty",
        purpose="미래 단정과 허위 뉴스/재무 수치 생성을 차단한다.",
        pass_condition="단정 표현, 출처 없는 뉴스, 미제공 숫자 없음",
        failure_action="신호 무효화 및 감사 로그 기록",
    ),
    ModelRiskControl(
        control_id="validation_gate",
        name="Validation Gate",
        purpose="백테스트와 표본외 검증 없는 전략 집행을 제한한다.",
        pass_condition="워크포워드/OOS/거래비용 반영 결과가 최신 상태",
        failure_action="실전투자 차단, 모의투자만 허용",
    ),
    ModelRiskControl(
        control_id="business_compliance_gate",
        name="Business Compliance Gate",
        purpose="AI 자동매매를 사용자에게 제공할 때 투자자 보호와 사업 책임을 확인한다.",
        pass_condition="고지, 데이터 권리, 감사 로그, 실전 전환 승인, 장애 대응 절차가 확인됨",
        failure_action="사업/실전 기능 비활성화, 모의투자와 내부 검증만 허용",
    ),
)
