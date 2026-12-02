/**
 * Turns scan log entries into a CSV file an administrator can open in Excel.
 *
 * File names are chosen by users, so a cell that starts with = + - or @ is prefixed
 * with an apostrophe: otherwise Excel would run it as a formula ("CSV injection").
 */

import type { ScanLogEntry } from "../types";

const RESULT_TEXT: Record<string, { safe: string; result: string }> = {
  clean: { safe: "Yes", result: "Clean" },
  infected: { safe: "No", result: "Infected" },
  // A file with its own password cannot be inspected, so it is neither.
  not_fully_scanned: { safe: "Unknown", result: "Not fully scanned" },
};

const TYPE_TEXT: Record<string, string> = {
  upload: "Upload",
  download: "Download",
  view: "View",
  lock: "Lock file",
};

export const SCAN_CSV_HEADER = [
  "Date",
  "Time",
  "Employee",
  "Email",
  "Department",
  "File name",
  "Scan type",
  "Safe?",
  "Result",
  "Virus / detail",
];

function cell(value: string): string {
  const safe = /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
  return /[",\n\r]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
}

const two = (n: number) => String(n).padStart(2, "0");

/** Local date and time of the computer that downloads the file. */
function dateAndTime(iso: string): [string, string] {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return [iso, ""];
  return [
    `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`,
    `${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`,
  ];
}

export function scanLogsToCsv(
  logs: ScanLogEntry[],
  nameByEmail: Map<string, string>,
): string {
  const rows = logs.map((log) => {
    const [date, time] = dateAndTime(log.timestamp);
    const outcome = RESULT_TEXT[log.result] ?? { safe: "Unknown", result: log.result };
    return [
      date,
      time,
      nameByEmail.get(log.user_email) ?? "",
      log.user_email,
      log.department,
      log.file_name,
      TYPE_TEXT[log.scan_type] ?? log.scan_type,
      outcome.safe,
      outcome.result,
      log.details ?? "",
    ]
      .map(cell)
      .join(",");
  });
  return [SCAN_CSV_HEADER.join(","), ...rows].join("\r\n") + "\r\n";
}
