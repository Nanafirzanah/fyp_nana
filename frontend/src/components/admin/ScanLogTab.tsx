import { useEffect, useMemo, useState } from "react";
import { Download, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import type { Employee, ScanLogEntry } from "../../types";
import Skeleton from "../ui/Skeleton";
import { getScanLog } from "../../api/adminApi";
import { saveBlob } from "../../utils/saveBlob";
import { scanLogsToCsv } from "../../utils/scanLogCsv";

// The most entries the server returns in one request.
const EXPORT_LIMIT = 1000;

const RESULTS = [
  { value: "", label: "All Results" },
  { value: "clean", label: "Clean" },
  { value: "infected", label: "Infected" },
  { value: "not_fully_scanned", label: "Not fully scanned" },
] as const;

const RESULT_LABELS: Record<string, string> = Object.fromEntries(
  RESULTS.filter((r) => r.value).map((r) => [r.value, r.label]),
);

const RESULT_COLORS: Record<string, string> = {
  clean: "bg-green-100 text-green-700",
  infected: "bg-red-100 text-red-700",
  not_fully_scanned: "bg-amber-100 text-amber-700",
};

const TYPE_LABELS: Record<string, string> = {
  upload: "Upload",
  download: "Download",
  view: "View",
  lock: "Lock file",
};

interface ScanLogTabProps {
  idToken: string;
  employees: Employee[];
}

function ResultBadge({ result }: { result: string }) {
  return (
    <span
      className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${
        RESULT_COLORS[result] ?? "bg-slate-100 text-slate-600"
      }`}
    >
      {RESULT_LABELS[result] ?? result}
    </span>
  );
}

function formatTime(iso: string): string {
  return new Date(iso).toLocaleString("en-MY", {
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}

export default function ScanLogTab({ idToken, employees }: ScanLogTabProps) {
  const [logs, setLogs] = useState<ScanLogEntry[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [department, setDepartment] = useState("");
  const [result, setResult] = useState("");
  const [isExporting, setIsExporting] = useState(false);

  const departments = useMemo(
    () => Array.from(new Set(employees.map((e) => e.department))).sort(),
    [employees],
  );

  const nameByEmail = useMemo(() => {
    const map = new Map<string, string>();
    employees.forEach((e) => map.set(e.email, e.name));
    return map;
  }, [employees]);

  async function loadLogs() {
    setIsLoading(true);
    setLoadError(null);
    try {
      const data = await getScanLog(idToken, {
        department: department || undefined,
        result: result || undefined,
      });
      setLogs(data.logs);
    } catch (err) {
      setLoadError(
        err instanceof Error ? err.message : "Failed to load scan log",
      );
    } finally {
      setIsLoading(false);
    }
  }

  // Downloads what the filters select (up to EXPORT_LIMIT entries), not just what is shown.
  async function downloadCsv() {
    setIsExporting(true);
    try {
      const data = await getScanLog(idToken, {
        department: department || undefined,
        result: result || undefined,
        limit: EXPORT_LIMIT,
      });
      if (data.logs.length === 0) {
        toast.info("There are no scan log entries to download.");
        return;
      }
      // The BOM makes Excel read the file as UTF-8.
      const csv = "﻿" + scanLogsToCsv(data.logs, nameByEmail);
      const today = new Date().toISOString().slice(0, 10);
      saveBlob(
        new Blob([csv], { type: "text/csv;charset=utf-8" }),
        `safefile-scan-log-${today}.csv`,
      );
      toast.success(
        data.logs.length >= EXPORT_LIMIT
          ? `Scan log downloaded (only the newest ${EXPORT_LIMIT} entries).`
          : `Scan log downloaded: ${data.logs.length} entries.`,
      );
    } catch (err) {
      console.error(err);
      toast.error("Could not download the scan log. Try again.");
    } finally {
      setIsExporting(false);
    }
  }

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    loadLogs();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idToken, department, result]);

  return (
    <section className="rounded-lg border border-slate-200 bg-white shadow-sm">
      <div className="flex flex-col gap-3 border-b border-slate-100 px-4 py-4 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between sm:px-6">
        <h2 className="text-base font-semibold text-slate-800">Scan Log</h2>
        <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center">
          <select
            value={department}
            onChange={(e) => setDepartment(e.target.value)}
            className="w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm focus:border-slate-500 focus:outline-none focus:ring-1 focus:ring-slate-500 sm:w-auto"
          >
            <option value="">All Departments</option>
            {departments.map((d) => (
              <option key={d} value={d}>
                {d.replace(/\b\w/g, (c) => c.toUpperCase())}
              </option>
            ))}
          </select>
          <select
            value={result}
            onChange={(e) => setResult(e.target.value)}
            className="w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm focus:border-slate-500 focus:outline-none focus:ring-1 focus:ring-slate-500 sm:w-auto"
          >
            {RESULTS.map((r) => (
              <option key={r.value} value={r.value}>
                {r.label}
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={loadLogs}
            disabled={isLoading}
            className="flex w-full items-center justify-center gap-1.5 rounded-md border border-slate-200 px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-50 disabled:opacity-50 sm:w-auto"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${isLoading ? "animate-spin" : ""}`}
            />
            Refresh
          </button>
          <button
            type="button"
            onClick={downloadCsv}
            disabled={isExporting}
            className="flex w-full items-center justify-center gap-1.5 rounded-md bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50 sm:w-auto"
          >
            <Download className="h-3.5 w-3.5" />
            {isExporting ? "Preparing..." : "Download CSV"}
          </button>
        </div>
      </div>

      {loadError ? (
        <div className="px-6 py-10 text-center">
          <p className="text-sm text-red-600">{loadError}</p>
          <button
            type="button"
            onClick={loadLogs}
            className="mt-3 text-sm font-medium text-slate-700 hover:underline"
          >
            Try again
          </button>
        </div>
      ) : (
        <div className="divide-y divide-slate-100">
          <div className="hidden px-6 py-3 text-xs font-medium uppercase tracking-wide text-slate-500 sm:grid sm:grid-cols-12 sm:gap-4">
            <div className="col-span-2">Time</div>
            <div className="col-span-3">Employee</div>
            <div className="col-span-2">File</div>
            <div className="col-span-2">Type</div>
            <div className="col-span-3">Result</div>
          </div>

          {isLoading ? (
            Array.from({ length: 6 }).map((_, i) => (
              <div key={i} className="space-y-2 px-4 py-3 sm:px-6">
                <div className="flex items-center gap-3">
                  <Skeleton className="h-3.5 w-24" />
                  <Skeleton className="h-3.5 w-32" />
                  <Skeleton className="h-5 w-16 rounded-full" />
                </div>
              </div>
            ))
          ) : logs.length === 0 ? (
            <div className="px-6 py-12 text-center text-sm text-slate-400">
              No scan log entries found.
            </div>
          ) : (
            logs.map((log) => (
              <div
                key={log.scan_id}
                className="grid grid-cols-1 gap-1 px-4 py-3 hover:bg-slate-50 sm:grid-cols-12 sm:items-center sm:gap-4 sm:px-6"
              >
                <div
                  className="col-span-2 truncate text-sm text-slate-600"
                  title={new Date(log.timestamp).toLocaleString()}
                >
                  {formatTime(log.timestamp)}
                </div>
                <div className="col-span-3 min-w-0">
                  <div className="truncate text-sm font-medium text-slate-800">
                    {nameByEmail.get(log.user_email) ?? log.user_email}
                  </div>
                  {nameByEmail.has(log.user_email) && (
                    <div className="truncate text-xs text-slate-400">
                      {log.user_email}
                    </div>
                  )}
                </div>
                <div className="col-span-2 truncate text-sm text-slate-600" title={log.file_name}>
                  {log.file_name}
                </div>
                <div className="col-span-2 text-sm text-slate-500">
                  {TYPE_LABELS[log.scan_type] ?? log.scan_type}
                </div>
                <div className="col-span-3 flex flex-wrap items-center gap-2">
                  <ResultBadge result={log.result} />
                  {log.details && (
                    <span className="truncate text-xs text-slate-500">
                      {log.details}
                    </span>
                  )}
                </div>
              </div>
            ))
          )}
        </div>
      )}
    </section>
  );
}
