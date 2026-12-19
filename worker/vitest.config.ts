import { cloudflareTest } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

// vitest-pool-workers >= 0.23 (vitest 4 era) uses a Vite plugin instead of
// the old defineWorkersConfig()/poolOptions shape. The package was renamed
// to @cloudflare/vitest-plugin in early 2027-era releases; this project
// starts on the new name.
export default defineConfig({
  test: {},
  plugins: [
    cloudflareTest({
      wrangler: { configPath: "./wrangler.jsonc" },
    }),
  ],
});
