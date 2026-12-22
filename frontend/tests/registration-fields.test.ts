import { expect, it } from "vitest";
import {
  acceptSuggestion,
  createFieldStates,
  fieldStatesFromExternalValues,
  invalidateFieldIdentity,
  markFieldManual,
  normalizeAuthors,
  reviewCandidateFields,
  provenanceForPayload,
  rejectSuggestion,
  restorePrevious,
  stageSuggestion,
} from "../src/registration-fields";

const google = {
  source: "google",
  source_id: "volume-1",
  url: "",
  alternatives: [],
  record_type: null,
};

it("starts with manual fields and carries only attributed external fields", () => {
  const states = createFieldStates();
  expect(states.title.origin).toBe("manual");
  states.title = {
    origin: "external",
    provenance: google,
    identity: "isbn:9780261102217",
  };

  expect(provenanceForPayload(states)).toEqual({ title: google });
});

it("tracks external fields even when a provider omitted field provenance", () => {
  const states = fieldStatesFromExternalValues({}, "isbn:9780261102217", {
    title: "Resultado externo",
    publisher: "",
  });

  expect(states.title).toEqual({
    origin: "external",
    identity: "isbn:9780261102217",
  });
  expect(states.publisher.origin).toBe("manual");
});

it("stages a conflicting external suggestion without changing the current value", () => {
  const state = stageSuggestion(createFieldStates().title, {
    value: "Título externo",
    provenance: google,
    identity: "isbn:9780261102217",
  });

  expect(state.origin).toBe("manual");
  expect(state.suggestion?.value).toBe("Título externo");
  expect(
    provenanceForPayload({ ...createFieldStates(), title: state }),
  ).toEqual({});
});

it("fills empty fields and stages conflicting values without overwriting manual text", () => {
  const states = createFieldStates();
  const result = reviewCandidateFields(
    { title: "Meu título", publisher: "", authors: "" },
    states,
    {
      title: "Título externo",
      publisher: "Editora externa",
      authors: "Ada Lovelace",
    },
    { title: google, publisher: google, authors: google },
    "isbn:9780261102217",
  );

  expect(result.values).toEqual({
    title: "Meu título",
    publisher: "Editora externa",
    authors: "Ada Lovelace",
  });
  expect(result.states.title.suggestion).toEqual({
    value: "Título externo",
    provenance: google,
    identity: "isbn:9780261102217",
  });
  expect(result.states.publisher.origin).toBe("external");
  expect(result.states.publisher.previous?.value).toBe("");
  expect(provenanceForPayload(result.states)).toEqual({
    publisher: google,
    authors: google,
  });
});

it("clears an older pending suggestion when the next candidate omits or matches the field", () => {
  const initialStates = createFieldStates();
  const firstReview = reviewCandidateFields(
    { title: "Meu título" },
    initialStates,
    { title: "Título externo" },
    { title: google },
    "isbn:9780261102217",
  );
  expect(firstReview.states.title.suggestion?.value).toBe("Título externo");

  const matchingReview = reviewCandidateFields(
    firstReview.values,
    firstReview.states,
    { title: "Meu título" },
    { title: google },
    "isbn:9780261102217",
  );
  expect(matchingReview.states.title.suggestion).toBeUndefined();
  expect(matchingReview.states.title.origin).toBe("manual");

  const secondConflict = reviewCandidateFields(
    matchingReview.values,
    matchingReview.states,
    { title: "Outra sugestão" },
    { title: google },
    "isbn:9780261102217",
  );
  const emptyReview = reviewCandidateFields(
    secondConflict.values,
    secondConflict.states,
    { title: "   " },
    {},
    "isbn:9780261102217",
  );
  expect(emptyReview.states.title.suggestion).toBeUndefined();
  expect(emptyReview.values.title).toBe("Meu título");

  const thirdConflict = reviewCandidateFields(
    emptyReview.values,
    emptyReview.states,
    { title: "Outra sugestão" },
    { title: google },
    "isbn:9780261102217",
  );
  const omittedReview = reviewCandidateFields(
    thirdConflict.values,
    thirdConflict.states,
    {},
    {},
    "isbn:9780261102217",
  );
  expect(omittedReview.states.title.suggestion).toBeUndefined();
  expect(omittedReview.values.title).toBe("Meu título");
});

it("compares candidate fields after their own normalization without changing manual values", () => {
  const manual = {
    title: "Meu  Cafe\u0301",
    description: "Primeiro parágrafo\ncontinua.\n\nSegundo  parágrafo.",
    authors: "Ana SILVA; Bea Costa",
    subjects: "Fantasia\n História ",
    page_count: 320,
  };
  const equivalent = reviewCandidateFields(
    manual,
    createFieldStates(),
    {
      title: "Meu Café",
      description: " Primeiro parágrafo continua.\r\n\r\nSegundo parágrafo. ",
      authors: "Ana Silva; Bea Costa",
      subjects: "história\nfantasia\nFANTASIA",
      page_count: "320",
    },
    {},
    "isbn:9780261102217",
  );

  expect(equivalent.values).toEqual(manual);
  for (const field of [
    "title",
    "description",
    "authors",
    "subjects",
    "page_count",
  ] as const) {
    expect(equivalent.states[field].suggestion).toBeUndefined();
  }
  expect(provenanceForPayload(equivalent.states)).toEqual({});

  const divergent = reviewCandidateFields(
    manual,
    equivalent.states,
    {
      authors: "Bea Costa; Ana Silva",
      subjects: "Fantasia\nAventura",
      description: "Primeiro parágrafo continua. Segundo parágrafo.",
      page_count: 321,
    },
    {
      authors: google,
      subjects: google,
      description: google,
      page_count: google,
    },
    "isbn:9780261102217",
  );
  expect(divergent.values).toEqual(manual);
  expect(divergent.states.authors.suggestion?.value).toBe(
    "Bea Costa; Ana Silva",
  );
  expect(divergent.states.subjects.suggestion?.value).toBe(
    "Fantasia\nAventura",
  );
  expect(divergent.states.description.suggestion?.value).toBe(
    "Primeiro parágrafo continua. Segundo parágrafo.",
  );
  expect(divergent.states.page_count.suggestion?.value).toBe(321);
});

it("accepts, restores, or rejects a suggestion without merging values", () => {
  const pending = stageSuggestion(createFieldStates().title, {
    value: "Título externo",
    provenance: google,
    identity: "isbn:9780261102217",
  });
  const accepted = acceptSuggestion(pending, "Título manual");

  expect(accepted.value).toBe("Título externo");
  expect(accepted.state.origin).toBe("external");
  expect(accepted.state.previous?.value).toBe("Título manual");
  expect(accepted.state.manualBaseline).toBe("Título manual");

  const undone = restorePrevious(accepted.state);
  expect(undone.value).toBe("Título manual");
  expect(undone.state.origin).toBe("manual");

  expect(rejectSuggestion(pending).suggestion).toBeUndefined();
});

it("manual edits remove external provenance while retaining the current value", () => {
  const external = {
    origin: "external" as const,
    provenance: google,
    identity: "isbn:9780261102217",
    manualBaseline: "Antes",
  };

  const state = markFieldManual(external);
  expect(state.origin).toBe("manual");
  expect(
    provenanceForPayload({ ...createFieldStates(), title: state }),
  ).toEqual({});
});

it("restores a manual baseline when an external field identity is invalidated", () => {
  const external = {
    origin: "external" as const,
    provenance: google,
    identity: "isbn:9780261102217",
    manualBaseline: "Título manual",
  };

  expect(invalidateFieldIdentity(external, "Título externo", "")).toEqual({
    state: { origin: "manual" },
    value: "Título manual",
  });
});

it("restores the manual provenance with its baseline after an ISBN change", () => {
  const manualProvenance = { ...google, source: "manual", source_id: "" };
  const manual = {
    origin: "manual" as const,
    provenance: manualProvenance,
  };
  const accepted = acceptSuggestion(
    stageSuggestion(manual, {
      value: "Título externo",
      provenance: google,
      identity: "isbn:9780261102217",
    }),
    "Meu título manual",
  );

  expect(invalidateFieldIdentity(accepted.state, accepted.value, "")).toEqual({
    state: manual,
    value: "Meu título manual",
  });
});

it("normalizes duplicate authors by whitespace and case, preserving first spelling", () => {
  expect(
    normalizeAuthors([
      "  Ada   Lovelace ",
      "ada lovelace",
      " GRACE HOPPER ",
      "Grace   Hopper",
      "Straße",
      "STRASSE",
    ]),
  ).toEqual(["Ada Lovelace", "GRACE HOPPER", "Straße"]);
});

it("normalizes compatibility characters when applying Unicode case folding", () => {
  expect(normalizeAuthors(["oﬃce", "office"])).toEqual(["oﬃce"]);
  expect(normalizeAuthors(["µ", "μ"])).toEqual(["µ"]);
  expect(normalizeAuthors(["ος", "οσ"])).toEqual(["ος"]);
  expect(normalizeAuthors(["Ꭰ", "ꭰ"])).toEqual(["Ꭰ"]);
});

it("normalizes author whitespace with the same Unicode set as Python", () => {
  expect(normalizeAuthors(["Ada\u0085Lovelace", "Ada Lovelace"])).toEqual([
    "Ada Lovelace",
  ]);
  expect(normalizeAuthors(["Ada\u001cLovelace", "Ada Lovelace"])).toEqual([
    "Ada Lovelace",
  ]);
  expect(normalizeAuthors(["Ada\ufeffLovelace", "Ada Lovelace"])).toEqual([
    "Ada\ufeffLovelace",
    "Ada Lovelace",
  ]);
});

it("keeps Python 15.1 unassigned characters distinct from newer lowercase mappings", () => {
  expect(normalizeAuthors(["\uA7CB", "\u0264"])).toEqual(["\uA7CB", "\u0264"]);
});
