/*! ExifReader (MPL-2.0) | https://github.com/mattiasw/ExifReader */
import { createReader } from "exifreader/core";
import { heic, jpeg, png } from "exifreader/formats";
import { DateTimeOriginal, OffsetTimeOriginal } from "exifreader/tags/exif";

export const exifReader = createReader({
  formats: [heic, jpeg, png],
  tags: [DateTimeOriginal, OffsetTimeOriginal],
});
