import type { components } from "./generated/schema";

import { pythonCasefold } from "./unicode-casefold";

export const metadataFields = [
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
] as const;

export type MetadataField = (typeof metadataFields)[number];
export type MetadataValue = string | number | null;
export type FieldProvenance = components["schemas"]["ProvenanceEntry"];

type FieldSnapshot = {
  value: MetadataValue;
  origin: "manual" | "external";
  provenance?: FieldProvenance;
  identity?: string;
  manualBaseline?: MetadataValue;
  editRevision?: number;
};

export type PendingFieldSuggestion = {
  value: MetadataValue;
  provenance?: FieldProvenance;
  identity: string;
};

export type RegistrationFieldState = Omit<FieldSnapshot, "value"> & {
  previous?: FieldSnapshot;
  suggestion?: PendingFieldSuggestion;
};

export type RegistrationFieldStates = Record<
  MetadataField,
  RegistrationFieldState
>;

export function reviewCandidateFields(
  currentValues: Partial<Record<MetadataField, MetadataValue>>,
  currentStates: RegistrationFieldStates,
  candidateValues: Partial<Record<MetadataField, MetadataValue>>,
  provenance: Partial<Record<MetadataField, FieldProvenance>>,
  identity: string,
): {
  values: Partial<Record<MetadataField, MetadataValue>>;
  states: RegistrationFieldStates;
} {
  const values = { ...currentValues };
  const states = { ...currentStates };
  for (const field of metadataFields) {
    states[field] = rejectSuggestion(states[field]);
    const suggestedValue = candidateValues[field];
    if (
      suggestedValue === undefined ||
      suggestedValue === null ||
      (typeof suggestedValue === "string" && !normalizedText(suggestedValue))
    )
      continue;

    const currentValue = currentValues[field];
    if (metadataValuesEquivalent(field, currentValue, suggestedValue)) continue;
    const suggestion: PendingFieldSuggestion = {
      value: suggestedValue,
      ...(provenance[field] ? { provenance: provenance[field] } : {}),
      identity,
    };
    const currentIsEmpty = isEmptyMetadataValue(currentValue);
    if (currentIsEmpty) {
      const accepted = acceptSuggestion(
        stageSuggestion(states[field], suggestion),
        currentValue ?? "",
      );
      values[field] = accepted.value;
      states[field] = accepted.state;
    } else {
      states[field] = stageSuggestion(states[field], suggestion);
    }
  }
  return { values, states };
}

const PYTHON_WHITESPACE = /[\p{White_Space}\u001c-\u001f]+/gu;

function normalizedText(value: string): string {
  return value.normalize("NFC").replace(PYTHON_WHITESPACE, " ").trim();
}

function normalizedDescription(value: string): string {
  return value
    .normalize("NFC")
    .replace(/\r\n?/g, "\n")
    .replace(/\n[^\S\n]*\n+/gu, "\n\n")
    .split("\n\n")
    .map(normalizedText)
    .filter(Boolean)
    .join("\n\n");
}

function normalizedAuthorKeys(value: string): string[] {
  return normalizeAuthors(value.normalize("NFC")).map((name) =>
    pythonCasefold(name.normalize("NFC")),
  );
}

function normalizedSubjectKeys(value: string): string[] {
  return [
    ...new Set(
      value
        .normalize("NFC")
        .replace(/\r\n?/g, "\n")
        .split("\n")
        .map(normalizedText)
        .filter(Boolean)
        .map(pythonCasefold),
    ),
  ].sort();
}

function normalizedInteger(value: MetadataValue): number | undefined {
  if (typeof value === "number")
    return Number.isSafeInteger(value) ? value : undefined;
  if (typeof value !== "string") return undefined;
  const normalized = normalizedText(value);
  if (!normalized) return undefined;
  const parsed = Number(normalized);
  return Number.isSafeInteger(parsed) ? parsed : undefined;
}

function isEmptyMetadataValue(value: MetadataValue | undefined): boolean {
  return (
    value === undefined ||
    value === null ||
    (typeof value === "string" && !normalizedText(value))
  );
}

function metadataValuesEquivalent(
  field: MetadataField,
  current: MetadataValue | undefined,
  suggested: MetadataValue,
): boolean {
  if (field === "page_count") {
    const currentInteger = normalizedInteger(current ?? null);
    const suggestedInteger = normalizedInteger(suggested);
    if (currentInteger !== undefined && suggestedInteger !== undefined)
      return currentInteger === suggestedInteger;
  }
  if (typeof current !== "string" || typeof suggested !== "string")
    return current === suggested;
  switch (field) {
    case "authors":
      return (
        JSON.stringify(normalizedAuthorKeys(current)) ===
        JSON.stringify(normalizedAuthorKeys(suggested))
      );
    case "description":
      return (
        normalizedDescription(current) === normalizedDescription(suggested)
      );
    case "subjects":
      return (
        JSON.stringify(normalizedSubjectKeys(current)) ===
        JSON.stringify(normalizedSubjectKeys(suggested))
      );
    default:
      return normalizedText(current) === normalizedText(suggested);
  }
}

export function createFieldStates(): RegistrationFieldStates {
  return Object.fromEntries(
    metadataFields.map((field) => [field, { origin: "manual" }]),
  ) as RegistrationFieldStates;
}

export function fieldStatesFromExternalValues(
  provenance: Record<string, FieldProvenance> | undefined,
  identity: string,
  values: Partial<Record<MetadataField, MetadataValue>>,
): RegistrationFieldStates {
  const states = createFieldStates();
  for (const field of metadataFields) {
    const value = values[field];
    const source = provenance?.[field];
    if (value !== undefined && value !== null && value !== "") {
      states[field] = {
        origin: "external",
        ...(source ? { provenance: source } : {}),
        identity,
      };
    }
  }
  return states;
}

export function provenanceForPayload(
  states: RegistrationFieldStates,
): Partial<Record<MetadataField, FieldProvenance>> {
  const provenance: Partial<Record<MetadataField, FieldProvenance>> = {};
  for (const field of metadataFields) {
    const state = states[field];
    if (state.origin === "external" && state.provenance)
      provenance[field] = state.provenance;
  }
  return provenance;
}

export function stageSuggestion(
  state: RegistrationFieldState,
  suggestion: PendingFieldSuggestion,
): RegistrationFieldState {
  return { ...state, suggestion };
}

export function acceptSuggestion(
  state: RegistrationFieldState,
  currentValue: MetadataValue,
): { state: RegistrationFieldState; value: MetadataValue } {
  const suggestion = state.suggestion;
  if (!suggestion) return { state, value: currentValue };
  const previous: FieldSnapshot = {
    value: currentValue,
    origin: state.origin,
    ...(state.provenance ? { provenance: state.provenance } : {}),
    ...(state.identity ? { identity: state.identity } : {}),
    ...(state.manualBaseline !== undefined
      ? { manualBaseline: state.manualBaseline }
      : {}),
    ...(state.editRevision !== undefined
      ? { editRevision: state.editRevision }
      : {}),
  };
  const manualBaseline =
    state.origin === "manual" ? currentValue : state.manualBaseline;
  return {
    value: suggestion.value,
    state: {
      origin: "external",
      ...(suggestion.provenance ? { provenance: suggestion.provenance } : {}),
      identity: suggestion.identity,
      previous,
      ...(manualBaseline !== undefined ? { manualBaseline } : {}),
    },
  };
}

export function rejectSuggestion(
  state: RegistrationFieldState,
): RegistrationFieldState {
  const kept = { ...state };
  delete kept.suggestion;
  return kept;
}

export function restorePrevious(state: RegistrationFieldState): {
  state: RegistrationFieldState;
  value?: MetadataValue;
} {
  if (!state.previous) return { state };
  const { value, origin, provenance, identity, manualBaseline, editRevision } =
    state.previous;
  return {
    value,
    state: {
      origin,
      ...(provenance ? { provenance } : {}),
      ...(identity ? { identity } : {}),
      ...(manualBaseline !== undefined ? { manualBaseline } : {}),
      ...(editRevision !== undefined ? { editRevision } : {}),
    },
  };
}

export function markFieldManual(
  state: RegistrationFieldState,
): RegistrationFieldState {
  return { origin: "manual", editRevision: (state.editRevision ?? 0) + 1 };
}

export function invalidateFieldIdentity(
  state: RegistrationFieldState,
  currentValue: MetadataValue,
  emptyValue: MetadataValue,
): { state: RegistrationFieldState; value: MetadataValue } {
  if (state.origin !== "external")
    return { state: rejectSuggestion(state), value: currentValue };
  if (state.previous?.origin === "manual") {
    const restored = restorePrevious(state);
    return { state: restored.state, value: restored.value ?? emptyValue };
  }
  return {
    state: { origin: "manual" },
    value: state.manualBaseline ?? emptyValue,
  };
}

export function normalizeAuthors(values: readonly string[] | string): string[] {
  const names = typeof values === "string" ? values.split(";") : values;
  const result: string[] = [];
  const seen = new Set<string>();
  for (const value of names) {
    const name = value.replace(PYTHON_WHITESPACE, " ").replace(/^ | $/g, "");
    const identity = pythonCasefold(name);
    if (!name || seen.has(identity)) continue;
    result.push(name);
    seen.add(identity);
  }
  return result;
}
