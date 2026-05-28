from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from config.device_identity import get_device_sn, load_device_identity


class DeviceIdentityTest(unittest.TestCase):
    def test_load_device_identity_txt(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            identity_path = Path(tmp_dir) / "device_identity.txt"
            identity_path.write_text(
                "device_sn=BB20240003\n",
                encoding="utf-8",
            )

            identity = load_device_identity(identity_path)

            self.assertEqual(identity.device_sn, "BB20240003")
            self.assertEqual(identity.as_dict(), {"device_sn": "BB20240003"})

    def test_get_device_sn_uses_default_file(self):
        self.assertEqual(get_device_sn(), "BB20240003")


if __name__ == "__main__":
    unittest.main()
