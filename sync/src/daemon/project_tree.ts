// The Overleaf project's tree as the daemon mirrors it: every doc, file and folder
// with its path relative to the watch directory, indexed by id AND by path.
//
// Lookups by path happen on every watcher event and once per local file at startup;
// scanning all entities for each made those O(N) (O(N^2) at startup) and allocated a
// copy of the tree each time. The path index makes them O(1).

export interface MirrorEntity {
  id: string;
  kind: "doc" | "file" | "folder";
  name: string;
  path: string; // relative to watch_dir (forward slashes); "" for the root folder
  parentId: string | null;
}

export class ProjectTree {
  private readonly byId = new Map<string, MirrorEntity>();
  private readonly byPath = new Map<string, string>();

  get size(): number {
    return this.byId.size;
  }

  get(id: string): MirrorEntity | undefined {
    return this.byId.get(id);
  }

  /** The entity at a path, if the project has one there (a folder path counts). */
  atPath(path: string): MirrorEntity | undefined {
    const id = this.byPath.get(path);
    return id === undefined ? undefined : this.byId.get(id);
  }

  set(id: string, entity: MirrorEntity): this {
    const old = this.byId.get(id);
    if (old && this.byPath.get(old.path) === id) this.byPath.delete(old.path);
    this.byId.set(id, entity);
    this.byPath.set(entity.path, id);
    return this;
  }

  delete(id: string): boolean {
    const old = this.byId.get(id);
    if (!old) return false;
    if (this.byPath.get(old.path) === id) this.byPath.delete(old.path);
    return this.byId.delete(id);
  }

  clear(): void {
    this.byId.clear();
    this.byPath.clear();
  }

  values(): IterableIterator<MirrorEntity> {
    return this.byId.values();
  }

  [Symbol.iterator](): IterableIterator<[string, MirrorEntity]> {
    return this.byId.entries();
  }

  /** The entity at `path` and everything under it. */
  under(path: string): MirrorEntity[] {
    const prefix = path + "/";
    return [...this.byId.values()].filter((e) => e.path === path || e.path.startsWith(prefix));
  }

  /**
   * A rename or move: give the entity at `oldPath` and everything under it their new
   * paths, keeping the index in step. Returns the entities that moved.
   */
  rebase(oldPath: string, newPath: string): MirrorEntity[] {
    const moved = this.under(oldPath);
    for (const e of moved) {
      if (this.byPath.get(e.path) === e.id) this.byPath.delete(e.path);
    }
    for (const e of moved) {
      e.path = newPath + e.path.slice(oldPath.length);
      this.byPath.set(e.path, e.id);
    }
    return moved;
  }
}
