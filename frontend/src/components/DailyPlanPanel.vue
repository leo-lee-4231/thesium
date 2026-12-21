<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'

import { api, type DailyPlanBundle, type TradeOrder } from '@/api/client'

const props = defineProps<{
  streamId: string
  symbol: string
}>()

const bundle = ref<DailyPlanBundle | null>(null)
const loading = ref(true)
const error = ref<string | null>(null)

const ACTION_LABELS: Record<string, string> = {
  BUY: '买入',
  SELL: '卖出',
  REDUCE: '减仓',
  OPEN_LONG: '开多',
  INCREASE_LONG: '加多',
  REDUCE_LONG: '减多',
  CLOSE_LONG: '平多',
  OPEN_SHORT: '开空',
  INCREASE_SHORT: '加空',
  REDUCE_SHORT: '减空',
  CLOSE_SHORT: '平空',
  ADJUST_MARGIN: '调整保证金',
  HOLD: '持有观察',
  NONE: '不操作',
}

const STATUS_LABELS: Record<string, string> = {
  ACTIVE: '今日有效',
  EXPIRED: '已过期（仅参考）',
  PENDING: '生成中',
  FAILED: '生成失败',
  UNAVAILABLE: '暂无计划',
}

const plan = computed(() => bundle.value?.plan ?? null)
const allocation = computed(() => plan.value?.allocation ?? null)
const orders = computed(() => plan.value?.orders ?? [])

function fmtNumber(value: string | number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (!Number.isFinite(number)) return String(value)
  return number.toLocaleString('en-US', { maximumFractionDigits: digits })
}

function fmtTime(value: string | null | undefined): string {
  if (!value) return '—'
  return new Date(value).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
  })
}

function actionLabel(action: string): string {
  return ACTION_LABELS[action] ?? action
}

function marketLabel(order: TradeOrder): string {
  return order.market_type === 'SPOT' ? '现货' : '永续'
}

function plainAction(order: TradeOrder): string {
  const parts = [
    `${marketLabel(order)}${actionLabel(order.action)}：在 ${fmtNumber(order.price)} 挂限价单，数量 ${fmtNumber(order.quantity_base, 8)} BTC`,
  ]
  if (order.notional_usd) parts.push(`约 ${fmtNumber(order.notional_usd)} USDT`)
  if (order.market_type === 'PERP' && order.margin_usd) {
    parts.push(`保证金约 ${fmtNumber(order.margin_usd)} USDT`)
  }
  if (order.market_type === 'PERP' && order.leverage) {
    parts.push(`${fmtNumber(order.leverage, 2)}x 杠杆`)
  }
  if (order.stop_loss?.price) {
    parts.push(
      `成交后止损 ${fmtNumber(order.stop_loss.price)}，最多亏约 ${fmtNumber(order.stop_loss.risk_amount_usd)} USDT`,
    )
  }
  if (order.take_profit_price) parts.push(`目标 ${fmtNumber(order.take_profit_price)}`)
  return parts.join('，')
}

function invalidationText(item: unknown): string {
  if (typeof item === 'string') return item
  if (item && typeof item === 'object') {
    const record = item as Record<string, unknown>
    return String(record.condition ?? record.threshold ?? JSON.stringify(record))
  }
  return String(item ?? '')
}

const invalidations = computed(() =>
  (plan.value?.invalidation_conditions ?? []).map(invalidationText).filter(Boolean),
)

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    bundle.value = await api.dailyPlan(props.streamId)
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '每日计划加载失败'
  } finally {
    loading.value = false
  }
}

function onPlanChanged(): void {
  void load()
}

onMounted(() => {
  window.addEventListener('thesium:daily-plan-changed', onPlanChanged)
  void load()
})

onUnmounted(() => {
  window.removeEventListener('thesium:daily-plan-changed', onPlanChanged)
})
</script>

<template>
  <section class="panel daily-plan-panel">
    <div class="market-head">
      <div>
        <p class="eyebrow">Daily plan · {{ symbol }}</p>
        <h2>今日挂单计划</h2>
        <p class="muted">
          <template v-if="bundle?.date">
            计划日期 {{ bundle.date }} · 生成 {{ fmtTime(bundle.generated_at) }}
          </template>
          <template v-else>每天自动生成一次，也可在 System 手动生成。</template>
        </p>
      </div>
      <div class="digest-actions">
        <span class="status-pill" :class="{ active: bundle?.status === 'ACTIVE' }">
          {{ STATUS_LABELS[bundle?.status ?? 'UNAVAILABLE'] ?? bundle?.status ?? '暂无计划' }}
        </span>
        <button class="ghost-button" type="button" :disabled="loading" @click="load">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>
    </div>

    <p v-if="loading && !bundle" class="muted">加载每日计划…</p>
    <p v-if="error" class="error">{{ error }}</p>
    <p v-if="bundle && bundle.error" class="error">{{ bundle.error }}</p>
    <p
      v-if="bundle && bundle.plan && bundle.status !== 'ACTIVE'"
      class="warning-inline"
    >
      该计划{{ bundle.status === 'EXPIRED' ? '已过期' : '当前不是有效状态' }}，仅供回顾，不要直接照此下单。
    </p>

    <template v-if="plan">
      <div class="plain-plan-actions">
        <h3>今天做什么</h3>
        <ol>
          <li v-for="(order, index) in orders" :key="`plain-${index}`">{{ plainAction(order) }}</li>
          <li v-if="!orders.length">今天没有建议挂单，继续观察。</li>
        </ol>
        <p class="muted">
          价格没有到就不成交；若计划失效，取消未成交挂单，下个日报重新评估。
        </p>
      </div>

      <p v-if="plan.summary" class="muted">{{ plan.summary }}</p>
      <ul v-if="plan.warnings?.length" class="warning-list">
        <li v-for="warning in plan.warnings" :key="warning">{{ warning }}</li>
      </ul>

      <h3 class="thesis-section-title">资金与仓位</h3>
      <div v-if="allocation" class="risk-preview-grid">
        <div><span>可用本金</span><strong>{{ fmtNumber(allocation.account_equity_usd) }} USDT</strong></div>
        <div>
          <span>当前占用</span>
          <strong>{{ fmtNumber(allocation.current_allocation_pct) }}%</strong>
        </div>
        <div>
          <span>目标仓位</span>
          <strong>{{ fmtNumber(allocation.target_position_pct) }}%</strong>
        </div>
        <div>
          <span>剩余可用</span>
          <strong>{{ fmtNumber(allocation.remaining_capital_usd) }} USDT</strong>
        </div>
        <div>
          <span>现货计划剩余</span>
          <strong>{{ fmtNumber(allocation.spot_remaining_capital_usd) }} USDT</strong>
        </div>
        <div>
          <span>永续保证金剩余</span>
          <strong>{{ fmtNumber(allocation.perp_remaining_capital_usd) }} USDT</strong>
        </div>
        <div>
          <span>剩余风险预算</span>
          <strong>{{ fmtNumber(allocation.remaining_risk_budget_usd) }} USDT</strong>
        </div>
        <div>
          <span>单笔风险上限</span>
          <strong>{{ fmtNumber(allocation.per_trade_risk_cap_usd) }} USDT</strong>
        </div>
      </div>
      <p v-if="allocation?.risk_budget_rule" class="muted">
        风险规则：{{ allocation.risk_budget_rule }}
      </p>

      <h3 class="thesis-section-title">挂单明细</h3>
      <p v-if="!orders.length" class="muted">今日没有建议挂单。</p>
      <div v-for="(order, index) in orders" :key="`order-${index}`" class="derivative-plan">
        <header>
          <span class="card-kicker">
            {{ marketLabel(order) }} {{ index + 1 }} · {{ order.order_type }}
          </span>
          <strong>{{ actionLabel(order.action) }}</strong>
          <span v-if="order.leverage" class="ops-status">{{ fmtNumber(order.leverage, 2) }}x</span>
        </header>

        <div class="trade-plan-grid">
          <div><span>价格</span><strong>{{ fmtNumber(order.price) }}</strong></div>
          <div><span>数量</span><strong>{{ fmtNumber(order.quantity_base, 8) }} BTC</strong></div>
          <div>
            <span>止损</span>
            <strong>
              {{ fmtNumber(order.stop_loss?.price) }}
              <small v-if="order.stop_loss?.source">{{ order.stop_loss.source }}</small>
            </strong>
          </div>
          <div><span>目标</span><strong>{{ fmtNumber(order.take_profit_price) }}</strong></div>
          <div>
            <span>最多亏损</span>
            <strong>
              {{ fmtNumber(order.stop_loss?.risk_amount_usd) }} USDT
              <small v-if="order.stop_loss?.risk_pct_equity">{{ order.stop_loss.risk_pct_equity }}%</small>
            </strong>
          </div>
          <div><span>名义仓位</span><strong>{{ fmtNumber(order.notional_usd) }} USDT</strong></div>
          <div v-if="order.market_type === 'PERP'">
            <span>保证金</span>
            <strong>{{ fmtNumber(order.margin_usd) }} USDT</strong>
          </div>
        </div>

        <p v-if="order.rationale" class="trade-rationale">{{ order.rationale }}</p>
        <div v-if="order.stop_loss?.warnings?.length" class="trade-warnings">
          <span v-for="warning in order.stop_loss.warnings" :key="warning">{{ warning }}</span>
        </div>
      </div>

      <template v-if="invalidations.length">
        <h3 class="thesis-section-title">失效 / 取消条件</h3>
        <ul class="warning-list">
          <li v-for="item in invalidations" :key="item">{{ item }}</li>
        </ul>
      </template>
      <p v-if="plan.notes" class="muted">{{ plan.notes }}</p>
    </template>

    <p v-else-if="!loading" class="muted">
      今天还没有生成挂单计划。可在 System 页面点击「立即发送日报」或等待每日定时。
    </p>
  </section>
</template>
