"""Guard against secrets in source. Reads files as text; imports no project code."""
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXTS = (".py", ".md", ".yaml", ".yml", ".ini", ".json")
SKIP_DIRS = {".git", ".claude", "__pycache__"}

LONG_B64 = re.compile(r"[A-Za-z0-9_\-]{40,}==")
ACCESS_TOKEN = re.compile(r"access_token\s*=\s*[\"'][A-Za-z0-9_\-]{20,}")
ORG_ID = re.compile(
    r"\b(?:org|INFLUX_ORG)\b[\"'\]]*\s*[=:]\s*[\"'][0-9a-fA-F]{16}[\"']")
INFLUX_ASSIGN = re.compile(
    r"os\.environ\[\s*[\"']INFLUX_(?:ORG|TOKEN)[\"']\s*\]\s*=(?!=)")
DEAD = ("doMagic", "getFuture", "reviewPast")
DEAD_IMPORT = re.compile(
    r"^\s*(?:from\s+(?:energy_automation\.|\.)?(?:%s)\b|import\s+(?:energy_automation\.)?(?:%s)\b"
    r"|from\s+energy_automation\s+import\s+[^#\n]*\b(?:%s)\b)"
    % ("|".join(DEAD), "|".join(DEAD), "|".join(DEAD)), re.M)


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def repo_files(exts=EXTS):
    """The tracked files (git ls-files), so a local virtualenv or build output is
    not scanned. Outside a git checkout, every file under ROOT but SKIP_DIRS."""
    try:
        out = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"], capture_output=True,
                             check=True).stdout.decode("utf-8", "replace")
        tracked = [rel for rel in out.split("\0") if rel]
    except (OSError, subprocess.CalledProcessError):
        tracked = None
    if tracked is not None:
        for rel in tracked:
            path = os.path.join(ROOT, rel)
            if rel.endswith(exts) and os.path.isfile(path):
                yield os.path.normpath(rel), path
        return
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(exts):
                path = os.path.join(base, name)
                yield os.path.relpath(path, ROOT), path


def function_body(src, name):
    m = re.search(r"^(\s*)def %s\(.*?(?=^\1def |\Z)" % name, src, re.M | re.S)
    return m.group(0) if m else ""


def secret_hits(text):
    return [p.pattern for p in (LONG_B64, ACCESS_TOKEN, ORG_ID) if p.search(text)]


class RepoScan(unittest.TestCase):
    def test_no_secret_patterns_in_tracked_files(self):
        bad = []
        for rel, path in repo_files():
            with open(path, encoding="utf-8", errors="ignore") as f:
                if secret_hits(f.read()):
                    bad.append(rel)
        self.assertEqual(bad, [])

    def test_influxdb_has_no_token_assignment(self):
        self.assertIsNone(INFLUX_ASSIGN.search(read("energy_automation/influxdb.py")))

    def test_tibber_token_from_environment(self):
        src = read("energy_automation/tibber_api.py")
        for fn in ("get_future_prices", "get_historical_data"):
            body = function_body(src, fn)
            self.assertIn('os.environ["TIBBER_TOKEN"]', body, fn)
        self.assertNotRegex(src, r"^access_token\s*=", )

    def test_dead_modules_absent(self):
        for name in DEAD:
            self.assertFalse(
                os.path.exists(os.path.join(ROOT, "energy_automation", name + ".py")), name)

    def test_nothing_imports_dead_modules(self):
        bad = []
        for rel, path in repo_files((".py",)):
            if rel == os.path.join("tests", "test_no_secrets.py"):
                continue
            with open(path, encoding="utf-8", errors="ignore") as f:
                if DEAD_IMPORT.search(f.read()):
                    bad.append(rel)
        self.assertEqual(bad, [])


class PatternsFailOnBadSamples(unittest.TestCase):
    def test_long_token_ending_in_equals(self):
        self.assertTrue(LONG_B64.search("x " + "A" * 40 + "=="))
        self.assertFalse(LONG_B64.search("A" * 39 + "=="))

    def test_access_token_literal(self):
        self.assertTrue(ACCESS_TOKEN.search('access_token = "' + "a" * 20 + '"'))
        self.assertFalse(ACCESS_TOKEN.search('access_token = "short"'))
        self.assertFalse(ACCESS_TOKEN.search('access_token = os.environ["X"]'))

    def test_org_id(self):
        self.assertTrue(ORG_ID.search('org = "' + "0123456789abcdef" + '"'))
        self.assertTrue(ORG_ID.search("INFLUX_ORG='" + "0123456789ABCDEF" + "'"))
        self.assertFalse(ORG_ID.search('org = "' + "0123456789abcde" + '"'))

    def test_influx_assignment(self):
        self.assertTrue(INFLUX_ASSIGN.search('os.environ["INFLUX_TOKEN"] = "fake"'))
        self.assertFalse(INFLUX_ASSIGN.search("token = os.environ['INFLUX_TOKEN']"))

    def test_dead_imports(self):
        self.assertTrue(DEAD_IMPORT.search("import doMagic"))
        self.assertTrue(DEAD_IMPORT.search("from energy_automation.getFuture import x"))
        self.assertTrue(DEAD_IMPORT.search("from energy_automation import reviewPast"))
        self.assertFalse(DEAD_IMPORT.search("from energy_automation import heating_plan"))

    def test_function_body_helper(self):
        src = "def a():\n    x = 1\n\ndef b():\n    y = 2\n"
        self.assertIn("x = 1", function_body(src, "a"))
        self.assertNotIn("y = 2", function_body(src, "a"))


if __name__ == "__main__":
    unittest.main()
