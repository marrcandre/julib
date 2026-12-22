import type { components } from "./generated/schema";
export type Tag = components["schemas"]["TagOut"];
export type Location = components["schemas"]["LocationOut"];
export type Copy = components["schemas"]["CopyOut"];
export type Book = components["schemas"]["BookOut"];
export type SearchCandidate = components["schemas"]["SearchCandidateOut"];
export type Person = components["schemas"]["PersonOut"];
export type Loan = components["schemas"]["LoanOut"];
export type EnrichmentField =
  components["schemas"]["EnrichmentPreviewIn"]["fields"][number];
export type EnrichmentPreview =
  components["schemas"]["EnrichmentPreviewOut"] & {
    retryAfterSeconds?: number;
  };
export type EnrichmentApply = components["schemas"]["EnrichmentApplyOut"] & {
  retryAfterSeconds?: number;
};
export type EditionCandidate = components["schemas"]["EditionCandidateOut"];
export type LibrarySummary = {
  id: number;
  name: string;
  role: "admin" | "member";
};
export type Session = Omit<components["schemas"]["SessionOut"], "library"> & {
  library: string | null;
  can_create_libraries: boolean;
  libraries: LibrarySummary[];
};
export class ApiError extends Error {
  constructor(
    message: string,
    public status?: number,
    public retryAfterSeconds?: number,
  ) {
    super(message);
  }
}
type ApiRequestOptions = RequestInit & {
  onResponse?: (response: Response) => void;
};
type EditionDiscovery = components["schemas"]["EditionDiscoveryOut"] & {
  retryAfterSeconds?: number;
};

function retryAfter(response: Response): number | undefined {
  const value = response.headers.get("Retry-After") || "";
  const seconds = /^[0-9]{1,6}$/.test(value) ? Number(value) : undefined;
  return seconds && seconds > 0 ? seconds : undefined;
}
let csrf = "";
export function setCsrf(token: string) {
  csrf = token;
}
export async function api<T = unknown>(
  path: string,
  options: ApiRequestOptions = {},
): Promise<T> {
  const { onResponse, ...requestOptions } = options;
  const headers = new Headers(options.headers);
  const libraryId = /^\/bibliotecas\/(\d+)(?:\/|$)/.exec(
    window.location.pathname,
  )?.[1];
  const unscoped =
    path === "/session" ||
    path === "/libraries" ||
    path === "/logout" ||
    path === "/preferences/catalog" ||
    path.startsWith("/public/");
  if (libraryId && !unscoped) headers.set("X-Library-ID", libraryId);
  else headers.delete("X-Library-ID");
  if (options.body && !(options.body instanceof FormData))
    headers.set("Content-Type", "application/json");
  if (options.method && options.method !== "GET")
    headers.set("X-CSRFToken", csrf);
  let response: Response;
  try {
    response = await fetch("/api/v1" + path, {
      ...requestOptions,
      headers,
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch (error) {
    if (
      requestOptions.signal?.aborted ||
      (error instanceof Error && error.name === "AbortError")
    )
      throw error;
    throw new ApiError(
      "Não foi possível confirmar o resultado. Reconecte e tente novamente; uma gravação pode ter sido concluída.",
    );
  }
  onResponse?.(response);
  const data = await response
    .json()
    .catch(() => ({ detail: "Resposta inesperada do servidor." }));
  if (!response.ok) {
    if (response.status === 401)
      throw new Error("Entre com sua conta Google para continuar.");
    throw new ApiError(
      typeof data.detail === "string"
        ? data.detail
        : "Confira os campos informados e tente novamente.",
      response.status,
      retryAfter(response),
    );
  }
  return data as T;
}
export const post = <T = unknown>(path: string, body: unknown = {}) =>
  api<T>(path, { method: "POST", body: JSON.stringify(body) });
export const discoverBookEditions = async (
  bookId: number,
  signal?: AbortSignal,
) => {
  let retryAfterSeconds: number | undefined;
  const result = await api<components["schemas"]["EditionDiscoveryOut"]>(
    `/books/${bookId}/enrichment/editions`,
    {
      method: "POST",
      body: "{}",
      signal,
      onResponse: (response) => {
        retryAfterSeconds = retryAfter(response);
      },
    },
  );
  return {
    ...result,
    ...(retryAfterSeconds ? { retryAfterSeconds } : {}),
  } as EditionDiscovery;
};
export const previewBookEnrichment = async (
  bookId: number,
  fields: EnrichmentField[],
  editionRef?: string,
  signal?: AbortSignal,
) => {
  let retryAfterSeconds: number | undefined;
  const result = await api<components["schemas"]["EnrichmentPreviewOut"]>(
    `/books/${bookId}/enrichment/preview`,
    {
      method: "POST",
      body: JSON.stringify({
        fields,
        ...(editionRef ? { edition_ref: editionRef } : {}),
      }),
      signal,
      onResponse: (response) => {
        retryAfterSeconds = retryAfter(response);
      },
    },
  );
  return {
    ...result,
    ...(retryAfterSeconds ? { retryAfterSeconds } : {}),
  } as EnrichmentPreview;
};
export const applyBookEnrichment = async (
  bookId: number,
  previewToken: string,
  selectedFields: EnrichmentField[],
  signal?: AbortSignal,
) => {
  let retryAfterSeconds: number | undefined;
  const result = await api<components["schemas"]["EnrichmentApplyOut"]>(
    `/books/${bookId}/enrichment/apply`,
    {
      method: "POST",
      body: JSON.stringify({
        preview_token: previewToken,
        selected_fields: selectedFields,
      }),
      signal,
      onResponse: (response) => {
        retryAfterSeconds = retryAfter(response);
      },
    },
  );
  return {
    ...result,
    ...(retryAfterSeconds ? { retryAfterSeconds } : {}),
  } as EnrichmentApply;
};
export function locationLabel(
  locations: Location[],
  id: number | null,
): string {
  if (!id) return "Sem localização";
  const loc = locations.find((l) => l.id === id);
  return loc
    ? (loc.parent_id ? locationLabel(locations, loc.parent_id) + " → " : "") +
        loc.name
    : "Sem localização";
}
export const today = () =>
  new Date().toLocaleDateString("en-CA", { timeZone: "America/Sao_Paulo" });
