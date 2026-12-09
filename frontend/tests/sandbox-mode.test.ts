import { afterEach, expect, it, vi } from "vitest";
import {
  confirmSandboxMode,
  sandboxApiTarget,
  viteProxyConfig,
  withSandboxConfirmation,
} from "../src/sandbox-mode";
import SandboxBadge from "../src/components/SandboxBadge.vue";
import { mount } from "@vue/test-utils";

afterEach(() => vi.unstubAllGlobals());

it("accepts only the dedicated local sandbox proxy endpoint", () => {
  expect(sandboxApiTarget({ JULIB_MODE: "sandbox" })).toBe(
    "http://127.0.0.1:8001",
  );
  for (const env of [
    { JULIB_MODE: "sandbox", E2E_API_URL: "https://prod.example" },
    { JULIB_MODE: "sandbox", E2E_API_URL: "http://127.0.0.1:8000" },
  ]) {
    expect(() => sandboxApiTarget(env)).toThrow("sandbox");
  }
});

it("disables every upstream proxy in fixture-backed E2E mode", () => {
  expect(
    viteProxyConfig({
      JULIB_E2E: "true",
      E2E_API_URL: "https://production.example",
    }),
  ).toEqual({});
});

it.each([
  { status: 200, body: { status: "ok", mode: "sandbox" }, accepted: true },
  { status: 200, body: { status: "ok" }, accepted: false },
  {
    status: 503,
    body: { status: "unavailable", mode: "sandbox" },
    accepted: false,
  },
  { status: 200, body: { status: "ok", mode: "production" }, accepted: false },
])(
  "requires readiness handshake before session use: $body",
  async ({ status, body, accepted }) => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: status === 200,
      status,
      redirected: false,
      json: async () => body,
    });
    vi.stubGlobal("fetch", fetchMock);
    if (accepted)
      await expect(
        confirmSandboxMode(true, "http://127.0.0.1:5174"),
      ).resolves.toBe(true);
    else
      await expect(
        confirmSandboxMode(true, "http://127.0.0.1:5174"),
      ).rejects.toThrow("Não foi possível confirmar o sandbox");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/health/ready");
  },
);

it("rejects a non-sandbox page origin before contacting the backend", async () => {
  const fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  await expect(
    confirmSandboxMode(true, "http://localhost:5173"),
  ).rejects.toThrow("sandbox");
  expect(fetchMock).not.toHaveBeenCalled();
});

it("does not accept a readiness response after a redirect", async () => {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: true,
    status: 200,
    redirected: true,
    json: async () => ({ status: "ok", mode: "sandbox" }),
  });
  vi.stubGlobal("fetch", fetchMock);
  await expect(
    confirmSandboxMode(true, "http://127.0.0.1:5174"),
  ).rejects.toThrow("sandbox");
  expect(fetchMock.mock.calls[0][1].redirect).toBe("error");
});

it("renders an accessible sandbox badge", () => {
  const badge = mount(SandboxBadge);
  expect(badge.text()).toContain("SANDBOX LOCAL");
  expect(badge.attributes("aria-label")).toBe("Ambiente sandbox local");
});

it("never requests a session when the sandbox handshake fails", async () => {
  const fetchMock = vi.fn().mockResolvedValue({
    ok: true,
    status: 200,
    json: async () => ({ status: "ok" }),
  });
  const sessionRequest = vi.fn().mockResolvedValue({ user_id: 1 });
  vi.stubGlobal("fetch", fetchMock);
  await expect(
    withSandboxConfirmation(
      true,
      sessionRequest,
      undefined,
      "http://127.0.0.1:5174",
    ),
  ).rejects.toThrow("sandbox");
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(sessionRequest).not.toHaveBeenCalled();
});
