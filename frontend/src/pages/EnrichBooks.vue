<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import Button from "primevue/button";
import {
  ApiError,
  api,
  applyBookEnrichment,
  discoverBookEditions,
  previewBookEnrichment,
  type EditionCandidate,
  type EnrichmentApply,
  type EnrichmentField,
  type EnrichmentPreview,
} from "../api";
import EnrichmentBatchProgress from "../components/EnrichmentBatchProgress.vue";

type CatalogBook = {
  id: number;
  title: string;
  authors: string[];
  isbn: string;
  missing_fields: EnrichmentField[];
  complete: boolean;
};
type CatalogResponse = {
  items: CatalogBook[];
  total: number;
  incomplete: number;
  counts: Record<string, number>;
  page: number;
  page_size: number;
};
type BatchState =
  | "selected"
  | "consulting"
  | "edition_required"
  | "ready"
  | "applying"
  | "applied"
  | "partial"
  | "failed"
  | "not_sent";
type BatchEntry = {
  book: CatalogBook;
  state: BatchState;
  message: string;
  preview?: EnrichmentPreview;
  editions: EditionCandidate[];
  selectedFields: EnrichmentField[];
  coverRetry: boolean;
};

const fields: EnrichmentField[] = [
  "title",
  "subtitle",
  "authors",
  "publisher",
  "year",
  "language",
  "edition",
  "page_count",
  "description",
  "subjects",
  "cover_url",
];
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
const missingOptions = [
  { label: "Todos os campos incompletos", value: "" },
  ...fields.map((field) => ({
    label: `Sem ${labels[field].toLocaleLowerCase("pt-BR")}`,
    value: field,
  })),
];

const catalog = ref<CatalogResponse | null>(null);
const selectedIds = ref<number[]>([]);
const entries = ref<BatchEntry[]>([]);
const query = ref("");
const missing = ref("");
const page = ref(1);
const loadingCatalog = ref(false);
const preparing = ref(false);
const applying = ref(false);
const confirmedBatch = ref(false);
const cancelRequested = ref(false);
const error = ref("");
const retryAfterSeconds = ref(0);
let retryTimer: ReturnType<typeof setInterval> | undefined;
let prepareCursor = 0;
let applyCursor = 0;

const selectedCount = computed(() => selectedIds.value.length);
const readyCount = computed(
  () => entries.value.filter((entry) => entry.preview).length,
);
const completedCount = computed(
  () =>
    entries.value.filter((entry) =>
      ["applied", "partial", "failed", "not_sent"].includes(entry.state),
    ).length,
);
const canPrepare = computed(
  () =>
    selectedCount.value > 0 &&
    !preparing.value &&
    !applying.value &&
    retryAfterSeconds.value === 0,
);
const canConfirm = computed(
  () =>
    !confirmedBatch.value &&
    !applying.value &&
    retryAfterSeconds.value === 0 &&
    entries.value.some(
      (entry) => entry.state === "ready" && entry.selectedFields.length,
    ),
);

function updateCooldown(seconds: number) {
  if (retryTimer) clearInterval(retryTimer);
  retryAfterSeconds.value = seconds;
  if (!seconds) return;
  retryTimer = setInterval(() => {
    retryAfterSeconds.value = Math.max(0, retryAfterSeconds.value - 1);
    if (!retryAfterSeconds.value && retryTimer) {
      clearInterval(retryTimer);
      retryTimer = undefined;
    }
  }, 1000);
}

function applyResponseCooldown(response: { retryAfterSeconds?: number }) {
  if (response.retryAfterSeconds) updateCooldown(response.retryAfterSeconds);
}

async function loadCatalog() {
  loadingCatalog.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({
      page: String(page.value),
      page_size: "100",
    });
    if (query.value.trim()) params.set("q", query.value.trim());
    if (missing.value) params.set("missing", missing.value);
    catalog.value = await api<CatalogResponse>(
      `/books/enrichment/catalog?${params}`,
    );
    const valid = new Set(catalog.value.items.map((book) => book.id));
    selectedIds.value = selectedIds.value.filter((id) => valid.has(id));
  } catch (cause) {
    error.value = (cause as Error).message;
  } finally {
    loadingCatalog.value = false;
  }
}

function toggleBook(bookId: number, checked: boolean) {
  if (checked) {
    if (selectedIds.value.length < 10 && !selectedIds.value.includes(bookId))
      selectedIds.value = [...selectedIds.value, bookId];
  } else {
    selectedIds.value = selectedIds.value.filter((id) => id !== bookId);
  }
}

function selectAll() {
  selectedIds.value = (catalog.value?.items || [])
    .slice(0, 10)
    .map((book) => book.id);
}

function entryFor(bookId: number) {
  return entries.value.find((entry) => entry.book.id === bookId);
}

function makeEntry(book: CatalogBook): BatchEntry {
  return {
    book,
    state: "selected",
    message: "",
    editions: [],
    selectedFields: [],
    coverRetry: false,
  };
}

function sourceName(value: unknown) {
  if (!value || typeof value !== "object" || !("source" in value))
    return "Fonte bibliográfica";
  const source = (value as { source?: unknown }).source;
  return typeof source === "string"
    ? sourceLabels[source] || "Fonte bibliográfica"
    : "Fonte bibliográfica";
}

function fieldNames(values: string[]) {
  return values
    .map((field) => labels[field as EnrichmentField] || field)
    .join(", ");
}

async function prepareCurrent(
  entry: BatchEntry,
  editionRef?: string,
): Promise<boolean> {
  entry.state = "consulting";
  entry.message = "Consultando a edição selecionada…";
  try {
    const preview = await previewBookEnrichment(
      entry.book.id,
      entry.book.missing_fields.length ? entry.book.missing_fields : fields,
      editionRef,
    );
    entry.preview = preview;
    entry.state = "ready";
    entry.message = "Revise os candidatos antes da confirmação coletiva.";
    applyResponseCooldown(preview);
    return true;
  } catch (cause) {
    entry.state = "failed";
    entry.message = (cause as Error).message;
    if (cause instanceof ApiError && cause.retryAfterSeconds) {
      updateCooldown(cause.retryAfterSeconds);
      entry.state = "selected";
    }
    return false;
  }
}

async function prepareRemaining() {
  preparing.value = true;
  error.value = "";
  try {
    while (
      prepareCursor < entries.value.length &&
      !cancelRequested.value &&
      retryAfterSeconds.value === 0
    ) {
      const entry = entries.value[prepareCursor];
      entry.state = "consulting";
      entry.message = "Consultando fontes bibliográficas…";
      if (!entry.book.isbn.trim()) {
        const response = await discoverBookEditions(entry.book.id);
        applyResponseCooldown(response);
        entry.editions = response.items;
        if (entry.editions.length) {
          entry.state = "edition_required";
          entry.message =
            "Selecione uma edição; a busca não grava ISBN no livro.";
          preparing.value = false;
          return;
        }
        entry.state = "failed";
        entry.message = "Nenhuma edição correspondente encontrada.";
        prepareCursor++;
        if (retryAfterSeconds.value) break;
        continue;
      }
      const prepared = await prepareCurrent(entry);
      if (!prepared) break;
      prepareCursor++;
      if (retryAfterSeconds.value) break;
    }
  } catch (cause) {
    const entry = entries.value[prepareCursor];
    if (entry) {
      entry.state = "failed";
      entry.message = (cause as Error).message;
    }
    if (cause instanceof ApiError && cause.retryAfterSeconds)
      updateCooldown(cause.retryAfterSeconds);
  } finally {
    preparing.value = false;
    if (cancelRequested.value) {
      for (const entry of entries.value)
        if (entry.state === "selected") entry.state = "not_sent";
    }
  }
}

async function prepareSelected() {
  if (!canPrepare.value) return;
  cancelRequested.value = false;
  prepareCursor = 0;
  entries.value = (catalog.value?.items || [])
    .filter((book) => selectedIds.value.includes(book.id))
    .map(makeEntry);
  await prepareRemaining();
}

async function chooseEdition(bookId: number, edition: EditionCandidate) {
  if (retryAfterSeconds.value || preparing.value) return;
  const entry = entryFor(bookId);
  if (!entry) return;
  preparing.value = true;
  let prepared = false;
  try {
    prepared = await prepareCurrent(entry, edition.edition_ref);
  } finally {
    preparing.value = false;
  }
  if (!prepared) return;
  prepareCursor = entries.value.indexOf(entry) + 1;
  if (!retryAfterSeconds.value) await prepareRemaining();
}

function toggleField(
  entry: BatchEntry,
  field: EnrichmentField,
  checked: boolean,
) {
  entry.selectedFields = checked
    ? [...new Set([...entry.selectedFields, field])]
    : entry.selectedFields.filter((item) => item !== field);
}

function markPendingNotSent() {
  const currentIsRetryable =
    retryAfterSeconds.value > 0 &&
    entries.value[applyCursor]?.state === "ready";
  const start = currentIsRetryable ? applyCursor + 1 : applyCursor;
  for (let i = start; i < entries.value.length; i++) {
    const entry = entries.value[i];
    if (entry.state === "ready" && entry.selectedFields.length) {
      entry.state = "not_sent";
      entry.message = "Não enviado; cancele ou aguarde para continuar.";
    }
  }
}

async function applyRemaining() {
  if (applying.value || retryAfterSeconds.value) return;
  applying.value = true;
  cancelRequested.value = false;
  try {
    while (
      applyCursor < entries.value.length &&
      !cancelRequested.value &&
      retryAfterSeconds.value === 0
    ) {
      const entry = entries.value[applyCursor];
      if (
        entry.state === "not_sent" &&
        entry.preview &&
        entry.selectedFields.length
      ) {
        entry.state = "ready";
      }
      if (entry.state !== "ready" || !entry.selectedFields.length) {
        applyCursor++;
        continue;
      }
      entry.state = "applying";
      try {
        const result: EnrichmentApply = await applyBookEnrichment(
          entry.book.id,
          entry.preview!.preview_token,
          entry.selectedFields,
        );
        applyResponseCooldown(result);
        entry.coverRetry =
          result.cover_status === "failed" &&
          entry.selectedFields.includes("cover_url");
        const hasUnappliedFields =
          result.preserved.length > 0 || result.conflicts.length > 0;
        entry.state =
          entry.coverRetry || hasUnappliedFields ? "partial" : "applied";
        if (entry.coverRetry) {
          const appliedMetadata = result.applied.filter(
            (field) => field !== "cover_url",
          );
          entry.message = appliedMetadata.length
            ? `Metadados aplicados (${fieldNames(appliedMetadata)}); a capa falhou. Você pode tentar somente a capa.`
            : "A capa falhou e nenhum metadado foi aplicado. Você pode tentar somente a capa.";
        } else if (hasUnappliedFields) {
          const details = [
            result.preserved.length
              ? `preservados: ${fieldNames(result.preserved)}`
              : "",
            result.conflicts.length
              ? `conflitos: ${fieldNames(result.conflicts)}`
              : "",
          ]
            .filter(Boolean)
            .join("; ");
          entry.message = result.applied.length
            ? `Campos aplicados (${fieldNames(result.applied)}); ${details}.`
            : `Nenhum campo foi aplicado; ${details}.`;
        } else {
          entry.message = result.applied.length
            ? `Campos aplicados: ${fieldNames(result.applied)}.`
            : "Nenhum campo foi aplicado.";
        }
        entry.selectedFields = [];
      } catch (cause) {
        entry.message = (cause as Error).message;
        if (cause instanceof ApiError && cause.retryAfterSeconds) {
          updateCooldown(cause.retryAfterSeconds);
          entry.state = "ready";
          break;
        }
        entry.state = "failed";
        applyCursor++;
        continue;
      }
      applyCursor++;
      if (retryAfterSeconds.value) break;
    }
    markPendingNotSent();
  } finally {
    applying.value = false;
  }
}

function confirmBatch() {
  if (!canConfirm.value) return;
  if (!confirmedBatch.value) {
    const count = entries.value.filter(
      (entry) => entry.state === "ready" && entry.selectedFields.length,
    ).length;
    if (!window.confirm(`Aplicar os campos selecionados em ${count} livro(s)?`))
      return;
    confirmedBatch.value = true;
  }
  void applyRemaining();
}

function cancelRemainingApplies() {
  cancelRequested.value = true;
}

async function retryCover(entry: BatchEntry) {
  if (!entry.preview || retryAfterSeconds.value) return;
  try {
    const result = await applyBookEnrichment(
      entry.book.id,
      entry.preview.preview_token,
      ["cover_url"],
    );
    applyResponseCooldown(result);
    if (result.cover_status === "applied") {
      entry.coverRetry = false;
      entry.state = "applied";
      entry.message =
        "Capa aplicada; os metadados anteriores foram preservados.";
    } else if (result.cover_status === "preserved") {
      entry.coverRetry = false;
      entry.state = "partial";
      entry.message = "Uma capa existente foi preservada.";
    } else {
      entry.message =
        "A capa continua indisponível; os metadados anteriores foram preservados.";
    }
  } catch (cause) {
    entry.message = (cause as Error).message;
    if (cause instanceof ApiError && cause.retryAfterSeconds)
      updateCooldown(cause.retryAfterSeconds);
    else if (
      cause instanceof ApiError &&
      [400, 422].includes(cause.status || 0)
    ) {
      entry.coverRetry = false;
      entry.message =
        "A prévia expirou ou os dados mudaram. Gere uma nova prévia para tentar outra capa.";
    }
  }
}

async function refreshCatalog() {
  await loadCatalog();
  selectedIds.value = [];
  entries.value = [];
  confirmedBatch.value = false;
  prepareCursor = 0;
  applyCursor = 0;
}

onMounted(loadCatalog);
onBeforeUnmount(() => {
  cancelRequested.value = true;
  if (retryTimer) clearInterval(retryTimer);
});
</script>

<template>
  <div class="enrichment-batch-page">
    <header class="page-heading">
      <p class="eyebrow">ENRIQUECIMENTO BIBLIOGRÁFICO</p>
      <h1>Completar dados dos livros</h1>
      <p class="muted">
        Revise cada sugestão e confirme uma única vez. Os livros são consultados
        e aplicados em sequência.
      </p>
    </header>

    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <p v-if="retryAfterSeconds > 0" role="status" class="notice">
      Uma fonte limitou consultas. Aguarde {{ retryAfterSeconds }} s antes de
      continuar.
    </p>

    <section class="batch-catalog" aria-label="Livros incompletos">
      <div class="batch-filters">
        <label
          >Buscar livro<input
            v-model="query"
            class="batch-filter-control"
            type="search"
            placeholder="Título, autor ou ISBN"
        /></label>
        <label
          >Campo ausente<select v-model="missing" class="batch-filter-control">
            <option
              v-for="option in missingOptions"
              :key="option.value"
              :value="option.value"
            >
              {{ option.label }}
            </option>
          </select></label
        >
        <Button
          label="Filtrar"
          icon="pi pi-search"
          :disabled="loadingCatalog || preparing || applying"
          @click="
            page = 1;
            loadCatalog();
          "
        />
      </div>
      <div class="batch-selection-actions">
        <span
          >{{ selectedCount }} de {{ catalog?.items.length || 0 }} selecionados
          (máximo 10)</span
        >
        <Button
          label="Selecionar todos (máximo 10)"
          aria-label="Selecionar todos (máximo 10)"
          text
          :disabled="loadingCatalog || !catalog?.items.length"
          @click="selectAll"
        />
        <Button
          label="Limpar seleção"
          text
          :disabled="!selectedCount"
          @click="selectedIds = []"
        />
      </div>
      <p v-if="loadingCatalog" role="status" class="muted">
        Carregando livros incompletos…
      </p>
      <p v-else-if="!catalog?.items.length" class="muted">
        Nenhum livro incompleto encontrado com este filtro.
      </p>
      <ul v-else class="batch-book-list">
        <li v-for="book in catalog.items" :key="book.id">
          <label>
            <input
              type="checkbox"
              :data-book-id="book.id"
              :aria-label="`Selecionar ${book.title}`"
              :checked="selectedIds.includes(book.id)"
              :disabled="
                (!selectedIds.includes(book.id) && selectedCount >= 10) ||
                preparing ||
                applying
              "
              @change="
                toggleBook(book.id, ($event.target as HTMLInputElement).checked)
              "
            />
            <span
              ><strong>{{ book.title }}</strong
              ><small>{{
                book.authors.join(", ") || "Autoria desconhecida"
              }}</small></span
            >
          </label>
          <span class="missing-summary">{{
            book.missing_fields.map((field) => labels[field]).join(", ")
          }}</span>
        </li>
      </ul>
      <div class="batch-actions">
        <Button
          label="Gerar prévias selecionadas"
          aria-label="Gerar prévias selecionadas"
          icon="pi pi-search"
          class="primary"
          :loading="preparing"
          :disabled="!canPrepare"
          @click="prepareSelected"
        />
        <Button
          v-if="
            entries.length && !confirmedBatch && prepareCursor < entries.length
          "
          label="Continuar prévias"
          :disabled="preparing || retryAfterSeconds > 0"
          @click="prepareRemaining"
        />
        <Button
          label="Atualizar incompletos"
          icon="pi pi-refresh"
          text
          :disabled="loadingCatalog || preparing || applying"
          @click="refreshCatalog"
        />
      </div>
    </section>

    <section
      v-if="entries.length"
      class="batch-review"
      aria-label="Revisão coletiva"
    >
      <h2>Revisão do lote</h2>
      <p v-if="!confirmedBatch" class="muted">
        Nenhum candidato é selecionado automaticamente. Marque os campos
        desejados em cada livro.
      </p>
      <article
        v-for="entry in entries"
        :key="entry.book.id"
        class="batch-book-review"
      >
        <header>
          <div>
            <h3>{{ entry.book.title }}</h3>
            <span class="muted"
              >ISBN {{ entry.book.isbn || "não informado" }}</span
            >
          </div>
          <span class="batch-state">{{
            entry.state === "edition_required"
              ? "Seleção necessária"
              : entry.state
          }}</span>
        </header>
        <p v-if="entry.message" role="status" class="muted">
          {{ entry.message }}
        </p>
        <section
          v-if="entry.state === 'edition_required'"
          class="batch-edition-choice"
        >
          <h4>Selecione uma edição para {{ entry.book.title }}</h4>
          <article v-for="edition in entry.editions" :key="edition.edition_ref">
            <strong>{{
              String(edition.attributes.title || "Edição sem título")
            }}</strong>
            <span>{{
              Array.isArray(edition.attributes.authors)
                ? edition.attributes.authors.join(", ")
                : "Autoria desconhecida"
            }}</span>
            <span
              >ISBN
              {{ String(edition.attributes.isbn || "não informado") }}</span
            >
            <Button
              :label="`Selecionar ${String(edition.attributes.title || 'edição')} para ${entry.book.title}`"
              :aria-label="`Selecionar ${String(edition.attributes.title || 'edição')} para ${entry.book.title}`"
              :disabled="preparing || retryAfterSeconds > 0"
              @click="chooseEdition(entry.book.id, edition)"
            />
          </article>
        </section>
        <div v-if="entry.preview" class="batch-field-list">
          <article
            v-for="field in entry.book.missing_fields"
            :key="field"
            class="batch-field"
          >
            <template
              v-if="entry.preview.per_field[field]?.status === 'candidate'"
            >
              <label>
                <input
                  type="checkbox"
                  :aria-label="`Aplicar ${labels[field]} ${entry.book.id}`"
                  :checked="entry.selectedFields.includes(field)"
                  :disabled="
                    applying || retryAfterSeconds > 0 || confirmedBatch
                  "
                  @change="
                    toggleField(
                      entry,
                      field,
                      ($event.target as HTMLInputElement).checked,
                    )
                  "
                />
                <span
                  ><strong>{{ labels[field] }}</strong
                  >:
                  {{ String(entry.preview.per_field[field].candidate) }}</span
                >
              </label>
              <small
                >Atual:
                {{
                  Array.isArray(entry.preview.per_field[field].current)
                    ? entry.preview.per_field[field].current.join(", ")
                    : String(
                        entry.preview.per_field[field].current ??
                          "Não informado",
                      )
                }}</small
              >
              <small
                >Fonte:
                {{
                  sourceName(entry.preview.per_field[field].provenance)
                }}</small
              >
            </template>
            <span v-else class="muted"
              >{{ labels[field] }}:
              {{
                entry.preview.per_field[field]?.status === "preserved"
                  ? "valor atual preservado"
                  : entry.preview.per_field[field]?.status === "inconclusive"
                    ? "inconclusivo"
                    : "sem candidato"
              }}</span
            >
          </article>
        </div>
        <Button
          v-if="entry.coverRetry"
          :label="`Tentar novamente a capa de ${entry.book.title}`"
          :aria-label="`Tentar novamente a capa de ${entry.book.title}`"
          icon="pi pi-refresh"
          :disabled="applying || retryAfterSeconds > 0"
          @click="retryCover(entry)"
        />
      </article>
      <div class="batch-actions">
        <Button
          v-if="!confirmedBatch"
          label="Confirmar aplicação do lote"
          aria-label="Confirmar aplicação do lote"
          class="primary"
          :disabled="!canConfirm"
          @click="confirmBatch"
        />
        <Button
          v-else-if="applying"
          label="Cancelar aplicações restantes"
          aria-label="Cancelar aplicações restantes"
          text
          @click="cancelRemainingApplies"
        />
        <Button
          v-else-if="retryAfterSeconds === 0 && applyCursor < entries.length"
          label="Continuar aplicações"
          :disabled="applying"
          @click="applyRemaining"
        />
      </div>
      <EnrichmentBatchProgress
        :entries="entries"
        :completed="completedCount"
        :total="entries.length"
      />
    </section>
  </div>
</template>

<style scoped>
.enrichment-batch-page {
  max-width: 1050px;
  margin: 0 auto;
  padding: 20px 16px 48px;
}
.page-heading {
  margin-bottom: 24px;
}
.page-heading h1 {
  margin: 0 0 8px;
}
.batch-catalog,
.batch-book-review {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: clamp(12px, 3vw, 20px);
}
.batch-filters {
  display: grid;
  grid-template-columns: minmax(180px, 1fr) minmax(180px, 0.7fr) auto;
  align-items: end;
  gap: 12px;
}
.batch-filters label {
  display: grid;
  gap: 6px;
}
.batch-filter-control {
  min-height: 42px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  color: inherit;
  font: inherit;
}
.batch-selection-actions,
.batch-actions,
.batch-book-review header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.batch-selection-actions {
  margin-top: 14px;
}
.batch-book-list {
  display: grid;
  gap: 8px;
  padding: 0;
  list-style: none;
}
.batch-book-list li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 0;
  border-bottom: 1px solid var(--border);
}
.batch-book-list label {
  display: flex;
  align-items: center;
  gap: 10px;
}
.batch-book-list label span {
  display: grid;
  gap: 2px;
}
.batch-book-list small,
.missing-summary,
.batch-state,
.batch-field small {
  color: var(--muted);
}
.missing-summary {
  text-align: right;
}
.batch-review {
  margin-top: 28px;
}
.batch-book-review {
  margin: 14px 0;
}
.batch-book-review h3 {
  margin: 0;
}
.batch-state {
  text-transform: capitalize;
}
.batch-edition-choice {
  display: grid;
  gap: 10px;
}
.batch-edition-choice article {
  display: grid;
  gap: 6px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
}
.batch-field-list {
  display: grid;
  gap: 8px;
  margin-top: 12px;
}
.batch-field {
  display: grid;
  gap: 4px;
  padding: 10px;
  background: var(--surface-raised, #f6f7f5);
  border-radius: 7px;
  overflow-wrap: anywhere;
}
.batch-field label {
  display: flex;
  align-items: start;
  gap: 8px;
}
.batch-actions {
  justify-content: flex-end;
  margin-top: 16px;
}
@media (max-width: 700px) {
  .batch-filters {
    grid-template-columns: 1fr;
  }
  .batch-book-list li {
    align-items: flex-start;
    flex-direction: column;
  }
  .missing-summary {
    text-align: left;
    margin-left: 28px;
  }
}
</style>
