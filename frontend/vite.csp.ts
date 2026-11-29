/**
 * Content-Security-Policy for the SafeFile web app.
 *
 * Why it matters here: a locked file is encrypted and decrypted in the browser, so the
 * JavaScript that runs in the page is the part that has to be trusted. A script injected
 * into the page could read the password while it is typed. This policy lets the page run
 * only its own bundled scripts (no CDN, no inline scripts, no eval) and lets it talk only
 * to the three places it needs: the SafeFile API, Amazon Cognito (login) and Amazon S3
 * (presigned download links). Everything is taken from the same environment variables
 * that the app is built with, so it follows the real API address and AWS region.
 *
 * It is written to dist/_headers (Cloudflare Pages) by a plugin in vite.config.ts and is
 * also sent by `vite preview`, so the built app can be checked locally.
 */

export interface CspEnv {
  /** VITE_API_BASE_URL, for example https://api.example.org or http://localhost:8000 */
  apiBaseUrl: string;
  /** VITE_COGNITO_USER_POOL_ID, for example ap-southeast-2_AbCdEf (the region is the prefix) */
  userPoolId: string;
}

function originOf(url: string): string {
  try {
    return new URL(url).origin;
  } catch {
    return "";
  }
}

export function regionOf(userPoolId: string): string {
  const match = userPoolId.match(/^([a-z]{2}-[a-z]+-\d)_/);
  return match ? match[1] : "ap-southeast-2";
}

export function buildCsp({ apiBaseUrl, userPoolId }: CspEnv): string {
  const region = regionOf(userPoolId);
  const api = originOf(apiBaseUrl);
  // Presigned links use the bucket's own address, with or without the region in it
  // (the real ones look like https://<bucket>.s3.amazonaws.com/...).
  const s3 = [`https://*.s3.amazonaws.com`, `https://*.s3.${region}.amazonaws.com`];
  const cognito = `https://cognito-idp.${region}.amazonaws.com`;

  const directives: Record<string, string[]> = {
    "default-src": ["'self'"],
    // Only the bundled scripts. No inline scripts, no eval, no other sites.
    "script-src": ["'self'"],
    // React sets style attributes, so inline styles stay allowed; scripts are what matter.
    "style-src": ["'self'", "'unsafe-inline'"],
    "img-src": ["'self'", "data:", "blob:", ...s3],
    "font-src": ["'self'", "data:"],
    "connect-src": ["'self'", ...(api ? [api] : []), cognito, ...s3],
    // The PDF preview is an iframe on a presigned S3 link or on a blob: URL.
    "frame-src": ["blob:", ...s3],
    // blob: so the browser's own PDF viewer can open a decrypted PDF.
    "object-src": ["blob:"],
    "base-uri": ["'self'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
  };

  return Object.entries(directives)
    .map(([name, values]) => `${name} ${values.join(" ")}`)
    .join("; ");
}

/** The headers sent with every page. */
export function securityHeaders(env: CspEnv): Record<string, string> {
  return {
    "Content-Security-Policy": buildCsp(env),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
  };
}

/** The same headers in the Cloudflare Pages `_headers` file format. */
export function toHeadersFile(env: CspEnv): string {
  const lines = Object.entries(securityHeaders(env)).map(
    ([name, value]) => `  ${name}: ${value}`,
  );
  return `/*\n${lines.join("\n")}\n`;
}
