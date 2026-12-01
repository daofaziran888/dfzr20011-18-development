<template>
  <section class="mp-page" data-testid="mp-page">
    <header class="page-head mp-head">
      <div>
        <h2>移动查验包</h2>
        <p class="page-desc">
          现场换班时把已签收污染案件的整改单、办理回执与已核照片打包发给接手人；
          证据文件按案件ID成套归集，同号码另案图自动排除，出具后迟到的补图不改清单。
        </p>
      </div>
      <div class="page-actions">
        <span v-if="!online" class="offline-badge" data-testid="offline-indicator">离线模式 · 可打开已取材料</span>
        <span v-else class="mp-online-badge" data-testid="mp-online">在线</span>
      </div>
    </header>

    <div class="mp-grid">
      <!-- 左：操作与案件 -->
      <div class="mp-col">
        <section class="mp-card" data-testid="mp-case-card">
          <h3>1. 选择本次换班案件</h3>
          <label class="mp-field">
            <span>污染案件（已签收）</span>
            <select v-model="caseRef" data-testid="mp-case-select">
              <option v-for="row in cases" :key="String(row.id)" :value="String(row.id)">
                #{{ row.id }}｜{{ row['登记编号'] }}｜{{ String(row['事件描述'] ?? '').slice(0, 28) }}
                {{ row['签收人'] ? `（签收人：${row['签收人']}）` : '' }}
              </option>
            </select>
          </label>
          <div class="mp-case-meta" v-if="selectedCase">
            <span>位置：{{ selectedCase['发现位置'] ?? '—' }}</span>
            <span>签收人：<strong data-testid="mp-case-signer">{{ selectedCase['签收人'] || selectedCase['负责人'] || '—' }}</strong></span>
            <span v-if="selectedCase['签收时间']">签收时间：{{ selectedCase['签收时间'] }}</span>
          </div>

          <h3 class="mp-step">2. 出具并下载完整证据文件</h3>
          <div class="mp-btn-row">
            <button class="btn primary" type="button" data-testid="mp-build" :disabled="building || downloading || !caseRef" @click="buildAndDownload">
              {{ building ? '正在出具冻结清单…' : downloading ? '正在下载查验包…' : '生成查验包并下载（ZIP）' }}
            </button>
            <button class="btn" type="button" data-testid="mp-download-zip" :disabled="!pack || downloading" @click="downloadZip">
              重新下载 ZIP
            </button>
            <button class="btn ghost" type="button" data-testid="mp-download-json" :disabled="!pack" @click="downloadJson">
              下载清单 JSON
            </button>
          </div>
          <div v-if="downloading || progress.ratio > 0" class="mp-progress" data-testid="mp-download-progress" :data-percent="Math.round(progress.ratio * 100)">
            <div class="mp-progress-bar" :style="{ width: `${Math.round(progress.ratio * 100)}%` }" />
            <span class="mp-progress-text">
              {{ downloading ? '下载中…' : '下载完成' }}
              {{ progress.total ? `${progress.loaded}/${progress.total} 字节` : '' }}
              （{{ Math.round(progress.ratio * 100) }}%）
            </span>
          </div>
          <p class="mp-hint">ZIP 为单个完整文件，内含离线查验书（HTML）、整改单、办理回执、证据影像与校验和，断网可打开。</p>

          <h3 class="mp-step">3. 演练：下载期间迟到补交整改后照片</h3>
          <label class="mp-field">
            <span>补交照片说明</span>
            <input v-model="lateDescription" data-testid="mp-late-desc" placeholder="整改后照片：排污口复测合格" />
          </label>
          <label class="mp-check">
            <input type="checkbox" v-model="latePendingSync" data-testid="mp-late-pending" />
            <span>补交后保持「证据未同步 / 待核」状态（用于等待分支演练）</span>
          </label>
          <div class="mp-btn-row">
            <button class="btn" type="button" data-testid="mp-late-photo" :disabled="lateSubmitting || !caseRef" @click="submitLate">
              {{ lateSubmitting ? '补交请求送达中…' : '现场迟到补交整改后照片' }}
            </button>
          </div>
          <p v-if="lateResult" class="mp-late-result" data-testid="mp-late-result">
            ✅ {{ lateResult.message }}
            <br />补交照片：<code>{{ lateResult.photo['登记编号'] }}</code>；补验待办：<code>{{ lateResult.todo['待办编号'] }}</code>
            <template v-if="pack">｜本次清单仍为 <strong>{{ pack.material_count }}</strong> 份，未被修改</template>
          </p>
          <p v-if="errorMessage" class="error-text" role="alert" data-testid="mp-page-error">{{ errorMessage }}</p>
        </section>

        <section class="mp-card" data-testid="mp-offline-card">
          <h3>4. 断网打开已取的完整材料</h3>
          <div class="mp-btn-row">
            <button class="btn primary" type="button" data-testid="mp-open-offline" @click="openOfflineReader">
              打开本机缓存材料（无需网络）
            </button>
          </div>
          <div v-if="offlinePack" class="mp-offline-reader" data-testid="mp-offline-reader">
            <div class="mp-offline-bar">
              <span class="mp-cache-badge">离线缓存 · 成套材料</span>
              <span data-testid="mp-hash-check" :class="hashOk === true ? 'srp-ok' : hashOk === false ? 'srp-bad' : ''">
                {{ hashOk === null ? '正在校验清单哈希…' : hashOk ? '清单哈希校验一致，材料成套' : '清单哈希不一致，请重新下载' }}
              </span>
            </div>
            <p class="mp-mono">{{ offlinePack.manifest.package_id }}</p>
            <p>案件编号：<strong data-testid="mp-offline-case-no">{{ offlinePack.manifest.case.case_no }}</strong>
              ｜签收人：<strong>{{ offlinePack.manifest.case_signer }}</strong>
              ｜出具时间：{{ offlinePack.manifest.issued_at }}</p>
            <div class="mp-evidence-grid">
              <article v-for="m in offlinePack.manifest.materials" :key="`off-${m.kind}-${m.id}`" class="mp-evidence-card" :data-testid="`mp-offline-material-${m.code}`">
                <img v-if="m.kind === 'evidence_photo'" :src="evidenceDataUri(m)" :alt="m.code" />
                <div class="mp-evidence-body">
                  <span class="mp-kind-tag">{{ m.kind_label }}</span>
                  <strong>{{ m.code }}</strong>
                  <p>{{ m.title || '—' }}</p>
                  <small>状态：{{ m.status || '—' }}{{ m.verify_state ? ` / ${m.verify_state}` : '' }}｜{{ m.signer || '—' }}</small>
                </div>
              </article>
            </div>
          </div>
          <p v-else class="mp-hint">尚未载入缓存：先在上方生成并下载查验包，或在本机浏览器中打开过本页缓存。</p>
        </section>
      </div>

      <!-- 右：冻结清单 + 整改督办复核 -->
      <div class="mp-col mp-col-wide">
        <section class="mp-card" v-if="pack" data-testid="mp-manifest">
          <header class="mp-manifest-head">
            <h3>出具时清单（冻结快照）</h3>
            <span class="mp-frozen" data-testid="mp-frozen-note">🔒 后补照片不修改本清单</span>
          </header>
          <dl class="mp-manifest-meta">
            <div><dt>查验包编号</dt><dd class="mp-mono" data-testid="mp-package-id">{{ pack.package_id }}</dd></div>
            <div><dt>实际采用案件编号</dt><dd data-testid="mp-case-no"><strong>{{ pack.case.case_no }}</strong>（ID {{ pack.case.case_id }}）</dd></div>
            <div><dt>签收人</dt><dd data-testid="mp-signer">{{ pack.case_signer || '—' }}</dd></div>
            <div><dt>出具时间</dt><dd data-testid="mp-issued-at">{{ pack.issued_at }}</dd></div>
            <div><dt>交班 → 接手</dt><dd>{{ pack.shift.from_person }} → {{ pack.shift.to_person }}</dd></div>
            <div><dt>清单哈希</dt><dd class="mp-mono mp-hash">{{ pack.manifest_sha256 }}</dd></div>
          </dl>

          <div class="mp-table-scroll">
            <table class="data-table">
              <thead><tr><th>类别</th><th>编号</th><th>材料名称</th><th>状态/核验</th><th>签收/负责人</th><th>哈希</th></tr></thead>
              <tbody>
                <tr v-for="m in pack.materials" :key="`${m.kind}-${m.id}`" :data-testid="`mp-material-${m.code}`">
                  <td><span class="mp-kind-tag">{{ m.kind_label }}</span></td>
                  <td class="mp-mono">{{ m.code }}</td>
                  <td>{{ m.title || '—' }}</td>
                  <td>{{ m.status || '—' }}{{ m.verify_state ? ` / ${m.verify_state}` : '' }}</td>
                  <td>{{ m.signer || '—' }}</td>
                  <td class="mp-mono mp-hash">{{ m.sha256.slice(0, 12) }}…</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-if="pack.excluded_materials.length" class="mp-excluded" data-testid="mp-excluded">
            <h4>同号码 / 未核候选排除留痕</h4>
            <ul>
              <li v-for="e in pack.excluded_materials" :key="`${e.module}-${e.id}`" :data-testid="`mp-excluded-${e.code}`">
                <code>{{ e.code }}</code>：{{ e.reason_label }} —— {{ e.message }}
              </li>
            </ul>
          </div>
          <p class="mp-scope">{{ pack.scope_rule }}</p>
        </section>

        <section class="mp-card" v-else data-testid="mp-manifest-placeholder">
          <h3>出具时清单</h3>
          <p class="mp-hint">选择案件并生成查验包后，这里会展示出具时点的完整材料清单、签收人与哈希；迟到补交不会改动它。</p>
        </section>

        <ShiftReviewPanel :key="reviewPanelKey" :preset-package-id="pack?.package_id || ''" reviewer-name="王河长" />

        <section v-if="casePending.length" class="mp-card" data-testid="mp-case-pending">
          <h3>本案仍待核材料</h3>
          <ul>
            <li v-for="m in casePending" :key="m.code"><code>{{ m.code }}</code> {{ m.title }}（{{ m.sync_state }} / {{ m.verify_state || m.status }}）</li>
          </ul>
        </section>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'

import { listEntries } from '@/api/backend-service'
import {
  buildMobilePack,
  downloadMobilePackFile,
  submitLatePhoto,
  type PackManifest,
  type PackMaterial,
} from '@/api/mobile-pack'
import { cachePack, getCachedPack, verifyManifestHash, type CachedPack } from '@/utils/mobile-pack-cache'
import { isOnline } from '@/utils/offline-queue'
import ShiftReviewPanel from '@/components/ShiftReviewPanel.vue'
import type { EntryRow } from '@/data/types'

const cases = ref<EntryRow[]>([])
const caseRef = ref('5')
const pack = ref<PackManifest | null>(null)
const offlinePack = ref<CachedPack | null>(null)
const hashOk = ref<boolean | null>(null)
const online = ref(isOnline())
const building = ref(false)
const downloading = ref(false)
const lateSubmitting = ref(false)
const lateDescription = ref('整改后照片：排污口复测合格，岸坡无新污染')
const latePendingSync = ref(false)
const lateResult = ref<{ message: string; photo: Record<string, unknown>; todo: Record<string, unknown> } | null>(null)
const errorMessage = ref('')
const reviewPanelKey = ref(0)
const progress = ref({ loaded: 0, total: 0, ratio: 0 })
const casePending = ref<Array<{ code: string; title: string; sync_state: string; verify_state: string; status: string }>>([])

const selectedCase = computed(() => cases.value.find((row) => String(row.id) === caseRef.value) || null)

let networkTimer: ReturnType<typeof setInterval> | null = null

function refreshOnline() {
  online.value = isOnline()
}

async function loadCases() {
  try {
    const payload = await listEntries('pollution')
    cases.value = payload.items
    if (!cases.value.some((row) => String(row.id) === caseRef.value) && cases.value.length) {
      caseRef.value = String(cases.value[0].id)
    }
  } catch (cause) {
    errorMessage.value = cause instanceof Error ? cause.message : '案件列表读取失败'
  }
}

async function buildAndDownload() {
  errorMessage.value = ''
  lateResult.value = null
  building.value = true
  try {
    const manifest = await buildMobilePack(caseRef.value, {
      issuedBy: selectedCase.value?.['负责人'] ? String(selectedCase.value['负责人']) : '赵巡护',
      receiver: '王河长',
      shiftFrom: selectedCase.value?.['负责人'] ? String(selectedCase.value['负责人']) : '赵巡护',
      shiftTo: '王河长',
    })
    pack.value = manifest
    cachePack(manifest)
    reviewPanelKey.value += 1
    building.value = false
    await downloadZip()
  } catch (cause) {
    building.value = false
    errorMessage.value = cause instanceof Error ? cause.message : '查验包生成失败'
  }
}

async function downloadZip() {
  if (!pack.value) return
  downloading.value = true
  progress.value = { loaded: 0, total: 0, ratio: 0 }
  try {
    await downloadMobilePackFile(pack.value.package_id, 'zip', (p) => {
      progress.value = p
    })
  } catch (cause) {
    errorMessage.value = cause instanceof Error ? cause.message : '下载失败'
  } finally {
    downloading.value = false
  }
}

async function downloadJson() {
  if (!pack.value) return
  try {
    await downloadMobilePackFile(pack.value.package_id, 'json')
  } catch (cause) {
    errorMessage.value = cause instanceof Error ? cause.message : 'JSON 下载失败'
  }
}

async function submitLate() {
  if (!caseRef.value) return
  lateSubmitting.value = true
  errorMessage.value = ''
  try {
    const result = await submitLatePhoto(caseRef.value, {
      description: lateDescription.value,
      packageId: pack.value?.package_id,
      syncState: latePendingSync.value ? 'pending' : 'synced',
      photographer: '赵巡护',
    })
    lateResult.value = result as unknown as typeof lateResult.value
  } catch (cause) {
    errorMessage.value = cause instanceof Error ? cause.message : '补交失败'
  } finally {
    lateSubmitting.value = false
  }
}

async function openOfflineReader() {
  const cached = getCachedPack(pack.value?.package_id) || getCachedPack()
  if (!cached) {
    errorMessage.value = '本机还没有已取的查验包缓存，请先生成并下载'
    return
  }
  offlinePack.value = cached
  hashOk.value = null
  hashOk.value = await verifyManifestHash(cached.manifest)
}

/** 客户端生成证据影像卡（与 ZIP 内 SVG 同款确定性配色，离线可渲染）。 */
function evidenceDataUri(material: PackMaterial): string {
  const r = material.record
  let hash = 0
  const seed = `${material.code}-${material.id}`
  for (let i = 0; i < seed.length; i += 1) hash = (hash * 31 + seed.charCodeAt(i)) >>> 0
  const hue = hash % 360
  const esc = (value: unknown) =>
    String(value ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
  const lines: Array<[string, string]> = [
    ['案件编号', String(r['案件编号'] ?? '')],
    ['照片编号', material.code],
    ['拍摄位置', String(r['拍摄位置'] ?? '')],
    ['拍摄时间', String(r['拍摄时间'] ?? '')],
    ['图片描述', material.title],
    ['拍摄人', String(r['负责人'] ?? '')],
    ['核验状态', material.verify_state || material.status],
  ]
  const textRows = lines
    .map(([label, value], index) => {
      const y = 170 + index * 46
      return `<text x="64" y="${y}" font-size="20" fill="#50665e">${esc(label)}：</text><text x="180" y="${y}" font-size="21" fill="#1f2937">${esc(value.slice(0, 26))}</text>`
    })
    .join('')
  const stamp = material.verified ? '已核' : '待核'
  const stampColor = material.verified ? '#175849' : '#b45309'
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="860" height="520" viewBox="0 0 860 520" font-family="PingFang SC, Microsoft YaHei, sans-serif">
<rect width="860" height="520" fill="#eef3ef"/>
<rect width="860" height="80" fill="hsl(${hue},32%,38%)"/>
<text x="36" y="52" font-size="30" fill="#fff" font-weight="700">现场证据照片 · 移动查验包固化件</text>
<rect x="36" y="108" width="788" height="330" rx="10" fill="#fff" stroke="#cfdbd5" stroke-width="2"/>
${textRows}
<g transform="translate(660,440) rotate(-12)"><rect width="150" height="72" rx="8" fill="none" stroke="${stampColor}" stroke-width="5"/><text x="75" y="50" font-size="38" fill="${stampColor}" text-anchor="middle" font-weight="700">${stamp}</text></g>
</svg>`
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
}

onMounted(() => {
  void loadCases()
  refreshOnline()
  networkTimer = setInterval(refreshOnline, 2000)
  window.addEventListener('online', refreshOnline)
  window.addEventListener('offline', refreshOnline)
  // 若本机已有最近缓存，直接就绪离线阅读入口
  const cached = getCachedPack()
  if (cached) {
    pack.value = cached.manifest
  }
})

onUnmounted(() => {
  if (networkTimer) clearInterval(networkTimer)
  window.removeEventListener('online', refreshOnline)
  window.removeEventListener('offline', refreshOnline)
})
</script>

<style scoped>
.mp-page { max-width: 1280px; margin: 0 auto; }
.mp-head { margin-bottom: 14px; }
.mp-online-badge { background: #e7f3ee; color: #175849; border: 1px solid #b9d8cc; border-radius: 999px; padding: 3px 12px; font-size: 12px; }
.offline-badge { background: #b42318; color: #fff; border-radius: 999px; padding: 3px 12px; font-size: 12px; }
.mp-grid { display: grid; grid-template-columns: minmax(320px, 420px) 1fr; gap: 16px; align-items: start; }
.mp-col { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.mp-col-wide { min-width: 0; }
.mp-card { background: #fff; border: 1px solid var(--border, #cfdbd5); border-radius: 12px; padding: 16px 18px; }
.mp-card h3 { margin: 0 0 10px; font-size: 15px; color: var(--brand, #175849); }
.mp-step { margin-top: 18px !important; }
.mp-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted, #50665e); margin-bottom: 8px; }
.mp-field input, .mp-field select { border: 1px solid var(--border, #cfdbd5); border-radius: 6px; padding: 8px; font-size: 13px; background: #fff; color: #1f2937; width: 100%; }
.mp-case-meta { display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: 12px; color: #334155; background: #f6f9f7; border-radius: 8px; padding: 8px 10px; margin-top: 6px; }
.mp-btn-row { display: flex; flex-wrap: wrap; gap: 8px; }
.mp-hint { font-size: 12px; color: var(--muted, #50665e); line-height: 1.7; margin: 8px 0 0; }
.mp-check { display: flex; gap: 8px; align-items: flex-start; font-size: 12px; color: #334155; margin: 8px 0; line-height: 1.6; }
.mp-check input { margin-top: 2px; }
.mp-progress { margin-top: 10px; position: relative; height: 26px; background: #eef2ef; border-radius: 6px; overflow: hidden; }
.mp-progress-bar { height: 100%; background: linear-gradient(90deg, #2c7a63, #175849); transition: width 0.2s; }
.mp-progress-text { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; font-size: 11px; color: #1f2937; }
.mp-late-result { background: #e7f3ee; border: 1px solid #b9d8cc; color: #14532d; border-radius: 8px; padding: 10px 12px; font-size: 12px; line-height: 1.8; margin: 10px 0 0; }
.mp-late-result code { background: #fff; padding: 1px 6px; border-radius: 4px; }
.mp-manifest-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
.mp-frozen { font-size: 12px; color: #7c5a17; background: #fff8ec; border: 1px solid #ecd9ae; border-radius: 999px; padding: 3px 10px; }
.mp-manifest-meta { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px 16px; margin: 12px 0; }
.mp-manifest-meta dt { font-size: 12px; color: var(--muted, #50665e); }
.mp-manifest-meta dd { margin: 2px 0 0; font-size: 13px; }
.mp-mono { font-family: monospace; font-size: 12px; word-break: break-all; }
.mp-hash { color: var(--muted, #50665e); }
.mp-table-scroll { overflow-x: auto; }
.mp-kind-tag { display: inline-block; background: #e7f3ee; color: #175849; border-radius: 6px; padding: 1px 8px; font-size: 12px; white-space: nowrap; }
.mp-excluded { margin-top: 12px; background: #fafbfc; border: 1px dashed var(--border, #cfdbd5); border-radius: 8px; padding: 10px 12px; }
.mp-excluded h4 { margin: 0 0 6px; font-size: 13px; }
.mp-excluded ul { margin: 0; padding-left: 18px; font-size: 12px; line-height: 1.9; color: #5b4a1f; }
.mp-scope { font-size: 12px; color: var(--muted, #50665e); line-height: 1.7; margin: 10px 0 0; }
.mp-offline-reader { margin-top: 12px; border-top: 1px dashed var(--border, #cfdbd5); padding-top: 12px; }
.mp-offline-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between; font-size: 12px; margin-bottom: 8px; }
.mp-cache-badge { background: #101828; color: #fff; border-radius: 999px; padding: 2px 10px; }
.srp-ok { color: #175849; font-weight: 600; }
.srp-bad { color: #b42318; font-weight: 600; }
.mp-evidence-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px; margin-top: 10px; }
.mp-evidence-card { border: 1px solid var(--border, #cfdbd5); border-radius: 10px; overflow: hidden; background: #fafcfb; }
.mp-evidence-card img { display: block; width: 100%; height: auto; background: #eef3ef; }
.mp-evidence-body { padding: 8px 10px; display: flex; flex-direction: column; gap: 4px; font-size: 12px; }
.mp-evidence-body p { margin: 0; line-height: 1.5; }
.mp-evidence-body small { color: var(--muted, #50665e); }
@media (max-width: 960px) {
  .mp-grid { grid-template-columns: 1fr; }
}
</style>
