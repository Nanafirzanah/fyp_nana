import { describe, expect, it } from "vitest";
import { buildCsp, regionOf, toHeadersFile } from "./vite.csp";

const env = {
  apiBaseUrl: "https://api.example.org/",
  userPoolId: "ap-southeast-2_AbCdEf123",
};

describe("buildCsp", () => {
  const csp = buildCsp(env);
  const directive = (name: string) =>
    csp.split("; ").find((d) => d.startsWith(`${name} `)) ?? "";

  it("lets the page run only its own scripts: no inline, no eval, no other sites", () => {
    expect(directive("script-src")).toBe("script-src 'self'");
    expect(csp).not.toContain("unsafe-eval");
    expect(directive("script-src")).not.toContain("unsafe-inline");
    expect(directive("default-src")).toBe("default-src 'self'");
  });

  it("allows connections only to the API, Cognito and S3 of the app's region", () => {
    expect(directive("connect-src")).toBe(
      "connect-src 'self' https://api.example.org https://cognito-idp.ap-southeast-2.amazonaws.com https://*.s3.amazonaws.com https://*.s3.ap-southeast-2.amazonaws.com",
    );
  });

  it("keeps the preview working: blob: and S3 frames, blob: and S3 images", () => {
    expect(directive("frame-src")).toBe(
      "frame-src blob: https://*.s3.amazonaws.com https://*.s3.ap-southeast-2.amazonaws.com",
    );
    expect(directive("img-src")).toContain("blob:");
    // the real presigned links have no region in the host name
    expect(directive("img-src")).toContain("https://*.s3.amazonaws.com");
    expect(directive("img-src")).toContain("https://*.s3.ap-southeast-2.amazonaws.com");
  });

  it("cannot be framed, and blocks plugins and base tag tricks", () => {
    expect(directive("frame-ancestors")).toBe("frame-ancestors 'none'");
    expect(directive("base-uri")).toBe("base-uri 'self'");
    expect(directive("object-src")).toBe("object-src blob:");
  });

  it("follows the region of the user pool and a local API address", () => {
    const local = buildCsp({
      apiBaseUrl: "http://localhost:8000",
      userPoolId: "eu-west-1_Xyz",
    });
    expect(local).toContain("http://localhost:8000");
    expect(local).toContain("cognito-idp.eu-west-1.amazonaws.com");
    expect(local).not.toContain("ap-southeast-2");
  });

  it("falls back to the default region when the pool id is missing", () => {
    expect(regionOf("")).toBe("ap-southeast-2");
  });
});

describe("toHeadersFile", () => {
  it("writes the Cloudflare Pages format for every path", () => {
    const file = toHeadersFile(env);
    expect(file.startsWith("/*\n  Content-Security-Policy: default-src 'self'")).toBe(true);
    expect(file).toContain("\n  X-Content-Type-Options: nosniff\n");
    expect(file).toContain("\n  Referrer-Policy: no-referrer\n");
  });
});
