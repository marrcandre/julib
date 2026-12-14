import { test, expect, type Page, type Route } from "@playwright/test";

async function mockSearchFlow(
  page: Page,
  onSearch: (route: Route, query: string) => Promise<void>,
) {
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
          csrf: "test",
          avatar_url: "",
        },
      });
    if (url.pathname.endsWith("/books"))
      return route.fulfill({ json: { items: [], total: 0 } });
    if (url.pathname.endsWith("/search/enrich"))
      return route.fulfill({
        json: { title: "Enriquecido", authors: ["Autor"] },
      });
    if (url.pathname.endsWith("/search"))
      return onSearch(route, url.searchParams.get("q") || "");
    return route.fulfill({ json: [] });
  });
}

async function openSearchDialog(page: Page) {
  await page.goto("/livros");
  await page
    .getByRole("button", { name: "Adicionar livro", exact: true })
    .click();
  await page.getByRole("menuitem", { name: "Buscar livro" }).click();
  return page.getByRole("dialog");
}

async function trackSearchAborts(page: Page) {
  await page.addInitScript(() => {
    const state = window as typeof window & { __searchAbortCount?: number };
    state.__searchAbortCount = 0;
    const original = AbortController.prototype.abort;
    AbortController.prototype.abort = function (reason?: unknown) {
      state.__searchAbortCount = (state.__searchAbortCount || 0) + 1;
      return original.call(this, reason);
    };
  });
}

async function searchAbortCount(page: Page) {
  return page.evaluate(
    () =>
      (window as typeof window & { __searchAbortCount?: number })
        .__searchAbortCount || 0,
  );
}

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

test("starting a new search cancels stale candidate enrichment", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const state = window as typeof window & { __searchAbortCount?: number };
    state.__searchAbortCount = 0;
    const NativeAbortController = window.AbortController;
    window.AbortController = class extends NativeAbortController {
      abort() {
        state.__searchAbortCount = (state.__searchAbortCount || 0) + 1;
      }
    };
  });
  const isbn = "9780261102217";
  let searchCalls = 0;
  let enrichCalls = 0;
  let enrichmentDelivered = false;
  let releaseEnrichment = () => {};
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
          csrf: "test",
          avatar_url: "",
        },
      });
    if (url.pathname.endsWith("/books"))
      return route.fulfill({ json: { items: [], total: 0 } });
    if (url.pathname.endsWith("/search/enrich")) {
      enrichCalls += 1;
      await enrichmentGate;
      await route.fulfill({
        json: {
          title: "Resposta de enriquecimento obsoleta",
          authors: ["Autor enriquecido"],
          isbn,
          source: "openlibrary",
          source_id: "OL1M",
        },
      });
      enrichmentDelivered = true;
      return;
    }
    if (url.pathname.endsWith("/search")) {
      searchCalls += 1;
      return route.fulfill({
        json:
          url.searchParams.get("q") === "Busca textual"
            ? [
                {
                  title: "Candidato original",
                  authors: ["Autor original"],
                  isbn,
                  source: "openlibrary",
                  source_id: "OL1M",
                },
              ]
            : [],
      });
    }
    return route.fulfill({ json: [] });
  });
  const dialog = await openSearchDialog(page);
  try {
    const search = dialog.getByRole("textbox", { name: "Buscar em APIs" });
    await search.fill("Busca textual");
    await dialog
      .getByRole("button", { name: "Buscar dados", exact: true })
      .click();
    await dialog.getByRole("button", { name: /Candidato original/ }).click();
    await expect.poll(() => enrichCalls).toBe(1);

    await search.fill("9788570550156");
    await dialog
      .getByRole("button", { name: "Buscar dados", exact: true })
      .click();
    await expect.poll(() => searchCalls).toBe(2);
    await expect.poll(() => searchAbortCount(page)).toBeGreaterThan(0);
    await expect(
      dialog.getByText("Complementando dados e procurando capa…"),
    ).toHaveCount(0);
    releaseEnrichment();
    await expect.poll(() => enrichmentDelivered).toBe(true);
    await expect(dialog.getByLabel("Título *", { exact: true })).toHaveValue(
      "Candidato original",
    );
  } finally {
    releaseEnrichment();
  }
});

test("ISBN changes away and back still invalidate pending enrichment", async ({
  page,
}) => {
  const originalIsbn = "9780261102217";
  let releaseEnrichment = () => {};
  const enrichmentGate = new Promise<void>((resolve) => {
    releaseEnrichment = resolve;
  });
  let enrichCalls = 0;
  let enrichmentDelivered = false;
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
          csrf: "test",
          avatar_url: "",
        },
      });
    if (url.pathname.endsWith("/books"))
      return route.fulfill({ json: { items: [], total: 0 } });
    if (url.pathname.endsWith("/search"))
      return route.fulfill({
        json: [
          {
            title: "Candidato original",
            authors: ["Autor original"],
            isbn: originalIsbn,
            source: "openlibrary",
            source_id: "OL1M",
          },
        ],
      });
    if (url.pathname.endsWith("/search/enrich")) {
      enrichCalls += 1;
      await enrichmentGate;
      await route.fulfill({
        json: {
          title: "Resposta de enriquecimento obsoleta",
          authors: ["Autor enriquecido"],
          isbn: originalIsbn,
          source: "openlibrary",
          source_id: "OL1M",
        },
      });
      enrichmentDelivered = true;
      return;
    }
    return route.fulfill({ json: [] });
  });
  const dialog = await openSearchDialog(page);
  try {
    await dialog
      .getByRole("textbox", { name: "Buscar em APIs" })
      .fill("Busca textual");
    await dialog
      .getByRole("button", { name: "Buscar dados", exact: true })
      .click();
    await dialog.getByRole("button", { name: /Candidato original/ }).click();
    await expect.poll(() => enrichCalls).toBe(1);

    const isbn = dialog.getByLabel("ISBN", { exact: true });
    await isbn.fill("9788570550156");
    await isbn.fill(originalIsbn);
    releaseEnrichment();
    await expect.poll(() => enrichmentDelivered).toBe(true);
    await expect(dialog.getByLabel("Título *", { exact: true })).toHaveValue(
      "Candidato original",
    );
  } finally {
    releaseEnrichment();
  }
});

test("editing the form ISBN invalidates an in-flight ISBN search", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const state = window as typeof window & { __searchAbortCount?: number };
    state.__searchAbortCount = 0;
    const NativeAbortController = window.AbortController;
    window.AbortController = class extends NativeAbortController {
      abort() {
        state.__searchAbortCount = (state.__searchAbortCount || 0) + 1;
      }
    };
  });
  const oldIsbn = "9780261102217";
  let searchCalls = 0;
  let responseDelivered = false;
  let releaseSearch = () => {};
  const searchGate = new Promise<void>((resolve) => {
    releaseSearch = resolve;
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
          csrf: "test",
          avatar_url: "",
        },
      });
    if (url.pathname.endsWith("/books"))
      return route.fulfill({ json: { items: [], total: 0 } });
    if (url.pathname.endsWith("/search")) {
      searchCalls += 1;
      await searchGate;
      const result = route.fulfill({
        json: [
          {
            title: "Resultado do ISBN anterior",
            authors: ["Autor"],
            isbn: oldIsbn,
            source: "openlibrary",
            source_id: "OL1M",
          },
        ],
      });
      responseDelivered = true;
      return result;
    }
    return route.fulfill({ json: [] });
  });
  const dialog = await openSearchDialog(page);
  try {
    await dialog
      .getByRole("textbox", { name: "Buscar em APIs" })
      .fill(oldIsbn);
    await dialog
      .getByRole("button", { name: "Buscar dados", exact: true })
      .click();
    await expect.poll(() => searchCalls).toBe(1);
    await dialog.getByLabel("ISBN", { exact: true }).fill("9788570550156");
    expect(await searchAbortCount(page)).toBeGreaterThan(0);
    releaseSearch();
    await expect.poll(() => responseDelivered).toBe(true);
    await expect(
      dialog.getByRole("button", { name: /Resultado do ISBN anterior/ }),
    ).toHaveCount(0);
  } finally {
    releaseSearch();
  }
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

test("identical in-flight searches are submitted only once", async ({
  page,
}) => {
  let searchCalls = 0;
  let releaseSearch = () => {};
  const gate = new Promise<void>((resolve) => {
    releaseSearch = resolve;
  });
  await mockSearchFlow(page, async (route) => {
    searchCalls += 1;
    await gate;
    await route.fulfill({
      json: [
        {
          title: "Resultado único",
          authors: ["Autor"],
          isbn: "",
          source: "openlibrary",
          source_id: "OL1M",
        },
      ],
    });
  });
  const dialog = await openSearchDialog(page);
  await dialog
    .getByRole("textbox", { name: "Buscar em APIs" })
    .fill("mesma busca");
  const form = dialog.locator("form.toolbar");
  try {
    await dialog
      .getByRole("button", { name: "Buscar dados", exact: true })
      .click();
    await expect.poll(() => searchCalls).toBe(1);
    await form.evaluate((element) =>
      element.dispatchEvent(
        new Event("submit", { bubbles: true, cancelable: true }),
      ),
    );
    await page.waitForTimeout(100);
    expect(searchCalls).toBe(1);
  } finally {
    releaseSearch();
  }
  await expect(
    dialog.getByRole("button", { name: /Resultado único/ }),
  ).toBeVisible();
});

test("equivalent ISBN-10 and ISBN-13 searches share one pending request", async ({
  page,
}) => {
  let searchCalls = 0;
  let releaseSearch = () => {};
  const gate = new Promise<void>((resolve) => {
    releaseSearch = resolve;
  });
  await mockSearchFlow(page, async (route) => {
    searchCalls += 1;
    await gate;
    await route.fulfill({
      json: [
        {
          title: "O Hobbit",
          authors: ["Tolkien"],
          isbn: "9780261102217",
          source: "openlibrary",
          source_id: "OL1M",
        },
      ],
    });
  });
  const dialog = await openSearchDialog(page);
  const search = dialog.getByRole("textbox", { name: "Buscar em APIs" });
  await search.fill("0-261-10221-4");
  try {
    await dialog
      .getByRole("button", { name: "Buscar dados", exact: true })
      .click();
    await expect.poll(() => searchCalls).toBe(1);
    await search.fill("978 0 261 10221 7");
    await dialog
      .locator("form.toolbar")
      .evaluate((element) =>
        element.dispatchEvent(
          new Event("submit", { bubbles: true, cancelable: true }),
        ),
      );
    await page.waitForTimeout(100);
    expect(searchCalls).toBe(1);
  } finally {
    releaseSearch();
  }
  await expect(dialog.getByRole("button", { name: /O Hobbit/ })).toBeVisible();
});

test("a changed query aborts and discards the older response", async ({
  page,
}) => {
  const oldIsbn = "9780261102217";
  const newIsbn = "9788570550156";
  let oldCalls = 0;
  let releaseOld = () => {};
  const oldGate = new Promise<void>((resolve) => {
    releaseOld = resolve;
  });
  await mockSearchFlow(page, async (route, query) => {
    if (query === oldIsbn) {
      oldCalls += 1;
      await oldGate;
      try {
        await route.fulfill({
          json: [
            {
              title: "Resposta antiga",
              authors: ["Autor"],
              source: "openlibrary",
            },
          ],
        });
      } catch {
        // The browser may already have canceled the route after AbortController.abort().
      }
      return;
    }
    await route.fulfill({
      json: [
        { title: "Resposta atual", authors: ["Autor"], source: "openlibrary" },
      ],
    });
  });
  const dialog = await openSearchDialog(page);
  const search = dialog.getByRole("textbox", { name: "Buscar em APIs" });
  try {
    await search.fill(oldIsbn);
    await dialog
      .getByRole("button", { name: "Buscar dados", exact: true })
      .click();
    await expect.poll(() => oldCalls).toBe(1);
    await search.fill(newIsbn);
    await dialog
      .locator("form.toolbar")
      .evaluate((element) =>
        element.dispatchEvent(
          new Event("submit", { bubbles: true, cancelable: true }),
        ),
      );
    await expect(
      dialog.getByRole("button", { name: /Resposta atual/ }),
    ).toBeVisible();
  } finally {
    releaseOld();
  }
  await page.waitForTimeout(100);
  await expect(
    dialog.getByRole("button", { name: /Resposta atual/ }),
  ).toBeVisible();
  await expect(
    dialog.getByRole("button", { name: /Resposta antiga/ }),
  ).toHaveCount(0);
});

test("late responses stay stale when the transport ignores abort", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const NativeAbortController = window.AbortController;
    window.AbortController = class extends NativeAbortController {
      abort() {}
    };
  });
  const oldIsbn = "9780261102217";
  const newIsbn = "9788570550156";
  let releaseOld = () => {};
  let oldResponseDelivered = false;
  const oldGate = new Promise<void>((resolve) => {
    releaseOld = resolve;
  });
  await mockSearchFlow(page, async (route, query) => {
    if (query === oldIsbn) {
      await oldGate;
      await route.fulfill({
        json: [
          {
            title: "Resposta antiga",
            authors: ["Autor"],
            source: "openlibrary",
          },
        ],
      });
      oldResponseDelivered = true;
      return;
    }
    await route.fulfill({
      json: [
        { title: "Resposta atual", authors: ["Autor"], source: "openlibrary" },
      ],
    });
  });
  const dialog = await openSearchDialog(page);
  const search = dialog.getByRole("textbox", { name: "Buscar em APIs" });
  await search.fill(oldIsbn);
  await dialog
    .getByRole("button", { name: "Buscar dados", exact: true })
    .click();
  await search.fill(newIsbn);
  await dialog
    .locator("form.toolbar")
    .evaluate((element) =>
      element.dispatchEvent(
        new Event("submit", { bubbles: true, cancelable: true }),
      ),
    );
  await expect(
    dialog.getByRole("button", { name: /Resposta atual/ }),
  ).toBeVisible();
  releaseOld();
  await expect.poll(() => oldResponseDelivered).toBe(true);
  await expect(
    dialog.getByRole("button", { name: /Resposta atual/ }),
  ).toBeVisible();
  await expect(
    dialog.getByRole("button", { name: /Resposta antiga/ }),
  ).toHaveCount(0);
});

test("closing and reopening the dialog cancels its pending search", async ({
  page,
}) => {
  await trackSearchAborts(page);
  let searchCalls = 0;
  let releaseSearch = () => {};
  const gate = new Promise<void>((resolve) => {
    releaseSearch = resolve;
  });
  await mockSearchFlow(page, async (route) => {
    searchCalls += 1;
    await gate;
    try {
      await route.fulfill({
        json: [
          {
            title: "Resposta antiga",
            authors: ["Autor"],
            source: "openlibrary",
          },
        ],
      });
    } catch {
      // Closing the dialog aborts the browser request.
    }
  });
  const dialog = await openSearchDialog(page);
  await dialog
    .getByRole("textbox", { name: "Buscar em APIs" })
    .fill("Busca pendente");
  await dialog
    .getByRole("button", { name: "Buscar dados", exact: true })
    .click();
  await expect.poll(() => searchCalls).toBe(1);
  await dialog.getByRole("button", { name: "Close", exact: true }).click();
  expect(await searchAbortCount(page)).toBeGreaterThan(0);
  await page
    .getByRole("button", { name: "Adicionar livro", exact: true })
    .click();
  await page.getByRole("menuitem", { name: "Buscar livro" }).click();
  const reopened = page.getByRole("dialog");
  releaseSearch();
  await expect.poll(() => searchCalls).toBe(1);
  await expect(
    reopened.getByRole("button", { name: /Resposta antiga/ }),
  ).toHaveCount(0);
});

test("leaving the page aborts an active bibliographic search", async ({
  page,
}) => {
  await trackSearchAborts(page);
  let searchCalls = 0;
  let releaseSearch = () => {};
  const gate = new Promise<void>((resolve) => {
    releaseSearch = resolve;
  });
  await mockSearchFlow(page, async (route) => {
    searchCalls += 1;
    await gate;
    try {
      await route.fulfill({ json: [] });
    } catch {
      // Navigation aborts the browser request.
    }
  });
  const dialog = await openSearchDialog(page);
  await dialog
    .getByRole("textbox", { name: "Buscar em APIs" })
    .fill("Busca pendente");
  await dialog
    .getByRole("button", { name: "Buscar dados", exact: true })
    .click();
  await expect.poll(() => searchCalls).toBe(1);
  await page
    .getByRole("link", { name: "Empréstimos" })
    .evaluate((element) => (element as HTMLAnchorElement).click());
  await expect(page).toHaveURL(/\/emprestimos/);
  expect(await searchAbortCount(page)).toBeGreaterThan(0);
  releaseSearch();
});

test("selecting a visible candidate cancels the newer pending query", async ({
  page,
}) => {
  const priorIsbn = "9780261102217";
  const newerIsbn = "9788570550156";
  let searchCalls = 0;
  let releaseNewer = () => {};
  const newerGate = new Promise<void>((resolve) => {
    releaseNewer = resolve;
  });
  await mockSearchFlow(page, async (route, query) => {
    searchCalls += 1;
    if (query === newerIsbn) {
      await newerGate;
      try {
        await route.fulfill({
          json: [
            {
              title: "Resultado obsoleto",
              authors: ["Autor"],
              source: "openlibrary",
            },
          ],
        });
      } catch {
        // Selecting a prior candidate aborts this newer query.
      }
      return;
    }
    await route.fulfill({
      json: [
        {
          title: "Candidato anterior",
          authors: ["Autor"],
          source: "openlibrary",
        },
      ],
    });
  });
  const dialog = await openSearchDialog(page);
  const search = dialog.getByRole("textbox", { name: "Buscar em APIs" });
  await search.fill(priorIsbn);
  await dialog
    .getByRole("button", { name: "Buscar dados", exact: true })
    .click();
  const priorCandidate = dialog.getByRole("button", {
    name: /Candidato anterior/,
  });
  await expect(priorCandidate).toBeVisible();
  await search.fill(newerIsbn);
  await dialog
    .locator("form.toolbar")
    .evaluate((element) =>
      element.dispatchEvent(
        new Event("submit", { bubbles: true, cancelable: true }),
      ),
    );
  await expect.poll(() => searchCalls).toBe(2);
  await priorCandidate.click();
  await expect(dialog.getByLabel("Título *", { exact: true })).toHaveValue(
    "Candidato anterior",
  );
  releaseNewer();
  await expect(
    dialog.getByRole("button", { name: /Resultado obsoleto/ }),
  ).toHaveCount(0);
  await expect(dialog.getByLabel("Título *", { exact: true })).toHaveValue(
    "Candidato anterior",
  );
});
