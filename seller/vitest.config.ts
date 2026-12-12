import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    environment: "node",

    include: ["tests/**/*.test.ts"],

    globals: false,

    clearMocks: true,

    restoreMocks: true,

    testTimeout: 10000,

    env: {
      APP_ENV: "test",
    },

    coverage: {
      provider: "v8",

      reporter: ["text", "html", "json-summary"],

      include: ["src/**/*.ts"],

      exclude: ["src/server.ts", "src/config/env.ts"],

      reportsDirectory: "./coverage",

      thresholds: {
        statements: 90,
        branches: 90,
        functions: 90,
        lines: 90,
      },
    },
  },
});
