/**
 * Shown when ClamAV finds a virus:
 *  - on download or view of an unlocked file, where the user may cancel or
 *    continue anyway;
 *  - on upload, where the server has already refused the files, so the popup
 *    only informs.
 * Layout follows the "Antivirus Notification" prototype in the PSM report.
 */

import { useState } from "react";
import { describeThreat } from "../../utils/threatInfo";

export interface Threat {
  fileName: string;
  signature: string;
}

type VirusWarningModalProps = {
  /** One entry per infected file; ClamAV reports one threat for each. */
  threats: Threat[];
  onCancel: () => void;
} & (
  | { purpose: "download" | "view"; onContinue: () => void }
  | { purpose: "upload"; onContinue?: never }
);

export default function VirusWarningModal({
  threats,
  purpose,
  onContinue,
  onCancel,
}: VirusWarningModalProps) {
  const [showDetails, setShowDetails] = useState(false);
  const count = threats.length;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div
        className="absolute inset-0 bg-black/60 backdrop-blur-sm"
        onClick={onCancel}
        aria-hidden="true"
      />

      <div
        className="relative z-10 w-full max-w-md max-h-full overflow-y-auto rounded-3xl bg-slate-200 px-8 py-8 text-center shadow-2xl"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="virus-warning-title"
        aria-describedby="virus-warning-count"
        onKeyDown={(e) => {
          if (e.key === "Escape") onCancel();
        }}
      >
        <p className="text-sm font-bold tracking-wide text-slate-900">
          ANTIVIRUS NOTIFICATION
        </p>

        <svg
          viewBox="0 0 100 90"
          className="mx-auto mt-6 h-32 w-36"
          aria-hidden="true"
        >
          <path
            d="M50 6 L94 83 H6 Z"
            fill="#d7191c"
            stroke="#d7191c"
            strokeWidth="10"
            strokeLinejoin="round"
          />
          <path
            d="M50 11 L89 80 H11 Z"
            fill="none"
            stroke="#fff"
            strokeWidth="2.5"
            strokeLinejoin="round"
          />
          <path d="M45 33 a5 5 0 0 1 10 0 l-2 25 a3 3 0 0 1 -6 0 Z" fill="#fff" />
          <circle cx="50" cy="69" r="5.5" fill="#fff" />
        </svg>

        <h2
          id="virus-warning-title"
          className="mt-3 text-4xl font-extrabold text-slate-900"
        >
          WARNING !
        </h2>
        <p id="virus-warning-count" className="mt-1 text-lg text-orange-500">
          {count} {count === 1 ? "Virus" : "Viruses"} Detected !
        </p>
        {purpose === "upload" && (
          <p className="text-sm font-medium text-slate-700">
            {count === 1 ? "The file was" : "These files were"} not uploaded.
          </p>
        )}
        <button
          type="button"
          onClick={() => setShowDetails((v) => !v)}
          aria-expanded={showDetails}
          className="text-base text-blue-700 underline hover:text-blue-900"
        >
          details...
        </button>

        {showDetails &&
          threats.map(({ fileName, signature }) => {
            const threat = describeThreat(signature);
            return (
              <dl
                key={fileName}
                className="mt-3 rounded-lg bg-white px-4 py-3 text-left text-sm text-slate-700"
              >
                {[
                  ["File", fileName],
                  ["Threat", signature],
                  ["Type", threat.type],
                  ["What it can do", threat.impact],
                  ["What to do", threat.advice],
                ].map(([label, value]) => (
                  <div key={label} className="mt-2 first:mt-0">
                    <dt className="font-semibold">{label}</dt>
                    <dd className="break-words">{value}</dd>
                  </div>
                ))}
              </dl>
            );
          })}

        <div className="mt-8 flex justify-center gap-6">
          {purpose !== "upload" && (
            <button
              onClick={onContinue}
              className="w-32 rounded-2xl bg-blue-500 px-3 py-2 text-sm font-medium leading-tight text-white hover:bg-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-300"
            >
              {purpose === "download" ? "Continue Download" : "Continue Viewing"}
            </button>
          )}
          <button
            onClick={onCancel}
            autoFocus
            className="w-32 rounded-2xl bg-red-600 px-3 py-2 text-sm font-medium text-white hover:bg-red-700 focus:outline-none focus:ring-2 focus:ring-red-300"
          >
            {purpose === "upload" ? "Close" : "Cancel"}
          </button>
        </div>
      </div>
    </div>
  );
}
