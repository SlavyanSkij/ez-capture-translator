from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import autostart


class AutostartTests(unittest.TestCase):
    def test_command_is_quoted_and_only_own_entry_is_removed(self):
        with tempfile.TemporaryDirectory(prefix='EZ test ') as folder:
            root = Path(folder)
            (root / autostart.LAUNCHER).touch()
            with patch('autostart.winreg') as registry:
                registry.QueryValueEx.side_effect = FileNotFoundError
                self.assertFalse(autostart.enabled(root))
                autostart.set_enabled(root, True)
                value = registry.SetValueEx.call_args.args[-1]
                self.assertEqual(value, f'"{root / autostart.LAUNCHER}" --tray')
                registry.QueryValueEx.side_effect = None
                registry.QueryValueEx.return_value = ('different.exe', registry.REG_SZ)
                with self.assertRaises(ValueError):
                    autostart.set_enabled(root, False)
                registry.DeleteValue.assert_not_called()
                registry.QueryValueEx.return_value = (value, registry.REG_SZ)
                self.assertTrue(autostart.enabled(root))
                autostart.set_enabled(root, False)
                registry.DeleteValue.assert_called_once()
