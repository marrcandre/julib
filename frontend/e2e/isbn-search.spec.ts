import { test, expect, type Page } from "@playwright/test";

test("Brazilian ISBN results omit optional branding and preserve edition data", async ({
  page,
}) => {
  let query = "";
  let enrichCalls = 0;
  await page.route("**/api/v1/**", (route) => {
    const url = new URL(route.request().url());
    let json: unknown = [];
    if (url.pathname.endsWith("/session"))
      json = {
        user_id: 1,
        name: "Teste",
        email: "test@example.com",
        technical: false,
        library: "Teste",
        csrf: "test",
        avatar_url: "",
      };
    else if (url.pathname.endsWith("/books")) json = { items: [], total: 0 };
    else if (url.pathname.endsWith("/search/enrich")) {
      enrichCalls += 1;
      json = {
        title: "A MENSAGEM DE 2 TIMOTEO",
        authors: ["Autor"],
        isbn: query,
        source: "brasilapi",
        source_id: query,
      };
    } else if (url.pathname.endsWith("/search")) {
      query = url.searchParams.get("q") || "";
      json = [
        {
          title: query === "9788570550156" ? "A MENSAGEM DE 2 TIMOTEO" : "Solo",
          subtitle: "",
          description: "",
          subjects: [],
          authors: ["Autor"],
          isbn: query,
          source: "brasilapi",
          source_id: query,
          publisher: "Editora",
          page_count: query === "9786583581112" ? 656 : null,
          cover_url: "",
        },
      ];
    }
    return route.fulfill({ json });
  });
  await page.goto("/livros");
  for (const isbn of ["9788570550156", "9786583581112"]) {
    await page
      .getByRole("button", { name: "Adicionar livro", exact: true })
      .click();
    await page.getByRole("menuitem", { name: "Buscar livro" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("textbox", { name: "Buscar em APIs" }).fill(isbn);
    await dialog
      .getByRole("button", { name: "Buscar dados", exact: true })
      .click();
    await expect(
      dialog.getByRole("link", { name: "Fonte: BrasilAPI (CBL)" }),
    ).not.toBeVisible();
    await dialog.getByRole("button", { name: new RegExp(isbn) }).click();
    expect(enrichCalls).toBe(0);
    await expect(dialog.getByLabel("ISBN", { exact: true })).toHaveValue(isbn);
    await expect(
      dialog.getByRole("link", { name: "Fonte: BrasilAPI (CBL)" }),
    ).not.toBeVisible();
    if (isbn === "9786583581112")
      await expect(
        dialog.getByRole("spinbutton", { name: "Número de páginas" }),
      ).toHaveValue("656");
    await dialog.getByRole("button", { name: "Close", exact: true }).click();
  }
});

test("text candidates still use the shared enrichment endpoint when selected", async ({
  page,
}) => {
  let enrichCalls = 0;
  await page.route("**/api/v1/**", (route) => {
    const url = new URL(route.request().url());
    let json: unknown = [];
    if (url.pathname.endsWith("/session"))
      json = {
        user_id: 1,
        name: "Teste",
        email: "test@example.com",
        technical: false,
        library: "Teste",
        csrf: "test",
        avatar_url: "",
      };
    else if (url.pathname.endsWith("/books")) json = { items: [], total: 0 };
    else if (url.pathname.endsWith("/search/enrich")) {
      enrichCalls += 1;
      json = {
        title: "O Hobbit enriquecido",
        subtitle: "",
        description: "Descrição enriquecida",
        subjects: [],
        authors: ["Tolkien"],
        isbn: "9780261102217",
        source: "openlibrary",
        source_id: "OL1M",
      };
    } else if (url.pathname.endsWith("/search"))
      json = [
        {
          title: "O Hobbit",
          subtitle: "",
          description: "",
          subjects: [],
          authors: ["Tolkien"],
          isbn: "9780261102217",
          source: "openlibrary",
          source_id: "OL1M",
        },
      ];
    return route.fulfill({ json });
  });
  await page.goto("/livros");
  await page
    .getByRole("button", { name: "Adicionar livro", exact: true })
    .click();
  await page.getByRole("menuitem", { name: "Buscar livro" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("textbox", { name: "Buscar em APIs" }).fill("O Hobbit");
  await dialog.getByRole("button", { name: "Buscar dados", exact: true }).click();
  await dialog.getByRole("button", { name: /O Hobbit.*Tolkien/ }).click();
  await expect.poll(() => enrichCalls).toBe(1);
  await expect(page.getByLabel("Título *", { exact: true })).toHaveValue(
    "O Hobbit enriquecido",
  );
});

async function verifyFailedSearchRetainsIntent(
  page: Page,
  initialQuery: string,
  failingQuery: string,
  expectedEnrichCalls: number,
) {
  const isbn = "9780261102217";
  let searchCalls = 0;
  let enrichCalls = 0;
  await page.route("**/api/v1/**", (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/session"))
      return route.fulfill({
        json: {
          user_id: 1,
          name: "Teste",
          email: "test@example.com",
          technical: false,
          library: "Teste",
          csrf: "test",
          avatar_url: "",
        },
      });
    if (url.pathname.endsWith("/books"))
      return route.fulfill({ json: { items: [], total: 0 } });
    if (url.pathname.endsWith("/search/enrich")) {
      enrichCalls += 1;
      return route.fulfill({
        json: {
          title: "Resultado textual enriquecido",
          authors: ["Autor"],
          isbn,
          source: "openlibrary",
          source_id: "OL1M",
        },
      });
    }
    if (url.pathname.endsWith("/search")) {
      searchCalls += 1;
      if (searchCalls % 2 === 0)
        return route.fulfill({ status: 503, json: { detail: "Indisponível" } });
      const query = url.searchParams.get("q") || "";
      const fromIsbn = query === isbn;
      return route.fulfill({
        json: [
          {
            title: fromIsbn ? "Candidato ISBN" : "Candidato textual",
            authors: ["Autor"],
            isbn: fromIsbn ? isbn : "",
            source: "openlibrary",
            source_id: fromIsbn ? "ISBN1" : "TEXT1",
          },
        ],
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
  await expect(dialog).toBeVisible();
  const search = dialog.getByRole("textbox", { name: "Buscar em APIs" });
  await search.fill(initialQuery);
  await dialog.getByRole("button", { name: "Buscar dados", exact: true }).click();
  const candidate = initialQuery === isbn ? "Candidato ISBN" : "Candidato textual";
  const candidateButton = dialog.getByRole("button", { name: new RegExp(candidate) });
  await expect(candidateButton).toBeVisible();
  await search.fill(failingQuery);
  await dialog.getByRole("button", { name: "Buscar dados", exact: true }).click();
  await expect(dialog.getByRole("alert")).toBeVisible();
  await expect(candidateButton).toBeVisible();
  await candidateButton.click();
  await expect.poll(() => enrichCalls).toBe(expectedEnrichCalls);
}

test("a failed text search does not re-enrich prior ISBN candidates", async ({
  page,
}) => {
  await verifyFailedSearchRetainsIntent(page, "9780261102217", "O Hobbit", 0);
});

test("a failed ISBN search does not suppress enrichment of prior text candidates", async ({
  page,
}) => {
  await verifyFailedSearchRetainsIntent(page, "O Hobbit", "9780261102217", 1);
});

test("Unicode whitespace before the ISBN prefix keeps direct ISBN results", async ({
  page,
}) => {
  let enrichCalls = 0;
  await page.route("**/api/v1/**", (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/session"))
      return route.fulfill({
        json: {
          user_id: 1,
          name: "Teste",
          email: "test@example.com",
          technical: false,
          library: "Teste",
          csrf: "test",
          avatar_url: "",
        },
      });
    if (url.pathname.endsWith("/books"))
      return route.fulfill({ json: { items: [], total: 0 } });
    if (url.pathname.endsWith("/search/enrich")) {
      enrichCalls += 1;
      return route.fulfill({ json: { title: "Redundante" } });
    }
    if (url.pathname.endsWith("/search"))
      return route.fulfill({
        json: [
          {
            title: "Candidato ISBN",
            authors: ["Autor"],
            isbn: "9780261102217",
            source: "openlibrary",
            source_id: "OL1M",
          },
        ],
      });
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
    .fill("\u0085isbn:9780261102217");
  await dialog.getByRole("button", { name: "Buscar dados", exact: true }).click();
  await dialog.getByRole("button", { name: /Candidato ISBN/ }).click();
  await expect.poll(() => enrichCalls).toBe(0);
  await expect(dialog.getByLabel("ISBN", { exact: true })).toHaveValue(
    "9780261102217",
  );
});
