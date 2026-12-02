from __future__ import annotations

import os
import subprocess
import unittest

from .helpers import copy_fixture, run_cli


@unittest.skipUnless(
    os.environ.get("PGROLL_BIN") and os.environ.get("PGROLL_TEST_URL"),
    "set PGROLL_BIN and PGROLL_TEST_URL to validate against a disposable database",
)
class PgrollIntegrationTests(unittest.TestCase):
    """End-to-end validation with the real pgroll binary.

    The database in PGROLL_TEST_URL must be disposable and must not have been
    initialised with pgroll yet.  This test is opt-in so the normal unit suite
    remains dependency-free.
    """

    def test_generated_migrations_apply(self):
        pgroll = os.environ["PGROLL_BIN"]
        url = os.environ["PGROLL_TEST_URL"]
        fixture = os.environ.get("PGROLL_FIXTURE", "java-app")

        init = subprocess.run(
            [pgroll, "init", "--postgres-url", url],
            text=True,
            capture_output=True,
            timeout=120,
        )
        self.assertEqual(init.returncode, 0, init.stdout + init.stderr)

        root = copy_fixture(fixture)
        generated = run_cli(root, "generate")
        self.assertEqual(generated.returncode, 0, generated.stderr)
        migrate = subprocess.run(
            [
                pgroll,
                "migrate",
                str(root / "migrations"),
                "--postgres-url",
                url,
                "--complete",
            ],
            text=True,
            capture_output=True,
            timeout=180,
        )
        self.assertEqual(migrate.returncode, 0, migrate.stdout + migrate.stderr)
        self.assertIn("SUCCESS", migrate.stdout + migrate.stderr)


if __name__ == "__main__":
    unittest.main()
