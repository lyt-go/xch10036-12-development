<template>
  <section class="page handover-page" data-testid="handover-page">
    <header class="page-head">
      <div>
        <h2>管养权移交与发布授权</h2>
        <p class="page-desc">
          登记指定桥梁的管养权移交记录，分别核对发布资格与归档资格；在途发布断线重试只查回原去向与原回执，
          移交不影响其他桥梁的归档待办。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" data-testid="reload-all" @click="loadAll">刷新台账</button>
      </div>
    </header>

    <div v-if="message" class="notice" :class="messageKind" data-testid="notice">
      {{ message }}
      <button class="link notice-close" type="button" @click="message = ''">关闭</button>
    </div>

    <nav class="tabs" role="tablist">
      <button
        v-for="tab in TABS"
        :key="tab.key"
        class="tab"
        :class="{ active: activeTab === tab.key }"
        type="button"
        :data-testid="`tab-${tab.key}`"
        @click="switchTab(tab.key)"
      >
        {{ tab.label }}
        <span v-if="tabCount(tab.key)" class="tab-count">{{ tabCount(tab.key) }}</span>
      </button>
    </nav>

    <!-- ================= 归档待办 ================= -->
    <div v-if="activeTab === 'archive'" class="tab-panel" data-testid="panel-archive">
      <form class="filter-bar" @submit.prevent="loadTodos">
        <label class="filter-item">
          <span>经办人单位（编号或名称，用于按权限过滤/办结）</span>
          <input v-model="archiveUnit" data-testid="archive-unit-input" placeholder="例如 B单位 / LB-xxxx" />
        </label>
        <label class="filter-item">
          <span>桥梁名称（可选）</span>
          <input v-model="archiveBridge" data-testid="archive-bridge-input" placeholder="按指定桥梁过滤" />
        </label>
        <button class="btn primary" type="submit" data-testid="archive-query">查询归档待办</button>
        <button class="btn ghost" type="button" @click="resetArchiveFilter">重置</button>
      </form>

      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>报告编号</th>
              <th>对应桥梁</th>
              <th>当前可办结单位</th>
              <th>发布主体</th>
              <th>待确认</th>
              <th>冲突</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="todo in todos" :key="todo.report_id" :data-testid="`todo-${todo.report_id}`">
              <td>{{ todo.报告编号 }}</td>
              <td>{{ todo.对应桥梁 }}</td>
              <td>
                <strong>{{ todo.current_archive_unit.name }}</strong>
                <span class="muted">（{{ todo.current_archive_unit.code }}）</span>
                <span v-if="archiveUnit && todo.requested_unit_can_archive === false" class="badge no">当前单位无权限</span>
                <span v-else-if="archiveUnit && todo.requested_unit_can_archive" class="badge ok">该单位可办结</span>
              </td>
              <td>
                <template v-if="todo.publisher_subject">
                  {{ todo.publisher_subject.name }}
                  <span class="muted">/ {{ todo.publisher_subject.source }}</span>
                </template>
                <span v-else class="muted">—</span>
              </td>
              <td>
                <span v-if="todo.pending_confirmations.length" class="badge warn">
                  {{ todo.pending_confirmations.length }} 项待确认
                </span>
                <span v-else class="badge ok">无</span>
              </td>
              <td>
                <span v-if="todo.open_conflict_count" class="badge danger">{{ todo.open_conflict_count }} 起</span>
                <span v-else class="muted">0</span>
              </td>
              <td class="row-actions">
                <button class="link" type="button" :data-testid="`authority-${todo.report_id}`"
                        @click="loadAuthority(todo.report_id)">授权核对</button>
                <button class="link" type="button" :data-testid="`archive-do-${todo.report_id}`"
                        @click="doArchive(todo)">办结归档</button>
              </td>
            </tr>
            <tr v-if="!todos.length">
              <td colspan="7" class="empty-state">暂无已进入归档待办的评估报告（报告审核发布后自动进入）</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="authority" class="detail-panel" data-testid="authority-panel">
        <h4>报告授权核对 — {{ authority.report['报告编号'] }}（{{ authority.bridge }}）</h4>
        <div class="check-grid">
          <div class="check-card">
            <span class="check-label">发布资格（当前归属）</span>
            <span class="badge" :class="authority.qualification_checks.publish?.eligible ? 'ok' : 'no'">
              {{ authority.authority.publish_unit.name }} ·
              {{ authority.qualification_checks.publish?.eligible ? '有效' : '无有效凭据' }}
            </span>
            <p class="check-reason">{{ authority.qualification_checks.publish?.reason }}</p>
          </div>
          <div class="check-card">
            <span class="check-label">归档资格（当前可办结）</span>
            <span class="badge" :class="authority.qualification_checks.archive?.eligible ? 'ok' : 'no'">
              {{ authority.authority.archive_unit.name }} ·
              {{ authority.qualification_checks.archive?.eligible ? '有效' : '无有效凭据' }}
            </span>
            <p class="check-reason">{{ authority.qualification_checks.archive?.reason }}</p>
          </div>
        </div>

        <h5>已确认发布者台账（历史记录移交后仍可查）</h5>
        <ul class="ledger-list">
          <li v-for="p in authority.confirmed_publishers" :key="`${p.unit_code}-${p.source}-${p.application_no}`">
            <strong>{{ p.unit_name }}</strong>
            <span class="muted">（{{ p.unit_code }}）</span>
            发布人：{{ p.publisher_name || '—' }} · 来源：{{ p.source }}
            <span v-if="p.application_no"> · 申请：{{ p.application_no }}</span>
            · {{ p.confirmed_at }}
          </li>
          <li v-if="!authority.confirmed_publishers.length" class="muted">暂无台账记录</li>
        </ul>

        <h5>仍需确认的在途办理</h5>
        <ul class="ledger-list">
          <li v-for="p in authority.pending_confirmations" :key="p.application_no">
            {{ p.application_no }}：{{ p.unit_name }} 发出，去向「{{ p.route_to }}」——{{ p.waiting_for }}
            <span v-if="p.interrupted" class="badge warn">曾断线</span>
          </li>
          <li v-if="!authority.pending_confirmations.length" class="muted">无在途待确认项</li>
        </ul>

        <h5>冲突记录</h5>
        <ul class="ledger-list">
          <li v-for="c in authority.conflicts" :key="c.id">
            <span class="badge" :class="c.status === '未解决' ? 'danger' : 'ok'">{{ c.status }}</span>
            {{ c.conflict_no }}：{{ c.detail }}
          </li>
          <li v-if="!authority.conflicts.length" class="muted">无冲突记录</li>
        </ul>
        <button class="btn ghost" type="button" @click="authority = null">收起核对面板</button>
      </div>
    </div>

    <!-- ================= 移交记录 ================= -->
    <div v-else-if="activeTab === 'handover'" class="tab-panel" data-testid="panel-handover">
      <form class="analysis-form handover-form" @submit.prevent="submitHandover">
        <label>指定桥梁名称
          <input v-model="hoForm.bridge" data-testid="ho-bridge" placeholder="只处理该桥梁，如 珠江跨海大桥" required />
        </label>
        <label>移交单位（编号或名称）
          <input v-model="hoForm.from_unit" data-testid="ho-from" placeholder="原管养单位，如 A" required />
        </label>
        <label>接收单位（编号或名称）
          <input v-model="hoForm.to_unit" data-testid="ho-to" placeholder="新管养单位，如 B" required />
        </label>
        <label>备注
          <input v-model="hoForm.remark" data-testid="ho-remark" placeholder="可选" />
        </label>
        <button class="btn primary" type="submit" data-testid="ho-submit" :disabled="busy">
          {{ busy ? '登记中…' : '登记移交记录' }}
        </button>
      </form>

      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>移交编号</th>
              <th>指定桥梁</th>
              <th>移交单位 → 接收单位</th>
              <th>状态</th>
              <th>冲突</th>
              <th>登记时间</th>
              <th>核对</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="h in handovers" :key="h.id" :data-testid="`handover-${h.id}`">
              <td>{{ h.handover_no }}</td>
              <td>{{ h.bridges.join('、') }}</td>
              <td>
                {{ h.from_unit_view?.name || h.from_unit }}
                →
                <strong>{{ h.to_unit_view?.name || h.to_unit }}</strong>
              </td>
              <td><span class="badge ok">{{ h.status }}</span></td>
              <td>
                <span v-if="h.conflict_count" class="badge danger">{{ h.conflict_count }}</span>
                <span v-else class="muted">0</span>
              </td>
              <td>{{ h.created_at }}</td>
              <td class="row-actions">
                <button class="link" type="button" :data-testid="`ho-verify-${h.id}`" @click="toggleHandoverVerify(h)">
                  {{ verificationMap[h.id] ? '收起核对' : '核对资格' }}
                </button>
              </td>
            </tr>
            <tr v-if="!handovers.length">
              <td colspan="7" class="empty-state">暂无移交记录</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-for="h in handovers" :key="`v-${h.id}`">
        <div v-if="verificationMap[h.id]" class="detail-panel" :data-testid="`ho-verify-panel-${h.id}`">
          <h4>{{ h.handover_no }} 授权核对</h4>
          <div class="check-grid">
            <div class="check-card">
              <span class="check-label">发布主体（移交方）</span>
              <strong>{{ verificationMap[h.id]?.publish_subject.name }}</strong>
              <p class="check-reason">在途发布申请的发出单位以受理时快照为准，移交后仍可查回。</p>
            </div>
            <div class="check-card">
              <span class="check-label">现有归档权限（接收方）</span>
              <span class="badge" :class="verificationMap[h.id]?.archive_qualification.eligible ? 'ok' : 'no'">
                {{ verificationMap[h.id]?.current_archive_unit.name }} ·
                {{ verificationMap[h.id]?.archive_qualification.eligible ? '归档资格有效' : '无权限' }}
              </span>
              <p class="check-reason">{{ verificationMap[h.id]?.archive_qualification.reason }}</p>
            </div>
            <div class="check-card">
              <span class="check-label">发布资格（接收方）</span>
              <span class="badge" :class="verificationMap[h.id]?.publish_qualification.eligible ? 'ok' : 'no'">
                {{ verificationMap[h.id]?.current_publish_unit.name }} ·
                {{ verificationMap[h.id]?.publish_qualification.eligible ? '发布资格有效' : '无权限' }}
              </span>
              <p class="check-reason">{{ verificationMap[h.id]?.publish_qualification.reason }}</p>
            </div>
          </div>
          <p v-if="verificationMap[h.id]?.open_conflicts.length" class="conflict-hint">
            该移交涉及 {{ verificationMap[h.id]?.open_conflicts.length }} 起未解决冲突，请到「冲突台账」处理。
          </p>
        </div>
      </div>
    </div>

    <!-- ================= 发布申请 ================= -->
    <div v-else-if="activeTab === 'publish'" class="tab-panel" data-testid="panel-publish">
      <form class="analysis-form handover-form" @submit.prevent="submitPublish">
        <label>报告 ID
          <input v-model.number="pubForm.report_id" data-testid="pub-report-id" type="number" placeholder="与报告编号二选一" />
        </label>
        <label>报告编号
          <input v-model="pubForm.report_no" data-testid="pub-report-no" placeholder="如 REPO-001" />
        </label>
        <label>发出单位
          <input v-model="pubForm.unit" data-testid="pub-unit" placeholder="如 A单位" required />
        </label>
        <label>幂等键（断线重试请复用）
          <input v-model="pubForm.idempotency_key" data-testid="pub-key" placeholder="留空则按报告+单位归并在途申请" />
        </label>
        <button class="btn primary" type="submit" data-testid="pub-submit" :disabled="busy">
          {{ busy ? '提交中…' : '发出评估发布' }}
        </button>
      </form>

      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>申请编号</th>
              <th>报告</th>
              <th>发出单位（发布主体）</th>
              <th>状态</th>
              <th>发布回执</th>
              <th>原办理去向</th>
              <th>重试</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="app in applications" :key="app.id" :data-testid="`pub-${app.id}`">
              <td>{{ app.application_no }}</td>
              <td>{{ app.report_no }}<br /><span class="muted">{{ app.bridge }}</span></td>
              <td>{{ app.unit_name }}</td>
              <td>
                <span class="badge" :class="app.status === '已返回' ? 'ok' : 'warn'">{{ app.status }}</span>
                <span v-if="app.interrupted" class="badge danger">断线</span>
              </td>
              <td>{{ app.receipt_no || '—' }}</td>
              <td class="route-cell">{{ app.route_to }}</td>
              <td>{{ app.retry_count }}</td>
              <td class="row-actions">
                <button class="link" type="button" :data-testid="`pub-retry-${app.id}`"
                        @click="retryPublish(app)">断线重试</button>
                <button v-if="app.status !== '已返回'" class="link" type="button"
                        :data-testid="`pub-return-${app.id}`" @click="returnPublish(app)">审核返回</button>
              </td>
            </tr>
            <tr v-if="!applications.length">
              <td colspan="8" class="empty-state">暂无发布申请</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- ================= 冲突台账 ================= -->
    <div v-else class="tab-panel" data-testid="panel-conflict">
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>冲突编号</th>
              <th>报告</th>
              <th>桥梁</th>
              <th>关联移交 / 申请</th>
              <th>说明</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="c in conflicts" :key="c.id" :data-testid="`conflict-${c.id}`">
              <td>{{ c.conflict_no }}</td>
              <td>{{ c.report_no }}</td>
              <td>{{ c.bridge }}</td>
              <td>{{ c.handover_no }}<br /><span class="muted">{{ c.application_no }}</span></td>
              <td class="detail-cell">{{ c.detail }}</td>
              <td><span class="badge" :class="c.status === '未解决' ? 'danger' : 'ok'">{{ c.status }}</span></td>
              <td class="row-actions">
                <button v-if="c.status === '未解决'" class="link" type="button"
                        :data-testid="`conflict-resolve-${c.id}`" @click="resolveConflict(c)">标记解决</button>
                <span v-else class="muted">{{ c.resolved_at }}</span>
              </td>
            </tr>
            <tr v-if="!conflicts.length">
              <td colspan="7" class="empty-state">暂无冲突记录</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <footer class="page-foot">
      <span>移交记录 {{ handovers.length }} 条 · 归档待办 {{ todos.length }} 项 · 发布申请 {{ applications.length }} 份 · 冲突 {{ conflicts.length }} 起</span>
      <span v-if="errorMessage" class="error-text" data-testid="page-error">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import {
  handoverApi,
  type ArchiveTodo,
  type ConflictRecord,
  type HandoverRecord,
  type PublishApplication,
  type ReportAuthority,
} from '@/api/handover'

type TabKey = 'archive' | 'handover' | 'publish' | 'conflict'

const TABS: Array<{ key: TabKey; label: string }> = [
  { key: 'archive', label: '归档待办' },
  { key: 'handover', label: '移交记录' },
  { key: 'publish', label: '发布申请' },
  { key: 'conflict', label: '冲突台账' },
]

const activeTab = ref<TabKey>('archive')
const busy = ref(false)
const message = ref('')
const messageKind = ref<'ok' | 'error'>('ok')
const errorMessage = ref('')

const todos = ref<ArchiveTodo[]>([])
const handovers = ref<HandoverRecord[]>([])
const applications = ref<PublishApplication[]>([])
const conflicts = ref<ConflictRecord[]>([])
const authority = ref<ReportAuthority | null>(null)
const verificationMap = ref<Record<number, HandoverRecord['verification']>>({})

const archiveUnit = ref('')
const archiveBridge = ref('')

const hoForm = reactive({ bridge: '', from_unit: '', to_unit: '', remark: '' })
const pubForm = reactive<{ report_id: number | null; report_no: string; unit: string; idempotency_key: string }>({
  report_id: null,
  report_no: '',
  unit: '',
  idempotency_key: '',
})

function showMessage(text: string, kind: 'ok' | 'error' = 'ok') {
  message.value = text
  messageKind.value = kind
  if (kind === 'error') errorMessage.value = text
  else errorMessage.value = ''
}

function tabCount(key: TabKey): number {
  if (key === 'archive') return todos.value.filter((t) => t.open_conflict_count > 0 || t.pending_confirmations.length).length
  if (key === 'handover') return handovers.value.filter((h) => h.conflict_count > 0).length
  if (key === 'publish') return applications.value.filter((a) => a.status !== '已返回').length
  return conflicts.value.filter((c) => c.status === '未解决').length
}

async function loadTodos() {
  try {
    const result = await handoverApi.listArchiveTodos({
      unit: archiveUnit.value.trim() || undefined,
      bridge: archiveBridge.value.trim() || undefined,
    })
    todos.value = result.items
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '归档待办加载失败', 'error')
  }
}

async function loadHandovers() {
  try {
    const result = await handoverApi.listHandovers()
    handovers.value = result.items
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '移交记录加载失败', 'error')
  }
}

async function loadApplications() {
  try {
    const result = await handoverApi.listPublishRequests()
    applications.value = result.items
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '发布申请加载失败', 'error')
  }
}

async function loadConflicts() {
  try {
    const result = await handoverApi.listConflicts()
    conflicts.value = result.items
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '冲突台账加载失败', 'error')
  }
}

async function loadAll() {
  await Promise.all([loadTodos(), loadHandovers(), loadApplications(), loadConflicts()])
}

function switchTab(key: TabKey) {
  activeTab.value = key
  if (key === 'archive') void loadTodos()
  if (key === 'handover') void loadHandovers()
  if (key === 'publish') void loadApplications()
  if (key === 'conflict') void loadConflicts()
}

function resetArchiveFilter() {
  archiveUnit.value = ''
  archiveBridge.value = ''
  void loadTodos()
}

async function loadAuthority(reportId: number) {
  try {
    const result = await handoverApi.reportAuthority(reportId)
    authority.value = result.authority_view
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '授权核对失败', 'error')
  }
}

async function doArchive(todo: ArchiveTodo) {
  const unit = archiveUnit.value.trim() || todo.current_archive_unit.code
  if (!unit) {
    showMessage('请先在筛选框填写经办人单位，或使用当前可办结单位', 'error')
    return
  }
  busy.value = true
  try {
    await handoverApi.archiveReport(todo.report_id, unit)
    showMessage(`报告 ${todo.报告编号} 已由「${unit}」办结归档`)
    await loadTodos()
    await loadConflicts()
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '归档办结失败', 'error')
  } finally {
    busy.value = false
  }
}

async function submitHandover() {
  if (!hoForm.bridge.trim() || !hoForm.from_unit.trim() || !hoForm.to_unit.trim()) {
    showMessage('请填写指定桥梁、移交单位和接收单位', 'error')
    return
  }
  busy.value = true
  try {
    const result = await handoverApi.registerHandover({
      bridge: hoForm.bridge.trim(),
      from_unit: hoForm.from_unit.trim(),
      to_unit: hoForm.to_unit.trim(),
      remark: hoForm.remark.trim(),
    })
    showMessage(result.handover ? `移交记录 ${result.handover.handover_no} 已登记并生效` : '移交记录已登记')
    hoForm.bridge = ''
    hoForm.from_unit = ''
    hoForm.to_unit = ''
    hoForm.remark = ''
    await loadAll()
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '移交登记失败', 'error')
  } finally {
    busy.value = false
  }
}

async function toggleHandoverVerify(h: HandoverRecord) {
  if (verificationMap.value[h.id]) {
    const next = { ...verificationMap.value }
    delete next[h.id]
    verificationMap.value = next
    return
  }
  try {
    const result = await handoverApi.getHandover(h.id)
    if (result.handover.verification) {
      verificationMap.value = { ...verificationMap.value, [h.id]: result.handover.verification }
    }
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '资格核对失败', 'error')
  }
}

async function submitPublish() {
  if (!pubForm.unit.trim() || (!pubForm.report_id && !pubForm.report_no.trim())) {
    showMessage('请填写发出单位，并提供报告 ID 或报告编号', 'error')
    return
  }
  busy.value = true
  try {
    const body: Record<string, unknown> = { unit: pubForm.unit.trim() }
    if (pubForm.report_id) body.report_id = pubForm.report_id
    if (pubForm.report_no.trim()) body.report_no = pubForm.report_no.trim()
    if (pubForm.idempotency_key.trim()) body.idempotency_key = pubForm.idempotency_key.trim()
    const result = await handoverApi.submitPublish(body)
    showMessage(
      result.replayed
        ? `重试命中 ${result.application.application_no}，原回执 ${result.receipt?.receipt_no ?? result.application.receipt_no} 不变`
        : `发布申请 ${result.application.application_no} 已受理，回执 ${result.application.receipt_no}`,
    )
    pubForm.report_id = null
    pubForm.report_no = ''
    pubForm.idempotency_key = ''
    await loadApplications()
    await loadTodos()
    await loadConflicts()
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '发布申请提交失败', 'error')
  } finally {
    busy.value = false
  }
}

async function retryPublish(app: PublishApplication) {
  try {
    const result = await handoverApi.retryPublish(app.id)
    showMessage(`重试查回 ${result.application.application_no}：${result.application.route_to}，回执 ${result.application.receipt_no}`)
    await loadApplications()
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '重试失败', 'error')
  }
}

async function returnPublish(app: PublishApplication) {
  try {
    const result = await handoverApi.returnPublish(app.id, '前端确认审核结果返回')
    showMessage(`发布申请 ${result.application.application_no} 审核结果已返回`)
    await Promise.all([loadApplications(), loadTodos(), loadConflicts()])
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '审核返回登记失败', 'error')
  }
}

async function resolveConflict(c: ConflictRecord) {
  try {
    await handoverApi.resolveConflict(c.id, '归档员核对后协调解决')
    showMessage(`冲突 ${c.conflict_no} 已解决`)
    await loadConflicts()
    await loadTodos()
    await loadHandovers()
  } catch (e) {
    showMessage(e instanceof Error ? e.message : '冲突解决失败', 'error')
  }
}

onMounted(loadAll)
</script>

<style scoped>
.tabs { display: flex; gap: 8px; flex-wrap: wrap; margin: 8px 0 16px; }
.tab {
  border: 1px solid var(--border); background: #fff; border-radius: 999px;
  padding: 8px 16px; font-size: 13px; cursor: pointer; color: #344e40;
  min-height: auto;
}
.tab.active { background: var(--brand); border-color: var(--brand); color: #fff; font-weight: 700; }
.tab-count {
  display: inline-block; margin-left: 6px; min-width: 18px; padding: 0 5px;
  border-radius: 999px; background: #e6ede7; color: #344e40; font-size: 11px; line-height: 18px;
}
.tab.active .tab-count { background: rgb(255 255 255 / 25%); color: #fff; }
.notice {
  display: flex; align-items: center; gap: 12px; justify-content: space-between;
  border-radius: 8px; padding: 10px 14px; margin-bottom: 12px; font-size: 13px;
  border: 1px solid;
}
.notice.ok { background: #eef7f0; border-color: #bfe0c6; color: #1d5c33; }
.notice.error { background: #fdf0ee; border-color: #f0c4bd; color: #b42318; }
.notice-close { font-size: 12px; }
.badge {
  display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px;
  white-space: nowrap; background: #eef2f0; color: #50665e;
}
.badge.ok { background: #e3f4e8; color: #176b35; }
.badge.no { background: #fdecea; color: #b42318; }
.badge.warn { background: #fdf3e0; color: #9a5b06; }
.badge.danger { background: #fdecea; color: #b42318; font-weight: 700; }
.muted { color: var(--muted); font-size: 12px; }
.detail-panel {
  background: #fff; border: 1px solid var(--border); border-radius: 10px;
  padding: 16px; margin: 14px 0;
}
.detail-panel h4 { margin: 0 0 12px; font-size: 15px; }
.detail-panel h5 { margin: 14px 0 6px; font-size: 13px; color: #344e40; }
.check-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 10px; }
.check-card { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; background: #fafcfb; }
.check-label { display: block; font-size: 12px; color: var(--muted); margin-bottom: 6px; }
.check-reason { margin: 6px 0 0; font-size: 12px; color: #50665e; line-height: 1.6; }
.ledger-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.ledger-list li { font-size: 13px; line-height: 1.6; background: #f6f9f7; border-radius: 6px; padding: 6px 10px; }
.conflict-hint { color: #9a5b06; font-size: 13px; margin: 10px 0 0; }
.route-cell, .detail-cell { max-width: 260px; white-space: normal; word-break: break-all; }
.handover-form { align-items: flex-end; }
.handover-form label { min-width: 180px; flex: 1; }
@media (max-width: 720px) {
  .handover-form label { min-width: 0; width: 100%; }
}
</style>
