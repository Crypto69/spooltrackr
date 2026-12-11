<script setup>
// A dropdown like <select>, but every option shows its colour swatch (a native <select> cannot draw them).
import { ref, computed, nextTick, onBeforeUnmount } from 'vue'

const props = defineProps({ modelValue: [Number, String], variants: { type: Array, default: () => [] } })
const emit = defineEmits(['update:modelValue'])

const open = ref(false)
const active = ref(0) // highlighted row while open; 0 is "Custom…"
const root = ref(null)
const list = ref(null)
const menuStyle = ref({}) // fixed position, so the modal's scroll box cannot clip the list

const options = computed(() => [{ id: null, label: 'Custom…' }, ...props.variants.map((v) => ({
  id: v.id, label: v.colour_name + (v.colour_code ? ` (${v.colour_code})` : ''), hex: v.colour_hex,
}))])
const current = computed(() => options.value.find((o) => o.id === (props.modelValue ?? null)) || options.value[0])

function onDocDown(e) { if (root.value && !root.value.contains(e.target)) close() }
function scrollToActive() { nextTick(() => list.value?.children[active.value]?.scrollIntoView({ block: 'nearest' })) }
function place() {
  const r = root.value.getBoundingClientRect()
  const below = window.innerHeight - r.bottom - 12, above = r.top - 12
  const up = below < 240 && above > below
  menuStyle.value = { left: r.left + 'px', width: r.width + 'px', maxHeight: Math.min(320, up ? above : below) + 'px',
    ...(up ? { bottom: window.innerHeight - r.top + 4 + 'px' } : { top: r.bottom + 4 + 'px' }) }
}
function onScroll(e) { if (!list.value?.contains(e.target)) close() }
function show() {
  place()
  open.value = true
  active.value = Math.max(0, options.value.indexOf(current.value))
  document.addEventListener('pointerdown', onDocDown)
  window.addEventListener('scroll', onScroll, true)
  window.addEventListener('resize', close)
  scrollToActive()
}
function close() {
  open.value = false
  document.removeEventListener('pointerdown', onDocDown)
  window.removeEventListener('scroll', onScroll, true)
  window.removeEventListener('resize', close)
}
function pick(o) { emit('update:modelValue', o.id); close() }
onBeforeUnmount(close)

function onKey(e) {
  const n = options.value.length
  if (!open.value) {
    if (['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(e.key)) { e.preventDefault(); show() }
    return
  }
  if (e.key === 'ArrowDown') active.value = (active.value + 1) % n
  else if (e.key === 'ArrowUp') active.value = (active.value - 1 + n) % n
  else if (e.key === 'Home') active.value = 0
  else if (e.key === 'End') active.value = n - 1
  else if (e.key === 'Enter' || e.key === ' ') return e.preventDefault(), pick(options.value[active.value])
  else if (e.key === 'Escape' || e.key === 'Tab') { if (e.key === 'Escape') e.preventDefault(); return close() }
  else if (e.key.length === 1) { // jump to the next colour starting with that letter
    const k = e.key.toLowerCase()
    for (let i = 1; i <= n; i++) { const j = (active.value + i) % n; if (options.value[j].label.toLowerCase().startsWith(k)) { active.value = j; break } }
  } else return
  e.preventDefault()
  scrollToActive()
}
</script>
<template>
  <div class="csel" ref="root" data-test="colour-select">
    <button type="button" class="trigger" role="combobox" aria-haspopup="listbox" :aria-expanded="open"
      @click="open ? close() : show()" @keydown="onKey">
      <span v-if="current.hex" class="swatch" :style="{ background: '#' + current.hex }"></span>
      <span v-else-if="current.id !== null" class="swatch none"></span>
      <span class="label">{{ current.label }}</span>
      <svg class="caret" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
    </button>
    <ul v-if="open" ref="list" class="menu" role="listbox" :style="menuStyle">
      <li v-for="(o, i) in options" :key="o.id ?? 'custom'" role="option" :aria-selected="o.id === current.id"
        :class="{ active: i === active, selected: o.id === current.id }" @mouseenter="active = i" @click="pick(o)">
        <span v-if="o.hex" class="swatch" :style="{ background: '#' + o.hex }"></span>
        <span v-else-if="o.id !== null" class="swatch none" title="No colour on file"></span>
        <span v-else class="swatch blank"></span>
        {{ o.label }}
      </li>
    </ul>
  </div>
</template>
<style scoped>
.csel { position: relative; }
.trigger {
  display: flex; align-items: center; gap: 8px; width: 100%; text-align: left;
  font-family: var(--font-ui); background: var(--ink); border: 1px solid var(--line); border-radius: 6px;
  color: var(--text); padding: 7px 10px; font-size: 15px; font-weight: normal;
}
.trigger:hover { border-color: var(--muted); }
.label { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.caret { color: var(--text); flex: none; }
.menu {
  position: fixed; z-index: 60; margin: 0; padding: 4px; list-style: none; overflow-y: auto; background: var(--panel-2); border: 1px solid var(--line); border-radius: 6px;
  box-shadow: 0 10px 30px rgba(0, 0, 0, .5);
}
.menu li { display: flex; align-items: center; gap: 10px; padding: 6px 8px; border-radius: 4px; cursor: pointer; font-size: 15px; color: var(--text); }
.menu li.active { background: var(--line); }
.menu li.selected { color: var(--edge); }
.swatch { width: 16px; height: 16px; }
.swatch.none { background: repeating-linear-gradient(45deg, var(--muted) 0 2px, transparent 2px 5px); }
.swatch.blank { border-style: dashed; background: transparent; }
</style>
