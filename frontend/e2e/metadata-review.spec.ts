import { expect, test } from "@playwright/test";
import type { Route } from "@playwright/test";

const isbn = "9780261102217";
const coverUrl = "https://covers.example.test/book.jpg";
const candidate = {
  title: "Título do catálogo",
  subtitle: "Subtítulo do catálogo",
  description: "Sinopse do catálogo",
  subjects: ["Fantasia", "Aventura"],
  authors: ["J. R. R. Tolkien"],
  isbn,
  publisher: "Editora do catálogo",
  edition: "2ª edição",
  year: "2020",
  language: "pt-BR",
  page_count: 320,
  cover_url: coverUrl,
  source: "google",
  source_id: "volume-1",
  provenance: Object.fromEntries(
    [
      "title",
      "subtitle",
      "description",
      "subjects",
      "authors",
      "publisher",
      "edition",
      "year",
      "language",
      "page_count",
      "cover_url",
    ].map((field) => [
      field,
      {
        source: "google",
        source_id: "volume-1",
        url: field === "cover_url" ? coverUrl : "",
        alternatives: [],
      },
    ]),
  ),
};

type SearchResponse = {
  status?: number;
  body?: unknown;
};

async function mockRegistrationApi(page, searchResponse: SearchResponse) {
  const calls = {
    searches: [] as string[],
    registrations: 0,
    registrationPayload: undefined as Record<string, unknown> | undefined,
    uploads: 0,
  };
  await page.route("**/api/v1/**", async (route: Route) => {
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
    if (url.pathname.endsWith("/search/enrich"))
      return route.fulfill({ json: candidate });
    if (url.pathname.endsWith("/search")) {
      calls.searches.push(url.searchParams.get("q") || "");
      return route.fulfill({
        status: searchResponse.status || 200,
        json: searchResponse.body ?? [candidate],
      });
    }
    if (url.pathname.endsWith("/registrations")) {
      calls.registrations += 1;
      calls.registrationPayload = route.request().postDataJSON();
      return route.fulfill({
        json: { book_id: 1, copy_id: 1, number: 1 },
      });
    }
    if (/cover|upload/i.test(url.pathname)) calls.uploads += 1;
    return route.fulfill({ json: [] });
  });
  return calls;
}

async function openRegistration(page, method = "Buscar livro") {
  await page.goto("/livros");
  await page
    .getByRole("button", { name: "Adicionar livro", exact: true })
    .click();
  await page.getByRole("menuitem", { name: method }).click();
  return page.getByRole("dialog", { name: "Cadastrar livro" });
}

test("explicit ISBN search fills blanks, reviews conflicts, and saves only on confirmation", async ({
  page,
}) => {
  const calls = await mockRegistrationApi(page, {});
  const dialog = await openRegistration(page, "Cadastro manual");
  const lookup = dialog.getByRole("button", {
    name: "Buscar metadados",
    exact: true,
  });
  const isbnInput = dialog.getByLabel("ISBN", { exact: true });
  const title = dialog.getByLabel("Título *", { exact: true });
  const description = dialog.getByLabel("Sinopse", { exact: true });

  await expect(lookup).toBeDisabled();
  await title.fill("Meu título");
  await description.fill("Minha sinopse");
  await isbnInput.fill("0-261-10221-4");
  await expect(lookup).toBeEnabled();
  await isbnInput.blur();
  await expect.poll(() => calls.searches).toEqual([]);

  await lookup.click();
  await expect.poll(() => calls.searches.length).toBe(1);
  expect(calls.searches).toEqual([`isbn:${isbn}`]);
  await dialog.getByRole("button", { name: /Título do catálogo/ }).click();
  await expect(
    dialog.getByText(
      "Campos vazios preenchidos. Revise as sugestões antes de salvar.",
    ),
  ).toBeFocused();

  await expect(title).toHaveValue("Meu título");
  await expect(description).toHaveValue("Minha sinopse");
  await expect(
    dialog.getByLabel("Autores * (separe por ponto e vírgula)"),
  ).toHaveValue("J. R. R. Tolkien");
  await expect(dialog.getByLabel("Editora", { exact: true })).toHaveValue(
    "Editora do catálogo",
  );
  await expect(
    dialog.getByRole("group", { name: "Valor sugerido aplicado em Editora" }),
  ).toContainText("Google Books");
  await expect(
    dialog.getByRole("img", { name: "Prévia da capa sugerida" }),
  ).toHaveAttribute("src", coverUrl);

  const titleSuggestion = dialog.getByRole("group", {
    name: "Sugestão para Título",
  });
  await expect(titleSuggestion).toContainText("Google Books");
  await titleSuggestion.getByRole("button", { name: "Usar sugestão" }).click();
  await expect(title).toHaveValue("Título do catálogo");
  await expect(
    dialog.getByText("Sugestão para Título aplicada."),
  ).toBeFocused();
  await dialog
    .getByRole("group", { name: "Valor sugerido aplicado em Título" })
    .getByRole("button", { name: "Desfazer" })
    .click();
  await expect(title).toHaveValue("Meu título");
  await expect(
    dialog.getByText("Sugestão para Título desfeita."),
  ).toBeFocused();
  await dialog
    .getByRole("group", { name: "Sugestão para Sinopse" })
    .getByRole("button", { name: "Manter atual" })
    .click();
  await expect(description).toHaveValue("Minha sinopse");
  await expect(
    dialog.getByText("Sugestão para Sinopse mantida."),
  ).toBeFocused();

  expect(calls.registrations).toBe(0);
  expect(calls.uploads).toBe(0);
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect.poll(() => calls.registrations).toBe(1);
  const savedBook = calls.registrationPayload?.book as Record<string, unknown>;
  expect(savedBook.title).toBe("Meu título");
  expect(savedBook.description).toBe("Minha sinopse");
  expect(savedBook.publisher).toBe("Editora do catálogo");
  expect(savedBook.authors).toEqual(["J. R. R. Tolkien"]);
  expect(savedBook.provenance).toMatchObject({
    authors: candidate.provenance.authors,
    publisher: candidate.provenance.publisher,
  });
  expect(savedBook.provenance).not.toHaveProperty("title");
  expect(savedBook.provenance).not.toHaveProperty("description");
});

test("accepts all pending suggestions from the discreet review summary", async ({
  page,
}) => {
  const calls = await mockRegistrationApi(page, {});
  const dialog = await openRegistration(page, "Cadastro manual");
  const title = dialog.getByLabel("Título *", { exact: true });
  const description = dialog.getByLabel("Sinopse", { exact: true });
  await title.fill("Título manual");
  await description.fill("Sinopse manual");
  await dialog.getByLabel("ISBN", { exact: true }).fill(isbn);
  await dialog.getByRole("button", { name: "Buscar metadados" }).click();
  await expect.poll(() => calls.searches.length).toBe(1);
  await dialog.getByRole("button", { name: /Título do catálogo/ }).click();

  await expect(dialog.getByText("2 sugestões pendentes.")).toBeVisible();
  await dialog
    .getByRole("button", { name: "Aceitar todas as sugestões" })
    .click();

  await expect(title).toHaveValue("Título do catálogo");
  await expect(description).toHaveValue("Sinopse do catálogo");
  await expect(dialog.getByText("2 sugestões pendentes.")).toHaveCount(0);
  await expect(dialog.getByText("2 sugestões aplicadas.")).toBeFocused();
});

test("invalid ISBN does not search and an empty result preserves the manual form", async ({
  page,
}) => {
  const calls = await mockRegistrationApi(page, { body: [] });
  const dialog = await openRegistration(page);
  const lookup = dialog.getByRole("button", {
    name: "Buscar metadados",
    exact: true,
  });
  const isbnInput = dialog.getByLabel("ISBN", { exact: true });
  const title = dialog.getByLabel("Título *", { exact: true });

  await title.fill("Cadastro manual preservado");
  await isbnInput.fill("9780261102218");
  await expect(lookup).toBeDisabled();
  await isbnInput.fill(isbn);
  await expect(lookup).toBeEnabled();
  await isbnInput.blur();
  await expect.poll(() => calls.searches).toEqual([]);
  await lookup.click();

  await expect.poll(() => calls.searches.length).toBe(1);
  await expect(dialog.getByRole("status")).toContainText("Nenhum resultado");
  await expect(title).toHaveValue("Cadastro manual preservado");
  expect(calls.registrations).toBe(0);
  expect(calls.uploads).toBe(0);
});

test("equivalent ISBN formatting keeps accepted metadata and a new ISBN restores manual baselines", async ({
  page,
}) => {
  const calls = await mockRegistrationApi(page, {});
  const dialog = await openRegistration(page, "Cadastro manual");
  const isbnInput = dialog.getByLabel("ISBN", { exact: true });
  const title = dialog.getByLabel("Título *", { exact: true });
  const cover = dialog.getByLabel("URL da capa (HTTPS)", { exact: true });
  await title.fill("Meu título manual");
  await cover.fill("https://covers.example.test/manual.jpg");
  await isbnInput.fill(isbn);
  await dialog.getByRole("button", { name: "Buscar metadados" }).click();
  await expect.poll(() => calls.searches.length).toBe(1);
  await dialog.getByRole("button", { name: /Título do catálogo/ }).click();
  await dialog
    .getByRole("button", { name: "Aceitar todas as sugestões" })
    .click();
  await expect(title).toHaveValue("Título do catálogo");
  await expect(cover).toHaveValue(coverUrl);

  await isbnInput.fill("978-0-261-10221-7");
  await isbnInput.blur();
  await expect(title).toHaveValue("Título do catálogo");
  await expect(cover).toHaveValue(coverUrl);

  await isbnInput.fill("9780306406157");
  await expect(title).toHaveValue("Título do catálogo");
  await isbnInput.blur();
  await expect(title).toHaveValue("Meu título manual");
  await expect(cover).toHaveValue("https://covers.example.test/manual.jpg");
  await expect.poll(() => calls.searches.length).toBe(1);

  await isbnInput.fill(isbn);
  await isbnInput.blur();
  await expect(title).toHaveValue("Meu título manual");
  await expect(cover).toHaveValue("https://covers.example.test/manual.jpg");
});

test("ISBN returned by text enrichment becomes the metadata identity", async ({
  page,
}) => {
  const textCandidate = { ...candidate, isbn: "" };
  const calls = await mockRegistrationApi(page, { body: [textCandidate] });
  const dialog = await openRegistration(page);
  const search = dialog.getByLabel("Buscar em APIs", { exact: true });
  const isbnInput = dialog.getByLabel("ISBN", { exact: true });
  const title = dialog.getByLabel("Título *", { exact: true });
  const publisher = dialog.getByLabel("Editora", { exact: true });

  await search.fill("Tolkien fantasia");
  await dialog.getByRole("button", { name: "Buscar dados" }).click();
  await expect.poll(() => calls.searches.length).toBe(1);
  await dialog.getByRole("button", { name: /Título do catálogo/ }).click();
  await expect(isbnInput).toHaveValue(isbn);
  await expect(publisher).toHaveValue("Editora do catálogo");

  await isbnInput.fill("9780306406157");
  await isbnInput.blur();

  await expect(title).toHaveValue("");
  await expect(publisher).toHaveValue("");
  await expect(
    dialog.getByLabel("Autores * (separe por ponto e vírgula)"),
  ).toHaveValue("");
});

test("changing ISBN suspends pending suggestions even if the original identity returns before blur", async ({
  page,
}) => {
  const calls = await mockRegistrationApi(page, {});
  const dialog = await openRegistration(page, "Cadastro manual");
  const title = dialog.getByLabel("Título *", { exact: true });
  const isbnInput = dialog.getByLabel("ISBN", { exact: true });
  await title.fill("Meu título manual");
  await isbnInput.fill(isbn);
  await dialog.getByRole("button", { name: "Buscar metadados" }).click();
  await expect.poll(() => calls.searches.length).toBe(1);
  await dialog.getByRole("button", { name: /Título do catálogo/ }).click();
  await expect(dialog.getByText(/sugestão pendente/)).toBeVisible();

  await isbnInput.fill("9780306406157");
  await expect(dialog.getByText(/sugestão pendente/)).toHaveCount(0);
  await expect(title).toHaveValue("Meu título manual");
  await isbnInput.fill(isbn);
  await isbnInput.blur();
  await expect(dialog.getByText(/sugestão pendente/)).toHaveCount(0);
  await expect(title).toHaveValue("Meu título manual");
  await expect.poll(() => calls.searches.length).toBe(1);
});

test("equivalent ISBN formatting keeps pending metadata suggestions on blur", async ({
  page,
}) => {
  const calls = await mockRegistrationApi(page, {});
  const dialog = await openRegistration(page, "Cadastro manual");
  const title = dialog.getByLabel("Título *", { exact: true });
  const isbnInput = dialog.getByLabel("ISBN", { exact: true });
  await title.fill("Meu título manual");
  await isbnInput.fill(isbn);
  await dialog.getByRole("button", { name: "Buscar metadados" }).click();
  await expect.poll(() => calls.searches.length).toBe(1);
  await dialog.getByRole("button", { name: /Título do catálogo/ }).click();

  const titleSuggestion = dialog.getByRole("group", {
    name: "Sugestão para Título",
  });
  await expect(titleSuggestion).toBeVisible();
  await isbnInput.fill("978-0-261-10221-7");
  await isbnInput.blur();

  await expect(titleSuggestion).toBeVisible();
  await expect(
    titleSuggestion.getByRole("button", { name: "Usar sugestão" }),
  ).toBeVisible();
  await expect(title).toHaveValue("Meu título manual");
});

test("search errors leave manual metadata intact and report a status", async ({
  page,
}) => {
  const calls = await mockRegistrationApi(page, {
    status: 429,
    body: { detail: "Limite do provedor. Tente novamente." },
  });
  const dialog = await openRegistration(page);
  const title = dialog.getByLabel("Título *", { exact: true });
  await title.fill("Título manual");
  await dialog.getByLabel("ISBN", { exact: true }).fill(isbn);
  await dialog.getByRole("button", { name: "Buscar metadados" }).click();

  await expect.poll(() => calls.searches.length).toBe(1);
  await expect(dialog.getByRole("alert")).toContainText("Limite do provedor");
  await expect(title).toHaveValue("Título manual");
  expect(calls.registrations).toBe(0);
  expect(calls.uploads).toBe(0);
});

test("a canceled metadata search does not announce an empty result", async ({
  page,
}) => {
  let releaseSearch = () => {};
  const gate = new Promise<void>((resolve) => {
    releaseSearch = resolve;
  });
  let searchCalls = 0;
  await page.route("**/api/v1/**", async (route: Route) => {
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
    if (url.pathname.endsWith("/search")) {
      searchCalls += 1;
      await gate;
      try {
        return await route.fulfill({ json: [] });
      } catch {
        return;
      }
    }
    return route.fulfill({ json: [] });
  });

  const dialog = await openRegistration(page);
  try {
    await dialog.getByLabel("ISBN", { exact: true }).fill(isbn);
    await dialog.getByRole("button", { name: "Buscar metadados" }).click();
    await expect.poll(() => searchCalls).toBe(1);
    await expect(dialog.getByRole("status")).toContainText(
      "Buscando metadados",
    );

    await dialog
      .getByLabel("Buscar em APIs", { exact: true })
      .fill("outra busca");

    await expect(dialog.getByRole("status")).toContainText("Busca cancelada");
    await expect(dialog.getByRole("status")).not.toContainText(
      "Nenhum resultado",
    );
    expect(searchCalls).toBe(1);
  } finally {
    releaseSearch();
  }
});

test("timeout errors preserve the manual form and do not create a pending registration", async ({
  page,
}) => {
  const calls = await mockRegistrationApi(page, {
    status: 504,
    body: { detail: "A consulta ao provedor excedeu o tempo limite." },
  });
  const dialog = await openRegistration(page);
  const title = dialog.getByLabel("Título *", { exact: true });
  await title.fill("Título manual");
  await dialog.getByLabel("ISBN", { exact: true }).fill(isbn);
  await dialog.getByRole("button", { name: "Buscar metadados" }).click();

  await expect.poll(() => calls.searches.length).toBe(1);
  await expect(dialog.getByRole("alert")).toContainText("tempo limite");
  await expect(title).toHaveValue("Título manual");
  expect(calls.registrations).toBe(0);
  expect(calls.uploads).toBe(0);
});

test("the ISBN lookup is keyboard accessible and fits a narrow screen", async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 812 });
  const calls = await mockRegistrationApi(page, {});
  const dialog = await openRegistration(page);
  const isbnInput = dialog.getByLabel("ISBN", { exact: true });
  const lookup = dialog.getByRole("button", {
    name: "Buscar metadados",
    exact: true,
  });

  await isbnInput.fill(isbn);
  await isbnInput.focus();
  await page.keyboard.press("Tab");
  await expect(lookup).toBeFocused();
  await page.keyboard.press("Enter");
  await expect.poll(() => calls.searches.length).toBe(1);
  await expect(dialog.getByRole("status")).toContainText("resultado(s)");
  await expect
    .poll(() =>
      page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    )
    .toBe(true);
  expect(calls.registrations).toBe(0);
  expect(calls.uploads).toBe(0);
});
