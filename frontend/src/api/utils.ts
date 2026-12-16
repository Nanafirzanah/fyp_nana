/**
 * Shared API util across API client files.
 */

import { toast } from "sonner";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL as string;

export function getApiBaseUrl(): string {
  return API_BASE_URL;
}

export function authHeaders(idToken: string): HeadersInit {
  return { Authorization: `Bearer ${idToken}` };
}

export async function handleResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    if (response.status === 401) {
      toast.error("Your session has expired. Please refresh the page.");
    }
    const body = await response.json().catch(() => null);
    const detail = body?.detail ?? response.statusText;
    throw new Error(`${response.status}: ${detail}`);
  }
  return response.json();
}

/**
 * POST a form and report how much of it has been sent. fetch() cannot report
 * upload progress, so this uses XMLHttpRequest with the same error handling.
 */
export function postForm<T>(
  url: string,
  idToken: string,
  body: FormData,
  onSent?: (fraction: number) => void,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("Authorization", `Bearer ${idToken}`);
    if (onSent) {
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) onSent(e.loaded / e.total);
      };
      xhr.upload.onload = () => onSent(1);
    }
    xhr.onload = () => {
      const response = new Response(xhr.responseText, {
        status: xhr.status,
        statusText: xhr.statusText,
      });
      resolve(handleResponse<T>(response));
    };
    xhr.onerror = () => reject(new TypeError("Network request failed"));
    xhr.send(body);
  });
}
