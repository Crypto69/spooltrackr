<script setup>
import { computed } from 'vue'
import { useStore } from '../store'
import { fmtBytes, fmtDate } from '../api'

const props = defineProps({ file: { type: Object, required: true } })
const store = useStore()

const bbox = computed(() => {
  const b = props.file.bbox_mm
  if (!Array.isArray(b) || b.length < 3) return null
  return b.slice(0, 3).map((v) => Number(v).toFixed(1)).join(' × ') + ' mm'
})
const rows = computed(() => {
  const f = props.file, m = f.meta || {}
  return [
    ['Kind', f.kind === '3mf' ? '3MF' + (m.sliced ? ' · sliced' : '') : 'STL'],
    ['Size', fmtBytes(f.size_bytes)],
    ['Triangles', f.triangles != null ? f.triangles.toLocaleString() : null],
    ['Bounding box', bbox.value],
    ['Date added', fmtDate(f.date_added)],
    ['Thumbnail', f.thumb_source],
    ['Application', m.application],
    ['Designer', m.designer],
    ['Plates', m.plates],
  ].filter(([, v]) => v !== null && v !== undefined && v !== '')
})
const locations = computed(() => props.file.locations || [])

async function copy(text, msg) {
  try { await navigator.clipboard.writeText(text); store.toast(msg, 'success', 2500) }
  catch { store.toast('Clipboard unavailable', 'error') }
}
</script>
<template>
  <div class="detail">
    <div class="thumb">
      <img v-if="file.thumb_url" :src="file.thumb_url" :alt="file.display_name" />
      <span v-else class="ph" aria-hidden="true">{{ file.kind === '3mf' ? '▣' : '▲' }}</span>
    </div>
    <dl class="dl">
      <template v-for="[k, v] in rows" :key="k"><dt>{{ k }}</dt><dd>{{ v }}</dd></template>
      <template v-if="file.where_from"><dt>Source</dt><dd class="ellipsis"><a :href="file.where_from" target="_blank" rel="noopener" :title="file.where_from">{{ file.where_from }}</a></dd></template>
      <dt>Hash</dt><dd><span class="num" :title="file.hash">{{ file.hash?.slice(0, 12) }}</span></dd>
    </dl>
  </div>

  <div class="loc-head">
    <h2 class="micro">Locations <span class="muted">· {{ locations.length }}</span></h2>
    <button v-if="locations.length > 1" class="sm" @click="copy(locations.map((l) => l.path).join('\n'), 'Paths copied')">Copy all</button>
  </div>
  <div v-for="l in locations" :key="l.id" class="loc">
    <span class="badge" :class="l.status === 'present' ? 'pass' : 'fail'">{{ l.status === 'present' ? 'Present' : 'Missing' }}</span>
    <div class="path-wrap">
      <span class="num path" :title="l.path">{{ l.path }}</span>
      <div v-if="l.error" class="fail small">{{ l.error }}</div>
    </div>
    <button class="sm" data-test="copy-path" @click="copy(l.path, 'Path copied')">Copy path</button>
  </div>
</template>
<style scoped>
.detail { display: grid; grid-template-columns: minmax(200px, 512px) 1fr; gap: 20px; align-items: start; }
.thumb { aspect-ratio: 1; max-width: 512px; width: 100%; background: var(--panel-2); border: 1px solid var(--line); border-radius: var(--radius); display: flex; align-items: center; justify-content: center; overflow: hidden; }
.thumb img { width: 100%; height: 100%; object-fit: contain; display: block; }
.ph { font-size: 96px; color: var(--muted); opacity: .5; line-height: 1; }
.dl { display: grid; grid-template-columns: max-content 1fr; gap: 6px 16px; font-size: 15px; align-content: start; }
.dl dt { color: var(--muted); }
.dl dd { min-width: 0; }
.ellipsis { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.loc-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 20px 0 8px; }
.loc { display: flex; align-items: center; gap: 10px; padding: 8px 0; border-top: 1px solid var(--line); }
.path-wrap { flex: 1; min-width: 0; }
.path { display: block; font-size: 14px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.small { font-size: 13px; margin-top: 2px; }
@media (max-width: 720px) { .detail { grid-template-columns: 1fr; } }
</style>
