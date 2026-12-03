import tempfile
import unittest
from pathlib import Path

from jarvis.vision import encode_image

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d494844520000000100000001080200000090"
    "7753de0000000c4944415408d763f8cfc000000301010018dd8db00000"
    "000049454e44ae426082"
)


class VisionTest(unittest.TestCase):
    def test_png_becomes_data_uri(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.png"
            path.write_bytes(PNG_1PX)
            part = encode_image(str(path))
            self.assertEqual(part["type"], "image_url")
            self.assertTrue(part["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            encode_image("/nope/missing.png")

    def test_bad_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.txt"
            path.write_text("hi")
            with self.assertRaises(ValueError):
                encode_image(str(path))


if __name__ == "__main__":
    unittest.main()
