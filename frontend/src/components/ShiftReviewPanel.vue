<template>
  <section class="srp-card" data-testid="shift-review-panel">
    <header class="srp-head">
      <div>
        <h3>移动查验包 · 换班复核</h3>
        <p class="srp-desc">整改督办消费手机端导出的移动查验包办理换班复核；迟到证据按「等待同步」或「补验待办」分流。</p>
      </div>
      <div class="srp-head-actions">
        <RouterLink to="/mobile-pack" class="btn srp-link-btn" data-testid="srp-goto-mobile-pack">去生成/下载移动查验包</RouterLink>
        <span v-if="!online" class="offline-badge" data-testid="srp-offline">离线模式</span>
      </div>
    </header>

    <form class="srp-form" @submit.prevent="submitReview">
      <label class="srp-field">
        <span>本次采用的查验包</span>
        <select v-model="packageId" data-testid="srp-package-select">
          <option value="" disabled>请选择已出具的查验包</option>
          <option v-for="item in packageOptions" :key="item.package_id" :value="item.package_id">
            {{ item.package_id }}（{{ item.case_no }} · {{ item.material_count }}份 · {{ item.issued_at }}）
          </option>
        </select>
      </label>
      <label class="srp-field srp-field-narrow">
        <span>复核人（接手人）</span>
        <input v-model="reviewer" data-testid="srp-reviewer" placeholder="王河长" />
      </label>
      <label class="srp-field srp-field-wide">
        <span>复核备注</span>
        <input v-model="note" data-testid="srp-note" placeholder="河岸现场按已下载材料验收" />
      </label>
      <button class="btn primary" type="submit" data-testid="srp-submit" :disabled="submitting || !packageId">
        {{ submitting ? '提交中…' : '提交换班复核' }}
      </button>
    </form>

    <p v-if="error" class="error-text" role="alert" data-testid="srp-error">{{ error }}</p>

    <div v-if="result" class="srp-result" :data-decision="result.decision" data-testid="srp-result">
      <div class="srp-banner" :class="`srp-banner-${result.decision}`" data-testid="srp-decision">
        <strong>{{ result.decision_label }}</strong>
        <span>{{ result.message }}</span>
      </div>

      <dl class="srp-meta">
        <div>
          <dt>实际采用案件编号</dt>
          <dd data-testid="srp-adopted-case-no"><strong>{{ result.adopted_case_no }}</strong>（案件ID {{ result.adopted_case_id }}）</dd>
        </div>
        <div>
          <dt>采用整改单</dt>
          <dd data-testid="srp-rectify-no">{{ result.rectify_no || '—' }}</dd>
        </div>
        <div>
          <dt>查验包编号</dt>
          <dd class="srp-mono">{{ result.package_id }}</dd>
        </div>
        <div>
          <dt>成套一致性</dt>
          <dd :class="result.package_consistent ? 'srp-ok' : 'srp-bad'" data-testid="srp-consistent">
            {{ result.package_consistent ? '清单材料一致' : '存在变化/缺失' }}
          </dd>
        </div>
      </dl>

      <div v-if="result.pending_materials.length" class="srp-pending" data-testid="srp-pending-list">
        <h4>仍待核 / 未同步材料（{{ result.pending_materials.length }}）</h4>
        <ul>
          <li v-for="item in result.pending_materials" :key="item.code" :data-testid="`srp-pending-${item.code}`">
            <span class="srp-code">{{ item.code }}</span>
            <span>{{ item.title || item.kind_label }}</span>
            <span class="srp-tag" :class="item.sync_state === '待同步' ? 'tag-wait' : 'tag-todo'">
              {{ item.sync_state === '待同步' ? '待同步' : '已到达·待核' }}
            </span>
          </li>
        </ul>
      </div>

      <div class="srp-routing" data-testid="srp-routing">
        <template v-if="result.routing.action === 'wait'">
          <p>路由建议：<strong>等待</strong>迟到证据同步后再核验，本次换班复核按已下载查验包办理。</p>
        </template>
        <template v-else-if="result.routing.action === 'supplement_todo'">
          <p>路由建议：迟到证据走<strong>另一条待办（补验）</strong>，不修改已交付清单。</p>
          <p v-if="result.routing.todo_codes.length">
            补验待办：
            <RouterLink v-for="code in result.routing.todo_codes" :key="code" to="/inspection_todo" class="link" :data-testid="`srp-todo-${code}`">{{ code }}</RouterLink>
          </p>
          <button
            v-if="result.routing.todo_codes.length"
            class="btn"
            type="button"
            data-testid="srp-verify-todo"
            :disabled="verifying"
            @click="completeSupplement(result.routing.todo_codes[0])"
          >
            {{ verifying ? '补验提交中…' : '在本页完成补验并重新复核' }}
          </button>
        </template>
        <template v-else>
          <p>路由建议：无待核迟到证据，换班复核闭环。</p>
        </template>
      </div>

      <details class="srp-checks">
        <summary>查验包材料逐项核对（{{ result.material_checks.length }} 份）</summary>
        <table class="data-table">
          <thead><tr><th>类别</th><th>编号</th><th>清单状态</th><th>当前状态</th><th>核对结果</th></tr></thead>
          <tbody>
            <tr v-for="check in result.material_checks" :key="check.code">
              <td>{{ check.kind_label }}</td>
              <td>{{ check.code }}</td>
              <td>{{ check.package_status }}</td>
              <td>{{ check.current_status || '—' }}</td>
              <td :class="check.material_state === '一致' ? 'srp-ok' : 'srp-bad'">{{ check.material_state }}</td>
            </tr>
          </tbody>
        </table>
      </details>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import {
  listMobilePackages,
  submitShiftReview,
  verifySupplementTodo,
  type PackageSummary,
  type ShiftReviewResult,
} from '@/api/mobile-pack'
import { getCachedPack, listCachedPacks } from '@/utils/mobile-pack-cache'
import { isOnline } from '@/utils/offline-queue'

const props = withDefaults(defineProps<{ presetPackageId?: string; reviewerName?: string }>(), {
  presetPackageId: '',
  reviewerName: '王河长',
})

const packageId = ref(props.presetPackageId || '')
const reviewer = ref(props.reviewerName)
const note = ref('')
const submitting = ref(false)
const verifying = ref(false)
const result = ref<ShiftReviewResult | null>(null)
const error = ref('')
const online = ref(isOnline())
const serverPackages = ref<PackageSummary[]>([])
const cachedIds = ref<string[]>([])

const packageOptions = computed<Array<{ package_id: string; case_no: string; material_count: number; issued_at: string }>>(() => {
  const seen = new Set<string>()
  const options: Array<{ package_id: string; case_no: string; material_count: number; issued_at: string }> = []
  for (const item of serverPackages.value) {
    if (seen.has(item.package_id)) continue
    seen.add(item.package_id)
    options.push({ package_id: item.package_id, case_no: item.case_no, material_count: item.material_count, issued_at: item.issued_at })
  }
  for (const cached of listCachedPacks()) {
    const pid = cached.manifest.package_id
    if (seen.has(pid)) continue
    seen.add(pid)
    options.push({
      package_id: pid,
      case_no: cached.manifest.case.case_no,
      material_count: cached.manifest.material_count,
      issued_at: cached.manifest.issued_at,
    })
  }
  return options
})

let timer: ReturnType<typeof setInterval> | null = null

async function refreshOptions() {
  online.value = isOnline()
  cachedIds.value = listCachedPacks().map((entry) => entry.manifest.package_id)
  if (online.value) {
    try {
      serverPackages.value = await listMobilePackages()
    } catch {
      serverPackages.value = []
    }
  }
  if (!packageId.value) {
    const preset = props.presetPackageId
    const latest = getCachedPack()
    packageId.value = preset || latest?.manifest.package_id || ''
  }
}

async function submitReview() {
  if (!packageId.value) return
  submitting.value = true
  error.value = ''
  try {
    result.value = await submitShiftReview({ packageId: packageId.value, reviewer: reviewer.value, note: note.value })
  } catch (cause) {
    result.value = null
    error.value = cause instanceof Error ? cause.message : '换班复核提交失败'
  } finally {
    submitting.value = false
  }
}

async function completeSupplement(todoCode: string) {
  verifying.value = true
  error.value = ''
  try {
    await verifySupplementTodo(todoCode, reviewer.value, '河岸现场补验合格')
    await submitReview()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '补验失败'
  } finally {
    verifying.value = false
  }
}

onMounted(() => {
  void refreshOptions()
  timer = setInterval(() => {
    online.value = isOnline()
  }, 3000)
})

onUnmounted(() => {
  if (timer) clearInterval(timer)
})

// 父组件（移动查验页）出具新包后可通过 v-model 之外的方式同步：监听 preset 变化
defineExpose({ refreshOptions })
</script>

<style scoped>
.srp-card {
  background: #fff;
  border: 1px solid var(--border, #cfdbd5);
  border-radius: 12px;
  padding: 16px 18px;
  margin: 12px 0;
}
.srp-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.srp-head-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
.srp-link-btn { text-decoration: none; font-size: 12px; white-space: nowrap; }
.srp-head h3 { margin: 0; font-size: 16px; color: var(--brand, #175849); }
.srp-desc { margin: 4px 0 0; font-size: 12px; color: var(--muted, #50665e); line-height: 1.6; }
.srp-form { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end; margin: 14px 0 6px; }
.srp-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted, #50665e); flex: 1 1 260px; }
.srp-field-narrow { flex: 0 1 140px; }
.srp-field-wide { flex: 2 1 220px; }
.srp-field input, .srp-field select { border: 1px solid var(--border, #cfdbd5); border-radius: 6px; padding: 8px; font-size: 13px; background: #fff; color: #1f2937; }
.srp-result { margin-top: 14px; border-top: 1px dashed var(--border, #cfdbd5); padding-top: 12px; }
.srp-banner { border-radius: 10px; padding: 12px 14px; display: flex; flex-direction: column; gap: 4px; font-size: 13px; line-height: 1.6; }
.srp-banner strong { font-size: 15px; }
.srp-banner-review_passed { background: #e7f3ee; border: 1px solid #b9d8cc; color: #14532d; }
.srp-banner-waiting_sync { background: #fff8ec; border: 1px solid #ecd9ae; color: #7c5a17; }
.srp-banner-routed_supplement { background: #eef4ff; border: 1px solid #c7d8f5; color: #1e3a8a; }
.srp-meta { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; margin: 12px 0; }
.srp-meta dt { font-size: 12px; color: var(--muted, #50665e); }
.srp-meta dd { margin: 2px 0 0; font-size: 13px; }
.srp-mono { font-family: monospace; font-size: 12px; word-break: break-all; }
.srp-ok { color: #175849; font-weight: 600; }
.srp-bad { color: #b42318; font-weight: 600; }
.srp-pending h4 { margin: 8px 0; font-size: 14px; }
.srp-pending ul { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.srp-pending li { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; background: #fafbfc; border: 1px solid var(--border, #cfdbd5); border-radius: 8px; padding: 8px 10px; font-size: 13px; }
.srp-code { font-family: monospace; font-weight: 700; color: #175849; }
.srp-tag { margin-left: auto; border-radius: 999px; padding: 2px 10px; font-size: 12px; }
.tag-wait { background: #fdecc8; color: #7c5a17; }
.tag-todo { background: #dbe7fe; color: #1e3a8a; }
.srp-routing { margin-top: 12px; font-size: 13px; line-height: 1.8; }
.srp-checks { margin-top: 10px; }
.srp-checks summary { cursor: pointer; font-size: 13px; color: var(--brand, #175849); }
.offline-badge { background: #b42318; color: #fff; border-radius: 999px; padding: 3px 10px; font-size: 12px; white-space: nowrap; }
</style>
