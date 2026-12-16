/**
 * Turns the stages of an upload into one percentage.
 *
 * Sending bytes is measured by the browser. Scanning, encrypting and saving
 * report no progress (clamd only answers once, at the end), so those parts are
 * an estimate that creeps forward and stays below the next stage until the real
 * answer arrives.
 */

export type UploadStage =
  | "waiting"
  | "sending"
  | "scanning"
  | "encrypting"
  | "uploading"
  | "saving"
  | "done"
  | "failed";

export interface FileProgress {
  name: string;
  stage: UploadStage;
  /** Fraction of the request body sent, for "sending" and "uploading". */
  sent: number;
  /** When the current stage started (ms). */
  since: number;
}

type ActiveStage = Exclude<UploadStage, "waiting" | "done" | "failed">;

// [start, end] of each stage, in percent of one file.
const NORMAL: Partial<Record<ActiveStage, [number, number]>> = {
  sending: [0, 50],
  scanning: [50, 95],
};
const LOCKED: Partial<Record<ActiveStage, [number, number]>> = {
  sending: [0, 30],
  scanning: [30, 55],
  encrypting: [55, 65],
  uploading: [65, 90],
  saving: [90, 99],
};

const CREEP_MS = 2000;

export function isFinished(file: FileProgress): boolean {
  return file.stage === "done" || file.stage === "failed";
}

export function moveFile(
  files: FileProgress[],
  index: number,
  stage: UploadStage,
  sent: number,
  now: number,
): FileProgress[] {
  return files.map((file, i) =>
    i === index
      ? { ...file, stage, sent, since: file.stage === stage ? file.since : now }
      : file,
  );
}

export function filePercent(
  file: FileProgress,
  locked: boolean,
  now: number,
): number {
  if (isFinished(file)) return 100;
  if (file.stage === "waiting") return 0;
  const range = (locked ? LOCKED : NORMAL)[file.stage as ActiveStage];
  if (!range) return 0;
  const [start, end] = range;
  const measured = file.stage === "sending" || file.stage === "uploading";
  const fraction = measured
    ? Math.min(Math.max(file.sent, 0), 1)
    : 1 - Math.exp(-Math.max(now - file.since, 0) / CREEP_MS);
  return start + (end - start) * fraction;
}

/** Average over all files; 100 only once every file has finished. */
export function overallPercent(
  files: FileProgress[],
  locked: boolean,
  now: number,
): number {
  if (files.length === 0) return 0;
  const sum = files.reduce((total, f) => total + filePercent(f, locked, now), 0);
  const percent = Math.floor(sum / files.length);
  return files.every(isFinished) ? 100 : Math.min(percent, 99);
}

export function stageLabel(stage: UploadStage, locked: boolean): string {
  switch (stage) {
    case "sending":
      return "Sending the file";
    case "scanning":
      return locked ? "Scanning for viruses" : "Scanning for viruses and saving";
    case "encrypting":
      return "Encrypting in your browser";
    case "uploading":
      return "Uploading the encrypted file";
    case "saving":
      return "Saving";
    default:
      return "Preparing";
  }
}
