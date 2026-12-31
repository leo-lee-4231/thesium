<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import BackButton from '@/components/BackButton.vue'
import {
  api,
  type Asset,
  type Stream,
  type ThesisDiffItem,
  type ThesisParseResult,
  type ThesisPolishResult,
  type ThesisVersion,
} from '@/api/client'

const route = useRoute()
const assets = ref<Asset[]>([])
const streams = ref<Stream[]>([])
const active = ref<ThesisVersion | null>(null)
const versions = ref<ThesisVersion[]>([])
const originalText = ref('')
const finalText = ref('')
const structuredText = ref('{}')
const goalForm = ref({
  investment_goal: '',
  cycle_phase: '',
  cycle_plan: '',
  cycle_exit_conditions_text: '',
})
const riskForm = ref({
  account_equity_usd: '',
  max_concurrent_positions: '',
  max_position_pct: '',
})
const positionForm = ref({
  preferred_position_pct: '',
  spot_target_pct: '',
  perp_target_margin_pct: '',
  allow_add: '',
  allow_reduce: '',
  avoid_full_exit: '',
})
const derivativeForm = ref({
  allow_perpetual: '',
  allow_short: '',
  max_leverage: '',
  max_margin_usd: '',
})
const polishResult = ref<ThesisPolishResult | null>(null)
const parseResult = ref<ThesisParseResult | null>(null)
const diff = ref<ThesisDiffItem[]>([])
const loading = ref(true)
const saving = ref(false)
const polishing = ref(false)
const parsing = ref(false)
const error = ref<string | null>(null)
const notice = ref<string | null>(null)

const symbol = computed(() => String(route.params.symbol ?? '').toUpperCase())
const asset = computed(() => assets.value.find((item) => item.symbol === symbol.value))
const stream = computed(() => streams.value.find((item) => item.asset_symbol === symbol.value))
const pending = computed(
  () => versions.value.find((version) => version.status === 'PENDING_CONFIRMATION') ?? null,
)
const currentVersion = computed(() => pending.value ?? active.value)
const llmMissing = computed(() => (error.value ?? '').includes('LLM_NOT_CONFIGURED'))

const OUTLOOK_LABELS: Record<string, string> = {
  BULLISH: '看多',
  BEARISH: '看空',
  NEUTRAL: '中性',
  UNCERTAIN: '不确定',
}

const DIRECTION_LABELS: Record<string, string> = {
  UP: '上涨',
  DOWN: '下跌',
  RANGE: '震荡',
}

const HORIZON_LABELS: Record<string, string> = {
  SHORT_TERM: '短期',
  MEDIUM_TERM: '中期',
  LONG_TERM: '长期',
  DAYS: '几天',
  WEEKS: '几周',
  MONTHS: '几个月',
  YEARS: '几年',
}

function outlookLabel(value: unknown): string {
  return OUTLOOK_LABELS[String(value ?? '')] ?? '未填写'
}

function directionLabel(value: unknown): string {
  return DIRECTION_LABELS[String(value ?? '')] ?? '未填写'
}

function horizonLabel(value: unknown): string {
  return HORIZON_LABELS[String(value ?? '')] ?? '未填写'
}

function scenarioLabel(scenario: Record<string, unknown>): string {
  const parts = [directionLabel(scenario.direction)]
  if (scenario.target_price) parts.push(`目标 ${scenario.target_price}`)
  if (scenario.time_horizon) parts.push(horizonLabel(scenario.time_horizon))
  if (Array.isArray(scenario.conditions) && scenario.conditions.length) {
    parts.push(`条件：${scenario.conditions.join('；')}`)
  }
  return parts.join(' · ')
}

const understanding = computed(() => {
  try {
    const data = structuredObject()
    const outlook = (data.market_outlook as Record<string, unknown> | undefined) ?? {}
    const scenarios = Array.isArray(data.scenarios)
      ? (data.scenarios as Record<string, unknown>[])
      : []
    const levels = (data.key_levels as Record<string, unknown> | undefined) ?? {}
    const constraints = Array.isArray(data.constraints)
      ? data.constraints.map((item) => String(item))
      : []
    const goal = {
      investment_goal: String(data.investment_goal ?? ''),
      cycle_phase: String(data.cycle_phase ?? ''),
      cycle_plan: String(data.cycle_plan ?? ''),
      cycle_exit_conditions: Array.isArray(data.cycle_exit_conditions)
        ? data.cycle_exit_conditions.map((item) => String(item))
        : [],
    }
    return { outlook, scenarios, levels, constraints, goal }
  } catch {
    return null
  }
})

function num(value: string): number | null {
  const text = value.trim().replace(/,/g, '')
  if (!text) return null
  const parsed = Number(text)
  return Number.isFinite(parsed) ? parsed : null
}

function fmtAmount(value: number | null): string {
  if (value === null) return '—'
  return value.toLocaleString('en-US', { maximumFractionDigits: 2 })
}

const riskPreview = computed(() => {
  const equity = num(riskForm.value.account_equity_usd)
  const spotPct = num(positionForm.value.spot_target_pct)
  const perpPct = num(positionForm.value.perp_target_margin_pct)
  const legacyPct = num(positionForm.value.preferred_position_pct)
  const split = spotPct !== null || perpPct !== null
  const totalPct = split ? (spotPct ?? 0) + (perpPct ?? 0) : legacyPct
  const leverage = num(derivativeForm.value.max_leverage)
  const maxMargin = num(derivativeForm.value.max_margin_usd)
  const spotCapital = equity !== null && split && spotPct !== null ? (equity * spotPct) / 100 : null
  const perpCapital = equity !== null && split && perpPct !== null ? (equity * perpPct) / 100 : null
  const perpMarginCap =
    perpCapital !== null && maxMargin !== null ? Math.min(perpCapital, maxMargin) : perpCapital
  const perpNotional =
    perpMarginCap !== null && leverage !== null && leverage > 0 ? perpMarginCap * leverage : null
  const warnings: string[] = []
  if (equity === null) warnings.push('请填写可用本金 / 账户权益。')
  if (totalPct !== null && totalPct > 100) warnings.push('计划投入超过 100% 本金，需要确认是否合理。')
  if (split && perpPct !== null && leverage !== null && perpPct > 0 && leverage >= 5) {
    warnings.push('永续杠杆较高（≥5x），价格反向波动时风险会放大。')
  }
  if (perpNotional !== null && equity !== null && perpNotional > equity * 2) {
    warnings.push('永续名义敞口超过本金 2 倍，注意强平和回撤风险。')
  }
  if (!split && legacyPct !== null) {
    warnings.push('当前使用旧版总仓位比例，未区分现货/永续；建议填写上面的现货/永续计划比例。')
  }
  return {
    equity,
    split,
    spotPct,
    perpPct,
    spotCapital,
    perpCapital,
    perpMarginCap,
    perpNotional,
    totalPct,
    warnings,
  }
})

function textValue(value: unknown): string {
  return value === null || value === undefined ? '' : String(value)
}

function triValue(value: unknown): string {
  if (value === true) return 'true'
  if (value === false) return 'false'
  return ''
}

function syncFormFromStructured(content: Record<string, unknown>): void {
  const cycleConditions = Array.isArray(content.cycle_exit_conditions)
    ? (content.cycle_exit_conditions as unknown[]).map((item) => String(item))
    : []
  goalForm.value = {
    investment_goal: textValue(content.investment_goal),
    cycle_phase: textValue(content.cycle_phase),
    cycle_plan: textValue(content.cycle_plan),
    cycle_exit_conditions_text: cycleConditions.join('\n'),
  }
  const risk = (content.risk as Record<string, unknown> | undefined) ?? {}
  riskForm.value = {
    account_equity_usd: textValue(risk.account_equity_usd),
    max_concurrent_positions: textValue(risk.max_concurrent_positions),
    max_position_pct: textValue(risk.max_position_pct),
  }
  const position = (content.position_intent as Record<string, unknown> | undefined) ?? {}
  positionForm.value = {
    preferred_position_pct: textValue(position.preferred_position_pct),
    spot_target_pct: textValue(position.spot_target_pct),
    perp_target_margin_pct: textValue(position.perp_target_margin_pct),
    allow_add: triValue(position.allow_add),
    allow_reduce: triValue(position.allow_reduce),
    avoid_full_exit: triValue(position.avoid_full_exit),
  }
  const derivative = (content.derivative_intent as Record<string, unknown> | undefined) ?? {}
  derivativeForm.value = {
    allow_perpetual: triValue(derivative.allow_perpetual),
    allow_short: triValue(derivative.allow_short),
    max_leverage: textValue(derivative.max_leverage),
    max_margin_usd: textValue(derivative.max_margin_usd),
  }
}

function structuredObject(): Record<string, unknown> {
  const raw = structuredText.value.trim()
  if (!raw) return {}
  const parsed = JSON.parse(raw) as unknown
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('结构化内容必须是 JSON 对象')
  }
  return parsed as Record<string, unknown>
}

function setNumericFields(
  section: Record<string, unknown>,
  values: Record<string, string>,
  onlyNonEmpty: boolean,
): void {
  for (const [key, raw] of Object.entries(values)) {
    const value = raw.trim()
    if (onlyNonEmpty && !value) continue
    if (!value) {
      delete section[key]
    } else {
      section[key] = value
    }
  }
}

function setBooleanFields(
  section: Record<string, unknown>,
  values: Record<string, string>,
  onlyNonEmpty: boolean,
): void {
  for (const [key, raw] of Object.entries(values)) {
    if (onlyNonEmpty && !raw) continue
    if (!raw) {
      delete section[key]
    } else {
      section[key] = raw === 'true'
    }
  }
}

function applyPositionTargets(
  position: Record<string, unknown>,
  onlyNonEmpty: boolean,
): void {
  const spot = positionForm.value.spot_target_pct.trim()
  const perp = positionForm.value.perp_target_margin_pct.trim()
  const legacy = positionForm.value.preferred_position_pct.trim()
  if (onlyNonEmpty) {
    if (spot || perp) {
      if (spot) position.spot_target_pct = spot
      else delete position.spot_target_pct
      if (perp) position.perp_target_margin_pct = perp
      else delete position.perp_target_margin_pct
      delete position.preferred_position_pct
    } else if (legacy) {
      position.preferred_position_pct = legacy
      delete position.spot_target_pct
      delete position.perp_target_margin_pct
    }
    return
  }
  if (spot || perp) {
    if (spot) position.spot_target_pct = spot
    else delete position.spot_target_pct
    if (perp) position.perp_target_margin_pct = perp
    else delete position.perp_target_margin_pct
    delete position.preferred_position_pct
  } else if (legacy) {
    position.preferred_position_pct = legacy
    delete position.spot_target_pct
    delete position.perp_target_margin_pct
  } else {
    delete position.preferred_position_pct
    delete position.spot_target_pct
    delete position.perp_target_margin_pct
  }
}

function overlayForm(
  base: Record<string, unknown>,
  onlyNonEmpty = false,
): Record<string, unknown> {
  const next = { ...base }
  const goalText = goalForm.value.investment_goal.trim()
  if (goalText || !onlyNonEmpty) {
    if (goalText) next.investment_goal = goalText
    else delete next.investment_goal
  }
  const phase = goalForm.value.cycle_phase.trim()
  if (phase || !onlyNonEmpty) {
    if (phase) next.cycle_phase = phase
    else delete next.cycle_phase
  }
  const cyclePlan = goalForm.value.cycle_plan.trim()
  if (cyclePlan || !onlyNonEmpty) {
    if (cyclePlan) next.cycle_plan = cyclePlan
    else delete next.cycle_plan
  }
  const exitConditions = goalForm.value.cycle_exit_conditions_text
    .split(/\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean)
  if (exitConditions.length || !onlyNonEmpty) {
    if (exitConditions.length) next.cycle_exit_conditions = exitConditions
    else delete next.cycle_exit_conditions
  }
  const risk = { ...((next.risk as Record<string, unknown> | undefined) ?? {}) }
  setNumericFields(risk, riskForm.value, onlyNonEmpty)
  next.risk = risk
  const position = { ...((next.position_intent as Record<string, unknown> | undefined) ?? {}) }
  applyPositionTargets(position, onlyNonEmpty)
  setBooleanFields(
    position,
    {
      allow_add: positionForm.value.allow_add,
      allow_reduce: positionForm.value.allow_reduce,
      avoid_full_exit: positionForm.value.avoid_full_exit,
    },
    onlyNonEmpty,
  )
  next.position_intent = position
  const derivative = {
    ...((next.derivative_intent as Record<string, unknown> | undefined) ?? {}),
  }
  setNumericFields(
    derivative,
    {
      max_leverage: derivativeForm.value.max_leverage,
      max_margin_usd: derivativeForm.value.max_margin_usd,
    },
    onlyNonEmpty,
  )
  setBooleanFields(
    derivative,
    {
      allow_perpetual: derivativeForm.value.allow_perpetual,
      allow_short: derivativeForm.value.allow_short,
    },
    onlyNonEmpty,
  )
  next.derivative_intent = derivative
  return next
}

function applyVersion(version: ThesisVersion | null): void {
  if (!version) return
  originalText.value = version.original_text
  finalText.value = version.final_text ?? version.original_text
  structuredText.value = JSON.stringify(version.structured_content ?? {}, null, 2)
  syncFormFromStructured(version.structured_content ?? {})
  diff.value = version.diff_from_previous ?? []
}

function fmtDate(value: string): string {
  return new Date(value).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
  })
}

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  const [assetsResult, streamsResult] = await Promise.allSettled([api.assets(), api.streams()])
  if (assetsResult.status === 'fulfilled') assets.value = assetsResult.value
  if (streamsResult.status === 'fulfilled') streams.value = streamsResult.value
  if (!stream.value) {
    loading.value = false
    return
  }
  try {
    const [activeResult, versionsResult] = await Promise.all([
      api.thesis(stream.value.id),
      api.thesisVersions(stream.value.id),
    ])
    active.value = activeResult
    versions.value = versionsResult
    applyVersion(activeResult ?? versionsResult[0] ?? null)
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : 'Thesis 加载失败'
  } finally {
    loading.value = false
  }
}

async function refresh(): Promise<void> {
  if (!stream.value) return
  const [activeResult, versionsResult] = await Promise.all([
    api.thesis(stream.value.id),
    api.thesisVersions(stream.value.id),
  ])
  active.value = activeResult
  versions.value = versionsResult
}

async function runPolish(): Promise<void> {
  if (!stream.value) return
  polishing.value = true
  error.value = null
  polishResult.value = null
  try {
    polishResult.value = await api.polishThesis(stream.value.id, finalText.value || originalText.value)
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : 'AI 润色失败'
  } finally {
    polishing.value = false
  }
}

function adoptPolish(): void {
  if (!polishResult.value) return
  finalText.value = polishResult.value.polished_text
  polishResult.value = null
  notice.value = '已采用润色文本；你可以继续编辑后保存。'
}

async function runParse(): Promise<void> {
  if (!stream.value) return
  parsing.value = true
  error.value = null
  parseResult.value = null
  try {
    const result = await api.parseThesis(stream.value.id, finalText.value || originalText.value)
    parseResult.value = result
    const draft = overlayForm((result.draft ?? {}) as Record<string, unknown>, true)
    structuredText.value = JSON.stringify(draft, null, 2)
    syncFormFromStructured(draft)
    notice.value = 'AI 已整理你的想法；关键数字以表单为准，请检查后保存。'
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : 'AI 整理失败'
  } finally {
    parsing.value = false
  }
}

async function save(): Promise<void> {
  if (!stream.value) return
  saving.value = true
  error.value = null
  notice.value = null
  let structured: Record<string, unknown>
  try {
    structured = overlayForm(structuredObject())
  } catch {
    error.value = '结构化内容不是合法 JSON'
    saving.value = false
    return
  }
  try {
    const result = await api.createThesis(stream.value.id, {
      original_text: originalText.value,
      final_text: finalText.value,
      structured_content: structured,
      source: 'USER',
      base_version_id: active.value?.id,
    })
    diff.value = result.version.diff_from_previous ?? []
    applyVersion(result.version)
    await refresh()
    notice.value = result.requires_confirmation
      ? '已保存为待确认版本；请检查 diff 后点击「确认生效」。'
      : '已保存并生效。'
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '保存失败'
  } finally {
    saving.value = false
  }
}

async function confirm(): Promise<void> {
  if (!pending.value) return
  saving.value = true
  error.value = null
  try {
    await api.confirmThesis(pending.value.id)
    await refresh()
    applyVersion(active.value)
    notice.value = '已确认生效；旧版本已归档为 SUPERSEDED。'
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '确认失败'
  } finally {
    saving.value = false
  }
}

async function reject(): Promise<void> {
  if (!pending.value) return
  saving.value = true
  error.value = null
  try {
    await api.rejectThesis(pending.value.id, '用户在编辑器拒绝')
    await refresh()
    applyVersion(active.value)
    notice.value = '已拒绝待确认版本。'
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '拒绝失败'
  } finally {
    saving.value = false
  }
}

function loadVersion(version: ThesisVersion): void {
  applyVersion(version)
  notice.value = `已载入 v${version.version}（${version.status}）`
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="product-hero">
    <BackButton :fallback="`/products/${symbol.toLowerCase()}`" />
    <div class="product-title">
      <span class="product-symbol large">{{ asset?.symbol ?? '—' }}</span>
      <div>
        <p class="eyebrow">Investment Thesis</p>
        <h1>{{ asset?.name ?? symbol }} 的投资论点</h1>
        <p class="muted">原话保留、结构化整理、分级确认；一切变更都有版本。</p>
      </div>
    </div>
    <span v-if="currentVersion" class="status-pill" :class="{ active: currentVersion.status === 'ACTIVE' }">
      v{{ currentVersion.version }} · {{ currentVersion.status }}
    </span>
  </section>

  <div v-if="!loading && !stream" class="banner">
    <strong>还没有投资产品</strong>
    <span>
      先创建产品，再写投资论点。
      <RouterLink :to="`/products/new?symbol=${symbol}`">创建投资产品</RouterLink>
    </span>
  </div>

  <p v-if="loading" class="muted">加载 Thesis…</p>
  <p v-if="error" class="error">
    {{ error }}
    <RouterLink v-if="llmMissing" class="inline-link" to="/settings">去 Settings 配置 LLM</RouterLink>
  </p>
  <p v-if="notice" class="notice">{{ notice }}</p>

  <template v-if="stream && !loading">
    <section class="thesis-workflow">
      <article class="workflow-step">
        <span class="workflow-index">01</span>
        <strong>用大白话说想法</strong>
        <p>写下你对资产的看法、投资目标和周期思路、参考目标与执行约束；不需要精确预测未来价格，也不需要懂专业术语。</p>
      </article>
      <article class="workflow-step">
        <span class="workflow-index">02</span>
        <strong>填写关键数字</strong>
        <p>本金、最大回撤、计划仓位、杠杆上限等用表单填写。这些数字优先于 AI 从文字里猜到的数字。</p>
      </article>
      <article class="workflow-step">
        <span class="workflow-index">03</span>
        <strong>检查 AI 的理解</strong>
        <p>让 AI 把普通语言整理成市场观点、情景和关键位；确认它没有曲解你的意思。</p>
      </article>
      <article class="workflow-step">
        <span class="workflow-index">04</span>
        <strong>确认生效</strong>
        <p>保存后生成版本与 diff；重要变更需要你确认，分析时以这一版为约束。</p>
      </article>
    </section>
    <p class="workflow-note">
      你只需要写“为什么买/卖”和填写“能承受多少风险”。AI 负责把自然语言变成结构化字段，
      关键数字表单负责把普通人的说法转换成风险参数；两者冲突时以表单为准。
    </p>

    <div class="thesis-grid">
      <section class="thesis-column">
        <div class="thesis-head">
          <div>
            <p class="eyebrow">Your idea</p>
            <h2>我的投资想法</h2>
          </div>
          <button class="ghost-button" type="button" :disabled="polishing" @click="runPolish">
            {{ polishing ? '润色中…' : 'AI 润色' }}
          </button>
        </div>

        <label class="form-field">
          <span>用大白话写下你的想法</span>
          <textarea
            v-model="finalText"
            rows="9"
            placeholder="例如：我认为 BTC 处于周期低位，计划在熊市/震荡阶段分批积累，牛市持有，周期高位分批卖出；最多用 3 倍杠杆，不要追涨。"
          />
          <small>
            看多/看空、投资目标、周期计划、参考目标、失效条件、仓位约束都可以写在这里。右侧表单里的数字优先级更高。
          </small>
        </label>

        <details class="advanced-details">
          <summary>原始记录（不会被 AI 自动覆盖）</summary>
          <label class="form-field">
            <span>原文</span>
            <textarea v-model="originalText" rows="6" />
          </label>
          <div class="form-actions">
            <button class="ghost-button" type="button" @click="finalText = originalText">
              用原文同步到我的想法
            </button>
            <button class="ghost-button" type="button" @click="originalText = finalText">
              用当前想法更新原文
            </button>
          </div>
        </details>

        <div v-if="polishResult" class="ai-result">
          <header>
            <strong>AI 润色建议</strong>
            <button class="primary-button small" type="button" @click="adoptPolish">采用润色</button>
          </header>
          <p class="ai-text">{{ polishResult.polished_text }}</p>
          <p v-if="!polishResult.meaning_preserved" class="error">模型认为语义可能未完全保持，请仔细核对。</p>
          <ul v-if="polishResult.warnings.length" class="warning-list">
            <li v-for="warning in polishResult.warnings" :key="warning">{{ warning }}</li>
          </ul>
        </div>
      </section>

      <section class="thesis-column">
        <div class="thesis-head">
          <div>
            <p class="eyebrow">Key numbers</p>
            <h2>关键数字</h2>
          </div>
          <button class="ghost-button" type="button" :disabled="parsing" @click="runParse">
            {{ parsing ? '整理中…' : 'AI 整理想法' }}
          </button>
        </div>

        <p class="muted source-note">
          这些数字会作为硬约束；AI 整理只负责理解自然语言，不会覆盖你在这里填写的数字。
        </p>

        <h3 class="thesis-section-title">投资目标与周期</h3>
        <div class="form-grid">
          <label class="form-field field-span">
            <span>投资目标</span>
            <input
              v-model="goalForm.investment_goal"
              type="text"
              placeholder="例如：周期操作（牛熊周期）/ 长期配置 / 波段交易 / 回踩分批建仓"
            />
          </label>
          <label class="form-field">
            <span>当前周期阶段</span>
            <select v-model="goalForm.cycle_phase">
              <option value="">不确定 / 不设置</option>
              <option value="ACCUMULATION">底部积累</option>
              <option value="EARLY_BULL">牛市早期</option>
              <option value="BULL">牛市中期</option>
              <option value="LATE_BULL">牛市后期</option>
              <option value="DISTRIBUTION">顶部派发</option>
              <option value="BEAR">熊市</option>
              <option value="SIDEWAYS">震荡</option>
              <option value="UNCERTAIN">不确定</option>
            </select>
          </label>
          <label class="form-field field-span">
            <span>周期操作计划</span>
            <textarea
              v-model="goalForm.cycle_plan"
              rows="2"
              placeholder="例如：牛市持有，周期峰值分批卖出，熊市空仓，低点分批买入"
            />
          </label>
          <label class="form-field field-span">
            <span>周期退出 / 失效条件（每行一条，可选）</span>
            <textarea
              v-model="goalForm.cycle_exit_conditions_text"
              rows="3"
              placeholder="例如：月线趋势转弱 / 周期指标见顶 / 跌破长期均线"
            />
            <small>不记录固定剩余持有月数；周期长度按资产实际牛熊演变，条件变化时再修订 Thesis。</small>
          </label>
        </div>

        <h3 class="thesis-section-title">资金与风险</h3>
        <div class="form-grid">
          <label class="form-field">
            <span>可用本金 / 账户权益（USDT）</span>
            <input v-model="riskForm.account_equity_usd" type="text" inputmode="decimal" placeholder="例如 5800" />
            <small>用于计算仓位比例和风险金额。</small>
          </label>
          <label class="form-field">
            <span>现货计划投入比例（%）</span>
            <input v-model="positionForm.spot_target_pct" type="text" inputmode="decimal" placeholder="例如 50 或留空" />
            <small>现货买入金额占可用本金的比例。</small>
          </label>
          <label class="form-field">
            <span>永续计划保证金比例（%）</span>
            <input v-model="positionForm.perp_target_margin_pct" type="text" inputmode="decimal" placeholder="例如 50 或留空" />
            <small>永续保证金占可用本金的比例；杠杆会放大名义敞口。</small>
          </label>
          <p v-if="positionForm.preferred_position_pct" class="muted field-span">
            旧版总仓位比例：{{ positionForm.preferred_position_pct }}%。填写上面任意一项后，将改用现货/永续分开口径。
          </p>
        </div>

        <h3 class="thesis-section-title">永续合约</h3>
        <div class="form-grid">
          <label class="form-field">
            <span>允许永续合约</span>
            <select v-model="derivativeForm.allow_perpetual">
              <option value="">不设置</option>
              <option value="true">允许</option>
              <option value="false">不允许</option>
            </select>
          </label>
          <label class="form-field">
            <span>允许做空</span>
            <select v-model="derivativeForm.allow_short">
              <option value="">不设置</option>
              <option value="true">允许</option>
              <option value="false">不允许</option>
            </select>
          </label>
          <label class="form-field">
            <span>杠杆上限（x）</span>
            <input v-model="derivativeForm.max_leverage" type="text" inputmode="decimal" placeholder="例如 3" />
          </label>
          <label class="form-field">
            <span>永续最多占用保证金（USDT）</span>
            <input v-model="derivativeForm.max_margin_usd" type="text" inputmode="decimal" placeholder="例如 1000" />
          </label>
        </div>

        <details class="advanced-details">
          <summary>更多设置（可选）</summary>
          <div class="form-grid">
            <label class="form-field">
              <span>最多同时持有几笔</span>
              <input v-model="riskForm.max_concurrent_positions" type="text" inputmode="numeric" placeholder="例如 3" />
            </label>
            <label class="form-field">
              <span>最大仓位比例（%）</span>
              <input v-model="riskForm.max_position_pct" type="text" inputmode="decimal" placeholder="例如 70" />
              <small>账户层面最多投入多少比例；与计划投入比例冲突时取较小值。</small>
            </label>
            <label class="form-field">
              <span>允许加仓</span>
              <select v-model="positionForm.allow_add">
                <option value="">不设置</option>
                <option value="true">允许</option>
                <option value="false">不允许</option>
              </select>
            </label>
            <label class="form-field">
              <span>允许减仓</span>
              <select v-model="positionForm.allow_reduce">
                <option value="">不设置</option>
                <option value="true">允许</option>
                <option value="false">不允许</option>
              </select>
            </label>
            <label class="form-field">
              <span>尽量避免清仓</span>
              <select v-model="positionForm.avoid_full_exit">
                <option value="">不设置</option>
                <option value="true">是</option>
                <option value="false">否</option>
              </select>
            </label>
          </div>
        </details>

        <div class="ai-result">
          <strong>资金预览（按当前表单）</strong>
          <div class="risk-preview-grid">
            <div><span>可用本金</span><strong>{{ fmtAmount(riskPreview.equity) }} USDT</strong></div>
            <div>
              <span>计划投入</span>
              <strong v-if="riskPreview.split">
                现货 {{ fmtAmount(riskPreview.spotCapital) }} · 永续 {{ fmtAmount(riskPreview.perpCapital) }}
              </strong>
              <strong v-else-if="riskPreview.totalPct !== null">
                旧口径总投入 {{ riskPreview.totalPct }}%
              </strong>
              <strong v-else>未设置</strong>
            </div>
            <div>
              <span>永续保证金上限</span>
              <strong>{{ fmtAmount(riskPreview.perpMarginCap) }} USDT</strong>
            </div>
            <div>
              <span>永续名义敞口上限</span>
              <strong>{{ fmtAmount(riskPreview.perpNotional) }} USDT</strong>
            </div>
          </div>
          <p class="muted">最大回撤和单笔风险设置不会阻止买卖建议；真正的止损建议会在小时分析或每日挂单计划中给出。</p>
          <ul v-if="riskPreview.warnings.length" class="warning-list">
            <li v-for="warning in riskPreview.warnings" :key="warning">{{ warning }}</li>
          </ul>
        </div>

        <div v-if="understanding" class="ai-result">
          <strong>模型理解摘要</strong>
          <p class="muted">
            市场观点：短期 {{ outlookLabel(understanding.outlook.short_term) }} ·
            中期 {{ outlookLabel(understanding.outlook.medium_term) }} ·
            长期 {{ outlookLabel(understanding.outlook.long_term) }}
          </p>
          <ul v-if="understanding.scenarios.length" class="warning-list">
            <li v-for="(scenario, index) in understanding.scenarios" :key="index">
              {{ scenarioLabel(scenario) }}
            </li>
          </ul>
          <p
            v-if="
              Array.isArray(understanding.levels.support) ||
              Array.isArray(understanding.levels.resistance)
            "
            class="muted"
          >
            关键位：支撑 {{ (understanding.levels.support as string[] | undefined)?.join(' / ') || '—' }}
            · 阻力 {{ (understanding.levels.resistance as string[] | undefined)?.join(' / ') || '—' }}
          </p>
          <p v-if="understanding.goal.investment_goal" class="muted">
            投资目标：{{ understanding.goal.investment_goal }}
            <template v-if="understanding.goal.cycle_phase">
              · 周期阶段：{{ understanding.goal.cycle_phase }}
            </template>
            <template v-if="understanding.goal.cycle_plan">
              · 周期计划：{{ understanding.goal.cycle_plan }}
            </template>
          </p>
          <p v-if="understanding.goal.cycle_exit_conditions.length" class="muted">
            周期退出条件：{{ understanding.goal.cycle_exit_conditions.join('；') }}
          </p>
          <p v-if="understanding.constraints.length" class="muted">
            约束：{{ understanding.constraints.join('；') }}
          </p>
        </div>

        <div v-if="parseResult" class="ai-result">
          <strong>整理结果</strong>
          <p class="muted">
            AI 只标出你原话里真正影响理解的歧义。它不会要求你预测未来或补全未提供的参数；
            这些只是建议，不阻塞保存。关键数字请在右侧表单确认。
          </p>
          <p v-if="parseResult.clarifying_questions.length" class="muted">
            原文歧义（可选，最多 3 条）：
          </p>
          <ul class="warning-list">
            <li v-for="question in parseResult.clarifying_questions" :key="question">{{ question }}</li>
          </ul>
          <ul v-if="parseResult.unparsed.length" class="warning-list">
            <li v-for="item in parseResult.unparsed" :key="item.text">
              未整理：{{ item.text }}（{{ item.reason }}）
            </li>
          </ul>
        </div>

        <details class="advanced-details">
          <summary>高级：查看/编辑结构化 JSON</summary>
          <label class="form-field">
            <span>JSON（保存时仍以表单数字为准）</span>
            <textarea v-model="structuredText" rows="14" spellcheck="false" />
          </label>
        </details>
      </section>
    </div>

    <div class="thesis-actions">
      <button class="primary-button" type="button" :disabled="saving" @click="save">
        {{ saving ? '保存中…' : '保存（MATERIAL 需确认）' }}
      </button>
      <button v-if="pending" class="primary-button warn" type="button" :disabled="saving" @click="confirm">
        确认生效（v{{ pending.version }}）
      </button>
      <button v-if="pending" class="ghost-button" type="button" :disabled="saving" @click="reject">
        拒绝待确认版本
      </button>
      <span v-if="active" class="muted">当前生效：v{{ active.version }}</span>
    </div>

    <section v-if="diff.length" class="diff-panel">
      <div class="thesis-head">
        <div>
          <p class="eyebrow">Change receipt</p>
          <h2>变更 diff</h2>
        </div>
        <span class="mono">{{ diff.length }} 项</span>
      </div>
      <ul class="diff-list">
        <li v-for="item in diff" :key="`${item.path}-${item.op}`">
          <span class="diff-class" :class="item.classification.toLowerCase()">{{ item.classification }}</span>
          <span class="mono">{{ item.op }} {{ item.path }}</span>
          <span class="muted">{{ JSON.stringify(item.after) }}</span>
        </li>
      </ul>
    </section>

    <section class="history-panel">
      <div class="thesis-head">
        <div>
          <p class="eyebrow">History</p>
          <h2>版本历史</h2>
        </div>
        <span class="mono">{{ versions.length }} 个版本</span>
      </div>
      <ul class="history-list">
        <li v-for="version in versions" :key="version.id">
          <span class="version-badge">v{{ version.version }}</span>
          <span class="status-pill" :class="{ active: version.status === 'ACTIVE' }">{{ version.status }}</span>
          <span class="diff-class" :class="version.change_class.toLowerCase()">{{ version.change_class }}</span>
          <span class="muted">{{ version.final_text?.slice(0, 48) ?? '—' }}</span>
          <span class="mono">{{ fmtDate(version.created_at) }}</span>
          <button class="ghost-button small" type="button" @click="loadVersion(version)">载入</button>
        </li>
      </ul>
    </section>
  </template>
</template>