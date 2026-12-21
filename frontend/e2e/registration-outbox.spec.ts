import { expect, test } from "@playwright/test";
import type { Route } from "@playwright/test";

type ResponseSpec = {
  status: number;
  detail?: string;
  body?: unknown;
  gate?: Promise<void>;
};

async function mockApi(
  page,
  responses: ResponseSpec[],
  libraries = [{ id: 7, name: "Teste", role: "admin" }],
  duplicateCheckGate?: Promise<void>,
  onCatalogRequest?: (url: string) => void,
) {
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
          libraries,
          can_create_libraries: false,
          csrf: "test",
          avatar_url: "",
        },
      });
    if (url.pathname.endsWith("/books")) {
      onCatalogRequest?.(route.request().url());
      if (url.searchParams.get("scope") === "all" && duplicateCheckGate)
        await duplicateCheckGate;
      return route.fulfill({ json: { items: [], total: 0 } });
    }
    if (url.pathname.endsWith("/registrations")) {
      requests.push(route.request().postData() || "");
      const response = responses[requests.length - 1] || { status: 200 };
      if (response.gate) await response.gate;
      return route.fulfill({
        status: response.status,
        json:
          response.detail !== undefined
            ? { detail: response.detail }
            : (response.body ?? { book_id: 1, copy_id: 1, number: 1 }),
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

test("reload during an unresolved POST keeps explicit same-key replay available", async ({
  page,
}) => {
  let releaseFirst!: () => void;
  const firstResponseGate = new Promise<void>((resolve) => {
    releaseFirst = resolve;
  });
  const requests = await mockApi(page, [
    { status: 200, gate: firstResponseGate },
    { status: 200 },
  ]);
  await page.goto("/livros");
  const dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Retry após recarga em andamento");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect.poll(() => requests.length).toBe(1);
  const originalBody = requests[0];
  await page.evaluate(() => {
    const original = Storage.prototype.removeItem;
    Storage.prototype.removeItem = function (name) {
      if (name.startsWith("julib:registration-reconcile:"))
        throw new Error("registration marker cannot be cleared");
      original.call(this, name);
    };
  });

  await page.reload();
  expect(
    await page.evaluate(() =>
      sessionStorage.getItem("julib:registration-reconcile:v1:1:7"),
    ),
  ).not.toBeNull();
  await expect(
    page.getByRole("button", { name: "Retomar cadastro" }),
  ).toBeVisible();
  releaseFirst();
  const resumed = await openManualRegistration(page);
  await expect(resumed.getByLabel("Título *", { exact: true })).toHaveValue(
    "Retry após recarga em andamento",
  );
  await resumed.getByRole("button", { name: "Tentar novamente" }).click();
  await expect(resumed).not.toBeVisible();
  expect(requests).toHaveLength(2);
  expect(requests[1]).toBe(originalBody);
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

test("a 422 during replay keeps an earlier uncertain operation for reconciliation", async ({
  page,
}) => {
  const requests = await mockApi(page, [
    { status: 503, detail: "Serviço indisponível" },
    { status: 422, detail: "Cadastro inválido nesta versão." },
  ]);
  await page.goto("/livros");
  let dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Primeira resposta perdida");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect(dialog.getByRole("alert")).toContainText("Serviço indisponível");

  await page.keyboard.press("Escape");
  dialog = await openManualRegistration(page);
  await dialog.getByRole("button", { name: "Tentar novamente" }).click();
  await expect(dialog.getByRole("alert")).toContainText(
    "Cadastro inválido nesta versão.",
  );
  await expect(
    page.getByRole("alert").filter({ hasText: /confira o catálogo/i }),
  ).toBeVisible();
  await expect(
    dialog.getByRole("button", { name: "Tentar novamente", exact: true }),
  ).toBeDisabled();
  expect(requests).toHaveLength(2);
  expect(requests[1]).toBe(requests[0]);
  expect(
    await page.evaluate(() =>
      Object.keys(sessionStorage).filter((key) =>
        key.startsWith("julib:registration:v1:"),
      ),
    ),
  ).toHaveLength(1);
});

test("a receipt fingerprint conflict requires catalog reconciliation", async ({
  page,
}) => {
  const requests = await mockApi(
    page,
    [
      {
        status: 409,
        detail:
          "Esta operação já foi concluída com outros dados. Abra um novo cadastro.",
      },
    ],
    [
      { id: 7, name: "Biblioteca A", role: "admin" },
      { id: 8, name: "Biblioteca B", role: "admin" },
    ],
  );
  await page.goto("/bibliotecas/7/livros");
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

  await page.keyboard.press("Escape");
  await page.locator(".library-switcher > summary").click();
  await page.getByRole("menuitemradio", { name: "Biblioteca B" }).click();
  await expect(page).toHaveURL(/\/bibliotecas\/8\/livros(?:\?.*)?$/);
  await expect(
    page.getByRole("alert").filter({ hasText: /confira o catálogo/i }),
  ).toHaveCount(0);
  await page.locator(".library-switcher > summary").click();
  await page.getByRole("menuitemradio", { name: "Biblioteca A" }).click();
  await expect(page).toHaveURL(/\/bibliotecas\/7\/livros(?:\?.*)?$/);
  await expect(
    page.getByRole("alert").filter({ hasText: /confira o catálogo/i }),
  ).toBeVisible();

  await page.reload();
  await expect(page.getByRole("alert")).toContainText(/confira o catálogo/i);
  await expect(
    page.getByRole("button", {
      name: "Conferi o catálogo; descartar pendência",
    }),
  ).toBeVisible();
  expect(requests).toHaveLength(1);
});

test("a conflict with failed marker promotion can only replay the exact operation", async ({
  page,
}) => {
  let releaseConflict!: () => void;
  const conflictGate = new Promise<void>((resolve) => {
    releaseConflict = resolve;
  });
  const requests = await mockApi(page, [
    {
      status: 409,
      detail:
        "Esta operação já foi concluída com outros dados. Abra um novo cadastro.",
      gate: conflictGate,
    },
    {
      status: 409,
      detail:
        "Esta operação já foi concluída com outros dados. Abra um novo cadastro.",
    },
  ]);
  await page.goto("/livros");
  const dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Operação protegida antes do POST");
  const conflictResponse = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname.endsWith("/registrations") &&
      response.status() === 409,
  );
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect.poll(() => requests.length).toBe(1);
  await page.evaluate(() => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = function (name, value) {
      if (
        name.startsWith("julib:registration:") ||
        name.startsWith("julib:registration-reconcile:")
      )
        throw new Error("registration storage is now read-only");
      original.call(this, name, value);
    };
  });

  releaseConflict();
  await conflictResponse;
  await expect(page.getByText(/confira o catálogo/i)).toBeVisible();
  await page.reload();
  await expect(
    page.getByRole("button", { name: "Retomar cadastro" }),
  ).toBeVisible();
  const storedEnvelope = await page.evaluate(() =>
    sessionStorage.getItem("julib:registration:v1:1:7"),
  );
  expect(storedEnvelope).not.toBeNull();
  expect(JSON.parse(storedEnvelope!).body).toBe(requests[0]);
  expect(
    await page.evaluate(() =>
      JSON.parse(
        sessionStorage.getItem("julib:registration-reconcile:v1:1:7") || "null",
      ),
    ),
  ).toMatchObject({
    version: 1,
    key: JSON.parse(requests[0]).key,
    state: "attempted",
  });
  const resumed = await openManualRegistration(page);
  await resumed.getByRole("button", { name: "Tentar novamente" }).click();
  await expect(page.getByText(/confira o catálogo/i)).toBeVisible();
  expect(requests).toHaveLength(2);
  expect(requests[1]).toBe(requests[0]);
  expect(
    await page.evaluate(() =>
      JSON.parse(
        sessionStorage.getItem("julib:registration-reconcile:v1:1:7") || "null",
      ),
    ),
  ).toMatchObject({
    version: 1,
    key: JSON.parse(requests[0]).key,
    state: "reconcile",
  });
});

test("a late success cannot remove a replacement registration in the same library", async ({
  page,
}) => {
  let releaseOldSuccess!: () => void;
  let releaseNewSuccess!: () => void;
  const oldSuccessGate = new Promise<void>((resolve) => {
    releaseOldSuccess = resolve;
  });
  const newSuccessGate = new Promise<void>((resolve) => {
    releaseNewSuccess = resolve;
  });
  const requests = await mockApi(
    page,
    [
      { status: 200, gate: oldSuccessGate },
      {
        status: 409,
        detail:
          "Esta operação já foi concluída com outros dados. Abra um novo cadastro.",
      },
      { status: 200, gate: newSuccessGate },
    ],
    [
      { id: 7, name: "Biblioteca A", role: "admin" },
      { id: 8, name: "Biblioteca B", role: "admin" },
    ],
  );
  page.on("dialog", (dialog) => void dialog.accept());
  const switchLibrary = async (name: string, id: number) => {
    await page.locator(".library-switcher > summary").click();
    await page.getByRole("menuitemradio", { name }).click();
    await expect(page).toHaveURL(
      new RegExp(`/bibliotecas/${id}/livros(?:\\?.*)?$`),
    );
  };
  const waitForRegistrationResponse = () =>
    page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname.endsWith("/registrations") &&
        response.status() === 200,
    );

  await page.goto("/bibliotecas/7/livros");
  let dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Resposta antiga de A");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect.poll(() => requests.length).toBe(1);
  await page.keyboard.press("Escape");
  await switchLibrary("Biblioteca B", 8);
  await switchLibrary("Biblioteca A", 7);
  await expect(
    page.getByRole("button", { name: "Retomar cadastro" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Retomar cadastro" }).click();
  dialog = page.getByRole("dialog", { name: "Cadastrar livro" });
  await dialog.getByRole("button", { name: "Tentar novamente" }).click();
  await expect(page.getByText(/confira o catálogo/i)).toBeVisible();
  expect(requests).toHaveLength(2);
  expect(requests[1]).toBe(requests[0]);
  await page.keyboard.press("Escape");
  await page
    .getByRole("button", {
      name: "Conferi o catálogo; descartar pendência",
    })
    .click();
  dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Operação substituta de A");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect.poll(() => requests.length).toBe(3);

  const oldSuccess = waitForRegistrationResponse();
  releaseOldSuccess();
  await oldSuccess;
  await page.waitForTimeout(250);
  const replacementEnvelope = await page.evaluate(() =>
    sessionStorage.getItem("julib:registration:v1:1:7"),
  );
  expect(replacementEnvelope).not.toBeNull();
  expect(JSON.parse(replacementEnvelope!).body).toBe(requests[2]);
  expect(
    await page.evaluate(() =>
      JSON.parse(
        sessionStorage.getItem("julib:registration-reconcile:v1:1:7") || "null",
      ),
    ),
  ).toMatchObject({
    version: 1,
    key: JSON.parse(requests[2]).key,
    state: "attempted",
  });

  const newSuccess = waitForRegistrationResponse();
  releaseNewSuccess();
  await newSuccess;
  await expect(dialog).not.toBeVisible();
});

test("an incoherent success response keeps the operation for catalog reconciliation", async ({
  page,
}) => {
  const requests = await mockApi(page, [
    {
      status: 200,
      body: { book_id: 9, copy_id: null, number: null },
    },
  ]);
  await page.goto("/livros");
  const dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Recibo incoerente");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();

  await expect(dialog.getByRole("alert")).toContainText(/recibo|catálogo/i);
  await expect(dialog.getByLabel("Título *", { exact: true })).toBeDisabled();
  expect(requests).toHaveLength(1);
  expect(
    await page.evaluate(() =>
      Object.keys(sessionStorage).filter((key) =>
        key.startsWith("julib:registration:v1:"),
      ),
    ),
  ).toHaveLength(1);
});

test("late success and error responses from another library leave the active form intact", async ({
  page,
}) => {
  let releaseSuccess!: () => void;
  let releaseFailure!: () => void;
  const successGate = new Promise<void>((resolve) => {
    releaseSuccess = resolve;
  });
  const failureGate = new Promise<void>((resolve) => {
    releaseFailure = resolve;
  });
  const catalogRequests: string[] = [];
  const requests = await mockApi(
    page,
    [
      { status: 200, gate: successGate },
      { status: 503, detail: "Falha tardia", gate: failureGate },
    ],
    [
      { id: 7, name: "Biblioteca A", role: "admin" },
      { id: 8, name: "Biblioteca B", role: "admin" },
    ],
    undefined,
    (url) => catalogRequests.push(url),
  );

  const switchLibrary = async (name: string, id: number) => {
    await page.locator(".library-switcher > summary").click();
    await page.getByRole("menuitemradio", { name }).click();
    await expect(page).toHaveURL(
      new RegExp(`/bibliotecas/${id}/livros(?:\\?.*)?$`),
    );
  };
  const waitForRegistrationResponse = (status: number) =>
    page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname.endsWith("/registrations") &&
        response.status() === status,
    );
  const waitForVueUpdate = () =>
    page.evaluate(
      () =>
        new Promise<void>((resolve) => requestAnimationFrame(() => resolve())),
    );

  await page.goto("/bibliotecas/7/livros");
  let dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Cadastro A com sucesso tardio");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect.poll(() => requests.length).toBe(1);
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();

  await switchLibrary("Biblioteca B", 8);
  dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Formulário ativo da biblioteca B");
  const catalogRequestsBeforeLateSuccess = catalogRequests.length;
  const successResponse = waitForRegistrationResponse(200);
  releaseSuccess();
  await successResponse;
  await waitForVueUpdate();
  await page.waitForTimeout(250);
  expect(catalogRequests).toHaveLength(catalogRequestsBeforeLateSuccess);
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel("Título *", { exact: true })).toHaveValue(
    "Formulário ativo da biblioteca B",
  );

  await page.keyboard.press("Escape");
  await switchLibrary("Biblioteca A", 7);
  dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Cadastro A com erro tardio");
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect.poll(() => requests.length).toBe(2);
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();

  await switchLibrary("Biblioteca B", 8);
  dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Outro formulário ativo da biblioteca B");
  const failureResponse = waitForRegistrationResponse(503);
  releaseFailure();
  await failureResponse;
  await waitForVueUpdate();
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel("Título *", { exact: true })).toHaveValue(
    "Outro formulário ativo da biblioteca B",
  );
  await expect(dialog.getByRole("alert")).toHaveCount(0);
});

test("registration fields stay locked while the duplicate check is pending", async ({
  page,
}) => {
  let releaseCheck!: () => void;
  const duplicateCheckGate = new Promise<void>((resolve) => {
    releaseCheck = resolve;
  });
  const requests = await mockApi(
    page,
    [{ status: 200 }],
    undefined,
    duplicateCheckGate,
  );
  await page.goto("/livros");
  const dialog = await openManualRegistration(page);
  const title = dialog.getByLabel("Título *", { exact: true });
  const isbn = dialog.getByLabel("ISBN", { exact: true });
  await enterManualBook(dialog, "Cadastro durante consulta");
  await isbn.fill("9780261102217");
  const duplicateCheck = page.waitForRequest(
    (request) => new URL(request.url()).searchParams.get("scope") === "all",
  );

  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await duplicateCheck;
  await expect(title).toBeDisabled();
  await expect(isbn).toBeDisabled();

  releaseCheck();
  await expect(dialog).not.toBeVisible();
  expect(requests).toHaveLength(1);
});

test("a duplicate check from a disposed A view cannot overwrite a new A registration", async ({
  page,
}) => {
  let releaseCheck!: () => void;
  const duplicateCheckGate = new Promise<void>((resolve) => {
    releaseCheck = resolve;
  });
  const requests = await mockApi(
    page,
    [{ status: 200 }],
    [
      { id: 7, name: "Biblioteca A", role: "admin" },
      { id: 8, name: "Biblioteca B", role: "admin" },
    ],
    duplicateCheckGate,
  );
  const switchLibrary = async (name: string, id: number) => {
    await page.locator(".library-switcher > summary").click();
    await page.getByRole("menuitemradio", { name }).click();
    await expect(page).toHaveURL(
      new RegExp(`/bibliotecas/${id}/livros(?:\\?.*)?$`),
    );
  };

  await page.goto("/bibliotecas/7/livros");
  let dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Cadastro antigo de A");
  await dialog.getByLabel("ISBN", { exact: true }).fill("9780261102217");
  const oldDuplicateCheck = page.waitForRequest(
    (request) =>
      new URL(request.url()).searchParams.get("scope") === "all" &&
      new URL(request.url()).searchParams.has("q"),
  );
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await oldDuplicateCheck;
  await page.keyboard.press("Escape");

  await switchLibrary("Biblioteca B", 8);
  await switchLibrary("Biblioteca A", 7);
  dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Novo cadastro de A");

  const oldDuplicateResponse = page.waitForResponse(
    (response) =>
      new URL(response.url()).searchParams.get("scope") === "all" &&
      new URL(response.url()).searchParams.has("q"),
  );
  releaseCheck();
  await oldDuplicateResponse;
  await page.waitForTimeout(250);
  expect(requests).toHaveLength(0);
  expect(
    await page.evaluate(() =>
      Object.keys(sessionStorage).filter((key) =>
        key.startsWith("julib:registration:v1:"),
      ),
    ),
  ).toEqual([]);

  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await expect(dialog).not.toBeVisible();
  expect(requests).toHaveLength(1);
  expect(JSON.parse(requests[0]).book.title).toBe("Novo cadastro de A");
  expect(
    await page.evaluate(() =>
      Object.keys(sessionStorage).filter((key) =>
        key.startsWith("julib:registration:v1:"),
      ),
    ),
  ).toEqual([]);
});

test("closing a form cancels its pending duplicate check", async ({ page }) => {
  let releaseCheck!: () => void;
  const duplicateCheckGate = new Promise<void>((resolve) => {
    releaseCheck = resolve;
  });
  const requests = await mockApi(
    page,
    [{ status: 200 }],
    undefined,
    duplicateCheckGate,
  );

  await page.goto("/livros");
  let dialog = await openManualRegistration(page);
  await enterManualBook(dialog, "Cadastro que será cancelado");
  await dialog.getByLabel("ISBN", { exact: true }).fill("9780261102217");
  const oldDuplicateCheck = page.waitForRequest(
    (request) => new URL(request.url()).searchParams.get("scope") === "all",
  );
  await dialog.getByRole("button", { name: "Salvar", exact: true }).click();
  await oldDuplicateCheck;
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  const oldDuplicateResponse = page.waitForResponse(
    (response) => new URL(response.url()).searchParams.get("scope") === "all",
  );
  releaseCheck();
  await oldDuplicateResponse;
  await page.waitForTimeout(250);
  expect(requests).toHaveLength(0);
  expect(
    await page.evaluate(() =>
      Object.keys(sessionStorage).filter((key) =>
        key.startsWith("julib:registration:v1:"),
      ),
    ),
  ).toEqual([]);
});
