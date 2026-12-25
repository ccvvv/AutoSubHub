import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.unpack_phone_receipt_bundle import unpack_bundle


class UnpackPhoneReceiptBundleTests(unittest.TestCase):
    def test_unpacks_exact_three_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "bundle.zip"
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr("receipt.json", '{"status":"completed"}')
                z.writestr("candidate.yaml", "proxies: []\n")
                z.writestr("manifest.json", '{"nodes":[]}')
            output = root / "out"
            unpack_bundle(archive, output)
            self.assertEqual((output / "receipt.json").read_text(), '{"status":"completed"}')
            self.assertEqual((output / "subscription.yaml").read_text(), "proxies: []\n")
            self.assertEqual((output / "manifest.json").read_text(), '{"nodes":[]}')

    def test_rejects_missing_or_extra_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "bundle.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("receipt.json", "{}")
            with self.assertRaises(ValueError):
                unpack_bundle(archive, root / "out")

    def test_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "bundle.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("../receipt.json", "{}")
                z.writestr("candidate.yaml", "proxies: []")
                z.writestr("manifest.json", "{}")
            with self.assertRaises(ValueError):
                unpack_bundle(archive, root / "out")


if __name__ == "__main__":
    unittest.main()
