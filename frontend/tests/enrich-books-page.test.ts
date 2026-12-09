import { afterEach, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import EnrichBooks from "../src/pages/EnrichBooks.vue";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function response(
  body: unknown,
  status = 200,
  headers: Record<string, string> = {},
) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers(headers),
    json: async () => body,
  };
}

const books = (count: number, isbn = "9780306406157") => ({
  items: Array.from({ length: count }, (_, index) => ({
    id: index + 1,
    title: `Livro ${index + 1}`,
    authors: ["Autoria desconhecida"],
    isbn,
    missing_fields: ["publisher", "cover_url"],
    complete: false,
  })),
  total: count,
  incomplete: count,
  counts: { publisher: count, cover_url: count },
  page: 1,
  page_size: 100,
});

const previewFor = (id: number) => ({
  preview_token: `token-${id}`,
  expires_at: "2026-12-05T15:00:00Z",
  per_field: {
    publisher: {
      status: "candidate",
      current: "",
      candidate: `Editora ${id}`,
      provenance: {
        source: "openlibrary",
        url: `https://openlibrary.org/books/OL${id}M`,
      },
    },
    cover_url: {
      status: "candidate",
      current: "",
      candidate: `https://covers.openlibrary.org/b/id/${id}-M.jpg`,
      provenance: {
        source: "openlibrary",
        url: `https://openlibrary.org/books/OL${id}M`,
      },
      image_sha256: "a".repeat(64),
    },
  },
});

it("limits explicit book selection to ten", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(books(12))));
  const wrapper = mount(EnrichBooks);
  await flushPromises();

  await wrapper
    .get('button[aria-label="Selecionar todos (máximo 10)"]')
    .trigger("click");
  expect(wrapper.text()).toContain("10 de 12 selecionados");
  expect(
    wrapper.findAll('input[type="checkbox"][data-book-id]:checked'),
  ).toHaveLength(10);
});

it("previews books sequentially and asks for one collective confirmation before individual applies", async () => {
  const calls: string[] = [];
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    calls.push(`${init?.method || "GET"} ${url}`);
    if (url.includes("/books/enrichment/catalog")) return response(books(2));
    if (url.endsWith("/books/1/enrichment/preview"))
      return response(previewFor(1));
    if (url.endsWith("/books/2/enrichment/preview"))
      return response(previewFor(2));
    if (url.endsWith("/books/1/enrichment/apply"))
      return response({
        applied: ["publisher"],
        preserved: [],
        conflicts: [],
        cover_status: "not_selected",
        book: { id: 1 },
      });
    if (url.endsWith("/books/2/enrichment/apply"))
      return response({
        applied: ["publisher"],
        preserved: [],
        conflicts: [],
        cover_status: "not_selected",
        book: { id: 2 },
      });
    throw new Error(`Unexpected request ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  const confirm = vi.fn().mockReturnValue(true);
  vi.stubGlobal("confirm", confirm);
  const wrapper = mount(EnrichBooks);
  await flushPromises();
  await wrapper.get('input[aria-label="Selecionar Livro 1"]').setValue(true);
  await wrapper.get('input[aria-label="Selecionar Livro 2"]').setValue(true);
  await wrapper
    .get('button[aria-label="Gerar prévias selecionadas"]')
    .trigger("click");
  await flushPromises();

  expect(calls.indexOf("POST /api/v1/books/1/enrichment/preview")).toBeLessThan(
    calls.indexOf("POST /api/v1/books/2/enrichment/preview"),
  );
  await wrapper.get('input[aria-label="Aplicar Editora 1"]').setValue(true);
  await wrapper.get('input[aria-label="Aplicar Editora 2"]').setValue(true);
  await wrapper
    .get('button[aria-label="Confirmar aplicação do lote"]')
    .trigger("click");
  await flushPromises();

  expect(confirm).toHaveBeenCalledTimes(1);
  expect(wrapper.find('li[data-state="applied"] small').text()).toContain(
    "Campos aplicados: Editora",
  );
  expect(calls.indexOf("POST /api/v1/books/1/enrichment/apply")).toBeLessThan(
    calls.indexOf("POST /api/v1/books/2/enrichment/apply"),
  );
  expect(
    JSON.parse(
      String(
        fetchMock.mock.calls.find(([url]) =>
          String(url).endsWith("/books/1/enrichment/apply"),
        )?.[1]?.body,
      ),
    ),
  ).toEqual({
    preview_token: "token-1",
    selected_fields: ["publisher"],
  });
});

it("pauses for explicit edition selection when a selected book has no ISBN", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(response(books(1, "")))
    .mockResolvedValueOnce(
      response({
        items: [
          {
            record_type: "edition",
            source: "openlibrary",
            source_id: "/books/OL55M",
            attributes: {
              title: "Edição escolhida",
              authors: ["Autoria desconhecida"],
              isbn: "9780306406157",
            },
            edition_ref: "signed-edition-55",
          },
        ],
      }),
    )
    .mockResolvedValueOnce(
      response({ ...previewFor(1), per_field: previewFor(1).per_field }),
    );
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(EnrichBooks);
  await flushPromises();
  await wrapper.get('input[aria-label="Selecionar Livro 1"]').setValue(true);
  await wrapper
    .get('button[aria-label="Gerar prévias selecionadas"]')
    .trigger("click");
  await flushPromises();
  expect(wrapper.text()).toContain("Selecione uma edição para Livro 1");
  expect(fetchMock).toHaveBeenCalledTimes(2);
  await wrapper
    .get('button[aria-label="Selecionar Edição escolhida para Livro 1"]')
    .trigger("click");
  await flushPromises();
  expect(JSON.parse(fetchMock.mock.calls[2][1].body)).toEqual({
    fields: ["publisher", "cover_url"],
    edition_ref: "signed-edition-55",
  });
});

it("retains completed preview progress through a provider cooldown", async () => {
  vi.useFakeTimers();
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(response(books(2)))
    .mockResolvedValueOnce(response(previewFor(1), 200, { "Retry-After": "3" }))
    .mockResolvedValueOnce(response(previewFor(2)));
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(EnrichBooks);
  await flushPromises();
  await wrapper.get('input[aria-label="Selecionar Livro 1"]').setValue(true);
  await wrapper.get('input[aria-label="Selecionar Livro 2"]').setValue(true);
  await wrapper
    .get('button[aria-label="Gerar prévias selecionadas"]')
    .trigger("click");
  await flushPromises();
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(wrapper.text()).toContain("Editora 1");
  expect(wrapper.text()).not.toContain("Editora 2");

  await vi.advanceTimersByTimeAsync(3000);
  await wrapper
    .findAll("button")
    .find((button) => button.text() === "Continuar prévias")!
    .trigger("click");
  await flushPromises();
  expect(fetchMock).toHaveBeenCalledTimes(3);
  expect(
    fetchMock.mock.calls.filter(([url]) =>
      String(url).endsWith("/books/1/enrichment/preview"),
    ),
  ).toHaveLength(1);
  expect(
    fetchMock.mock.calls.filter(([url]) =>
      String(url).endsWith("/books/2/enrichment/preview"),
    ),
  ).toHaveLength(1);
  wrapper.unmount();
});

it("cancels between applies while preserving the first result", async () => {
  let finishApply: ((value: unknown) => void) | undefined;
  const fetchMock = vi.fn((url: string) => {
    if (url.includes("/books/enrichment/catalog"))
      return Promise.resolve(response(books(2)));
    if (url.endsWith("/books/1/enrichment/preview"))
      return Promise.resolve(response(previewFor(1)));
    if (url.endsWith("/books/2/enrichment/preview"))
      return Promise.resolve(response(previewFor(2)));
    if (url.endsWith("/books/1/enrichment/apply"))
      return new Promise((resolve) => {
        finishApply = resolve;
      });
    throw new Error(`Unexpected request ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("confirm", vi.fn().mockReturnValue(true));
  const wrapper = mount(EnrichBooks);
  await flushPromises();
  await wrapper.get('input[aria-label="Selecionar Livro 1"]').setValue(true);
  await wrapper.get('input[aria-label="Selecionar Livro 2"]').setValue(true);
  await wrapper
    .get('button[aria-label="Gerar prévias selecionadas"]')
    .trigger("click");
  await flushPromises();
  await wrapper.get('input[aria-label="Aplicar Editora 1"]').setValue(true);
  await wrapper.get('input[aria-label="Aplicar Editora 2"]').setValue(true);
  await wrapper
    .get('button[aria-label="Confirmar aplicação do lote"]')
    .trigger("click");
  await vi.waitFor(() => expect(finishApply).toBeDefined());
  await wrapper
    .get('button[aria-label="Cancelar aplicações restantes"]')
    .trigger("click");
  finishApply!(
    response({
      applied: ["publisher"],
      preserved: [],
      conflicts: [],
      cover_status: "not_selected",
      book: { id: 1 },
    }),
  );
  await flushPromises();

  expect(wrapper.find('li[data-state="applied"]').exists()).toBe(true);
  expect(wrapper.find('li[data-state="not_sent"] strong').text()).toBe(
    "Livro 2",
  );
  expect(
    fetchMock.mock.calls.some(([url]) =>
      String(url).endsWith("/books/2/enrichment/apply"),
    ),
  ).toBe(false);
});

it("continues every pending apply after the provider cooldown expires", async () => {
  vi.useFakeTimers();
  let firstApplyCalls = 0;
  const calls: string[] = [];
  const fetchMock = vi.fn(async (url: string) => {
    calls.push(url);
    if (url.includes("/books/enrichment/catalog")) return response(books(3));
    for (const id of [1, 2, 3]) {
      if (url.endsWith(`/books/${id}/enrichment/preview`))
        return response(previewFor(id));
      if (url.endsWith(`/books/${id}/enrichment/apply`)) {
        if (id === 1 && firstApplyCalls++ === 0)
          return response({ detail: "limited" }, 429, { "Retry-After": "2" });
        return response({
          applied: ["publisher"],
          preserved: [],
          conflicts: [],
          cover_status: "not_selected",
          book: { id },
        });
      }
    }
    throw new Error(`Unexpected request ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("confirm", vi.fn().mockReturnValue(true));
  const wrapper = mount(EnrichBooks);
  await flushPromises();
  for (const id of [1, 2, 3])
    await wrapper
      .get(`input[aria-label="Selecionar Livro ${id}"]`)
      .setValue(true);
  await wrapper
    .get('button[aria-label="Gerar prévias selecionadas"]')
    .trigger("click");
  await flushPromises();
  for (const id of [1, 2, 3])
    await wrapper
      .get(`input[aria-label="Aplicar Editora ${id}"]`)
      .setValue(true);
  await wrapper
    .get('button[aria-label="Confirmar aplicação do lote"]')
    .trigger("click");
  await flushPromises();

  expect(calls.filter((url) => url.endsWith("/enrichment/apply"))).toHaveLength(
    1,
  );
  expect(wrapper.findAll('li[data-state="not_sent"]')).toHaveLength(2);
  await vi.advanceTimersByTimeAsync(2000);
  await wrapper
    .get('button[aria-label="Continuar aplicações"]')
    .trigger("click");
  await flushPromises();

  expect(calls.filter((url) => url.endsWith("/enrichment/apply"))).toHaveLength(
    4,
  );
  expect(wrapper.findAll('li[data-state="applied"]')).toHaveLength(3);
  wrapper.unmount();
});

it("stops starting later applies when the batch page unmounts", async () => {
  let finishApply: ((value: unknown) => void) | undefined;
  const fetchMock = vi.fn((url: string) => {
    if (url.includes("/books/enrichment/catalog"))
      return Promise.resolve(response(books(2)));
    if (url.endsWith("/books/1/enrichment/preview"))
      return Promise.resolve(response(previewFor(1)));
    if (url.endsWith("/books/2/enrichment/preview"))
      return Promise.resolve(response(previewFor(2)));
    if (url.endsWith("/books/1/enrichment/apply"))
      return new Promise((resolve) => {
        finishApply = resolve;
      });
    throw new Error(`Unexpected request ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("confirm", vi.fn().mockReturnValue(true));
  const wrapper = mount(EnrichBooks);
  await flushPromises();
  await wrapper.get('input[aria-label="Selecionar Livro 1"]').setValue(true);
  await wrapper.get('input[aria-label="Selecionar Livro 2"]').setValue(true);
  await wrapper
    .get('button[aria-label="Gerar prévias selecionadas"]')
    .trigger("click");
  await flushPromises();
  await wrapper.get('input[aria-label="Aplicar Editora 1"]').setValue(true);
  await wrapper.get('input[aria-label="Aplicar Editora 2"]').setValue(true);
  await wrapper
    .get('button[aria-label="Confirmar aplicação do lote"]')
    .trigger("click");
  await vi.waitFor(() => expect(finishApply).toBeDefined());

  wrapper.unmount();
  finishApply!(
    response({
      applied: ["publisher"],
      preserved: [],
      conflicts: [],
      cover_status: "not_selected",
      book: { id: 1 },
    }),
  );
  await flushPromises();

  expect(
    fetchMock.mock.calls.some(([url]) =>
      String(url).endsWith("/books/2/enrichment/apply"),
    ),
  ).toBe(false);
});

it("retries only the cover with the existing book token", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(response(books(1)))
    .mockResolvedValueOnce(response(previewFor(1)))
    .mockResolvedValueOnce(
      response({
        applied: ["publisher"],
        preserved: [],
        conflicts: ["cover_url"],
        cover_status: "failed",
        book: { id: 1 },
      }),
    )
    .mockResolvedValueOnce(
      response({
        applied: ["cover_url"],
        preserved: [],
        conflicts: [],
        cover_status: "applied",
        book: { id: 1 },
      }),
    );
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("confirm", vi.fn().mockReturnValue(true));
  const wrapper = mount(EnrichBooks);
  await flushPromises();
  await wrapper.get('input[aria-label="Selecionar Livro 1"]').setValue(true);
  await wrapper
    .get('button[aria-label="Gerar prévias selecionadas"]')
    .trigger("click");
  await flushPromises();
  await wrapper.get('input[aria-label="Aplicar Editora 1"]').setValue(true);
  await wrapper.get('input[aria-label="Aplicar Capa 1"]').setValue(true);
  await wrapper
    .get('button[aria-label="Confirmar aplicação do lote"]')
    .trigger("click");
  await flushPromises();
  expect(wrapper.find('li[data-state="partial"] small').text()).toContain(
    "Metadados aplicados (Editora)",
  );
  await wrapper
    .get('button[aria-label="Tentar novamente a capa de Livro 1"]')
    .trigger("click");
  await flushPromises();
  expect(fetchMock).toHaveBeenCalledTimes(4);
  expect(JSON.parse(fetchMock.mock.calls[3][1].body)).toEqual({
    preview_token: "token-1",
    selected_fields: ["cover_url"],
  });
});

it("names applied fields alongside partial conflicts and preserved fields", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(response(books(1)))
    .mockResolvedValueOnce(response(previewFor(1)))
    .mockResolvedValueOnce(
      response({
        applied: ["description"],
        preserved: [],
        conflicts: ["publisher"],
        cover_status: "not_selected",
        book: { id: 1 },
      }),
    );
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("confirm", vi.fn().mockReturnValue(true));
  const wrapper = mount(EnrichBooks);
  await flushPromises();
  await wrapper.get('input[aria-label="Selecionar Livro 1"]').setValue(true);
  await wrapper
    .get('button[aria-label="Gerar prévias selecionadas"]')
    .trigger("click");
  await flushPromises();
  await wrapper.get('input[aria-label="Aplicar Editora 1"]').setValue(true);
  await wrapper
    .get('button[aria-label="Confirmar aplicação do lote"]')
    .trigger("click");
  await flushPromises();

  expect(wrapper.find('li[data-state="partial"] strong').text()).toBe(
    "Livro 1",
  );
  expect(wrapper.text()).toContain("Campos aplicados (Descrição)");
  expect(wrapper.text()).toContain("conflitos: Editora");
  wrapper.unmount();
});
