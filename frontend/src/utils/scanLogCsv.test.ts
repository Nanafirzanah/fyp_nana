import { describe, expect, it } from "vitest";
import type { ScanLogEntry } from "../types";
import { SCAN_CSV_HEADER, scanLogsToCsv } from "./scanLogCsv";

function entry(extra: Partial<ScanLogEntry> = {}): ScanLogEntry {
  return {
    department: "management",
    scan_id: "1",
    file_id: "f1",
    file_name: "nota.txt",
    user_email: "a@x.test",
    scan_type: "upload",
    result: "clean",
    timestamp: "2026-12-02T10:15:30+00:00",
    ...extra,
  };
}

const names = new Map([["a@x.test", "Staff A"]]);
const rows = (logs: ScanLogEntry[]) => scanLogsToCsv(logs, names).trimEnd().split("\r\n");

describe("scanLogsToCsv", () => {
  it("writes a header and one line per scan, with the employee name", () => {
    const [header, line] = rows([entry()]);
    expect(header).toBe(SCAN_CSV_HEADER.join(","));
    expect(line).toContain(",Staff A,a@x.test,management,nota.txt,Upload,Yes,Clean,");
    expect(line).toMatch(/^2026-12-0\d,\d\d:\d\d:30,/);
  });

  it("says plainly whether each file was safe", () => {
    const [, clean, infected, partial] = rows([
      entry(),
      entry({ result: "infected", details: "Eicar-Test-Signature", scan_type: "download" }),
      entry({ result: "not_fully_scanned", details: "Heuristics.Encrypted.PDF" }),
    ]);
    expect(clean).toContain(",Yes,Clean,");
    expect(infected).toContain(",Download,No,Infected,Eicar-Test-Signature");
    expect(partial).toContain(",Unknown,Not fully scanned,Heuristics.Encrypted.PDF");
  });

  it("quotes commas, quotes and line breaks in file names", () => {
    const [, line] = rows([entry({ file_name: 'laporan, "akhir".pdf' })]);
    expect(line).toContain(',"laporan, ""akhir"".pdf",');
  });

  it("stops a file name from running as a spreadsheet formula", () => {
    for (const name of ["=1+1.txt", "+cmd.txt", "-2.txt", "@sum.txt"]) {
      const [, line] = rows([entry({ file_name: name })]);
      expect(line).toContain(`,'${name},`);
    }
  });

  it("uses an empty name for someone who is no longer in the employee list", () => {
    const [, line] = rows([entry({ user_email: "gone@x.test" })]);
    expect(line).toContain(",,gone@x.test,");
  });

  it("gives only the header when there are no scans", () => {
    expect(scanLogsToCsv([], names)).toBe(SCAN_CSV_HEADER.join(",") + "\r\n");
  });
});
