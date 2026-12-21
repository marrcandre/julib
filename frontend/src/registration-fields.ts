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
      (typeof suggestedValue === "string" && !suggestedValue.trim())
    )
      continue;

    const currentValue = currentValues[field];
    if (currentValue === suggestedValue) continue;
    const suggestion: PendingFieldSuggestion = {
      value: suggestedValue,
      ...(provenance[field] ? { provenance: provenance[field] } : {}),
      identity,
    };
    const currentIsEmpty =
      currentValue === undefined ||
      currentValue === null ||
      (typeof currentValue === "string" && !currentValue.trim());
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
    return { state: { origin: "manual" }, value: currentValue };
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
