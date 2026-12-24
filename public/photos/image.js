import { exifReader } from "../assets/exif-reader.js";

const CONVERSION_ERROR = "Couldn't convert this photo. Try exporting it as a JPEG.";

const londonDate = new Intl.DateTimeFormat("sv-SE", { timeZone: "Europe/London" });

function captureDay(date, offset) {
  if (date.startsWith("0000")) return;
  const day = date.slice(0, 10).replaceAll(":", "-");
  const timestamp = day + "T" + date.slice(11);
  // Round-trip to reject dates that JavaScript rolls into the next month.
  const calendar = new Date(timestamp + "Z");
  if (!Number.isFinite(calendar.getTime()) || !calendar.toISOString().startsWith(timestamp)) return;
  if (offset === undefined) return day;
  if (!/^[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00)$/.test(offset)) return;
  return londonDate.format(new Date(timestamp + offset));
}

export async function captureTimes(file) {
  const { exif = {} } = await exifReader.load(file).catch((cause) => {
    throw Error(CONVERSION_ERROR, { cause });
  });
  const date = exif.DateTimeOriginal?.value?.[0];
  const offset = exif.OffsetTimeOriginal?.value?.[0];
  const times = [];
  let day;
  if (typeof date === "string" && /^\d{4}:\d\d:\d\d \d\d:\d\d:\d\d$/.test(date)) {
    times.push([exif.DateTimeOriginal.id, date]);
    day = captureDay(date, offset);
  }
  if (typeof offset === "string" && /^[+-]\d\d:\d\d$/.test(offset))
    times.push([exif.OffsetTimeOriginal.id, offset]);
  return { times, day };
}

function addCaptureTimes(jpeg, times) {
  if (!times.length) return jpeg;
  // The TIFF header and one directory entry point to the EXIF directory at byte 26.
  const exifOffset = 26;
  const entrySize = 12;
  const encoder = new TextEncoder();
  let tail = exifOffset + 2 + entrySize * times.length + 4;
  const bytes = new Uint8Array(tail + 20 * times.length);
  const view = new DataView(bytes.buffer);
  view.setUint16(0, 0x4d4d);
  view.setUint16(2, 42);
  view.setUint32(4, 8);
  view.setUint16(8, 1);
  view.setUint16(10, 0x8769);
  view.setUint16(12, 4);
  view.setUint32(14, 1);
  view.setUint32(18, exifOffset);
  view.setUint16(exifOffset, times.length);
  let at = exifOffset + 2;
  for (const [tag, value] of times) {
    view.setUint16(at, tag);
    view.setUint16(at + 2, 2);
    view.setUint32(at + 4, value.length + 1);
    view.setUint32(at + 8, tail);
    bytes.set(encoder.encode(value), tail);
    tail += value.length + 1;
    tail += tail % 2;
    at += entrySize;
  }
  const header = Uint8Array.of(0xff, 0xd8, 0xff, 0xe1, 0, tail + 8);
  return new Blob([header, "Exif\0\0", bytes.subarray(0, tail), jpeg.slice(2)], { type: "image/jpeg" });
}

export async function preparePhoto(file, capture) {
  const jpeg = await resizeJpeg(file, 4096, 0.9);
  if (capture?.error) throw capture.error;
  return addCaptureTimes(jpeg, (capture ?? await captureTimes(file)).times);
}

export function photoPreview(file) {
  return resizeJpeg(file, 512, 0.8);
}

async function resizeJpeg(file, maxSide, quality) {
  const canvas = document.createElement("canvas");
  let image, jpeg;
  try {
    image = await createImageBitmap(file);
    const scale = Math.min(1, maxSide / Math.max(image.width, image.height));
    canvas.width = Math.max(1, Math.round(image.width * scale));
    canvas.height = Math.max(1, Math.round(image.height * scale));
    const context = canvas.getContext("2d");
    context.fillStyle = "white";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.imageSmoothingQuality = "high";
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    jpeg = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
  } catch (cause) {
    if (image) throw Error(CONVERSION_ERROR, { cause });
    if (/\.hei[cf]$/i.test(file.name))
      throw Error("This browser can't open HEIC photos. Try Safari or export the photo as a JPEG.");
    throw Error("Couldn't read this photo. Try exporting it as a JPEG.");
  } finally {
    image?.close();
    canvas.width = canvas.height = 0;
  }
  if (jpeg?.type !== "image/jpeg") throw Error(CONVERSION_ERROR);
  return jpeg;
}
