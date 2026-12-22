import { expect, test } from "@playwright/test";

test("reviews and applies one book through the isolated same-origin API fixture", async ({
  page,
}) => {
  await page.setViewportSize({ width: 393, height: 844 });
  const apiRequests: string[] = [];
  let appliedBody: Record<string, unknown> | undefined;
  const catalogItem = {
    id: 91,
    title: "Livro de teste do navegador",
    authors: ["Autoria desconhecida"],
    isbn: "9780306406157",
    missing_fields: ["publisher"],
    complete: false,
  };
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    apiRequests.push(url.href);
    if (url.pathname.endsWith("/session")) {
      await route.fulfill({
        json: {
          user_id: 21,
          name: "Conta de teste",
          email: "test@example.invalid",
          library: "Fixture local",
          libraries: [{ id: 44, name: "Fixture local", role: "admin" }],
          technical: false,
          can_create_libraries: false,
          csrf: "fixture-csrf",
          catalog_view: "covers",
          cover_columns: 7,
          avatar_url: "",
        },
      });
      return;
    }
    if (url.pathname.endsWith("/books/enrichment/catalog")) {
      await route.fulfill({
        json: {
          items: [catalogItem],
          total: 1,
          incomplete: 1,
          counts: { publisher: 1 },
          page: 1,
          page_size: 100,
        },
      });
      return;
    }
    if (url.pathname.endsWith("/books/91/enrichment/preview")) {
      await route.fulfill({
        json: {
          preview_token: "fixture-signed-token",
          expires_at: "2026-12-05T15:00:00Z",
          per_field: {
            publisher: {
              status: "candidate",
              current: "",
              candidate: "Editora da fixture",
              provenance: {
                source: "openlibrary",
                url: "https://openlibrary.org/books/OL91M",
              },
            },
          },
        },
      });
      return;
    }
    if (url.pathname.endsWith("/books/91/enrichment/apply")) {
      appliedBody = request.postDataJSON();
      await route.fulfill({
        json: {
          applied: ["publisher"],
          preserved: [],
          conflicts: [],
          cover_status: "not_selected",
          book: {
            id: 91,
            title: catalogItem.title,
            publisher: "Editora da fixture",
          },
        },
      });
      return;
    }
    await route.fulfill({
      status: 404,
      json: { detail: "Rota fixture inesperada" },
    });
  });

  await page.goto("/bibliotecas/44/enriquecer");
  await expect(
    page.getByRole("heading", { name: "Completar dados dos livros" }),
  ).toBeVisible();
  await page
    .getByRole("checkbox", { name: "Selecionar Livro de teste do navegador" })
    .check();
  await page
    .getByRole("button", { name: "Gerar prévias selecionadas" })
    .click();
  await expect(page.getByText("Editora da fixture")).toBeVisible();
  await page.getByRole("checkbox", { name: "Aplicar Editora 91" }).check();
  page.once("dialog", (dialog) => dialog.accept());
  await page
    .getByRole("button", { name: "Confirmar aplicação do lote" })
    .click();
  await expect(page.locator('li[data-state="applied"]')).toContainText(
    "Livro de teste do navegador",
  );

  expect(appliedBody).toEqual({
    preview_token: "fixture-signed-token",
    selected_fields: ["publisher"],
  });
  const appOrigin = new URL(page.url()).origin;
  expect(
    apiRequests.every((request) => {
      const url = new URL(request, appOrigin);
      return url.origin === appOrigin && url.pathname.startsWith("/api/v1/");
    }),
  ).toBe(true);
  expect(
    apiRequests.filter((request) =>
      request.endsWith("/books/91/enrichment/apply"),
    ),
  ).toHaveLength(1);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
});
