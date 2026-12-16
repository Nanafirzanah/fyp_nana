/** Percentage ring shown while files are scanned and uploaded. */

import { useEffect, useRef, useState } from "react";
import {
  isFinished,
  overallPercent,
  stageLabel,
  type FileProgress,
} from "../../utils/uploadProgress";

interface UploadProgressDialogProps {
  files: FileProgress[];
  locked: boolean;
}

const RADIUS = 42;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;

export default function UploadProgressDialog({
  files,
  locked,
}: UploadProgressDialogProps) {
  const [shown, setShown] = useState(0);
  const latest = useRef({ files, locked });

  useEffect(() => {
    latest.current = { files, locked };
  }, [files, locked]);

  // Count towards the real figure so small files do not jump straight to 100.
  useEffect(() => {
    const timer = setInterval(() => {
      const { files, locked } = latest.current;
      const target = overallPercent(files, locked, Date.now());
      setShown((value) =>
        value < target
          ? value + Math.max(1, Math.ceil((target - value) / 6))
          : value,
      );
    }, 50);
    return () => clearInterval(timer);
  }, []);

  const finished = files.filter(isFinished).length;
  const failed = files.filter((f) => f.stage === "failed").length;
  const active = files.find((f) => !isFinished(f) && f.stage !== "waiting");
  const complete = shown >= 100;

  let title = active ? stageLabel(active.stage, locked) : "Preparing";
  let detail = active?.name;
  let ringColour = "text-blue-400";
  if (complete && failed === 0) {
    // Not "scan passed": a file with its own password is only partly scanned.
    title = "Upload complete.";
    detail = undefined;
    ringColour = "text-green-400";
  } else if (complete) {
    title = `${failed} of ${files.length} not uploaded`;
    detail = undefined;
    ringColour = "text-red-400";
  }

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4">
      <div
        className="absolute inset-0 bg-black/50 backdrop-blur-sm"
        aria-hidden="true"
      />
      <div
        className="relative z-10 w-full max-w-xs rounded-xl bg-slate-800 px-6 py-8 text-center shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="upload-progress-title"
      >
        <div
          className="relative mx-auto mb-4 h-28 w-28"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={shown}
          aria-labelledby="upload-progress-title"
        >
          <svg viewBox="0 0 100 100" className="h-full w-full -rotate-90">
            <circle
              cx="50"
              cy="50"
              r={RADIUS}
              fill="none"
              strokeWidth="8"
              stroke="currentColor"
              className="text-slate-600"
            />
            <circle
              cx="50"
              cy="50"
              r={RADIUS}
              fill="none"
              strokeWidth="8"
              strokeLinecap="round"
              stroke="currentColor"
              strokeDasharray={CIRCUMFERENCE}
              strokeDashoffset={CIRCUMFERENCE * (1 - shown / 100)}
              className={ringColour}
            />
          </svg>
          <span className="absolute inset-0 flex items-center justify-center text-2xl font-bold tabular-nums text-white">
            {shown}%
          </span>
        </div>
        <p id="upload-progress-title" className="text-sm font-medium text-white">
          {title}
        </p>
        {detail && (
          <p className="mt-1 break-all text-xs text-slate-300">{detail}</p>
        )}
        {files.length > 1 && (
          <p className="mt-2 text-xs text-slate-400">
            {finished} of {files.length} files finished
          </p>
        )}
      </div>
    </div>
  );
}
