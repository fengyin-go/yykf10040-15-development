<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
        <button
          v-if="isBatchModule"
          class="btn primary"
          data-testid="batch-withdraw-submit"
          type="button"
          :disabled="batchBusy || selectedIds.length === 0"
          @click="submitBatchWithSelection"
        >
          批次撤件（已选 {{ selectedIds.length }} 条）
        </button>
      </div>
    </header>

    <p
      v-if="isBatchModule && batchMessage"
      class="batch-message"
      :class="{ 'batch-message-error': batchError }"
      data-testid="batch-message"
      role="status"
    >
      {{ batchMessage }}
    </p>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th v-if="isBatchModule" class="check-col">
            <input
              type="checkbox"
              data-testid="batch-select-all"
              :checked="allRowsSelected"
              title="全选/取消全选本页报告"
              @change="toggleSelectAll"
            />
          </th>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-if="isBatchModule" class="check-col">
            <input
              type="checkbox"
              :data-testid="`batch-check-${row.id}`"
              :checked="selectedIds.includes(Number(row.id))"
              :aria-label="`选择报告 ${row['报告编号'] ?? row.id}`"
              @change="toggleRowSelection(Number(row.id))"
            />
          </td>
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + (isBatchModule ? 3 : 2)" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table></div>

    <WithdrawalPanel
      v-if="isWorkflowModule"
      ref="withdrawalPanelRef"
      @changed="reload"
    />

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="meta.fields.slice(0, 3).includes(field)" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import { withdrawalApi } from '@/api/withdrawal'
import type { EntryRow } from '@/data/types'
import WithdrawalPanel from '@/components/WithdrawalPanel.vue'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})

// 检测报告列表的批次撤件多选。
const isBatchModule = computed(() => props.moduleKey === 'test_report')
const isWorkflowModule = computed(
  () => props.moduleKey === 'test_report' || props.moduleKey === 'completion',
)
const selectedIds = ref<number[]>([])
const batchBusy = ref(false)
const batchMessage = ref('')
const batchError = ref(false)
const withdrawalPanelRef = ref<InstanceType<typeof WithdrawalPanel> | null>(null)

const allRowsSelected = computed(
  () => rows.value.length > 0 && rows.value.every((row) => selectedIds.value.includes(Number(row.id))),
)

function toggleRowSelection(id: number) {
  if (selectedIds.value.includes(id)) {
    selectedIds.value = selectedIds.value.filter((item) => item !== id)
  } else {
    selectedIds.value = [...selectedIds.value, id]
  }
  batchMessage.value = ''
}

function toggleSelectAll(event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  const pageIds = rows.value.map((row) => Number(row.id))
  if (checked) {
    selectedIds.value = Array.from(new Set([...selectedIds.value, ...pageIds]))
  } else {
    selectedIds.value = selectedIds.value.filter((id) => !pageIds.includes(id))
  }
  batchMessage.value = ''
}

async function submitBatchWithSelection() {
  if (!selectedIds.value.length || batchBusy.value) return
  batchBusy.value = true
  batchError.value = false
  batchMessage.value = ''
  try {
    const result = await withdrawalApi.submitBatch({
      report_ids: [...selectedIds.value],
      operator: '质检员·林检',
    })
    batchMessage.value = result.message ?? '批次撤件已提交'
    batchError.value = result.ok === false
    await reload()
    await withdrawalPanelRef.value?.reload()
  } catch (error) {
    batchError.value = true
    batchMessage.value = error instanceof Error ? error.message : '批次撤件提交失败'
  } finally {
    batchBusy.value = false
  }
}
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === (meta.statuses.includes('已确认') ? '已确认' : meta.statuses[meta.statuses.length - 1])).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

let requestNumber = 0
async function reload() {
  const current = ++requestNumber
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    if (current !== requestNumber) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (current === requestNumber) errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>

<style scoped>
.check-col {
  width: 38px;
  text-align: center;
}
.check-col input {
  width: 16px;
  height: 16px;
  cursor: pointer;
  accent-color: #175849;
}
.batch-message {
  margin: 0 0 12px;
  padding: 9px 12px;
  border-radius: 8px;
  background: #e7f4ec;
  border: 1px solid #bfe0cc;
  color: #1d5c3f;
  font-size: 13px;
  line-height: 1.6;
}
.batch-message-error {
  background: #fdeceb;
  border-color: #f3c2bd;
  color: #b42318;
}
</style>
