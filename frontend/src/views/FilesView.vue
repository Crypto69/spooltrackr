<script setup>
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { useStore } from '../store'
import { api, fmtDate } from '../api'
import FileCard from '../components/FileCard.vue'
import FileDetail from '../components/FileDetail.vue'
import Modal from '../components/Modal.vue'

const LIMIT = 60
const PHASES = { walk: 'walking', check: 'checking', hash: 'hashing', render: 'rendering', upload: 'uploading', finish: 'finishing' }

const store = useStore()
const status = ref(null)
const q = ref('')
const kind = ref('')
const addedAfter = ref('')
const showMissing = ref(false)
const sort = ref('-date_added')
const items = ref([])
const total = ref(0)
const offset = ref(0)
const loading = ref(false)
const open = ref(null)
const sentinel = ref(null)

// ---- status / head ----
async function loadStatus() {
  try {
    status.value = await api.get('/api/library/status')
    // /status is the truth: if nothing is running, drop a progress event left behind by a CLI that died
    if (!status.value.running && store.libraryScan && store.libraryScan.type !== 'finished') store.libraryScan = { type: 'finished', scan_id: store.libraryScan.scan_id, status: 'stale' }
  } catch (e) { store.toast(e.message, 'error') }
}
const counts = computed(() => status.value?.counts || {})
const neverScanned = computed(() => status.value && !status.value.last && !status.value.running && counts.value.files === 0)
const scanCmd = computed(() => `spoolscan scan --server ${window.location.protocol}//${window.location.host}`)

// Live progress: prefer the SSE payload, fall back to the running scan from /status.
const scan = computed(() => {
  const ev = store.libraryScan
  if (ev?.type === 'finished') return null
  const r = status.value?.running
  if (ev?.type === 'progress') return ev
  if (ev?.type === 'started') return r && r.id === ev.scan_id ? { type: 'progress', ...r } : { ...ev, phase: 'walk' }
  return r ? { type: 'progress', ...r } : null
})
const scanText = computed(() => {
  const s = scan.value
  if (!s) return ''
  const bits = [`Scanning ${s.done || 0}/${s.total || 0}`]
  const phase = PHASES[s.phase] || s.phase
  if (phase) bits.push(s.current ? `${phase} ${s.current}` : phase)
  return bits.join(' · ')
})
const scanPct = computed(() => scan.value?.total ? Math.min(100, Math.round((scan.value.done || 0) / scan.value.total * 100)) : 0)

// ---- list ----
function params(off) {
  const p = new URLSearchParams()
  if (q.value.trim()) p.set('q', q.value.trim())
  if (kind.value) p.set('kind', kind.value)
  if (addedAfter.value) p.set('added_after', `${addedAfter.value}T00:00:00Z`)
  if (showMissing.value) p.set('include_missing', 'true')
  p.set('sort', sort.value)
  p.set('limit', LIMIT)
  p.set('offset', off)
  return p.toString()
}
let seq = 0
async function load(reset = false) {
  const off = reset ? 0 : offset.value
  const mine = ++seq
  loading.value = true
  try {
    const r = await api.get(`/api/library/files?${params(off)}`)
    if (mine !== seq) return
    items.value = reset ? r.items : [...items.value, ...r.items]
    total.value = r.total
    offset.value = off + r.items.length
  } catch (e) { if (mine === seq) store.toast(e.message, 'error') }
  finally { if (mine === seq) loading.value = false }
}
const hasMore = computed(() => items.value.length < total.value)

let debounce = null
watch(q, () => { clearTimeout(debounce); debounce = setTimeout(() => load(true), 250) })
watch([kind, addedAfter, showMissing, sort], () => load(true))

// ---- live ----
let lastRefresh = 0, lastAdded = null
watch(() => store.libraryScan, (ev) => {
  if (!ev) return
  if (ev.type === 'finished') { loadStatus(); load(true); return }
  if (ev.type === 'started') { lastAdded = null; loadStatus(); return }
  if (ev.type === 'progress') {
    const now = Date.now()
    if (ev.added !== lastAdded && now - lastRefresh > 5000) { lastRefresh = now; lastAdded = ev.added; load(true) }
  }
})
function onFocus() { loadStatus() }

async function copyCmd() {
  try { await navigator.clipboard.writeText(scanCmd.value); store.toast('Copied', 'success', 2500) }
  catch { store.toast('Clipboard unavailable', 'error') }
}

let io = null
onMounted(() => {
  loadStatus(); load(true)
  window.addEventListener('focus', onFocus)
  if ('IntersectionObserver' in window && sentinel.value) {
    io = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting) && hasMore.value && !loading.value) load() })
    io.observe(sentinel.value)
  }
})
onBeforeUnmount(() => { window.removeEventListener('focus', onFocus); io?.disconnect(); clearTimeout(debounce) })
</script>
<template>
  <div class="page">
    <div class="page-head">
      <div><h1>Files</h1>
        <p v-if="status">
          <template v-if="status.last || counts.files"><span class="num">{{ counts.present }}</span> files · <span class="num">{{ counts.stl }}</span> STL · <span class="num">{{ counts['3mf'] }}</span> 3MF · last scan {{ status.last ? fmtDate(status.last.finished_at) : '—' }}</template>
          <template v-else>Never scanned</template>
        </p>
      </div>
      <div v-if="scan" class="scan panel" data-test="library-scan">
        <span class="scan-text">{{ scanText }}</span>
        <div class="bar"><i :style="{ width: scanPct + '%' }"></i></div>
      </div>
    </div>

    <div v-if="neverScanned" class="panel hint">
      <p>No files yet. Run the scanner on your Mac to index STL and 3MF files:</p>
      <div class="row"><code class="num cmd">{{ scanCmd }}</code><button class="sm" @click="copyCmd" data-test="copy-cmd">Copy</button></div>
    </div>

    <div class="filters panel">
      <input v-model="q" placeholder="Search name, folder, source URL…" class="grow" data-test="files-search" />
      <select v-model="kind" data-test="files-kind"><option value="">All kinds</option><option value="stl">STL</option><option value="3mf">3MF</option></select>
      <label class="row date" style="margin:0"><span class="muted">Added after</span><input type="date" v-model="addedAfter" data-test="files-added-after" /></label>
      <label class="row" style="margin:0"><input type="checkbox" v-model="showMissing" data-test="files-missing" /> Show missing</label>
      <select v-model="sort" data-test="files-sort"><option value="-date_added">Newest added</option><option value="date_added">Oldest added</option><option value="name">Name</option><option value="-size">Largest</option><option value="-triangles">Most triangles</option></select>
    </div>

    <div v-if="!items.length && !loading" class="empty">No files match.</div>
    <div class="cards"><FileCard v-for="f in items" :key="f.id" :file="f" @open="open = $event" /></div>

    <div class="foot muted">
      <span v-if="total">Showing <span class="num">{{ items.length }}</span> of <span class="num">{{ total }}</span></span>
      <span v-else-if="loading">Loading…</span>
      <button v-if="hasMore" class="sm" :disabled="loading" @click="load()" data-test="load-more">{{ loading ? 'Loading…' : 'Load more' }}</button>
    </div>
    <div ref="sentinel" class="sentinel" aria-hidden="true"></div>

    <Modal v-if="open" :title="open.display_name" wide @close="open = null">
      <FileDetail :file="open" />
      <div class="actions"><button @click="open = null">Close</button></div>
    </Modal>
  </div>
</template>
<style scoped>
.filters { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 20px; padding: 10px 12px; }
.filters select, .filters input[type=date] { width: auto; }
.date span { font-size: 13px; white-space: nowrap; }
.scan { display: flex; flex-direction: column; gap: 6px; padding: 8px 12px; min-width: 300px; max-width: 460px; border-color: rgba(243,197,107,.4); }
.scan-text { font-size: 14px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.hint { margin-bottom: 20px; }
.hint p { margin-bottom: 8px; }
.cmd { background: var(--ink); border: 1px solid var(--line); border-radius: 6px; padding: 6px 10px; font-size: 14px; user-select: all; }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 8px; }
.foot { display: flex; align-items: center; justify-content: center; gap: 12px; padding: 16px 0 0; font-size: 14px; min-height: 24px; }
.sentinel { height: 1px; }
</style>
