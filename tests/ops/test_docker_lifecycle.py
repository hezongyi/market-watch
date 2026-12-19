import copy
import datetime as dt
import hashlib
import importlib.util
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "deploy/ubuntu" / (name + ".py"))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


m = module("mw_docker")
guard = module("docker_guard")


class AcceptanceNameTests(unittest.TestCase):
    def test_confirmation_only_removes_name_heuristic_and_keeps_resource_checks(self):
        project = "mw-production-ux-test"
        args = SimpleNamespace(task=project, project=project, retain_image=[], apply=False,
                               confirm_acceptance_project=project)
        docker = mock.Mock()
        with mock.patch.object(m, "read", return_value={"project": project, "purpose": "acceptance"}), \
             mock.patch.object(m, "project_inventory", return_value=([], [], [])), \
             mock.patch.object(m, "validate_retirement", side_effect=ValueError("ownership check")) as check:
            with self.assertRaisesRegex(ValueError, "ownership check"):
                m.retire(docker, args)
            check.assert_called_once()

    def test_missing_wrong_or_non_acceptance_confirmation_is_rejected(self):
        project = "mw-production-ux-test"
        for name, purpose in [(None, "acceptance"), ("mw-other", "acceptance"),
                              (project, "release"), (project, "rollback")]:
            args = SimpleNamespace(task=project, project=project, retain_image=[], apply=False,
                                   confirm_acceptance_project=name)
            with self.subTest(name=name, purpose=purpose), \
                 mock.patch.object(m, "read", return_value={"project": project, "purpose": purpose}), \
                 mock.patch.object(m, "project_inventory") as inventory:
                with self.assertRaises(ValueError):
                    m.retire(mock.Mock(), args)
                inventory.assert_not_called()

    def test_confirmation_cannot_cross_task_boundary(self):
        project = "mw-production-ux-test"
        args = SimpleNamespace(task="mw-other-task", project=project, retain_image=[], apply=False,
                               confirm_acceptance_project=project)
        with mock.patch.object(m, "read", return_value={"project": project, "purpose": "acceptance"}), \
             mock.patch.object(m, "project_inventory") as inventory:
            with self.assertRaisesRegex(ValueError, "exactly match task and project"):
                m.retire(mock.Mock(), args)
            inventory.assert_not_called()


class BuildDefaultsTests(unittest.TestCase):
    def test_compose_metadata_follows_each_services_own_context(self):
        with tempfile.TemporaryDirectory() as directory:
            contexts = [Path(directory) / name for name in ("api", "web")]
            for context in contexts:
                context.mkdir()
                (context / "Dockerfile").write_text("FROM scratch\n")
            config = {"services": {
                "api": {"image": "fixture:api", "build": {"context": str(contexts[0])}},
                "web": {"image": "fixture:web", "build": {"context": str(contexts[1])}},
                "database": {"image": "postgres:14.24"},
            }}
            identities = {
                contexts[0]: {"source_sha": "a" * 40, "source_tag": "v-fixture", "dirty": False},
                contexts[1]: {"source_sha": None, "source_tag": None, "dirty": None},
            }
            labels = {m.PREFIX + "built-at": "2026-12-06T00:00:00+00:00"}
            args = SimpleNamespace(repo=directory, project="mw-test", env_file=None,
                                   file=[], base_source="registry", services=[])
            docker = mock.Mock()
            docker.json.return_value = config

            def capture_override(*cmd, **kwargs):
                override = json.loads(Path(cmd[cmd.index("--file") + 1]).read_text())
                self.assertEqual(set(override["services"]), {"api", "web"})
                for name, context in zip(("api", "web"), contexts):
                    build = override["services"][name]["build"]
                    artifact = json.loads(build["args"]["MW_BUILD_INFO"])
                    self.assertEqual(artifact, {**identities[context], "built_at": labels[m.PREFIX + "built-at"]})
                    self.assertEqual(build["labels"]["org.opencontainers.image.revision"], artifact["source_sha"] or "")
                    self.assertEqual(build["labels"]["org.opencontainers.image.created"], artifact["built_at"])

            docker.run.side_effect = capture_override
            with mock.patch.object(m, "labels_for", return_value=labels), \
                 mock.patch.object(m, "source_identity", side_effect=lambda context: identities[context]), \
                 mock.patch.object(m, "check_build_tag"):
                m.compose(docker, args)
            docker.run.assert_called_once()

    def test_context_identity_uses_exact_clean_tag_and_never_another_repo(self):
        with tempfile.TemporaryDirectory() as directory:
            context = Path(directory)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(context), *args]).decode().strip()
            self.assertIsNone(m.source_identity(context)["source_sha"])
            git("init", "-q")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "user.name", "fixture")
            (context / "source").write_text("first")
            git("add", ".")
            git("commit", "-qm", "first")
            git("tag", "v1")
            (context / ".git/info").mkdir(exist_ok=True)
            (context / ".git/info/exclude").write_text("ignored/\n")
            ignored = context / "ignored"
            ignored.mkdir()
            (ignored / "Dockerfile").write_text("FROM scratch")
            self.assertIsNone(m.source_identity(ignored)["source_sha"], "ignored custom contexts cannot inherit a parent tag")
            identity = m.source_identity(context)
            self.assertEqual(identity, {"source_sha": git("rev-parse", "HEAD"), "source_tag": "v1", "dirty": False})
            (context / "source").write_text("dirty")
            self.assertTrue(m.source_identity(context)["dirty"])
            self.assertIsNone(m.source_identity(context)["source_tag"])
            git("commit", "-qam", "next")
            self.assertIsNone(m.source_identity(context)["source_tag"], "ancestor tags are not artifact versions")
            labels = m.context_labels({m.PREFIX + "built-at": "2026-12-06T00:00:00Z"}, context)
            artifact = json.loads(m.artifact_build_arg(labels).split("=", 1)[1])
            self.assertEqual(artifact["source_sha"], git("rev-parse", "HEAD"))
            self.assertEqual(artifact["source_sha"], labels["org.opencontainers.image.revision"])
            self.assertEqual(artifact["built_at"], labels["org.opencontainers.image.created"])

    def test_default_component_sources_and_dockerfile(self):
        for component, directory, dockerfile in (
            ("api", ROOT, ROOT / "Dockerfile"),
            ("web", ROOT, ROOT / "web/Dockerfile"),
        ):
            with self.subTest(component=component):
                args = SimpleNamespace(repo=str(ROOT), component=component, context=None,
                                       file=None, task="mw-test", tag="mw-test:build", build_arg=[], base_source="local")
                docker = mock.Mock()
                with mock.patch.object(m, "labels_for", return_value={}), \
                     mock.patch.object(m, "check_build_tag"), \
                     mock.patch.object(m, "base_contexts") as bases:
                    bases.return_value.__enter__.return_value = {}
                    m.build(docker, args)
                cmd = docker.run.call_args.args
                self.assertEqual(cmd[-1], str(directory))
                selected = Path(cmd[cmd.index("--file") + 1]) if "--file" in cmd else directory / "Dockerfile"
                self.assertEqual(selected, dockerfile)
                bases.assert_called_once_with(docker, [dockerfile], "local")

    def test_local_base_export_selects_host_manifest_from_oci_index(self):
        layer = b"layer"
        config = b"{}"

        def descriptor(data, media_type):
            digest = hashlib.sha256(data).hexdigest()
            return {"digest": "sha256:" + digest, "size": len(data), "mediaType": media_type}

        layer_desc = descriptor(layer, "application/vnd.oci.image.layer.v1.tar")
        config_desc = descriptor(config, "application/vnd.oci.image.config.v1+json")
        manifest = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": config_desc,
                "layers": [layer_desc],
            }
        ).encode()
        manifest_desc = descriptor(manifest, "application/vnd.oci.image.manifest.v1+json")
        manifest_desc["platform"] = {"os": "linux", "architecture": "amd64"}
        index = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [
                manifest_desc,
                {
                    "digest": "sha256:" + "a" * 64,
                    "size": 1,
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "platform": {"os": "unknown", "architecture": "unknown"},
                },
            ],
        }

        def add_file(archive, name, content):
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))

        def save_image(*args, **kwargs):
            output = Path(args[args.index("--output") + 1])
            with tarfile.open(output, "w") as archive:
                add_file(archive, "index.json", json.dumps(index).encode())
                add_file(archive, "oci-layout", b'{"imageLayoutVersion":"1.0.0"}')
                add_file(archive, "blobs/sha256/" + manifest_desc["digest"].split(":")[1], manifest)
                add_file(archive, "blobs/sha256/" + config_desc["digest"].split(":")[1], config)
                add_file(archive, "blobs/sha256/" + layer_desc["digest"].split(":")[1], layer)
            return SimpleNamespace(returncode=0)

        def docker_run(*args, **kwargs):
            if args[:2] == ("image", "inspect"):
                return SimpleNamespace(returncode=0)
            return save_image(*args, **kwargs)

        docker = mock.Mock()
        docker.run.side_effect = docker_run
        with tempfile.TemporaryDirectory() as state, mock.patch.object(m, "STATE", Path(state)):
            dockerfile = Path(state) / "Dockerfile"
            dockerfile.write_text("FROM node:22-bookworm-slim\n")
            with m.base_contexts(docker, [dockerfile], "local") as contexts:
                source = contexts["node:22-bookworm-slim"]
                layout, digest = source.removeprefix("oci-layout://").split("@")
                saved_index = json.loads((Path(layout) / "index.json").read_text())
                self.assertEqual(len(saved_index["manifests"]), 1)
                self.assertEqual(saved_index["manifests"][0]["digest"], digest)
                self.assertTrue((Path(layout) / "blobs" / "sha256" / digest.split(":")[1]).is_file())

            index["manifests"] = [{
                key: value for key, value in manifest_desc.items() if key != "platform"
            }]
            with m.base_contexts(docker, [dockerfile], "local") as contexts:
                self.assertIn("node:22-bookworm-slim", contexts)
        save_args = docker.run.call_args.args
        self.assertIn("--platform", save_args)
        self.assertIn("linux/amd64", save_args)


class ImageSafetyTests(unittest.TestCase):
    def setUp(self):
        self.at = dt.datetime(2026, 10, 7, tzinfo=dt.timezone.utc)
        self.image = {
            "Id": "sha256:" + "a" * 64,
            "RepoTags": ["mw-test:old"],
            "RepoDigests": ["mw-test@sha256:" + "b" * 64],
            "Config": {
                "Labels": {
                    m.PREFIX + "managed": "true",
                    m.PREFIX + "task": "mw-test",
                    m.PREFIX + "project": "mw-test",
                    m.PREFIX + "purpose": "acceptance",
                    m.PREFIX + "expires-at": "2026-10-01T00:00:00+00:00",
                }
            },
        }
        self.tasks = {
            "mw-test": {
                "project": "mw-test",
                "purpose": "acceptance",
                "completed_at": "2026-10-02T00:00:00+00:00",
            }
        }

    def plan(self, containers=None):
        return m.candidates([self.image], containers or [], self.tasks, automatic=True, at=self.at)

    def container(self, ref="mw-test:old", image=None):
        return {
            "Image": image or self.image["Id"],
            "Config": {"Image": ref, "Labels": {}},
            "State": {"Status": "exited"},
        }

    def test_only_completed_expired_owned_image_selected(self):
        self.assertEqual(len(self.plan()), 1)

    def test_stopped_container_protects_image(self):
        self.assertEqual(self.plan([self.container()]), [])

    def test_manifest_digest_reference_protected(self):
        self.assertEqual(self.plan([self.container(image=self.image["RepoDigests"][0])]), [])
        digest = self.image["RepoDigests"][0].rsplit("@", 1)[-1]
        self.assertEqual(self.plan([self.container(image=digest)]), [])

    def test_short_fixed_id_protected(self):
        self.assertEqual(self.plan([self.container(ref="a" * 12, image="other")]), [])

    def test_live_task_protected(self):
        self.tasks["mw-test"].pop("completed_at")
        self.assertEqual(self.plan(), [])

    def test_release_never_deleted(self):
        self.image["Config"]["Labels"][m.PREFIX + "purpose"] = "release"
        self.assertEqual(self.plan(), [])

    def test_missing_or_invalid_expiry_protected(self):
        for value in ["", "invalid", "2026-10-01T00:00:00"]:
            self.image["Config"]["Labels"][m.PREFIX + "expires-at"] = value
            self.assertEqual(self.plan(), [])

    def test_future_expiry_protected(self):
        self.image["Config"]["Labels"][m.PREFIX + "expires-at"] = "2027-10-01T00:00:00Z"
        self.assertEqual(self.plan(), [])

    def test_project_mismatch_protected(self):
        self.tasks["mw-test"]["project"] = "other"
        self.assertEqual(self.plan(), [])

    def test_project_container_protects_other_image(self):
        c = self.container(ref="other", image="other")
        c["Config"]["Labels"]["com.docker.compose.project"] = "mw-test"
        self.assertEqual(self.plan([c]), [])

    def test_rolling_dev_ignores_other_tasks_but_keeps_own_containers(self):
        self.tasks["mw-test"]["project"] = "mw-dev"
        self.image["Config"]["Labels"][m.PREFIX + "project"] = "mw-dev"
        current = self.container(ref="mw-test:current", image="other")
        current["Config"]["Labels"] = {
            "com.docker.compose.project": "mw-dev",
            m.PREFIX + "task": "mw-current",
        }
        self.assertEqual(len(self.plan([current])), 1)
        self.assertEqual(self.plan([current, self.container()]), [])
        current["Config"]["Labels"][m.PREFIX + "task"] = "mw-test"
        self.assertEqual(self.plan([current]), [])

    def test_recovery_block_keeps_image(self):
        self.tasks["mw-test"]["retirement_blocked"] = {"reason": "restore failed"}
        self.assertEqual(self.plan(), [])

    def test_finish_rolling_dev_checks_both_task_volume_labels(self):
        record = {"project": "mw-dev", "purpose": "development"}
        docker = mock.Mock()
        docker.images.return_value = [self.image]
        current = self.container(ref="mw-test:current", image="other")
        current["Config"]["Labels"]["com.docker.compose.project"] = "mw-dev"
        docker.containers.return_value = [current]
        with mock.patch.object(m, "read", return_value=record), mock.patch.object(m, "save") as save:
            for outputs in (["owned-volume"], ["", "legacy-owned-volume"]):
                docker.out.side_effect = outputs
                with self.assertRaisesRegex(ValueError, "still owns volumes"):
                    m.finish(docker, "mw-test")
                save.assert_not_called()
            docker.out.side_effect = ["", ""]
            with mock.patch("builtins.print"):
                m.finish(docker, "mw-test")
            save.assert_called_once()
            self.assertTrue(record["completed_at"])

    def test_unmanaged_protected(self):
        self.image["Config"]["Labels"].pop(m.PREFIX + "managed")
        self.assertEqual(self.plan(), [])


class RetirementSafetyTests(unittest.TestCase):
    def setUp(self):
        self.c = {
            "Id": "pg",
            "Config": {
                "Image": "postgres:14-bookworm",
                "Labels": {
                    "com.docker.compose.project": "mw-test",
                    "com.docker.compose.service": "postgres",
                },
            },
            "Mounts": [
                {"Type": "volume", "Name": "mw-test_pg", "Destination": "/var/lib/postgresql/data"}
            ],
        }
        self.v = {"Name": "mw-test_pg", "Labels": {"com.docker.compose.project": "mw-test"}}

    def test_owned_pg_volume_allowed(self):
        m.validate_retirement("mw-test", [self.c], [self.v], [self.c])

    def test_pg_service_alias_with_owned_volume_allowed(self):
        self.c["Config"]["Labels"]["com.docker.compose.service"] = "pg"
        m.validate_retirement("mw-test", [self.c], [self.v], [self.c])

    def test_full_fixed_pg_id_with_owned_volume_allowed(self):
        self.c['Image'] = self.c['Config']['Image'] = 'sha256:' + 'a' * 64
        m.validate_retirement('mw-test', [self.c], [self.v], [self.c])

    def test_postgres_service_cannot_hide_unknown_database_image(self):
        self.c["Config"]["Image"] = "unknown:latest"
        with self.assertRaises(ValueError):
            m.validate_retirement("mw-test", [self.c], [self.v], [self.c])

    def test_shared_volume_refused(self):
        other = copy.deepcopy(self.c)
        other["Id"] = "other"
        with self.assertRaises(ValueError):
            m.validate_retirement("mw-test", [self.c], [self.v], [self.c, other])

    def test_external_volume_refused(self):
        with self.assertRaises(ValueError):
            m.validate_retirement("mw-test", [self.c], [], [self.c])

    def test_ephemeral_pg_refused(self):
        self.c["Mounts"] = []
        with self.assertRaises(ValueError):
            m.validate_retirement("mw-test", [self.c], [], [self.c])

    def test_bind_pg_refused(self):
        self.c["Mounts"] = [
            {"Type": "bind", "Source": "/data", "Destination": "/var/lib/postgresql/data"}
        ]
        with self.assertRaises(ValueError):
            m.validate_retirement("mw-test", [self.c], [], [self.c])


class RetirementImageTests(unittest.TestCase):
    def setUp(self):
        self.container = {
            "Image": "sha256:gateway",
            "Config": {
                "Image": "nginx:1.28-alpine",
                "Labels": {
                    "com.docker.compose.project": "mw-test",
                    "com.docker.compose.service": "tls",
                },
            },
        }
        self.image = {
            "Id": "sha256:gateway",
            "Config": {"Labels": {}},
            "RepoDigests": [
                "nginx@sha256:201aafcbd9cdd5385d5aaf610b45389944d8c2269c4a6f10e6fdf39f76cab592"
            ],
        }

    def test_verified_shared_tls_image_allowed(self):
        m.validate_retirement_image("mw-test", "mw-test", self.container, self.image)

    def test_unverified_gateway_digest_refused(self):
        self.image["RepoDigests"] = []
        with self.assertRaises(ValueError):
            m.validate_retirement_image("mw-test", "mw-test", self.container, self.image)

    def test_changed_gateway_image_refused(self):
        self.image["Id"] = "sha256:changed"
        with self.assertRaises(ValueError):
            m.validate_retirement_image("mw-test", "mw-test", self.container, self.image)

    def test_task_or_release_labeled_gateway_refused(self):
        for labels in ({"task": "another-task"}, {"purpose": "release"}):
            self.image["Config"]["Labels"] = {m.PREFIX + k: v for k, v in labels.items()}
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                m.validate_retirement_image("mw-test", "mw-test", self.container, self.image)

    def test_unowned_application_cannot_use_gateway_exception(self):
        self.container["Config"]["Labels"]["com.docker.compose.service"] = "web"
        with self.assertRaises(ValueError):
            m.validate_retirement_image("mw-test", "mw-test", self.container, self.image)

    def test_foreign_task_and_release_images_refused(self):
        self.container["Config"]["Image"] = "market-watch-api:test"
        for task, purpose in [("another-task", "acceptance"), ("mw-test", "release")]:
            self.image["Config"]["Labels"] = {
                m.PREFIX + key: value
                for key, value in {
                    "managed": "true",
                    "project": "mw-test",
                    "task": task,
                    "purpose": purpose,
                }.items()
            }
            with self.assertRaises(ValueError):
                m.validate_retirement_image("mw-test", "mw-test", self.container, self.image)


class RetirementPostgresIdentityTests(unittest.TestCase):
    TRUSTED = "postgres@sha256:993166bee3ea12e2baa70f47efe7ba4a191b3e92f44f9767eaefbb6194f53872"

    def setUp(self):
        self.container = {
            "Image": "sha256:actual-pg",
            "Config": {
                "Image": "postgres:14-bookworm",
                "Labels": {
                    "com.docker.compose.project": "mw-test",
                    "com.docker.compose.service": "pg",
                },
            },
        }
        self.image = {
            "Id": "sha256:actual-pg",
            "RepoDigests": [self.TRUSTED],
            "Config": {"Labels": {}},
        }

    def validate(self):
        m.validate_retirement_image("mw-test", "mw-test", self.container, self.image)

    def test_verified_official_pg_alias_allowed(self):
        self.validate()

    def test_pinned_pg1424_reference_allowed(self):
        self.container['Config']['Image'] = m.PG14_IMAGE
        self.assertTrue(m.retirement_postgres(self.container))
        self.validate()

    def test_pinned_pg1424_still_requires_reviewed_actual_digest(self):
        self.container['Config']['Image'] = m.PG14_IMAGE
        self.image['RepoDigests'] = ['postgres@sha256:' + 'f' * 64]
        with self.assertRaises(ValueError):
            self.validate()

    def test_fixed_pg_id_requires_actual_image_and_official_digest(self):
        fixed = 'sha256:' + 'a' * 64
        self.container['Image'] = self.container['Config']['Image'] = fixed
        self.image['Id'] = fixed
        self.assertTrue(m.retirement_postgres(self.container))
        self.validate()
        self.image['RepoDigests'] = []
        with self.assertRaises(ValueError):
            self.validate()

    def test_fixed_pg_id_mismatch_and_wrong_service_are_not_postgres(self):
        self.container['Config']['Image'] = 'sha256:' + 'a' * 64
        self.assertFalse(m.retirement_postgres(self.container))
        self.container['Image'] = self.container['Config']['Image']
        self.container['Config']['Labels']['com.docker.compose.service'] = 'api'
        self.assertFalse(m.retirement_postgres(self.container))

    def test_locally_retagged_pg_refused(self):
        self.image["RepoDigests"] = []
        with self.assertRaises(ValueError):
            self.validate()

    def test_unreviewed_pg_digest_refused(self):
        self.image["RepoDigests"] = ["postgres@sha256:" + "f" * 64]
        with self.assertRaises(ValueError):
            self.validate()

    def test_same_digest_under_other_repository_refused(self):
        self.image["RepoDigests"] = [self.TRUSTED.replace("postgres@", "example/pg@")]
        with self.assertRaises(ValueError):
            self.validate()

    def test_docker_io_normalized_official_digest_allowed(self):
        self.image["RepoDigests"] = ["docker.io/library/" + self.TRUSTED]
        self.validate()

    def test_actual_pg_image_id_mismatch_refused(self):
        self.image["Id"] = "sha256:changed"
        with self.assertRaises(ValueError):
            self.validate()

    def test_foreign_task_or_release_pg_labels_refused(self):
        for labels in (
            {"task": "different-task"},
            {"purpose": "release"},
            {"managed": "true", "task": "mw-test", "project": "mw-test", "purpose": "rollback"},
        ):
            self.image["Config"]["Labels"] = {m.PREFIX + k: v for k, v in labels.items()}
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                self.validate()

    def test_foreign_release_retagged_pg_on_api_service_refused(self):
        self.container["Config"]["Labels"]["com.docker.compose.service"] = "api"
        self.image["RepoDigests"] = []
        self.image["Config"]["Labels"] = {
            m.PREFIX + "task": "foreign-task",
            m.PREFIX + "purpose": "release",
        }
        with self.assertRaises(ValueError):
            self.validate()

    def test_application_actual_image_id_mismatch_refused(self):
        self.container["Config"]["Image"] = "market-watch-api:test"
        self.image["Id"] = "sha256:changed"
        self.image["Config"]["Labels"] = {
            m.PREFIX + k: v
            for k, v in {
                "managed": "true",
                "task": "mw-test",
                "project": "mw-test",
                "purpose": "acceptance",
            }.items()
        }
        with self.assertRaises(ValueError):
            self.validate()


class RetainedDependencyTests(unittest.TestCase):
    def setUp(self):
        self.ident = 'sha256:' + 'c' * 64
        self.container = {'Image': self.ident, 'Config': {'Image': self.ident,
            'Labels': {'com.docker.compose.service': 'api'}}}
        self.image = {'Id': self.ident, 'Config': {'Labels': {}}}

    def validate(self):
        m.validate_retirement_image('mw-test', 'mw-test', self.container, self.image, {self.ident})

    def test_unowned_fixed_dependency_requires_explicit_retention(self):
        with self.assertRaises(ValueError):
            m.validate_retirement_image('mw-test', 'mw-test', self.container, self.image)
        self.validate()

    def test_other_acceptance_dependency_can_be_retained(self):
        self.image['Config']['Labels'] = {m.PREFIX + k: v for k,v in
            {'managed': 'true', 'task': 'mw-other', 'project': 'mw-other', 'purpose': 'acceptance'}.items()}
        self.validate()

    def test_retention_never_accepts_release_rollback_or_partial_labels(self):
        for labels in [{'purpose': 'release'}, {'purpose': 'rollback'}, {'managed': 'true'}]:
            self.image['Config']['Labels'] = {m.PREFIX + k: v for k,v in labels.items()}
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                self.validate()

    def test_retention_rejects_mutable_tag_and_changed_actual_image(self):
        self.container['Config']['Image'] = 'dependency:latest'
        with self.assertRaises(ValueError):
            self.validate()
        self.container['Config']['Image'] = self.ident
        self.image['Id'] = 'sha256:' + 'd' * 64
        with self.assertRaises(ValueError):
            self.validate()

    def test_automatic_cleanup_preserves_recorded_retained_dependency(self):
        image = {'Id': self.ident}
        docker = SimpleNamespace(images=lambda: [image], containers=lambda: [], run=mock.Mock())
        with tempfile.TemporaryDirectory(prefix='mw-cleanup-test-') as directory, \
             mock.patch.object(m, 'STATE', Path(directory)), \
             mock.patch.object(m, 'task_records', return_value={'mw-test': {'retained_images': [self.ident]}}), \
             mock.patch.object(m, 'candidates', return_value=[{'id': self.ident}]), \
             mock.patch('builtins.print'):
            self.assertEqual(m.cleanup(docker, automatic=True, apply=True), [])
        docker.run.assert_not_called()

    def test_restore_counts_include_nonpublic_schema_and_quote_identifiers(self):
        with mock.patch.object(m, 'pg', side_effect=['["public", "normal"]\n["a\\\"b", "custom"]', '4', '7']) as query:
            counts = m.table_counts(None, 'pg', 'user', 'db')
        self.assertEqual(counts, {'"public"."normal"': 4, '"a""b"."custom"': 7})
        self.assertNotIn("schemaname='public'", query.call_args_list[0].args[-1])
        self.assertEqual(query.call_args_list[2].args[-1], 'SELECT count(*) FROM "a""b"."custom"')

    def test_restore_fingerprints_detect_content_change_at_equal_row_count(self):
        docker = SimpleNamespace(run=mock.Mock(side_effect=[
            SimpleNamespace(stdout=b'{"price":1}\n'), SimpleNamespace(stdout=b'{"price":2}\n')]))
        source = m.table_fingerprints(docker, 'pg', 'user', 'original', {'"custom"."prices"': 1})
        restored = m.table_fingerprints(docker, 'pg', 'user', 'restored', {'"custom"."prices"': 1})
        self.assertNotEqual(source, restored)
        self.assertIn('ORDER BY row_to_json(t)::text COLLATE "C"', docker.run.call_args.args[-1])


class TagOwnershipTests(unittest.TestCase):
    def test_other_task_tag_cannot_be_overwritten(self):
        docker = SimpleNamespace(
            run=lambda *a, **k: SimpleNamespace(returncode=0, stdout=b'[{"Config":{"Labels":{}}}]')
        )
        labels = {
            m.PREFIX + k: v
            for k, v in {
                "managed": "true",
                "task": "mw-test",
                "project": "mw-test",
                "purpose": "acceptance",
            }.items()
        }
        with self.assertRaises(ValueError):
            m.check_build_tag(docker, "market-watch-api:dev", labels)


class MonitorTests(unittest.TestCase):
    def test_low_disk_sets_local_warning_and_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as d:
            disk = SimpleNamespace(f_bavail=19 * 2**30, f_frsize=1, f_blocks=142 * 2**30)
            docker = SimpleNamespace(containers=lambda: [])
            args = SimpleNamespace(threshold_gib=20, detail=False)
            with (
                mock.patch.object(m, "STATE", Path(d)),
                mock.patch.object(m.os, "statvfs", return_value=disk),
                mock.patch.object(m.subprocess, "run") as notify,
                mock.patch("builtins.print"),
            ):
                self.assertEqual(m.monitor(docker, args), 3)
                self.assertTrue(m.read(Path(d) / "alert.json")["active"])
                self.assertEqual(notify.call_count, 2)
                # Repeated warning is throttled; record remains active.
                self.assertEqual(m.monitor(docker, args), 3)
                self.assertEqual(notify.call_count, 2)

    def test_above_threshold_clears_alert_without_notification(self):
        with tempfile.TemporaryDirectory() as d:
            disk = SimpleNamespace(f_bavail=21 * 2**30, f_frsize=1, f_blocks=142 * 2**30)
            with (
                mock.patch.object(m, "STATE", Path(d)),
                mock.patch.object(m.os, "statvfs", return_value=disk),
                mock.patch.object(m.subprocess, "run") as notify,
                mock.patch("builtins.print"),
            ):
                self.assertEqual(
                    m.monitor(
                        SimpleNamespace(containers=lambda: []),
                        SimpleNamespace(threshold_gib=20, detail=False),
                    ),
                    0,
                )
                self.assertFalse(m.read(Path(d) / "alert.json")["active"])
                notify.assert_not_called()


class BaseInputTests(unittest.TestCase):
    def test_multistage_only_external_bases(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "Dockerfile"
            p.write_text(
                "FROM --platform=linux/amd64 node:22 AS assets\n"
                "FROM assets AS test\nFROM scratch\nFROM nginx:1.28-alpine\n"
            )
            self.assertEqual(m.dockerfile_bases(p), {"node:22", "nginx:1.28-alpine"})

    def test_arg_base_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "Dockerfile"
            p.write_text("ARG BASE\nFROM ${BASE}\n")
            with self.assertRaises(ValueError):
                m.dockerfile_bases(p)


class BuildGuardTests(unittest.TestCase):
    def test_untracked_build_blocked(self):
        for args in [
            ["build", "."],
            ["buildx", "build", "."],
            ["compose", "-p", "mw-test", "up", "--build"],
        ]:
            with self.assertRaises(ValueError):
                guard.guarded_args(args, "/home/quant/repos/market-watch-main")

    def test_compose_up_cannot_implicitly_build(self):
        self.assertEqual(
            guard.guarded_args(["compose", "up", "-d"], "/home/quant/repos/market-watch-main"),
            ["compose", "up", "-d", "--no-build"],
        )

    def test_other_tasks_pass_through(self):
        self.assertEqual(guard.guarded_args(["build", "."], "/tmp/other"), ["build", "."])

    def test_readonly_commands_pass_through(self):
        self.assertEqual(guard.guarded_args(["ps"], "/home/quant/repos/market-watch"), ["ps"])


if __name__ == "__main__":
    unittest.main()
