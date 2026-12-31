# ruff: noqa: E501
import re
from typing import Any

from app.domain.thesis import (
    ThesisContent,
    ThesisValidationError,
    content_from_dict,
    normalize_draft,
    normalized_content,
)
from app.infrastructure.llm.client import LLMClient, LLMError

POLISH_SYSTEM = """你是投资论点的文字编辑，不是投资顾问。
只改善表达、结构、清晰度；不得新增或删除数字、目标价、方向、周期、约束或事实。
不得把用户观点改写成投资建议；不得加入原文没有的确定性；保持第一人称与原文语言。
输出 JSON：{"polished_text": string, "change_notes": [{"kind": string, "before": string, "after": string, "reason": string}], "warnings": [string], "meaning_preserved": boolean}。
如果原文已经足够清晰，polished_text 返回原文，change_notes 为空。"""

PARSE_SYSTEM = """你是投资论点结构化助手，不是投资顾问。
把用户原话整理为草案，不新增用户没说的目标价、方向、风险数字或策略；不确定的字段留空。
输出 JSON：{"draft": {...}, "unparsed": [{"text": string, "reason": string}], "clarifying_questions": [string], "warnings": [string]}。
draft 字段：schema_version, thesis_statement, purpose, investment_goal, cycle_phase, cycle_plan, cycle_exit_conditions,
time_horizon{short_term,medium_term,long_term},
market_outlook{short_term,medium_term,long_term}, scenarios[], key_levels{support,resistance,watch},
risk{account_equity_usd,max_position_pct,max_concurrent_positions,stop_loss_price(可选覆盖),take_profit_price(可选参考)},
position_intent{preferred_position_pct,spot_target_pct,perp_target_margin_pct,allow_add,allow_reduce,avoid_full_exit},
derivative_intent{allow_perpetual,allow_short,max_leverage,max_margin_usd,min_liquidation_buffer_pct,long_stop_loss_price,short_stop_loss_price},
constraints[], open_questions[], notes。
枚举：time_horizon 用 DAYS/WEEKS/MONTHS/YEARS；outlook 用 BULLISH/NEUTRAL/BEARISH/UNCERTAIN；
scenario.direction 用 UP/DOWN/RANGE；scenario.time_horizon 用 SHORT_TERM/MEDIUM_TERM/LONG_TERM。
cycle_phase 用 ACCUMULATION/EARLY_BULL/BULL/LATE_BULL/DISTRIBUTION/BEAR/SIDEWAYS/UNCERTAIN。
金额/价格用字符串。

普通人自然语言映射（只提取原话明确或同义的内容，不新增数字）：
- “看多/看涨/做多” → market_outlook 的 BULLISH； “看空/看跌/做空” → BEARISH；“震荡/不确定” → RANGE/UNCERTAIN。
- “目标价/看到/涨到/跌到” → scenarios[].target_price； “短期/几天/几周/几个月” → scenario.time_horizon。
- “长期配置/长期持有” → investment_goal=“长期配置”；“波段交易” → investment_goal=“波段交易”；
  “回踩/分批建仓/分批买入” → investment_goal=“回踩分批建仓”；
  “周期操作/牛熊周期/牛市持有/熊市空仓/峰点卖出/低点买入” → investment_goal=“周期操作”，cycle_plan 写客户的操作思路；
  “现在像牛市/熊市/震荡/周期底部” → cycle_phase； “周期结束条件/什么情况退出周期” → cycle_exit_conditions。
- “持有几个月/几年/等到牛市高点”属于对周期的预期，写入 notes 或 cycle_plan，不要创建固定持有期限或剩余月数字段。
- “支撑/压力/阻力/关键位” → key_levels.support / resistance / watch。
- “最多亏/能承受/回撤不超过”等风险承受描述只写入 notes/open_questions，不要写入 max_drawdown_pct 或 max_risk_per_trade_pct；这些字段不再参与下单限制。
- “可用本金/我拿/我准备用” → risk.account_equity_usd；“最多用多少保证金” → derivative_intent.max_margin_usd。
- “全量/几成仓位/先买多少”要区分市场：明确说“买现货/现货几成”才写 position_intent.spot_target_pct；
  明确说“永续保证金几成/用多少保证金做合约”才写 position_intent.perp_target_margin_pct；
  含糊的“全仓/全量”不要猜成具体市场或数字，写进 notes/open_questions。
  “轻仓”等模糊词不要量化成具体数字，写进 open_questions 或 notes。
- “杠杆最多几倍” → derivative_intent.max_leverage；“允许做空/不做空” → derivative_intent.allow_short；“不碰合约/只做现货” → derivative_intent.allow_perpetual=false。
- “跌破 XX 就不买/失效” → scenarios[].invalidation 或 constraints，不要直接当成成交后止损价；只有用户明确说“止损/挂止损单”才写入 risk.stop_loss_price。

澄清规则（只清理原文歧义，不做需求审查）：
- 只列用户原话中真正影响理解的歧义：指代不明、同一术语多种含义、明显自相矛盾。最多 3 条；没有就返回 []。
- 不要要求用户预测未来、补全未提供的参数，或把模糊表达变成精确数字。禁止问「短期具体到哪一天/多少周」「未来价格是多少」「仓位比例/杠杆/止损是多少」。
- 时间/价格/情景保持用户原样；能用枚举近似就用枚举，不能判断就留空或写进 unparsed/notes，不要追问。
- 本产品 v1 只支持 USDT 本位永续；不要问现货借币、交割、期权或具体下单工具。
- 未提及的风险参数、仓位细节、执行工具不要问；这些在实际分析/策略阶段再确认。
- 不要重复问用户已经写清楚的信息；能通过 unparsed/warnings 表达的，不要硬塞成问题。"""

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_DIRECTION_WORDS = {"看涨", "看跌", "中性", "做多", "做空", "加仓", "减仓", "清仓", "持有"}
_NOISE_QUESTION = re.compile(r"哪一天|哪日|具体日期|多少周|几周|未来|预测|会涨|会跌|价格会")


def _numbers(text: str) -> set[str]:
    return {match.replace(",", "") for match in _NUMBER.findall(text)}


def _directions(text: str) -> set[str]:
    return {word for word in _DIRECTION_WORDS if word in text}


class ThesisAI:
    def __init__(self, client: LLMClient | None = None) -> None:
        self._client = client or LLMClient()

    async def polish(self, text: str) -> dict[str, Any]:
        result = await self._client.chat_json(
            POLISH_SYSTEM,
            f"原文：\n{text}\n\n请只润色表达，返回 JSON。",
        )
        polished = result.get("polished_text")
        if not isinstance(polished, str) or not polished.strip():
            raise LLMError("LLM_BAD_RESPONSE", "missing polished_text")
        warnings = result.get("warnings") if isinstance(result.get("warnings"), list) else []
        if _numbers(text) != _numbers(polished):
            warnings.append("润色前后数字集合不一致，请人工核对")
        if _directions(text) != _directions(polished):
            warnings.append("润色前后方向/动作词不一致，请人工核对")
        return {
            "polished_text": polished,
            "change_notes": result.get("change_notes") or [],
            "warnings": warnings,
            "meaning_preserved": bool(result.get("meaning_preserved", False)),
        }

    async def parse(self, text: str) -> dict[str, Any]:
        result = await self._client.chat_json(
            PARSE_SYSTEM,
            f"用户原话：\n{text}\n\n只整理，不新增；返回 JSON。",
        )
        draft = result.get("draft")
        if not isinstance(draft, dict):
            raise LLMError("LLM_BAD_RESPONSE", "missing draft")
        try:
            content: ThesisContent = content_from_dict(normalize_draft(draft))
        except ThesisValidationError as exc:
            raise LLMError("LLM_BAD_RESPONSE", str(exc)) from exc
        questions = result.get("clarifying_questions") or []
        if not isinstance(questions, list):
            questions = []
        cleaned_questions = [
            str(question).strip()
            for question in questions
            if str(question).strip() and not _NOISE_QUESTION.search(str(question))
        ]
        return {
            "draft": normalized_content(content),
            "unparsed": result.get("unparsed") or [],
            "clarifying_questions": cleaned_questions[:3],
            "warnings": result.get("warnings") or [],
        }
