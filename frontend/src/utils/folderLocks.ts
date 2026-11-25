/**
 * Locked folders, browser side.
 *
 * A locked folder covers itself and its subfolders. Every file in it is encrypted
 * with the folder password and carries the folder's public salt, so one key opens
 * them all. These helpers only read the public folder data.
 */

import type { Document, Folder } from "../types";

/** The nearest locked folder at or above folderId (the folder itself counts), or null. */
export function lockedFolderAt(
  folderId: string | null | undefined,
  folders: Folder[],
): Folder | null {
  const seen = new Set<string>();
  let currentId = folderId ?? undefined;
  while (currentId && !seen.has(currentId)) {
    seen.add(currentId);
    const folder = folders.find((f) => f.folder_id === currentId);
    if (!folder) return null;
    if (folder.is_locked) return folder;
    currentId = folder.parent_folder_id;
  }
  return null;
}

/** True when the file is locked with this folder's password (same salt). */
export function usesFolderLock(doc: Document, folder: Folder): boolean {
  return (
    !!doc.is_locked &&
    !!doc.lock_kdf &&
    !!folder.lock_kdf &&
    doc.lock_kdf.salt === folder.lock_kdf.salt
  );
}

/** Whether the user may rename, move or delete this folder (the server checks it too). */
export function canManageFolder(
  folder: Folder,
  userEmail: string,
  isAdmin: boolean,
): boolean {
  return !folder.is_locked || isAdmin || folder.created_by === userEmail;
}
