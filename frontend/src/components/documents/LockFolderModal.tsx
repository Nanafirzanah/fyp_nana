/**
 * "Lock folder" dialog. Every file in the folder and its subfolders is encrypted in the
 * browser with one password, and files added later must be locked with it too.
 * The caller does the work in onConfirm (and reports progress); it throws on failure
 * so the message can be shown here.
 */

import { useState } from "react";
import type { Folder } from "../../types";
import SecurityOptions from "./SecurityOptions";

export interface LockFolderProgress {
  done: number;
  total: number;
}

interface LockFolderModalProps {
  folder: Folder;
  onConfirm: (
    password: string,
    onProgress: (progress: LockFolderProgress) => void,
  ) => Promise<void>;
  onClose: () => void;
}

export default function LockFolderModal({
  folder,
  onConfirm,
  onClose,
}: LockFolderModalProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState<LockFolderProgress | null>(null);

  async function handleDone(password: string) {
    setBusy(true);
    setError(null);
    setProgress(null);
    try {
      await onConfirm(password, setProgress);
    } catch (err) {
      setError(
        err instanceof Error && err.message
          ? err.message.replace(/^\d{3}:\s*/, "")
          : "Could not lock the folder. Try again.",
      );
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div
        className="absolute inset-0 bg-black/40 backdrop-blur-sm"
        onClick={busy ? undefined : onClose}
        aria-hidden="true"
      />
      <div
        className="relative z-10 w-full max-w-md bg-white rounded-2xl border border-slate-200 shadow-xl p-6"
        role="dialog"
        aria-modal="true"
        aria-labelledby="upload-options-title"
      >
        <SecurityOptions
          onDone={handleDone}
          onBack={onClose}
          backLabel="Cancel"
          doneLabel={busy ? "Locking..." : "Lock folder"}
          disabled={busy}
          intro={
            <div className="mb-4 rounded-lg bg-slate-50 px-3 py-2">
              <p className="text-xs text-slate-500">Folder to lock</p>
              <p className="text-sm font-medium text-slate-800 break-all">
                {folder.name}
              </p>
              <p className="mt-1 text-xs text-slate-500">
                Every file in this folder and its subfolders is encrypted in your
                browser with this password. Files added later must be locked with
                the same password. Only you or an administrator can rename, move
                or delete a locked folder.
              </p>
              {progress && (
                <p className="mt-2 text-xs font-medium text-blue-700" role="status">
                  {progress.total === 0
                    ? "Locking the folder..."
                    : `Encrypting file ${Math.min(progress.done + 1, progress.total)} of ${progress.total}...`}
                </p>
              )}
              {error && (
                <p className="mt-2 text-xs text-red-600" role="alert">
                  {error}
                </p>
              )}
            </div>
          }
        />
      </div>
    </div>
  );
}
