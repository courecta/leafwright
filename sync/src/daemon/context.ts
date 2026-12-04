// State shared by the parts of a project's sync: the mirrored Overleaf tree, the
// per-doc engines, the session, and the helpers every part needs. One per project.

import { resolve } from "node:path";
import type { StoredCookie } from "../connection/cookieStore.js";
import type { FolderEntity } from "../connection/projectTypes.js";
import { relPath } from "../reconciliation/startup.js";
import type { DocSyncEngine } from "../sync_engine/doc_sync.js";
import { IgnoreMatcher } from "../watcher/ignore.js";
import { ProjectTree } from "./project_tree.js";

export interface DaemonConfig {
  server: string;
  project_id: string;
  watch_dir: string;
  watch_globs: string[];
  debounce_ms: number;
}

export class SyncContext {
  readonly mirror = new ProjectTree();
  readonly engines = new Map<string, DocSyncEngine>();
  readonly ignore: IgnoreMatcher;
  identity: StoredCookie | null = null;
  rootFolderId: string | null = null;

  constructor(readonly config: DaemonConfig) {
    this.ignore = new IgnoreMatcher(config.watch_dir);
  }

  /** Absolute path of a project-relative path. */
  absLocal(path: string): string {
    return resolve(this.config.watch_dir, path);
  }

  /** Project-relative path (forward slashes) of an absolute one. */
  rel(filePath: string): string {
    return relPath(this.config.watch_dir, filePath);
  }

  /** True if rel is, or lies under, an entity that exists in the Overleaf project. */
  isTracked(rel: string): boolean {
    // Every folder holding a tracked entity is itself an entity, so "rel or something
    // under it is tracked" is just "rel is in the tree". Runs on every watcher event.
    return this.mirror.atPath(rel) !== undefined;
  }

  /**
   * Should a local path be kept out of Overleaf? Only untracked paths can be
   * ignored: anything already in the project keeps syncing (see ignore.ts).
   */
  isLocallyIgnored(rel: string, isDir?: boolean): boolean {
    if (!rel || rel === ".") return false;
    return !this.isTracked(rel) && this.ignore.ignores(rel, isDir);
  }

  /** Add a folder of Overleaf's project tree (and everything in it) to the mirror. */
  buildMirror(folder: FolderEntity, parentPath: string, parentId: string | null): void {
    const isRoot = folder._id === this.rootFolderId;
    const folderPath = isRoot ? "" : parentPath ? `${parentPath}/${folder.name}` : folder.name;
    if (!isRoot) {
      this.mirror.set(folder._id, { id: folder._id, kind: "folder", name: folder.name, path: folderPath, parentId });
    }
    for (const doc of folder.docs) {
      const path = folderPath ? `${folderPath}/${doc.name}` : doc.name;
      this.mirror.set(doc._id, { id: doc._id, kind: "doc", name: doc.name, path, parentId: folder._id });
    }
    for (const ref of folder.fileRefs) {
      const path = folderPath ? `${folderPath}/${ref.name}` : ref.name;
      this.mirror.set(ref._id, { id: ref._id, kind: "file", name: ref.name, path, parentId: folder._id });
    }
    for (const sub of folder.folders) {
      this.buildMirror(sub, folderPath, folder._id);
    }
  }
}
