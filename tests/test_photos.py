from pathlib import Path

from browser import BrowserTestCase


class PhotoTests(BrowserTestCase):
    def test_jpeg_and_png_are_redrawn_upright_with_only_capture_times(self):
        self.page.goto("/")
        for ext in ("jpg", "png"):
            source = (Path(__file__).parent / "fixtures" / f"metadata.{ext}").read_bytes()
            with self.subTest(ext=ext):
                result = self.page.evaluate(
                    """async ([data, ext]) => {
                      const { preparePhoto } = await import("/photos/image.js");
                      const file = new File([Uint8Array.from(data)], "camp." + ext);
                      const jpeg = await preparePhoto(file);
                      const bitmap = await createImageBitmap(jpeg);
                      const ctx = new OffscreenCanvas(bitmap.width, bitmap.height).getContext("2d");
                      ctx.drawImage(bitmap, 0, 0);
                      const pixel = [...ctx.getImageData(40, 60, 1, 1).data];
                      return [jpeg.type, bitmap.width, bitmap.height, pixel, [...new Uint8Array(await jpeg.arrayBuffer())]];
                    }""",
                    [list(source), ext],
                )
                self.assertEqual(result[:3], ["image/jpeg", 80, 120])
                red, green, blue, _ = result[3]
                self.assertGreater(green, max(red, blue) + 80)
                jpeg = bytes(result[4])
                self.assertIn(b"2025:06:23 13:42:20", jpeg)
                self.assertIn(b"+01:00", jpeg)
                self.assertNotIn(b"PRIVATE", jpeg)
                self.assertNotIn(b"TEST", jpeg)
                self.assertNotIn(bytes.fromhex("88250004"), jpeg)
                self.assertNotIn(bytes.fromhex("01120003"), jpeg)

    def test_transparent_png_upload_has_a_white_background(self):
        self.page.goto("/")
        pixel = self.page.evaluate("""async () => {
          const { preparePhoto } = await import("/photos/image.js");
          const canvas = document.createElement("canvas");
          canvas.width = canvas.height = 1;
          const png = await new Promise(resolve => canvas.toBlob(resolve));
          const jpeg = await preparePhoto(new File([png], "clear.png"));
          const ctx = canvas.getContext("2d");
          ctx.drawImage(await createImageBitmap(jpeg), 0, 0);
          return [...ctx.getImageData(0, 0, 1, 1).data];
        }""")
        self.assertEqual(pixel, [255, 255, 255, 255])
