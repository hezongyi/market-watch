"""Exercise CI decisions against real Git histories, not filename mocks."""

import ast
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ci_changes", ROOT / ".github/scripts/ci_changes.py")
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)

PROJECT = '[project]\nname = "market-watch"\nversion = "1.25.8"\ndependencies = ["fastapi"]\n'


class ChangeClassificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "CI tests")
        self.git("config", "user.email", "ci@example.invalid")
        self.base = self.commit({
            "pyproject.toml": PROJECT,
            "backend/app.py": "value = 1\n",
            "README.md": "# App\n",
        })

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, files):
        for name, value in files.items():
            path = self.repo / name
            if value is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value)
        self.git("add", "-A")
        self.git("commit", "-qm", "change inputs")
        return self.git("rev-parse", "HEAD")

    def classify(self, head, base=None, event="pull_request"):
        return ci.classify(self.repo, base or self.base, head, event)

    def test_documentation_and_screenshots_skip_heavy_jobs(self):
        head = self.commit({
            "README.md": "# Updated\n",
            "docs/guide.md": "Guide\n",
            "docs/verification/shot.png": "image fixture",
            "deploy/README.md": "Deployment notes\n",
            ".github/ISSUE_TEMPLATE/task.md": "Issue notes\n",
        })
        self.assertEqual(self.classify(head), {"docs_only": True, "backend_changed": False})

    def test_documentation_mixed_with_code_runs_checks(self):
        head = self.commit({"README.md": "New docs\n", "backend/app.py": "value = 2\n"})
        self.assertEqual(self.classify(head), {"docs_only": False, "backend_changed": True})

    def test_scripts_and_json_below_docs_are_not_automatically_documentation(self):
        for path in ["docs/check.py", "docs/setup.sh", "docs/input.json", "web/page.mdx"]:
            with self.subTest(path=path):
                base = self.git("rev-parse", "HEAD")
                head = self.commit({path: "new content"})
                self.assertFalse(self.classify(head, base=base)["docs_only"])

    def test_ci_workflow_and_classifier_exercise_full_backend(self):
        for path in [".github/workflows/ci.yml", ".github/scripts/ci_changes.py"]:
            with self.subTest(path=path):
                base = self.git("rev-parse", "HEAD")
                self.assertTrue(self.classify(self.commit({path: "change"}), base)["backend_changed"])

    def test_version_packaging_does_not_run_full_backend(self):
        head = self.commit({
            "pyproject.toml": PROJECT.replace('"1.25.8"', '"1.25.9"'),
            "web/package.json": '{"version":"1.25.9"}',
            "web/package-lock.json": '{"version":"1.25.9"}',
            "CHANGELOG.md": "New version\n",
        })
        self.assertEqual(self.classify(head), {"docs_only": False, "backend_changed": False})

    def test_version_bump_with_dependency_or_configuration_change_runs_backend(self):
        for content in [
            PROJECT.replace('"fastapi"', '"fastapi", "sqlalchemy"'),
            PROJECT + '\n[tool.pytest.ini_options]\naddopts = "-x"\n',
        ]:
            with self.subTest(content=content):
                head = self.commit({"pyproject.toml": content.replace('"1.25.8"', '"1.25.9"')})
                self.assertTrue(self.classify(head)["backend_changed"])

    def test_missing_and_invalid_project_data_run_backend(self):
        for content in ['invalid [ toml', '[project]\nname = "app"\n', 'project = "app"', None]:
            with self.subTest(content=content):
                head = self.commit({"pyproject.toml": content})
                self.assertTrue(self.classify(head)["backend_changed"])

    def test_runtime_renamed_to_markdown_still_runs_backend(self):
        head = self.commit({"backend/app.py": None, "docs/app.md": "value = 1\n"})
        self.assertEqual(self.classify(head), {"docs_only": False, "backend_changed": True})

    def test_initial_push_checks_all_inputs(self):
        self.assertEqual(
            self.classify(self.base, base="0" * 40, event="push"),
            {"docs_only": False, "backend_changed": True},
        )

    def test_pull_request_uses_merge_base_but_push_includes_all_changes(self):
        feature = self.commit({"pyproject.toml": PROJECT.replace('"1.25.8"', '"1.25.9"')})
        self.git("checkout", "-qb", "other", self.base)
        base = self.commit({"backend/new.py": "another task\n"})
        self.assertFalse(self.classify(feature, base=base)["backend_changed"])
        self.assertTrue(self.classify(feature, base=base, event="push")["backend_changed"])

    def test_empty_diff_is_not_a_documentation_shortcut(self):
        self.assertFalse(self.classify(self.base)["docs_only"])

    def test_bad_revision_fails_instead_of_skipping(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.classify("missing-revision")


class RequiredCheckTests(unittest.TestCase):
    def test_android_is_a_stable_required_context_with_real_unit_tests(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        required = workflow.split("  required:\n", 1)[1]
        self.assertIn(
            "needs: [changes, backend_checks, web_checks, mobile_checks, compose_checks, android_checks]",
            required,
        )
        self.assertIn("check: [backend, web, mobile, compose, android]", required)
        self.assertIn("if: ${{ always() }}", required)
        android = workflow.split("  android_checks:\n", 1)[1].split("  compose_checks:", 1)[0]
        for task in [":app:assembleDebug", ":app:lintDebug", ":app:testDebugUnitTest"]:
            self.assertIn(task, android)
        self.assertIn("npm run test:mobile-smoke", workflow)

    def test_backend_matrix_covers_every_pytest_partition(self):
        # The classification job runs without installing pytest or application dependencies.
        tree = ast.parse((ROOT / "backend/tests/conftest.py").read_text())
        bounds = next(ast.literal_eval(node.value) for node in tree.body
                      if isinstance(node, ast.Assign) and
                      any(getattr(t, "id", None) == "CI_BOUNDARIES" for t in node.targets))
        self.assertEqual(list(bounds), sorted(set(bounds)))
        shards = json.dumps(list(range(1, len(bounds) + 2)), separators=(",", ":"))
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        backend = workflow.split("  backend_checks:\n")[1].split("  web_checks:\n")[0]
        self.assertIn(f"backend_changed == 'true' && '{shards}' || '[1]'", backend)
        self.assertIn("--ci-shard=${{ matrix.shard }}", backend)
        self.assertIn("fail-fast: false", backend)

    def test_offline_shell_is_built_in_mobile_job(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        web, rest = workflow.split("  mobile_checks:\n", 1)
        mobile = rest.split("  android_checks:\n", 1)[0]
        shell = "node scripts/build-mobile-shell.mjs"
        self.assertNotIn(shell, web.split("  web_checks:\n", 1)[1])
        self.assertLess(mobile.index("npm run build:ui"), mobile.index(shell))
        self.assertLess(mobile.index(shell), mobile.index("MOBILE_OFFLINE_RESTART=1"))

    def report(self, classification, docs_only, result):
        env = dict(os.environ, CLASSIFICATION_RESULT=classification,
                   DOCS_ONLY=docs_only, CHECK_RESULT=result)
        return subprocess.run(
            ["bash", str(ROOT / ".github/scripts/ci_required.sh")],
            env=env, capture_output=True, text=True,
        ).returncode

    def test_documentation_shortcut_and_successful_checks_pass(self):
        self.assertEqual(self.report("success", "true", "skipped"), 0)
        self.assertEqual(self.report("success", "false", "success"), 0)

    def test_failure_cancellation_or_missing_classification_cannot_pass(self):
        for status in ["failure", "cancelled", "skipped", ""]:
            with self.subTest(status=status):
                self.assertNotEqual(self.report(status, "true", "skipped"), 0)
        self.assertNotEqual(self.report("success", "", "skipped"), 0)

    def test_failed_or_unexpectedly_skipped_jobs_cannot_pass(self):
        for result in ["failure", "cancelled", "skipped", ""]:
            with self.subTest(result=result):
                self.assertNotEqual(self.report("success", "false", result), 0)


if __name__ == "__main__":
    unittest.main()
