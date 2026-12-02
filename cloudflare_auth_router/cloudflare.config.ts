import { bindings, defineConfig, triggers } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

const AUTH_ROUTE_PATTERNS = [
  "gpt-bet.com/accounts/*",
  "gpt-bet.com/forgot-password*",
  "gpt-bet.com/reset-password*",
  "gpt-bet.com/signup*",
  "gpt-bet.com/admin/login*",
  "www.gpt-bet.com/accounts/*",
  "www.gpt-bet.com/forgot-password*",
  "www.gpt-bet.com/reset-password*",
  "www.gpt-bet.com/signup*",
  "www.gpt-bet.com/admin/login*",
];

export default defineConfig({
  accountId: "6ae2be0cb7ffbc9ee935596cc7afbc96",
  worker: {
    name: "betsy-auth-router",
    compatibilityDate: "2026-12-01",
    entrypoint,
    workersDev: false,
    observability: {
      enabled: true,
      headSamplingRate: 1,
      traces: {
        enabled: true,
        headSamplingRate: 1,
      },
    },
    env: {
      REPLICA_ORIGIN: bindings.text("https://replica.gpt-bet.com"),
      BETSY_AUTH_ROUTER_SECRET: bindings.secret(),
    },
    triggers: AUTH_ROUTE_PATTERNS.map((pattern) =>
      triggers.fetch({ pattern, zone: "gpt-bet.com" }),
    ),
  },
});
