<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { api, type Decision } from '@/api/client'

const props = defineProps<{ streamId: string }>()

const decisions = ref<Decision[]>([])
const analyzing = ref(false)
const loading = ref(true)
const error = ref<string | null>(null)
const notice = ref<string | null>(null)

const latest = computed(() => decisions.value[0] ?? null)
const orders = computed(() => latest.value?.orders ?? [])
const spot = computed(() => latest.value?.spot_recommendation ?? null)
const trade = computed(() => latest.value?.derivative_recommendation ?? null)
const tradeDistance = computed(() => {
  const entry = Number(trade.value?.entry_price)
  const stop = Number(trade.value?.stop_loss?.price)
  if (!Number.isFinite(entry) || !Number.isFinite(stop)) return null
  return Math.abs(entry - stop)
})
const llmMissing = computed(() => (error.value ?? '').includes('LLM_NOT_CONFIGURED'))
const marketUnavailable = computed(() => (error.value ?? '').includes('MARKET_UNAVAILABLE'))
const rateLimited = computed(() => (error.value ?? '').includes('RATE_LIMITED'))

function fmtDate(value: string): string {
  return new Date(value).toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
  })
}

function decisionClass(value: string): string {
  return value.toLowerCase()
}

function fmtNumber(value: string | null | undefined, digits = 2): string {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  if (!Number.isFinite(number)) return value
  return number.toLocaleString('en-US', {
    minimumFractionDigits: 0,
    maximumFractionDigits: digits,
  })
}

function fmtQuantity(value: string | null | undefined): string {
  return fmtNumber(value, 8)
}

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    decisions.value = await api.decisions(props.streamId)
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '分析记录加载失败'
  } finally {
    loading.value = false
  }
}

async function analyze(): Promise<void> {
  analyzing.value = true
  error.value = null
  notice.value = null
  try {
    const result = await api.analyze(props.streamId)
    decisions.value = [result.decision, ...decisions.value]
    notice.value = `分析完成 · ${result.run.latency_ms ?? '—'} ms · ${result.run.model ?? 'model'}`
    window.dispatchEvent(new CustomEvent('thesium:notifications-changed'))
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '分析失败'
  } finally {
    analyzing.value = false
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="decision-panel">
    <div class="market-head">
      <div>
        <p class="eyebrow">Agent · Decision</p>
        <h2>分析建议</h2>
      </div>
      <button class="primary-button" type="button" :disabled="analyzing" @click="analyze">
        {{ analyzing ? '分析中…' : '立即分析' }}
      </button>
    </div>

    <p class="muted decision-hint">
      调用已配置的 LLM 读取 Thesis、行情、指标与持仓；可能需要 10–60 秒。结果会保存为可回放的 Decision。
    </p>

    <p v-if="error" class="error">
      {{ error }}
      <RouterLink v-if="llmMissing" class="inline-link" to="/settings">去 Settings 配置 LLM</RouterLink>
    </p>
    <p v-if="rateLimited" class="error-hint">
      OKX 公共接口在限流（HTTP 429 或 code 50011）。等待约 1 分钟后重试；这不是 LLM 或 Thesis 的问题。
    </p>
    <p v-else-if="marketUnavailable" class="error-hint">
      OKX 行情不可达。常见原因是本机代理 127.0.0.1:7897 短暂断开或网络波动；当前网络下 OKX 直连不可用。
      稍后点「立即分析」重试；LLM 与 Thesis 未受影响。
    </p>
    <p v-if="notice" class="notice">{{ notice }}</p>

    <p v-if="loading" class="muted">加载分析记录…</p>
    <p v-else-if="!latest" class="muted">
      还没有分析记录。先写好 Thesis，再点「立即分析」。
    </p>

    <article v-if="latest" class="decision-card">
      <header class="decision-head">
        <span class="decision-badge" :class="decisionClass(latest.decision)">{{ latest.decision }}</span>
        <span class="priority-chip">{{ latest.priority }}</span>
        <span class="mono">confidence {{ Number(latest.confidence).toFixed(2) }}（非胜率）</span>
        <RouterLink class="mono inline-link" :to="`/runs/${latest.agent_run_id}`">
          Run 详情 →
        </RouterLink>
        <span class="mono decision-time">{{ fmtDate(latest.created_at) }}</span>
      </header>

      <p class="decision-summary">{{ latest.summary }}</p>

      <div class="decision-meta">
        <div>
          <span>Thesis</span>
          <strong>{{ latest.thesis_alignment.status }}</strong>
        </div>
        <div>
          <span>数据质量</span>
          <strong>{{ latest.data_quality.status }} / {{ latest.data_quality.staleness }}</strong>
        </div>
        <div>
          <span>仓位影响</span>
          <strong>{{ latest.position_impact.assessment }}</strong>
        </div>
        <div>
          <span>通知建议</span>
          <strong>{{ latest.notification_recommendation.notify ? '建议通知' : '不通知' }}</strong>
        </div>
      </div>

      <p v-if="latest.data_quality.missing?.length" class="warning-inline">
        计划不完整：{{ latest.data_quality.missing.join(' · ') }}；仅供观察，不建议直接执行；邮件仍会提醒变化。
      </p>

      <p v-if="latest.data_quality.warnings?.length" class="warning-inline">
        <span v-for="warning in latest.data_quality.warnings" :key="warning">{{ warning }}</span>
      </p>

      <p v-if="latest.thesis_alignment.explanation" class="muted">
        {{ latest.thesis_alignment.explanation }}
      </p>

      <div
        v-for="(order, index) in orders"
        :key="`${index}-${order.market_type}-${order.action}`"
        class="derivative-plan"
      >
        <header>
          <span class="card-kicker">
            {{ order.market_type === 'SPOT' ? 'Spot order' : 'Perpetual order' }}
            {{ index + 1 }}
          </span>
          <strong :class="decisionClass(order.action)">{{ order.action }}</strong>
          <span class="ops-status">{{ order.order_type }}</span>
          <span v-if="order.leverage" class="ops-status">{{ fmtNumber(order.leverage, 2) }}x</span>
        </header>

        <div class="trade-plan-grid">
          <div><span>市场</span><strong>{{ order.market_type }}</strong></div>
          <div><span>价格</span><strong>{{ fmtNumber(order.price) }}</strong></div>
          <div>
            <span>止损</span>
            <strong>
              {{ fmtNumber(order.stop_loss?.price) }}
              <small v-if="order.stop_loss?.source">{{ order.stop_loss.source }}</small>
            </strong>
          </div>
          <div><span>目标</span><strong>{{ fmtNumber(order.take_profit_price) }}</strong></div>
          <div>
            <span>止损距离</span>
            <strong>{{ fmtNumber(order.stop_loss?.distance_pct) }}%</strong>
          </div>
          <div>
            <span>按止损价亏损</span>
            <strong>
              {{ fmtNumber(order.stop_loss?.risk_amount_usd) }} USDT
              <small v-if="order.stop_loss?.risk_pct_equity">
                {{ order.stop_loss.risk_pct_equity }}%
              </small>
            </strong>
          </div>
          <div><span>数量</span><strong>{{ fmtQuantity(order.quantity_base) }} BTC</strong></div>
          <div><span>名义仓位</span><strong>{{ fmtNumber(order.notional_usd) }} USDT</strong></div>
          <div v-if="order.market_type === 'PERP'"><span>保证金</span><strong>{{ fmtNumber(order.margin_usd) }} USDT</strong></div>
          <div v-if="order.estimated_liquidation_price">
            <span>估算强平价</span><strong>{{ fmtNumber(order.estimated_liquidation_price) }}</strong>
          </div>
        </div>

        <p v-if="order.rationale" class="trade-rationale">{{ order.rationale }}</p>
        <p v-if="order.quantity_contracts || order.contract_size" class="execution-meta">
          执行参数：
          <template v-if="order.instrument">{{ order.instrument }} · </template>
          <template v-if="order.quantity_contracts">张数 {{ order.quantity_contracts }} · </template>
          <template v-if="order.contract_size">合约面值 {{ order.contract_size }} · </template>
          <template v-if="order.min_size">最小下单 {{ order.min_size }} · </template>
          <template v-if="order.size_step">步长 {{ order.size_step }} · </template>
          <template v-if="order.tick_size">tick {{ order.tick_size }} · </template>
          <template v-if="order.time_in_force">TIF {{ order.time_in_force }} · </template>
          <template v-if="order.reduce_only">reduce-only · </template>
          <template v-if="order.margin_mode">{{ order.margin_mode }}</template>
        </p>
        <p
          v-if="order.stop_loss?.price_risk_usd || order.stop_loss?.fees_usd"
          class="execution-meta"
        >
          风险明细：价差 {{ fmtNumber(order.stop_loss?.price_risk_usd) }} + 手续费
          {{ fmtNumber(order.stop_loss?.fees_usd) }} + 滑点
          {{ fmtNumber(order.stop_loss?.slippage_usd) }} + 资金费
          {{ fmtNumber(order.stop_loss?.funding_usd) }} = 总风险
          {{ fmtNumber(order.stop_loss?.risk_amount_usd) }} USDT
        </p>
        <div v-if="order.stop_loss?.warnings?.length" class="trade-warnings">
          <span v-for="warning in order.stop_loss.warnings" :key="warning">{{ warning }}</span>
        </div>
      </div>

      <div v-if="!orders.length && spot && spot.action !== 'NONE'" class="derivative-plan">
        <header>
          <span class="card-kicker">Spot trade plan</span>
          <strong :class="decisionClass(spot.action)">{{ spot.action }}</strong>
        </header>

        <div class="trade-plan-grid">
          <div><span>方向</span><strong>{{ spot.action }}</strong></div>
          <div><span>入场</span><strong>{{ fmtNumber(spot.entry_price) }}</strong></div>
          <div>
            <span>止损</span>
            <strong>
              {{ fmtNumber(spot.stop_loss?.price) }}
              <small v-if="spot.stop_loss?.source">{{ spot.stop_loss.source }}</small>
            </strong>
          </div>
          <div><span>目标</span><strong>{{ fmtNumber(spot.take_profit_price) }}</strong></div>
          <div>
            <span>止损距离</span>
            <strong>
              {{ fmtNumber(spot.stop_loss?.distance_pct) }}%
            </strong>
          </div>
          <div>
            <span>按止损价亏损</span>
            <strong>
              {{ fmtNumber(spot.stop_loss?.risk_amount_usd) }} USDT
              <small v-if="spot.stop_loss?.risk_pct_equity">{{ spot.stop_loss.risk_pct_equity }}%</small>
            </strong>
          </div>
          <div><span>数量</span><strong>{{ fmtQuantity(spot.quantity_base) }} BTC</strong></div>
          <div><span>名义仓位</span><strong>{{ fmtNumber(spot.notional_usd) }} USDT</strong></div>
        </div>

        <p v-if="spot.rationale" class="trade-rationale">{{ spot.rationale }}</p>
        <div v-if="spot.stop_loss?.warnings?.length" class="trade-warnings">
          <span v-for="warning in spot.stop_loss.warnings" :key="warning">{{ warning }}</span>
        </div>
      </div>

      <div v-if="!orders.length && trade" class="derivative-plan">
        <header>
          <span class="card-kicker">Perpetual trade plan</span>
          <strong :class="decisionClass(trade.action)">{{ trade.action }}</strong>
          <span v-if="trade.leverage" class="ops-status">{{ fmtNumber(trade.leverage, 2) }}x</span>
        </header>

        <div class="trade-plan-grid">
          <div>
            <span>方向</span>
            <strong>{{ trade.action }}</strong>
          </div>
          <div>
            <span>入场</span>
            <strong>{{ fmtNumber(trade.entry_price) }}</strong>
          </div>
          <div>
            <span>止损</span>
            <strong>
              {{ fmtNumber(trade.stop_loss?.price) }}
              <small v-if="trade.stop_loss?.source">{{ trade.stop_loss.source }}</small>
            </strong>
          </div>
          <div>
            <span>目标</span>
            <strong>{{ fmtNumber(trade.take_profit_price) }}</strong>
          </div>
          <div>
            <span>止损距离</span>
            <strong>
              {{ tradeDistance === null ? '—' : fmtNumber(String(tradeDistance)) }}
              <small v-if="trade.stop_loss?.distance_pct">{{ trade.stop_loss.distance_pct }}%</small>
            </strong>
          </div>
          <div>
            <span>按止损价亏损</span>
            <strong>
              {{ fmtNumber(trade.stop_loss?.risk_amount_usd) }} USDT
              <small v-if="trade.stop_loss?.risk_pct_equity">
                {{ trade.stop_loss.risk_pct_equity }}%
              </small>
            </strong>
          </div>
          <div>
            <span>数量</span>
            <strong>{{ fmtQuantity(trade.quantity_base) }} BTC</strong>
          </div>
          <div>
            <span>名义仓位</span>
            <strong>{{ fmtNumber(trade.notional_usd) }} USDT</strong>
          </div>
          <div>
            <span>杠杆</span>
            <strong>{{ fmtNumber(trade.leverage, 2) }}x</strong>
          </div>
          <div>
            <span>保证金</span>
            <strong>{{ fmtNumber(trade.margin_usd) }} USDT</strong>
          </div>
        </div>

        <p v-if="trade.rationale" class="trade-rationale">{{ trade.rationale }}</p>
        <div v-if="trade.stop_loss?.warnings?.length" class="trade-warnings">
          <span v-for="warning in trade.stop_loss.warnings" :key="warning">{{ warning }}</span>
        </div>
      </div>

      <div class="evidence-grid">
        <div>
          <h3>支持证据</h3>
          <ul>
            <li v-for="item in latest.evidence_for" :key="item.claim">
              {{ item.claim }}
              <span class="mono">{{ item.as_of ?? '' }}</span>
            </li>
          </ul>
        </div>
        <div>
          <h3>反面证据</h3>
          <ul>
            <li v-for="item in latest.evidence_against" :key="item.claim">
              {{ item.claim }}
              <span class="mono">{{ item.as_of ?? '' }}</span>
            </li>
          </ul>
        </div>
      </div>
    </article>

    <details v-if="decisions.length > 1" class="decision-history">
      <summary>历史分析（{{ decisions.length }}）</summary>
      <ul>
        <li v-for="item in decisions.slice(1, 8)" :key="item.id">
          <span class="decision-badge small" :class="decisionClass(item.decision)">{{ item.decision }}</span>
          <span>{{ item.priority }}</span>
          <span class="muted">{{ item.summary.slice(0, 72) }}</span>
          <span class="mono">{{ fmtDate(item.created_at) }}</span>
        </li>
      </ul>
    </details>
  </section>
</template>