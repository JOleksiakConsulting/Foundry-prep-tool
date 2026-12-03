// Functions that run in the Foundry tab. A // @name comment separates the sections.

// @name LOGIN
async ({ userName, password }) => {
  const user = game.users.getName(userName);
  if (!user) return { ok: false, error: `No user named ${userName} in the world` };
  if (user.active) return { ok: false, error: `${userName} is already logged in from another tab` };
  const r = await fetch(foundry.utils.getRoute("join"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ userId: user.id, password, action: "join" })
  });
  const text = await r.text();
  if (!r.ok) return { ok: false, error: `Login rejected (${r.status}): ${text}` };
  return { ok: true, redirect: JSON.parse(text).redirect ?? foundry.utils.getRoute("game") };
}

// @name OTHER_USERS
() => game.users
  .filter(u => u.active && u.id !== game.user.id)
  .map(u => ({ name: u.name, isGM: u.isGM }))

// @name DOCTOR
() => {
  const roles = globalThis.CONST?.USER_ROLES ?? globalThis.foundry?.CONST?.USER_ROLES ?? {};
  const roleName = Object.entries(roles).find(([, value]) => value === game.user.role)?.[0]
    ?? String(game.user.role);
  const system = game.system;
  let noCanvas = false;
  try {
    noCanvas = game.settings.get("core", "noCanvas") === true;
  } catch (error) {
    noCanvas = localStorage.getItem("core.noCanvas") === "true";
  }
  const modules = [...game.modules.values()].filter((module) => module.active).map((module) => module.id);
  return {
    foundry: game.version ?? game.release?.version ?? null,
    world: game.world?.id ?? null,
    system: `${system.id} ${system.version ?? ""}`.trim(),
    user: game.user.name,
    role: roleName,
    noCanvas,
    modules
  };
}

// @name SCHEMA
({ documentName, type }) => {
  const types = game.documentTypes?.[documentName] ?? [];
  if (!types.includes(type)) {
    return { error: `Unknown type ${type} for ${documentName}. Available: ${types.join(", ")}` };
  }
  const cls = CONFIG[documentName].documentClass;
  return { data: new cls({ name: "_", type }).toObject() };
}

// @name LIST
({ documentName, folder, type }) => {
  let docs = [...game.collections.get(documentName)];
  if (type) docs = docs.filter((doc) => doc.type === type);
  if (folder) docs = docs.filter((doc) => (doc.folder?.name ?? null) === folder);
  return docs.map((doc) => ({
    _id: doc.id,
    name: doc.name,
    type: doc.type ?? null,
    folder: doc.folder?.name ?? null
  }));
}

// @name GET
async ({ uuid, documentName, id }) => {
  let doc = null;
  if (uuid) doc = await fromUuid(uuid);
  else doc = game.collections.get(documentName)?.get(id) ?? null;
  if (!doc) return { error: "Document not found" };
  return { data: doc.toObject() };
}

// @name VALIDATE
({ documentName, data }) => {
  const embeddedKey = { Actor: "items", JournalEntry: "pages", Scene: "levels" }[documentName];
  const embeddedName = { Actor: "Item", JournalEntry: "JournalEntryPage", Scene: "Level" }[documentName];
  const { [embeddedKey]: embedded = [], ...base } = data;
  const cls = CONFIG[documentName].documentClass;
  const errors = [];
  const types = game.documentTypes?.[documentName];
  if (Array.isArray(types) && types.length && base.type && !types.includes(base.type)) {
    errors.push(`${documentName}: unknown type ${base.type}. Available: ${types.join(", ")}`);
  }
  if (!errors.length) {
    try { new cls(base, { strict: true }); }
    catch (e) { errors.push(`${documentName}: ${e.message}`); }
  }
  if (embeddedKey) {
    const embeddedTypes = game.documentTypes?.[embeddedName] ?? [];
    for (const entry of embedded) {
      if (entry.type && embeddedTypes.length && !embeddedTypes.includes(entry.type)) {
        errors.push(`${embeddedName} ${entry.name ?? entry._id}: unknown type ${entry.type}. Available: ${embeddedTypes.join(", ")}`);
        continue;
      }
      try { new CONFIG[embeddedName].documentClass(entry, { strict: true }); }
      catch (err) { errors.push(`${embeddedName} ${entry.name ?? entry._id}: ${err.message}`); }
    }
  }
  let foreignDocumentName = null;
  if (base._id) {
    for (const name of ["Actor", "Item", "JournalEntry", "Scene"]) {
      if (name === documentName) continue;
      if (game.collections.get(name)?.get(base._id)) {
        foreignDocumentName = name;
        errors.push(`${base._id} already exists as ${name}, but the file says ${documentName}`);
        break;
      }
    }
  }
  const existing = base._id ? game.collections.get(documentName)?.get(base._id) : null;
  const existingType = existing?.type ?? null;
  if (existing && base.type && existingType && existingType !== base.type) {
    errors.push(`${base._id} already exists as ${existingType}, but the file says ${base.type}`);
  }
  return { errors, exists: !!existing, existingType, foreignDocumentName };
}

// @name UPSERT
async ({ documentName, folder, data, failAfter }) => {
  const data_with = (base, embeddedKey, embedded) => {
    if (!embeddedKey) return base;
    return { ...base, [embeddedKey]: embedded };
  };
  let doc = null;
  const steps = [];
  try {
    const embeddedKey = { Actor: "items", JournalEntry: "pages", Scene: "levels" }[documentName];
    const embeddedName = { Actor: "Item", JournalEntry: "JournalEntryPage", Scene: "Level" }[documentName];
    const { [embeddedKey]: embedded = [], ...base } = data;
    const cls = CONFIG[documentName].documentClass;
    const collection = game.collections.get(documentName);

    for (const name of ["Actor", "Item", "JournalEntry", "Scene"]) {
      if (name === documentName) continue;
      const foreign = game.collections.get(name)?.get(base._id);
      if (foreign) throw new Error(`${base._id} already exists as ${name}, but the file says ${documentName}`);
    }

    doc = collection.get(base._id) ?? null;
    if (doc && base.type && doc.type !== base.type) {
      throw new Error(`${base._id} already exists as ${doc.type}, but the file says ${base.type}`);
    }

    if (folder) {
      let folderDoc = game.folders.find((entry) => entry.type === documentName && entry.name === folder);
      folderDoc ??= await CONFIG.Folder.documentClass.create({ name: folder, type: documentName });
      base.folder = folderDoc.id;
    }

    if (!doc) {
      if (documentName === "Scene" && embedded.length) {
        // Without a canvas, Foundry makes no thumbnail, and without initialLevel the scene does not know which level to show.
        base.initialLevel ??= embedded[0]._id;
        base.thumb ??= embedded[0].background?.src ?? null;
      }
      doc = await cls.create(data_with(base, embeddedKey, embedded), { keepId: true });
      steps.push("create");
      return { action: "created", steps, id: doc.id, uuid: doc.uuid, type: doc.type };
    }

    const updateData = { ...base };
    delete updateData._id;
    if (updateData.type === doc.type) delete updateData.type;
    if (documentName === "Scene" && embedded.length) {
      const src = embedded[0]?.background?.src;
      if (typeof src === "string" && src) updateData.thumb = src;
    }
    await doc.update(updateData);
    steps.push("update");
    if (failAfter === "update") throw new Error("debug-fail-after update");
    if (embeddedKey && embedded.length) {
      const coll = doc[embeddedKey];
      const toCreate = embedded.filter((entry) => !coll.has(entry._id));
      const toUpdate = embedded.filter((entry) => coll.has(entry._id));
      if (toCreate.length) {
        await doc.createEmbeddedDocuments(embeddedName, toCreate, { keepId: true });
        steps.push("createEmbedded");
        if (failAfter === "createEmbedded") throw new Error("debug-fail-after createEmbedded");
      }
      if (toUpdate.length) {
        await doc.updateEmbeddedDocuments(embeddedName, toUpdate);
        steps.push("updateEmbedded");
        if (failAfter === "updateEmbedded") throw new Error("debug-fail-after updateEmbedded");
      }
    }
    return { action: "updated", steps, id: doc.id, uuid: doc.uuid, type: doc.type };
  } catch (err) {
    return {
      error: String(err?.message ?? err),
      stepsDone: steps,
      id: doc?.id ?? null,
      uuid: doc?.uuid ?? null,
      type: doc?.type ?? null
    };
  }
}

// @name AGENT_STATE
(id) => {
  const doc = game.actors.get(id);
  if (!doc) return { ready: false, count: 0, ids: [] };
  const items = doc.items.filter((item) =>
    item.getFlag("deltagreen", "SystemName") === "unarmed-attack" || item.name === "Unarmed Attack"
  );
  const flagged = items.filter((item) => item.getFlag("deltagreen", "SystemName") === "unarmed-attack");
  return {
    ready: items.length === 1 && flagged.length === 1,
    count: items.length,
    ids: items.map((item) => item.id)
  };
}

// @name VEHICLE_STATE
(id) => {
  const doc = game.actors.get(id);
  if (!doc) return { ready: false, count: 0, ids: [], anyNamed: 0, actorFlag: false };
  const named = doc.items.filter((item) => item.name === "Vehicle Frame");
  const frames = named.filter((item) => item.getFlag("deltagreen", "AutoAdded") === true);
  const actorFlag = doc.getFlag("deltagreen", "DefaultVehicleArmorAdded") === true;
  return {
    ready: frames.length === 1 && actorFlag,
    count: frames.length,
    ids: frames.map((item) => item.id),
    anyNamed: named.length,
    actorFlag
  };
}

// @name WORLD_FRAMES
() => game.items
  .filter((item) => item.name === "Vehicle Frame" && item.type === "armor")
  .map((item) => item.id)

// @name CALL_UNARMED
async (id) => {
  const doc = game.actors.get(id);
  if (!doc || typeof doc.AddUnarmedAttackItemIfMissing !== "function") {
    return { ok: false, error: "Method AddUnarmedAttackItemIfMissing not found" };
  }
  await doc.AddUnarmedAttackItemIfMissing();
  return { ok: true };
}

// @name CALL_VEHICLE
async (id) => {
  const doc = game.actors.get(id);
  if (!doc || typeof doc.AddBaseVehicleItemsIfMissing !== "function") {
    return { ok: false, error: "Method AddBaseVehicleItemsIfMissing not found" };
  }
  if (doc.items.some((item) => item.name === "Vehicle Frame")) {
    return { ok: false, skipped: true };
  }
  await doc.AddBaseVehicleItemsIfMissing();
  return { ok: true };
}

// @name DELETE_FRAMES
async (keepIds) => {
  const keep = new Set(keepIds ?? []);
  const extra = game.items.filter((item) =>
    item.name === "Vehicle Frame" && item.type === "armor" && !keep.has(item.id)
  );
  const ids = extra.map((item) => item.id);
  if (ids.length) await CONFIG.Item.documentClass.deleteDocuments(ids);
  return ids;
}

// @name DELETE_CREATED
async ({ documents, folderName }) => {
  const deleted = [];
  for (const entry of documents) {
    const doc = game.collections.get(entry.documentName)?.get(entry.id);
    if (!doc) continue;
    await doc.delete();
    deleted.push(entry.id);
  }
  const removedFolders = [];
  if (folderName) {
    const folders = game.folders.filter((folder) => folder.name === folderName);
    for (const folder of folders) {
      const contents = game.collections.get(folder.type)?.filter((doc) => doc.folder?.id === folder.id) ?? [];
      const children = game.folders.filter((entry) => entry.folder?.id === folder.id);
      if (contents.length === 0 && children.length === 0) {
        await folder.delete();
        removedFolders.push(folder.id);
      }
    }
  }
  return { deleted, removedFolders };
}

// @name LIST_REMOTE
async ({ dirs }) => {
  const FilePicker = globalThis.foundry?.applications?.apps?.FilePicker ?? globalThis.FilePicker;
  const Picker = FilePicker?.implementation ?? FilePicker;
  if (!Picker?.browse) return { error: "FilePicker.browse not found", files: [] };
  const files = [];
  for (const dir of dirs ?? []) {
    try {
      const result = await Picker.browse("data", dir);
      for (const file of result?.files ?? []) files.push(file);
    } catch (error) {
      // The directory does not exist yet. The upload creates it.
    }
  }
  return { files };
}

// @name UPLOAD_ASSET
async ({ target, name, base64 }) => {
  const FilePicker = globalThis.foundry?.applications?.apps?.FilePicker ?? globalThis.FilePicker;
  const Picker = FilePicker?.implementation ?? FilePicker;
  if (!Picker?.upload) return { error: "FilePicker.upload not found" };
  const raw = atob(base64);
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
  const ext = name.split(".").pop()?.toLowerCase();
  const mime = {
    png: "image/png",
    jpg: "image/jpeg",
    jpeg: "image/jpeg",
    webp: "image/webp",
    gif: "image/gif",
    svg: "image/svg+xml"
  }[ext] ?? "application/octet-stream";
  const file = new File([bytes], name, { type: mime });
  try {
    const result = await Picker.upload("data", target, file, {}, { notify: false });
    if (result?.error) return { error: String(result.error) };
    return { path: result?.path ?? `${target}/${name}` };
  } catch (error) {
    return { error: String(error?.message ?? error) };
  }
}
