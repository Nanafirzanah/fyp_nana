/**
 * API client for doc management endpoints
 * All calls attach the Cognito ID token as Bearer header.
 * Base URL comes from the vite api base url env var
 */

import type {
  DocumentListResponse,
  DownloadResponse,
  MoveResponse,
  UploadResponse,
  UnlockResponse,
  LockResponse,
  ViewResponse,
  ScanReceipt,
} from "../types";
import { getApiBaseUrl, authHeaders, handleResponse } from "./utils";
import type { EncryptedFile } from "../crypto/lockCrypto";

// UPLOAD

export async function uploadDocument(
  idToken: string,
  file: File,
  folderId?: string,
): Promise<UploadResponse> {
  const formData = new FormData();
  formData.append("file", file);

  const url = new URL(`${getApiBaseUrl()}/documents/upload`);
  if (folderId) url.searchParams.set("folder_id", folderId);

  const response = await fetch(url.toString(), {
    method: "POST",
    headers: authHeaders(idToken),
    body: formData,
  });
  return handleResponse<UploadResponse>(response);
}

/**
 * Scan the original file before it is encrypted. The server cannot read a locked
 * file afterwards, so this is the only virus scan a locked file gets at upload.
 * Returns a single-use receipt that the locked upload must show. A virus is refused
 * with "422: ...".
 */
export async function scanDocument(
  idToken: string,
  file: File,
): Promise<ScanReceipt> {
  const formData = new FormData();
  formData.append("file", file);
  const response = await fetch(`${getApiBaseUrl()}/documents/scan`, {
    method: "POST",
    headers: authHeaders(idToken),
    body: formData,
  });
  return handleResponse<ScanReceipt>(response);
}

/**
 * Upload a file the browser has already encrypted. The body is ciphertext; only
 * the verifier and the public key-derivation parameters accompany it. The
 * password and the AES key are never sent.
 */
export async function uploadLockedDocument(
  idToken: string,
  file: File,
  encrypted: EncryptedFile,
  scanId: string,
  folderId?: string,
): Promise<UploadResponse> {
  const formData = new FormData();
  formData.append(
    "file",
    new Blob([encrypted.ciphertext], { type: "application/octet-stream" }),
    file.name,
  );
  formData.append("verifier", encrypted.verifier);
  formData.append("kdf_salt", encrypted.params.salt);
  formData.append("kdf_iterations", String(encrypted.params.iterations));
  formData.append("iv", encrypted.params.iv);
  formData.append(
    "original_content_type",
    file.type || "application/octet-stream",
  );
  formData.append("scan_id", scanId);

  const url = new URL(`${getApiBaseUrl()}/documents/upload-locked`);
  if (folderId) url.searchParams.set("folder_id", folderId);

  const response = await fetch(url.toString(), {
    method: "POST",
    headers: authHeaders(idToken),
    body: formData,
  });
  return handleResponse<UploadResponse>(response);
}

// LIST

export async function listDocuments(
  idToken: string,
  folderId?: string,
  flat?: boolean,
): Promise<DocumentListResponse> {
  const url = new URL(`${getApiBaseUrl()}/documents/list`);
  if (folderId) url.searchParams.set("folder_id", folderId);
  if (flat) url.searchParams.set("flat", "true");

  const response = await fetch(url.toString(), {
    headers: authHeaders(idToken),
  });
  return handleResponse<DocumentListResponse>(response);
}

// DOWNLOAD

export async function getDownloadUrl(
  idToken: string,
  fileId: string,
  allowInfected = false,
): Promise<DownloadResponse> {
  // The file is scanned first. If a virus is found the answer has infected: true and
  // no url; ask again with allowInfected = true if the user chooses to continue.
  const response = await fetch(
    `${getApiBaseUrl()}/documents/download/${fileId}${allowInfected ? "?allow_infected=true" : ""}`,
    {
      headers: authHeaders(idToken),
    },
  );
  return handleResponse<DownloadResponse>(response);
}

// VIEW (inline preview of an unlocked file)

export async function getViewUrl(
  idToken: string,
  fileId: string,
  allowInfected = false,
): Promise<ViewResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/documents/view/${fileId}${allowInfected ? "?allow_infected=true" : ""}`,
    {
      headers: authHeaders(idToken),
    },
  );
  return handleResponse<ViewResponse>(response);
}

// RENAME

export async function renameDocument(
  idToken: string,
  fileId: string,
  name: string,
): Promise<{ file_id: string; display_name: string }> {
  const response = await fetch(
    `${getApiBaseUrl()}/documents/${fileId}/rename`,
    {
      method: "PATCH",
      headers: {
        ...authHeaders(idToken),
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ name }),
    },
  );
  return handleResponse(response);
}

// DELETE

export async function deleteDocument(
  idToken: string,
  fileId: string,
): Promise<{ file_id: string; deleted: boolean }> {
  const response = await fetch(`${getApiBaseUrl()}/documents/${fileId}`, {
    method: "DELETE",
    headers: authHeaders(idToken),
  });
  return handleResponse(response);
}

// MOVE

export async function moveItems(
  idToken: string,
  fileIds: string[],
  folderIds: string[],
  destinationFolderId: string | null,
): Promise<MoveResponse> {
  const response = await fetch(`${getApiBaseUrl()}/documents/move`, {
    method: "POST",
    headers: {
      ...authHeaders(idToken),
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      file_ids: fileIds,
      folder_ids: folderIds,
      destination_folder_id: destinationFolderId,
    }),
  });
  return handleResponse<MoveResponse>(response);
}

// LOCK AN EXISTING FILE

/**
 * Replace an unprotected file with its encrypted version. Only the uploader may
 * do this. The password never leaves the browser; only the ciphertext, the
 * verifier and the public key-derivation parameters are sent.
 */
export async function lockDocument(
  idToken: string,
  fileId: string,
  fileName: string,
  encrypted: EncryptedFile,
): Promise<LockResponse> {
  const formData = new FormData();
  formData.append(
    "file",
    new Blob([encrypted.ciphertext], { type: "application/octet-stream" }),
    fileName,
  );
  formData.append("verifier", encrypted.verifier);
  formData.append("kdf_salt", encrypted.params.salt);
  formData.append("kdf_iterations", String(encrypted.params.iterations));
  formData.append("iv", encrypted.params.iv);

  const response = await fetch(`${getApiBaseUrl()}/documents/${fileId}/lock`, {
    method: "POST",
    headers: authHeaders(idToken),
    body: formData,
  });
  return handleResponse<LockResponse>(response);
}

// UNLOCK

/**
 * Prove knowledge of the file password by sending its verifier (the password
 * itself is never sent). On success the server returns the ciphertext URL + IV.
 * Failures throw "<status>: <message>", e.g. "403: Invalid password. 4 attempt(s) left."
 */
export async function unlockDocument(
  idToken: string,
  fileId: string,
  verifier: string,
): Promise<UnlockResponse> {
  const response = await fetch(`${getApiBaseUrl()}/documents/${fileId}/unlock`, {
    method: "POST",
    headers: { ...authHeaders(idToken), "Content-Type": "application/json" },
    body: JSON.stringify({ verifier }),
  });
  return handleResponse<UnlockResponse>(response);
}
