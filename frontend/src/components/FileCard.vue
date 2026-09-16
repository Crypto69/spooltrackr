<script setup>
import { computed } from 'vue'
import { fmtBytes, shortPath } from '../api'

const props = defineProps({ file: { type: Object, required: true } })
const emit = defineEmits(['open'])

const folder = computed(() => {
  const locs = props.file.locations || []
  const loc = locs.find((l) => l.status === 'present') || locs[0]
  return loc ? shortPath(loc.folder) : ''
})
const tris = computed(() => fmtTriangles(props.file.triangles))
const added = computed(() => props.file.date_added ? new Date(props.file.date_added).toLocaleDateString(undefined, { dateStyle: 'medium' }) : '')

function fmtTriangles(n) {
  if (n === null || n === undefined) return ''
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`
  if (n >= 100e3) return `${Math.round(n / 1e3)}k`
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}k`
  return String(n)
}
</script>
<template>
  <div class="card" :class="{ missing: file.missing }" :data-test="`file-${file.id}`" role="button" tabindex="0" @click="emit('open', file)" @keydown.enter="emit('open', file)">
    <div class="img">
      <img v-if="file.thumb_url" :src="file.thumb_url" :alt="file.display_name" loading="lazy" />
      <span v-else class="ph" aria-hidden="true">{{ file.kind === '3mf' ? '▣' : '▲' }}</span>
    </div>
    <div class="body">
      <div class="name" :title="file.display_name">{{ file.display_name || '(unnamed)' }}</div>
      <div class="folder muted" :title="folder">{{ folder }}</div>
      <div class="meta">
        <span class="badge edge">{{ file.kind === '3mf' ? '3MF' : 'STL' }}</span>
        <span v-if="file.meta?.sliced" class="badge">sliced</span>
        <span v-if="file.present_count > 1" class="badge" :title="`${file.present_count} copies`">×{{ file.present_count }}</span>
        <span v-if="file.missing" class="badge fail">Missing</span>
        <span class="num">{{ fmtBytes(file.size_bytes) }}</span>
        <span v-if="tris" class="num" title="Triangles">{{ tris }} △</span>
        <span v-if="added" class="muted" title="Date added to folder">{{ added }}</span>
      </div>
    </div>
  </div>
</template>
<style scoped>
.card { display: flex; gap: 12px; background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius); padding: 10px; color: var(--text); cursor: pointer; transition: border-color .15s, transform .15s; user-select: none; }
.card:hover { border-color: var(--edge); transform: translateY(-1px); }
.card.missing { opacity: .55; }
.img { width: 88px; height: 88px; flex: none; border-radius: 6px; overflow: hidden; background: var(--panel-2); display: flex; align-items: center; justify-content: center; }
.img img { width: 100%; height: 100%; object-fit: contain; display: block; }
.ph { font-size: 34px; color: var(--muted); opacity: .6; line-height: 1; }
.body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; line-height: 1.3; }
.name { font-weight: 600; font-size: 15px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.folder { font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.meta { display: flex; gap: 3px 7px; align-items: center; flex-wrap: wrap; font-size: 12px; margin-top: auto; }
.meta .badge { padding: 1px 7px; font-size: 11px; }
</style>
