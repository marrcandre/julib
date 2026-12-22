<script setup lang="ts">
import type { PendingFieldSuggestion } from "../registration-fields";

const props = defineProps<{
  fieldLabel: string;
  suggestion?: PendingFieldSuggestion;
  canUndo?: boolean;
  appliedSource?: string;
}>();
const emit = defineEmits<{
  accept: [];
  reject: [];
  undo: [];
}>();

const providerNames: Record<string, string> = {
  brasilapi: "BrasilAPI",
  cbl: "CBL",
  google: "Google Books",
  mercadoeditorial: "Mercado Editorial",
  openlibrary: "Open Library",
};
</script>

<template>
  <div
    v-if="props.suggestion"
    class="metadata-field-review"
    role="group"
    :aria-label="`Sugestão para ${props.fieldLabel}`"
  >
    <p>
      <strong>Valor sugerido:</strong> {{ props.suggestion.value }}
      <span class="metadata-field-review__source">
        Fonte:
        {{
          providerNames[props.suggestion.provenance?.source || ""] ||
          props.suggestion.provenance?.source ||
          "catálogo consultado"
        }}
      </span>
    </p>
    <div class="metadata-field-review__actions">
      <button type="button" @click="emit('accept')">Usar sugestão</button>
      <button type="button" @click="emit('reject')">Manter atual</button>
    </div>
  </div>
  <div
    v-else-if="props.canUndo"
    class="metadata-field-review metadata-field-review--accepted"
    role="group"
    :aria-label="`Valor sugerido aplicado em ${props.fieldLabel}`"
  >
    <span>
      Valor sugerido aplicado.
      <span v-if="props.appliedSource" class="metadata-field-review__source">
        Fonte:
        {{ providerNames[props.appliedSource] || props.appliedSource }}
      </span>
    </span>
    <button type="button" @click="emit('undo')">Desfazer</button>
  </div>
</template>

<style scoped>
.metadata-field-review {
  display: grid;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--border, #d8dedb);
  border-radius: 8px;
  background: var(--soft, #f4f7f5);
  font-size: 13px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.metadata-field-review p {
  margin: 0;
}
.metadata-field-review__source {
  display: block;
  color: var(--muted, #68736e);
}
.metadata-field-review__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.metadata-field-review button {
  min-height: 36px;
  border: 0;
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--green, #246b4b);
  color: white;
  font: inherit;
  cursor: pointer;
}
.metadata-field-review button:focus-visible {
  outline: 3px solid var(--focus, #3469ce);
  outline-offset: 2px;
}
.metadata-field-review__actions button:last-child,
.metadata-field-review--accepted button {
  background: transparent;
  color: var(--text, #24322b);
  border: 1px solid currentColor;
}
.metadata-field-review--accepted {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
}
</style>
