<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else-if="plan">
      <div class="stats-grid">
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.budget') }}</div>
          <div class="stat-value">{{ money(budget) }}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.plannedCost') }}</div>
          <div class="stat-value">{{ money(plan.total_cost) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.remaining') }}</div>
          <div class="stat-value">{{ money(plan.remaining_budget) }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.leadTime') }}</div>
          <div class="stat-value">{{ t('restocking.days', { count: plan.lead_time_days }) }}</div>
        </div>
      </div>

      <div class="card budget-card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.availableBudget') }}</h3>
          <span class="funded-count">
            {{ t('restocking.itemsFunded', { funded: fundedItems.length, total: plan.items.length }) }}
          </span>
        </div>
        <input
          v-model.number="budget"
          class="budget-slider"
          type="range"
          min="0"
          :max="sliderMax"
          :step="BUDGET_STEP"
          :aria-label="t('restocking.availableBudget')"
          :style="{ '--fill': sliderFill + '%' }"
        />
        <div class="slider-scale">
          <span>{{ money(0) }}</span>
          <span>{{ t('restocking.budgetHint', { amount: money(plan.max_budget) }) }}</span>
          <span>{{ money(sliderMax) }}</span>
        </div>
      </div>

      <div v-if="submittedOrder" class="order-banner success">
        <span>
          {{ t('restocking.orderPlaced', {
            number: submittedOrder.order_number,
            cost: money(submittedOrder.total_cost),
            days: submittedOrder.lead_time_days
          }) }}
        </span>
        <router-link to="/orders" class="banner-link">{{ t('restocking.viewOrders') }}</router-link>
      </div>
      <div v-if="orderError" class="order-banner danger">{{ orderError }}</div>

      <div class="card">
        <div class="card-header">
          <div>
            <h3 class="card-title">{{ t('restocking.recommendations') }}</h3>
            <p class="card-hint">{{ t('restocking.recommendationsHint') }}</p>
          </div>
          <button
            class="place-order-btn"
            :disabled="!canPlaceOrder"
            @click="placeOrder"
          >
            {{ submitting ? t('restocking.placing') : t('restocking.placeOrder') }}
          </button>
        </div>

        <p v-if="fundedItems.length === 0" class="empty-hint">{{ t('restocking.noItems') }}</p>

        <div class="table-container" :class="{ refreshing: planPending }">
          <table class="restock-table">
            <thead>
              <tr>
                <th class="num">{{ t('restocking.table.priority') }}</th>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.itemName') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th class="num">{{ t('restocking.table.forecast') }}</th>
                <th class="num">{{ t('restocking.table.onHand') }}</th>
                <th class="num">{{ t('restocking.table.recommended') }}</th>
                <th class="num">{{ t('restocking.table.orderQty') }}</th>
                <th class="num">{{ t('restocking.table.unitCost') }}</th>
                <th class="num">{{ t('restocking.table.lineTotal') }}</th>
                <th class="num">{{ t('restocking.table.leadTime') }}</th>
                <th>{{ t('restocking.table.status') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="item in plan.items"
                :key="item.sku"
                :class="{ unfunded: item.status === 'not_funded' }"
              >
                <td class="num">{{ item.priority }}</td>
                <td class="nowrap"><strong>{{ item.sku }}</strong></td>
                <td>{{ translateProductName(item.name) }}</td>
                <td><span :class="['badge', item.trend]">{{ t(`trends.${item.trend}`) }}</span></td>
                <td class="num">{{ item.forecasted_demand.toLocaleString() }}</td>
                <td class="num">{{ item.on_hand.toLocaleString() }}</td>
                <td class="num">{{ item.recommended_qty.toLocaleString() }}</td>
                <td class="num"><strong>{{ item.order_qty.toLocaleString() }}</strong></td>
                <td class="num">{{ moneyPrecise(item.unit_cost) }}</td>
                <td class="num"><strong>{{ money(item.line_total) }}</strong></td>
                <td class="num">{{ t('restocking.days', { count: item.lead_time_days }) }}</td>
                <td>
                  <span :class="['badge', STATUS_BADGE[item.status]]">
                    {{ t(`restocking.status.${item.status}`) }}
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency'

const BUDGET_STEP = 100
const DEBOUNCE_MS = 250
const STATUS_BADGE = {
  included: 'success',
  partial: 'warning',
  not_funded: 'neutral'
}

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency, translateProductName } = useI18n()

    const loading = ref(true)
    const error = ref(null)
    const plan = ref(null)
    // Budget is always held in USD; only the labels are converted to the display currency
    const budget = ref(0)
    const sliderMax = ref(0)
    const planPending = ref(false)
    const submitting = ref(false)
    const submittedOrder = ref(null)
    const orderError = ref(null)

    let debounceTimer = null
    // Incremented on every request so a slow, outdated response never overwrites a newer plan
    let requestSeq = 0

    const money = (amount) => formatCurrency(amount, currentCurrency.value)
    const moneyPrecise = (amount) => formatCurrencyWithDecimals(amount, currentCurrency.value, 2)

    const fundedItems = computed(() => (plan.value ? plan.value.items.filter(i => i.order_qty > 0) : []))
    const sliderFill = computed(() => (sliderMax.value ? (budget.value / sliderMax.value) * 100 : 0))
    // Block ordering while the shown plan is out of date with the slider, so what the
    // user sees is exactly what the server will order for this budget
    const canPlaceOrder = computed(() => fundedItems.value.length > 0 && !planPending.value && !submitting.value)

    const fetchPlan = async (value) => {
      const seq = ++requestSeq
      try {
        const result = await api.getRestockingRecommendations(value)
        if (seq !== requestSeq) return
        plan.value = result
        error.value = null
      } catch (err) {
        if (seq !== requestSeq) return
        error.value = 'Failed to load restocking recommendations: ' + err.message
      } finally {
        if (seq === requestSeq) planPending.value = false
      }
    }

    const init = async () => {
      try {
        loading.value = true
        // First call without a budget to learn the full need, which bounds the slider
        const fullPlan = await api.getRestockingRecommendations()
        sliderMax.value = Math.ceil(fullPlan.max_budget / BUDGET_STEP) * BUDGET_STEP
        // Start at half the full need so the prioritisation is visible straight away
        budget.value = Math.round(sliderMax.value / 2 / BUDGET_STEP) * BUDGET_STEP
        await fetchPlan(budget.value)
      } catch (err) {
        error.value = 'Failed to load restocking recommendations: ' + err.message
      } finally {
        loading.value = false
      }
    }

    watch(budget, (value) => {
      if (loading.value) return
      planPending.value = true
      submittedOrder.value = null
      orderError.value = null
      clearTimeout(debounceTimer)
      debounceTimer = setTimeout(() => fetchPlan(value), DEBOUNCE_MS)
    })

    const placeOrder = async () => {
      if (!canPlaceOrder.value) return
      try {
        submitting.value = true
        orderError.value = null
        submittedOrder.value = await api.createRestockingOrder(budget.value)
      } catch (err) {
        const detail = err.response?.data?.detail
        orderError.value = `${t('restocking.orderFailed')}: ${typeof detail === 'string' ? detail : err.message}`
      } finally {
        submitting.value = false
      }
    }

    onMounted(init)
    onBeforeUnmount(() => clearTimeout(debounceTimer))

    return {
      t,
      translateProductName,
      BUDGET_STEP,
      STATUS_BADGE,
      loading,
      error,
      plan,
      budget,
      sliderMax,
      sliderFill,
      planPending,
      submitting,
      submittedOrder,
      orderError,
      fundedItems,
      canPlaceOrder,
      money,
      moneyPrecise,
      placeOrder
    }
  }
}
</script>

<style scoped>
.funded-count {
  color: #64748b;
  font-size: 0.875rem;
  font-weight: 600;
}

.budget-slider {
  width: 100%;
  height: 8px;
  margin: 0.75rem 0 0.5rem;
  appearance: none;
  -webkit-appearance: none;
  border-radius: 999px;
  /* Filled track up to the thumb, using the --fill percentage bound from the template */
  background: linear-gradient(to right, #2563eb 0%, #2563eb var(--fill), #e2e8f0 var(--fill), #e2e8f0 100%);
  cursor: pointer;
}

.budget-slider::-webkit-slider-thumb {
  -webkit-appearance: none;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: white;
  border: 3px solid #2563eb;
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.2);
}

.budget-slider::-moz-range-thumb {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: white;
  border: 3px solid #2563eb;
}

.budget-slider:focus-visible {
  outline: 2px solid #93c5fd;
  outline-offset: 4px;
}

.slider-scale {
  display: flex;
  justify-content: space-between;
  gap: 1rem;
  color: #64748b;
  font-size: 0.8rem;
}

.card-hint {
  margin: 0.25rem 0 0;
  color: #64748b;
  font-size: 0.85rem;
}

.place-order-btn {
  flex-shrink: 0;
  padding: 0.625rem 1.25rem;
  border: none;
  border-radius: 8px;
  background: #0f172a;
  color: white;
  font-size: 0.875rem;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.place-order-btn:hover:not(:disabled) {
  background: #1e293b;
}

.place-order-btn:disabled {
  background: #cbd5e1;
  cursor: not-allowed;
}

.order-banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  padding: 0.875rem 1.25rem;
  margin-bottom: 1.25rem;
  border-radius: 10px;
  font-size: 0.9rem;
  font-weight: 500;
}

.order-banner.success {
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #065f46;
}

.order-banner.danger {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
}

.banner-link {
  color: #065f46;
  font-weight: 700;
  white-space: nowrap;
}

.empty-hint {
  margin: 0 0 1rem;
  color: #64748b;
  font-size: 0.875rem;
}

.table-container.refreshing {
  opacity: 0.6;
  transition: opacity 0.15s ease;
}

/* 12 columns: tighter cell padding keeps the table within the card at ~1200px */
.restock-table th,
.restock-table td {
  padding-left: 0.5rem;
  padding-right: 0.5rem;
}

.restock-table .num,
.restock-table .nowrap,
.restock-table .badge {
  white-space: nowrap;
}

.restock-table .num {
  text-align: right;
}

.restock-table tr.unfunded td {
  color: #94a3b8;
}

.badge.neutral {
  background: #f1f5f9;
  color: #64748b;
}
</style>
