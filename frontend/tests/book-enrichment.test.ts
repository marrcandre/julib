import { afterEach, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import BookEnrichmentPreview from "../src/components/BookEnrichmentPreview.vue";
import { ApiError, api } from "../src/api";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const preview = {
  preview_token: "signed-preview",
  expires_at: "2026-12-05T15:00:00Z",
  per_field: {
    title: { status: "preserved", current: "Título informado" },
    publisher: {
      status: "candidate",
      current: "",
      candidate: "Editora encontrada",
      provenance: {
        source: "openlibrary",
        url: "https://openlibrary.org/books/OL1M",
      },
    },
    authors: { status: "not_found", current: [] },
  },
};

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

it("preserves Retry-After in a typed API error without exposing response headers", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      response({ detail: "Aguarde antes de consultar novamente." }, 429, {
        "Retry-After": "17",
        "Set-Cookie": "secret",
      }),
    ),
  );

  try {
    await api("/books/3/enrichment/preview", { method: "POST", body: "{}" });
    throw new Error("Expected API rejection");
  } catch (error) {
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).retryAfterSeconds).toBe(17);
    expect((error as Error).message).not.toContain("secret");
  }
});

it("shows preserved values and candidate sources, then applies only explicitly selected fields", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(response(preview))
    .mockResolvedValueOnce(
      response({
        applied: ["publisher"],
        preserved: [],
        conflicts: [],
        cover_status: "not_selected",
        book: {
          id: 3,
          title: "Título informado",
          publisher: "Editora encontrada",
        },
      }),
    );
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(BookEnrichmentPreview, {
    props: {
      bookId: 3,
      isbn: "9780306406157",
      fields: ["title", "publisher", "authors"],
    },
  });

  await wrapper.get("button").trigger("click");
  await flushPromises();
  expect(wrapper.text()).toContain("Título informado");
  expect(wrapper.text()).toContain("Open Library");
  expect(wrapper.text()).toContain("Sem candidato");
  const publisher = wrapper.get('input[type="checkbox"][value="publisher"]');
  await publisher.setValue(true);
  await wrapper.get("button.apply-selection").trigger("click");
  await flushPromises();

  expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/books/3/enrichment/apply");
  expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({
    preview_token: "signed-preview",
    selected_fields: ["publisher"],
  });
  expect(wrapper.emitted("applied")).toHaveLength(1);
});

it("explains when a missing value is inconclusive because a provider failed", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      response({
        ...preview,
        per_field: {
          publisher: {
            status: "inconclusive",
            current: "",
            reason: "provider_failure",
          },
        },
      }),
    ),
  );
  const wrapper = mount(BookEnrichmentPreview, {
    props: { bookId: 3, isbn: "9780306406157", fields: ["publisher"] },
  });

  await wrapper.get("button").trigger("click");
  await flushPromises();

  expect(wrapper.text()).toContain("Inconclusivo");
  expect(wrapper.text()).toContain("Uma fonte não respondeu corretamente.");
  expect(wrapper.text()).not.toContain("Sem candidato");
});

it("discovers and requires explicit edition selection for a book without ISBN", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      response({
        items: [
          {
            record_type: "edition",
            source: "openlibrary",
            source_id: "/books/OL7M",
            attributes: {
              title: "Edição A",
              isbn: "9780306406157",
              authors: ["Autoria desconhecida"],
            },
            edition_ref: "signed-edition",
          },
        ],
      }),
    )
    .mockResolvedValueOnce(response(preview));
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(BookEnrichmentPreview, {
    props: { bookId: 8, isbn: "", fields: ["publisher"] },
  });

  await wrapper.get("button").trigger("click");
  await flushPromises();
  expect(wrapper.text()).toContain("Selecione a edição");
  expect(fetchMock).toHaveBeenCalledTimes(1);
  await wrapper
    .get('button[aria-label="Selecionar Edição A"]')
    .trigger("click");
  await flushPromises();
  expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({
    fields: ["publisher"],
    edition_ref: "signed-edition",
  });
});

it("explains when no edition matches a book without ISBN", async () => {
  const fetchMock = vi.fn().mockResolvedValue(response({ items: [] }));
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(BookEnrichmentPreview, {
    props: { bookId: 9, isbn: "", fields: ["publisher"] },
  });
  await wrapper.get("button").trigger("click");
  await flushPromises();
  expect(wrapper.get('[role="status"]').text()).toContain(
    "Nenhuma edição correspondente foi encontrada.",
  );
  expect(fetchMock).toHaveBeenCalledTimes(1);
  wrapper.unmount();
});

it("reports an expired preview and does not claim that fields were applied", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(response(preview))
    .mockResolvedValueOnce(response({ detail: "A prévia expirou." }, 422));
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(BookEnrichmentPreview, {
    props: { bookId: 3, isbn: "1234567890", fields: ["publisher"] },
  });
  await wrapper.get("button").trigger("click");
  await flushPromises();
  await wrapper.get('input[value="publisher"]').setValue(true);
  await wrapper.get("button.apply-selection").trigger("click");
  await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain("A prévia expirou.");
  expect(wrapper.emitted("applied")).toBeUndefined();
  wrapper.unmount();
});

it("offers a cover-only retry after partial success without repeating preview", async () => {
  const coverPreview = {
    preview_token: "cover-token",
    expires_at: "2026-12-05T15:00:00Z",
    per_field: {
      publisher: {
        status: "candidate",
        current: "",
        candidate: "Editora encontrada",
        provenance: {
          source: "openlibrary",
          url: "https://openlibrary.org/books/OL1M",
        },
      },
      cover_url: {
        status: "candidate",
        current: "",
        candidate: "https://covers.openlibrary.org/a.jpg",
        provenance: {
          source: "openlibrary",
          url: "https://openlibrary.org/books/OL1M",
        },
      },
    },
  };
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(response(coverPreview))
    .mockResolvedValueOnce(
      response({
        applied: ["publisher"],
        preserved: [],
        conflicts: ["cover_url"],
        cover_status: "failed",
        book: { id: 3 },
      }),
    )
    .mockResolvedValueOnce(
      response({
        applied: [],
        preserved: [],
        conflicts: [],
        cover_status: "applied",
        book: { id: 3, cover_url: "https://covers.openlibrary.org/a.jpg" },
      }),
    );
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(BookEnrichmentPreview, {
    props: {
      bookId: 3,
      isbn: "1234567890",
      fields: ["publisher", "cover_url"],
    },
  });

  await wrapper.get("button").trigger("click");
  await flushPromises();
  await wrapper.get('input[value="publisher"]').setValue(true);
  await wrapper.get('input[value="cover_url"]').setValue(true);
  await wrapper.get("button.apply-selection").trigger("click");
  await flushPromises();
  expect(wrapper.text()).toContain(
    "Metadados salvos; não foi possível armazenar a capa.",
  );
  await wrapper
    .get('button[aria-label="Tentar novamente a capa"]')
    .trigger("click");
  await flushPromises();

  expect(fetchMock).toHaveBeenCalledTimes(3);
  expect(JSON.parse(fetchMock.mock.calls[2][1].body)).toEqual({
    preview_token: "cover-token",
    selected_fields: ["cover_url"],
  });
});

it("cancels a pending preview without starting an apply", async () => {
  let requestSignal: AbortSignal | undefined;
  vi.stubGlobal(
    "fetch",
    vi.fn((_url, init) => {
      requestSignal = init.signal;
      return new Promise(() => {});
    }),
  );
  const wrapper = mount(BookEnrichmentPreview, {
    props: { bookId: 3, isbn: "1234567890", fields: ["publisher"] },
  });
  await wrapper.get("button").trigger("click");
  await wrapper.get('button[aria-label="Cancelar consulta"]').trigger("click");
  await flushPromises();
  expect(requestSignal?.aborted).toBe(true);
  expect(wrapper.emitted("applied")).toBeUndefined();
  expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  wrapper.unmount();
});

it("does not repeat a rate-limited lookup before Retry-After expires", async () => {
  vi.useFakeTimers();
  const fetchMock = vi.fn().mockResolvedValue(
    response({ detail: "Consultas temporariamente limitadas." }, 429, {
      "Retry-After": "5",
    }),
  );
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(BookEnrichmentPreview, {
    props: { bookId: 3, isbn: "1234567890", fields: ["publisher"] },
  });
  await wrapper.get("button").trigger("click");
  await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain(
    "Tente novamente em 5 s.",
  );
  const retry = wrapper.get('button[aria-label="Consultar novamente"]');
  expect((retry.element as HTMLButtonElement).disabled).toBe(true);
  expect(fetchMock).toHaveBeenCalledTimes(1);

  await vi.advanceTimersByTimeAsync(5000);
  await flushPromises();
  expect(
    (
      wrapper.get('button[aria-label="Consultar novamente"]')
        .element as HTMLButtonElement
    ).disabled,
  ).toBe(false);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  wrapper.unmount();
});

it("traps keyboard focus in the preview and restores it to the launch button", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(preview)));
  const wrapper = mount(BookEnrichmentPreview, {
    props: { bookId: 3, isbn: "1234567890", fields: ["publisher"] },
    attachTo: document.body,
  });
  const trigger = wrapper.get('button[aria-label="Enriquecer dados"]');
  (trigger.element as HTMLButtonElement).focus();
  await trigger.trigger("click");
  await flushPromises();
  const dialog = wrapper.get('[role="dialog"]');
  const focusable = dialog.findAll(
    "button:not([disabled]), input:not([disabled])",
  );
  expect(dialog.element.contains(document.activeElement)).toBe(true);
  expect(focusable.length).toBeGreaterThan(1);

  await focusable[0].trigger("keydown", { key: "Tab", shiftKey: true });
  expect(document.activeElement).toBe(focusable.at(-1)!.element);
  await dialog.trigger("keydown", { key: "Escape" });
  await flushPromises();
  expect(wrapper.find('[role="dialog"]').exists()).toBe(false);
  expect(document.activeElement).toBe(trigger.element);
  wrapper.unmount();
});

it("respects a provider Retry-After attached to a successful partial preview", async () => {
  vi.useFakeTimers();
  const fetchMock = vi
    .fn()
    .mockResolvedValue(response(preview, 200, { "Retry-After": "4" }));
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(BookEnrichmentPreview, {
    props: { bookId: 3, isbn: "1234567890", fields: ["publisher"] },
  });
  await wrapper.get("button").trigger("click");
  await flushPromises();
  expect(wrapper.get('[role="status"]').text()).toContain("Aguarde 4 s");
  expect(
    (wrapper.get('input[value="publisher"]').element as HTMLInputElement)
      .disabled,
  ).toBe(true);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  wrapper.unmount();
});

it("reports a concurrently attached manual cover as preserved instead of applied", async () => {
  const withCover = {
    ...preview,
    per_field: {
      cover_url: {
        status: "candidate",
        current: "",
        candidate: "https://covers.openlibrary.org/a.jpg",
        provenance: {
          source: "openlibrary",
          url: "https://openlibrary.org/books/OL1M",
        },
      },
    },
  };
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(response(withCover))
    .mockResolvedValueOnce(
      response({
        applied: [],
        preserved: ["cover_url"],
        conflicts: [],
        cover_status: "preserved",
        book: { id: 3, cover_url: "https://manual.example/cover.jpg" },
      }),
    );
  vi.stubGlobal("fetch", fetchMock);
  const wrapper = mount(BookEnrichmentPreview, {
    props: { bookId: 3, isbn: "1234567890", fields: ["cover_url"] },
  });
  await wrapper.get("button").trigger("click");
  await flushPromises();
  await wrapper.get('input[value="cover_url"]').setValue(true);
  await wrapper.get("button.apply-selection").trigger("click");
  await flushPromises();
  expect(wrapper.text()).toContain("Uma capa existente foi preservada");
  expect(wrapper.text()).not.toContain("Capa aplicada.");
  expect(
    wrapper.find('button[aria-label="Tentar novamente a capa"]').exists(),
  ).toBe(false);
  wrapper.unmount();
});
