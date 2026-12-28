import importlib.util
import os
import unittest
from unittest.mock import patch

with patch.dict(os.environ, {"GAS_BOOTSTRAP_OWNER_ID": "1"}):
    import main


class CogDiscoveryTests(unittest.TestCase):
    def test_only_modules_with_extension_setup_are_discovered(self) -> None:
        cog_modules = main.discover_cog_modules(main.COGS_DIR)

        self.assertNotIn("discord_reply", cog_modules)
        self.assertEqual(cog_modules["ask"], "cogs.frc_manual.ask")
        self.assertEqual(cog_modules["frc_manual"], "cogs.frc_manual.frc_manual")
        for module_name in cog_modules.values():
            with self.subTest(module_name=module_name):
                self.assertIsNotNone(importlib.util.find_spec(module_name))


if __name__ == "__main__":
    unittest.main()
