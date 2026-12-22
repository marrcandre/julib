import type { components } from "./generated/schema";

export type RegistrationIn = components["schemas"]["RegistrationIn"];
export type RegistrationContext = { userId: number; libraryId: number };
export type RegistrationEnvelope = {
  version: 1;
  user_id: number;
  library_id: number;
  key: string;
  body: string;
};
export type RegistrationOutboxRead =
  | { kind: "empty" }
  | { kind: "valid"; envelope: RegistrationEnvelope }
  | { kind: "invalid" }
  | { kind: "unavailable" };
export type RegistrationOutboxWrite = "stored" | "invalid" | "unavailable";
export type RegistrationReconciliationRead =
  | { kind: "empty" }
  | { kind: "attempted"; key: string }
  | { kind: "marked"; key: string }
  | { kind: "invalid" }
  | { kind: "unavailable" };
export type RegistrationReconciliationWrite =
  | "stored"
  | "invalid"
  | "unavailable";
export type RegistrationOutboxStorage = Pick<
  Storage,
  "getItem" | "setItem" | "removeItem"
>;

const uuidPattern =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const registrationKeys = new Set([
  "target",
  "key",
  "book",
  "existing_book_id",
  "location_id",
  "acquired_on",
]);
const bookKeys = new Set([
  "provenance",
  "page_count",
  "title",
  "subtitle",
  "description",
  "subjects",
  "authors",
  "isbn",
  "publisher",
  "edition",
  "year",
  "language",
  "cover_url",
  "source",
  "source_id",
  "tag_ids",
]);
const provenanceKeys = new Set([
  "title",
  "subtitle",
  "description",
  "subjects",
  "authors",
  "publisher",
  "year",
  "language",
  "edition",
  "page_count",
  "cover_url",
]);
const entryKeys = new Set([
  "alternatives",
  "source",
  "source_id",
  "url",
  "record_type",
]);

export function registrationOutboxKey(context: RegistrationContext): string {
  if (!validId(context.userId) || !validId(context.libraryId))
    throw new Error("Invalid registration context");
  return `julib:registration:v1:${context.userId}:${context.libraryId}`;
}

export function registrationReconciliationKey(
  context: RegistrationContext,
): string {
  if (!validId(context.userId) || !validId(context.libraryId))
    throw new Error("Invalid registration context");
  return `julib:registration-reconcile:v1:${context.userId}:${context.libraryId}`;
}

export function prepareRegistrationAttempt(
  storage: RegistrationOutboxStorage | null,
  context: RegistrationContext,
  envelope: RegistrationEnvelope,
): RegistrationReconciliationWrite {
  if (!storage) return "unavailable";
  if (
    !validId(context.userId) ||
    !validId(context.libraryId) ||
    !validEnvelope(envelope, context)
  )
    return "invalid";
  const current = readRegistrationOutbox(storage, context);
  if (current.kind === "unavailable") return "unavailable";
  if (
    current.kind !== "valid" ||
    JSON.stringify(current.envelope) !== JSON.stringify(envelope)
  )
    return "invalid";
  const existingMarker = readRegistrationReconciliation(storage, context);
  if (existingMarker.kind === "unavailable") return "unavailable";
  if (
    existingMarker.kind === "attempted" &&
    existingMarker.key === envelope.key
  )
    return "stored";
  if (existingMarker.kind !== "empty") return "invalid";
  return writeRegistrationReconciliationMarker(
    storage,
    context,
    envelope.key,
    "attempted",
  );
}

export function markRegistrationReconciliation(
  storage: RegistrationOutboxStorage | null,
  context: RegistrationContext,
  envelope: RegistrationEnvelope,
): RegistrationReconciliationWrite {
  if (!storage) return "unavailable";
  if (
    !validId(context.userId) ||
    !validId(context.libraryId) ||
    !validEnvelope(envelope, context)
  )
    return "invalid";
  const current = readRegistrationOutbox(storage, context);
  if (current.kind === "unavailable") return "unavailable";
  if (
    current.kind !== "valid" ||
    JSON.stringify(current.envelope) !== JSON.stringify(envelope)
  )
    return "invalid";
  const existingMarker = readRegistrationReconciliation(storage, context);
  if (existingMarker.kind === "unavailable") return "unavailable";
  if (existingMarker.kind === "marked" && existingMarker.key === envelope.key)
    return "stored";
  if (
    existingMarker.kind !== "attempted" ||
    existingMarker.key !== envelope.key
  )
    return "invalid";
  return writeRegistrationReconciliationMarker(
    storage,
    context,
    envelope.key,
    "reconcile",
  );
}

function writeRegistrationReconciliationMarker(
  storage: RegistrationOutboxStorage,
  context: RegistrationContext,
  key: string,
  state: "attempted" | "reconcile",
): RegistrationReconciliationWrite {
  try {
    storage.setItem(
      registrationReconciliationKey(context),
      JSON.stringify({ version: 1, key, state }),
    );
    const saved = readRegistrationReconciliation(storage, context);
    return (state === "attempted" &&
      saved.kind === "attempted" &&
      saved.key === key) ||
      (state === "reconcile" && saved.kind === "marked" && saved.key === key)
      ? "stored"
      : saved.kind === "invalid"
        ? "invalid"
        : "unavailable";
  } catch {
    return "unavailable";
  }
}

export function clearRegistrationReconciliation(
  storage: RegistrationOutboxStorage | null,
  context: RegistrationContext,
  key: string,
): boolean {
  if (!storage || !uuidPattern.test(key)) return false;
  const current = readRegistrationOutbox(storage, context);
  if (current.kind !== "valid" || current.envelope.key !== key) return false;
  const marker = readRegistrationReconciliation(storage, context);
  if (marker.kind === "empty") return true;
  if (
    (marker.kind !== "attempted" && marker.kind !== "marked") ||
    marker.key !== key
  )
    return false;
  try {
    storage.removeItem(registrationReconciliationKey(context));
    return readRegistrationReconciliation(storage, context).kind === "empty";
  } catch {
    return false;
  }
}

export function readRegistrationReconciliation(
  storage: RegistrationOutboxStorage | null,
  context: RegistrationContext,
): RegistrationReconciliationRead {
  if (!storage || !validId(context.userId) || !validId(context.libraryId))
    return { kind: "unavailable" };
  let raw: string | null;
  try {
    raw = storage.getItem(registrationReconciliationKey(context));
  } catch {
    return { kind: "unavailable" };
  }
  if (raw === null) return { kind: "empty" };
  try {
    const marker: unknown = JSON.parse(raw);
    if (
      !isRecord(marker) ||
      !hasOnlyKeys(marker, ["version", "key", "state"]) ||
      marker.version !== 1 ||
      typeof marker.key !== "string" ||
      !uuidPattern.test(marker.key)
    )
      return { kind: "invalid" };
    if (!("state" in marker)) return { kind: "marked", key: marker.key };
    if (marker.state === "attempted")
      return { kind: "attempted", key: marker.key };
    if (marker.state === "reconcile")
      return { kind: "marked", key: marker.key };
    return { kind: "invalid" };
  } catch {
    return { kind: "invalid" };
  }
}

export function isValidRegistrationReceipt(
  value: unknown,
  target: RegistrationIn["target"],
  existingBookId: number | null = null,
): boolean {
  if (
    !isRecord(value) ||
    !hasOnlyKeys(value, ["book_id", "copy_id", "number"]) ||
    !validId(value.book_id) ||
    (existingBookId !== null && value.book_id !== existingBookId)
  )
    return false;
  if (target === "wishlist")
    return value.copy_id === null && value.number === null;
  return validId(value.copy_id) && validId(value.number);
}

export function createRegistrationEnvelope(
  context: RegistrationContext,
  registration: RegistrationIn,
): RegistrationEnvelope | null {
  const envelope: RegistrationEnvelope = {
    version: 1,
    user_id: context.userId,
    library_id: context.libraryId,
    key: registration.key,
    body: JSON.stringify(registration),
  };
  return validEnvelope(envelope, context) ? envelope : null;
}

export function readRegistrationOutbox(
  storage: RegistrationOutboxStorage | null,
  context: RegistrationContext,
): RegistrationOutboxRead {
  if (!storage || !validId(context.userId) || !validId(context.libraryId))
    return { kind: "unavailable" };

  let raw: string | null;
  try {
    raw = storage.getItem(registrationOutboxKey(context));
  } catch {
    return { kind: "unavailable" };
  }
  if (raw === null) return { kind: "empty" };

  try {
    const envelope: unknown = JSON.parse(raw);
    return validEnvelope(envelope, context)
      ? { kind: "valid", envelope }
      : { kind: "invalid" };
  } catch {
    return { kind: "invalid" };
  }
}

export function writeRegistrationOutbox(
  storage: RegistrationOutboxStorage | null,
  context: RegistrationContext,
  envelope: RegistrationEnvelope,
): RegistrationOutboxWrite {
  if (!validEnvelope(envelope, context)) return "invalid";
  if (!storage) return "unavailable";
  try {
    storage.setItem(registrationOutboxKey(context), JSON.stringify(envelope));
    return "stored";
  } catch {
    return "unavailable";
  }
}

export function clearRegistrationOutbox(
  storage: RegistrationOutboxStorage | null,
  context: RegistrationContext,
  expectedKey?: string,
): boolean {
  if (!storage) return false;
  if (expectedKey !== undefined && !uuidPattern.test(expectedKey)) return false;
  if (expectedKey !== undefined) {
    const current = readRegistrationOutbox(storage, context);
    if (current.kind === "unavailable" || current.kind === "invalid")
      return false;
    if (current.kind === "valid" && current.envelope.key !== expectedKey)
      return false;
    const marker = readRegistrationReconciliation(storage, context);
    if (marker.kind === "invalid" || marker.kind === "unavailable")
      return false;
    if (
      (marker.kind === "attempted" || marker.kind === "marked") &&
      marker.key !== expectedKey
    )
      return false;
  }
  try {
    storage.removeItem(registrationOutboxKey(context));
    if (readRegistrationOutbox(storage, context).kind !== "empty") return false;
    storage.removeItem(registrationReconciliationKey(context));
    return readRegistrationReconciliation(storage, context).kind === "empty";
  } catch {
    return false;
  }
}

function validEnvelope(
  value: unknown,
  context: RegistrationContext,
): value is RegistrationEnvelope {
  if (
    !isRecord(value) ||
    !hasOnlyKeys(value, ["version", "user_id", "library_id", "key", "body"])
  )
    return false;
  if (
    value.version !== 1 ||
    value.user_id !== context.userId ||
    value.library_id !== context.libraryId ||
    !validId(value.user_id) ||
    !validId(value.library_id) ||
    typeof value.key !== "string" ||
    !uuidPattern.test(value.key) ||
    typeof value.body !== "string"
  )
    return false;

  try {
    const body: unknown = JSON.parse(value.body);
    return (
      JSON.stringify(body) === value.body &&
      isRegistrationIn(body) &&
      body.key.toLowerCase() === value.key.toLowerCase()
    );
  } catch {
    return false;
  }
}

function isRegistrationIn(value: unknown): value is RegistrationIn {
  if (
    !isRecord(value) ||
    !hasOnlyKeys(value, registrationKeys) ||
    (value.target !== "collection" && value.target !== "wishlist") ||
    typeof value.key !== "string" ||
    !uuidPattern.test(value.key) ||
    !isBookIn(value.book)
  )
    return false;
  for (const key of ["existing_book_id", "location_id"] as const) {
    const id = value[key];
    if (id !== undefined && id !== null && !validId(id)) return false;
  }
  return (
    value.acquired_on === undefined ||
    value.acquired_on === null ||
    (typeof value.acquired_on === "string" &&
      /^\d{4}-\d{2}-\d{2}$/.test(value.acquired_on))
  );
}

function isBookIn(value: unknown): value is RegistrationIn["book"] {
  if (
    !isRecord(value) ||
    !hasOnlyKeys(value, bookKeys) ||
    typeof value.title !== "string" ||
    !Array.isArray(value.authors) ||
    value.authors.length < 1 ||
    !value.authors.every(isString) ||
    ![
      "subtitle",
      "description",
      "isbn",
      "publisher",
      "edition",
      "year",
      "language",
      "cover_url",
      "source",
      "source_id",
    ].every((key) => typeof value[key] === "string")
  )
    return false;
  if (
    value.page_count !== undefined &&
    value.page_count !== null &&
    (!Number.isSafeInteger(value.page_count) ||
      (value.page_count as number) < 1)
  )
    return false;
  if (
    value.subjects !== undefined &&
    (!Array.isArray(value.subjects) || !value.subjects.every(isString))
  )
    return false;
  if (
    value.tag_ids !== undefined &&
    (!Array.isArray(value.tag_ids) ||
      !value.tag_ids.every((id) => Number.isSafeInteger(id) && id > 0))
  )
    return false;
  return value.provenance === undefined || isProvenance(value.provenance);
}

function isProvenance(value: unknown): boolean {
  if (!isRecord(value)) return false;
  return Object.entries(value).every(([field, entry]) => {
    if (
      !provenanceKeys.has(field) ||
      !isRecord(entry) ||
      !hasOnlyKeys(entry, entryKeys)
    )
      return false;
    return (
      typeof entry.source === "string" &&
      entry.source.length > 0 &&
      typeof entry.source_id === "string" &&
      typeof entry.url === "string" &&
      Array.isArray(entry.alternatives) &&
      entry.alternatives.every(isString) &&
      (entry.record_type === undefined ||
        entry.record_type === null ||
        entry.record_type === "edition" ||
        entry.record_type === "work")
    );
  });
}

function hasOnlyKeys(
  value: Record<string, unknown>,
  allowed: Set<string> | readonly string[],
): boolean {
  const keys = allowed instanceof Set ? allowed : new Set(allowed);
  return Object.keys(value).every((key) => keys.has(key));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isString(value: unknown): value is string {
  return typeof value === "string";
}

function validId(value: unknown): value is number {
  return Number.isSafeInteger(value) && (value as number) > 0;
}
