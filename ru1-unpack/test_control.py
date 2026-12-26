"""Offline checks for the privileged boundary. Do not start/delete any real VM."""

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import control as c


class ControllerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(
            patch.multiple(
                c, ROOT=root, CONFIG=root, SLOT=root / "active", CACHE=root / "cache"
            )
        )
        (root / "repo-id").write_text("123")
        stack.enter_context(patch.object(c.jwt, "PyJWKClient"))
        self.claims = dict(
            repository=c.REPO,
            repository_id="123",
            ref="refs/heads/main",
            workflow_ref=c.REPO
            + "/.github/workflows/process-game-release.yml@refs/heads/main",
            event_name="workflow_dispatch",
            environment="ru1",
            runner_environment="github-hosted",
            run_id="321",
            run_attempt="2",
        )
        stack.enter_context(patch.object(c.jwt, "decode", return_value=self.claims))
        self.request = dict(op="create", key="manual-321-2", token="fixture")

    def test_temporary_jwks_outage_retries_before_authorization(self):
        lookup = c.jwt.PyJWKClient.return_value.get_signing_key_from_jwt
        lookup.side_effect = [
            c.jwt.exceptions.PyJWKClientConnectionError("timeout"),
            lookup.return_value,
        ]
        with patch.object(c.time, "sleep") as pause:
            self.assertEqual(c.authorize(self.request), "manual-321-2")
            pause.assert_called_once_with(1)

    def test_invalid_key_never_retried_or_accepted(self):
        lookup = c.jwt.PyJWKClient.return_value.get_signing_key_from_jwt
        lookup.side_effect = c.jwt.exceptions.PyJWKClientError("invalid key")
        self.assertRaises(c.jwt.exceptions.PyJWKClientError, c.authorize, self.request)
        self.assertEqual(lookup.call_count, 1)
        c.jwt.decode.assert_not_called()

    def test_only_hosted_production_source(self):
        self.assertEqual(c.authorize(self.request), "manual-321-2")
        for field in (
            "repository_id",
            "repository",
            "workflow_ref",
            "ref",
            "event_name",
            "environment",
            "runner_environment",
            "run_id",
            "run_attempt",
        ):
            with self.subTest(field), patch.dict(self.claims, {field: "other"}):
                self.assertRaises(c.Refused, c.authorize, self.request)

    def test_reconciler_can_only_remove(self):
        self.claims.update(
            workflow_ref=c.REPO
            + "/.github/workflows/reconcile-release-resources.yml@refs/heads/main",
            event_name="workflow_run",
            run_id="654",
        )
        self.assertRaises(c.Refused, c.authorize, self.request)
        self.request["op"] = "delete"
        self.assertEqual(c.authorize(self.request), "manual-321-2")

    def test_rejects_bad_names(self):
        for value in ("manual-321-2/..", "../outside", "manual-1-0", "manual-00-2"):
            self.assertRaises(c.Refused, c.authorize, dict(self.request, key=value))

    def test_busy_slot_and_stale_cleanup(self):
        with (
            patch.object(c, "inspect", return_value={"key": "manual-321-2"}),
            patch.object(c, "remove") as remove,
        ):
            self.assertRaises(c.Refused, c.operate, self.request, "manual-322-1")
            self.assertEqual(c.operate(dict(op="delete"), "manual-321-1"), "absent")
            remove.assert_not_called()

    def test_wrong_uuid_blocks_destroy(self):
        with (
            patch.object(c, "domains", return_value={"gup-manual-321-2"}),
            patch.object(c, "command", return_value="other") as run,
        ):
            self.assertRaises(
                c.Refused, c.remove, dict(key="manual-321-2", uuid="expected")
            )
            run.assert_called_once_with("virsh", "domuuid", "gup-manual-321-2")

    def test_runner_cache_requires_official_digest(self):
        with patch.object(c, "command") as download:
            c.CACHE.mkdir()
            target = c.CACHE / "runner.tar.gz"
            target.write_bytes(b"fixture")
            digest = c.hashlib.sha256(b"fixture").hexdigest()
            c.cache_runner("2.3.4", digest)
            self.assertRaises(c.Refused, c.cache_runner, "../2.3.4", digest)
            download.assert_not_called()
            download.side_effect = lambda *a, **kw: (
                c.CACHE / "runner.partial"
            ).write_bytes(b"wrong")
            self.assertRaises(c.Refused, c.cache_runner, "2.3.5", "0" * 64)
            self.assertEqual(target.read_bytes(), b"fixture")
            self.assertFalse((c.CACHE / "runner.partial").exists())

    def test_expired_disk_is_removed(self):
        c.SLOT.mkdir()
        (c.SLOT / "lease").write_text('{"key":"manual-321-2","expires":0}')
        (c.SLOT / "root.qcow2").touch()
        with patch.object(c, "domains", return_value=set()):
            self.assertIsNone(c.inspect())
            self.assertFalse(c.SLOT.exists())
            self.assertIsNone(c.inspect())
