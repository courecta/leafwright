// Shapes from Overleaf's joinProjectResponse — ported from overleaf-mcp (AGPL-3.0-or-later)

export interface DocEntity {
  _id: string;
  name: string;
}

export interface FileRefEntity {
  _id: string;
  name: string;
}

export interface FolderEntity {
  _id: string;
  name: string;
  docs: DocEntity[];
  fileRefs: FileRefEntity[];
  folders: FolderEntity[];
}

export interface ProjectEntity {
  _id: string;
  name: string;
  rootDoc_id?: string;
  rootFolder: FolderEntity[];
  compiler?: string;
  features?: { trackChanges?: boolean; trackChangesVisible?: boolean } & Record<string, unknown>;
}

export type FlatEntity = { kind: "doc" | "file" | "folder"; _id: string; path: string; name: string };

export function flattenTree(root: FolderEntity, prefix = "", out: FlatEntity[] = []): FlatEntity[] {
  for (const folder of root.folders) {
    const path = prefix ? `${prefix}/${folder.name}` : folder.name;
    out.push({ kind: "folder", _id: folder._id, path, name: folder.name });
    flattenTree(folder, path, out);
  }
  for (const doc of root.docs) {
    const path = prefix ? `${prefix}/${doc.name}` : doc.name;
    out.push({ kind: "doc", _id: doc._id, path, name: doc.name });
  }
  for (const file of root.fileRefs) {
    const path = prefix ? `${prefix}/${file.name}` : file.name;
    out.push({ kind: "file", _id: file._id, path, name: file.name });
  }
  return out;
}
