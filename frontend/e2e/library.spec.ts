import { test, expect } from "@playwright/test";
import { readFileSync } from "node:fs";
const e2eSessionPath =
  process.env.E2E_SESSION_PATH || "../.superpowers/e2e-session.json";
test("catalog, location and loan roundtrip on real API", async ({
  page,
  context,
}) => {
  await context.addCookies([JSON.parse(readFileSync(e2eSessionPath, "utf-8"))]);
  await page.goto("/");
  await expect(page).toHaveURL(/\/livros(?:\?.*)?$/);
  await expect(
    page.getByRole("button", { name: "Adicionar livro" }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Painel" })).toHaveCount(0);
  await page.getByRole("link", { name: "Locais", exact: true }).click();
  await page.getByRole("button", { name: "Novo local" }).click();
  await page.getByLabel("Nome *").fill("Estante E2E " + Date.now());
  await page.getByRole("button", { name: "Salvar local" }).click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await page.getByRole("link", { name: "Livros", exact: true }).click();
  await page.getByRole("button", { name: "Adicionar livro" }).click();
  await page.getByRole("menuitem", { name: "Cadastro manual" }).click();
  const title = "Livro E2E " + Date.now();
  await page.getByLabel("Título *", { exact: true }).fill(title);
  await page.getByLabel("Autores *").fill("Autora de teste");
  await expect(page.getByLabel("Subtítulo")).toHaveAttribute(
    "maxlength",
    "500",
  );
  await expect(page.getByLabel("Sinopse")).toHaveAttribute(
    "maxlength",
    "20000",
  );
  await expect(page.getByLabel("Categorias / Assuntos")).toHaveAttribute(
    "maxlength",
    "10049",
  );
  await page.getByLabel("Subtítulo").fill("Subtítulo cadastrado");
  await page.getByLabel("Sinopse").fill("Sinopse cadastrada manualmente.");
  await page.getByLabel("Categorias / Assuntos").fill("História\nLiteratura");
  await page.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await expect(
    page.getByRole("link", { name: "Abrir " + title, exact: true }),
  ).toBeVisible();
  const libraryId = new URL(page.url()).pathname.split("/")[2];
  const catalog = await page.request.get(
    "/api/v1/books?q=" + encodeURIComponent(title),
    { headers: { "X-Library-ID": libraryId } },
  );
  const book = (await catalog.json()).items[0];
  expect(book.subtitle).toBe("Subtítulo cadastrado");
  expect(book.description).toBe("Sinopse cadastrada manualmente.");
  expect(book.subjects).toEqual(["História", "Literatura"]);
  await page.goto(`/livros/${book.id}`);
  await page.getByRole("button", { name: "Editar livro sem capa" }).click();
  await expect(page.getByLabel("Subtítulo")).toHaveValue(
    "Subtítulo cadastrado",
  );
  await expect(page.getByLabel("Descrição e sinopse")).toHaveValue(
    "Sinopse cadastrada manualmente.",
  );
  await expect(page.getByLabel("Assuntos bibliográficos")).toHaveValue(
    "História\nLiteratura",
  );
  await page.getByRole("button", { name: "Salvar alterações" }).first().click();
  await expect(page.getByRole("heading", { name: title })).toBeVisible();
  await page.goto("/livros");
  await page.getByRole("link", { name: "Empréstimos", exact: true }).click();
  await page
    .getByRole("button", { name: "Cadastrar pessoa", exact: true })
    .click();
  const friend = "Amiga E2E " + Date.now();
  await page.getByLabel("Nome *", { exact: true }).fill(friend);
  await page.getByLabel("Telefone *", { exact: true }).fill("47999999999");
  await page.getByRole("button", { name: "Salvar pessoa" }).click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await page.getByRole("button", { name: "Novo empréstimo" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByText("Exemplar disponível *")).toBeVisible();
  const modal = page.getByRole("dialog");
  await modal.getByRole("combobox").nth(0).click();
  await page.getByRole("option", { name: friend, exact: true }).click();
  await modal.getByRole("combobox").nth(1).click();
  await page.getByRole("option", { name: new RegExp(title) }).click();
  await page.getByRole("button", { name: "Registrar empréstimo" }).click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  const row = page.locator(".loan-row").filter({ hasText: title });
  await expect(row).toContainText(friend);
  await row.getByRole("button", { name: "Devolver", exact: true }).click();
  await page.getByRole("button", { name: "Confirmar devolução" }).click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await expect(row).not.toBeVisible();
  await page.goto("/");
  await expect(
    page.getByRole("button", { name: "Adicionar livro" }),
  ).toBeVisible();
  await page.screenshot({
    path: "../.superpowers/julib-desktop.png",
    fullPage: true,
  });
});
test("mobile layout and theme preference", async ({ page }) => {
  await page.setViewportSize({ width: 393, height: 852 });
  await page.goto("/sobre");
  await expect(
    page.getByRole("heading", {
      name: "Julib — Sua biblioteca, bem organizada",
    }),
  ).toBeVisible();
  await page.screenshot({
    path: "../.superpowers/julib-mobile.png",
    fullPage: true,
  });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await expect(
    page.getByText("Dons Espirituais", { exact: true }),
  ).toBeVisible();
});

test("lost registration response survives reload and retries the exact operation", async ({
  page,
  context,
}) => {
  await context.addCookies([JSON.parse(readFileSync(e2eSessionPath, "utf-8"))]);
  const requestBodies: string[] = [];
  let storedBeforeFirstPost = false;
  await page.route("**/api/v1/registrations", async (route) => {
    requestBodies.push(route.request().postData() || "");
    if (requestBodies.length === 1) {
      storedBeforeFirstPost = await page.evaluate(() =>
        Object.keys(sessionStorage).some((key) =>
          key.startsWith("julib:registration:v1:"),
        ),
      );
      await route.fetch();
      await route.abort("failed");
    } else await route.continue();
  });
  await page.goto("/livros");
  await page.getByRole("button", { name: "Adicionar livro" }).click();
  await page.getByRole("menuitem", { name: "Cadastro manual" }).click();
  const title = "Retry E2E " + Date.now();
  await page.getByLabel("Título *", { exact: true }).fill(title);
  await page.getByLabel("Autores *").fill("Autora de teste");
  await page.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect(page.getByRole("dialog").getByRole("alert")).toContainText(
    "Não foi possível confirmar",
  );
  expect(storedBeforeFirstPost).toBe(true);
  expect(requestBodies).toHaveLength(1);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await page.reload();
  await expect(
    page.getByRole("button", { name: "Retomar cadastro" }),
  ).toBeVisible();
  expect(requestBodies).toHaveLength(1);
  await page.getByRole("button", { name: "Retomar cadastro" }).click();
  await expect(page.getByLabel("Título *", { exact: true })).toHaveValue(title);
  await page.getByRole("button", { name: "Tentar novamente" }).click();
  await expect(page.getByRole("dialog")).not.toBeVisible();
  expect(requestBodies).toHaveLength(2);
  expect(requestBodies[1]).toBe(requestBodies[0]);
  const libraryId = new URL(page.url()).pathname.split("/")[2];
  const response = await page.request.get(
    "/api/v1/books?q=" + encodeURIComponent(title),
    { headers: { "X-Library-ID": libraryId } },
  );
  const data = await response.json();
  expect(data.total).toBe(1);
  expect(data.items[0].copies).toHaveLength(1);
  expect(data.items[0].subtitle).toBe("");
  expect(data.items[0].description).toBe("");
  expect(data.items[0].subjects).toEqual([]);
});

test("unavailable session storage prevents the first registration POST", async ({
  page,
  context,
}) => {
  await context.addCookies([JSON.parse(readFileSync(e2eSessionPath, "utf-8"))]);
  await page.addInitScript(() => {
    Object.defineProperty(window, "sessionStorage", {
      configurable: true,
      get() {
        throw new DOMException("Storage blocked", "SecurityError");
      },
    });
  });
  let registrations = 0;
  await page.route("**/api/v1/registrations", async (route) => {
    registrations += 1;
    await route.continue();
  });
  await page.goto("/livros");
  await page.getByRole("button", { name: "Adicionar livro" }).click();
  await page.getByRole("menuitem", { name: "Cadastro manual" }).click();
  await page.getByLabel("Título *", { exact: true }).fill("Sem storage");
  await page.getByLabel("Autores *").fill("Autora de teste");
  await expect(
    page.getByRole("button", { name: "Salvar", exact: true }),
  ).toBeDisabled();
  await expect(page.getByRole("dialog").getByRole("alert")).toContainText(
    "armazenamento desta sessão",
  );
  expect(registrations).toBe(0);
});

test("corrupt outbox blocks a new registration until the catalog is checked", async ({
  page,
  context,
}) => {
  await context.addCookies([JSON.parse(readFileSync(e2eSessionPath, "utf-8"))]);
  let registrations = 0;
  await page.route("**/api/v1/registrations", async (route) => {
    registrations += 1;
    await route.continue();
  });
  await page.goto("/livros");
  await expect(page).toHaveURL(/\/bibliotecas\/\d+\/livros(?:\?.*)?$/);
  const identity = await page.evaluate(async () => {
    const response = await fetch("/api/v1/session");
    const session = (await response.json()) as { user_id: number };
    const libraryId = Number(window.location.pathname.split("/")[2]);
    return { userId: session.user_id, libraryId };
  });
  await page.evaluate(({ userId, libraryId }) => {
    sessionStorage.setItem(
      `julib:registration:v1:${userId}:${libraryId}`,
      "{broken json",
    );
  }, identity);
  const storageKey = `julib:registration:v1:${identity.userId}:${identity.libraryId}`;
  expect(
    await page.evaluate((key) => sessionStorage.getItem(key), storageKey),
  ).toBe("{broken json");
  await page.reload();
  expect(
    await page.evaluate((key) => sessionStorage.getItem(key), storageKey),
  ).toBe("{broken json");
  await expect(page.getByText(/confira o catálogo/i)).toBeVisible();
  await page.getByRole("button", { name: "Adicionar livro" }).click();
  await page.getByRole("menuitem", { name: "Cadastro manual" }).click();
  await expect(page.getByLabel("Título *", { exact: true })).toBeDisabled();
  await expect(
    page.getByRole("button", { name: "Salvar", exact: true }),
  ).toBeDisabled();
  expect(registrations).toBe(0);
});
