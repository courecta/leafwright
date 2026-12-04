# Protocol Notes

Running notes from verifying §6 of DOC.md against live Overleaf (August 2026).

## Verified Working

### Socket.IO 0.9 Wire Format
- Handshake: `GET /socket.io/1/?projectId=<id>&t=<timestamp>` with Cookie + Origin headers
- Response: `<sid>:<heartbeat-timeout>:<close-timeout>:<transports>`
- WebSocket upgrade to: `wss://<host>/socket.io/1/websocket/<sid>`
- GCLB cookie merge: extract Set-Cookie from handshake, merge into WS upgrade Cookie header
- Frame: `<type>:<id>:<endpoint>:<data>` — all working as documented

### Key Events
| Event | Direction | Status | Notes |
|---|---|---|---|
| `joinProject` | C→S | ✅ | Enter project room |
| `joinProjectResponse` | S→C | ✅ | Returns `{ publicId, protocolVersion, project }` |
| `joinDoc` | C→S | ✅ | Returns `{ docLines, version, updates, ranges }` |
| `leaveDoc` | C→S | ✅ | Must call before re-joining same doc |
| `applyOtUpdate` | C→S | ✅ | `{ doc, op, v, lastV?, hash? }` — NO meta field |
| `otUpdateApplied` | S→C | ✅ | Broadcast of ANY client's op (see below) |
| `connectionAccepted` | S→C | ✅ | Gives connection id |

### Remote edit event shape (otUpdateApplied)

When ANY client (including us) applies an op, all other clients in the room receive:

```json
{
  "doc": "<doc_id>",
  "op": [{ "p": 5309, "i": "'\\n" }],
  "v": 43,
  "meta": {
    "source": "P.T592BQF1HS-ktN-UEBdv",
    "user_id": "67cf2e610e68c5a486990731",
    "ts": 1786046048818
  },
  "hash": "6fea8997bbf4b96733fe52fb94ebc24a5fa04def",
  "lastV": 43
}
```

- `v`: BASE version the op applies to (same semantics as applyOtUpdate's v)
- `lastV`: base version of the PREVIOUS op (for continuity tracking)
- `meta.source`: publicId of the originator — compare against your own to filter out your own ops
- `hash`: SHA1 blob hash of post-edit content (git-blob format)
- `op`: the actual OT ops applied

**To distinguish your own ops:** check `meta.source !== socket.publicId`

**IMPORTANT — version semantics:** ShareJS bumps the document version by **1 per applied update**, regardless of how many op components are in the array. So the new version after a remote op is `v + 1`, NOT `v + op.length`. (Verified: a 2-component op still advances by exactly 1.)

**IMPORTANT — op text is RAW Unicode:** `otUpdateApplied` broadcast op `i`/`d` strings are **not** Latin-1-packed like `joinDoc` doc lines. Do NOT decode them — doing so truncates non-ASCII characters (e.g. ☕ U+2615 → byte 0x15). Only `joinDoc` lines use the `decodePackedUtf8`/`decodeWireText` latin1→utf8 transform (server packs them via `encodeForWebsockets`).

### applyOtUpdate Format
```
{ doc: string, op: [{ p: number, i?: string, d?: string }], v: number, lastV?: number, hash?: string }
```

**Include `lastV` and `hash`** for seamless browser coexistence. Without them, the browser's ShareJS client detects version divergence and forces a "stale file, reload". With them, edits sync cleanly.

**CRITICAL**: Do NOT include `meta` field. Server rejects: `"Unrecognized keys: \"source\", \"ts\", \"user_id\""`.

#### hash computation
```
hash = sha1("blob " + postEditContent.length + "\x00" + postEditContent)
```
This is a git-blob-format SHA1 of the **post-edit** full document content (after applying the op). References Overleaf's `ShareJsDocs.js#L78` and `sharejs.js#L1288`.

#### lastV
`lastV` = the last version the client confirmed synced (typically equal to `v` when in sync). See overleaf-workshop's `UpdateSchema`: `lastV?: number, //last version number`.

#### Line joining
Document content MUST be reconstructed as `docLines.join('\n')` — NOT `join('')`. The hash must be computed over the joined-with-newlines content to match what the server/browser compute.

### OT Op Format
```typescript
{ p: number; i?: string; d?: string }
// p = absolute position, i = insert text, d = delete text
```
- Positions are absolute (not retain-based like standard ShareJS)
- Array of ops applied left-to-right against document at base version `v`
- `decodePackedUtf8`: docLines come as latin1-encoded UTF-8; convert via `Buffer.from(line, "latin1").toString("utf8")`

### File Tree (joinProjectResponse.project)
```typescript
{
  _id: string;
  name: string;
  rootDoc_id: string;
  rootFolder: Array<{
    _id: string; name: string;
    docs: Array<{ _id: string; name: string }>;
    fileRefs: Array<{ _id: string; name: string }>;
    folders: Folder[];
  }>;
  compiler?: string;
  features?: { trackChanges?: boolean; trackChangesVisible?: boolean };
}
```

### Document IDs
- NOT in the URL (newer Overleaf versions)
- Get from `joinProjectResponse.project.rootFolder[].docs[]._id`
- Root doc: `project.rootDoc_id`

### Behavior Notes
- **joinDoc twice**: Server disconnects if you join a doc you're already subscribed to. Must `leaveDoc` first.
- **Version tracking**: Each accepted op increments version by 1
- **otUpdateApplied**: Fires for our own ops with the BASE version (not the new version)
- **Disconnect frame**: Server may send type-0 (disconnect) frame after certain operations without fully closing the WS
- **protocolVersion**: Currently 2

## Open Questions (status)

- [x] **Project-structure change events — RESOLVED (verified live, M4)**
  ```
  reciveNewDoc:     [parentFolderId, {name, _id}, "editor", userId]
  reciveNewFile:    [parentFolderId, {name, _id}, ...]      (binary fileRef)
  reciveNewFolder:  [parentFolderId, {name, _id}, ...]
  reciveEntityRename:[entityId, newName]
  reciveEntityMove: [entityId, destFolderId]
  removeEntity:     [entityId, "editor"]
  ```
- [ ] Self-hosted CE protocol drift from hosted — §18.3 (not yet verified; needs CE harness)
- [ ] Track-changes `meta.tc` mechanism — not implemented (server rejects `meta` on `applyOtUpdate`)

## Verified REST endpoints (used by init / structure / binary sync)
| Purpose | Endpoint |
|---|---|
| List projects | `POST /api/project` (body `{}`, `X-CSRF-Token`) |
| Create doc | `POST /project/{id}/doc` `{name, parent_folder_id}` |
| Rename doc/folder/file | `POST /project/{id}/{type}/{entityId}/rename` `{name}` |
| Delete doc/folder/file | `DELETE /project/{id}/{type}/{entityId}` |
| Upload binary | `POST /project/{id}/upload?folder_id={parent}` (multipart: `targetFolderId`, `name`, `type`, `qqfile`) |
| Download binary | `GET /project/{id}/file/{fileId}` |

## Test Results Summary

| Test | Result |
|---|---|
| Cookie auth | ✅ Valid |
| Socket handshake | ✅ Connected |
| joinProject | ✅ publicId + protocolVersion + file tree |
| joinDoc | ✅ Text + version returned |
| UTF-8 packed decode | ✅ Special chars correct |
| applyOtUpdate (insert) | ✅ Accepted, version bumped |
| otUpdateApplied event | ✅ Received after our op |
| applyOtUpdate (revert) | ✅ Accepted |
| otUpdate event | ✅ Received (broadcast) |
