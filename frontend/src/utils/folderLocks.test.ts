import { describe, expect, it } from "vitest";
import type { Document, Folder } from "../types";
import { canManageFolder, lockedFolderAt, usesFolderLock } from "./folderLocks";

const kdf = (salt: string) => ({
  version: 1 as const,
  kdf: "PBKDF2-SHA256" as const,
  iterations: 600000,
  salt,
});

function folder(id: string, extra: Partial<Folder> = {}): Folder {
  return {
    folder_id: id,
    name: id,
    department: "ops",
    created_by: "owner@x",
    created_by_name: "Owner",
    created_at: "2026-11-25T00:00:00Z",
    ...extra,
  };
}

const folders = [
  folder("top", { is_locked: true, lock_kdf: kdf("SALT") }),
  folder("sub", { parent_folder_id: "top" }),
  folder("deep", { parent_folder_id: "sub" }),
  folder("free"),
];

describe("lockedFolderAt", () => {
  it("finds the locked folder itself, and the locked ancestor of a subfolder", () => {
    expect(lockedFolderAt("top", folders)?.folder_id).toBe("top");
    expect(lockedFolderAt("sub", folders)?.folder_id).toBe("top");
    expect(lockedFolderAt("deep", folders)?.folder_id).toBe("top");
  });

  it("returns null for the root, an unlocked folder and an unknown folder", () => {
    expect(lockedFolderAt(null, folders)).toBeNull();
    expect(lockedFolderAt(undefined, folders)).toBeNull();
    expect(lockedFolderAt("free", folders)).toBeNull();
    expect(lockedFolderAt("nope", folders)).toBeNull();
  });

  it("does not loop forever on a broken parent chain", () => {
    const loop = [
      folder("a", { parent_folder_id: "b" }),
      folder("b", { parent_folder_id: "a" }),
    ];
    expect(lockedFolderAt("a", loop)).toBeNull();
  });
});

describe("usesFolderLock", () => {
  const doc = (salt: string | null, locked = true): Document =>
    ({
      file_id: "f",
      is_locked: locked,
      lock_kdf: salt ? kdf(salt) : undefined,
    }) as Document;

  it("is true only for a locked file with the folder's salt", () => {
    expect(usesFolderLock(doc("SALT"), folders[0])).toBe(true);
    expect(usesFolderLock(doc("OTHER"), folders[0])).toBe(false);
    expect(usesFolderLock(doc("SALT", false), folders[0])).toBe(false);
    expect(usesFolderLock(doc(null), folders[0])).toBe(false);
  });
});

describe("canManageFolder", () => {
  it("lets anyone manage an unlocked folder", () => {
    expect(canManageFolder(folders[3], "other@x", false)).toBe(true);
  });

  it("limits a locked folder to its owner and administrators", () => {
    expect(canManageFolder(folders[0], "other@x", false)).toBe(false);
    expect(canManageFolder(folders[0], "owner@x", false)).toBe(true);
    expect(canManageFolder(folders[0], "other@x", true)).toBe(true);
  });
});
