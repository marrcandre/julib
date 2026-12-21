import { expect, test } from "@playwright/test";
import type { Route } from "@playwright/test";

type ResponseSpec = { status: number; detail?: string };

async function mockApi(page, responses: ResponseSpec[]) {
  const requests: string[] = [];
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
    if (url.pathname.endsWith("/registrations")) {
      requests.push(route.request().postData() || "");
      const response = responses[requests.length - 1] || { status: 200 };
      return route.fulfill({
        status: response.status,
        json: response.detail ? { detail: response.detail } : {},
      });
    }
    return route.fulfill({ json: [] });
  });
  return requests;
}

async function openManualRegistration(page) {
  await page
    .getByRole("button", { name: "Adicionar livro", exact: true })
    .click();
  await page.getByRole("menuitem", { name: "Cadastro manual" }).click();
  return page.getByRole("dialog", { name: "Cadastrar livro" });
}

async function enterManualBook(dialog, title: string) {
  await dialog.getByLabel("Título *", { exact: true }).fill(title);
  await dialog
    .getByLabel("Autores * (separe por ponto e vírgula)")
    .fill("Autora de teste");
}

test("temporary failure keeps the exact operation across close and reopen", async ({
  page,
}) => {
  const requests = await mockApi(page, [
    { status: 503, detail: "Serviço indisponível" },
    { status: 200 },
  ]);
  await page.goto("/livros");
  let dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Retry de sessão");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect(dialog.getByRole("alert")).toContainText("Serviço indisponível");
  expect(requests).toHaveLength(1);

  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  dialog = await openManualRegistration(page);
  await expect(dialog.getByLabel("Título *", { exact: true })).toHaveValue(
    "Retry de sessão",
  );
  await expect(dialog.getByLabel("Título *", { exact: true })).toBeDisabled();
  expect(requests).toHaveLength(1);
  await dialog.getByRole("button", { name: "Tentar novamente" }).click();
  await expect(dialog).not.toBeVisible();
  expect(requests).toHaveLength(2);
  expect(requests[1]).toBe(requests[0]);
});

test("a definitive validation rejection clears the snapshot for a corrected operation", async ({
  page,
}) => {
  const requests = await mockApi(page, [
    { status: 422, detail: "Título inválido." },
    { status: 200 },
  ]);
  await page.goto("/livros");
  const dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Primeiro título");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect(dialog.getByRole("alert")).toContainText("Título inválido.");
  expect(
    await page.evaluate(() =>
      Object.keys(sessionStorage).filter((key) =>
        key.startsWith("julib:registration:v1:"),
      ),
    ),
  ).toEqual([]);

  await dialog.getByLabel("Título *", { exact: true }).fill("Título corrigido");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  const first = JSON.parse(requests[0]);
  const second = JSON.parse(requests[1]);
  expect(first.book.title).toBe("Primeiro título");
  expect(second.book.title).toBe("Título corrigido");
  expect(second.key).not.toBe(first.key);
});

test("a receipt fingerprint conflict requires catalog reconciliation", async ({
  page,
}) => {
  const requests = await mockApi(page, [
    {
      status: 409,
      detail:
        "Esta operação já foi concluída com outros dados. Abra um novo cadastro.",
    },
  ]);
  await page.goto("/livros");
  const dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Cadastro divergente");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect(page.getByText(/confira o catálogo/i)).toBeVisible();
  await expect(dialog.getByLabel("Título *", { exact: true })).toBeDisabled();
  await expect(
    dialog.getByRole("button", { name: "Tentar novamente", exact: true }),
  ).toBeDisabled();
  expect(requests).toHaveLength(1);
  expect(
    await page.evaluate(() =>
      Object.keys(sessionStorage).filter((key) =>
        key.startsWith("julib:registration:v1:"),
      ),
    ),
  ).toHaveLength(1);
});
