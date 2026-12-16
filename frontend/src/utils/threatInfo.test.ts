import { describe, expect, it } from "vitest";
import { describeThreat } from "./threatInfo";

describe("describeThreat", () => {
  it("reads the category from a ClamAV name", () => {
    expect(describeThreat("Win.Ransomware.Locky-12").type).toBe("Ransomware");
    expect(describeThreat("Doc.Downloader.Emotet-1").type).toBe("Downloader");
    expect(describeThreat("Heuristics.Phishing.Email.SpoofedDomain").type).toBe(
      "Phishing",
    );
  });

  it("says the EICAR test file is harmless", () => {
    expect(describeThreat("Eicar-Test-Signature").type).toBe(
      "Antivirus test file",
    );
  });

  it("labels SafeFile's demo signatures as a simulation", () => {
    expect(describeThreat("SafeFile.Ransomware.Demo.UNOFFICIAL").type).toBe(
      "Ransomware (demo simulation, not real malware)",
    );
  });

  it("falls back to a general description", () => {
    expect(describeThreat("Win.Malware.Agent-1").type).toBe("Malware");
    expect(describeThreat("constructor").type).toBe("Malware");
  });
});
