/**
 * Shown after files or a folder are picked, before anything is uploaded.
 * Steps, as in the SafeFile prototype:
 *   1. "File or Folder Upload": what will be uploaded, a "Lock Files" tick, Upload.
 *   2. "Security Options": the lock password (only when Lock Files is ticked).
 *   2b. When Lock Files is NOT ticked, a warning asks the user to confirm
 *       that the files really should be uploaded without protection
 *       (supervisor feedback, Demo 1).
 * Locked files are encrypted in the browser; the password never leaves it.
 */

import { useState } from "react";
import {
  ShieldAlert,
  UploadCloud,
  FileText,
  FileSpreadsheet,
  FileImage,
  Presentation,
  File as FileIcon,
  Folder as FolderIcon,
} from "lucide-react";
import { MAX_LOCKED_FILE_BYTES } from "../../crypto/lockCrypto";
import SecurityOptions from "./SecurityOptions";
import {
  displayPath,
  getExtension,
  singleTopFolder,
  type UploadItem,
} from "../../utils/uploadItems";

interface UploadOptionsModalProps {
  items: UploadItem[];
  /** password is null for a normal (unlocked) upload */
  onConfirm: (password: string | null) => void;
  onClose: () => void;
  /** Set when uploading into a locked folder: files must be locked with the folder password. */
  lockedFolderName?: string;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(0)}KB`;
  return `${(bytes / 1048576).toFixed(1)}MB`;
}

function typeLabel(filename: string): string {
  const ext = getExtension(filename);
  switch (ext) {
    case ".pdf":
      return "PDF Document";
    case ".doc":
    case ".docx":
      return "Microsoft Word Document";
    case ".xls":
    case ".xlsx":
      return "Microsoft Excel Document";
    case ".csv":
      return "CSV Spreadsheet";
    case ".pptx":
      return "Microsoft PowerPoint Presentation";
    case ".png":
    case ".jpg":
    case ".jpeg":
      return "Image";
    case ".txt":
      return "Text Document";
    default:
      return "File";
  }
}

function BigIcon({ filename, isFolder }: { filename: string; isFolder: boolean }) {
  if (isFolder) {
    return <FolderIcon size={64} strokeWidth={1.5} className="text-blue-500" />;
  }
  switch (getExtension(filename)) {
    case ".xls":
    case ".xlsx":
    case ".csv":
      return (
        <FileSpreadsheet size={64} strokeWidth={1.5} className="text-green-600" />
      );
    case ".png":
    case ".jpg":
    case ".jpeg":
      return <FileImage size={64} strokeWidth={1.5} className="text-purple-500" />;
    case ".pptx":
      return (
        <Presentation size={64} strokeWidth={1.5} className="text-orange-500" />
      );
    case ".pdf":
      return <FileText size={64} strokeWidth={1.5} className="text-red-500" />;
    case ".doc":
    case ".docx":
    case ".txt":
      return <FileText size={64} strokeWidth={1.5} className="text-blue-500" />;
    default:
      return <FileIcon size={64} strokeWidth={1.5} className="text-slate-500" />;
  }
}

export default function UploadOptionsModal({
  items,
  onConfirm,
  onClose,
  lockedFolderName,
}: UploadOptionsModalProps) {
  const [step, setStep] = useState<"options" | "confirm-unlocked" | "security">(
    "options",
  );
  const inLockedFolder = lockedFolderName !== undefined;
  const [lockChosen, setLockEnabled] = useState(false);
  // A locked folder only takes locked files, so the tick cannot be removed.
  const lockEnabled = inLockedFolder || lockChosen;

  const topFolder = singleTopFolder(items);
  const totalBytes = items.reduce((sum, i) => sum + i.file.size, 0);
  const tooLarge = items.filter((i) => i.file.size > MAX_LOCKED_FILE_BYTES);
  const limitMb = MAX_LOCKED_FILE_BYTES / (1024 * 1024);
  const single = items.length === 1 && !topFolder ? items[0] : null;

  const tooLargeProblem =
    lockEnabled && tooLarge.length > 0
      ? `Locked files are limited to ${limitMb}MB. Too large: ${tooLarge
          .map((i) => displayPath(i))
          .join(", ")}`
      : null;

  function handleUpload() {
    if (!lockEnabled) {
      // Do not upload yet: make the user confirm that the files stay unprotected.
      setStep("confirm-unlocked");
    } else if (!tooLargeProblem) {
      setStep("security");
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div
        className="absolute inset-0 bg-black/40 backdrop-blur-sm"
        onClick={onClose}
        aria-hidden="true"
      />
      <div
        className="relative z-10 w-full max-w-md bg-white rounded-2xl border border-slate-200 shadow-xl p-6"
        role="dialog"
        aria-modal="true"
        aria-labelledby="upload-options-title"
      >
        {step === "options" ? (
          <>
            <h2
              id="upload-options-title"
              className="flex items-center gap-2 text-base font-semibold text-slate-900 mb-4"
            >
              <UploadCloud size={18} aria-hidden="true" />
              File or Folder Upload
            </h2>

            <div className="flex flex-col items-center text-center mb-5">
              <BigIcon
                filename={single?.file.name ?? ""}
                isFolder={topFolder !== null}
              />
              <p className="mt-3 text-sm font-medium text-slate-800 break-all">
                {topFolder ?? single?.file.name ?? `${items.length} files`}
              </p>
              <p className="text-xs text-slate-500">
                {single
                  ? `${formatBytes(single.file.size)}, ${typeLabel(single.file.name)}`
                  : `${items.length} ${items.length === 1 ? "file" : "files"}, ${formatBytes(totalBytes)}`}
              </p>
              {!single && (
                <ul className="mt-3 w-full max-h-24 overflow-y-auto rounded-lg bg-slate-50 px-3 py-2 text-left text-xs text-slate-500">
                  {items.map((i) => (
                    <li key={displayPath(i)} className="truncate">
                      {displayPath(i)}
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <label className="flex items-start gap-2 mb-1 cursor-pointer">
              <input
                type="checkbox"
                checked={lockEnabled}
                disabled={inLockedFolder}
                onChange={(e) => setLockEnabled(e.target.checked)}
                className="mt-0.5 w-4 h-4 rounded border-slate-300 text-blue-600 focus:ring-blue-300"
              />
              <span>
                <span className="block text-sm font-medium text-slate-800">
                  Lock Files
                </span>
                <span className="block text-xs text-slate-500">
                  {inLockedFolder
                    ? `"${lockedFolderName}" is a locked folder: files must be locked with the folder password.`
                    : "File will be protected and encrypted before upload in cloud."}
                </span>
              </span>
            </label>

            {tooLargeProblem && (
              <p className="mt-2 text-xs text-red-600" role="alert">
                {tooLargeProblem}
              </p>
            )}

            <button
              onClick={handleUpload}
              disabled={lockEnabled && !!tooLargeProblem}
              className="mt-5 w-full rounded-lg bg-blue-500 px-4 py-2.5 text-sm font-semibold text-white hover:bg-blue-600 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
            >
              {lockEnabled ? "Next" : "Upload"}
            </button>
            <button
              onClick={onClose}
              className="mt-2 w-full rounded-lg px-4 py-2 text-sm font-medium text-slate-500 hover:bg-slate-100"
            >
              Cancel
            </button>
          </>
        ) : step === "confirm-unlocked" ? (
          <>
            <h2
              id="upload-options-title"
              className="flex items-center gap-2 text-base font-semibold text-slate-900 mb-3"
            >
              <ShieldAlert
                size={20}
                className="text-amber-500"
                aria-hidden="true"
              />
              Upload without locking?
            </h2>
            <p className="text-sm text-slate-700">
              {items.length === 1
                ? "This file will not be protected."
                : `These ${items.length} files will not be protected.`}{" "}
              Files that are not locked are stored as they are, so anyone in
              your department, and anyone with access to the cloud storage, can
              read them.
            </p>
            <p className="mt-2 text-sm text-slate-700">
              Locked files are encrypted in your browser before upload and need
              your password to open.
            </p>
            <p className="mt-2 text-sm font-medium text-slate-800">
              Are you sure you do not want to lock{" "}
              {items.length === 1 ? "this file" : "these files"}?
            </p>

            <button
              onClick={() => {
                setLockEnabled(true);
                setStep("options");
              }}
              className="mt-5 w-full rounded-lg bg-blue-500 px-4 py-2.5 text-sm font-semibold text-white hover:bg-blue-600 transition-colors"
            >
              Lock {items.length === 1 ? "the file" : "the files"}
            </button>
            <button
              onClick={() => onConfirm(null)}
              className="mt-2 w-full rounded-lg border border-slate-300 px-4 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50 transition-colors"
            >
              Upload without lock
            </button>
            <button
              onClick={onClose}
              className="mt-2 w-full rounded-lg px-4 py-2 text-sm font-medium text-slate-500 hover:bg-slate-100"
            >
              Cancel
            </button>
          </>
        ) : (
          <SecurityOptions
            onDone={(password) => onConfirm(password)}
            onBack={() => setStep("options")}
            intro={
              inLockedFolder ? (
                <p className="mb-4 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600">
                  Enter the password of the folder &quot;{lockedFolderName}&quot;. It
                  must be the same password as the other files in it.
                </p>
              ) : undefined
            }
          />
        )}
      </div>
    </div>
  );
}
