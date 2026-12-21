import { expect, it } from "vitest";
import {
  clearRegistrationOutbox,
  createRegistrationEnvelope,
  isValidRegistrationReceipt,
  markRegistrationReconciliation,
  prepareRegistrationAttempt,
  readRegistrationOutbox,
  readRegistrationReconciliation,
  registrationOutboxKey,
  registrationReconciliationKey,
  writeRegistrationOutbox,
  type RegistrationOutboxStorage,
} from "../src/registration-outbox";

const context = { userId: 17, libraryId: 29 };
const key = "123e4567-e89b-42d3-a456-426614174000";
const registration = {
  target: "collection" as const,
  key,
  book: {
    title: "Título manual",
    subtitle: "",
    description: "",
    subjects: ["Ficção"],
    authors: ["Autora"],
    isbn: "9780261102217",
    publisher: "",
    edition: "",
    year: "",
    language: "",
    page_count: null,
    cover_url: "",
    source: "",
    source_id: "",
    tag_ids: [3],
    provenance: {},
  },
  existing_book_id: null,
  location_id: 4,
  acquired_on: null,
};

function memoryStorage(): RegistrationOutboxStorage {
  const values = new Map<string, string>();
  return {
    getItem: (name) => values.get(name) ?? null,
    setItem: (name, value) => values.set(name, value),
    removeItem: (name) => values.delete(name),
  };
}

it("stores one exact registration snapshot under its user and library scope", () => {
  const storage = memoryStorage();
  const envelope = createRegistrationEnvelope(context, registration);
  expect(registrationOutboxKey(context)).toBe("julib:registration:v1:17:29");
  expect(envelope?.body).toBe(JSON.stringify(registration));
  expect(envelope).toEqual({
    version: 1,
    user_id: 17,
    library_id: 29,
    key,
    body: JSON.stringify(registration),
  });
  expect(writeRegistrationOutbox(storage, context, envelope!)).toBe("stored");
  expect(readRegistrationOutbox(storage, context)).toEqual({
    kind: "valid",
    envelope,
  });
  expect(
    readRegistrationOutbox(storage, { userId: 18, libraryId: 29 }),
  ).toEqual({ kind: "empty" });
  expect(
    readRegistrationOutbox(storage, { userId: 17, libraryId: 30 }),
  ).toEqual({ kind: "empty" });
  expect(clearRegistrationOutbox(storage, context)).toBe(true);
  expect(readRegistrationOutbox(storage, context)).toEqual({ kind: "empty" });
});

it("marks an attempt separately and can promote it to reconciliation for its operation key", () => {
  const storage = memoryStorage();
  const envelope = createRegistrationEnvelope(context, registration)!;
  expect(writeRegistrationOutbox(storage, context, envelope)).toBe("stored");
  expect(prepareRegistrationAttempt(storage, context, envelope)).toBe("stored");
  expect(readRegistrationReconciliation(storage, context)).toEqual({
    kind: "attempted",
    key: envelope.key,
  });
  expect(prepareRegistrationAttempt(storage, context, envelope)).toBe("stored");
  expect(markRegistrationReconciliation(storage, context, envelope)).toBe(
    "stored",
  );
  expect(readRegistrationReconciliation(storage, context)).toEqual({
    kind: "marked",
    key: envelope.key,
  });
  expect(prepareRegistrationAttempt(storage, context, envelope)).toBe(
    "invalid",
  );
  expect(JSON.parse(storage.getItem(registrationOutboxKey(context))!)).toEqual(
    envelope,
  );
  expect(clearRegistrationOutbox(storage, context)).toBe(true);
  expect(readRegistrationReconciliation(storage, context)).toEqual({
    kind: "empty",
  });
});

it("preserves the exact envelope and blocks POST if the attempt marker cannot be written", () => {
  const base = memoryStorage();
  const envelope = createRegistrationEnvelope(context, registration)!;
  const markerKey = registrationReconciliationKey(context);
  const outboxKey = registrationOutboxKey(context);
  const storage: RegistrationOutboxStorage = {
    getItem: (name) => base.getItem(name),
    setItem: (name, value) => {
      if (name === markerKey) throw new Error("marker storage failed");
      base.setItem(name, value);
    },
    removeItem: (name) => base.removeItem(name),
  };
  expect(writeRegistrationOutbox(storage, context, envelope)).toBe("stored");

  expect(prepareRegistrationAttempt(storage, context, envelope)).toBe(
    "unavailable",
  );
  expect(readRegistrationOutbox(storage, context)).toEqual({
    kind: "valid",
    envelope,
  });
  expect(readRegistrationReconciliation(storage, context)).toEqual({
    kind: "empty",
  });
  expect(base.getItem(outboxKey)).toBe(JSON.stringify(envelope));
});

it("retains a reconciliation marker when removing the envelope fails", () => {
  const base = memoryStorage();
  const envelope = createRegistrationEnvelope(context, registration)!;
  expect(writeRegistrationOutbox(base, context, envelope)).toBe("stored");
  expect(prepareRegistrationAttempt(base, context, envelope)).toBe("stored");
  expect(markRegistrationReconciliation(base, context, envelope)).toBe(
    "stored",
  );
  const storage: RegistrationOutboxStorage = {
    getItem: (name) => base.getItem(name),
    setItem: (name, value) => base.setItem(name, value),
    removeItem: (name) => {
      if (name === registrationOutboxKey(context))
        throw new Error("outbox removal failed");
      base.removeItem(name);
    },
  };

  expect(clearRegistrationOutbox(storage, context)).toBe(false);
  expect(readRegistrationOutbox(storage, context)).toEqual({
    kind: "valid",
    envelope,
  });
  expect(readRegistrationReconciliation(storage, context)).toEqual({
    kind: "marked",
    key: envelope.key,
  });
});

it("keeps reconciliation blocked across reload when marker removal fails", () => {
  const base = memoryStorage();
  const envelope = createRegistrationEnvelope(context, registration)!;
  expect(writeRegistrationOutbox(base, context, envelope)).toBe("stored");
  expect(prepareRegistrationAttempt(base, context, envelope)).toBe("stored");
  expect(markRegistrationReconciliation(base, context, envelope)).toBe(
    "stored",
  );
  const storage: RegistrationOutboxStorage = {
    getItem: (name) => base.getItem(name),
    setItem: (name, value) => base.setItem(name, value),
    removeItem: (name) => {
      if (name === registrationReconciliationKey(context))
        throw new Error("marker removal failed");
      base.removeItem(name);
    },
  };

  expect(clearRegistrationOutbox(storage, context)).toBe(false);
  expect(readRegistrationOutbox(base, context)).toEqual({ kind: "empty" });
  expect(readRegistrationReconciliation(base, context)).toEqual({
    kind: "marked",
    key: envelope.key,
  });
});

it("does not clear a replacement envelope when an older request completes", () => {
  const storage = memoryStorage();
  const first = createRegistrationEnvelope(context, registration)!;
  expect(writeRegistrationOutbox(storage, context, first)).toBe("stored");
  expect(prepareRegistrationAttempt(storage, context, first)).toBe("stored");
  expect(markRegistrationReconciliation(storage, context, first)).toBe(
    "stored",
  );
  expect(clearRegistrationOutbox(storage, context, first.key)).toBe(true);

  const replacement = createRegistrationEnvelope(context, {
    ...registration,
    key: "123e4567-e89b-42d3-a456-426614174001",
    book: { ...registration.book, title: "Cadastro substituto" },
  })!;
  expect(writeRegistrationOutbox(storage, context, replacement)).toBe("stored");
  expect(prepareRegistrationAttempt(storage, context, replacement)).toBe(
    "stored",
  );

  expect(clearRegistrationOutbox(storage, context, first.key)).toBe(false);
  expect(readRegistrationOutbox(storage, context)).toEqual({
    kind: "valid",
    envelope: replacement,
  });
  expect(readRegistrationReconciliation(storage, context)).toEqual({
    kind: "attempted",
    key: replacement.key,
  });
});

it("rejects malformed reconciliation markers without deleting them", () => {
  const storage = memoryStorage();
  const markerKey = registrationReconciliationKey(context);
  storage.setItem(markerKey, JSON.stringify({ version: 2, key }));
  expect(readRegistrationReconciliation(storage, context)).toEqual({
    kind: "invalid",
  });
  expect(storage.getItem(markerKey)).not.toBeNull();
});

it("treats the earlier marker shape as confirmed reconciliation", () => {
  const storage = memoryStorage();
  const markerKey = registrationReconciliationKey(context);
  storage.setItem(markerKey, JSON.stringify({ version: 1, key }));
  expect(readRegistrationReconciliation(storage, context)).toEqual({
    kind: "marked",
    key,
  });
});

it("accepts only registration receipts coherent with the requested target", () => {
  expect(
    isValidRegistrationReceipt(
      { book_id: 1, copy_id: 2, number: 3 },
      "collection",
    ),
  ).toBe(true);
  expect(
    isValidRegistrationReceipt(
      { book_id: 1, copy_id: null, number: null },
      "wishlist",
    ),
  ).toBe(true);
  expect(isValidRegistrationReceipt({}, "collection")).toBe(false);
  expect(
    isValidRegistrationReceipt(
      { book_id: 1, copy_id: null, number: null },
      "collection",
    ),
  ).toBe(false);
  expect(
    isValidRegistrationReceipt(
      { book_id: 0, copy_id: 2, number: 3 },
      "collection",
    ),
  ).toBe(false);
  expect(
    isValidRegistrationReceipt(
      { book_id: 8, copy_id: 2, number: 3 },
      "collection",
      9,
    ),
  ).toBe(false);
});

it("accepts a complete registration with external field provenance", () => {
  const source = {
    source: "google",
    source_id: "volume-1",
    url: "",
    alternatives: [],
  };
  const body = {
    target: "collection" as const,
    key,
    book: {
      title: "Título sugerido",
      subtitle: "",
      description: "",
      subjects: ["Ficção"],
      authors: ["Ada Lovelace", "Grace Hopper"],
      isbn: "",
      publisher: "Editora",
      edition: "",
      year: "",
      language: "",
      page_count: null,
      cover_url: "",
      source: "google",
      source_id: "volume-1",
      tag_ids: [7],
      provenance: {
        title: source,
        authors: source,
        publisher: { ...source, source: "cbl", source_id: "isbn-1" },
        subjects: source,
      },
    },
    existing_book_id: null,
    location_id: null,
    acquired_on: null,
  };
  expect(createRegistrationEnvelope(context, body)).not.toBeNull();
});

it("refuses an incompatible or malformed stored envelope without deleting it", () => {
  const storage = memoryStorage();
  const envelope = createRegistrationEnvelope(context, registration)!;
  const storageKey = registrationOutboxKey(context);
  storage.setItem(storageKey, JSON.stringify({ ...envelope, version: 2 }));
  expect(readRegistrationOutbox(storage, context)).toEqual({ kind: "invalid" });
  expect(storage.getItem(storageKey)).not.toBeNull();

  storage.setItem(
    storageKey,
    JSON.stringify({ ...envelope, library_id: context.libraryId + 1 }),
  );
  expect(readRegistrationOutbox(storage, context)).toEqual({ kind: "invalid" });
  expect(storage.getItem(storageKey)).not.toBeNull();

  const invalidRegistration = {
    ...registration,
    book: { ...registration.book, unrecognized: true },
  };
  storage.setItem(
    storageKey,
    JSON.stringify({ ...envelope, body: JSON.stringify(invalidRegistration) }),
  );
  expect(readRegistrationOutbox(storage, context)).toEqual({ kind: "invalid" });
  expect(storage.getItem(storageKey)).not.toBeNull();
});

it("blocks persistence when session storage cannot be read or written", () => {
  const blocked: RegistrationOutboxStorage = {
    getItem() {
      throw new DOMException("blocked", "SecurityError");
    },
    setItem() {
      throw new DOMException("blocked", "SecurityError");
    },
    removeItem() {
      throw new DOMException("blocked", "SecurityError");
    },
  };
  const envelope = createRegistrationEnvelope(context, registration)!;
  expect(readRegistrationOutbox(blocked, context)).toEqual({
    kind: "unavailable",
  });
  expect(writeRegistrationOutbox(blocked, context, envelope)).toBe(
    "unavailable",
  );
  expect(clearRegistrationOutbox(blocked, context)).toBe(false);
});
