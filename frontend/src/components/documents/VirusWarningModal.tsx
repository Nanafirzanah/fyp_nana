/**
 * Shown when ClamAV finds a virus in an unlocked file that the user wants to
 * download or view. The user decides: cancel, or continue anyway.
 */

import { ShieldAlert } from "lucide-react";

interface VirusWarningModalProps {
  fileName: string;
  signature: string;
  purpose: "download" | "view";
  onContinue: () => void;
  onCancel: () => void;
}

export default function VirusWarningModal({
  fileName,
  signature,
  purpose,
  onContinue,
  onCancel,
}: VirusWarningModalProps) {
  const verb = purpose === "download" ? "download" : "open";

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div
        className="absolute inset-0 bg-black/40 backdrop-blur-sm"
        onClick={onCancel}
        aria-hidden="true"
      />

      <div
        className="relative z-10 w-full max-w-sm bg-white rounded-xl border border-slate-200 shadow-xl p-6"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="virus-warning-title"
        onKeyDown={(e) => {
          if (e.key === "Escape") onCancel();
        }}
      >
        <div className="w-10 h-10 rounded-full bg-red-100 flex items-center justify-center mb-4">
          <ShieldAlert size={20} className="text-red-600" aria-hidden="true" />
        </div>

        <h2
          id="virus-warning-title"
          className="text-base font-semibold text-slate-900 mb-1"
        >
          Virus found
        </h2>

        <p className="text-sm text-slate-500 mb-3 leading-relaxed">
          The virus scanner found{" "}
          <span className="font-medium text-slate-700">{signature}</span> in{" "}
          <span className="font-medium text-slate-700 break-words">{fileName}</span>
          . Opening an infected file can harm your computer.
        </p>
        <p className="text-sm text-slate-600 mb-5">
          Do you still want to {verb} it?
        </p>

        <div className="flex gap-2 justify-end">
          <button
            onClick={onCancel}
            autoFocus
            className="px-4 py-2 text-sm font-medium text-white rounded-lg bg-blue-600 hover:bg-blue-700 transition-colors focus:outline-none focus:ring-2 focus:ring-blue-300"
          >
            Cancel
          </button>
          <button
            onClick={onContinue}
            className="px-4 py-2 text-sm font-medium text-red-700 border border-red-200 rounded-lg hover:bg-red-50 transition-colors focus:outline-none focus:ring-2 focus:ring-red-300"
          >
            Continue
          </button>
        </div>
      </div>
    </div>
  );
}
