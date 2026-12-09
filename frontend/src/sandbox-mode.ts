type Environment = Record<string, string | undefined>;
const SANDBOX_API = "http://127.0.0.1:8001";

export function sandboxApiTarget(environment: Environment): string {
  if (environment.JULIB_MODE !== "sandbox")
    return environment.E2E_API_URL || "http://127.0.0.1:8000";
  if (environment.E2E_API_URL && environment.E2E_API_URL !== SANDBOX_API)
    throw new Error(
      "A configuração de API do sandbox deve apontar para 127.0.0.1:8001.",
    );
  return SANDBOX_API;
}

export function viteProxyConfig(environment: Environment) {
  if (environment.JULIB_E2E === "true") return {};
  const target = sandboxApiTarget(environment);
  return Object.fromEntries(
    ["/api", "/accounts", "/admin", "/static"].map((path) => [
      path,
      { target, changeOrigin: false as const },
    ]),
  );
}

export async function confirmSandboxMode(
  enabled = true,
  origin?: string,
): Promise<boolean> {
  if (!enabled) return true;
  const pageOrigin =
    origin ?? (typeof window === "undefined" ? "" : window.location.origin);
  if (pageOrigin !== "http://127.0.0.1:5174")
    throw new Error(
      "Não foi possível confirmar o sandbox; origem local inesperada.",
    );
  let response: Response;
  try {
    response = await fetch("/api/v1/health/ready", {
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    });
    if (response.redirected) throw new Error("readiness redirect rejected");
    const data = (await response.json()) as { status?: string; mode?: string };
    if (response.ok && data.status === "ok" && data.mode === "sandbox")
      return true;
  } catch {
    // The fail-closed error below intentionally hides network and server details.
  }
  throw new Error(
    "Não foi possível confirmar o sandbox no backend; sessão e catálogo bloqueados.",
  );
}

export async function withSandboxConfirmation<T>(
  enabled: boolean,
  loadSession: () => Promise<T>,
  onConfirmed?: () => void,
  origin?: string,
): Promise<T> {
  await confirmSandboxMode(enabled, origin);
  onConfirmed?.();
  return loadSession();
}
