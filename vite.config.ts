import { defineConfig, type Plugin } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";
import path from "path";

// @ts-expect-error process is a nodejs global
const host = process.env.TAURI_DEV_HOST;

/**
 * Intercept Svelte CSS virtual modules (?svelte&type=style&lang.css) and
 * return an empty CSS module. This prevents a PostCSS crash that occurs
 * when the Svelte plugin's load hook returns undefined (CSS cache miss)
 * and Vite falls back to reading the raw .svelte file from disk.
 *
 * Safe because `css: "injected"` is set on the Svelte compiler — CSS is
 * embedded in the compiled JS and injected at runtime, so the virtual
 * CSS module is not needed for styles to work.
 *
 * We do NOT provide resolveId — we let the Svelte plugin resolve these
 * virtual IDs normally, then our `enforce: "pre"` load hook intercepts
 * the load step BEFORE the Svelte plugin's load-compiled-css handler
 * (which may return undefined on cache miss, causing the fallback crash).
 */
function svelteCssShim(): Plugin {
  const CSS_QUERY = "?svelte&type=style&lang.css";

  return {
    name: "svelte-css-shim",
    enforce: "pre",

    load: {
      order: "pre",
      handler(id) {
        if (!id.includes(CSS_QUERY)) return null;
        // Return empty CSS content. Vite infers this is a CSS module from
        // the lang.css in the URL, so we must return valid CSS syntax.
        // An empty string is valid CSS. With css: "injected", the compiled
        // JS already embeds all styles at runtime — this module is a no-op.
        return "";
      },
    },
  };
}

// https://vite.dev/config/
export default defineConfig(async () => ({
  plugins: [
    svelteCssShim(),
    svelte({
      compilerOptions: {
        // Inject CSS at runtime (embedded in compiled JS).
        // The CSS virtual module is claimed by svelteCssShim which
        // returns empty CSS, so styles come exclusively from JS injection.
        css: "injected",
      },
    }),
  ],

  resolve: {
    alias: {
      $lib: path.resolve(__dirname, "./src/lib"),
    },
  },

  clearScreen: false,

  define: {
    __APP_VERSION__: JSON.stringify(process.env.npm_package_version ?? "0.1.0"),
  },

  // Prevent Vite from scanning Rust target/ directory for HTML entries
  optimizeDeps: {
    exclude: ["src-tauri"],
    entries: ["index.html"],
  },

  server: {
    port: 1420,
    strictPort: true,
    host: host || false,
    hmr: host
      ? {
          protocol: "ws",
          host,
          port: 1421,
        }
      : undefined,
    watch: {
      ignored: ["**/src-tauri/**"],
    },
  },
}));
