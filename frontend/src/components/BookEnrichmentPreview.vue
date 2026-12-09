<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref } from "vue";
import Button from "primevue/button";
import {
  ApiError,
  applyBookEnrichment,
  discoverBookEditions,
  previewBookEnrichment,
  type Book,
  type EditionCandidate,
  type EnrichmentApply,
  type EnrichmentField,
  type EnrichmentPreview,
} from "../api";

const props = defineProps<{
  bookId: number;
  isbn: string;
  fields: EnrichmentField[];
}>();
const emit = defineEmits<{ applied: [book: Book | Record<string, unknown>] }>();

const labels: Record<EnrichmentField, string> = {
  title: "Título",
  subtitle: "Subtítulo",
  authors: "Autores",
  publisher: "Editora",
  year: "Ano",
  language: "Idioma",
  edition: "Edição",
  page_count: "Páginas",
  description: "Descrição",
  subjects: "Assuntos",
  cover_url: "Capa",
};
const sourceLabels: Record<string, string> = {
  openlibrary: "Open Library",
  google: "Google Books",
  cbl: "CBL",
  brasilapi: "BrasilAPI",
  "mercado-editorial": "Mercado Editorial",
};

const open = ref(false);
const dialogElement = ref<HTMLElement | null>(null);
const loading = ref(false);
const applying = ref(false);
const error = ref("");
const resultMessage = ref("");
const preview = ref<EnrichmentPreview | null>(null);
const editions = ref<EditionCandidate[]>([]);
const selected = ref<EnrichmentField[]>([]);
const retryCoverAvailable = ref(false);
const metadataPreviouslyApplied = ref(false);
const retryAfterSeconds = ref(0);
let controller: AbortController | null = null;
let triggerElement: HTMLElement | null = null;
let retryTimer: ReturnType<typeof setInterval> | undefined;

const fields = computed(() =>
  props.fields.map((field) => ({
    name: field,
    label: labels[field],
    item: preview.value?.per_field[field],
  })),
);
const isBusy = computed(() => loading.value || applying.value);

function display(value: unknown): string {
  if (value === null || value === undefined || value === "")
    return "Não informado";
  if (Array.isArray(value))
    return value.length ? value.join(", ") : "Não informado";
  return String(value);
}

function sourceName(value: unknown): string {
  if (!value || typeof value !== "object" || !("source" in value))
    return "Fonte bibliográfica";
  const source = (value as { source?: unknown }).source;
  return typeof source === "string"
    ? sourceLabels[source] || "Fonte bibliográfica"
    : "Fonte bibliográfica";
}

function sourceUrl(value: unknown): string {
  if (!value || typeof value !== "object" || !("url" in value)) return "";
  const url = (value as { url?: unknown }).url;
  return typeof url === "string" && url.startsWith("https://") ? url : "";
}

function inconclusiveReason(value: unknown): string {
  const messages: Record<string, string> = {
    provider_failure: "Uma fonte não respondeu corretamente.",
    http_429: "Uma fonte limitou as consultas; aguarde o prazo informado.",
    consultation_suppressed: "A consulta foi suspensa pelo limite da fonte.",
    isbn_mismatch: "A edição retornada não confirmou o ISBN do livro.",
    invalid_value: "O valor retornado não passou pela validação do campo.",
  };
  return typeof value === "string"
    ? messages[value] ||
        "Não foi possível confirmar a ausência de um candidato."
    : "Não foi possível confirmar a ausência de um candidato.";
}

function startCooldown(seconds: number) {
  if (retryTimer) clearInterval(retryTimer);
  retryAfterSeconds.value = seconds;
  if (seconds <= 0) return;
  retryTimer = setInterval(() => {
    retryAfterSeconds.value = Math.max(0, retryAfterSeconds.value - 1);
    if (retryAfterSeconds.value === 0 && retryTimer) {
      clearInterval(retryTimer);
      retryTimer = undefined;
    }
  }, 1000);
}

function reportError(cause: unknown) {
  if (controller?.signal.aborted) return;
  error.value =
    (cause as Error).message || "Não foi possível concluir a consulta.";
  if (cause instanceof ApiError && cause.retryAfterSeconds)
    startCooldown(cause.retryAfterSeconds);
}

function reset() {
  preview.value = null;
  editions.value = [];
  selected.value = [];
  error.value = "";
  resultMessage.value = "";
  retryCoverAvailable.value = false;
  metadataPreviouslyApplied.value = false;
}

function dialogFocusableElements(): HTMLElement[] {
  return Array.from(
    dialogElement.value?.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
    ) || [],
  ).filter((element) => !element.hasAttribute("aria-hidden"));
}

function focusDialogFirst() {
  const first = dialogFocusableElements()[0];
  (first || dialogElement.value)?.focus();
}

function handleDialogKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && !applying.value) {
    event.preventDefault();
    cancelConsultation();
    return;
  }
  if (event.key !== "Tab") return;
  const focusable = dialogFocusableElements();
  if (!focusable.length) {
    event.preventDefault();
    dialogElement.value?.focus();
    return;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  } else if (!dialogElement.value?.contains(document.activeElement)) {
    event.preventDefault();
    first.focus();
  }
}

async function loadPreview(editionRef?: string) {
  const request = new AbortController();
  controller = request;
  loading.value = true;
  error.value = "";
  try {
    preview.value = await previewBookEnrichment(
      props.bookId,
      props.fields,
      editionRef,
      request.signal,
    );
    if (preview.value.retryAfterSeconds)
      startCooldown(preview.value.retryAfterSeconds);
  } catch (cause) {
    if (!request.signal.aborted) reportError(cause);
  } finally {
    loading.value = false;
    if (controller === request) controller = null;
    if (open.value) {
      await nextTick();
      focusDialogFirst();
    }
  }
}

async function begin() {
  if (isBusy.value || retryAfterSeconds.value > 0) return;
  triggerElement =
    document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
  open.value = true;
  reset();
  await nextTick();
  focusDialogFirst();
  if (props.isbn.trim()) {
    await loadPreview();
    return;
  }
  const request = new AbortController();
  controller = request;
  loading.value = true;
  error.value = "";
  try {
    const response = await discoverBookEditions(props.bookId, request.signal);
    editions.value = response.items;
    if (response.retryAfterSeconds) startCooldown(response.retryAfterSeconds);
    if (!editions.value.length)
      resultMessage.value = "Nenhuma edição correspondente foi encontrada.";
  } catch (cause) {
    if (!request.signal.aborted) reportError(cause);
  } finally {
    loading.value = false;
    if (controller === request) controller = null;
    if (open.value) {
      await nextTick();
      focusDialogFirst();
    }
  }
}

async function chooseEdition(edition: EditionCandidate) {
  if (isBusy.value || retryAfterSeconds.value > 0) return;
  await loadPreview(edition.edition_ref);
}

function toggleField(field: EnrichmentField, checked: boolean) {
  selected.value = checked
    ? [...new Set([...selected.value, field])]
    : selected.value.filter((item) => item !== field);
}

async function applySelection(fieldsToApply = selected.value) {
  if (
    !preview.value ||
    !fieldsToApply.length ||
    isBusy.value ||
    retryAfterSeconds.value > 0
  )
    return;
  applying.value = true;
  error.value = "";
  try {
    const result: EnrichmentApply = await applyBookEnrichment(
      props.bookId,
      preview.value.preview_token,
      fieldsToApply,
    );
    if (result.retryAfterSeconds) startCooldown(result.retryAfterSeconds);
    emit("applied", result.book);
    if (result.applied.some((field) => field !== "cover_url"))
      metadataPreviouslyApplied.value = true;
    if (
      result.cover_status === "failed" &&
      fieldsToApply.includes("cover_url")
    ) {
      resultMessage.value = metadataPreviouslyApplied.value
        ? "Metadados salvos; não foi possível armazenar a capa."
        : "A capa não pôde ser aplicada; nenhum metadado foi alterado.";
      retryCoverAvailable.value = true;
      selected.value = [];
      return;
    }
    if (
      result.cover_status === "preserved" &&
      fieldsToApply.includes("cover_url")
    ) {
      resultMessage.value = metadataPreviouslyApplied.value
        ? "Metadados salvos; uma capa existente foi preservada."
        : "Uma capa existente foi preservada; nenhum dado foi sobrescrito.";
      retryCoverAvailable.value = false;
      selected.value = [];
      return;
    }
    if (fieldsToApply.length === 1 && fieldsToApply[0] === "cover_url") {
      resultMessage.value = "Capa aplicada.";
      retryCoverAvailable.value = false;
      return;
    }
    resultMessage.value = result.applied.length
      ? "Dados selecionados aplicados."
      : "Nenhum campo foi alterado; os dados atuais foram preservados.";
    selected.value = [];
  } catch (cause) {
    reportError(cause);
    if (
      cause instanceof ApiError &&
      [400, 422].includes(cause.status || 0) &&
      retryCoverAvailable.value
    ) {
      retryCoverAvailable.value = false;
      resultMessage.value =
        "A prévia expirou ou os dados do livro mudaram. Gere uma nova prévia antes de tentar outra capa.";
    }
  } finally {
    applying.value = false;
  }
}

async function retryCover() {
  await applySelection(["cover_url"]);
}

async function cancelConsultation() {
  if (applying.value) return;
  controller?.abort();
  controller = null;
  loading.value = false;
  open.value = false;
  reset();
  await nextTick();
  triggerElement?.focus();
}

onUnmounted(() => {
  controller?.abort();
  if (retryTimer) clearInterval(retryTimer);
});
</script>

<template>
  <Button
    label="Enriquecer dados"
    icon="pi pi-sparkles"
    text
    :disabled="isBusy || retryAfterSeconds > 0"
    @click="begin"
  />

  <section
    v-if="open"
    ref="dialogElement"
    class="enrichment-dialog"
    role="dialog"
    aria-modal="true"
    aria-labelledby="enrichment-title"
    tabindex="-1"
    @keydown="handleDialogKeydown"
  >
    <div class="enrichment-dialog-heading">
      <div>
        <p class="eyebrow">PRÉVIA BIBLIOGRÁFICA</p>
        <h2 id="enrichment-title">Conferir sugestões</h2>
      </div>
      <Button
        v-if="loading && !applying"
        icon="pi pi-times"
        text
        aria-label="Cancelar consulta"
        @click="cancelConsultation"
      />
      <Button
        v-else-if="!isBusy"
        label="Fechar"
        text
        @click="cancelConsultation"
      />
    </div>

    <p v-if="loading" role="status" class="muted">
      Consultando fontes bibliográficas…
    </p>
    <p v-if="error" role="alert" class="error">
      {{ error }}
      <span v-if="retryAfterSeconds > 0">
        Tente novamente em {{ retryAfterSeconds }} s.</span
      >
    </p>
    <p v-if="retryAfterSeconds > 0 && !error" role="status" class="notice">
      Uma fonte limitou consultas. Aguarde {{ retryAfterSeconds }} s antes de
      tentar outra operação.
    </p>
    <Button
      v-if="error && !preview && !editions.length"
      label="Consultar novamente"
      aria-label="Consultar novamente"
      :disabled="isBusy || retryAfterSeconds > 0"
      @click="begin"
    />
    <p v-if="resultMessage" role="status" class="notice">{{ resultMessage }}</p>

    <section
      v-if="editions.length && !preview"
      aria-label="Edições encontradas"
    >
      <h3>Selecione a edição</h3>
      <ul class="edition-candidates">
        <li v-for="edition in editions" :key="edition.edition_ref">
          <strong>{{ display(edition.attributes.title) }}</strong>
          <span>{{ display(edition.attributes.authors) }}</span>
          <span>ISBN {{ display(edition.attributes.isbn) }}</span>
          <Button
            :label="`Selecionar ${display(edition.attributes.title)}`"
            :aria-label="`Selecionar ${display(edition.attributes.title)}`"
            :disabled="isBusy || retryAfterSeconds > 0"
            @click="chooseEdition(edition)"
          />
        </li>
      </ul>
    </section>

    <p v-if="preview" class="muted">
      Marque somente os valores que deseja aplicar. Campos atuais preenchidos
      são preservados.
    </p>
    <div v-if="preview" class="enrichment-fields">
      <article
        v-for="field in fields"
        :key="field.name"
        class="enrichment-field"
      >
        <div class="enrichment-field-heading">
          <h3>{{ field.label }}</h3>
          <span v-if="field.item?.status === 'preserved'" class="tag-pill"
            >Preservado</span
          >
          <span v-else-if="field.item?.status === 'not_found'" class="tag-pill"
            >Sem candidato</span
          >
          <span
            v-else-if="field.item?.status === 'inconclusive'"
            class="tag-pill"
            >Inconclusivo</span
          >
        </div>
        <dl v-if="field.item">
          <div v-if="field.item.status === 'inconclusive'">
            <dt>Resultado da consulta</dt>
            <dd>{{ inconclusiveReason(field.item.reason) }}</dd>
          </div>
          <div>
            <dt>Atual</dt>
            <dd>{{ display(field.item.current) }}</dd>
          </div>
          <div v-if="field.item.status === 'candidate'">
            <dt>Sugestão</dt>
            <dd>{{ display(field.item.candidate) }}</dd>
          </div>
          <div
            v-if="field.item.status === 'candidate' && field.item.provenance"
          >
            <dt>Fonte</dt>
            <dd>
              {{ sourceName(field.item.provenance) }}
              <small
                v-if="sourceUrl(field.item.provenance)"
                class="source-url"
                >{{ sourceUrl(field.item.provenance) }}</small
              >
              <small class="muted"
                >Campo atual vazio; confira a sugestão antes de aplicar.</small
              >
            </dd>
          </div>
        </dl>
        <label
          v-if="field.item?.status === 'candidate'"
          class="enrichment-select"
        >
          <input
            type="checkbox"
            :value="field.name"
            :checked="selected.includes(field.name)"
            :disabled="isBusy || retryAfterSeconds > 0"
            @change="
              toggleField(
                field.name,
                ($event.target as HTMLInputElement).checked,
              )
            "
          />
          Aplicar este valor
        </label>
      </article>
    </div>

    <div class="actions">
      <Button
        v-if="preview && selected.length"
        class="primary apply-selection"
        label="Aplicar selecionados"
        :loading="applying"
        :disabled="isBusy || retryAfterSeconds > 0"
        @click="applySelection()"
      />
      <Button
        v-if="retryCoverAvailable"
        label="Tentar novamente a capa"
        aria-label="Tentar novamente a capa"
        icon="pi pi-refresh"
        :loading="applying"
        :disabled="isBusy || retryAfterSeconds > 0"
        @click="retryCover"
      />
    </div>
  </section>
</template>

<style scoped>
.enrichment-dialog {
  position: fixed;
  z-index: 1000;
  inset: 5vh max(16px, calc((100vw - 760px) / 2));
  overflow: auto;
  padding: clamp(16px, 4vw, 32px);
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--surface);
  box-shadow: 0 16px 64px #0005;
}
.enrichment-dialog-heading,
.enrichment-field-heading,
.actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.enrichment-dialog h2,
.enrichment-field h3 {
  margin: 0;
}
.enrichment-field {
  padding: 16px 0;
  border-top: 1px solid var(--border);
}
.enrichment-field dl {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr));
  gap: 12px;
}
.enrichment-field dt {
  color: var(--muted);
  font-size: 0.88rem;
}
.enrichment-field dd {
  margin: 4px 0 0;
  overflow-wrap: anywhere;
}
.source-url {
  display: block;
  overflow-wrap: anywhere;
  color: var(--muted);
}
.enrichment-select {
  display: flex;
  width: fit-content;
  align-items: center;
  gap: 8px;
  padding: 8px 0;
  cursor: pointer;
}
.edition-candidates {
  display: grid;
  gap: 12px;
  padding: 0;
  list-style: none;
}
.edition-candidates li {
  display: grid;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
}
.actions {
  flex-wrap: wrap;
  justify-content: flex-end;
  padding-top: 16px;
}
@media (max-width: 600px) {
  .enrichment-dialog {
    inset: 0;
    border-radius: 0;
  }
  .enrichment-dialog-heading {
    align-items: flex-start;
  }
}
</style>
