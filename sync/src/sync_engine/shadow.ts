import type { ShadowDoc } from "./types.js";

const docs = new Map<string, ShadowDoc>();

export function getShadow(docId: string): ShadowDoc | undefined {
  return docs.get(docId);
}

export function getAllShadows(): ShadowDoc[] {
  return [...docs.values()];
}

export function setShadow(doc: ShadowDoc): void {
  docs.set(doc.docId, doc);
}

export function hasShadow(docId: string): boolean {
  return docs.has(docId);
}

export function removeShadow(docId: string): void {
  docs.delete(docId);
}

export function clearShadows(): void {
  docs.clear();
}
