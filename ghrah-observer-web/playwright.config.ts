import { defineConfig } from "@playwright/test";

export default defineConfig({
  workers: process.env.GHRAH_CHAIN_ACCEPTANCE_GENERATION ? 1 : undefined,
  testDir: "./e2e",
});
