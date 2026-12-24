<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'

import {
  api,
  type DerivativeEvent,
  type DerivativeEventInput,
  type Portfolio,
  type PositionEvent,
  type SpotEventInput,
} from '@/api/client'

const props = defineProps<{
  streamId: string
  symbol: string
}>()

const tab = ref<'spot' | 'perp'>('spot')
const editingSpotId = ref<string | null>(null)
const editingDerivativeId = ref<string | null>(null)
const portfolio = ref<Portfolio | null>(null)
const spotEvents = ref<PositionEvent[]>([])
const derivativeEvents = ref<DerivativeEvent[]>([])
const loading = ref(true)
const submitting = ref(false)
const error = ref<string | null>(null)

const spotKind = ref<'BUY' | 'SELL' | 'OPENING' | 'CORRECTION'>('BUY')
const spotQty = ref('0.01')
const spotPrice = ref('')
const spotFee = ref('0')
const spotTime = ref(localNow())
const spotNote = ref('')

const perpKind = ref<
  'OPEN' | 'INCREASE' | 'REDUCE' | 'CLOSE' | 'ADJUST_MARGIN' | 'FUNDING' | 'CORRECTION'
>('OPEN')
const perpSide = ref<'LONG' | 'SHORT'>('LONG')
const perpQty = ref('0.01')
const perpPrice = ref('')
const perpLeverage = ref('3')
const perpMargin = ref('')
const perpLiq = ref('')
const perpFee = ref('0')
const perpMarginDelta = ref('')
const perpFundingAmount = ref('')
const perpTime = ref(localNow())
const perpNote = ref('')

const spot = computed(() => portfolio.value?.spot ?? null)
const perp = computed(() => portfolio.value?.derivative ?? null)
const hasDerivative = computed(() => perp.value !== null)
const liqDanger = computed(() => {
  const value = perp.value?.metrics.liq_distance_pct
  return value !== null && value !== undefined && Number(value) < 10
})

function localNow(): string {
  const date = new Date()
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}

function toLocalInput(value: string): string {
  const date = new Date(value)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}

function toIso(value: string): string {
  return new Date(value).toISOString()
}

function fmt(value: string | null | undefined, digits = 2): string {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (!Number.isFinite(number)) return value
  return number.toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
}

function pct(value: string | null | undefined): string {
  if (value === null || value === undefined) return '—'
  const number = Number(value)
  if (!Number.isFinite(number)) return '—'
  return `${number > 0 ? '+' : ''}${number.toFixed(2)}%`
}

function fmtTime(value: string): string {
  return new Date(value).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
  })
}

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    const [portfolioResult, spotEventResult, derivativeEventResult] = await Promise.all([
      api.portfolio(props.streamId),
      api.spotEvents(props.streamId),
      api.derivativeEvents(props.streamId),
    ])
    portfolio.value = portfolioResult
    spotEvents.value = spotEventResult.slice(0, 20)
    derivativeEvents.value = derivativeEventResult.slice(0, 20)
    const state = portfolioResult.derivative?.state
    if (state) {
      perpSide.value = state.side === 'SHORT' ? 'SHORT' : 'LONG'
      if (perpKind.value === 'OPEN') perpKind.value = 'INCREASE'
    }
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '持仓加载失败'
  } finally {
    loading.value = false
  }
}

async function submitSpot(): Promise<void> {
  submitting.value = true
  error.value = null
  try {
    const payload: SpotEventInput = {
      kind: spotKind.value,
      quantity: spotQty.value,
      fee: spotFee.value || '0',
      occurred_at: toIso(spotTime.value),
      note: spotNote.value || undefined,
    }
    if (spotKind.value === 'BUY' || spotKind.value === 'SELL') {
      payload.price = spotPrice.value
    } else {
      payload.avg_cost = spotPrice.value
    }
    if (editingSpotId.value) {
      const eventId = editingSpotId.value
      await api.updateSpotEvent(props.streamId, eventId, payload)
      resetSpotForm()
    } else {
      await api.createSpotEvent(props.streamId, payload)
      spotNote.value = ''
    }
    await load()
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '现货事件提交失败'
  } finally {
    submitting.value = false
  }
}

function buildDerivativePayload(): DerivativeEventInput {
  const payload: DerivativeEventInput = {
    kind: perpKind.value,
    side: perpSide.value,
    occurred_at: toIso(perpTime.value),
    fee: perpFee.value || '0',
    note: perpNote.value || undefined,
    margin_mode: 'ISOLATED',
  }
  if (['OPEN', 'INCREASE', 'REDUCE', 'CORRECTION'].includes(perpKind.value)) {
    payload.quantity_base = perpQty.value
    payload.price = perpPrice.value
  }
  if (['OPEN', 'CORRECTION'].includes(perpKind.value)) {
    payload.leverage = perpLeverage.value
    payload.margin = perpMargin.value
    payload.liquidation_price = perpLiq.value || undefined
  }
  if (perpKind.value === 'OPEN' && !perpMargin.value) {
    throw new Error('开仓需要填写保证金')
  }
  if (perpKind.value === 'OPEN' && !perpLiq.value) {
    // 允许为空，但 UI 明确提示
  }
  if (perpKind.value === 'INCREASE') {
    payload.margin_delta = perpMarginDelta.value || undefined
  }
  if (perpKind.value === 'REDUCE') {
    payload.margin = perpMargin.value || undefined
  }
  if (perpKind.value === 'CLOSE') {
    payload.price = perpPrice.value
  }
  if (perpKind.value === 'ADJUST_MARGIN') {
    payload.margin = perpMargin.value
  }
  if (perpKind.value === 'FUNDING') {
    payload.funding_amount = perpFundingAmount.value
  }
  return payload
}

async function submitDerivative(): Promise<void> {
  submitting.value = true
  error.value = null
  try {
    const payload = buildDerivativePayload()
    if (editingDerivativeId.value) {
      const eventId = editingDerivativeId.value
      await api.updateDerivativeEvent(props.streamId, eventId, payload)
      resetDerivativeForm()
    } else {
      await api.createDerivativeEvent(props.streamId, payload)
      perpNote.value = ''
    }
    await load()
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '永续事件提交失败'
  } finally {
    submitting.value = false
  }
}

watch([tab, hasDerivative], () => {
  if (
    tab.value === 'perp' &&
    hasDerivative.value &&
    perpKind.value === 'OPEN' &&
    !editingDerivativeId.value
  ) {
    perpKind.value = 'INCREASE'
  }
})

function resetSpotForm(): void {
  editingSpotId.value = null
  spotKind.value = 'BUY'
  spotQty.value = '0.01'
  spotPrice.value = ''
  spotFee.value = '0'
  spotTime.value = localNow()
  spotNote.value = ''
}

function resetDerivativeForm(): void {
  editingDerivativeId.value = null
  perpKind.value = hasDerivative.value ? 'INCREASE' : 'OPEN'
  perpSide.value = 'LONG'
  perpQty.value = '0.01'
  perpPrice.value = ''
  perpLeverage.value = '3'
  perpMargin.value = ''
  perpLiq.value = ''
  perpFee.value = '0'
  perpMarginDelta.value = ''
  perpFundingAmount.value = ''
  perpTime.value = localNow()
  perpNote.value = ''
}

function startEditSpot(event: PositionEvent): void {
  editingSpotId.value = event.id
  tab.value = 'spot'
  spotKind.value = event.kind as 'BUY' | 'SELL' | 'OPENING' | 'CORRECTION'
  spotQty.value = event.quantity ?? ''
  spotPrice.value = event.price ?? ''
  spotFee.value = event.fee ?? '0'
  spotTime.value = toLocalInput(event.occurred_at)
  spotNote.value = event.note ?? ''
}

function startEditDerivative(event: DerivativeEvent): void {
  editingDerivativeId.value = event.id
  tab.value = 'perp'
  perpKind.value = event.kind as
    | 'OPEN'
    | 'INCREASE'
    | 'REDUCE'
    | 'CLOSE'
    | 'ADJUST_MARGIN'
    | 'FUNDING'
    | 'CORRECTION'
  perpSide.value = event.side === 'SHORT' ? 'SHORT' : 'LONG'
  perpQty.value = event.quantity_base ?? ''
  perpPrice.value = event.price ?? ''
  const after = event.after_state ?? {}
  perpLeverage.value = String(after.leverage ?? perpLeverage.value)
  perpMargin.value = String(after.margin ?? '')
  perpLiq.value = String(after.liquidation_price ?? '')
  perpFee.value = event.fee ?? '0'
  perpMarginDelta.value = event.margin_delta ?? ''
  perpFundingAmount.value = event.funding_amount ?? ''
  perpTime.value = toLocalInput(event.occurred_at)
  perpNote.value = event.note ?? ''
}

async function deleteSpotEvent(event: PositionEvent): Promise<void> {
  if (!window.confirm('删除这条现货历史记录？系统会根据剩余记录重新计算持仓。')) return
  error.value = null
  try {
    await api.deleteSpotEvent(props.streamId, event.id)
    if (editingSpotId.value === event.id) resetSpotForm()
    await load()
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '删除现货记录失败'
  }
}

async function deleteDerivativeEvent(event: DerivativeEvent): Promise<void> {
  if (!window.confirm('删除这条永续历史记录？系统会根据剩余记录重新计算持仓。')) return
  error.value = null
  try {
    await api.deleteDerivativeEvent(props.streamId, event.id)
    if (editingDerivativeId.value === event.id) resetDerivativeForm()
    await load()
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '删除永续记录失败'
  }
}

function onPortfolioChanged(): void {
  void load()
}

onMounted(() => {
  window.addEventListener('thesium:portfolio-changed', onPortfolioChanged)
  void load()
})

onUnmounted(() => {
  window.removeEventListener('thesium:portfolio-changed', onPortfolioChanged)
})
</script>

<template>
  <section class="position-panel">
    <div class="market-head">
      <div>
        <p class="eyebrow">Portfolio · {{ symbol }}</p>
        <h2>真实持仓</h2>
      </div>
      <div class="timeframe-switch">
        <button class="tf-button" :class="{ active: tab === 'spot' }" type="button" @click="tab = 'spot'">
          SPOT
        </button>
        <button class="tf-button" :class="{ active: tab === 'perp' }" type="button" @click="tab = 'perp'">
          PERP
        </button>
      </div>
    </div>

    <p v-if="loading" class="muted">正在加载持仓…</p>
    <p v-if="error" class="error">{{ error }}</p>

    <div v-if="portfolio && !loading" class="position-grid">
      <article v-if="tab === 'spot'" class="position-card">
        <header>
          <span class="card-kicker">Spot</span>
          <span class="phase">v{{ spot?.version ?? 0 }}</span>
        </header>
        <h3>{{ fmt(spot?.state.quantity, 8) }} BTC</h3>
        <div class="indicator-row">
          <span>成本均价</span>
          <strong>{{ fmt(spot?.state.avg_cost, 2) }}</strong>
        </div>
        <div class="indicator-row">
          <span>已实现盈亏</span>
          <strong :class="{ 'pnl-up': Number(spot?.state.realized_pnl) >= 0, 'pnl-down': Number(spot?.state.realized_pnl) < 0 }">
            {{ fmt(spot?.state.realized_pnl, 2) }}
          </strong>
        </div>
        <div class="indicator-row">
          <span>市值</span>
          <strong>{{ fmt(spot?.metrics.market_value, 2) }}</strong>
        </div>
        <div class="indicator-row">
          <span>浮动盈亏</span>
          <strong :class="{ 'pnl-up': Number(spot?.metrics.unrealized_pnl) >= 0, 'pnl-down': Number(spot?.metrics.unrealized_pnl) < 0 }">
            {{ fmt(spot?.metrics.unrealized_pnl, 2) }} · {{ pct(spot?.metrics.unrealized_pnl_pct) }}
          </strong>
        </div>
        <p class="muted">标记价 {{ fmt(spot?.metrics.mark_price, 2) }} · 快照 v{{ spot?.version }}</p>
      </article>

      <article v-else class="position-card">
        <header>
          <span class="card-kicker">Perpetual · USDT</span>
          <span class="phase">v{{ perp?.version ?? 0 }}</span>
        </header>
        <template v-if="perp">
          <h3>
            {{ perp.state.side }} {{ fmt(perp.state.quantity_base, 6) }} BTC
            <span class="leverage-pill">{{ fmt(perp.state.leverage, 1) }}x</span>
          </h3>
          <div class="indicator-row">
            <span>开仓均价</span>
            <strong>{{ fmt(perp.state.entry_price, 2) }}</strong>
          </div>
          <div class="indicator-row">
            <span>保证金</span>
            <strong>{{ fmt(perp.state.margin, 2) }}</strong>
          </div>
          <div class="indicator-row">
            <span>清算价（用户输入）</span>
            <strong>{{ fmt(perp.state.liquidation_price, 2) }}</strong>
          </div>
          <div class="indicator-row">
            <span>uPnL / ROE</span>
            <strong :class="{ 'pnl-up': Number(perp.metrics.unrealized_pnl) >= 0, 'pnl-down': Number(perp.metrics.unrealized_pnl) < 0 }">
              {{ fmt(perp.metrics.unrealized_pnl, 2) }} · {{ pct(perp.metrics.roe) }}
            </strong>
          </div>
          <div class="indicator-row">
            <span>距清算价</span>
            <strong :class="{ danger: liqDanger }">{{ pct(perp.metrics.liq_distance_pct) }}</strong>
          </div>
          <div class="indicator-row">
            <span>标记价</span>
            <strong>{{ fmt(perp.metrics.mark_price, 2) }}</strong>
          </div>
        </template>
        <p v-else class="muted">还没有永续持仓。用右侧表单开多/开空。</p>
      </article>

      <form v-if="tab === 'spot'" class="position-form" @submit.prevent="submitSpot">
        <p class="card-kicker">{{ editingSpotId ? '编辑现货历史' : '记录现货' }}</p>
        <p v-if="editingSpotId" class="notice">正在编辑历史记录，保存后会按时间顺序重算持仓。</p>
        <label class="form-field">
          <span>类型</span>
          <select v-model="spotKind">
            <option value="BUY">买入</option>
            <option value="SELL">卖出</option>
            <option value="CORRECTION">修正持仓</option>
            <option value="OPENING">初始持仓</option>
          </select>
        </label>
        <label class="form-field">
          <span>数量（BTC）</span>
          <input v-model="spotQty" type="text" inputmode="decimal" />
        </label>
        <label class="form-field">
          <span>{{ spotKind === 'CORRECTION' || spotKind === 'OPENING' ? '成本均价' : '成交价' }}</span>
          <input v-model="spotPrice" type="text" inputmode="decimal" placeholder="USDT" />
        </label>
        <label class="form-field">
          <span>手续费</span>
          <input v-model="spotFee" type="text" inputmode="decimal" />
        </label>
        <label class="form-field">
          <span>成交时间</span>
          <input v-model="spotTime" type="datetime-local" />
        </label>
        <label class="form-field">
          <span>备注</span>
          <input v-model="spotNote" type="text" maxlength="500" placeholder="可选" />
        </label>
        <button class="primary-button" type="submit" :disabled="submitting">
          {{ submitting ? '提交中…' : editingSpotId ? '保存修改' : '记录现货事件' }}
        </button>
        <button v-if="editingSpotId" class="ghost-button" type="button" @click="resetSpotForm">
          取消编辑
        </button>
      </form>

      <form v-else class="position-form" @submit.prevent="submitDerivative">
        <p class="card-kicker">{{ editingDerivativeId ? '编辑永续历史' : '记录永续' }}</p>
        <p v-if="editingDerivativeId" class="notice">正在编辑历史记录，保存后会按时间顺序重算持仓。</p>
        <p class="muted form-help">
          每个事件都会影响当前持仓；下方历史明细可编辑或删除，系统会重放剩余事件重算持仓。
        </p>
        <p v-if="hasDerivative && !editingDerivativeId" class="notice">
          已有 {{ perp?.state.side }} 持仓。再次买入请选「加仓」，系统会合并为一条净持仓并重算均价；
          要修改整体持仓用「修正持仓」，要清空用「平仓」。
        </p>
        <label class="form-field">
          <span>动作</span>
          <select v-model="perpKind">
            <option value="OPEN" :disabled="hasDerivative && !editingDerivativeId">
              开仓{{ hasDerivative && !editingDerivativeId ? '（已有持仓，请用加仓）' : '' }}
            </option>
            <option value="INCREASE">加仓（合并均价）</option>
            <option value="REDUCE">减仓</option>
            <option value="CLOSE">平仓</option>
            <option value="ADJUST_MARGIN">调整保证金</option>
            <option value="FUNDING">资金费</option>
            <option value="CORRECTION">修正持仓</option>
          </select>
        </label>
        <label class="form-field">
          <span>方向</span>
          <select v-model="perpSide">
            <option value="LONG">LONG</option>
            <option value="SHORT">SHORT</option>
          </select>
        </label>
        <label v-if="perpKind !== 'ADJUST_MARGIN' && perpKind !== 'FUNDING'" class="form-field">
          <span>数量（BTC）</span>
          <input v-model="perpQty" type="text" inputmode="decimal" />
        </label>
        <label v-if="perpKind !== 'ADJUST_MARGIN' && perpKind !== 'FUNDING'" class="form-field">
          <span>成交价</span>
          <input v-model="perpPrice" type="text" inputmode="decimal" placeholder="USDT" />
        </label>
        <label v-if="perpKind === 'OPEN' || perpKind === 'CORRECTION'" class="form-field">
          <span>杠杆</span>
          <input v-model="perpLeverage" type="text" inputmode="decimal" />
        </label>
        <label
          v-if="['OPEN', 'CORRECTION', 'REDUCE', 'ADJUST_MARGIN'].includes(perpKind)"
          class="form-field"
        >
          <span>保证金</span>
          <input v-model="perpMargin" type="text" inputmode="decimal" placeholder="USDT" />
        </label>
        <label v-if="perpKind === 'OPEN' || perpKind === 'CORRECTION'" class="form-field">
          <span>清算价（用户输入）</span>
          <input v-model="perpLiq" type="text" inputmode="decimal" placeholder="交易软件显示值" />
        </label>
        <label v-if="perpKind === 'INCREASE'" class="form-field">
          <span>追加保证金</span>
          <input v-model="perpMarginDelta" type="text" inputmode="decimal" />
        </label>
        <label v-if="perpKind === 'FUNDING'" class="form-field">
          <span>资金费金额（正数=支出，负数=收入）</span>
          <input v-model="perpFundingAmount" type="text" inputmode="decimal" />
        </label>
        <label class="form-field">
          <span>手续费</span>
          <input v-model="perpFee" type="text" inputmode="decimal" />
        </label>
        <label class="form-field">
          <span>成交时间</span>
          <input v-model="perpTime" type="datetime-local" />
        </label>
        <label class="form-field">
          <span>备注</span>
          <input v-model="perpNote" type="text" maxlength="500" placeholder="可选" />
        </label>

        <button class="primary-button" type="submit" :disabled="submitting">
          {{ submitting ? '提交中…' : editingDerivativeId ? '保存修改' : '记录永续事件' }}
        </button>
        <button
          v-if="editingDerivativeId"
          class="ghost-button"
          type="button"
          @click="resetDerivativeForm"
        >
          取消编辑
        </button>
      </form>
    </div>

    <div v-if="spotEvents.length || derivativeEvents.length" class="event-lists">
      <details>
        <summary>最近现货事件（{{ spotEvents.length }}）</summary>
        <ul>
          <li v-for="event in spotEvents" :key="event.id" :class="{ editing: editingSpotId === event.id }">
            <span>{{ event.kind }}</span>
            <span class="mono">{{ fmt(event.quantity, 6) }} @ {{ fmt(event.price, 2) }}</span>
            <span class="mono">{{ fmtTime(event.occurred_at) }}</span>
            <span v-if="event.note" class="muted">{{ event.note }}</span>
            <button class="ghost-button small" type="button" @click="startEditSpot(event)">编辑</button>
            <button class="ghost-button small danger" type="button" @click="deleteSpotEvent(event)">删除</button>
          </li>
        </ul>
      </details>
      <details>
        <summary>最近永续事件（{{ derivativeEvents.length }}）</summary>
        <ul>
          <li v-for="event in derivativeEvents" :key="event.id" :class="{ editing: editingDerivativeId === event.id }">
            <span>{{ event.kind }} · {{ event.side }}</span>
            <span class="mono">{{ fmt(event.quantity_base, 6) }} @ {{ fmt(event.price, 2) }}</span>
            <span class="mono">{{ fmtTime(event.occurred_at) }}</span>
            <span v-if="event.note" class="muted">{{ event.note }}</span>
            <button class="ghost-button small" type="button" @click="startEditDerivative(event)">编辑</button>
            <button class="ghost-button small danger" type="button" @click="deleteDerivativeEvent(event)">删除</button>
          </li>
        </ul>
      </details>
    </div>

    <p v-if="portfolio?.warnings.length" class="panel-note">
      {{ portfolio.warnings.join(' · ') }}
    </p>
  </section>
</template>