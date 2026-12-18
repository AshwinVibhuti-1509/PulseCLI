import { defineConfig } from "@playwright/test";
export default defineConfig({
  testMatch: "**/*.spec.ts",
  workers: 1,
  timeout: 60000,
  use: {
    actionTimeout: 6000,
    baseURL: "http://127.0.0.1:4282",
    launchOptions: {
      args: ["--no-proxy-server"],
      executablePath: process.env.CHROME_PATH,
    },
    acceptDownloads: true,
  },
  webServer: {
    command:
      "npm run preview -- --host 127.0.0.1 --port 4282 --strictPort" +
      (process.env.STUDIO_BASELINE === "1" ? " --outDir ../rc1/dist" : ""),
    url: "http://127.0.0.1:4282",
    reuseExistingServer: false,
  },
});
