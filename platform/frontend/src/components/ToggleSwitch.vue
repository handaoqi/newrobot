<script setup>
defineProps({
  modelValue: { type: Boolean, required: true },
  disabled: { type: Boolean, default: false },
})
defineEmits(['update:modelValue'])
</script>

<template>
  <button
    type="button"
    class="toggle-switch"
    role="switch"
    :aria-checked="modelValue"
    :class="{ on: modelValue }"
    :disabled="disabled"
    @click="$emit('update:modelValue', !modelValue)"
  >
    <span class="toggle-switch-thumb" />
  </button>
</template>

<style scoped>
.toggle-switch {
  position: relative;
  width: 40px;
  height: 22px;
  flex-shrink: 0;
  padding: 0;
  border: 1px solid var(--line, #494f55);
  border-radius: 999px;
  background: #2b3035;
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease;
}
.toggle-switch-thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #adb5bd;
  transition: transform 0.15s ease, background 0.15s ease;
}
.toggle-switch.on { border-color: var(--cyan, #50d5a1); background: #1f3a33; }
.toggle-switch.on .toggle-switch-thumb { transform: translateX(18px); background: var(--cyan, #50d5a1); }
.toggle-switch:disabled { opacity: 0.5; cursor: default; }
</style>
