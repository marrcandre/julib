import { test, expect } from "@playwright/test";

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
