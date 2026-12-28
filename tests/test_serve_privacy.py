"""Verify the supported server entry point does not log request URLs."""
import os
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path("software/server").resolve()))


class ServePrivacyTests(unittest.TestCase):
    def test_access_log_disabled(self):
        with patch("uvicorn.run") as run, patch.dict(os.environ, {"BESIDE_HOST": "127.0.0.1", "BESIDE_PORT": "8123"}):
            runpy.run_module("app.serve", run_name="__main__")
        run.assert_called_once_with("app.main:app", host="127.0.0.1", port=8123, access_log=False)
