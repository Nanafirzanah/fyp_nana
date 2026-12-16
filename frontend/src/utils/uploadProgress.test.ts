import { describe, expect, it } from "vitest";
import {
  filePercent,
  moveFile,
  overallPercent,
  type FileProgress,
  type UploadStage,
} from "./uploadProgress";

const file = (stage: UploadStage, sent = 0): FileProgress => ({
  name: "a.txt",
  stage,
  sent,
  since: 0,
});

describe("upload progress", () => {
  it("follows the bytes sent while sending", () => {
    expect(filePercent(file("sending", 0.5), false, 0)).toBe(25);
    expect(filePercent(file("uploading", 1), true, 0)).toBe(90);
  });

  it("creeps while scanning but never reaches the end of the stage", () => {
    const early = filePercent(file("scanning"), false, 500);
    const late = filePercent(file("scanning"), false, 60_000);
    expect(early).toBeGreaterThan(50);
    expect(late).toBeGreaterThan(early);
    expect(late).toBeLessThanOrEqual(95);
  });

  it("shows 100 only when every file has finished", () => {
    expect(overallPercent([file("done"), file("saving")], true, 1e9)).toBe(99);
    expect(overallPercent([file("done"), file("failed")], true, 0)).toBe(100);
    expect(overallPercent([file("done"), file("waiting")], false, 0)).toBe(50);
  });

  it("keeps the start time while the stage does not change", () => {
    const first = moveFile([file("waiting")], 0, "scanning", 1, 10);
    const again = moveFile(first, 0, "scanning", 1, 99);
    expect(again[0].since).toBe(10);
  });
});
