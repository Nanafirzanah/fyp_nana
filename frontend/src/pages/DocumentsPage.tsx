/**
 * Doc page
 */

import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import {
  FolderPlus,
  ChevronRight,
  AlertCircle,
  Search,
  X,
} from "lucide-react";
import type { Document, Folder, EmployeeProfile, MoveTarget } from "../types";
import {
  listDocuments,
  uploadDocument,
  uploadLockedDocument,
  renameDocument,
  deleteDocument,
  getDownloadUrl,
  getViewUrl,
  lockDocument,
  scanDocument,
} from "../api/documentsApi";
import {
  listFolders,
  createFolder,
  renameFolder,
  deleteFolder,
  getLockPlan,
  lockFolder as lockFolderApi,
} from "../api/foldersApi";
import ContentList from "../components/documents/ContentList";
import UploadZone from "../components/documents/UploadZone";
import RenameModal from "../components/documents/RenameModal";
import UploadOptionsModal from "../components/documents/UploadOptionsModal";
import UnlockModal from "../components/documents/UnlockModal";
import PreviewModal from "../components/documents/PreviewModal";
import LockFileModal from "../components/documents/LockFileModal";
import LockFolderModal, {
  type LockFolderProgress,
} from "../components/documents/LockFolderModal";
import VirusWarningModal, {
  type Threat,
} from "../components/documents/VirusWarningModal";
import {
  base64ToBytes,
  createEncryptionContext,
  encryptWithContext,
  MAX_LOCKED_FILE_BYTES,
  type EncryptionContext,
} from "../crypto/lockCrypto";
import {
  unlockAndDecrypt,
  unlockWithSecrets,
  type UnlockSecrets,
} from "../crypto/unlockFile";
import { lockedFolderAt, usesFolderLock } from "../utils/folderLocks";
import { saveBlob } from "../utils/saveBlob";
import {
  mimeForPreview,
  previewKind,
  truncateForPreview,
  type PreviewKind,
} from "../utils/preview";
import {
  displayPath,
  ensureFolderPath,
  runPool,
  singleTopFolder,
  type FolderApi,
  type FolderCache,
  type UploadItem,
} from "../utils/uploadItems";
import ConfirmModal from "../components/ui/ConfirmModal";
import SuccessDialog from "../components/ui/SuccessDialog";
import UploadProgressDialog from "../components/ui/UploadProgressDialog";
import {
  moveFile,
  type FileProgress,
  type UploadStage,
} from "../utils/uploadProgress";
import { toast } from "sonner";
import SkeletonRow from "../components/documents/SkeletonRow";
import MoveModal from "../components/documents/MoveModal";

interface DocumentsPageProps {
  profile: EmployeeProfile;
  idToken: string;
}

interface BreadcrumbEntry {
  folderId: string;
  folderName: string;
  /** The folder record, so a locked folder (and its public salt) is known inside it. */
  folder?: Folder;
}

// Files uploaded at the same time. Each upload is several round trips to AWS,
// so a few in parallel is much faster than one after another.
const UPLOAD_PARALLELISM = 4;

type ActionTarget =
  | { type: "folder"; item: Folder }
  | { type: "file"; item: Document };

// A refusal (403) carries a reason from the server, such as "only the owner of a
// locked file can ..."; show it instead of the generic message.
function failureMessage(err: unknown, fallback: string): string {
  if (err instanceof Error && err.message.startsWith("403:")) {
    return err.message.slice(4).trim() || fallback;
  }
  return fallback;
}

// "422: A virus was found in this file (Eicar-Test-Signature). ..." -> " (Eicar-Test-Signature)"
// The server's refusal reads "422: A virus was found in this file (<name>). ...".
// Other 422 answers are not virus detections and give null.
function detectedVirus(message: string): string | null {
  return message.match(/A virus was found in this file \(([^)]+)\)/)?.[1] ?? null;
}

export default function DocumentsPage({
  profile,
  idToken,
}: DocumentsPageProps) {
  const [folders, setFolders] = useState<Folder[]>([]);
  const [files, setFiles] = useState<Document[]>([]);
  // The list is "loading" until the data for the current folder has arrived.
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [progress, setProgress] = useState<{
    locked: boolean;
    files: FileProgress[];
  } | null>(null);
  const [pendingUpload, setPendingUpload] = useState<UploadItem[] | null>(
    null,
  );
  const [unlockTarget, setUnlockTarget] = useState<Document | null>(null);
  const [lockTarget, setLockTarget] = useState<Document | null>(null);
  const [lockFolderTarget, setLockFolderTarget] = useState<Folder | null>(null);
  // Keys of locked folders opened in this session (by the folder's public salt), so the
  // folder password is typed and stretched once, not for every file. Memory only.
  const folderSecretsRef = useRef(new Map<string, UnlockSecrets>());
  const [unlockPurpose, setUnlockPurpose] = useState<"download" | "view">(
    "download",
  );
  const [preview, setPreview] = useState<{
    doc: Document;
    kind: PreviewKind;
    url?: string;
    text?: string;
    truncated?: boolean;
    /** set when the file was decrypted in the browser */
    blob?: Blob;
  } | null>(null);
  // Revokes the blob URL of a decrypted preview (see closePreview).
  const previewRevokeRef = useRef<(() => void) | null>(null);
  const [successDialog, setSuccessDialog] = useState<{
    message: string;
    detail?: string;
  } | null>(null);
  const [folderStack, setFolderStack] = useState<BreadcrumbEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [renameTarget, setRenameTarget] = useState<ActionTarget | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ActionTarget | null>(null);
  const [virusWarning, setVirusWarning] = useState<{
    doc: Document;
    signature: string;
    purpose: "download" | "view";
  } | null>(null);
  // Files of the last upload that the server refused because of a virus.
  const [uploadThreats, setUploadThreats] = useState<Threat[]>([]);
  const [createFolderOpen, setCreateFolderOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchLoading, setSearchLoading] = useState(false);
  const [allFolders, setAllFolders] = useState<Folder[]>([]);
  const [allFiles, setAllFiles] = useState<Document[]>([]);
  const [selectedFileIds, setSelectedFileIds] = useState<Set<string>>(
    new Set(),
  );
  const [selectedFolderIds, setSelectedFolderIds] = useState<Set<string>>(
    new Set(),
  );
  const contentListRef = useRef<HTMLDivElement>(null);
  const [moveTarget, setMoveTarget] = useState<MoveTarget | null>(null);

  // Derived
  const currentFolderId = folderStack.at(-1)?.folderId ?? null;
  const currentFolderName = folderStack.at(-1)?.folderName ?? "";
  const isInsideFolder = folderStack.length > 0;
  // The locked folder the user is in (or below), if any: uploads here must be locked.
  const stackFolders = folderStack.flatMap((e) => (e.folder ? [e.folder] : []));
  const lockedFolder = lockedFolderAt(currentFolderId, stackFolders);
  const totalItems = folders.length + files.length;
  const searchActive = searchOpen && searchQuery.trim().length > 0;
  const normalizedQuery = searchQuery.trim().toLowerCase();
  const selectedCount = selectedFileIds.size + selectedFolderIds.size;

  const filteredFolders = useMemo(
    () =>
      searchActive
        ? allFolders.filter((f) =>
            f.name.toLowerCase().includes(normalizedQuery),
          )
        : [],
    [searchActive, allFolders, normalizedQuery],
  );
  const filteredFiles = useMemo(
    () =>
      searchActive
        ? allFiles.filter((f) =>
            f.display_name.toLowerCase().includes(normalizedQuery),
          )
        : [],
    [searchActive, allFiles, normalizedQuery],
  );

  function buildAncestorChain(
    folderId: string | undefined,
    folderList: Folder[],
  ): BreadcrumbEntry[] {
    const chain: BreadcrumbEntry[] = [];
    let currentId = folderId;
    while (currentId) {
      const folder = folderList.find((f) => f.folder_id === currentId);
      if (!folder) break;
      chain.unshift({
        folderId: folder.folder_id,
        folderName: folder.name,
        folder,
      });
      currentId = folder.parent_folder_id;
    }
    return chain;
  }

  // DATA LOADING

  const dataKey = `${idToken}|${currentFolderId ?? ""}`;
  const loading = loadedKey !== dataKey;

  // State is only set in the promise callbacks, never directly in the effect below;
  // a reload after an action refreshes the list quietly.
  const loadData = useCallback(
    () =>
      Promise.all([
        listFolders(idToken, currentFolderId ?? undefined),
        listDocuments(idToken, currentFolderId ?? undefined),
      ])
        .then(([foldersData, filesData]) => {
          setFolders(foldersData.folders);
          setFiles(filesData.files);
          setError(null);
        })
        .catch((err) => {
          console.error(err);
          setError("Failed to load doc. Try again");
        })
        .finally(() => setLoadedKey(dataKey)),
    [idToken, currentFolderId, dataKey],
  );

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // NAV

  function handleFolderOpen(folderId: string) {
    const folder = folders.find((f) => f.folder_id === folderId);
    setFolderStack((prev) => [
      ...prev,
      { folderId, folderName: folder?.name ?? "", folder },
    ]);
  }

  function handleGoRoot() {
    setFolderStack([]);
  }

  function handleBreadcrumbNav(index: number) {
    setFolderStack((prev) => prev.slice(0, index + 1));
  }

  // SELECTION

  function handleToggleFileSelect(fileId: string) {
    setSelectedFileIds((prev) => {
      const next = new Set(prev);
      if (next.has(fileId)) next.delete(fileId);
      else next.add(fileId);
      return next;
    });
  }

  function handleToggleFolderSelect(folderId: string) {
    setSelectedFolderIds((prev) => {
      const next = new Set(prev);
      if (next.has(folderId)) next.delete(folderId);
      else next.add(folderId);
      return next;
    });
  }

  function clearSelection() {
    setSelectedFileIds(new Set());
    setSelectedFolderIds(new Set());
  }

  useEffect(() => {
    function handleClickOutside(e: MouseEvent) {
      if (
        selectedCount > 0 &&
        contentListRef.current &&
        !contentListRef.current.contains(e.target as Node)
      ) {
        setSelectedFileIds(new Set());
        setSelectedFolderIds(new Set());
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, [selectedCount]);

  useEffect(() => {
    function handleEscape(e: KeyboardEvent) {
      if (e.key === "Escape" && selectedCount > 0) {
        setSelectedFileIds(new Set());
        setSelectedFolderIds(new Set());
      }
    }
    window.addEventListener("keydown", handleEscape);
    return () => window.removeEventListener("keydown", handleEscape);
  }, [selectedCount]);

  // MOVE

  function handleFileMoveRequest(file: Document) {
    if (selectedFileIds.has(file.file_id)) {
      setMoveTarget({
        fileIds: Array.from(selectedFileIds),
        folderIds: Array.from(selectedFolderIds),
      });
    } else {
      setMoveTarget({ fileIds: [file.file_id], folderIds: [] });
    }
  }

  function handleFolderMoveRequest(folder: Folder) {
    if (selectedFolderIds.has(folder.folder_id)) {
      setMoveTarget({
        fileIds: Array.from(selectedFileIds),
        folderIds: Array.from(selectedFolderIds),
      });
    } else {
      setMoveTarget({ fileIds: [], folderIds: [folder.folder_id] });
    }
  }

  function handleMoveSelected() {
    setMoveTarget({
      fileIds: Array.from(selectedFileIds),
      folderIds: Array.from(selectedFolderIds),
    });
  }

  async function handleMoved() {
    setMoveTarget(null);
    clearSelection();
    await loadData();
  }

  // SEARCH

  async function handleSearchOpen() {
    setSearchOpen(true);
    setSearchLoading(true);
    try {
      const [foldersData, filesData] = await Promise.all([
        listFolders(idToken, undefined, true),
        listDocuments(idToken, undefined, true),
      ]);
      setAllFolders(foldersData.folders);
      setAllFiles(filesData.files);
    } catch (err) {
      console.error(err);
      toast.error("Search failed to load. Try again");
    } finally {
      setSearchLoading(false);
    }
  }

  function handleSearchClose() {
    setSearchOpen(false);
    setSearchQuery("");
  }

  function handleSearchFolderClick(folderId: string) {
    setFolderStack(buildAncestorChain(folderId, allFolders));
    handleSearchClose();
  }

  function handleSearchFileClick(file: Document) {
    setFolderStack(buildAncestorChain(file.folder_id, allFolders));
    handleSearchClose();
  }

  // UPLOAD

  // Picking files or a folder only opens the options dialog; the upload starts from there.
  function handleUpload(items: UploadItem[]) {
    setPendingUpload(items);
  }

  // password === null: normal upload. Otherwise each file is encrypted in the
  // browser first and only ciphertext + verifier are sent.
  // Items that came from a folder are uploaded into a recreated folder tree
  // under the folder the user is currently in.
  async function startUpload(items: UploadItem[], password: string | null) {
    setPendingUpload(null);
    setUploading(true);
    const total = items.length;
    const topFolder = singleTopFolder(items);
    const started = Date.now();
    setProgress({
      locked: password !== null,
      files: items.map((i) => ({
        name: displayPath(i),
        stage: "waiting",
        sent: 0,
        since: started,
      })),
    });
    const step = (index: number, stage: UploadStage, sent = 0) =>
      setProgress(
        (p) =>
          p && { ...p, files: moveFile(p.files, index, stage, sent, Date.now()) },
      );

    // 1. Create the folders first, one path at a time (cheap: new folders are
    //    created without listing, existing ones are reused).
    const folderApi: FolderApi = {
      list: async (parentId) => (await listFolders(idToken, parentId)).folders,
      create: (name, parentId) => createFolder(idToken, name, parentId),
    };
    const folderCache: FolderCache = new Map();
    const folderIds = new Map<string, string | undefined>();
    const brokenPaths = new Set<string>();
    let foldersCreated = 0;
    for (const key of new Set(items.map((i) => i.folderPath.join("/")))) {
      try {
        folderIds.set(
          key,
          await ensureFolderPath(
            key ? key.split("/") : [],
            currentFolderId ?? undefined,
            folderApi,
            folderCache,
            () => foldersCreated++,
          ),
        );
      } catch (err) {
        console.error(err);
        brokenPaths.add(key);
      }
    }

    // 2. Derive the encryption key once for the whole batch.
    let context: EncryptionContext | null = null;
    if (password) {
      try {
        // In a locked folder every file uses the folder's salt and iteration count.
        const folderKdf = lockedFolder?.lock_kdf;
        context = await createEncryptionContext(
          password,
          folderKdf?.iterations,
          folderKdf ? base64ToBytes(folderKdf.salt) : undefined,
        );
      } catch (err) {
        console.error(err);
        toast.error("Encryption failed. Try again.");
        setProgress(null);
        setUploading(false);
        return;
      }
    }

    // 3. Upload, a few files at a time.
    const uploadOne = async (item: UploadItem, index: number) => {
      const key = item.folderPath.join("/");
      if (brokenPaths.has(key)) throw new Error("folder-failed");
      const targetFolderId = folderIds.get(key);
      let notFullyScanned: boolean;
      if (context) {
        // The server cannot read a locked file afterwards, so the original is
        // scanned first; the receipt proves the scan at upload.
        const receipt = await scanDocument(idToken, item.file, (sent) =>
          step(index, sent < 1 ? "sending" : "scanning", sent),
        );
        notFullyScanned = receipt.result === "not_fully_scanned";
        step(index, "encrypting");
        const encrypted = await encryptWithContext(
          context,
          new Uint8Array(await item.file.arrayBuffer()),
        );
        await uploadLockedDocument(
          idToken,
          item.file,
          encrypted,
          receipt.scan_id,
          targetFolderId,
          (sent) => step(index, sent < 1 ? "uploading" : "saving", sent),
        );
      } else {
        const uploaded = await uploadDocument(
          idToken,
          item.file,
          targetFolderId,
          (sent) => step(index, sent < 1 ? "sending" : "scanning", sent),
        );
        notFullyScanned = uploaded.scan_result === "not_fully_scanned";
      }
      return { notFullyScanned };
    };
    const results = await runPool(items, UPLOAD_PARALLELISM, async (item) => {
      const index = items.indexOf(item);
      try {
        const result = await uploadOne(item, index);
        step(index, "done");
        return result;
      } catch (err) {
        step(index, "failed");
        throw err;
      }
    });

    const failed: { name: string; reason: string }[] = [];
    const threats: Threat[] = [];
    results.forEach((result, index) => {
      if (result.status === "fulfilled") return;
      console.error(result.reason);
      const message =
        result.reason instanceof Error ? result.reason.message : "";
      const signature = detectedVirus(message);
      if (signature) {
        threats.push({ fileName: displayPath(items[index]), signature });
      }
      failed.push({
        name: displayPath(items[index]),
        reason:
          message === "folder-failed"
            ? "could not create its folder"
            : /^(403|409|429)/.test(message)
              ? message.replace(/^\d{3}:\s*/, "").replace(/\.$/, "").toLowerCase()
              : signature
              ? `a virus was found (${signature})`
              : message.includes("virus scanner")
                ? "the virus scanner is not available"
                : message.startsWith("413")
                  ? password
                    ? "exceeds the 25MB limit for locked files"
                    : "exceeds the 50MB upload limit"
                  : "upload failed",
      });
    });
    const unscanned = results.flatMap((result, index) =>
      result.status === "fulfilled" && result.value.notFullyScanned
        ? [displayPath(items[index])]
        : [],
    );
    const succeededCount = total - failed.length;

    if (succeededCount > 0 || foldersCreated > 0) {
      await loadData();
    }
    // Leave the finished ring on screen long enough to be read.
    await new Promise((resolve) => setTimeout(resolve, 1200));
    setProgress(null);

    const filesWord = (n: number) => `${n} ${n === 1 ? "file" : "files"}`;
    const foldersNote =
      foldersCreated > 0
        ? ` in ${foldersCreated} new ${foldersCreated === 1 ? "folder" : "folders"}`
        : "";

    if (failed.length === 0) {
      toast.success(
        password
          ? `${filesWord(total)} encrypted and uploaded${foldersNote}`
          : `${filesWord(total)} uploaded${foldersNote}`,
      );
      setSuccessDialog({
        message: topFolder
          ? "Folder successfully uploaded."
          : total > 1
            ? `${total} files successfully uploaded.`
            : "File successfully uploaded.",
        detail: topFolder
          ? `${topFolder}: ${filesWord(total)}${foldersNote}`
          : total === 1
            ? items[0].file.name
            : undefined,
      });
    } else if (succeededCount > 0) {
      toast.success(
        `${succeededCount} of ${total} files uploaded${foldersNote}`,
      );
    }

    if (unscanned.length > 0) {
      toast.warning(
        unscanned.length === 1
          ? `"${unscanned[0]}" has its own password, so the virus scanner could not look inside it.`
          : `${unscanned.length} files have their own password, so the virus scanner could not look inside them.`,
        { duration: 10000 },
      );
    }

    // Virus detections are shown in the warning popup instead of a notice.
    setUploadThreats(threats);
    const shown = failed
      .filter(({ name }) => !threats.some((t) => t.fileName === name))
      .slice(0, 5);
    shown.forEach(({ name, reason }) => {
      toast.error(`"${name}" not uploaded - ${reason}`);
    });
    const notShown = failed.length - threats.length - shown.length;
    if (notShown > 0) {
      toast.error(
        `${notShown} more files were not uploaded`,
      );
    }

    setUploading(false);
  }

  // CREATE FOLDER

  async function handleCreateFolder(name: string) {
    setCreateFolderOpen(false);
    try {
      await createFolder(idToken, name, currentFolderId ?? undefined);
      await loadData();
      toast.success("Folder created");
    } catch (err) {
      console.error(err);
      toast.error("Failed to create folder. Try again");
    }
  }

  // RENAME

  async function handleRenameConfirm(newName: string) {
    if (!renameTarget) return;
    const target = renameTarget;
    setRenameTarget(null);
    try {
      if (target.type === "folder") {
        await renameFolder(idToken, target.item.folder_id, newName);
      } else {
        await renameDocument(idToken, target.item.file_id, newName);
      }
      await loadData();
      toast.success("Renamed successfully");
    } catch (err) {
      console.error(err);
      toast.error(failureMessage(err, "Rename failed. Try again"));
    }
  }

  // DELETE

  async function handleDeleteConfirm() {
    if (!deleteTarget) return;
    const target = deleteTarget;
    setDeleteTarget(null);
    const id = toast.loading(
      target.type === "folder" ? "Deleting folder..." : "Deleting file...",
    );
    try {
      if (target.type === "folder") {
        await deleteFolder(idToken, target.item.folder_id);
        // If deleting a folder in curr path, go back to root
        if (folderStack.some((e) => e.folderId === target.item.folder_id)) {
          handleGoRoot();
        }
      } else {
        await deleteDocument(idToken, target.item.file_id);
      }
      await loadData();
      toast.success(
        target.type === "folder" ? "Folder deleted" : "File deleted",
        { id },
      );
    } catch (err) {
      console.error(err);
      toast.error(failureMessage(err, "Delete failed. Try again."), { id });
    }
  }

  // DOWNLOAD

  // A locked file asks for its password, unless it is in a locked folder that was
  // already opened in this session (the folder key is kept in memory).
  async function startUnlock(doc: Document, purpose: "download" | "view") {
    const secrets = doc.lock_kdf
      ? folderSecretsRef.current.get(doc.lock_kdf.salt)
      : undefined;
    if (secrets) {
      try {
        const { blob, filename } = await unlockWithSecrets(idToken, doc, secrets);
        await finishUnlocked(doc, purpose, blob, filename);
        return;
      } catch (err) {
        console.error(err);
        const message = err instanceof Error ? err.message : "";
        if (/^(403|429)/.test(message)) {
          // The password no longer fits, or the folder is locked out: ask again.
          folderSecretsRef.current.delete(doc.lock_kdf!.salt);
          if (message.startsWith("429")) {
            toast.error(message.replace(/^\d{3}:\s*/, ""));
            return;
          }
        } else {
          toast.error("Could not open the file. Try again.");
          return;
        }
      }
    }
    setUnlockPurpose(purpose);
    setUnlockTarget(doc);
  }

  async function finishUnlocked(
    doc: Document,
    purpose: "download" | "view",
    blob: Blob,
    filename: string,
  ) {
    if (purpose === "view") {
      await showDecryptedPreview(doc, blob);
      return;
    }
    saveBlob(blob, filename);
    toast.success("File decrypted and downloaded", {
      description: filename,
      duration: 8000,
    });
    setSuccessDialog({
      message: "File successfully downloaded.",
      detail: filename,
    });
  }

  async function handleDownload(doc: Document, allowInfected = false) {
    if (doc.is_locked) {
      await startUnlock(doc, "download");
      return;
    }
    const id = toast.loading("Scanning the file for viruses...");
    try {
      const response = await getDownloadUrl(idToken, doc.file_id, allowInfected);
      toast.dismiss(id);
      if (response.infected) {
        setVirusWarning({
          doc,
          signature: response.signature ?? "a virus",
          purpose: "download",
        });
        return;
      }
      window.open(response.url, "_blank", "noopener,noreferrer");
      toast.success("Download started", { description: doc.display_name });
      if (response.scan_result === "not_fully_scanned") {
        toast.warning(
          "This file has its own password, so the virus scanner could not look inside it.",
          { duration: 10000 },
        );
      }
    } catch (err) {
      console.error(err);
      toast.error(
        err instanceof Error && err.message.includes("virus scanner")
          ? "The virus scanner is not available. Try again later."
          : "Download failed. Try again",
        { id },
      );
    }
  }

  // LOCK AN EXISTING FILE

  function handleLockRequest(doc: Document) {
    if (doc.file_size > MAX_LOCKED_FILE_BYTES) {
      toast.error(
        `Files over ${MAX_LOCKED_FILE_BYTES / (1024 * 1024)}MB cannot be locked.`,
      );
      return;
    }
    setLockTarget(doc);
  }

  // Download the unprotected file, encrypt it here, and send the encrypted copy.
  // Errors are thrown so the dialog can show them.
  async function handleLockConfirm(password: string) {
    if (!lockTarget) return;
    const doc = lockTarget;
    const found = await getDownloadUrl(idToken, doc.file_id);
    if (found.infected || !found.url) {
      throw new Error(
        `A virus was found in this file (${found.signature ?? "unknown"}). The file was not locked.`,
      );
    }
    const response = await fetch(found.url);
    if (!response.ok) throw new Error("Could not read the file. Try again.");
    const plaintext = new Uint8Array(await response.arrayBuffer());

    const context = await createEncryptionContext(password);
    const encrypted = await encryptWithContext(context, plaintext);
    const result = await lockDocument(
      idToken,
      doc.file_id,
      doc.display_name,
      encrypted,
    );

    setLockTarget(null);
    await loadData();
    toast.success("File encrypted and locked", { description: doc.display_name });
    if (!result.old_object_deleted) {
      toast.warning(
        "The file is locked, but the old unprotected copy could not be removed. Tell an administrator.",
        { duration: 12000 },
      );
    }
    setSuccessDialog({
      message: "File successfully locked.",
      detail: doc.display_name,
    });
  }

  // VIEW

  function closePreview() {
    previewRevokeRef.current?.();
    previewRevokeRef.current = null;
    setPreview(null);
  }

  // Free any decrypted preview if the page is left while it is open.
  useEffect(() => () => previewRevokeRef.current?.(), []);

  async function handleView(doc: Document, allowInfected = false) {
    const kind = previewKind(doc.display_name);
    if (!kind) {
      toast.info(
        "Preview is not available for this file type. Download it instead.",
      );
      return;
    }
    if (doc.is_locked) {
      await startUnlock(doc, "view");
      return;
    }
    const id = toast.loading("Scanning the file for viruses...");
    try {
      const response = await getViewUrl(idToken, doc.file_id, allowInfected);
      if (response.infected || !response.url) {
        toast.dismiss(id);
        setVirusWarning({
          doc,
          signature: response.signature ?? "a virus",
          purpose: "view",
        });
        return;
      }
      const url = response.url;
      if (kind === "text" || kind === "csv") {
        const response = await fetch(url);
        if (!response.ok) throw new Error("fetch failed");
        const { text, truncated } = truncateForPreview(await response.text());
        setPreview({ doc, kind, text, truncated });
      } else {
        setPreview({ doc, kind, url });
      }
      toast.dismiss(id);
    } catch (err) {
      console.error(err);
      toast.error(
        err instanceof Error && err.message.includes("virus scanner")
          ? "The virus scanner is not available. Try again later."
          : "Could not open the preview. Try again.",
        { id },
      );
    }
  }

  // The decrypted file never leaves the browser: pdf/images use a temporary
  // blob URL (revoked on close), text is read straight from the blob.
  async function showDecryptedPreview(doc: Document, blob: Blob) {
    const kind = previewKind(doc.display_name);
    if (!kind) return;
    if (kind === "text" || kind === "csv") {
      const { text, truncated } = truncateForPreview(await blob.text());
      setPreview({ doc, kind, text, truncated, blob });
      return;
    }
    const typed = new Blob([blob], { type: mimeForPreview(doc.display_name) });
    const url = URL.createObjectURL(typed);
    previewRevokeRef.current = () => URL.revokeObjectURL(url);
    setPreview({ doc, kind, url, blob });
  }

  function handlePreviewDownload() {
    if (!preview) return;
    if (preview.blob) {
      saveBlob(preview.blob, preview.doc.display_name);
    } else {
      void handleDownload(preview.doc);
    }
  }

  // Called by the unlock dialog; errors are shown inside the dialog.
  async function handleUnlock(password: string) {
    if (!unlockTarget) return;
    const { blob, filename, secrets } = await unlockAndDecrypt(
      idToken,
      unlockTarget,
      password,
    );
    // A file of a locked folder: keep the key, so the next file opens without the password.
    const knownFolders = [...stackFolders, ...folders, ...allFolders];
    if (knownFolders.some((f) => f.is_locked && usesFolderLock(unlockTarget, f))) {
      folderSecretsRef.current.set(unlockTarget.lock_kdf!.salt, secrets);
    }
    const doc = unlockTarget;
    setUnlockTarget(null);
    await finishUnlocked(doc, unlockPurpose, blob, filename);
  }

  // LOCK A FOLDER

  // Plan, lock every file with the folder password, then finish. The folder is only
  // marked locked once nothing unlocked is left in it, so a failure half way leaves an
  // ordinary folder (the files already locked keep the password).
  async function handleLockFolderConfirm(
    password: string,
    onProgress: (progress: LockFolderProgress) => void,
  ) {
    if (!lockFolderTarget) return;
    const folder = lockFolderTarget;
    const plan = await getLockPlan(idToken, folder.folder_id);
    const context = await createEncryptionContext(password);

    let done = 0;
    onProgress({ done, total: plan.files.length });
    const results = await runPool(plan.files, UPLOAD_PARALLELISM, async (file) => {
      const found = await getDownloadUrl(idToken, file.file_id);
      if (found.infected || !found.url) {
        throw new Error(
          `${file.display_name}: a virus was found${found.signature ? ` (${found.signature})` : ""}`,
        );
      }
      const response = await fetch(found.url);
      if (!response.ok) throw new Error(`${file.display_name}: could not be read`);
      const plaintext = new Uint8Array(await response.arrayBuffer());
      const encrypted = await encryptWithContext(context, plaintext);
      const result = await lockDocument(
        idToken,
        file.file_id,
        file.display_name,
        encrypted,
      );
      done++;
      onProgress({ done, total: plan.files.length });
      return result;
    });

    const failed = results.filter((r) => r.status === "rejected");
    if (failed.length > 0) {
      const first = (failed[0] as PromiseRejectedResult).reason;
      throw new Error(
        `${failed.length} of ${plan.files.length} file(s) could not be locked` +
          (first instanceof Error && first.message
            ? ` (${first.message.replace(/^\d{3}:\s*/, "")})`
            : "") +
          ". The folder was not locked; the files that were locked keep this password, so try again with the same password.",
      );
    }

    await lockFolderApi(
      idToken,
      folder.folder_id,
      context.verifier,
      context.params.salt,
      context.params.iterations,
    );

    // The folder is open in this session: no need to ask for its password again.
    folderSecretsRef.current.set(context.params.salt, {
      aesKey: context.aesKey,
      verifier: context.verifier,
    });
    setAllFolders([]);
    setLockFolderTarget(null);
    await loadData();
    const leftOpen = results.some(
      (r) => r.status === "fulfilled" && !r.value.old_object_deleted,
    );
    toast.success("Folder locked", {
      description:
        plan.files.length === 0 && plan.already_locked === 0
          ? folder.name
          : `${folder.name}: ${plan.files.length} file(s) encrypted` +
            (plan.already_locked > 0
              ? `, ${plan.already_locked} already had their own password`
              : ""),
    });
    if (leftOpen) {
      toast.warning(
        "The folder is locked, but some old unprotected copies could not be removed. Tell an administrator.",
        { duration: 12000 },
      );
    }
    setSuccessDialog({ message: "Folder successfully locked.", detail: folder.name });
  }

  // RENDER

  return (
    <div className="flex flex-col h-full">
      <div className="flex-1 overflow-y-auto px-4 py-5 md:px-6 md:py-6">
        {/* PAGE HEADERS */}
        <div className="flex items-center justify-between mb-4">
          <div>
            <div className="flex items-center gap-1.5 text-xs text-slate-400 mb-1">
              <button
                onClick={handleGoRoot}
                className={`transition-colors ${isInsideFolder ? "hover:text-blue-600 cursor-pointer" : "text-slate-500 font-medium pointer-events-none"}`}
              >
                Documents
              </button>
              {folderStack.map((entry, index) => (
                <span
                  key={entry.folderId}
                  className="flex items-center gap-1.5"
                >
                  <ChevronRight size={12} aria-hidden="true" />
                  <button
                    onClick={() =>
                      index < folderStack.length - 1
                        ? handleBreadcrumbNav(index)
                        : undefined
                    }
                    className={`transition-colors ${index < folderStack.length - 1 ? "hover:text-blue-600 cursor-pointer" : "text-slate-600 font-medium pointer-events-none"}`}
                  >
                    {entry.folderName}
                  </button>
                </span>
              ))}
            </div>

            <h1 className="text-lg font-semibold text-slate-900">
              {isInsideFolder
                ? currentFolderName
                : `${profile.department.toUpperCase()} Documents`}
            </h1>
          </div>

          {/* New Folder */}
          <button
            onClick={() => setCreateFolderOpen(true)}
            className="flex items-center gap-1.5 px-3 py-2 text-sm font-medium text-slate-600 border border-slate-200 rounded-lg hover:bg-slate-50 transition-colors focus:outline-none focus:ring-2 focus:ring-blue-300"
          >
            <FolderPlus size={15} aria-hidden="true" />
            <span className="hidden sm:inline">New Folder</span>
          </button>
        </div>
        {/* Error Banner */}
        {error && (
          <div className="flex items-center gap-2.5 px-4 py-3 mb-4 rounded-lg bg-red-50 border border-red-200 text-red-700">
            <AlertCircle
              size={16}
              className="flex-shrink-0"
              aria-hidden="true"
            />
            <p className="text-sm flex-1">{error}</p>
            <button
              onClick={() => setError(null)}
              className="text-red-500 hover:text-red-700 text-xs underline"
            >
              Dismiss
            </button>
          </div>
        )}

        {/* Upload Zone */}
        <div className="mb-4">
          <UploadZone onUpload={handleUpload} uploading={uploading} />
        </div>

        <div ref={contentListRef}>
          {/* Indicator Bar */}
          {selectedCount > 0 && (
            <div className="flex items-center justify-between px-4 py-2 mb-4 rounded-lg bg-blue-50 border border-blue-100">
              <span className="text-sm text-blue-700 font-medium">
                {selectedCount} selected
              </span>
              <div className="flex items-center gap-3">
                <button
                  onClick={handleMoveSelected}
                  className="text-xs text-blue-600 hover:text-blue-800 font-medium cursor-pointer"
                >
                  Move
                </button>
                <button
                  onClick={clearSelection}
                  className="text-xs text-blue-600 hover:text-blue-800 underline cursor-pointer"
                >
                  Clear
                </button>
              </div>
            </div>
          )}

          {/* Content List */}
          <div className="bg-white rounded-xl border border-slate-200">
            <div className="px-4 py-3 border-b border-slate-100 flex items-center justify-between gap-2">
              <span className="text-sm font-medium text-slate-700">
                Folders &amp; files
              </span>
              {searchOpen ? (
                <div className="flex items-center gap-2 flex-1 max-w-xs">
                  <input
                    autoFocus
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Search folders & files.."
                    className="flex-1 text-sm px-2.5 py-1.5 rounded-lg border border-slate-200 focus:outline-none focus:ring-2 focus:ring-blue-300"
                  />
                  <button
                    onClick={handleSearchClose}
                    className="text-slate-400 hover:text-slate-600"
                    aria-label="Close search"
                  >
                    <X size={16} />
                  </button>
                </div>
              ) : (
                <div className="flex items-center gap-3">
                  <span className="text-xs text-slate-400">
                    {totalItems} {totalItems === 1 ? "item" : "items"}
                  </span>
                  <button
                    onClick={handleSearchOpen}
                    className="text-slate-400 hover:text-blue-600"
                    aria-label="Search folders & files"
                  >
                    <Search size={16} />
                  </button>
                </div>
              )}
            </div>
            {loading || (searchOpen && searchLoading) ? (
              <div className="divide-y divide-slate-100">
                {Array.from({ length: 6 }).map((_, i) => (
                  <SkeletonRow key={i} />
                ))}
              </div>
            ) : (
              <ContentList
                folders={searchActive ? filteredFolders : folders}
                files={searchActive ? filteredFiles : files}
                isInsideFolder={isInsideFolder}
                onFolderOpen={
                  searchActive ? handleSearchFolderClick : handleFolderOpen
                }
                onFolderRename={(folder) =>
                  setRenameTarget({ type: "folder", item: folder })
                }
                onFolderDelete={(folder) =>
                  setDeleteTarget({ type: "folder", item: folder })
                }
                onFileDownload={handleDownload}
                onFileView={handleView}
                onFileLock={handleLockRequest}
                onFolderLock={setLockFolderTarget}
                insideLockedFolder={!!lockedFolder && !searchActive}
                currentUserEmail={profile.email}
                isAdmin={profile.role === "system_admin"}
                onFileRename={(file) =>
                  setRenameTarget({ type: "file", item: file })
                }
                onFileDelete={(file) =>
                  setDeleteTarget({ type: "file", item: file })
                }
                onFileMove={handleFileMoveRequest}
                onFolderMove={handleFolderMoveRequest}
                onFileOpen={searchActive ? handleSearchFileClick : undefined}
                selectedFileIds={selectedFileIds}
                selectedFolderIds={selectedFolderIds}
                onToggleFileSelect={handleToggleFileSelect}
                onToggleFolderSelect={handleToggleFolderSelect}
              />
            )}
          </div>
        </div>
      </div>

      {/* Upload options (normal or password-locked) */}
      {pendingUpload && (
        <UploadOptionsModal
          items={pendingUpload}
          onConfirm={(password) => startUpload(pendingUpload, password)}
          onClose={() => setPendingUpload(null)}
          lockedFolderName={lockedFolder?.name}
        />
      )}

      {/* Lock a whole folder */}
      {lockFolderTarget && (
        <LockFolderModal
          folder={lockFolderTarget}
          onConfirm={handleLockFolderConfirm}
          onClose={() => setLockFolderTarget(null)}
        />
      )}

      {progress && (
        <UploadProgressDialog files={progress.files} locked={progress.locked} />
      )}

      {/* Success confirmation (upload / locked download) */}
      {successDialog && (
        <SuccessDialog
          message={successDialog.message}
          detail={successDialog.detail}
          onClose={() => setSuccessDialog(null)}
        />
      )}

      {/* Lock an existing file */}
      {lockTarget && (
        <LockFileModal
          document={lockTarget}
          onConfirm={handleLockConfirm}
          onClose={() => setLockTarget(null)}
        />
      )}

      {/* File preview */}
      {preview && (
        <PreviewModal
          document={preview.doc}
          kind={preview.kind}
          url={preview.url}
          text={preview.text}
          truncated={preview.truncated}
          decrypted={!!preview.blob}
          onDownload={handlePreviewDownload}
          onClose={closePreview}
        />
      )}

      {/* ClamAV found a virus in an unlocked file: continue or cancel */}
      {virusWarning && (
        <VirusWarningModal
          threats={[
            {
              fileName: virusWarning.doc.display_name,
              signature: virusWarning.signature,
            },
          ]}
          purpose={virusWarning.purpose}
          onCancel={() => setVirusWarning(null)}
          onContinue={() => {
            const { doc, purpose } = virusWarning;
            setVirusWarning(null);
            if (purpose === "download") void handleDownload(doc, true);
            else void handleView(doc, true);
          }}
        />
      )}

      {uploadThreats.length > 0 && (
        <VirusWarningModal
          purpose="upload"
          threats={uploadThreats}
          onCancel={() => setUploadThreats([])}
        />
      )}

      {/* Password prompt for a locked file */}
      {unlockTarget && (
        <UnlockModal
          document={unlockTarget}
          purpose={unlockPurpose}
          onUnlock={handleUnlock}
          onClose={() => setUnlockTarget(null)}
        />
      )}

      {/* Create Folder Modal */}
      {createFolderOpen && (
        <RenameModal
          title="New Folder"
          currentName=""
          onConfirm={handleCreateFolder}
          onClose={() => setCreateFolderOpen(false)}
        />
      )}

      {/* Rename Modal */}
      {renameTarget && (
        <RenameModal
          title={`Rename ${renameTarget.type}`}
          currentName={
            renameTarget.type === "folder"
              ? renameTarget.item.name
              : renameTarget.item.display_name
          }
          extension={
            renameTarget.type === "file" &&
            renameTarget.item.display_name.includes(".")
              ? `.${renameTarget.item.display_name.split(".").pop()}`
              : undefined
          }
          onConfirm={handleRenameConfirm}
          onClose={() => setRenameTarget(null)}
        />
      )}

      {/* Delete Confirmation Modal */}
      {deleteTarget && (
        <ConfirmModal
          title={`Delete ${deleteTarget.type}`}
          description={
            deleteTarget.type === "folder"
              ? `"${deleteTarget.item.name}" and all files and folders inside it will be deleted. This cannot be undone`
              : `"${deleteTarget?.item.display_name}" will be permanently deleted. This cannot be undone.`
          }
          onConfirm={handleDeleteConfirm}
          onClose={() => setDeleteTarget(null)}
        />
      )}

      {/* Move Modal */}
      {moveTarget && (
        <MoveModal
          idToken={idToken}
          moveTarget={moveTarget}
          onClose={() => setMoveTarget(null)}
          onMoved={handleMoved}
        />
      )}
    </div>
  );
}
