// Wrangler's bundler treats .html imports as text modules (the file's
// contents become the default export as a string); the Vite test pipeline
// used by @cloudflare/vitest-plugin bundles the same way. This declares
// that shape for tsc.
declare module "*.html" {
  const content: string;
  export default content;
}
