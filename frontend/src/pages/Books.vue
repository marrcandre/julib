<script setup lang="ts">
import {
  readCatalogOrder,
  writeCatalogOrder,
  type Situation,
} from "../catalog-options";
import CatalogPagination from "../components/CatalogPagination.vue";
import MetadataFieldReview from "../components/MetadataFieldReview.vue";
import {
  pageForOffset,
  sizeForLayout,
  readPagePreferences,
  savePagePreferences,
} from "../pagination";
import BookCredits from "../components/BookCredits.vue";
import SourceAttribution from "../components/SourceAttribution.vue";
import CatalogToolbar, {
  type CatalogView,
  type CatalogFilters,
} from "../components/CatalogToolbar.vue";
import { readCoverColumns, writeCoverColumns } from "../catalog-preferences";
import { useToast } from "primevue/usetoast";
import {
  ref,
  onMounted,
  onUnmounted,
  nextTick,
  watch,
  inject,
  computed,
  type Ref,
} from "vue";
import {
  canonicalIsbn,
  isbnFromBarcode,
  normalizeIsbn,
  trimIsbnWhitespace,
} from "../isbn";
import {
  acceptSuggestion,
  createFieldStates,
  fieldStatesFromExternalValues,
  invalidateFieldIdentity,
  markFieldManual,
  metadataFields,
  normalizeAuthors,
  provenanceForPayload,
  rejectSuggestion,
  restorePrevious,
  reviewCandidateFields,
  type MetadataField,
  type FieldProvenance,
  type MetadataValue,
} from "../registration-fields";
import { useRoute, useRouter, onBeforeRouteLeave } from "vue-router";
import {
  readCatalogQuery,
  catalogQuery,
  saveCatalogPosition,
  catalogPosition,
} from "../catalog-navigation";
import Button from "primevue/button";
import Dialog from "primevue/dialog";
import InputText from "primevue/inputtext";
import InputNumber from "primevue/inputnumber";
import Select from "primevue/select";
import MultiSelect from "primevue/multiselect";
import ProgressSpinner from "primevue/progressspinner";
import BookCard from "../components/BookCard.vue";
import {
  api,
  ApiError,
  post,
  locationLabel,
  type Book,
  type SearchCandidate,
  type Location,
  type Tag,
  type Session,
} from "../api";
import {
  clearRegistrationReconciliation,
  clearRegistrationOutbox,
  createRegistrationEnvelope,
  isValidRegistrationReceipt,
  markRegistrationReconciliation,
  prepareRegistrationAttempt,
  readRegistrationReconciliation,
  readRegistrationOutbox,
  registrationOutboxKey,
  writeRegistrationOutbox,
  type RegistrationContext,
  type RegistrationEnvelope,
  type RegistrationIn,
} from "../registration-outbox";
import {
  BrowserMultiFormatReader,
  type IScannerControls,
} from "@zxing/browser";
const session = inject<Ref<Session | null>>("session");
const gridMedia = window.matchMedia("(max-width: 800px)");
const gridMobile = ref(gridMedia.matches);
const savedPagination = readPagePreferences(session?.value?.user_id);
const rows = ref(savedPagination.rows),
  listSize = ref(savedPagination.listSize);
const resultsRoot = ref<HTMLElement>();
let catalogReady = false;
let disposed = false;
let registrationGeneration = 0;
const catalogLoaded = ref(false);
const catalogUpdating = ref(false);
const catalogError = ref("");
const updateGridMedia = () => {
  gridMobile.value = gridMedia.matches;
};
onMounted(() => gridMedia.addEventListener("change", updateGridMedia));
onUnmounted(() => gridMedia.removeEventListener("change", updateGridMedia));
const catalogView = ref<CatalogView>(session?.value?.catalog_view || "covers");
const coverColumns = ref(
  readCoverColumns(
    session?.value?.user_id,
    window.matchMedia("(max-width: 800px)").matches,
  ),
);
const requestedSize = computed(() =>
  sizeForLayout(
    catalogView.value,
    rows.value,
    coverColumns.value,
    gridMobile.value,
    listSize.value,
  ),
);
const pageSize = ref(requestedSize.value);
watch([rows, listSize], () =>
  savePagePreferences(session?.value?.user_id, {
    rows: rows.value,
    listSize: listSize.value,
  }),
);
const scope = computed(() =>
  statuses.value.length === 1 && statuses.value[0] === "wishlist"
    ? ("wishlist" as const)
    : ("collection" as const),
);
const registrationTarget = ref<"collection" | "wishlist">("collection");
const densitySaved = ref(true);
watch(coverColumns, (value) => {
  densitySaved.value = writeCoverColumns(session?.value?.user_id, value);
});
let preferenceSave = Promise.resolve();
let preferenceVersion = 0;
watch(catalogView, (view) => {
  const version = ++preferenceVersion;
  preferenceSave = preferenceSave
    .then(async () => {
      const saved = await api<{
        catalog_view: CatalogView;
        cover_columns: number;
      }>("/preferences/catalog", {
        method: "PUT",
        body: JSON.stringify({
          catalog_view: view,
          cover_columns: session?.value?.cover_columns || 7,
        }),
      });
      if (session?.value && version === preferenceVersion)
        Object.assign(session.value, saved);
    })
    .catch(() => {
      error.value =
        "Não foi possível salvar sua preferência de visualização. Tente novamente.";
    });
});
let searchTimer: ReturnType<typeof setTimeout> | undefined;
let loadVersion = 0;
const enriching = ref(false);
type RegistrationOutboxStatus =
  | "no-context"
  | "ready"
  | "pending"
  | "reconcile"
  | "corrupt"
  | "unavailable"
  | "cleanup";
const pendingRegistration = ref<RegistrationEnvelope | null>(null);
const registrationOutboxStatus = ref<RegistrationOutboxStatus>("no-context");
const operationKey = ref<string>(crypto.randomUUID());
const router = useRouter();
const route = useRoute(),
  books = ref<Book[]>([]),
  locations = ref<Location[]>([]),
  tags = ref<Tag[]>([]);
const libraryBooksPath = computed(() =>
  route.params.libraryId
    ? `/bibliotecas/${route.params.libraryId}/livros`
    : "/livros",
);
const registrationContext = computed<RegistrationContext | null>(() => {
  const userId = session?.value?.user_id;
  const rawLibraryId = String(route.params.libraryId || "");
  if (
    !Number.isSafeInteger(userId) ||
    (userId ?? 0) < 1 ||
    !/^[1-9]\d*$/.test(rawLibraryId)
  )
    return null;
  const libraryId = Number(rawLibraryId);
  return Number.isSafeInteger(libraryId)
    ? { userId: userId as number, libraryId }
    : null;
});
const registrationScopeKey = computed(() => {
  const context = registrationContext.value;
  return context ? registrationOutboxKey(context) : "";
});
const initialCatalog = readCatalogQuery(
  route.query,
  readCatalogOrder(session?.value?.user_id),
);
const startNew = !!route.query.novo;
const q = ref(initialCatalog.q),
  tag = ref<number | null>(initialCatalog.tag),
  loc = ref<number | null>(initialCatalog.location),
  statuses = ref<Situation[]>(initialCatalog.statuses),
  order = ref(initialCatalog.order),
  page = ref(
    pageForOffset(
      (initialCatalog.page - 1) * initialCatalog.pageSize,
      pageSize.value,
    ),
  ),
  total = ref(0);
watch(order, (value) => {
  writeCatalogOrder(session?.value?.user_id, value);
  if (route.query.ordem !== value) searchNow();
});
const error = ref(""),
  message = ref(""),
  busy = ref(false),
  formOpen = ref(false),
  copyLocation = ref<number | null>(null),
  acquired = ref(""),
  selectedCopies = ref<number[]>([]);
const bulkOpen = ref(false),
  missingLocation = ref(initialCatalog.missing);
watch(
  formOpen,
  () => {
    registrationGeneration += 1;
  },
  { flush: "sync" },
);
const external = ref(""),
  candidates = ref<SearchCandidate[]>([]),
  candidatesNeedEnrichment = ref(true),
  searching = ref(false),
  metadataReviewMode = ref(false),
  metadataReviewIdentity = ref(""),
  metadataReviewStatus = ref(""),
  metadataReviewStatusEl = ref<HTMLElement>(),
  camera = ref(false),
  video = ref<HTMLVideoElement | null>(null);
let controls: IScannerControls | undefined,
  scanLocked = false,
  cameraAttempt = 0,
  searchGeneration = 0,
  activeSearchKey = "",
  activeSearchController: AbortController | undefined;
const entryMethod = ref<"camera" | "search" | "manual">("search");
const shareOpen = ref(false),
  shareActive = ref(false);
const toast = useToast();
watch(message, (value) => {
  if (!value) return;
  toast.removeAllGroups();
  toast.add({
    severity: value.startsWith("Não foi possível complementar")
      ? "warn"
      : value.startsWith("Nenhum")
        ? "info"
        : "success",
    summary: value,
    life: 3500,
  });
  message.value = "";
});
function searchIdentity(value: string): string {
  const query = trimIsbnWhitespace(value);
  const rawIsbn = query.toLowerCase().startsWith("isbn:")
    ? trimIsbnWhitespace(query.slice(5))
    : query;
  const isbn = normalizeIsbn(rawIsbn);
  return isbn ? `isbn:${isbn}` : `text:${query}`;
}
function cancelSearch() {
  searchGeneration += 1;
  activeSearchController?.abort();
  activeSearchController = undefined;
  activeSearchKey = "";
  searching.value = false;
  enriching.value = false;
}
watch(
  external,
  (value) => {
    if (activeSearchController && searchIdentity(value) !== activeSearchKey)
      cancelSearch();
  },
  { flush: "sync" },
);
watch(
  formOpen,
  (open) => {
    if (!open) cancelSearch();
  },
  { flush: "sync" },
);
watch(
  () => route.params.libraryId,
  () => cancelSearch(),
  { flush: "sync" },
);
const currentFilters = computed<CatalogFilters>(() => ({
  tag: tag.value,
  location: loc.value,
  statuses: statuses.value,
  missingLocation: missingLocation.value,
}));
function applyFilters(filters: CatalogFilters) {
  tag.value = filters.tag;
  loc.value = filters.location;
  statuses.value = filters.statuses;
  selectedCopies.value = [];
  missingLocation.value = filters.missingLocation;
  searchNow();
}
function addBook(method: "camera" | "search" | "manual") {
  entryMethod.value = method;
  newBook();
  if (method === "camera") void startCamera();
}
async function openShare() {
  shareUrl.value = "";
  shareOpen.value = true;
  shareActive.value = false;
  await run(async () => {
    const data = await api<{ active: boolean }>("/share/manage");
    shareActive.value = data.active;
  });
}
async function copyShareLink() {
  try {
    await navigator.clipboard.writeText(shareUrl.value);
    message.value = "Link copiado.";
  } catch {
    error.value =
      "Não foi possível copiar. Selecione o link e copie manualmente.";
  }
}
const stateLabels: Record<string, string> = {
  sold: "Vendido",
  donated: "Doado",
  lost: "Perdido",
};
function confirmMove() {
  if (window.confirm("Confirmar mudança dos exemplares selecionados?"))
    void moveCopies();
}
const blank = () => ({
  title: "",
  subtitle: "",
  description: "",
  subjectsText: "",
  authors: "",
  isbn: "",
  publisher: "",
  edition: "",
  year: "",
  page_count: null as number | null,
  language: "",
  cover_url: "",
  metadata_attribution_name: "",
  metadata_attribution_url: "",
  attribution_name: "",
  attribution_url: "",
  source: "",
  source_id: "",
  tag_ids: [] as number[],
});
const form = ref(blank()),
  newTag = ref(""),
  shareUrl = ref("");
const fieldStates = ref(createFieldStates());
function registrationStorage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}
function refreshRegistrationOutbox() {
  const context = registrationContext.value;
  pendingRegistration.value = null;
  if (!context) {
    registrationOutboxStatus.value = "no-context";
    return;
  }
  const result = readRegistrationOutbox(registrationStorage(), context);
  const reconciliation = readRegistrationReconciliation(
    registrationStorage(),
    context,
  );
  if (result.kind === "empty") {
    if (
      reconciliation.kind === "attempted" ||
      reconciliation.kind === "marked"
    ) {
      registrationOutboxStatus.value = "reconcile";
    } else if (reconciliation.kind === "invalid") {
      registrationOutboxStatus.value = "corrupt";
    } else if (reconciliation.kind === "unavailable") {
      registrationOutboxStatus.value = "unavailable";
    } else registrationOutboxStatus.value = "ready";
  } else if (result.kind === "valid") {
    pendingRegistration.value = result.envelope;
    if (
      reconciliation.kind === "empty" ||
      (reconciliation.kind === "attempted" &&
        reconciliation.key === result.envelope.key)
    ) {
      registrationOutboxStatus.value = "pending";
    } else if (
      reconciliation.kind === "marked" &&
      reconciliation.key === result.envelope.key
    ) {
      registrationOutboxStatus.value = "reconcile";
    } else {
      registrationOutboxStatus.value =
        reconciliation.kind === "unavailable" ? "unavailable" : "corrupt";
    }
    operationKey.value = result.envelope.key;
  } else {
    registrationOutboxStatus.value =
      result.kind === "invalid" || reconciliation.kind === "invalid"
        ? "corrupt"
        : "unavailable";
  }
}
const registrationOutboxMessage = computed(() => {
  switch (registrationOutboxStatus.value) {
    case "pending":
      return "Um cadastro ainda não foi confirmado. Ele não será repetido automaticamente.";
    case "reconcile":
      return "O recibo indica dados diferentes ou um cadastro removido. Confira o catálogo antes de descartar esta pendência.";
    case "corrupt":
      return "A pendência local não pôde ser validada. Confira o catálogo antes de descartá-la.";
    case "unavailable":
      return "Não foi possível acessar o armazenamento desta sessão. O cadastro está bloqueado para evitar duplicidade.";
    case "cleanup":
      return "O cadastro foi confirmado, mas a pendência local não pôde ser removida. Confira o catálogo antes de continuar.";
    case "no-context":
      return "Não foi possível confirmar usuário e biblioteca ativos. O cadastro está bloqueado.";
    case "ready":
      return "";
  }
});
const registrationFieldsLocked = computed(
  () =>
    busy.value ||
    ["pending", "reconcile", "corrupt", "cleanup"].includes(
      registrationOutboxStatus.value,
    ),
);
const registrationLookupBlocked = computed(
  () =>
    busy.value ||
    ["pending", "reconcile", "corrupt", "cleanup"].includes(
      registrationOutboxStatus.value,
    ),
);
const registrationCanSubmit = computed(() =>
  ["ready", "pending"].includes(registrationOutboxStatus.value),
);
watch(
  registrationScopeKey,
  (key, previous) => {
    if (previous && key !== previous) {
      cancelSearch();
      formOpen.value = false;
      form.value = blank();
      fieldStates.value = createFieldStates();
      candidates.value = [];
      metadataReviewMode.value = false;
      metadataReviewIdentity.value = "";
      metadataReviewStatus.value = "";
    }
    refreshRegistrationOutbox();
  },
  { immediate: true, flush: "sync" },
);
const pendingSuggestionFields = computed(() =>
  metadataFields.filter((field) => !!fieldStates.value[field].suggestion),
);
let applyingExternalFields = false;
const metadataFormValue: Record<MetadataField, () => MetadataValue> = {
  title: () => form.value.title,
  subtitle: () => form.value.subtitle,
  authors: () => form.value.authors,
  publisher: () => form.value.publisher,
  year: () => form.value.year,
  language: () => form.value.language,
  edition: () => form.value.edition,
  page_count: () => form.value.page_count,
  description: () => form.value.description,
  subjects: () => form.value.subjectsText,
  cover_url: () => form.value.cover_url,
};
watch(
  () => form.value.isbn,
  (value, previous) => {
    const normalized = normalizeIsbn(value);
    const identity = normalized ? `isbn:${normalized}` : "";
    for (const field of metadataFields) {
      const state = fieldStates.value[field];
      if (state.suggestion && state.suggestion.identity !== identity)
        fieldStates.value[field] = rejectSuggestion(state);
    }
    if (
      metadataReviewMode.value &&
      searchIdentity(value) !== metadataReviewIdentity.value
    ) {
      metadataReviewMode.value = false;
      metadataReviewIdentity.value = "";
      metadataReviewStatus.value = "";
      candidates.value = [];
    }
    if (
      activeSearchController &&
      searchIdentity(value) !== searchIdentity(previous)
    )
      cancelSearch();
  },
  { flush: "sync" },
);
watch(
  () => metadataFields.map((field) => metadataFormValue[field]()),
  (values, previous) => {
    if (applyingExternalFields) return;
    metadataFields.forEach((field, index) => {
      if (values[index] !== previous[index])
        fieldStates.value[field] = markFieldManual(fieldStates.value[field]);
    });
  },
  { flush: "sync" },
);
function currentMetadataValues(): Record<MetadataField, MetadataValue> {
  return Object.fromEntries(
    metadataFields.map((field) => [field, metadataFormValue[field]()]),
  ) as Record<MetadataField, MetadataValue>;
}
const metadataFormKeys: Record<MetadataField, keyof typeof form.value> = {
  title: "title",
  subtitle: "subtitle",
  authors: "authors",
  publisher: "publisher",
  year: "year",
  language: "language",
  edition: "edition",
  page_count: "page_count",
  description: "description",
  subjects: "subjectsText",
  cover_url: "cover_url",
};
const metadataFieldLabels: Record<MetadataField, string> = {
  title: "Título",
  subtitle: "Subtítulo",
  authors: "Autores",
  publisher: "Editora",
  year: "Ano",
  language: "Idioma",
  edition: "Edição",
  page_count: "Número de páginas",
  description: "Sinopse",
  subjects: "Categorias / Assuntos",
  cover_url: "URL da capa",
};
function setMetadataFieldValue(field: MetadataField, value: MetadataValue) {
  applyingExternalFields = true;
  form.value = {
    ...form.value,
    [metadataFormKeys[field]]: value,
  } as typeof form.value;
  applyingExternalFields = false;
}
function reconcileRegistrationIdentity() {
  const normalized = normalizeIsbn(form.value.isbn);
  const identity = normalized ? `isbn:${normalized}` : "";
  const nextForm = { ...form.value } as Record<string, unknown>;
  const nextStates = { ...fieldStates.value };
  let removedExternalMetadata = false;
  for (const field of metadataFields) {
    const state = nextStates[field];
    if (
      state.origin === "external" &&
      state.identity?.startsWith("isbn:") &&
      state.identity !== identity
    ) {
      const invalidated = invalidateFieldIdentity(
        state,
        metadataFormValue[field](),
        field === "page_count" ? null : "",
      );
      nextForm[metadataFormKeys[field]] =
        invalidated.value ?? (field === "page_count" ? null : "");
      nextStates[field] = invalidated.state;
      removedExternalMetadata = true;
    }
  }
  if (removedExternalMetadata) {
    nextForm.source = "";
    nextForm.source_id = "";
  }
  applyingExternalFields = true;
  form.value = nextForm as typeof form.value;
  applyingExternalFields = false;
  fieldStates.value = nextStates;
}
function announceMetadataReview(message: string) {
  metadataReviewStatus.value = message;
  void nextTick(() => metadataReviewStatusEl.value?.focus());
}
function acceptFieldSuggestion(field: MetadataField, announce = true): boolean {
  if (!fieldStates.value[field].suggestion) return false;
  const accepted = acceptSuggestion(
    fieldStates.value[field],
    metadataFormValue[field](),
  );
  fieldStates.value[field] = accepted.state;
  setMetadataFieldValue(field, accepted.value);
  if (announce)
    announceMetadataReview(
      `Sugestão para ${metadataFieldLabels[field]} aplicada.`,
    );
  return true;
}
function rejectFieldSuggestion(field: MetadataField) {
  if (!fieldStates.value[field].suggestion) return;
  fieldStates.value[field] = rejectSuggestion(fieldStates.value[field]);
  announceMetadataReview(
    `Sugestão para ${metadataFieldLabels[field]} mantida.`,
  );
}
function undoFieldSuggestion(field: MetadataField) {
  if (!fieldStates.value[field].previous) return;
  const restored = restorePrevious(fieldStates.value[field]);
  fieldStates.value[field] = restored.state;
  if (restored.value !== undefined)
    setMetadataFieldValue(field, restored.value);
  announceMetadataReview(
    `Sugestão para ${metadataFieldLabels[field]} desfeita.`,
  );
}
function acceptAllFieldSuggestions() {
  const count = pendingSuggestionFields.value.filter((field) =>
    acceptFieldSuggestion(field, false),
  ).length;
  if (count) announceMetadataReview(`${count} sugestões aplicadas.`);
}
function isValidCoverPreview(value: string): boolean {
  try {
    const url = new URL(value);
    return (
      url.protocol === "https:" &&
      !!url.hostname &&
      !url.username &&
      !url.password
    );
  } catch {
    return false;
  }
}
const coverPreviewUrl = computed(() => {
  const suggested = fieldStates.value.cover_url.suggestion?.value;
  if (typeof suggested === "string" && isValidCoverPreview(suggested))
    return suggested;
  return isValidCoverPreview(form.value.cover_url) ? form.value.cover_url : "";
});
const coverPreviewIsSuggested = computed(() => {
  const state = fieldStates.value.cover_url;
  return (
    coverPreviewUrl.value === state.suggestion?.value ||
    (state.origin === "external" &&
      !!state.previous &&
      coverPreviewUrl.value === form.value.cover_url)
  );
});
function applyCandidateForReview(candidate: SearchCandidate) {
  const candidateCover = isValidCoverPreview(candidate.cover_url)
    ? candidate.cover_url
    : "";
  const candidateValues: Partial<Record<MetadataField, MetadataValue>> = {
    title: candidate.title,
    subtitle: candidate.subtitle,
    authors: normalizeAuthors(candidate.authors || []).join("; "),
    publisher: candidate.publisher,
    year: candidate.year,
    language: candidate.language,
    edition: candidate.edition,
    page_count: candidate.page_count,
    description: candidate.description,
    subjects: (candidate.subjects || []).join("\n"),
    cover_url: candidateCover,
  };
  const identity =
    metadataReviewIdentity.value || searchIdentity(candidate.isbn);
  const reviewed = reviewCandidateFields(
    currentMetadataValues(),
    fieldStates.value,
    candidateValues,
    candidate.provenance as Partial<Record<MetadataField, FieldProvenance>>,
    identity,
  );
  const nextForm = { ...form.value } as Record<string, unknown>;
  for (const field of metadataFields) {
    const value = reviewed.values[field];
    if (value !== undefined) nextForm[metadataFormKeys[field]] = value;
  }
  applyingExternalFields = true;
  form.value = nextForm as typeof form.value;
  applyingExternalFields = false;
  fieldStates.value = reviewed.states;
  candidates.value = [];
  metadataReviewMode.value = false;
  metadataReviewStatus.value =
    "Campos vazios preenchidos. Revise as sugestões antes de salvar.";
  void nextTick(() => metadataReviewStatusEl.value?.focus());
}
function bibliographicPayload() {
  const { subjectsText, ...bookData } = form.value;
  return {
    ...bookData,
    subjects: subjectsText
      .split(/\r?\n/)
      .map((subject) => subject.trim())
      .filter(Boolean),
    authors: normalizeAuthors(form.value.authors),
    provenance: provenanceForPayload(fieldStates.value),
  };
}
function registrationBody(existingBookId: number | null): RegistrationIn {
  const payload = bibliographicPayload();
  const book: RegistrationIn["book"] = {
    title: payload.title,
    subtitle: payload.subtitle,
    description: payload.description,
    subjects: payload.subjects,
    authors: payload.authors,
    isbn: payload.isbn,
    publisher: payload.publisher,
    edition: payload.edition,
    year: payload.year,
    language: payload.language,
    page_count: payload.page_count,
    cover_url: payload.cover_url,
    source: payload.source,
    source_id: payload.source_id,
    tag_ids: payload.tag_ids,
    provenance: payload.provenance,
  };
  return {
    target: registrationTarget.value,
    key: operationKey.value,
    book,
    existing_book_id: existingBookId,
    location_id:
      registrationTarget.value === "collection" ? copyLocation.value : null,
    acquired_on:
      registrationTarget.value === "collection" ? acquired.value || null : null,
  };
}
function registrationErrorNeedsCatalogCheck(error: unknown): boolean {
  const message = error instanceof Error ? error.message : "";
  return /Esta operação já foi concluída com outros dados|Este cadastro foi excluído ou movido|recibo/i.test(
    message,
  );
}
function isDefinitiveRegistrationRejection(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 422 &&
    !registrationErrorNeedsCatalogCheck(error)
  );
}
function openPendingRegistration() {
  const envelope = pendingRegistration.value;
  if (!envelope) return;
  try {
    const registration = JSON.parse(envelope.body) as RegistrationIn;
    const {
      authors,
      subjects = [],
      provenance,
      ...bookData
    } = registration.book;
    form.value = {
      ...blank(),
      ...bookData,
      authors: authors.join("; "),
      subjectsText: subjects.join("\n"),
      tag_ids: [...(registration.book.tag_ids || [])],
    };
    const identity = normalizeIsbn(registration.book.isbn);
    fieldStates.value = createFieldStates();
    for (const field of metadataFields) {
      const source = provenance?.[field];
      if (source)
        fieldStates.value[field] = {
          origin: "external",
          provenance: source,
          ...(identity ? { identity: `isbn:${identity}` } : {}),
        };
    }
    registrationTarget.value = registration.target;
    copyLocation.value = registration.location_id ?? null;
    acquired.value = registration.acquired_on ?? "";
    operationKey.value = registration.key;
    entryMethod.value = "manual";
    candidates.value = [];
    error.value = "";
    formOpen.value = true;
  } catch {
    registrationOutboxStatus.value = "corrupt";
    error.value = registrationOutboxMessage.value;
    formOpen.value = true;
  }
}
function discardRegistrationAfterCatalogCheck() {
  if (
    !["reconcile", "corrupt", "cleanup"].includes(
      registrationOutboxStatus.value,
    )
  )
    return;
  const context = registrationContext.value;
  if (!context) return;
  if (
    !window.confirm(
      "Confira o catálogo da biblioteca ativa antes de descartar. Se o cadastro já foi concluído, iniciar outro pode criar um exemplar duplicado. Você conferiu?",
    )
  )
    return;
  if (!clearRegistrationOutbox(registrationStorage(), context)) {
    registrationOutboxStatus.value = "unavailable";
    error.value = registrationOutboxMessage.value;
    return;
  }
  pendingRegistration.value = null;
  registrationOutboxStatus.value = "ready";
  operationKey.value = crypto.randomUUID();
  error.value = "";
}
function retryRegistrationOutboxRead() {
  refreshRegistrationOutbox();
  if (registrationOutboxStatus.value === "unavailable")
    error.value = registrationOutboxMessage.value;
}
function registrationAttemptActive(
  context: RegistrationContext,
  generation: number,
) {
  const activeContext = registrationContext.value;
  return (
    !disposed &&
    formOpen.value &&
    generation === registrationGeneration &&
    activeContext?.userId === context.userId &&
    activeContext.libraryId === context.libraryId
  );
}
async function run(fn: () => Promise<void>) {
  error.value = "";
  busy.value = true;
  try {
    await fn();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
watch(requestedSize, async (size) => {
  const elements = [
    ...(resultsRoot.value?.querySelectorAll<HTMLElement>("[data-book-id]") ||
      []),
  ];
  const index = Math.max(
    0,
    elements.findIndex((el) => {
      const box = el.getBoundingClientRect();
      return box.bottom > 0 && box.top < innerHeight;
    }),
  );
  const anchor = books.value[index]?.id;
  const offset = (page.value - 1) * pageSize.value + index;
  pageSize.value = size;
  page.value = pageForOffset(offset, size);
  selectedCopies.value = [];
  if (catalogReady) {
    await refresh();
    await nextTick();
    if (pageSize.value === size && anchor)
      resultsRoot.value
        ?.querySelector<HTMLElement>(`[data-book-id="${anchor}"]`)
        ?.scrollIntoView({ block: "nearest" });
  }
});
function pageHref(target: number) {
  return router.resolve({
    path: libraryBooksPath.value,
    query: catalogQuery({ ...catalogState(), page: target }),
  }).fullPath;
}
async function selectPage(target: number) {
  if (catalogUpdating.value || target === page.value) return;
  page.value = target;
  selectedCopies.value = [];
  await router.push(pageHref(target));
  await refresh();
  await nextTick();
  window.scrollTo({ top: 0, behavior: "instant" as ScrollBehavior });
}
function catalogState() {
  return {
    q: q.value,
    tag: tag.value,
    location: loc.value,
    statuses: statuses.value,
    missing: missingLocation.value,
    page: page.value,
    order: order.value,
    pageSize: pageSize.value,
  };
}
const catalogUrl = computed(
  () =>
    router.resolve({
      path: libraryBooksPath.value,
      query: catalogQuery(catalogState()),
    }).fullPath,
);
function bookLink(book: Book) {
  return {
    path: libraryBooksPath.value + "/" + book.id,
    query: { voltar: catalogUrl.value },
  };
}
onBeforeRouteLeave(() => {
  saveCatalogPosition(catalogUrl.value);
});
watch(
  () => route.query,
  (query) => {
    if (route.path !== libraryBooksPath.value) return;
    const state = readCatalogQuery(
      query,
      readCatalogOrder(session?.value?.user_id),
    );
    state.page = pageForOffset(
      (state.page - 1) * state.pageSize,
      requestedSize.value,
    );
    state.pageSize = requestedSize.value;
    if (
      JSON.stringify(catalogQuery(state)) ===
      JSON.stringify(catalogQuery(catalogState()))
    )
      return;
    const changedPage = state.page !== page.value;
    selectedCopies.value = [];
    clearTimeout(searchTimer);
    q.value = state.q;
    tag.value = state.tag;
    loc.value = state.location;
    statuses.value = state.statuses;
    order.value = state.order;
    missingLocation.value = state.missing;
    page.value = state.page;
    pageSize.value = state.pageSize;
    void refresh().then(async () => {
      if (changedPage) {
        await nextTick();
        window.scrollTo({ top: 0, behavior: "instant" as ScrollBehavior });
      }
    });
  },
);
async function load() {
  const version = ++loadVersion;
  catalogError.value = "";
  catalogUpdating.value = true;
  const path = catalogUrl.value;
  if (route.path === libraryBooksPath.value && route.fullPath !== path)
    void router.replace(path);
  const searchValue = q.value;
  const params = new URLSearchParams({
    q: q.value,
    page: String(page.value),
    page_size: String(pageSize.value),
    statuses: statuses.value.join(","),
    order: order.value,
  });
  if (missingLocation.value) params.set("missing_location", "true");
  if (tag.value) params.set("tag_id", String(tag.value));
  if (loc.value) params.set("location_id", String(loc.value));
  try {
    const data = await api<{ items: Book[]; total: number; page?: number }>(
      "/books?" + params,
    );
    if (disposed || version !== loadVersion || searchValue !== q.value) return;
    books.value = data.items;
    total.value = data.total;
    catalogLoaded.value = true;
    const clamped =
      data.page ||
      Math.min(page.value, Math.max(1, Math.ceil(data.total / pageSize.value)));
    if (clamped !== page.value) {
      page.value = clamped;
      void router.replace(catalogUrl.value);
    }
  } catch (cause) {
    if (disposed || version !== loadVersion || searchValue !== q.value) return;
    catalogError.value =
      (cause as Error).message || "Não foi possível carregar o catálogo.";
  } finally {
    if (!disposed && version === loadVersion) catalogUpdating.value = false;
    if (!disposed && version === loadVersion) catalogLoaded.value = true;
  }
}
async function refresh() {
  clearTimeout(searchTimer);
  await load();
}
function newBook() {
  cancelSearch();
  enriching.value = false;
  if (pendingRegistration.value) {
    openPendingRegistration();
    return;
  }
  operationKey.value = crypto.randomUUID();
  registrationTarget.value = scope.value;
  fieldStates.value = createFieldStates();
  form.value = blank();
  candidates.value = [];
  metadataReviewMode.value = false;
  metadataReviewIdentity.value = "";
  metadataReviewStatus.value = "";
  error.value =
    registrationOutboxStatus.value === "ready"
      ? ""
      : registrationOutboxMessage.value;
  formOpen.value = true;
}
async function searchMetadata() {
  if (registrationLookupBlocked.value) return;
  reconcileRegistrationIdentity();
  const isbn = normalizeIsbn(form.value.isbn);
  if (!isbn) return;
  const identity = `isbn:${isbn}`;
  metadataReviewMode.value = true;
  metadataReviewIdentity.value = identity;
  metadataReviewStatus.value = "Buscando metadados para este ISBN…";
  candidates.value = [];
  error.value = "";
  const result = await find(identity);
  if (result === "cancelled") {
    if (metadataReviewIdentity.value === identity && metadataReviewMode.value)
      metadataReviewStatus.value =
        "Busca cancelada. Seus dados manuais foram mantidos.";
    return;
  }
  if (result === "coalesced") return;
  if (metadataReviewIdentity.value !== identity || !metadataReviewMode.value)
    return;
  metadataReviewStatus.value = error.value
    ? "A busca falhou. Seus dados manuais foram mantidos."
    : candidates.value.length
      ? `${candidates.value.length} resultado(s). Selecione um para revisar os campos.`
      : "Nenhum resultado. Seus dados manuais foram mantidos.";
}
async function findExternal() {
  if (registrationLookupBlocked.value) return;
  reconcileRegistrationIdentity();
  metadataReviewMode.value = false;
  metadataReviewIdentity.value = "";
  metadataReviewStatus.value = "";
  await find();
}
async function find(
  queryValue = external.value,
): Promise<"completed" | "cancelled" | "coalesced"> {
  if (registrationLookupBlocked.value) return "cancelled";
  const query = trimIsbnWhitespace(queryValue);
  const rawIsbn = query.toLowerCase().startsWith("isbn:")
    ? trimIsbnWhitespace(query.slice(5))
    : query;
  const needsEnrichment = normalizeIsbn(rawIsbn) === null;
  const identity = searchIdentity(queryValue);
  if (activeSearchController && activeSearchKey === identity)
    return "coalesced";
  cancelSearch();
  const generation = searchGeneration;
  const controller = new AbortController();
  activeSearchController = controller;
  activeSearchKey = identity;
  searching.value = true;
  error.value = "";
  let result: "completed" | "cancelled" = "cancelled";
  try {
    const results = await api<SearchCandidate[]>(
      "/search?q=" + encodeURIComponent(queryValue),
      { signal: controller.signal },
    );
    if (generation !== searchGeneration || !formOpen.value) return "cancelled";
    candidates.value = results;
    candidatesNeedEnrichment.value = needsEnrichment;
    if (!candidates.value.length)
      message.value = "Nenhum resultado. Você pode cadastrar manualmente.";
    result = "completed";
  } catch (e) {
    if (generation !== searchGeneration || controller.signal.aborted)
      return "cancelled";
    error.value = (e as Error).message;
    result = "completed";
  } finally {
    if (generation === searchGeneration) {
      activeSearchController = undefined;
      activeSearchKey = "";
      searching.value = false;
    }
  }
  return result;
}
async function useCandidate(candidate: SearchCandidate) {
  if (registrationLookupBlocked.value) return;
  if (metadataReviewMode.value) {
    cancelSearch();
    applyCandidateForReview(candidate);
    return;
  }
  const needsEnrichment = candidatesNeedEnrichment.value;
  cancelSearch();
  const candidateData = { ...candidate };
  delete candidateData.provenance;
  const candidateAuthors = normalizeAuthors(candidateData.authors || []);
  const candidateSubjects = candidateData.subjects || [];
  delete candidateData.authors;
  delete candidateData.subjects;
  const candidateIdentity = searchIdentity(candidate.isbn || external.value);
  const nextForm = {
    ...blank(),
    ...candidateData,
    authors: candidateAuthors.join("; "),
    subjectsText: candidateSubjects.join("\n"),
    source: candidate.source || "",
    source_id: candidate.source_id || "",
    tag_ids: [...form.value.tag_ids],
  };
  applyingExternalFields = true;
  form.value = {
    ...nextForm,
  };
  applyingExternalFields = false;
  fieldStates.value = fieldStatesFromExternalValues(
    candidate.provenance,
    candidateIdentity,
    currentMetadataValues(),
  );
  candidates.value = [];
  if (!needsEnrichment) return;
  const key = operationKey.value;
  const snapshot = JSON.stringify(form.value);
  const fieldStateSnapshot = JSON.stringify(fieldStates.value);
  const generation = searchGeneration;
  const controller = new AbortController();
  activeSearchController = controller;
  activeSearchKey = "";
  enriching.value = true;
  try {
    const enriched = await api<SearchCandidate>("/search/enrich", {
      method: "POST",
      body: JSON.stringify(bibliographicPayload()),
      signal: controller.signal,
    });
    if (
      generation === searchGeneration &&
      !controller.signal.aborted &&
      formOpen.value &&
      key === operationKey.value &&
      JSON.stringify(form.value) === snapshot &&
      JSON.stringify(fieldStates.value) === fieldStateSnapshot
    ) {
      activeSearchController = undefined;
      activeSearchKey = "";
      const enrichedData = { ...enriched };
      delete enrichedData.provenance;
      const enrichedSubjects = enrichedData.subjects?.length
        ? enrichedData.subjects
        : candidateSubjects;
      const enrichedAuthors = normalizeAuthors(
        enrichedData.authors?.length
          ? enrichedData.authors
          : candidate.authors || [],
      );
      delete enrichedData.subjects;
      delete enrichedData.authors;
      const nextForm = {
        ...form.value,
        ...enrichedData,
        authors: enrichedAuthors.join("; "),
        subjectsText: enrichedSubjects.join("\n"),
      };
      const enrichedIsbn = normalizeIsbn(nextForm.isbn);
      const enrichedIdentity = enrichedIsbn
        ? `isbn:${enrichedIsbn}`
        : candidateIdentity;
      applyingExternalFields = true;
      form.value = {
        ...nextForm,
      };
      applyingExternalFields = false;
      fieldStates.value = fieldStatesFromExternalValues(
        enriched.provenance,
        enrichedIdentity,
        currentMetadataValues(),
      );
    }
  } catch {
    if (
      generation === searchGeneration &&
      !controller.signal.aborted &&
      formOpen.value &&
      key === operationKey.value
    )
      message.value =
        "Não foi possível complementar os dados. Confira o cadastro antes de salvar.";
  } finally {
    if (generation === searchGeneration) {
      activeSearchController = undefined;
      activeSearchKey = "";
      enriching.value = false;
    }
  }
}
async function save() {
  if (enriching.value || busy.value) return;
  const generation = registrationGeneration;
  await run(async () => {
    let context = registrationContext.value;
    if (!context) {
      registrationOutboxStatus.value = "no-context";
      throw new Error(registrationOutboxMessage.value);
    }
    if (registrationOutboxStatus.value === "unavailable") {
      refreshRegistrationOutbox();
      context = registrationContext.value;
      if (!context) {
        registrationOutboxStatus.value = "no-context";
        throw new Error(registrationOutboxMessage.value);
      }
    }

    let envelope = pendingRegistration.value;
    const replayedPendingOperation = envelope !== null;
    if (
      registrationOutboxStatus.value !== "ready" &&
      registrationOutboxStatus.value !== "pending"
    )
      throw new Error(registrationOutboxMessage.value);

    if (!envelope) {
      reconcileRegistrationIdentity();
      let existing: Book | undefined;
      if (form.value.isbn) {
        const data = await api<{ items: Book[] }>(
          "/books?scope=all&q=" +
            encodeURIComponent(canonicalIsbn(form.value.isbn)),
        );
        existing = data.items.find(
          (b) => b.isbn === canonicalIsbn(form.value.isbn),
        );
      }
      if (!registrationAttemptActive(context, generation)) return;
      if (
        existing &&
        !confirm(
          registrationTarget.value === "wishlist"
            ? "Este livro já está cadastrado. Mantê-lo nos desejados? Livros do acervo precisam ser movidos pelos detalhes."
            : existing.is_desired
              ? "Este livro está nos desejados. Adicionar um exemplar ao acervo?"
              : `Este livro já tem ${existing.copies.length} exemplar(es). Adicionar outra cópia?`,
        )
      )
        return;
      const registration = registrationBody(existing?.id || null);
      envelope = createRegistrationEnvelope(context, registration);
      if (!envelope)
        throw new Error("Não foi possível validar o cadastro antes de salvar.");
      const stored = writeRegistrationOutbox(
        registrationStorage(),
        context,
        envelope,
      );
      if (stored !== "stored") {
        registrationOutboxStatus.value =
          stored === "invalid" ? "corrupt" : "unavailable";
        throw new Error(
          "Não foi possível preparar o salvamento com segurança.",
        );
      }
      pendingRegistration.value = envelope;
      registrationOutboxStatus.value = "pending";
    } else if (registrationOutboxStatus.value !== "pending") {
      throw new Error(registrationOutboxMessage.value);
    }

    if (!registrationAttemptActive(context, generation)) return;
    const marked = prepareRegistrationAttempt(
      registrationStorage(),
      context,
      envelope,
    );
    if (marked !== "stored") {
      registrationOutboxStatus.value =
        marked === "invalid" ? "corrupt" : "unavailable";
      throw new Error(
        "Não foi possível proteger o cadastro antes do envio. Tente novamente.",
      );
    }
    try {
      const registration = JSON.parse(envelope.body) as RegistrationIn;
      const receipt = await api<unknown>("/registrations", {
        method: "POST",
        body: envelope.body,
      });
      if (
        !isValidRegistrationReceipt(
          receipt,
          registration.target,
          registration.existing_book_id,
        )
      )
        throw new Error(
          "A resposta do recibo não pôde ser validada. Confira o catálogo antes de continuar.",
        );
    } catch (e) {
      const stillSameContext =
        registrationContext.value?.userId === context.userId &&
        registrationContext.value?.libraryId === context.libraryId;
      if (registrationErrorNeedsCatalogCheck(e)) {
        markRegistrationReconciliation(
          registrationStorage(),
          context,
          envelope,
        );
        if (stillSameContext) registrationOutboxStatus.value = "reconcile";
      } else if (
        replayedPendingOperation &&
        isDefinitiveRegistrationRejection(e)
      ) {
        markRegistrationReconciliation(
          registrationStorage(),
          context,
          envelope,
        );
        if (stillSameContext) registrationOutboxStatus.value = "reconcile";
      } else if (isDefinitiveRegistrationRejection(e)) {
        const removed = clearRegistrationOutbox(
          registrationStorage(),
          context,
          envelope.key,
        );
        if (stillSameContext) {
          if (removed) {
            pendingRegistration.value = null;
            registrationOutboxStatus.value = "ready";
            operationKey.value = crypto.randomUUID();
          } else registrationOutboxStatus.value = "cleanup";
        }
      } else {
        const retryAllowed = clearRegistrationReconciliation(
          registrationStorage(),
          context,
          envelope.key,
        );
        if (stillSameContext)
          registrationOutboxStatus.value = retryAllowed
            ? "pending"
            : "reconcile";
      }
      throw e;
    }

    const removed = clearRegistrationOutbox(
      registrationStorage(),
      context,
      envelope.key,
    );
    const stillActive = registrationAttemptActive(context, generation);
    if (stillActive) {
      if (removed) {
        pendingRegistration.value = null;
        registrationOutboxStatus.value = "ready";
        operationKey.value = crypto.randomUUID();
      } else registrationOutboxStatus.value = "cleanup";
    }
    if (!stillActive) return;
    message.value =
      registrationTarget.value === "wishlist"
        ? "Livro adicionado aos desejados."
        : "Exemplar cadastrado.";
    if (!removed) {
      error.value = registrationOutboxMessage.value;
      await load();
      return;
    }
    if (camera.value) {
      fieldStates.value = createFieldStates();
      form.value = blank();
      scanLocked = false;
    } else formOpen.value = false;
    await load();
  });
}
async function moveCopies() {
  await run(async () => {
    await post("/copies/locate", {
      copy_ids: selectedCopies.value,
      location_id: copyLocation.value,
    });
    selectedCopies.value = [];
    await load();
  });
}
async function addTag() {
  await run(async () => {
    const created = await post<Tag>("/tags", { name: newTag.value });
    tags.value.push(created);
    form.value.tag_ids.push(created.id);
    newTag.value = "";
  });
}
async function share() {
  if (
    !confirm(
      "Gerar novo link de consulta? Um link anterior deixará de funcionar.",
    )
  )
    return;
  await run(async () => {
    const data = await post<{ token: string }>("/share/manage");
    shareUrl.value = location.origin + "/colecao/" + data.token;
    shareActive.value = true;
  });
}
async function disableShare() {
  if (
    !confirm("Desativar o link de consulta? Quem o recebeu perderá o acesso.")
  )
    return;
  await run(async () => {
    await api("/share/manage", { method: "DELETE" });
    shareUrl.value = "";
    shareActive.value = false;
    message.value = "Link de consulta desativado.";
  });
}
async function startCamera() {
  const attempt = ++cameraAttempt;
  camera.value = true;
  formOpen.value = true;
  await nextTick();
  try {
    if (!video.value) return;
    const startedControls =
      await new BrowserMultiFormatReader().decodeFromVideoDevice(
        undefined,
        video.value,
        (result) => {
          if (
            result &&
            !scanLocked &&
            camera.value &&
            attempt === cameraAttempt
          ) {
            const isbn = isbnFromBarcode(result.getText());
            if (!isbn) return;
            scanLocked = true;
            external.value = "isbn:" + isbn;
            void findExternal();
          }
        },
      );
    if (attempt !== cameraAttempt || !camera.value) startedControls.stop();
    else controls = startedControls;
  } catch {
    if (attempt !== cameraAttempt) return;
    error.value =
      "Não foi possível acessar a câmera. Permita o acesso ou digite o ISBN.";
    camera.value = false;
  }
}
function stopCamera() {
  ++cameraAttempt;
  controls?.stop();
  controls = undefined;
  camera.value = false;
  scanLocked = false;
}
function searchNow() {
  clearTimeout(searchTimer);
  page.value = 1;
  void refresh();
}
watch(q, (value) => {
  clearTimeout(searchTimer);
  if (value === readCatalogQuery(route.query).q) return;
  ++loadVersion;
  if (!value) searchNow();
  else searchTimer = setTimeout(searchNow, 300);
});
onMounted(() => {
  void (async () => {
    if (route.query.livro) {
      await router.replace({
        path: libraryBooksPath.value + "/" + String(route.query.livro),
        query: { voltar: catalogUrl.value },
      });
      return;
    }
    catalogReady = true;
    void load();
    void api<Location[]>("/locations")
      .then((data) => {
        if (!disposed) locations.value = data;
      })
      .catch((cause) => {
        if (!disposed) error.value = (cause as Error).message;
      });
    void api<Tag[]>("/tags")
      .then((data) => {
        if (!disposed) tags.value = data;
      })
      .catch((cause) => {
        if (!disposed) error.value = (cause as Error).message;
      });
    await nextTick();
    requestAnimationFrame(() =>
      window.scrollTo({ top: catalogPosition(catalogUrl.value) }),
    );
    if (startNew) newBook();
  })();
});
onUnmounted(() => {
  disposed = true;
  clearTimeout(searchTimer);
  ++loadVersion;
  cancelSearch();
  stopCamera();
});
</script>
<template>
  <div
    v-if="registrationOutboxStatus === 'pending'"
    class="notice registration-recovery"
    role="status"
    aria-live="polite"
  >
    <span>{{ registrationOutboxMessage }}</span>
    <Button
      label="Retomar cadastro"
      type="button"
      text
      @click="openPendingRegistration"
    />
  </div>
  <div
    v-else-if="
      registrationOutboxStatus !== 'ready' &&
      registrationOutboxStatus !== 'no-context'
    "
    class="notice registration-recovery"
    role="alert"
  >
    <span>{{ registrationOutboxMessage }}</span>
    <Button
      v-if="
        ['reconcile', 'corrupt', 'cleanup'].includes(registrationOutboxStatus)
      "
      label="Conferi o catálogo; descartar pendência"
      type="button"
      text
      @click="discardRegistrationAfterCatalogCheck"
    />
    <Button
      v-if="registrationOutboxStatus === 'unavailable'"
      label="Tentar verificar novamente"
      type="button"
      text
      @click="retryRegistrationOutboxRead"
    />
  </div>
  <CatalogToolbar
    v-model:order="order"
    v-model:query="q"
    v-model:view="catalogView"
    v-model:columns="coverColumns"
    v-model:rows="rows"
    v-model:list-size="listSize"
    :total="total"
    :tags="tags"
    :locations="locations"
    :filters="currentFilters"
    :density-saved="densitySaved"
    @filters="applyFilters"
    @add="addBook"
    @bulk="
      bulkOpen = true;
      selectedCopies = [];
    "
    @share="openShare"
  />
  <p v-if="error" class="error" role="alert">{{ error }}</p>
  <div v-if="catalogError" class="catalog-load-error" role="alert">
    <span>{{ catalogError }}</span>
    <Button
      label="Tentar novamente"
      icon="pi pi-refresh"
      text
      @click="refresh"
    />
  </div>
  <section
    ref="resultsRoot"
    class="catalog-results"
    aria-label="Resultados dos livros"
    :aria-busy="catalogUpdating"
  >
    <div
      v-if="!catalogLoaded"
      class="catalog-loading"
      role="status"
      aria-live="polite"
    >
      <ProgressSpinner aria-label="Carregando livros" />
      <span>Carregando livros...</span>
    </div>
    <div
      v-else-if="catalogUpdating"
      class="catalog-updating"
      role="status"
      aria-live="polite"
    >
      <ProgressSpinner aria-label="Atualizando catálogo" />
      <span>Atualizando catálogo...</span>
    </div>
    <div
      v-if="catalogLoaded && !catalogError && !books.length && !catalogUpdating"
      class="empty"
    >
      <i class="pi pi-book" />Nenhum livro encontrado. Cadastre um livro ou
      altere os filtros.
    </div>
    <div
      v-if="books.length"
      :inert="catalogUpdating"
      :class="[
        catalogView === 'list'
          ? 'catalog-list'
          : ['book-grid', { 'catalog-covers': catalogView === 'covers' }],
        { 'catalog-results--updating': catalogUpdating },
      ]"
      :style="{ '--cover-columns': coverColumns }"
    >
      <div
        v-for="(book, index) in books"
        :key="book.id"
        :data-book-id="book.id"
        class="catalog-item"
      >
        <RouterLink
          :to="bookLink(book)"
          :aria-label="'Abrir ' + book.title"
          :title="book.title"
          class="book-open"
          style="
            width: 100%;
            text-align: left;
            border: 0;
            padding: 0;
            background: none;
            color: inherit;
          "
        >
          <BookCard
            :book="book"
            :variant="catalogView"
            :image-priority="
              index === 0
                ? 'high'
                : index <
                    (catalogView === 'covers'
                      ? coverColumns
                      : catalogView === 'list'
                        ? 4
                        : gridMobile
                          ? 3
                          : 5)
                  ? 'eager'
                  : 'lazy'
            " /></RouterLink
        ><BookCredits :item="book" compact />
      </div>
    </div>
  </section>
  <!-- <div
    v-if="
      books.some(
        (book) => book.metadata_attribution_url || book.attribution_url,
      )
    "
    class="catalog-google-credit"
  >
    <SourceAttribution
      name="Google Books"
      url="https://books.google.com/"
      compact
    />
  </div> -->
  <CatalogPagination
    :page="page"
    :page-size="pageSize"
    :total="total"
    :compact="gridMobile"
    :busy="catalogUpdating"
    :href="pageHref"
    @select="selectPage"
  />
  <Dialog
    v-model:visible="shareOpen"
    modal
    header="Compartilhar coleção"
    :style="{ width: '500px' }"
  >
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p class="muted">
      Consulta somente leitura, sem contatos, histórico de empréstimos ou
      localizações. Livros desejados não são compartilhados.
    </p>
    <p v-if="shareActive && !shareUrl" class="notice">
      Um link está ativo. Para compartilhar outro, renove o link; o anterior
      deixará de funcionar.
    </p>
    <label v-if="shareUrl" class="share-link-field"
      >Seu link somente leitura<InputText
        :model-value="shareUrl"
        readonly
        aria-label="Link de consulta" /><Button
        label="Copiar link"
        icon="pi pi-copy"
        @click="copyShareLink"
    /></label>
    <div class="actions">
      <Button
        :label="shareActive ? 'Renovar link' : 'Gerar link de consulta'"
        icon="pi pi-share-alt"
        :loading="busy"
        :disabled="busy"
        @click="share"
      /><Button
        v-if="shareActive"
        label="Desativar link"
        severity="danger"
        text
        :disabled="busy"
        @click="disableShare"
      />
    </div>
  </Dialog>
  <Dialog
    v-model:visible="bulkOpen"
    modal
    header="Localização em lote"
    :style="{ width: '750px' }"
    ><p class="muted">
      Selecione exemplares dos livros da página atual e confirme o destino.
    </p>
    <p v-if="error" class="error">{{ error }}</p>
    <div class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th>Selecionar</th>
            <th>Livro</th>
            <th>Exemplar</th>
            <th>Local atual</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="book in books" :key="book.id"
            ><tr
              v-for="copy in book.copies?.filter((c) => c.state === 'active')"
              :key="copy.id"
            >
              <td>
                <input
                  type="checkbox"
                  v-model="selectedCopies"
                  :value="copy.id"
                  :aria-label="'Selecionar exemplar ' + copy.number"
                />
              </td>
              <td>{{ book.title }}</td>
              <td>#{{ copy.number }}</td>
              <td>{{ locationLabel(locations, copy.location_id) }}</td>
            </tr></template
          >
        </tbody>
      </table>
    </div>
    <div class="toolbar">
      <Select
        v-model="copyLocation"
        :options="
          locations.map((l) => ({
            id: l.id,
            name: locationLabel(locations, l.id),
          }))
        "
        option-label="name"
        option-value="id"
        placeholder="Sem localização"
        show-clear
        aria-label="Destino dos exemplares"
      /><Button
        :label="'Mover ' + selectedCopies.length + ' selecionados'"
        :disabled="!selectedCopies.length || busy"
        @click="confirmMove"
      /></div></Dialog
  ><Dialog
    v-model:visible="formOpen"
    modal
    header="Cadastrar livro"
    :style="{ width: '650px', maxWidth: 'calc(100vw - 24px)' }"
    @hide="stopCamera"
    ><p v-if="error" class="error" role="alert">{{ error }}</p>
    <p
      v-if="metadataReviewStatus"
      ref="metadataReviewStatusEl"
      role="status"
      aria-live="polite"
      tabindex="-1"
      class="muted"
    >
      {{ metadataReviewStatus }}
    </p>
    <div v-if="pendingSuggestionFields.length" class="metadata-review-summary">
      <span role="status" aria-live="polite">
        {{ pendingSuggestionFields.length }}
        {{
          pendingSuggestionFields.length === 1
            ? "sugestão pendente."
            : "sugestões pendentes."
        }}
      </span>
      <Button
        label="Aceitar todas as sugestões"
        type="button"
        text
        @click="acceptAllFieldSuggestions"
      />
    </div>
    <template v-if="camera">
      <p class="muted">
        Aponte para o código de barras ISBN do livro. A busca começa
        automaticamente; confira os dados antes de salvar.
      </p>
      <video ref="video" autoplay playsinline muted />
      <Button label="Ler outro código" text @click="scanLocked = false" />
    </template>
    <template v-if="entryMethod !== 'manual'">
      <form class="toolbar" @submit.prevent="findExternal">
        <InputText
          v-model="external"
          placeholder="Buscar por título, autor ou ISBN"
          aria-label="Buscar em APIs"
          :disabled="registrationLookupBlocked"
        /><Button
          label="Buscar dados"
          type="submit"
          :loading="searching && !metadataReviewMode"
          :disabled="searching || registrationLookupBlocked"
        />
      </form>
    </template>
    <p v-if="candidates.some((c) => c.source === 'google')" class="muted">
      <img
        src="https://books.google.com/googlebooks/images/poweredby.png"
        alt="Powered by Google"
        style="background: white; padding: 3px; border-radius: 3px; width: 88px"
      />
      Google Books search results
    </p>
    <div
      v-if="candidates.length"
      class="panel"
      role="list"
      aria-label="Resultados da busca"
    >
      <div v-for="(candidate, i) in candidates" :key="i" role="listitem">
        <button
          type="button"
          :disabled="registrationLookupBlocked"
          class="loan-row"
          style="
            width: 100%;
            background: none;
            color: inherit;
            text-align: left;
            border: 0;
          "
          @click="useCandidate(candidate)"
        >
          <span
            ><b>{{ candidate.title }}</b
            ><br />{{ candidate.authors?.join(", ") }} ·
            {{ candidate.isbn || "Sem ISBN — confira os dados manualmente" }}
            <small class="muted" style="display: block">
              {{
                [
                  candidate.publisher,
                  candidate.year,
                  candidate.language,
                  candidate.edition,
                ]
                  .filter(Boolean)
                  .join(" · ")
              }}
            </small></span
          ><i class="pi pi-plus" />
        </button>
        <a
          v-if="candidate.source === 'google'"
          :href="
            'https://books.google.com/books?id=' +
            encodeURIComponent(candidate.source_id || '')
          "
          target="_blank"
          rel="noopener noreferrer"
          class="muted"
          >Ver no Google Books ↗</a
        >
      </div>
    </div>
    <p v-if="pendingRegistration" class="notice" role="status">
      Esta tentativa está bloqueada para edição. “Tentar novamente” repete o
      mesmo corpo e a mesma chave.
    </p>
    <form class="fields" @submit.prevent="save">
      <fieldset :disabled="registrationFieldsLocked" style="display: contents">
      <label
        >Salvar em<select
          v-model="registrationTarget"
          aria-label="Destino do cadastro"
        >
          <option value="collection">Acervo — já possuo</option>
          <option value="wishlist">Desejados — quero adquirir</option>
        </select></label
      >
      <figure v-if="coverPreviewUrl" class="edit-cover">
        <img
          :src="coverPreviewUrl"
          :alt="
            coverPreviewIsSuggested ? 'Prévia da capa sugerida' : 'Capa atual'
          "
          referrerpolicy="no-referrer"
        />
        <figcaption class="muted">
          {{
            coverPreviewIsSuggested ? "Prévia da capa sugerida" : "Capa atual"
          }}
        </figcaption>
      </figure>
      <p v-if="enriching" role="status" class="muted">
        Complementando dados e procurando capa…
      </p>
      <BookCredits :item="form" />
      <label>Título *<InputText v-model="form.title" required /></label>
      <MetadataFieldReview
        field-label="Título"
        :suggestion="fieldStates.title.suggestion"
        :can-undo="!!fieldStates.title.previous"
        :applied-source="fieldStates.title.provenance?.source"
        @accept="acceptFieldSuggestion('title')"
        @reject="rejectFieldSuggestion('title')"
        @undo="undoFieldSuggestion('title')"
      />
      <label
        >Autores * (separe por ponto e vírgula)<InputText
          v-model="form.authors"
          required
      /></label>
      <MetadataFieldReview
        field-label="Autores"
        :suggestion="fieldStates.authors.suggestion"
        :can-undo="!!fieldStates.authors.previous"
        :applied-source="fieldStates.authors.provenance?.source"
        @accept="acceptFieldSuggestion('authors')"
        @reject="rejectFieldSuggestion('authors')"
        @undo="undoFieldSuggestion('authors')"
      />
      <label
        >Subtítulo<InputText
          v-model="form.subtitle"
          maxlength="500"
          autocomplete="off"
      /></label>
      <MetadataFieldReview
        field-label="Subtítulo"
        :suggestion="fieldStates.subtitle.suggestion"
        :can-undo="!!fieldStates.subtitle.previous"
        :applied-source="fieldStates.subtitle.provenance?.source"
        @accept="acceptFieldSuggestion('subtitle')"
        @reject="rejectFieldSuggestion('subtitle')"
        @undo="undoFieldSuggestion('subtitle')"
      />
      <label
        >Sinopse<textarea
          v-model="form.description"
          maxlength="20000"
          rows="7"
        />
      </label>
      <MetadataFieldReview
        field-label="Sinopse"
        :suggestion="fieldStates.description.suggestion"
        :can-undo="!!fieldStates.description.previous"
        :applied-source="fieldStates.description.provenance?.source"
        @accept="acceptFieldSuggestion('description')"
        @reject="rejectFieldSuggestion('description')"
        @undo="undoFieldSuggestion('description')"
      />
      <label
        >Categorias / Assuntos<textarea
          v-model="form.subjectsText"
          maxlength="10049"
          rows="4"
        /><small class="muted"
            >Um assunto por linha, até 50 assuntos com 200 caracteres
            cada.</small
        ></label
      >
      <MetadataFieldReview
        field-label="Categorias / Assuntos"
        :suggestion="fieldStates.subjects.suggestion"
        :can-undo="!!fieldStates.subjects.previous"
        :applied-source="fieldStates.subjects.provenance?.source"
        @accept="acceptFieldSuggestion('subjects')"
        @reject="rejectFieldSuggestion('subjects')"
        @undo="undoFieldSuggestion('subjects')"
      />
      <div class="row">
        <div class="metadata-isbn-field">
          <label for="registration-isbn">ISBN</label>
          <span class="metadata-isbn-controls">
            <InputText
              id="registration-isbn"
              v-model="form.isbn"
              aria-describedby="isbn-lookup-hint"
                :disabled="registrationFieldsLocked"
                @blur="reconcileRegistrationIdentity"
            />
            <Button
              label="Buscar metadados"
              type="button"
              :loading="searching && metadataReviewMode"
                :disabled="
                  !normalizeIsbn(form.isbn) ||
                  searching ||
                  registrationLookupBlocked
                "
              @click="searchMetadata"
            />
          </span>
          <small id="isbn-lookup-hint" class="muted">
            Informe um ISBN válido para buscar metadados manualmente.
          </small>
        </div>
        <label>Editora<InputText v-model="form.publisher" /></label>
      </div>
      <MetadataFieldReview
        field-label="Editora"
        :suggestion="fieldStates.publisher.suggestion"
        :can-undo="!!fieldStates.publisher.previous"
        :applied-source="fieldStates.publisher.provenance?.source"
        @accept="acceptFieldSuggestion('publisher')"
        @reject="rejectFieldSuggestion('publisher')"
        @undo="undoFieldSuggestion('publisher')"
      />
      <div class="row">
        <label>Edição<InputText v-model="form.edition" /></label
        ><label>Ano<InputText v-model="form.year" /></label>
        <label
          >Número de páginas<InputNumber
            v-model="form.page_count"
            :min="1"
            :max="2147483647"
            :use-grouping="false"
            input-id="page-count"
            :max-fraction-digits="0"
        /></label>
      </div>
      <MetadataFieldReview
        field-label="Edição"
        :suggestion="fieldStates.edition.suggestion"
        :can-undo="!!fieldStates.edition.previous"
        :applied-source="fieldStates.edition.provenance?.source"
        @accept="acceptFieldSuggestion('edition')"
        @reject="rejectFieldSuggestion('edition')"
        @undo="undoFieldSuggestion('edition')"
      />
      <MetadataFieldReview
        field-label="Ano"
        :suggestion="fieldStates.year.suggestion"
        :can-undo="!!fieldStates.year.previous"
        :applied-source="fieldStates.year.provenance?.source"
        @accept="acceptFieldSuggestion('year')"
        @reject="rejectFieldSuggestion('year')"
        @undo="undoFieldSuggestion('year')"
      />
      <MetadataFieldReview
        field-label="Número de páginas"
        :suggestion="fieldStates.page_count.suggestion"
        :can-undo="!!fieldStates.page_count.previous"
        :applied-source="fieldStates.page_count.provenance?.source"
        @accept="acceptFieldSuggestion('page_count')"
        @reject="rejectFieldSuggestion('page_count')"
        @undo="undoFieldSuggestion('page_count')"
      />
      <div class="row">
        <label>Idioma<InputText v-model="form.language" /></label
        ><label
          >URL da capa (HTTPS)<InputText v-model="form.cover_url"
        /></label>
      </div>
      <MetadataFieldReview
        field-label="Idioma"
        :suggestion="fieldStates.language.suggestion"
        :can-undo="!!fieldStates.language.previous"
        :applied-source="fieldStates.language.provenance?.source"
        @accept="acceptFieldSuggestion('language')"
        @reject="rejectFieldSuggestion('language')"
        @undo="undoFieldSuggestion('language')"
      />
      <MetadataFieldReview
        field-label="URL da capa"
        :suggestion="fieldStates.cover_url.suggestion"
        :can-undo="!!fieldStates.cover_url.previous"
        :applied-source="fieldStates.cover_url.provenance?.source"
        @accept="acceptFieldSuggestion('cover_url')"
        @reject="rejectFieldSuggestion('cover_url')"
        @undo="undoFieldSuggestion('cover_url')"
      />
      <label
        >Tags<MultiSelect
          v-model="form.tag_ids"
          :options="tags"
          option-label="name"
          option-value="id"
          display="chip"
      /></label>
      <div class="actions">
        <InputText
          v-model="newTag"
          placeholder="Nova tag"
          aria-label="Nova tag"
        /><Button
          label="Criar tag"
          text
          :disabled="!newTag.trim()"
          @click="addTag"
        />
      </div>
      <template v-if="registrationTarget === 'collection'"
        ><label
          >Localização<Select
            v-model="copyLocation"
            :options="
              locations.map((l) => ({
                id: l.id,
                name: locationLabel(locations, l.id),
              }))
            "
            option-label="name"
            option-value="id"
            placeholder="Sem localização"
            show-clear /></label
        ><label
          >Data de aquisição (opcional)<InputText
            type="date"
            v-model="acquired"
          /><small class="muted"
            >Em branco, usamos a data do cadastro.</small
          ></label
        ></template
        >
      </fieldset>
      <Button
        type="submit"
        :label="
          pendingRegistration
            ? 'Tentar novamente'
            : camera
              ? 'Salvar e continuar'
              : 'Salvar'
        "
        class="primary"
        :loading="busy || enriching"
        :disabled="enriching || busy || !registrationCanSubmit"
      /></form
  ></Dialog>
</template>
