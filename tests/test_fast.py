"""Fast syntax and version checks."""
import os
import py_compile
import shutil
import subprocess
import unittest

from support import ROOT


class FastChecks(unittest.TestCase):
    def test_service_compiles(self):
        py_compile.compile(str(ROOT / "service.py"), doraise=True)

    def test_app_js_syntax(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required to syntax-check static/app.js")
        subprocess.run([node, "--check", str(ROOT / "static" / "app.js")], check=True)

    def test_version_matches_tag(self):
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertTrue(version, "VERSION is empty")
        ref = os.environ.get("GITHUB_REF", "")
        if not ref.startswith("refs/tags/v"):
            self.skipTest("VERSION is compared with the tag only on a version tag")
        tag = ref[len("refs/tags/v"):]
        self.assertEqual(version, tag, f"VERSION {version!r} does not match tag v{tag}")


if __name__ == "__main__":
    unittest.main()
