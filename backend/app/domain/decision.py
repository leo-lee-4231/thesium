from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _numeric_string(value: object) -> object:
    """LLMs often emit numeric JSON for decimal fields; normalize to strings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    return value


DecisionEnum = Literal["BUY", "SELL", "HOLD", "REDUCE", "WAIT", "REVIEW"]
PriorityEnum = Literal["LOW", "NORMAL", "HIGH", "URGENT"]
AlignmentEnum = Literal["ALIGNED", "PARTIALLY_ALIGNED", "CONFLICTING", "UNKNOWN"]
DataQualityEnum = Literal["GOOD", "DEGRADED", "INSUFFICIENT"]
DerivativeAction = Literal[
    "OPEN_LONG",
    "INCREASE_LONG",
    "REDUCE_LONG",
    "CLOSE_LONG",
    "OPEN_SHORT",
    "INCREASE_SHORT",
    "REDUCE_SHORT",
    "CLOSE_SHORT",
    "ADJUST_MARGIN",
    "HOLD",
    "NONE",
]


class Evidence(BaseModel):
    model_config = ConfigDict(extra="ignore")
    claim: str
    kind: Literal["FACT", "INFERENCE"] = "FACT"
    source_tool: str = ""
    as_of: str | None = None
    strength: Literal["STRONG", "MODERATE", "WEAK"] = "MODERATE"

    @field_validator("strength", mode="before")
    @classmethod
    def normalize_strength(cls, value: object) -> object:
        """Accept common LLM synonyms without weakening the stored schema."""
        if not isinstance(value, str):
            return value
        normalized = value.strip().upper().replace("-", "_").replace(" ", "_")
        aliases = {
            "HIGH": "STRONG",
            "VERY_HIGH": "STRONG",
            "MEDIUM": "MODERATE",
            "NORMAL": "MODERATE",
            "LOW": "WEAK",
            "VERY_LOW": "WEAK",
        }
        return aliases.get(normalized, normalized)


class ThesisAlignment(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: AlignmentEnum = "UNKNOWN"
    explanation: str = ""
    conflicting_fields: list[str] = Field(default_factory=list)


class PositionImpact(BaseModel):
    model_config = ConfigDict(extra="ignore")
    assessment: Literal[
        "NO_POSITION",
        "EXISTING_POSITION_ALIGNED",
        "EXISTING_POSITION_EXPOSED_TO_DOWNSIDE",
        "EXISTING_POSITION_UNDERUTILIZED",
        "RISK_BUDGET_EXCEEDED",
    ] = "NO_POSITION"
    exposure_usd: str | None = None
    unrealized_pnl_usd: str | None = None
    risk_budget_usage_pct: str | None = None
    notes: str | None = None

    @field_validator("exposure_usd", "unrealized_pnl_usd", "risk_budget_usage_pct", mode="before")
    @classmethod
    def normalize_numeric_strings(cls, value: object) -> object:
        return _numeric_string(value)

    @field_validator("assessment", mode="before")
    @classmethod
    def normalize_assessment(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        normalized = value.strip().upper().replace("-", "_").replace(" ", "_")
        aliases = {
            "NO_POSITION_NO_EXPOSURE": "NO_POSITION",
            "NO_EXPOSURE": "NO_POSITION",
            "FLAT": "NO_POSITION",
            "POSITION_ALIGNED": "EXISTING_POSITION_ALIGNED",
            "EXISTING_POSITION": "EXISTING_POSITION_ALIGNED",
            "POSITION_EXPOSED": "EXISTING_POSITION_EXPOSED_TO_DOWNSIDE",
            "POSITION_UNDERUTILIZED": "EXISTING_POSITION_UNDERUTILIZED",
        }
        return aliases.get(normalized, normalized)


class StopLossPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")
    price: str | None = None
    source: Literal["USER", "DERIVED"]
    risk_amount_usd: str | None = None
    risk_pct_equity: str | None = None
    distance_pct: str | None = None
    warnings: list[str] = Field(default_factory=list)

    @field_validator("price", "risk_amount_usd", "risk_pct_equity", "distance_pct", mode="before")
    @classmethod
    def normalize_numeric_strings(cls, value: object) -> object:
        return _numeric_string(value)

    @field_validator("warnings", mode="before")
    @classmethod
    def normalize_warnings(cls, value: object) -> object:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, tuple):
            return list(value)
        return value


class SpotRecommendation(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: Literal["BUY", "SELL", "REDUCE", "HOLD", "NONE"] = "NONE"
    entry_price: str | None = None
    take_profit_price: str | None = None
    quantity_base: str | None = None
    notional_usd: str | None = None
    stop_loss: StopLossPlan | None = None
    rationale: str = ""

    @field_validator(
        "entry_price",
        "take_profit_price",
        "quantity_base",
        "notional_usd",
        mode="before",
    )
    @classmethod
    def normalize_numeric_strings(cls, value: object) -> object:
        return _numeric_string(value)


class DerivativeRecommendation(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: DerivativeAction
    entry_price: str | None = None
    take_profit_price: str | None = None
    leverage: str | None = None
    quantity_base: str | None = None
    notional_usd: str | None = None
    margin_usd: str | None = None
    size_change_pct: str | None = None
    rationale: str = ""
    invalidation_conditions: list[Any] = Field(default_factory=list)
    stop_loss: StopLossPlan | None = None

    @field_validator(
        "entry_price",
        "take_profit_price",
        "leverage",
        "quantity_base",
        "notional_usd",
        "margin_usd",
        "size_change_pct",
        mode="before",
    )
    @classmethod
    def normalize_numeric_strings(cls, value: object) -> object:
        return _numeric_string(value)


class DataQuality(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: DataQualityEnum = "GOOD"
    missing: list[str] = Field(default_factory=list)
    staleness: str = "FRESH"
    as_of: str | None = None


class NotificationRecommendation(BaseModel):
    model_config = ConfigDict(extra="ignore")
    notify: bool = False
    reason: str | None = None
    suggested_priority: PriorityEnum | None = None


class DecisionOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schema_version: str = "v1"
    decision: DecisionEnum
    confidence: float = Field(ge=0, le=1)
    priority: PriorityEnum
    summary: str = Field(min_length=1, max_length=500)
    evidence_for: list[Evidence] = Field(default_factory=list)
    evidence_against: list[Evidence] = Field(default_factory=list)
    thesis_alignment: ThesisAlignment = Field(default_factory=ThesisAlignment)
    position_impact: PositionImpact = Field(default_factory=PositionImpact)
    spot_recommendation: SpotRecommendation | None = None
    derivative_recommendation: DerivativeRecommendation | None = None
    changes_since_previous: list[Any] = Field(default_factory=list)
    invalidation_conditions: list[Any] = Field(default_factory=list)
    data_quality: DataQuality = Field(default_factory=DataQuality)
    notification_recommendation: NotificationRecommendation = Field(
        default_factory=NotificationRecommendation
    )


def _decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def repair_missing_stop(
    output: DecisionOutput, thesis_content: dict[str, Any]
) -> str | None:
    """Fill from an explicit Thesis stop, otherwise downgrade the open to WAIT."""
    recommendation = output.derivative_recommendation
    if recommendation is None or recommendation.action not in {"OPEN_LONG", "OPEN_SHORT"}:
        return None
    if recommendation.stop_loss is not None and recommendation.stop_loss.price:
        return None

    intent = thesis_content.get("derivative_intent") or {}
    risk = thesis_content.get("risk") or {}
    explicit = (
        intent.get("long_stop_loss_price")
        if recommendation.action == "OPEN_LONG"
        else intent.get("short_stop_loss_price")
    ) or risk.get("stop_loss_price")
    if explicit is not None and str(explicit).strip():
        recommendation.stop_loss = StopLossPlan(
            price=str(explicit).strip(),
            source="USER",
        )
        return "filled missing stop from Thesis"

    output.derivative_recommendation = None
    if output.decision in {"BUY", "SELL"}:
        output.decision = "WAIT"
    note = "（模型未给出有效止损价，已降级为 WAIT）"
    output.summary = (output.summary + note)[:500]
    return "downgraded open to WAIT because stop price was missing"


def validate_decision(
    output: DecisionOutput,
    *,
    has_thesis: bool,
    has_derivative: bool,
    derivative_side: str | None,
    allow_short: bool | None,
) -> list[str]:
    errors: list[str] = []

    if not has_thesis:
        if output.decision not in {"WAIT", "REVIEW"}:
            errors.append("without an ACTIVE thesis decision must be WAIT or REVIEW")
        if output.thesis_alignment.status != "UNKNOWN":
            errors.append("without an ACTIVE thesis thesis_alignment.status must be UNKNOWN")

    if output.data_quality.status == "INSUFFICIENT":
        if output.decision not in {"WAIT", "REVIEW"}:
            errors.append("data_quality=INSUFFICIENT requires decision WAIT or REVIEW")
        if output.confidence > 0.5:
            errors.append("data_quality=INSUFFICIENT requires confidence <= 0.5")
        if output.notification_recommendation.notify:
            errors.append("data_quality=INSUFFICIENT cannot notify")

    if has_derivative and output.derivative_recommendation is None:
        errors.append("derivative_recommendation is required when a perpetual position exists")

    recommendation = output.derivative_recommendation
    if recommendation is not None:
        action = recommendation.action
        long_actions = {"INCREASE_LONG", "REDUCE_LONG", "CLOSE_LONG", "ADJUST_MARGIN"}
        short_actions = {"INCREASE_SHORT", "REDUCE_SHORT", "CLOSE_SHORT", "ADJUST_MARGIN"}
        if has_derivative:
            if derivative_side == "LONG" and action not in long_actions | {"HOLD"}:
                errors.append(f"action {action} does not match LONG position")
            if derivative_side == "SHORT" and action not in short_actions | {"HOLD"}:
                errors.append(f"action {action} does not match SHORT position")
        else:
            if action not in {"NONE", "OPEN_LONG", "OPEN_SHORT"}:
                errors.append(f"action {action} requires an existing position")
            if action == "OPEN_SHORT" and allow_short is False:
                errors.append("thesis derivative_intent.allow_short=false forbids OPEN_SHORT")

        if action in {"OPEN_LONG", "OPEN_SHORT", "INCREASE_LONG", "INCREASE_SHORT"} and (
            recommendation.stop_loss is None or not recommendation.stop_loss.price
        ):
            errors.append(
                "stop_loss.price is required for OPEN_LONG/OPEN_SHORT/INCREASE_LONG/INCREASE_SHORT"
            )

        entry = _decimal(recommendation.entry_price)
        stop = _decimal(recommendation.stop_loss.price) if recommendation.stop_loss else None
        if entry is not None and stop is not None:
            if action in {"OPEN_LONG", "INCREASE_LONG"} and stop >= entry:
                errors.append("OPEN_LONG/INCREASE_LONG stop_loss must be below entry_price")
            if action in {"OPEN_SHORT", "INCREASE_SHORT"} and stop <= entry:
                errors.append("OPEN_SHORT/INCREASE_SHORT stop_loss must be above entry_price")

    return errors
