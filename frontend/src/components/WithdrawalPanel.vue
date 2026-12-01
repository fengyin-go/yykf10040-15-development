<template>
  <section class="wf-panel" data-testid="withdrawal-panel">
    <header class="wf-head">
      <div>
        <h3>批次撤件 · 检测撤件处置回执与复审排班</h3>
        <p class="wf-sub">
          多选同批报告一次提交批次撤件，生成可继续处理的处置回执；竣工移交凭回执受理补证复审，
          唯一现场核证时段按「齐件先办、在途暂留、应撤接续、不应撤释放」串行落位。
        </p>
      </div>
      <button class="btn" data-testid="wf-refresh" type="button" :disabled="loading" @click="reload">
        刷新快照
      </button>
    </header>

    <p v-if="message" class="wf-msg" :class="{ 'wf-msg-error': messageError }" data-testid="wf-message">
      {{ message }}
    </p>

    <div class="wf-console" data-testid="wf-console">
      <button class="btn primary" data-testid="wf-submit-batch" type="button" :disabled="busy"
        @click="run(() => withdrawalApi.submitBatch({ report_numbers: ['T81', 'T82'] }))">
        ① 批量提交 T81+T82 撤件
      </button>
      <button class="btn" data-testid="wf-supplement" type="button" :disabled="busy || t81Ready"
        @click="run(() => withdrawalApi.supplementT81())">
        ② 给 T81 登记替代补件
      </button>
      <button class="btn" data-testid="wf-schedule" type="button"
        :disabled="busy || Boolean(latestBatch?.schedule)"
        @click="run(() => withdrawalApi.submitSchedule(receiptNo))">
        ③ 档案员提交本批排班
      </button>
      <button class="btn primary" data-testid="wf-completion" type="button"
        :disabled="busy || Boolean(latestBatch?.acceptance)"
        @click="run(() => withdrawalApi.completionApply(receiptNo))">
        ④ 竣工移交受理回执·确认时段
      </button>
      <span class="wf-console-label">T82 原纸件复验：</span>
      <button class="btn" data-testid="wf-paper-upheld" type="button" :disabled="busy || !t82Pending"
        @click="run(() => withdrawalApi.paperReview('T82', '应撤'))">
        ⑤ 应撤（撤件成立·接续）
      </button>
      <button class="btn" data-testid="wf-paper-rejected" type="button" :disabled="busy || !t82Pending"
        @click="run(() => withdrawalApi.paperReview('T82', '不应撤'))">
        ⑤ 不应撤（释放时段）
      </button>
      <button class="btn" data-testid="wf-verify-jia" type="button"
        :disabled="busy || jiaArr?.状态 !== '可执行'"
        @click="run(() => withdrawalApi.verifyArrangement(jiaArr ? jiaArr.arrangement_id : '', '通过'))">
        ⑥ T81 甲分区核证通过
      </button>
      <button class="btn" data-testid="wf-advance" type="button" :disabled="busy || !hasReadyHold"
        @click="run(() => withdrawalApi.advance())">
        ⑦ 时段接续给 T82
      </button>
      <button class="btn" data-testid="wf-verify-yi" type="button"
        :disabled="busy || yiArr?.状态 !== '可执行'"
        @click="run(() => withdrawalApi.verifyArrangement(yiArr ? yiArr.arrangement_id : '', '通过'))">
        ⑧ T82 乙分区核证通过
      </button>
      <button class="btn ghost" data-testid="wf-replay" type="button" :disabled="busy"
        @click="run(() => withdrawalApi.replayOriginalBatch())">
        ⑨ 重办原批（只回查）
      </button>
    </div>

    <p class="wf-hint">
      按 ①→⑨ 顺序操作即可复现本班流程；⑤ 的两个按钮对应「应撤 / 不应撤」两条分支，
      请在全新数据上分别演练。任何时刻同一时段最多一份可执行复审安排。
    </p>

    <p v-if="loading && !state" class="wf-muted" role="status">正在读取批次撤件状态…</p>

    <template v-else-if="state">
      <div class="wf-grid">
        <article class="wf-card" :class="{ 'wf-card-bad': !state.slot.不变量满足 }">
          <h4>
            现场核证时段 {{ state.slot.slot_id }}
            <span class="wf-tag" :data-status="state.slot.状态">{{ state.slot.状态 }}</span>
          </h4>
          <p class="wf-muted">{{ state.slot.开始 }}–{{ state.slot.结束 }} · {{ state.slot.名称 }}</p>
          <p class="wf-invariant-line">
            可执行安排数：<strong data-testid="wf-exec-count">{{ state.slot.可执行安排数 }}</strong> / 1
            <span :class="state.slot.不变量满足 ? 'wf-ok' : 'wf-bad'" data-testid="wf-invariant">
              {{ state.slot.不变量满足 ? '✓ 单时段不变量满足' : '✗ 违反单时段不变量' }}
            </span>
          </p>

          <h5>可执行 / 已完成复审安排</h5>
          <div class="table-scroll wf-table-wrap">
            <table class="data-table wf-table">
              <thead>
                <tr><th>安排编号</th><th>分区 / 报告</th><th>状态</th><th>核证结果</th></tr>
              </thead>
              <tbody>
                <tr v-for="a in state.slot.arrangements" :key="a.arrangement_id"
                  :data-testid="`wf-arr-${a.arrangement_id}`">
                  <td>{{ a.arrangement_id }}<br /><small v-if="a.接续自" class="wf-muted">接续自 {{ a.接续自 }}</small></td>
                  <td>{{ a.分区 }}<br />{{ a.报告编号 }}（{{ a.报告版本 ?? 'V1' }}）</td>
                  <td><span class="wf-status" :data-status="a.状态">{{ a.状态 }}</span></td>
                  <td>{{ a.核证结果 ?? '—' }}</td>
                </tr>
                <tr v-if="!state.slot.arrangements.length">
                  <td colspan="4" class="empty-state">暂无复审安排（排班并经竣工确认后生成）</td>
                </tr>
              </tbody>
            </table>
          </div>

          <h5>时段暂留（不是可执行安排）</h5>
          <div class="table-scroll wf-table-wrap">
            <table class="data-table wf-table">
              <thead>
                <tr><th>暂留编号</th><th>分区 / 报告</th><th>状态</th><th>说明</th></tr>
              </thead>
              <tbody>
                <tr v-for="h in state.slot.holds" :key="h.hold_id">
                  <td>{{ h.hold_id }}</td>
                  <td>{{ h.分区 }}<br />{{ h.报告编号 }}</td>
                  <td><span class="wf-status" :data-status="h.状态">{{ h.状态 }}</span></td>
                  <td class="wf-small">{{ h.释放原因 || h.性质 || '待原纸件复核结论' }}</td>
                </tr>
                <tr v-if="!state.slot.holds.length">
                  <td colspan="4" class="empty-state">暂无暂留记录</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="state.slot.最近释放" class="wf-note" data-testid="wf-release">
            最近释放：{{ state.slot.最近释放.hold_id ?? '' }} → 承接分区
            <strong>{{ state.slot.最近释放.释放承接分区 ?? '—' }}</strong>
            （{{ state.slot.最近释放.说明 ?? '' }}）
          </p>
        </article>

        <article class="wf-card">
          <h4>撤件批次 / 检测撤件处置回执</h4>
          <p v-if="!state.batches.length" class="wf-muted">
            尚未提交批次。可在上方检测报告列表勾选 T81、T82 后点「批次撤件」，或直接点按钮①。
          </p>
          <div v-for="b in [...state.batches].reverse()" :key="b.batch_id" class="wf-batch"
            :data-testid="`wf-batch-${b.回执编号}`">
            <div class="wf-batch-head">
              <strong data-testid="wf-receipt-no">{{ b.回执编号 }}</strong>
              <span class="wf-tag">{{ b.状态 }}</span>
              <span class="wf-muted">重复回查 {{ b.重复回查次数 ?? 0 }} 次 · {{ b.提交时间 }}</span>
            </div>

            <div class="table-scroll wf-table-wrap">
              <table class="data-table wf-table">
                <thead>
                  <tr><th>报告</th><th>分区</th><th>逐项处置</th><th>纸件复核结论</th><th>补件状态</th></tr>
                </thead>
                <tbody>
                  <tr v-for="it in b.items" :key="it.item_id" :data-testid="`wf-item-${it.报告编号}`">
                    <td>{{ it.报告编号 }}</td>
                    <td>{{ it.分区 }}</td>
                    <td><span class="wf-status" :data-status="it.处置状态">{{ it.处置状态 }}</span></td>
                    <td class="wf-small">{{ it.复核结论 ?? '—' }}</td>
                    <td class="wf-small">{{ it.补件状态 ?? '—' }}</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <h5>本批办理列表（竣工移交实际派定分区）</h5>
            <div class="table-scroll wf-table-wrap">
              <table class="data-table wf-table">
                <thead>
                  <tr><th>分区 / 报告</th><th>版本</th><th>补证任务 / 轮次</th><th>时段安排</th><th>状态 / 复审结果</th></tr>
                </thead>
                <tbody>
                  <tr v-for="h in b.办理列表" :key="h.task_id" :data-testid="`wf-handling-${h.报告编号}`">
                    <td>{{ h.分区 }} · {{ h.报告编号 }}</td>
                    <td>{{ h.报告版本 }}</td>
                    <td>{{ h.task_id }} · 第{{ h.审核轮次 }}轮</td>
                    <td>{{ h.安排编号 ?? '待时段接续' }}</td>
                    <td class="wf-small">
                      {{ h.状态 }}<br />
                      <span :class="taskResultClass(h.task_id)" data-testid="wf-task-result">{{ taskResult(h.task_id) }}</span>
                    </td>
                  </tr>
                  <tr v-if="!b.办理列表.length">
                    <td colspan="5" class="empty-state">竣工移交凭回执受理后，才会向实际撤件且引用该版报告的分区派补证</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-for="p in b.未派证说明 ?? []" :key="p.报告编号" class="wf-note">
              未派证：{{ p.分区 }}（{{ p.报告编号 }}）— {{ p.原因 }}
            </p>
            <p class="wf-note" data-testid="wf-unchecked">
              未勾选报告照常使用：{{ (b.未勾选报告 ?? []).map((n) => n.报告编号).join('、') || '—' }}
            </p>
          </div>
        </article>
      </div>

      <article class="wf-card">
        <h4>办理轨迹</h4>
        <ol class="wf-events" data-testid="wf-events">
          <li v-for="e in [...state.events].reverse().slice(0, 16)" :key="e.seq">
            <time>{{ e.time }}</time>
            <b>{{ e.action }}</b>
            <span class="wf-muted">{{ e.actor }}</span>
            <p>{{ e.detail }}</p>
          </li>
          <li v-if="!state.events.length" class="wf-muted">暂无事件</li>
        </ol>
      </article>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { withdrawalApi } from '@/api/withdrawal'
import type { FlowState, WorkflowResult } from '@/api/withdrawal'

const emit = defineEmits<{ (e: 'changed'): void }>()

const state = ref<FlowState | null>(null)
const loading = ref(false)
const busy = ref(false)
const message = ref('')
const messageError = ref(false)

async function reload(): Promise<void> {
  loading.value = true
  try {
    state.value = await withdrawalApi.state()
  } catch (error) {
    message.value = error instanceof Error ? error.message : '批次撤件状态读取失败'
    messageError.value = true
  } finally {
    loading.value = false
  }
}

defineExpose({ reload })
onMounted(reload)

const latestBatch = computed(() =>
  state.value && state.value.batches.length ? state.value.batches[state.value.batches.length - 1] : null,
)
const receiptNo = computed(() => latestBatch.value?.回执编号)
const t82Pending = computed(() => latestBatch.value?.items.find((i) => i.报告编号 === 'T82')?.处置状态 === '待纸件复核')
const t81Ready = computed(() =>
  (latestBatch.value?.items.find((i) => i.报告编号 === 'T81')?.补件状态 ?? '').includes('交齐'),
)
const jiaArr = computed(() => state.value?.slot.arrangements.find((a) => a.报告编号 === 'T81') ?? null)
const yiArr = computed(() => state.value?.slot.arrangements.find((a) => a.报告编号 === 'T82') ?? null)
const hasReadyHold = computed(() => (state.value?.slot.holds ?? []).some((h) => h.状态 === '待接续'))

function taskResult(taskId: string): string {
  return state.value?.tasks.find((t) => t.task_id === taskId)?.复审结果 ?? '未核证'
}

function taskResultClass(taskId: string): string {
  const result = taskResult(taskId)
  if (result === '通过') return 'wf-ok'
  if (result === '不通过') return 'wf-bad'
  return 'wf-muted'
}

async function run(action: () => Promise<WorkflowResult>): Promise<void> {
  if (busy.value) return
  busy.value = true
  messageError.value = false
  try {
    const result = await action()
    message.value = result.message ?? '操作完成'
    messageError.value = result.ok === false
    emit('changed')
    await reload()
  } catch (error) {
    message.value = error instanceof Error ? error.message : '操作失败'
    messageError.value = true
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.wf-panel {
  margin: 18px 0 8px;
}
.wf-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
}
.wf-head h3 {
  margin: 0 0 4px;
  font-size: 18px;
}
.wf-sub {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
  max-width: 900px;
}
.wf-msg {
  margin: 10px 0;
  padding: 9px 12px;
  border-radius: 8px;
  background: #e7f4ec;
  border: 1px solid #bfe0cc;
  color: #1d5c3f;
  font-size: 13px;
}
.wf-msg-error {
  background: #fdeceb;
  border-color: #f3c2bd;
  color: #b42318;
}
.wf-console {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin: 12px 0 6px;
  padding: 12px;
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
}
.wf-console .btn {
  min-height: 36px;
  padding: 6px 10px;
  font-size: 13px;
}
.wf-console-label {
  font-size: 13px;
  color: var(--muted);
  margin-left: 4px;
}
.wf-hint {
  font-size: 12px;
  color: var(--muted);
  margin: 6px 2px 12px;
  line-height: 1.6;
}
.wf-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr);
  gap: 14px;
  align-items: start;
}
@media (max-width: 1100px) {
  .wf-grid {
    grid-template-columns: 1fr;
  }
}
.wf-card {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  margin-bottom: 14px;
}
.wf-card-bad {
  border-color: #d92d20;
  box-shadow: 0 0 0 2px rgb(217 45 32 / 12%);
}
.wf-card h4 {
  margin: 0 0 8px;
  font-size: 15px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.wf-card h5 {
  margin: 14px 0 6px;
  font-size: 13px;
  color: #344e40;
}
.wf-muted {
  color: var(--muted);
  font-size: 12px;
}
.wf-small {
  font-size: 12px;
  line-height: 1.5;
}
.wf-tag {
  font-size: 12px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: #e6ede7;
  color: #344e40;
}
.wf-invariant-line {
  font-size: 13px;
  margin: 6px 0 10px;
}
.wf-ok {
  color: #177245;
  font-weight: 700;
}
.wf-bad {
  color: #b42318;
  font-weight: 700;
}
.wf-table-wrap {
  border: 1px solid var(--border);
  border-radius: 8px;
  margin-bottom: 6px;
}
.wf-table {
  font-size: 12px;
}
.wf-table th,
.wf-table td {
  padding: 7px 9px;
}
.wf-status {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  white-space: nowrap;
  background: #eef2f0;
  color: #475467;
}
.wf-status[data-status='撤件生效'],
.wf-status[data-status='已完成'],
.wf-status[data-status='已接续'],
.wf-status[data-status='通过'] {
  background: #e7f4ec;
  color: #1d7a4d;
}
.wf-status[data-status='待纸件复核'],
.wf-status[data-status='暂留中'],
.wf-status[data-status='待接续'],
.wf-status[data-status='待确认'],
.wf-status[data-status='可执行'],
.wf-status[data-status='核证中'] {
  background: #fff4e0;
  color: #9a5b06;
}
.wf-status[data-status='撤件不成立'],
.wf-status[data-status='已释放'],
.wf-status[data-status='核证不通过'] {
  background: #fdeceb;
  color: #b42318;
}
.wf-batch {
  border-top: 1px dashed var(--border);
  padding-top: 10px;
  margin-top: 10px;
}
.wf-batch-head {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  margin-bottom: 6px;
  font-size: 13px;
}
.wf-note {
  font-size: 12px;
  color: #50665e;
  background: #f4f7f4;
  border-radius: 6px;
  padding: 6px 8px;
  margin: 6px 0 0;
  line-height: 1.5;
}
.wf-events {
  margin: 0;
  padding-left: 0;
  list-style: none;
  max-height: 320px;
  overflow-y: auto;
}
.wf-events li {
  border-bottom: 1px solid #f0f2f5;
  padding: 8px 2px;
  font-size: 12px;
}
.wf-events time {
  font-family: 'IBM Plex Mono', monospace;
  color: var(--muted);
  margin-right: 8px;
}
.wf-events b {
  color: #192e27;
  margin-right: 8px;
}
.wf-events p {
  margin: 4px 0 0;
  line-height: 1.6;
  color: #3d4b45;
}
</style>
