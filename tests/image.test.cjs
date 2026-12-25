const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const ExifReader = require("exifreader");

const { captureTimes, photoPreview, preparePhoto } = require("../public/photos/image.js");

const source = fs.readFileSync("tests/fixtures/metadata.jpg");
const photo = new File([source], "camp.jpg");
const jpeg = new Blob([Uint8Array.of(255, 216, 255, 217)], { type: "image/jpeg" });

function mockImages(t, output = jpeg) {
  const bitmap = { width: 6000, height: 3000, close: t.mock.fn() };
  const context = { fillRect() {}, drawImage: t.mock.fn() };
  const canvas = {
    getContext: () => context,
    toBlob(done, type, quality) {
      this.encoding = { width: this.width, height: this.height, type, quality };
      done(output);
    },
  };
  globalThis.createImageBitmap = async () => bitmap;
  globalThis.document = { createElement: () => canvas };
  t.after(() => {
    delete globalThis.createImageBitmap;
    delete globalThis.document;
  });
  return { bitmap, canvas, context };
}

test("previews draw a 512px JPEG at 80% quality", async (t) => {
  const { bitmap, canvas, context } = mockImages(t);
  assert.equal(await photoPreview(photo), jpeg);
  assert.deepEqual(canvas.encoding, { width: 512, height: 256, type: "image/jpeg", quality: 0.8 });
  assert.deepEqual(context.drawImage.mock.calls[0].arguments, [bitmap, 0, 0, 512, 256]);
  assert.equal(bitmap.close.mock.callCount(), 1);
  assert.equal(canvas.width, 0);
  assert.equal(canvas.height, 0);
});

test("uploads draw a 4096px JPEG at 90% quality", async (t) => {
  const { bitmap, canvas, context } = mockImages(t);
  await preparePhoto(photo);
  assert.deepEqual(canvas.encoding, { width: 4096, height: 2048, type: "image/jpeg", quality: 0.9 });
  assert.deepEqual(context.drawImage.mock.calls[0].arguments, [bitmap, 0, 0, 4096, 2048]);
});

test("failed encoding releases resources and never falls back to the original photo", async (t) => {
  const { bitmap, canvas } = mockImages(t, null);
  await assert.rejects(preparePhoto(photo), /convert/);
  assert.equal(bitmap.close.mock.callCount(), 1);
  assert.equal(canvas.width, 0);
  assert.equal(canvas.height, 0);
});

test("uploads reject a browser fallback to PNG", async (t) => {
  mockImages(t, new Blob(["pixels"], { type: "image/png" }));
  await assert.rejects(preparePhoto(photo), /convert/);
});

test("capture dates use the camera day unless an offset identifies a London instant", async () => {
  for (const [date, offset, expected] of [
    ["2024:02:29 23:59:59", null, "2024-02-29"],
    ["2024:06:30 23:30:00", null, "2024-06-30"],
    ["2024:06:30 23:30:00", "+00:00", "2024-07-01"],
    ["2024:12:01 00:30:00", "+01:00", "2024-11-30"],
    ["2023:02:29 10:00:00", "+00:00", undefined],
    ["2024:04:31 12:00:00", null, undefined],
    ["2024:06:01 24:00:00", null, undefined],
    ["2024:06:01 10:00:00", "+28:00", undefined],
  ]) {
    const bytes = Buffer.from(source);
    bytes.write(date, bytes.indexOf("2025:06:23 13:42:20"));
    if (offset) bytes.write(offset, bytes.indexOf("+01:00"));
    else bytes.writeUInt16BE(0x9012, bytes.indexOf(Buffer.from([0x90, 0x11])));
    const capture = await captureTimes(new File([bytes], "camp.jpg"));
    assert.equal(capture.day, expected, date + " " + offset);
  }
});

test("only capture time and offset survive in the uploaded EXIF", async (t) => {
  mockImages(t);
  const capture = await captureTimes(photo);
  const copy = await preparePhoto(photo, capture);
  const { exif } = ExifReader.load(await copy.arrayBuffer(), { expanded: true });
  assert.deepEqual(Object.keys(exif).sort(), ["DateTimeOriginal", "Exif IFD Pointer", "OffsetTimeOriginal"]);
  assert.deepEqual(exif.DateTimeOriginal.value, ["2025:06:23 13:42:20"]);
  assert.deepEqual(exif.OffsetTimeOriginal.value, ["+01:00"]);
});

test("unreadable metadata stops the upload", async (t) => {
  mockImages(t);
  const cause = new Error("Metadata read failed");
  t.mock.method(photo, "arrayBuffer", async () => { throw cause; });
  await assert.rejects(preparePhoto(photo), { message: /convert/, cause });
});

test("malformed capture dates and offsets do not copy private text", async (t) => {
  mockImages(t);
  const date = "2025:06:23 13:42:20";
  const offset = "+01:00";
  for (const [invalid, tag, expected] of [
    [date, "OffsetTimeOriginal", offset],
    [offset, "DateTimeOriginal", date],
  ]) {
    const bytes = Buffer.from(source);
    bytes.write("SECRET", bytes.indexOf(invalid));
    const copy = await preparePhoto(new File([bytes], "camp.jpg"));
    const output = Buffer.from(await copy.arrayBuffer());
    assert.ok(!output.includes("SECRET"));
    const { exif } = ExifReader.load(output, { expanded: true });
    assert.deepEqual(exif[tag].value, [expected]);
  }
});
