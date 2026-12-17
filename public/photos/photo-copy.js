"use strict";

// Rebuild the two photographic TIFF directories. Never copy offsets, maker notes or preview directories.
function cleanExif(bytes, rotated = false) {
  const input = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
  const little = input.getUint16(0) === 0x4949;
  const short = (i) => input.getUint16(i, little),
    long = (i) => input.getUint32(i, little);
  if ((!little && short(0) !== 0x4d4d) || short(2) !== 42) throw Error("Invalid EXIF");
  const basic = [],
    camera = [];
  let sub = 0;
  function read(offset, entries, allowed) {
    const count = short(offset);
    if (count > 1024 || offset + 2 + 12 * count > bytes.length) throw Error("Invalid directory");
    for (let i = offset + 2; i < offset + 2 + 12 * count; i += 12) {
      const tag = short(i),
        type = short(i + 2),
        n = long(i + 4);
      if (tag === 34665 && entries === basic) sub = long(i + 8);
      if (!allowed.includes(tag) || (rotated && tag === 274)) continue;
      const unit = [0, 1, 1, 2, 4, 8, 1, 1, 2, 4, 8][type];
      if (!unit || !n || n > 512) continue;
      const length = unit * n,
        start = length <= 4 ? i + 8 : long(i + 8);
      if (start + length > bytes.length) throw Error("Invalid EXIF value");
      entries.push({ header: bytes.subarray(i, i + 8), value: bytes.subarray(start, start + length) });
    }
  }
  read(long(4), basic, [271, 272, 274, 306, 33432]);
  if (sub)
    read(
      sub,
      camera,
      [
        33434, 33437, 34855, 34864, 34867, 36867, 36868, 36880, 36881, 36882, 37377, 37378, 37380, 37381,
        37383, 37385, 37386, 37520, 37521, 37522, 41987, 41989, 42035, 42036,
      ],
    );
  const cameraStart = 8 + 6 + 12 * (basic.length + Number(camera.length > 0));
  let tail = cameraStart + (camera.length ? 6 + 12 * camera.length : 0);
  const out = new Uint8Array(tail + [...basic, ...camera].reduce((sum, e) => sum + e.value.length + 1, 0));
  const view = new DataView(out.buffer);
  const put16 = (i, v) => view.setUint16(i, v, little),
    put32 = (i, v) => view.setUint32(i, v, little);
  out.set(bytes.subarray(0, 4));
  put32(4, 8);
  function write(at, entries) {
    put16(at, entries.length);
    let i = at + 2;
    for (const { header, value } of entries) {
      out.set(header, i);
      if (value.length <= 4) out.set(value, i + 8);
      else {
        put32(i + 8, tail);
        out.set(value, tail);
        tail += value.length + (value.length % 2);
      }
      i += 12;
    }
    return i;
  }
  const pointer = write(8, basic);
  if (camera.length) {
    put16(8, basic.length + 1);
    put16(pointer, 34665);
    put16(pointer + 2, 4);
    put32(pointer + 4, 1);
    put32(pointer + 8, cameraStart);
    write(cameraStart, camera);
  }
  return out.slice(0, tail);
}

const fourCC = (data, i) => String.fromCharCode(...data.subarray(i, i + 4));
function jpegParts(data) {
  const parts = [];
  let exif,
    i = 2,
    scanned = false;
  if (data[0] !== 255 || data[1] !== 216) throw Error("Invalid JPEG");
  while (i < data.length) {
    if (data[i] !== 255) throw Error("Invalid marker");
    while (data[i + 1] === 255) i++;
    const tag = data[i + 1];
    if (tag === 217 && scanned) return { parts: [...parts, data.subarray(i, i + 2)], exif };
    const n = data[i + 2] * 256 + data[i + 3],
      end = i + 2 + n;
    if (!(n >= 2 && end <= data.length)) throw Error("Invalid JPEG length");
    const code = fourCC(data, i + 4);
    if (tag === 225 && code === "Exif") exif = data.subarray(i + 10, end);
    if (tag === 218) {
      scanned = true;
      let j = end;
      while (
        j < data.length &&
        (data[j] !== 255 || data[j + 1] === 0 || (data[j + 1] >= 208 && data[j + 1] <= 215))
      )
        j++;
      parts.push(data.subarray(i, j));
      i = j;
      continue;
    }
    if (tag < 224 || (tag === 226 && code === "ICC_") || (tag === 238 && code === "Adob"))
      parts.push(data.subarray(i, end));
    i = end;
  }
  throw Error("Incomplete JPEG");
}

function makeJpeg(parts, exif, rotated) {
  const header = [Uint8Array.of(255, 216)];
  if (exif) {
    const clean = cleanExif(exif, rotated),
      n = clean.length + 8;
    if (n > 65535) throw Error("EXIF too large");
    header.push(Uint8Array.of(255, 225, n >> 8, n, 69, 120, 105, 102, 0, 0), clean);
  }
  return new Blob([...header, ...parts], { type: "image/jpeg" });
}

async function prepareJpeg(data, file) {
  const { parts, exif } = jpegParts(data);
  const original = makeJpeg(parts, exif, false);
  if (file.size <= 2_000_000 || !globalThis.createImageBitmap) return original;
  let image;
  const canvas = document.createElement("canvas");
  try {
    image = await createImageBitmap(original);
    const scale = Math.min(1, 4096 / Math.max(image.width, image.height));
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const ctx = canvas.getContext("2d");
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    const encoded = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.88));
    if (!encoded || encoded.type !== "image/jpeg") return original;
    const candidate = makeJpeg(jpegParts(new Uint8Array(await encoded.arrayBuffer())).parts, exif, true);
    if (candidate.size <= original.size * 0.85) return candidate;
  } catch {
    /* The metadata-cleaned JPEG is still available if the encoder fails. */
  } finally {
    image?.close();
    canvas.width = canvas.height = 0;
  }
  return original;
}

function cleanChunks(data, png) {
  const view = new DataView(data.buffer);
  const start = png ? 8 : 12;
  if (
    png
      ? view.getUint32(0) !== 0x89504e47 || view.getUint32(4) !== 0x0d0a1a0a
      : fourCC(data, 0) !== "RIFF" || fourCC(data, 8) !== "WEBP"
  )
    throw Error("Wrong image type");
  const parts = [data.subarray(0, start)];
  let pixels = false,
    finished = false;
  for (let i = start; i < data.length; ) {
    const type = fourCC(data, png ? i + 4 : i);
    const n = view.getUint32(png ? i : i + 4, !png);
    const end = i + 8 + n + (png ? 4 : n % 2);
    if (end > data.length) throw Error("Invalid image chunk");
    if (type === "IDAT" || ["VP8 ", "VP8L", "ANMF"].includes(type)) pixels = true;
    if (type === (png ? "eXIf" : "EXIF")) {
      const offset = i + 8 + (!png && fourCC(data, i + 8) === "Exif" ? 6 : 0);
      const exif = cleanExif(data.subarray(offset, i + 8 + n));
      const chunk = new Uint8Array(8 + exif.length + (png ? 4 : exif.length % 2));
      chunk.set(data.subarray(i, i + 8));
      chunk.set(exif, 8);
      const header = new DataView(chunk.buffer);
      header.setUint32(png ? 0 : 4, exif.length, !png);
      if (png) {
        let crc = -1;
        for (const byte of chunk.subarray(4, -4)) {
          crc ^= byte;
          for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
        }
        header.setUint32(chunk.length - 4, ~crc);
      }
      parts.push(chunk);
    } else if (
      png
        ? [
            "IHDR",
            "IDAT",
            "PLTE",
            "tRNS",
            "cHRM",
            "gAMA",
            "iCCP",
            "sRGB",
            "sBIT",
            "pHYs",
            "acTL",
            "fcTL",
            "fdAT",
            "IEND",
            "cICP",
          ].includes(type)
        : ["VP8 ", "VP8L", "VP8X", "ALPH", "ICCP", "ANIM", "ANMF"].includes(type)
    ) {
      if (type === "VP8X") data[i + 8] &= ~4;
      parts.push(data.subarray(i, end));
    }
    if (png && type === "IEND") {
      finished = true;
      break;
    }
    i = end;
  }
  if (!pixels || (png && !finished)) throw Error("Incomplete image data");
  if (!png) view.setUint32(4, parts.reduce((n, p) => n + p.length, 0) - 8, true);
  return new Blob(parts, { type: png ? "image/png" : "image/webp" });
}

// HEIF offsets are absolute. Replace EXIF in its allocated space and blank other metadata in place.
function cleanHeif(data) {
  const view = new DataView(data.buffer);
  function check(ok) {
    if (!ok) throw Error("Unsupported HEIF layout");
  }
  function boxes(start, end) {
    const list = [];
    for (let i = start; i < end; ) {
      const size = view.getUint32(i);
      check(size >= 8 && i + size <= end);
      list.push({ type: fourCC(data, i + 4), start: i + 8, end: i + size });
      i += size;
    }
    return list;
  }
  const top = boxes(0, data.length);
  check(top[0].type === "ftyp" && top.filter((b) => b.type === "meta").length === 1);
  for (const box of top) {
    if (["free", "skip", "uuid", "jumb"].includes(box.type)) data.fill(0, box.start, box.end);
    else check(["ftyp", "meta", "mdat"].includes(box.type));
  }
  const meta = top.find((b) => b.type === "meta");
  const children = boxes(meta.start + 4, meta.end);
  check(
    children.every((b) => ["hdlr", "pitm", "iloc", "iinf", "iprp", "iref", "idat", "dinf"].includes(b.type)),
  );
  const info = children.find((b) => b.type === "iinf"),
    loc = children.find((b) => b.type === "iloc");
  check(info && loc);
  const types = new Map();
  for (const item of boxes(info.start + (data[info.start] ? 8 : 6), info.end)) {
    const v = data[item.start],
      p = item.start + 4;
    check(item.type === "infe" && (v === 2 || v === 3));
    const id = v === 2 ? view.getUint16(p) : view.getUint32(p);
    const pos = p + (v === 2 ? 4 : 6);
    const type = fourCC(data, pos);
    check(!types.has(id) && ["Exif", "mime", "jumb", "hvc1", "grid", "iden", "iovl", "av01"].includes(type));
    types.set(id, type);
    const zero = data.indexOf(0, pos + 4);
    check(zero >= 0 && zero < item.end);
    data.fill(0, pos + 4, zero);
    if (
      type === "mime" &&
      new TextDecoder().decode(data.subarray(zero + 1, item.end)).startsWith("application/rdf+xml")
    )
      types.set(id, "xmp");
  }
  const version = data[loc.start];
  let at = loc.start + 4;
  function read(n) {
    check(n <= 8 && at + n <= loc.end);
    let value = 0;
    while (n--) value = value * 256 + data[at++];
    check(Number.isSafeInteger(value));
    return value;
  }
  const sizes = read(1),
    extra = read(1);
  const count = read(version < 2 ? 2 : 4);
  check(version <= 2 && count === types.size);
  for (let i = 0; i < count; i++) {
    const id = read(version < 2 ? 2 : 4),
      type = types.get(id);
    check(type);
    types.delete(id);
    const method = version ? read(2) : 0;
    check(read(2) === 0);
    const base = read(extra >> 4),
      extents = read(2);
    const metadata = ["Exif", "mime", "jumb", "xmp"].includes(type);
    if (metadata) check(method === 0 && extents === 1);
    for (let e = 0; e < extents; e++) {
      if (version) read(extra & 15);
      const start = base + read(sizes >> 4),
        end = start + read(sizes & 15);
      if (!metadata) continue;
      check(end > start && top.some((b) => b.type === "mdat" && b.start <= start && b.end >= end));
      if (type === "Exif") {
        const offset = start + 4 + view.getUint32(start);
        check(offset < end);
        const exif = cleanExif(data.subarray(offset, end));
        check(exif.length <= end - start - 4);
        data.fill(0, start, end);
        data.set(exif, start + 4);
      } else if (type === "xmp") {
        const empty = new TextEncoder().encode(
          '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"/></x:xmpmeta>',
        );
        check(empty.length <= end - start);
        data.fill(32, start, end);
        data.set(empty, start);
      } else data.fill(0, start, end);
    }
  }
  check(at === loc.end);
  return new Blob([data], { type: "image/heic" });
}

async function preparePhoto(file) {
  try {
    const data = new Uint8Array(await file.arrayBuffer());
    switch (file.name.split(".").pop().toLowerCase()) {
      case "jpg":
      case "jpeg":
        return await prepareJpeg(data, file);
      case "png":
        return cleanChunks(data, true);
      case "webp":
        return cleanChunks(data, false);
      case "heic":
      case "heif":
        return cleanHeif(data);
    }
  } catch {
    /* Never silently upload a file that failed privacy processing. */
  }
  throw Error("Couldn’t clean this photo’s metadata. Export it as a JPEG and try again.");
}

async function photoPreview(file) {
  const bitmap = await createImageBitmap(file);
  try {
    const scale = Math.min(1, 512 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext("2d");
    context.fillStyle = "white";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.8));
    if (!blob || blob.type !== "image/jpeg") throw new Error("Preview unavailable");
    return blob;
  } finally {
    bitmap.close();
  }
}

async function captionPreview(blob) {
  if (blob.size > 150000) return;
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}
