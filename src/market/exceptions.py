"""데이터 레이어 전용 예외 계층."""


class DataError(Exception):
    """데이터 레이어 기반 예외."""


class DataFetchError(DataError):
    """프로바이더에서 데이터 수집 실패."""

    def __init__(self, provider: str, ticker: str, reason: str) -> None:
        self.provider = provider
        self.ticker = ticker
        self.reason = reason
        super().__init__(f"[{provider}] {ticker} 수집 실패: {reason}")


class DataNotAvailable(DataError):
    """API 키 미설정, 장 외 시간 등 이용 불가 상태."""

    def __init__(self, provider: str, reason: str) -> None:
        super().__init__(f"[{provider}] 데이터 이용 불가: {reason}")


class DataValidationError(DataError):
    """수집된 데이터가 유효성 검증 실패."""

    def __init__(self, field: str, value, reason: str) -> None:
        super().__init__(f"검증 실패 {field}={value!r}: {reason}")


class ProviderUnavailable(DataError):
    """서킷 브레이커에 의해 프로바이더가 일시 차단된 상태."""

    def __init__(self, provider: str, retry_after: str) -> None:
        super().__init__(f"프로바이더 [{provider}] 차단 중 — 재시도: {retry_after}")


class AllProvidersFailedError(DataError):
    """해당 데이터 타입의 모든 프로바이더 실패."""

    def __init__(self, ticker: str, data_type: str, errors: list) -> None:
        self.errors = errors
        msgs = "; ".join(str(e) for e in errors)
        super().__init__(f"모든 프로바이더 실패 [{ticker}/{data_type}]: {msgs}")
