import { ConfigurationError } from "./errors.js";

export type Enforcement = "gateway" | "advisory";
export type OnUnavailable = "deny" | "raise_only_in_dev";

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]", "::1", "host.docker.internal"]);

export interface ReinlyOptions {
  baseUrl: string;
  apiKey: string;
  environment?: string;
  enforcement?: Enforcement;
  /** Seconds. */
  connectTimeout?: number;
  readTimeout?: number;
  maxRetries?: number;
  backoffBase?: number;
  backoffMax?: number;
  circuitFailureThreshold?: number;
  circuitResetSeconds?: number;
  /** There is no fail-open option. `raise_only_in_dev` only skips retries locally. */
  onUnavailable?: OnUnavailable;
  /** Local cap on waiting for a human; the approval's own expiry usually ends it first. */
  approvalTimeoutSeconds?: number;
  framework?: string;
  frameworkVersion?: string;
  /** Replace the global fetch: for tests, or for TLS options such as a private CA or a client certificate (mutual TLS); see the README. */
  fetch?: typeof fetch;
}

export interface ReinlyConfig extends Required<Omit<ReinlyOptions, "framework" | "frameworkVersion" | "fetch">> {
  framework: string | null;
  frameworkVersion: string | null;
  fetch: typeof fetch;
  isDev: boolean;
  devFastFail: boolean;
}

export function makeConfig(options: ReinlyOptions): ReinlyConfig {
  const config: ReinlyConfig = {
    environment: "production",
    enforcement: "gateway",
    connectTimeout: 5,
    readTimeout: 10,
    maxRetries: 3,
    backoffBase: 0.25,
    backoffMax: 4,
    circuitFailureThreshold: 5,
    circuitResetSeconds: 30,
    onUnavailable: "deny",
    approvalTimeoutSeconds: 3600,
    ...stripUndefined(options),
    framework: options.framework ?? null,
    frameworkVersion: options.frameworkVersion ?? null,
    fetch: options.fetch ?? globalThis.fetch.bind(globalThis),
    isDev: false,
    devFastFail: false,
  };
  config.isDev = config.environment === "local" || config.environment === "test";
  config.devFastFail = config.onUnavailable === "raise_only_in_dev";
  if (!config.baseUrl) throw new ConfigurationError("baseUrl is required (or set REINLY_BASE_URL)");
  if (!config.apiKey) throw new ConfigurationError("apiKey is required (or set REINLY_API_KEY)");
  let url: URL;
  try {
    url = new URL(config.baseUrl);
  } catch {
    throw new ConfigurationError("baseUrl must be an http(s) URL");
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") {
    throw new ConfigurationError("baseUrl must be an http(s) URL");
  }
  if (url.protocol === "http:" && !LOCAL_HOSTS.has(url.hostname) && !config.isDev) {
    throw new ConfigurationError("baseUrl must use https outside local development");
  }
  if (config.onUnavailable !== "deny" && config.onUnavailable !== "raise_only_in_dev") {
    throw new ConfigurationError(
      "onUnavailable must be 'deny' or 'raise_only_in_dev'; there is no fail-open option",
    );
  }
  if (config.devFastFail && config.environment !== "local") {
    throw new ConfigurationError("onUnavailable='raise_only_in_dev' needs REINLY_ENV=local");
  }
  if (config.enforcement !== "gateway" && config.enforcement !== "advisory") {
    throw new ConfigurationError("enforcement must be 'gateway' or 'advisory'");
  }
  for (const key of ["connectTimeout", "readTimeout", "circuitResetSeconds"] as const) {
    if (!(config[key] > 0)) throw new ConfigurationError(`${key} must be positive`);
  }
  if (config.maxRetries < 0 || config.circuitFailureThreshold < 1) {
    throw new ConfigurationError("maxRetries must be >= 0 and the circuit threshold >= 1");
  }
  return config;
}

/** Read `REINLY_BASE_URL`, `REINLY_API_KEY`, `REINLY_ENV`, `REINLY_ENFORCEMENT`. */
export function optionsFromEnv(
  env: Record<string, string | undefined> = process.env,
  overrides: Partial<ReinlyOptions> = {},
): ReinlyOptions {
  const options: ReinlyOptions = {
    baseUrl: env["REINLY_BASE_URL"] ?? "",
    apiKey: env["REINLY_API_KEY"] ?? "",
    environment: env["REINLY_ENV"] ?? "production",
  };
  if (env["REINLY_ENFORCEMENT"]) options.enforcement = env["REINLY_ENFORCEMENT"] as Enforcement;
  return { ...options, ...stripUndefined(overrides) };
}

function stripUndefined<T extends object>(value: T): T {
  return Object.fromEntries(Object.entries(value).filter(([, v]) => v !== undefined)) as T;
}
