import { test, expect } from "@playwright/test";

test("registration keeps field provenance, manual edits, authors, subjects, and tags separate", async ({
  page,
}) => {
  const provenance = {
    title: {
      source: "google",
      source_id: "volume-1",
      url: "",
      alternatives: [],
    },
    authors: {
      source: "google",
      source_id: "volume-1",
      url: "",
      alternatives: [],
    },
    publisher: {
      source: "cbl",
      source_id: "isbn-1",
      url: "",
      alternatives: [],
    },
    subjects: {
      source: "google",
      source_id: "volume-1",
      url: "",
      alternatives: [],
    },
  };
  const candidate = {
    title: "Título sugerido",
    subtitle: "",
    description: "",
    subjects: ["Ficção"],
    authors: ["  Ada   Lovelace ", "ada lovelace", "Grace Hopper"],
    isbn: "",
    publisher: "Editora",
    edition: "",
    year: "",
    language: "",
    page_count: null,
    cover_url: "",
    source: "google",
    source_id: "volume-1",
    provenance,
  };
  let enrichmentPayload: Record<string, unknown> | undefined;
  let registrationPayload: Record<string, unknown> | undefined;
  let releaseEnrichment!: () => void;
  const enrichmentGate = new Promise<void>((resolve) => {
    releaseEnrichment = resolve;
  });
  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/session"))
      return route.fulfill({
        json: {
          user_id: 1,
          name: "Teste",
          email: "test@example.com",
          technical: false,
          library: "Teste",
          libraries: [{ id: 7, name: "Teste", role: "admin" }],
          can_create_libraries: false,
          csrf: "test",
          avatar_url: "",
        },
      });
    if (url.pathname.endsWith("/books"))
      return route.fulfill({ json: { items: [], total: 0 } });
    if (url.pathname.endsWith("/tags"))
      return route.fulfill({ json: [{ id: 7, name: "Tag pessoal" }] });
    if (url.pathname.endsWith("/search"))
      return route.fulfill({ json: [candidate] });
    if (url.pathname.endsWith("/search/enrich")) {
      enrichmentPayload = route.request().postDataJSON();
      await enrichmentGate;
      return route.fulfill({ json: candidate });
    }
    if (url.pathname.endsWith("/registrations")) {
      registrationPayload = route.request().postDataJSON();
      return route.fulfill({
        json: { book_id: 1, copy_id: 1, number: 1 },
      });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto("/livros");
  await page
    .getByRole("button", { name: "Adicionar livro", exact: true })
    .click();
  await page.getByRole("menuitem", { name: "Buscar livro" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator(".p-multiselect").click();
  await page.getByRole("option", { name: "Tag pessoal" }).click();
  await dialog
    .getByRole("textbox", { name: "Buscar em APIs" })
    .fill("busca textual");
  await dialog
    .getByRole("button", { name: "Buscar dados", exact: true })
    .click();
  await dialog.getByRole("button", { name: /Título sugerido/ }).click();
  await expect.poll(() => enrichmentPayload).toBeDefined();
  expect(enrichmentPayload?.authors).toEqual(["Ada Lovelace", "Grace Hopper"]);
  expect(enrichmentPayload?.subjects).toEqual(["Ficção"]);
  expect(enrichmentPayload?.tag_ids).toEqual([7]);

  await expect(
    dialog.getByLabel("Autores * (separe por ponto e vírgula)"),
  ).toHaveValue("Ada Lovelace; Grace Hopper");
  await expect(dialog.getByLabel("Categorias / Assuntos")).toHaveValue(
    "Ficção",
  );
  const title = dialog.getByLabel("Título *", { exact: true });
  await title.fill("Título temporário");
  await title.fill("Título sugerido");
  releaseEnrichment();
  await expect(
    dialog.getByRole("button", { name: "Salvar", exact: true }),
  ).toBeEnabled();
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect.poll(() => registrationPayload).toBeDefined();

  const savedBook = registrationPayload?.book as Record<string, unknown>;
  expect(savedBook.title).toBe("Título sugerido");
  expect(savedBook.authors).toEqual(["Ada Lovelace", "Grace Hopper"]);
  expect(savedBook.subjects).toEqual(["Ficção"]);
  expect(savedBook.tag_ids).toEqual([7]);
  expect(savedBook.provenance).toEqual({
    authors: provenance.authors,
    publisher: provenance.publisher,
    subjects: provenance.subjects,
  });
});

test("delayed enrichment does not restore a field edited and cleared while pending", async ({
  page,
}) => {
  const candidate = {
    title: "",
    subtitle: "",
    description: "",
    subjects: [],
    authors: [],
    isbn: "",
    publisher: "",
    edition: "",
    year: "",
    language: "",
    page_count: null,
    cover_url: "",
    source: "google",
    source_id: "volume-1",
    provenance: {},
  };
  const enriched = {
    ...candidate,
    title: "Título atrasado",
    provenance: {
      title: {
        source: "google",
        source_id: "volume-1",
        url: "",
        alternatives: [],
      },
    },
  };
  let releaseEnrichment!: () => void;
  const enrichmentGate = new Promise<void>((resolve) => {
    releaseEnrichment = resolve;
  });
  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/session"))
      return route.fulfill({
        json: {
          user_id: 1,
          name: "Teste",
          email: "test@example.com",
          technical: false,
          library: "Teste",
          libraries: [{ id: 7, name: "Teste", role: "admin" }],
          can_create_libraries: false,
          csrf: "test",
          avatar_url: "",
        },
      });
    if (url.pathname.endsWith("/books"))
      return route.fulfill({ json: { items: [], total: 0 } });
    if (url.pathname.endsWith("/tags")) return route.fulfill({ json: [] });
    if (url.pathname.endsWith("/search"))
      return route.fulfill({ json: [candidate] });
    if (url.pathname.endsWith("/search/enrich")) {
      await enrichmentGate;
      return route.fulfill({ json: enriched });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto("/livros");
  await page
    .getByRole("button", { name: "Adicionar livro", exact: true })
    .click();
  await page.getByRole("menuitem", { name: "Buscar livro" }).click();
  const dialog = page.getByRole("dialog");
  await dialog
    .getByRole("textbox", { name: "Buscar em APIs" })
    .fill("busca textual");
  await dialog
    .getByRole("button", { name: "Buscar dados", exact: true })
    .click();
  await dialog.locator(".panel .loan-row").click();

  const title = dialog.getByLabel("Título *", { exact: true });
  await title.fill("Título temporário");
  await title.fill("");
  releaseEnrichment();
  await expect(
    dialog.getByRole("button", { name: "Salvar", exact: true }),
  ).toBeEnabled();
  await expect(title).toHaveValue("");
});
