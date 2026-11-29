/**
 * API client for folder management endpoints.
 * API calls attach the Cognito ID token as Bearer header
 */

import type { Folder, FolderListResponse, LockPlanResponse } from "../types";
import { getApiBaseUrl, authHeaders, handleResponse } from "./utils";

// CREATE
export async function createFolder(
  idToken: string,
  name: string,
  parentFolderId?: string,
): Promise<Folder> {
  const response = await fetch(`${getApiBaseUrl()}/folders`, {
    method: "POST",
    headers: {
      ...authHeaders(idToken),
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ name, parent_folder_id: parentFolderId ?? null }),
  });
  return handleResponse<Folder>(response);
}

// LIST

export async function listFolders(
  idToken: string,
  parentFolderId?: string,
  flat?: boolean,
): Promise<FolderListResponse> {
  const url = new URL(`${getApiBaseUrl()}/folders`);
  if (parentFolderId) url.searchParams.set("parent_folder_id", parentFolderId);
  if (flat) url.searchParams.set("flat", "true");

  const response = await fetch(url.toString(), {
    headers: authHeaders(idToken),
  });
  return handleResponse<FolderListResponse>(response);
}

// RENAME

export async function renameFolder(
  idToken: string,
  folderId: string,
  name: string,
): Promise<{ folder_id: string; name: string }> {
  const response = await fetch(
    `${getApiBaseUrl()}/folders/${folderId}/rename`,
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

export async function deleteFolder(
  idToken: string,
  folderId: string,
): Promise<{ folder_id: string; deleted: boolean; files_deleted: number }> {
  const response = await fetch(`${getApiBaseUrl()}/folders/${folderId}`, {
    method: "DELETE",
    headers: authHeaders(idToken),
  });
  return handleResponse(response);
}

// LOCK A FOLDER
//
// Locking a folder that already holds files: ask for the plan, lock each listed file
// with the folder password (lockDocument), then finish with lockFolder. The server only
// finishes when no unlocked file is left, so a locked folder never holds plaintext.

export async function getLockPlan(
  idToken: string,
  folderId: string,
): Promise<LockPlanResponse> {
  const response = await fetch(
    `${getApiBaseUrl()}/folders/${folderId}/lock-plan`,
    { headers: authHeaders(idToken) },
  );
  return handleResponse<LockPlanResponse>(response);
}

/** Only the verifier and the public key settings are sent; the password never is. */
export async function lockFolder(
  idToken: string,
  folderId: string,
  verifier: string,
  kdfSalt: string,
  kdfIterations: number,
): Promise<{ folder_id: string; is_locked: boolean }> {
  const response = await fetch(`${getApiBaseUrl()}/folders/${folderId}/lock`, {
    method: "POST",
    headers: { ...authHeaders(idToken), "Content-Type": "application/json" },
    body: JSON.stringify({
      verifier,
      kdf_salt: kdfSalt,
      kdf_iterations: kdfIterations,
    }),
  });
  return handleResponse(response);
}
