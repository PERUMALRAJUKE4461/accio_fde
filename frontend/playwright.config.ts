import { defineConfig, devices } from "@playwright/test";

// E2E runs against a RUNNING full stack (FastAPI serving the built UI), e.g. `docker compose up --build`
// or a local uvicorn after `npm run build`. It needs ENABLE_DEMO=true, OPS_PASSWORD and a TMS key.
//   E2E_BASE_URL        default http://localhost:8000
//   E2E_OPS_PASSWORD    the OPS_PASSWORD of that stack
export default defineConfig({
  testDir: "./e2e",
  timeout: 90_000,
  expect: { timeout: 30_000 }, // agent replies go through the TMS synchronously
  workers: 1, // one shared backend + per-IP demo rate limit: run journeys in sequence
  reporter: [["list"]],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:8000",
    trace: "retain-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] }, testIgnore: /mobile/ },
    { name: "mobile", use: { ...devices["Pixel 7"] }, testMatch: /mobile/ },
  ],
});
