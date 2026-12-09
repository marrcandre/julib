<script setup lang="ts">
defineProps<{
  entries: Array<{
    book: { id: number; title: string };
    state: string;
    message: string;
  }>;
  completed: number;
  total: number;
}>();

const labels: Record<string, string> = {
  selected: "selecionado",
  consulting: "consultando",
  edition_required: "aguardando edição",
  ready: "prévia pronta",
  applying: "aplicando",
  applied: "aplicado",
  partial: "sucesso parcial",
  failed: "falhou",
  not_sent: "não enviado",
};
</script>

<template>
  <section class="batch-progress" aria-label="Progresso do enriquecimento">
    <div class="batch-progress-heading">
      <h2>Progresso do lote</h2>
      <span>{{ completed }} de {{ total }}</span>
    </div>
    <progress :value="completed" :max="Math.max(total, 1)">
      {{ completed }} / {{ total }}
    </progress>
    <ol>
      <li
        v-for="entry in entries"
        :key="entry.book.id"
        :data-state="entry.state"
      >
        <strong>{{ entry.book.title }}</strong>
        <span>{{ labels[entry.state] || entry.state }}</span>
        <small v-if="entry.message">{{ entry.message }}</small>
      </li>
    </ol>
  </section>
</template>

<style scoped>
.batch-progress {
  margin-top: 24px;
}
.batch-progress-heading {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}
.batch-progress h2 {
  margin: 0 0 8px;
}
.batch-progress progress {
  width: 100%;
  accent-color: var(--primary);
}
.batch-progress ol {
  display: grid;
  gap: 8px;
  padding-left: 22px;
}
.batch-progress li {
  display: grid;
  grid-template-columns: minmax(100px, 1fr) auto;
  gap: 4px 12px;
}
.batch-progress li small {
  grid-column: 1 / -1;
  color: var(--muted);
  overflow-wrap: anywhere;
}
</style>
