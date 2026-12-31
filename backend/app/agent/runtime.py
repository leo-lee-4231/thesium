import json
import logging
import time
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.context import ContextError, build_monitor_context, source_list
from app.agent.prompts import (
    DAILY_PLAN_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    daily_plan_user_prompt,
    monitor_user_prompt,
)
from app.application.llm_provider_service import LLMProviderService
from app.application.market_service import MarketService
from app.db.models import AgentRun, InvestmentDecision
from app.domain.daily_plan import DailyPlanOutput, normalize_daily_plan
from app.domain.decision import (
    DecisionOutput,
    TradeOrder,
    repair_missing_stop,
    validate_decision,
)
from app.domain.order_policy import filter_orders_by_thesis
from app.domain.trade_plan import apply_order_plan, apply_trade_plan
from app.infrastructure.llm.client import LLMClient, LLMError, LLMNotConfigured

logger = logging.getLogger(__name__)


def _legacy_to_orders(output: DecisionOutput) -> None:
    if output.orders:
        return

    spot = output.spot_recommendation
    if spot is not None and spot.action not in {"NONE", "HOLD"}:
        output.orders.append(
            TradeOrder(
                market_type="SPOT",
                action=spot.action,
                order_type="LIMIT" if spot.entry_price else "MARKET",
                price=spot.entry_price,
                quantity_base=spot.quantity_base,
                notional_usd=spot.notional_usd,
                take_profit_price=spot.take_profit_price,
                stop_loss=spot.stop_loss,
                rationale=spot.rationale,
            )
        )

    derivative = output.derivative_recommendation
    if derivative is not None and derivative.action not in {"NONE", "HOLD"}:
        output.orders.append(
            TradeOrder(
                market_type="PERP",
                action=derivative.action,
                order_type="LIMIT" if derivative.entry_price else "MARKET",
                price=derivative.entry_price,
                quantity_base=derivative.quantity_base,
                notional_usd=derivative.notional_usd,
                margin_usd=derivative.margin_usd,
                leverage=derivative.leverage,
                take_profit_price=derivative.take_profit_price,
                stop_loss=derivative.stop_loss,
                rationale=derivative.rationale,
                size_change_pct=derivative.size_change_pct,
            )
        )


def _spot_quantity(ctx: object) -> Decimal:
    value = (
        (getattr(ctx, "spot_position", {}) or {}).get("state") or {}
    ).get("quantity")
    try:
        return Decimal(str(value or "0"))
    except Exception:  # noqa: BLE001
        return Decimal("0")


def _derivative_quantity(ctx: object) -> Decimal:
    value = (
        (getattr(ctx, "derivative_position", None) or {}).get("state") or {}
    ).get("quantity_base")
    try:
        return Decimal(str(value or "0"))
    except Exception:  # noqa: BLE001
        return Decimal("0")


def _derivative_side(ctx: object) -> str | None:
    state = (
        (getattr(ctx, "derivative_position", None) or {}).get("state") or {}
    )
    side = state.get("side")
    return str(side) if side in {"LONG", "SHORT"} else None


class AgentError(Exception):
    def __init__(self, code: str, message: str, run_id: UUID | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.run_id = run_id


class AgentRuntime:
    def __init__(self, session: AsyncSession, market: MarketService) -> None:
        self._session = session
        self._market = market
        self._llm_config = LLMProviderService(session)

    async def run_monitor(self, stream_id: UUID) -> dict[str, object]:
        config = await self._llm_config.config()
        if config is None:
            raise AgentError(
                "LLM_NOT_CONFIGURED", "configure an LLM provider in Settings first"
            )
        provider_row = await self._llm_config.current()
        try:
            ctx = await build_monitor_context(self._session, self._market, stream_id)
        except ContextError as exc:
            raise AgentError(exc.code, exc.message) from exc

        thesis = ctx.thesis
        context = ctx.context
        digest = ctx.digest
        ctx.stream.last_monitored_at = datetime.now(UTC)
        await self._session.commit()

        run = AgentRun(
            stream_id=stream_id,
            task_type="MONITOR_ANALYSIS",
            status="RUNNING",
            llm_provider_id=provider_row.id if provider_row else None,
            model=config.model,
            prompt_version="system.v1+monitor.v1",
            thesis_version_id=thesis.id if thesis is not None else None,
            position_snapshot_id=ctx.position_snapshot.id if ctx.position_snapshot else None,
            derivative_snapshot_id=ctx.derivative_snapshot.id if ctx.derivative_snapshot else None,
            market_snapshot_id=ctx.market_snapshot.id if ctx.market_snapshot else None,
            input_digest=digest,
            input_context=context,
            tool_calls=source_list(ctx),
        )
        self._session.add(run)
        await self._session.commit()
        await self._session.refresh(run)

        started = time.monotonic()
        client = LLMClient(config)
        try:
            parsed = await client.chat_json(SYSTEM_PROMPT, monitor_user_prompt(context))
            output = DecisionOutput.model_validate(parsed)
            derivative_state = (ctx.derivative_position or {}).get("state") or {}
            thesis_content = (thesis.structured_content or {}) if thesis else {}
            derivative_intent = thesis_content.get("derivative_intent") or {}
            repair = repair_missing_stop(output, thesis_content)
            if repair:
                logger.warning("decision stop repaired: %s", repair, extra={"run_id": str(run.id)})
            errors = validate_decision(
                output,
                has_thesis=thesis is not None,
                has_derivative=ctx.derivative_position is not None,
                derivative_side=derivative_state.get("side"),
                allow_short=derivative_intent.get("allow_short"),
            )
            if errors:
                raise AgentError("SCHEMA_INVALID", "; ".join(errors), run.id)
            movement = (context.get("market") or {}).get("movement") or {}
            if movement:
                output.data_quality.market_movement = movement
                if movement.get("alert"):
                    severity = movement.get("severity")
                    if severity == "URGENT":
                        output.priority = "URGENT"
                    elif output.priority not in {"HIGH", "URGENT"}:
                        output.priority = "HIGH"
                    warning = f"市场异动：{movement.get('summary')}"
                    if warning not in output.data_quality.warnings:
                        output.data_quality.warnings.append(warning)
                    actionable = any(
                        order.action not in {"HOLD", "NONE"} for order in output.orders
                    )
                    if not actionable:
                        missing = "市场异动但模型未给出具体操作订单；请人工评估止损/减仓/加仓"
                        if missing not in output.data_quality.warnings:
                            output.data_quality.warnings.append(missing)
            progress = (context.get("thesis_progress") or {}) if context else {}
            has_position = bool(
                ctx.allocation.get("has_spot_position")
                or ctx.allocation.get("has_perp_position")
            )
            if progress.get("target_reached") and has_position:
                nearest = progress.get("nearest_target") or {}
                target_label = (
                    nearest.get("target_price")
                    or progress.get("take_profit_price")
                    or "Thesis 目标价"
                )
                target_summary = f"Thesis 目标价已触及（{target_label}）"
                output.data_quality.thesis_target_reached = True
                output.data_quality.thesis_target_summary = target_summary
                if output.priority not in {"HIGH", "URGENT"}:
                    output.priority = "HIGH"
                if target_summary not in output.data_quality.warnings:
                    output.data_quality.warnings.append(target_summary)
                exit_actions = {
                    "SELL",
                    "REDUCE",
                    "CLOSE_LONG",
                    "CLOSE_SHORT",
                    "REDUCE_LONG",
                    "REDUCE_SHORT",
                }
                if not any(order.action in exit_actions for order in output.orders):
                    missing_exit = (
                        "Thesis 目标已触及但模型未给出卖出/减仓订单；请人工评估止盈"
                    )
                    if missing_exit not in output.data_quality.warnings:
                        output.data_quality.warnings.append(missing_exit)
            warnings = apply_trade_plan(
                output,
                thesis_content,
                derivative_position=ctx.derivative_position,
                risk_plan=ctx.risk_plan,
            )
            _legacy_to_orders(output)
            constraint_warnings = filter_orders_by_thesis(
                output.orders,
                thesis_content,
                spot_quantity=_spot_quantity(ctx),
                derivative_side=_derivative_side(ctx),
                derivative_quantity=_derivative_quantity(ctx),
            )
            if constraint_warnings:
                output.data_quality.status = "DEGRADED"
                output.data_quality.warnings.extend(constraint_warnings)
            # New decisions use orders only; legacy fields remain for old rows.
            output.spot_recommendation = None
            output.derivative_recommendation = None
            warnings.extend(
                apply_order_plan(
                    output.orders,
                    thesis_content,
                    allocation=ctx.allocation,
                    derivative_position=ctx.derivative_position,
                    instrument_specs=ctx.instrument_specs,
                    funding_rate=(
                        ctx.derivatives.funding_rate if ctx.derivatives is not None else None
                    ),
                )
            )
            if warnings:
                logger.info(
                    "trade plan sized deterministically",
                    extra={"run_id": str(run.id), "warnings": warnings},
                )
        except AgentError as exc:
            await self._fail_run(run, exc.code, exc.message)
            raise
        except ValidationError as exc:
            await self._fail_run(run, "SCHEMA_INVALID", str(exc))
            raise AgentError("SCHEMA_INVALID", f"invalid decision JSON: {exc}", run.id) from exc
        except LLMNotConfigured as exc:
            await self._fail_run(run, "LLM_NOT_CONFIGURED", str(exc))
            raise AgentError("LLM_NOT_CONFIGURED", str(exc), run.id) from exc
        except LLMError as exc:
            await self._fail_run(run, exc.code, exc.message)
            raise AgentError(exc.code, exc.message, run.id) from exc
        except Exception as exc:
            await self._fail_run(run, "AGENT_ERROR", str(exc))
            raise AgentError("AGENT_ERROR", str(exc), run.id) from exc

        latency_ms = int((time.monotonic() - started) * 1000)
        parsed_json = output.model_dump(mode="json")
        decision = InvestmentDecision(
            stream_id=stream_id,
            agent_run_id=run.id,
            schema_version=output.schema_version,
            decision=output.decision,
            confidence=Decimal(str(output.confidence)),
            priority=output.priority,
            summary=output.summary,
            evidence_for=parsed_json["evidence_for"],
            evidence_against=parsed_json["evidence_against"],
            thesis_alignment=parsed_json["thesis_alignment"],
            position_impact=parsed_json["position_impact"],
            spot_recommendation=parsed_json.get("spot_recommendation"),
            derivative_recommendation=parsed_json.get("derivative_recommendation"),
            orders=parsed_json.get("orders"),
            changes_since_previous=parsed_json["changes_since_previous"],
            invalidation_conditions=parsed_json["invalidation_conditions"],
            data_quality=parsed_json["data_quality"],
            notification_recommendation=parsed_json["notification_recommendation"],
        )
        run.status = "SUCCEEDED"
        run.finished_at = datetime.now(UTC)
        run.latency_ms = latency_ms
        run.output_raw = json.dumps(parsed_json, ensure_ascii=False)
        run.output_parsed = parsed_json
        self._session.add(decision)
        await self._session.commit()
        await self._session.refresh(run)
        await self._session.refresh(decision)
        return {"run": run, "decision": decision, "context": context}

    async def run_daily_plan(self, stream_id: UUID) -> dict[str, object]:
        config = await self._llm_config.config()
        if config is None:
            raise AgentError(
                "LLM_NOT_CONFIGURED", "configure an LLM provider in Settings first"
            )
        provider_row = await self._llm_config.current()
        try:
            ctx = await build_monitor_context(self._session, self._market, stream_id)
        except ContextError as exc:
            raise AgentError(exc.code, exc.message) from exc

        thesis = ctx.thesis
        context = ctx.context
        thesis_content = (thesis.structured_content or {}) if thesis else {}
        allowed_market_types = list(
            ctx.allocation.get("allowed_market_types") or ["SPOT", "PERP"]
        )
        run = AgentRun(
            stream_id=stream_id,
            task_type="DAILY_PLAN",
            status="RUNNING",
            llm_provider_id=provider_row.id if provider_row else None,
            model=config.model,
            prompt_version="system.v1+daily_plan.v1",
            thesis_version_id=thesis.id if thesis is not None else None,
            position_snapshot_id=ctx.position_snapshot.id if ctx.position_snapshot else None,
            derivative_snapshot_id=ctx.derivative_snapshot.id if ctx.derivative_snapshot else None,
            market_snapshot_id=ctx.market_snapshot.id if ctx.market_snapshot else None,
            input_digest=ctx.digest,
            input_context=context,
            tool_calls=source_list(ctx),
        )
        self._session.add(run)
        await self._session.commit()
        await self._session.refresh(run)

        started = time.monotonic()
        client = LLMClient(config)
        try:
            parsed = await client.chat_json(
                DAILY_PLAN_SYSTEM_PROMPT, daily_plan_user_prompt(context)
            )
            plan = DailyPlanOutput.model_validate(parsed)
            normalize_daily_plan(
                plan,
                allowed_market_types=allowed_market_types,
                thesis_content=thesis_content,
            )
            movement = (context.get("market") or {}).get("movement") or {}
            if movement:
                plan.data_quality.market_movement = movement
                if movement.get("alert"):
                    warning = f"市场异动：{movement.get('summary')}"
                    if warning not in plan.warnings:
                        plan.warnings.append(warning)
            progress = (context.get("thesis_progress") or {}) if context else {}
            has_position = bool(
                ctx.allocation.get("has_spot_position")
                or ctx.allocation.get("has_perp_position")
            )
            if progress.get("target_reached") and has_position:
                plan.data_quality.thesis_target_reached = True
                target_warning = (
                    "Thesis 目标价已触及：今日应优先评估卖出/减仓/平仓，而不是继续加仓"
                )
                if target_warning not in plan.warnings:
                    plan.warnings.append(target_warning)
            constraint_warnings = filter_orders_by_thesis(
                plan.orders,
                thesis_content,
                spot_quantity=_spot_quantity(ctx),
                derivative_side=_derivative_side(ctx),
                derivative_quantity=_derivative_quantity(ctx),
            )
            if constraint_warnings:
                plan.data_quality.status = "DEGRADED"
                plan.data_quality.warnings.extend(constraint_warnings)
                for warning in constraint_warnings:
                    if warning not in plan.warnings:
                        plan.warnings.append(warning)
            warnings = apply_order_plan(
                plan.orders,
                thesis_content,
                allocation=ctx.allocation,
                derivative_position=ctx.derivative_position,
                instrument_specs=ctx.instrument_specs,
                funding_rate=(
                    ctx.derivatives.funding_rate if ctx.derivatives is not None else None
                ),
            )
            for warning in warnings:
                if warning not in plan.warnings:
                    plan.warnings.append(warning)
            if not ctx.allocation.get("has_spot_position") and not ctx.allocation.get(
                "has_perp_position"
            ):
                markets = {order.market_type for order in plan.orders}
                missing = {"SPOT", "PERP"} - markets
                for market in sorted(missing):
                    plan.warnings.append(
                        f"no {market} plan suggested while holding no position"
                    )
        except ValidationError as exc:
            await self._fail_run(run, "SCHEMA_INVALID", str(exc))
            raise AgentError("SCHEMA_INVALID", f"invalid daily plan JSON: {exc}", run.id) from exc
        except LLMNotConfigured as exc:
            await self._fail_run(run, "LLM_NOT_CONFIGURED", str(exc))
            raise AgentError("LLM_NOT_CONFIGURED", str(exc), run.id) from exc
        except LLMError as exc:
            await self._fail_run(run, exc.code, exc.message)
            raise AgentError(exc.code, exc.message, run.id) from exc
        except Exception as exc:
            await self._fail_run(run, "AGENT_ERROR", str(exc))
            raise AgentError("AGENT_ERROR", str(exc), run.id) from exc

        latency_ms = int((time.monotonic() - started) * 1000)
        parsed_json = plan.model_dump(mode="json")
        parsed_json["allocation"] = ctx.allocation
        run.status = "SUCCEEDED"
        run.finished_at = datetime.now(UTC)
        run.latency_ms = latency_ms
        run.output_raw = json.dumps(parsed_json, ensure_ascii=False)
        run.output_parsed = parsed_json
        await self._session.commit()
        await self._session.refresh(run)
        return {"run": run, "plan": parsed_json, "context": context}

    async def _fail_run(self, run: AgentRun, code: str, message: str) -> None:
        run.status = "FAILED"
        run.error_code = code
        run.error_message = message[:2000]
        run.finished_at = datetime.now(UTC)
        await self._session.commit()