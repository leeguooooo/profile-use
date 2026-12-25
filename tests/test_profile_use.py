#!/usr/bin/env python3
"""Smoke + redaction tests. Run: python3 tests/test_profile_use.py"""

import argparse
import errno
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SPEC = importlib.util.spec_from_file_location(
    "pa", Path(__file__).resolve().parents[1] / "scripts" / "profile_use.py"
)
pa = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(pa)


class TransientReadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory / "personal.profile.json"
        self.path.write_text('{"identity": {"nickname": "ok"}}', encoding="utf-8")

    def load_with_failures(self, *failures, download_ok=False):
        real = Path.read_text
        queue = list(failures)
        self.calls = 0

        def flaky(path, *args, **kwargs):
            self.calls += 1
            if queue:
                raise queue.pop(0)
            return real(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", flaky), \
                mock.patch.object(pa.time, "sleep") as self.sleep, \
                mock.patch.object(pa, "request_icloud_download",
                                  return_value=download_ok) as self.download:
            return pa.load_profile("personal", self.directory)

    def test_evicted_file_is_downloaded_once_then_read(self):
        data = self.load_with_failures(OSError(errno.EDEADLK, "busy"), download_ok=True)
        self.assertEqual(data["identity"]["nickname"], "ok")
        self.assertEqual(self.calls, 2)
        self.download.assert_called_once_with(self.path)
        self.sleep.assert_not_called()

    def test_download_requested_only_once_across_retries(self):
        attempts = len(pa.READ_RETRY_DELAYS) + 1
        failures = [OSError(errno.EDEADLK, "busy") for _ in range(attempts)]
        with self.assertRaises(SystemExit):
            self.load_with_failures(*failures, download_ok=True)
        self.assertEqual(self.calls, attempts)
        self.download.assert_called_once()

    def test_brctl_missing_or_failing_is_harmless(self):
        with mock.patch.object(pa.shutil, "which", return_value=None):
            self.assertFalse(pa.request_icloud_download(self.path))
        with mock.patch.object(pa.shutil, "which", return_value="/usr/bin/brctl"), \
                mock.patch.object(pa.subprocess, "run", side_effect=OSError("boom")):
            self.assertFalse(pa.request_icloud_download(self.path))
        with mock.patch.object(pa.shutil, "which", return_value="/usr/bin/brctl"), \
                mock.patch.object(pa.subprocess, "run",
                                  side_effect=pa.subprocess.TimeoutExpired("brctl", 30)):
            self.assertFalse(pa.request_icloud_download(self.path))

    def test_two_transient_failures_then_success(self):
        for code in (errno.EDEADLK, errno.EAGAIN):
            with self.subTest(code=code):
                data = self.load_with_failures(OSError(code, "busy"), OSError(code, "busy"))
                self.assertEqual(data["identity"]["nickname"], "ok")
                self.assertEqual(self.calls, 3)
                self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [0.25, 0.5])
                self.download.assert_called_once_with(self.path)

    def test_retry_exhaustion_is_actionable_and_bounded(self):
        attempts = len(pa.READ_RETRY_DELAYS) + 1
        failures = [OSError(errno.EDEADLK, "busy") for _ in range(attempts + 1)]
        with self.assertRaises(SystemExit) as caught:
            self.load_with_failures(*failures)
        self.assertEqual(self.calls, attempts)
        self.assertIn("Download it in Finder", str(caught.exception.code))
        self.assertIn(str(self.path), str(caught.exception.code))

    def test_permission_error_is_not_retried(self):
        with self.assertRaises(PermissionError):
            self.load_with_failures(PermissionError(errno.EACCES, "denied"))
        self.assertEqual(self.calls, 1)
        self.sleep.assert_not_called()

    def test_malformed_json_is_not_retried(self):
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(SystemExit) as caught:
            self.load_with_failures()
        self.assertIn("Invalid JSON", str(caught.exception.code))
        self.assertEqual(self.calls, 1)


class RedactionTests(unittest.TestCase):
    def test_legal_names_are_masked(self):
        # Regression: names used to leak in full under the default redacted mode.
        self.assertEqual(pa.redact_value("identity.full_name", "Yamada Taro"), "Y***** T***")
        self.assertEqual(pa.redact_value("identity.given_name", "Taro"), "T***")

    def test_notes_are_masked(self):
        self.assertEqual(pa.redact_value("notes", "allergic to penicillin"), "******************llin")

    def test_email_masked_but_domain_kept(self):
        self.assertEqual(pa.redact_value("contact.email", "taro@example.com"), "t***@example.com")

    def test_dialing_code_is_not_over_redacted(self):
        self.assertEqual(pa.redact_value("contact.phone_country_code", "+81"), "+81")

    def test_phone_and_card_masked(self):
        self.assertEqual(pa.redact_value("contact.phone", "09012345678"), "*********78")
        self.assertEqual(pa.redact_value("payment.card.number", "4111111111111111"), "************1111")

    def test_address_line_masked(self):
        self.assertEqual(pa.redact_value("address.line1", "1-2-3 Shibuya"), "*********buya")


class LeakScanTests(unittest.TestCase):
    # Placeholder data only — the scanner compares against whatever profile is on disk.
    PROFILE = {
        "identity": {"full_name": "Yamada Taro"},
        "address": {
            "postal_code": "150-0002",
            "city": "渋谷区",
            "line1": "渋谷1丁目23番45号",
            "jp": {"postal_code_hyphenated": "150-0002"},
        },
        "contact": {"email": "taro@example.com", "phone_country_code": "+81"},
        "documents": {"bank_card": {"file": "bank_card.jpg", "label": "キャッシュカード"}},
    }

    def scan(self, text, profile=True):
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            if profile:
                pa.write_json(tmp / "personal.profile.json", self.PROFILE)
            doc = tmp / "doc.md"
            doc.write_text(text, encoding="utf-8")
            args = pa.build_parser().parse_args(["--dir", str(tmp), "leak-scan", str(doc)])
            out, code = io.StringIO(), 0
            with contextlib.redirect_stdout(out):
                try:
                    args.func(args)
                except SystemExit as exc:
                    code = exc.code
            return code, out.getvalue()

    def test_reshaped_street_numbers_are_caught(self):
        # Regression: a full-width, hyphenated fragment of the real 番地 shipped in help text.
        code, out = self.scan("full-width (２３－４５), for Japanese forms")
        self.assertEqual(code, 1)
        self.assertIn("personal:address.line1", out)

    def test_postal_code_city_and_name_are_caught_without_echoing_values(self):
        code, out = self.scan("type #postal 150-0002\nwriting 渋谷区 failed\nby yamada taro\n")
        self.assertEqual(code, 1)
        self.assertEqual(out.count('"where"'), 3)
        for value in ("150-0002", "渋谷", "Yamada", "yamada"):
            self.assertNotIn(value, out)

    def test_numbers_retyped_without_separators_are_caught(self):
        # Regression: a bare-digit postal code in an issue body slipped past the scan.
        code, out = self.scan("the 〒 field shows 1500002 correctly")
        self.assertEqual(code, 1)
        self.assertIn("personal:address.postal_code", out)
        self.assertNotIn("1500002", out)

    def test_record_descriptors_are_not_needles(self):
        # Regression: `proves: ["address", ...]` made every "email address" in a README a hit.
        profile = dict(self.PROFILE, documents={"card": {"proves": ["name", "address"], "number": "X1234567"}},
                       vehicles={"bike": {"documents": ["vehicle_license_front"], "dimensions_mm": "1985x720x1170"}})
        with mock.patch.object(self, "PROFILE", profile):
            self.assertEqual(self.scan("the email address and the image dimensions; see vehicle_license_front")[0], 0)
            self.assertEqual(self.scan("card X1234567")[0], 1)

    def test_conventional_names_and_dialing_codes_do_not_fire(self):
        code, _ = self.scan("attach bank_card.jpg (キャッシュカード), dial +81 then 1-2-3\n")
        self.assertEqual(code, 0)

    def test_allow_marker_and_missing_profile(self):
        self.assertEqual(self.scan("150-0002  <!-- profile-use: allow -->")[0], 0)
        # Exit 2 = nothing to compare against; callers (memory-use, the hook) treat it as a skip.
        code, out = self.scan("150-0002", profile=False)
        self.assertEqual(code, 2)
        self.assertIn("no profile found", out)


@unittest.skipUnless(__import__("shutil").which("age") and __import__("shutil").which("age-keygen"), "age not installed")
class BackupTests(unittest.TestCase):
    def cli(self, directory, *argv):
        import contextlib
        import io
        import json

        args = pa.build_parser().parse_args(["--dir", str(directory), *argv])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            args.func(args)
        return json.loads(out.getvalue())

    def test_backup_restore_roundtrip_hides_names_and_skips_unchanged(self):
        import json
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src, repo, out = tmp / "profiles", tmp / "data", tmp / "restored"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["age-keygen", "-o", str(tmp / "id.txt")], check=True, capture_output=True)
            pub = subprocess.run(["age-keygen", "-y", str(tmp / "id.txt")], check=True, capture_output=True, text=True)
            (repo / "recipients.txt").write_text(pub.stdout)
            pa.write_json(src / "personal.profile.json", {"identity": {"full_name": "Yamada Taro"}})
            card = src / "attachments" / "personal" / "residence_card_front.jpg"
            card.parent.mkdir(parents=True)
            card.write_bytes(b"\xff\xd8 fake image")

            first = self.cli(src, "backup", "--repo", str(repo), "--no-push")
            self.assertEqual((first["files"], first["changed"], first["committed"]), (2, 2, True))
            committed = b"".join(p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts)
            for plain in (b"Yamada", b"residence_card", b"personal.profile", b"fake image"):
                self.assertNotIn(plain, committed)

            second = self.cli(src, "backup", "--repo", str(repo), "--no-push")
            self.assertEqual((second["changed"], second["committed"]), (0, False))

            result = self.cli(src, "restore", "--repo", str(repo), "--to", str(out), "--identity", str(tmp / "id.txt"), "--no-pull")
            self.assertEqual(result["restored"], 2)
            self.assertEqual((out / "attachments" / "personal" / "residence_card_front.jpg").read_bytes(), b"\xff\xd8 fake image")
            restored = out / "personal.profile.json"
            self.assertEqual(json.loads(restored.read_text())["identity"]["full_name"], "Yamada Taro")
            self.assertEqual(restored.stat().st_mode & 0o777, 0o600)
            self.assertEqual((out / "attachments").stat().st_mode & 0o777, 0o700)


class UpgradeTests(unittest.TestCase):
    def test_skill_copies_reports_each_channel_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".claude" / "plugins").mkdir(parents=True)
            (home / ".claude" / "plugins" / "installed_plugins.json").write_text(
                '{"version": 2, "plugins": {"profile-use@leeguooooo-plugins": []}}')
            copy = home / ".agents" / "skills" / "profile-use"
            copy.mkdir(parents=True)
            (copy / "SKILL.md").write_text("skill")
            (home / ".claude" / "skills").mkdir(parents=True)
            (home / ".claude" / "skills" / "profile-use").symlink_to(copy)  # same folder, reported once
            not_git = home / "elsewhere"
            not_git.mkdir()
            found = pa.skill_copies(home=home, root=not_git)
        self.assertEqual([c["channel"] for c in found], ["claude-plugin", "copy"])
        self.assertEqual(found[0]["update"], "claude plugin update profile-use@leeguooooo-plugins")

    def notice(self, cache, now, remote_sha, have_commit, env=None):
        import contextlib
        import io
        import subprocess

        calls = []

        def fake_run(cmd, *args, **kwargs):
            calls.append(cmd)
            if "rev-parse" in cmd:
                return subprocess.CompletedProcess(cmd, 0, "/repo\n", "")
            if "ls-remote" in cmd:
                return subprocess.CompletedProcess(cmd, 0, f"{remote_sha}\trefs/heads/main\n", "")
            if "cat-file" in cmd:
                return subprocess.CompletedProcess(cmd, 0 if have_commit else 1, "", "")
            raise AssertionError(f"unexpected {cmd}")

        clean = {k: v for k, v in os.environ.items() if k not in ("CI", "PROFILE_USE_NO_UPDATE_CHECK", "USE_NO_UPDATE_CHECK", "USE_NO_AUTOUPDATE")}
        clean.update({"XDG_CACHE_HOME": cache, **(env or {})})
        err, out = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, clean, clear=True), \
                mock.patch.object(pa.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            pa.print_update_notice(now=now)
        return err.getvalue(), out.getvalue(), calls

    def test_notice_goes_to_stderr_once_and_is_throttled_for_a_day(self):
        with tempfile.TemporaryDirectory() as cache:
            err, out, calls = self.notice(cache, 1_000_000, "a" * 40, have_commit=False)
            self.assertIn("profile-use has a newer version on GitHub", err)
            self.assertEqual(out, "")
            self.assertTrue(any("ls-remote" in c for c in calls))
            # Within 24 h: the cached answer is reused, no network call.
            err, _, calls = self.notice(cache, 1_000_000 + 3600, "b" * 40, have_commit=False)
            self.assertIn("newer version", err)
            self.assertFalse(any("ls-remote" in c for c in calls))
            # After 24 h it checks again.
            _, _, calls = self.notice(cache, 1_000_000 + 25 * 3600, "b" * 40, have_commit=False)
            self.assertTrue(any("ls-remote" in c for c in calls))

    def test_no_notice_when_checkout_already_has_the_commit(self):
        with tempfile.TemporaryDirectory() as cache:
            err, _, _ = self.notice(cache, 1_000_000, "a" * 40, have_commit=True)
        self.assertEqual(err, "")

    def test_opt_out_skips_the_check_entirely(self):
        for key in ("CI", "PROFILE_USE_NO_UPDATE_CHECK", "USE_NO_UPDATE_CHECK", "USE_NO_AUTOUPDATE"):
            with tempfile.TemporaryDirectory() as cache:
                err, _, calls = self.notice(cache, 1_000_000, "a" * 40, have_commit=False, env={key: "1"})
            self.assertEqual((err, calls), ("", []), key)


class SensitivityMatchTests(unittest.TestCase):
    def test_segment_aware_prefix(self):
        self.assertTrue(pa.is_high_sensitivity("payment.card.number"))
        self.assertTrue(pa.is_high_sensitivity("tax"))
        self.assertFalse(pa.is_high_sensitivity("taxonomy"))  # must not over-match
        self.assertTrue(pa.is_high_sensitivity("vehicles.motorcycle.vin"))
        self.assertFalse(pa.is_high_sensitivity("address.city"))

    def test_street_address_is_high_sensitivity(self):
        # Regression: values no-field dump used to leak the full street address
        # because address.line1/line2 were absent from HIGH_SENSITIVITY_PREFIXES.
        self.assertTrue(pa.is_high_sensitivity("address.line1"))
        self.assertTrue(pa.is_high_sensitivity("address.line2"))

    def test_jp_street_components_are_high_sensitivity(self):
        # 番地 / 建物名 are as precise as line1/line2 and must not leak through
        # the no-field values dump or redacted show.
        self.assertTrue(pa.is_high_sensitivity("address.jp.banchi"))
        self.assertTrue(pa.is_high_sensitivity("address.jp.building"))
        self.assertEqual(pa.redact_value("address.jp.banchi", "1-2-3"), pa.mask_tail("1-2-3", 4))
        # 都道府県 / 市区町村 stay low sensitivity (like region/city), shown raw for filling.
        self.assertFalse(pa.is_high_sensitivity("address.jp.prefecture"))
        self.assertFalse(pa.is_high_sensitivity("address.jp.city"))
        self.assertEqual(pa.redact_value("address.jp.city", "千代田区千代田"), "千代田区千代田")

    def test_document_metadata_is_high_sensitivity(self):
        # Regression: documents.<doc>.label/source carried PII through redacted show.
        self.assertTrue(pa.is_high_sensitivity("documents.residence_card_front.label"))
        self.assertEqual(
            pa.redact_value("documents.x.source", "lark chat 2026-01-01"),
            pa.mask_tail("lark chat 2026-01-01", 4),
        )


class PathTests(unittest.TestCase):
    def test_set_get_roundtrip(self):
        data = {}
        pa.set_path(data, "address.jp.prefecture", "Hokkaido")
        self.assertEqual(pa.get_path(data, "address.jp.prefecture"), "Hokkaido")

    def test_set_under_non_object_raises(self):
        data = {"payment": {"card": {"number": "x"}}}
        with self.assertRaises(ValueError):
            pa.set_path(data, "payment.card.number.foo", "y")

    def test_empty_path_rejected(self):
        with self.assertRaises(ValueError):
            pa.set_path({}, "address..city", "x")

    def test_default_dir_uses_icloud_root_even_before_agent_folder_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            icloud_root = home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
            icloud_root.mkdir(parents=True)
            with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(pa.Path, "home", return_value=home):
                self.assertEqual(
                    pa.default_dir(),
                    icloud_root / "Agent Profiles" / "profile-use",
                )


class AttachmentTests(unittest.TestCase):
    def run_cli(self, tmp, *argv):
        import contextlib
        import io

        parser = pa.build_parser()
        args = parser.parse_args(["--dir", str(tmp), *argv])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            args.func(args)
        return out.getvalue()

    def test_attach_list_path_detach_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.run_cli(tmp, "init", "--profile", "personal")
            source = tmp / "card.JPG"
            source.write_bytes(b"fake image bytes")

            self.run_cli(tmp, "attach", str(source), "--doc", "residence_card_front", "--label", "front")
            dest = tmp / "attachments" / "personal" / "residence_card_front.jpg"
            self.assertTrue(dest.is_file())
            self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
            self.assertTrue(source.exists())  # copy by default, not move

            import json as _json

            listing = _json.loads(self.run_cli(tmp, "attachments"))
            self.assertIn("residence_card_front", listing["documents"])
            self.assertTrue(listing["documents"]["residence_card_front"]["exists"])

            path_out = self.run_cli(tmp, "attachment-path", "--doc", "residence_card_front").strip()
            self.assertEqual(path_out, str(dest))

            self.run_cli(tmp, "detach", "--doc", "residence_card_front")
            self.assertFalse(dest.exists())
            listing = _json.loads(self.run_cli(tmp, "attachments"))
            self.assertEqual(listing["documents"], {})

    def test_attach_move_deletes_source_and_force_replaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.run_cli(tmp, "init", "--profile", "personal")
            source = tmp / "a.png"
            source.write_bytes(b"v1")
            self.run_cli(tmp, "attach", str(source), "--doc", "bank_card", "--move")
            self.assertFalse(source.exists())

            other = tmp / "b.jpg"
            other.write_bytes(b"v2")
            with self.assertRaises(SystemExit):
                self.run_cli(tmp, "attach", str(other), "--doc", "bank_card")
            self.run_cli(tmp, "attach", str(other), "--doc", "bank_card", "--force")
            # extension changed: old .png file is cleaned up, new .jpg tracked
            self.assertFalse((tmp / "attachments" / "personal" / "bank_card.png").exists())
            self.assertTrue((tmp / "attachments" / "personal" / "bank_card.jpg").is_file())

    def test_invalid_doc_key_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.run_cli(tmp, "init", "--profile", "personal")
            source = tmp / "a.png"
            source.write_bytes(b"x")
            with self.assertRaises(SystemExit):
                self.run_cli(tmp, "attach", str(source), "--doc", "../escape")


class SecurityTests(unittest.TestCase):
    def run_cli(self, tmp, *argv):
        import contextlib
        import io

        parser = pa.build_parser()
        args = parser.parse_args(["--dir", str(tmp), *argv])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            args.func(args)
        return out.getvalue()

    def test_profile_name_traversal_rejected(self):
        # Regression: --profile was interpolated into a path with no validation,
        # so ../.. escaped the protected profile directory.
        with self.assertRaises(SystemExit):
            pa.profile_path("../../etc/passwd")
        with self.assertRaises(SystemExit):
            pa.attachments_dir("../../tmp/x")
        with self.assertRaises(SystemExit):
            pa.profile_path("a/b")
        # ordinary names still work
        self.assertTrue(str(pa.profile_path("personal", Path("/x"))).endswith("personal.profile.json"))

    def test_init_with_traversal_name_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            with self.assertRaises(SystemExit):
                self.run_cli(tmp, "init", "--profile", "../escape")

    def test_poisoned_document_file_cannot_delete_outside_dir(self):
        # Regression: detach trusted documents.<doc>.file verbatim, giving an
        # arbitrary-file-delete primitive when the value was poisoned via set.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.run_cli(tmp, "init", "--profile", "personal")
            victim = tmp / "victim.txt"
            victim.write_text("do not delete")
            self.run_cli(tmp, "set", "documents.evil.file", "../../victim.txt")
            with self.assertRaises(SystemExit):
                self.run_cli(tmp, "detach", "--doc", "evil")
            self.assertTrue(victim.exists())  # untouched

    def test_profile_written_0600_and_dir_0700(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.run_cli(tmp, "init", "--profile", "personal")
            prof = tmp / "personal.profile.json"
            self.assertEqual(prof.stat().st_mode & 0o777, 0o600)
            self.assertEqual(tmp.stat().st_mode & 0o777, 0o700)
            # no leftover temp file
            self.assertEqual(list(tmp.glob(".*.tmp")), [])


class VaultCliLookupTests(unittest.TestCase):
    """Which vault CLI is used, and what fix hints name."""

    def test_prefers_bitwarden_use_then_local_install_then_rbw(self):
        both = {"bitwarden-use": "/opt/bin/bitwarden-use", "rbw": "/opt/bin/rbw"}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(pa.Path, "home", return_value=Path(tmp)):
            with mock.patch.object(pa.shutil, "which", side_effect=both.get):
                self.assertEqual(pa.rbw_binary(), "/opt/bin/bitwarden-use")
                self.assertEqual(pa.vault_cli(), "bitwarden-use")
            with mock.patch.object(pa.shutil, "which", side_effect={"rbw": "/opt/bin/rbw"}.get):
                self.assertEqual(pa.rbw_binary(), "/opt/bin/rbw")
                self.assertEqual(pa.vault_cli(), "rbw")
                # install.sh's target wins over rbw even when not on PATH yet
                local = Path(tmp) / ".local" / "bin" / "bitwarden-use"
                local.parent.mkdir(parents=True)
                local.write_text("#!/bin/sh\n")
                local.chmod(0o755)
                self.assertEqual(pa.rbw_binary(), str(local))
            with mock.patch.object(pa.shutil, "which", return_value=None):
                local.unlink()
                self.assertIsNone(pa.rbw_binary())
                self.assertEqual(pa.vault_cli(), "bitwarden-use")


class VaultTests(unittest.TestCase):
    """rbw adapter. The subprocess boundary is mocked; live tests run against a
    real Vaultwarden separately."""

    def setUp(self):
        # These tests speak rbw's text format, so resolve the CLI as rbw whatever
        # this machine has installed (bitwarden-use has its own test). Tests that
        # mock shutil.which to simulate "not installed" still go through the mock.
        real_which = pa.shutil.which

        def binary():
            return "/usr/local/bin/rbw" if pa.shutil.which is real_which else pa.shutil.which("rbw")

        patcher = mock.patch.object(pa, "rbw_binary", side_effect=binary)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _completed(self, returncode=0, stdout="", stderr=""):
        import subprocess

        return subprocess.CompletedProcess(args=["rbw"], returncode=returncode, stdout=stdout, stderr=stderr)

    def run_cli(self, *argv):
        import contextlib
        import io

        parser = pa.build_parser()
        args = parser.parse_args(list(argv))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            args.func(args)
        return out.getvalue()

    def test_normalize_domain_strips_scheme_port_path_www(self):
        self.assertEqual(pa.normalize_domain("https://www.Example.com:443/login?x=1"), "example.com")
        self.assertEqual(pa.normalize_domain("user@mail.example.co/path"), "mail.example.co")

    def test_domain_base_takes_last_two_labels(self):
        self.assertEqual(pa.domain_base("a.b.example.com"), "example.com")
        self.assertEqual(pa.domain_base("example.com"), "example.com")

    def test_domain_base_handles_multi_label_public_suffix(self):
        # Regression: rakuten.co.jp collapsed to "co.jp", matching every .co.jp item.
        self.assertEqual(pa.domain_base("rakuten.co.jp"), "rakuten.co.jp")
        self.assertEqual(pa.domain_base("shop.rakuten.co.jp"), "rakuten.co.jp")
        self.assertEqual(pa.domain_base("example.co.uk"), "example.co.uk")

    def test_match_entries_does_not_match_on_shared_public_suffix(self):
        # rakuten.co.jp must not pull in unrelated .co.jp items via "co.jp".
        entries = [
            {"id": "1", "name": "amazon.co.jp", "user": "a"},
            {"id": "2", "name": "paypay-sec.co.jp", "user": "b"},
            {"id": "3", "name": "Rakuten", "user": "c"},
        ]
        names = {m["name"] for m in pa.match_entries(entries, "rakuten.co.jp")}
        self.assertEqual(names, {"Rakuten"})  # the bare-brand item, and nothing else

    def test_match_entries_by_name_and_base(self):
        entries = [
            {"id": "1", "name": "GitHub", "user": "a"},
            {"id": "2", "name": "login.example.com", "user": "b"},
            {"id": "3", "name": "unrelated", "user": "c"},
        ]
        names = {m["name"] for m in pa.match_entries(entries, "https://example.com/")}
        self.assertEqual(names, {"login.example.com"})

    def test_bitwarden_use_reads_raw_json_with_reveal(self):
        import json

        raw = json.dumps({
            "data": {"password": "s3cr3t", "totp": None, "username": "taro@example.com",
                     "uris": [{"match_type": None, "uri": "https://example.com"}]},
            "fields": [], "id": "x", "name": "Example", "notes": "",
        })
        binary = "/home/u/.local/bin/bitwarden-use"
        with mock.patch.object(pa, "rbw_binary", return_value=binary), \
                mock.patch.object(pa.subprocess, "run", return_value=self._completed(stdout=raw)) as run:
            cred = pa.get_credential("Example")
            with self.assertRaises(pa.VaultError):
                pa.deep_uri_match([{"id": "x", "name": "Example", "user": ""}], "example.com")
        self.assertEqual(run.call_args[0][0], [binary, "get", "--reveal", "--raw", "Example"])
        self.assertEqual(cred, {"password": "s3cr3t", "username": "taro@example.com",
                                "uris": ["https://example.com"], "totp": ""})

    def test_bitwarden_use_login_matches_uri_and_reveals_only_the_confirmed_id(self):
        import json as _json

        calls = []

        def fake_run(*args):
            calls.append(args)
            if args[0] == "unlocked":
                return self._completed(0)
            if args[0] == "login" and "--reveal" not in args:
                return self._completed(0, _json.dumps({
                    "code": None, "id": "uuid-1", "name": "メルカリ",
                    "password": "[redacted]", "username": "[redacted]"}))
            if args[0] == "login":
                return self._completed(0, _json.dumps({
                    "code": "123456", "id": "uuid-1", "name": "メルカリ",
                    "password": "s3cr3t", "username": "taro@example.com"}))
            raise AssertionError(f"unexpected call {args}")

        with mock.patch.object(pa, "rbw_binary", return_value="/x/bitwarden-use"), \
                mock.patch.object(pa, "_run_rbw", side_effect=fake_run):
            red = _json.loads(self.run_cli("login", "--domain", "jp.mercari.com"))
            self.assertEqual((red["item"], red["password"], red["username"]), ("メルカリ", "********", "[redacted]"))
            self.assertFalse(any("--reveal" in call for call in calls))  # no Touch ID just to orient

            raw = _json.loads(self.run_cli("login", "--domain", "jp.mercari.com", "--reveal"))
            self.assertEqual((raw["username"], raw["password"], raw["totp"]), ("taro@example.com", "s3cr3t", "123456"))
            # The reveal is pinned to the id the probe confirmed.
            self.assertEqual(calls[-1], ("login", "--domain", "jp.mercari.com", "--name", "uuid-1", "--reveal"))

    def test_bitwarden_use_login_lists_candidates_without_revealing(self):
        import json as _json

        def fake_run(*args):
            if args[0] == "unlocked":
                return self._completed(0)
            if "--reveal" in args:
                raise AssertionError("must not reveal while ambiguous")
            # Real bitwarden-use shape: empty stdout, candidates JSON then a hint on stderr.
            return self._completed(1, "", _json.dumps({"candidates": [
                {"id": "a", "name": "Example", "username": "[redacted]"},
                {"id": "b", "name": "Example 2", "username": "[redacted]"}]}) + "\nrbw login: expected one match")

        with mock.patch.object(pa, "rbw_binary", return_value="/x/bitwarden-use"), \
                mock.patch.object(pa, "_run_rbw", side_effect=fake_run):
            with self.assertRaises(SystemExit):
                self.run_cli("login", "--domain", "example.com", "--reveal")

    def test_parse_rbw_full(self):
        cred = pa.parse_rbw_full("s3cr3t\nUsername: taro@example.com\nURI: https://example.com\nTOTP: 123456")
        self.assertEqual(cred["password"], "s3cr3t")
        self.assertEqual(cred["username"], "taro@example.com")
        self.assertEqual(cred["uris"], ["https://example.com"])
        self.assertEqual(cred["totp"], "123456")

    def test_redact_credential_hides_password_and_user(self):
        red = pa.redact_credential({"password": "s3cr3t", "username": "taro@example.com", "totp": "123456"})
        self.assertEqual(red["password"], "********")  # fixed width, no length leak
        self.assertEqual(red["username"], "t***@example.com")
        self.assertEqual(red["totp"], "present")  # presence only, never the code

    def test_login_redacted_by_default(self):
        list_out = "1\tExample\ttaro@example.com\n2\tOther\tx\n"
        full_out = "s3cr3t\nUsername: taro@example.com\nURI: https://example.com"

        def fake_run(*args):
            if args[0] == "unlocked":
                return self._completed(0)
            if args[0] == "list":
                return self._completed(0, list_out)
            if args[0] == "get":
                return self._completed(0, full_out)
            return self._completed(1, stderr="unexpected")

        with mock.patch.object(pa, "_run_rbw", side_effect=fake_run):
            import json as _json

            payload = _json.loads(self.run_cli("login", "--domain", "example.com"))
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["item"], "Example")
            self.assertEqual(payload["password"], "********")
            self.assertNotIn("s3cr3t", _json.dumps(payload))

            revealed = _json.loads(self.run_cli("login", "--domain", "example.com", "--reveal"))
            self.assertEqual(revealed["password"], "s3cr3t")

    def test_login_reports_multiple_matches_without_fetching_secrets(self):
        list_out = "1\texample.com\ta\n2\tlogin.example.com\tb\n"

        def fake_run(*args):
            if args[0] == "unlocked":
                return self._completed(0)
            if args[0] == "list":
                return self._completed(0, list_out)
            if args[0] == "get":
                raise AssertionError("must not fetch a password while ambiguous")
            return self._completed(1)

        with mock.patch.object(pa, "_run_rbw", side_effect=fake_run):
            import json as _json

            with self.assertRaises(SystemExit):
                out = self.run_cli("login", "--domain", "example.com")
                self.assertFalse(_json.loads(out)["ok"])

    def test_login_unlocks_itself_then_errors_when_still_locked(self):
        with mock.patch.object(pa, "_run_rbw", return_value=self._completed(1)), \
                mock.patch.object(pa.subprocess, "run", return_value=self._completed(1)) as run, \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit):
                self.run_cli("login", "--domain", "example.com")
        self.assertEqual(run.call_args.args[0][1:], ["unlock"])

    def test_missing_rbw_raises_with_install_hint(self):
        with mock.patch.object(pa.shutil, "which", return_value=None):
            with self.assertRaises(SystemExit) as ctx:
                pa._run_rbw("list")
            self.assertIn("bitwarden-use not found", str(ctx.exception))
            self.assertIn("bitwarden-use/main/install.sh | sh", str(ctx.exception))

    def test_vault_setup_configures_and_surfaces_unlock_step(self):
        calls = []

        def fake_run(*args):
            calls.append(args)
            if args[:2] == ("config", "set"):
                return self._completed(0)
            if args == ("config", "show"):
                return self._completed(0, '{"base_url": "https://bit.leeguoo.com", "email": "me@x.com"}')
            if args == ("unlocked",):
                return self._completed(1)  # locked
            return self._completed(1)

        with mock.patch.object(pa.shutil, "which", return_value="/usr/local/bin/rbw"):
            with mock.patch.object(pa, "_run_rbw", side_effect=fake_run):
                import json as _json

                out = _json.loads(
                    self.run_cli("vault-setup", "--base-url", "https://bit.leeguoo.com", "--email", "me@x.com")
                )
        self.assertTrue(out["ok"])
        self.assertEqual(out["configured"], ["base_url", "email"])
        self.assertEqual(out["email"], "m***@x.com")  # masked, never raw
        self.assertFalse(out["unlocked"])
        self.assertIn("rbw login", out["next_step"])  # the one human step

    def test_vault_setup_without_install_flag_refuses_when_missing(self):
        with mock.patch.object(pa.shutil, "which", return_value=None):
            with self.assertRaises(SystemExit):
                self.run_cli("vault-setup", "--base-url", "https://x")



class ValueFormatTests(unittest.TestCase):
    """#3: agents were converting phone numbers and full-width digits in shell
    with ad-hoc regexes at fill time. `values` now does it, and only when it
    can do so honestly."""

    def run_cli(self, tmp, *argv):
        import contextlib
        import io

        parser = pa.build_parser()
        args = parser.parse_args(["--dir", str(tmp), *argv])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            args.func(args)
        return out.getvalue()

    def test_format_phone_domestic_and_e164(self):
        self.assertEqual(pa.format_phone("070-1234-5678", "81", "domestic"), "07012345678")
        self.assertEqual(pa.format_phone("070-1234-5678", "+81", "e164"), "+817012345678")
        self.assertEqual(pa.format_phone("+81 70 1234 5678", "81", "domestic"), "07012345678")
        self.assertEqual(pa.format_phone("+81 70 1234 5678", "81", "e164"), "+817012345678")

    def test_format_phone_never_guesses_without_a_country_code(self):
        # +81 70 vs a national 070 cannot be told apart without the code, so
        # the value must come back untouched rather than mangled.
        self.assertEqual(pa.format_phone("070-1234-5678", None, "domestic"), "070-1234-5678")
        self.assertEqual(pa.format_phone("070-1234-5678", "", "e164"), "070-1234-5678")
        self.assertEqual(pa.format_phone(12345, "81", "e164"), 12345)

    def test_to_fullwidth_matches_the_bank_form(self):
        self.assertEqual(pa.to_fullwidth("1番2-3号"), "１番２－３号")
        self.assertEqual(pa.to_fullwidth("100-0001"), "１００－０００１")
        # Kana/kanji/spaces untouched; nested containers handled; non-strings pass.
        self.assertEqual(pa.to_fullwidth({"r": ["Room 101", 7]}), {"r": ["Ｒｏｏｍ １０１", 7]})

    def test_values_applies_formats_only_where_they_belong(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.run_cli(tmp, "init", "--profile", "personal")
            self.run_cli(tmp, "set", "contact.phone", "070-1234-5678")
            self.run_cli(tmp, "set", "contact.phone_country_code", "81")
            self.run_cli(tmp, "set", "address.jp.postal_code_hyphenated", "100-0001")

            import json

            out = json.loads(self.run_cli(tmp, "values", "contact.phone", "address.jp.postal_code_hyphenated", "--phone-format", "domestic"))
            self.assertEqual(out["contact.phone"], "07012345678")
            # --phone-format must not touch non-phone fields.
            self.assertEqual(out["address.jp.postal_code_hyphenated"], "100-0001")

            out = json.loads(self.run_cli(tmp, "values", "contact.phone", "--phone-format", "e164"))
            self.assertEqual(out["contact.phone"], "+817012345678")

            out = json.loads(self.run_cli(tmp, "values", "address.jp.postal_code_hyphenated", "--format", "jp-fullwidth"))
            self.assertEqual(out["address.jp.postal_code_hyphenated"], "１００－０００１")

            # No country code on file → phone comes back exactly as stored.
            self.run_cli(tmp, "unset", "contact.phone_country_code")
            out = json.loads(self.run_cli(tmp, "values", "contact.phone", "--phone-format", "domestic"))
            self.assertEqual(out["contact.phone"], "070-1234-5678")


class CodeTests(unittest.TestCase):
    """`code` reads second-factor codes from message-use (SMS) and mail-use."""

    NOW = pa.datetime.datetime(2026, 1, 1, 12, 0, tzinfo=pa.datetime.timezone.utc)

    def test_durations(self):
        self.assertEqual(pa.parse_duration("90"), 90)
        self.assertEqual(pa.parse_duration("10m"), 600)
        self.assertEqual(pa.parse_duration("2h"), 7200)
        with self.assertRaises(SystemExit):
            pa.parse_duration("soon")

    def test_sms_payload_and_empty(self):
        hit = pa.parse_sms_code('{"code": "123456", "brand": "GitHub", "age_seconds": 12, "text": "secret body"}', self.NOW)
        self.assertEqual(hit, {"code": "123456", "source": "sms", "from": "GitHub", "age_seconds": 12})
        self.assertIsNone(pa.parse_sms_code("null", self.NOW))

    def test_mail_picks_newest_and_drops_low_confidence(self):
        payload = json.dumps({"success": True, "candidates": [
            {"code": "111111", "confidence": "high", "from": "noreply@example.com", "subject": "Your code", "date": "2026-01-01T11:50:00Z"},
            {"code": "222222", "confidence": "high", "from": "noreply@example.com", "subject": "Your code", "date": "2026-01-01T11:59:00Z"},
            {"code": "3210981", "confidence": "low", "from": "news@shop.example", "subject": "Sale", "date": "2026-01-01T11:59:30Z"},
        ]})
        hit = pa.parse_mail_code(payload, self.NOW, None)
        self.assertEqual((hit["code"], hit["age_seconds"]), ("222222", 60))

    def test_mail_sender_filter_matches_from_or_subject(self):
        payload = json.dumps({"success": True, "candidates": [
            {"code": "111111", "confidence": "high", "from": "a@github.com", "subject": "x", "date": "2026-01-01T11:59:00Z"},
            {"code": "222222", "confidence": "high", "from": "b@other.com", "subject": "Amazon sign-in", "date": "2026-01-01T11:58:00Z"},
        ]})
        self.assertEqual(pa.parse_mail_code(payload, self.NOW, "amazon")["code"], "222222")
        self.assertIsNone(pa.parse_mail_code(payload, self.NOW, "paypal"))

    def test_wait_ignores_a_stale_code_from_the_last_login(self):
        stale = {"code": "999999", "source": "sms", "from": "GitHub", "age_seconds": 3600}
        with mock.patch.object(pa, "code_source_binary", return_value="/bin/true"), \
                mock.patch.object(pa, "fetch_code", return_value=stale), \
                mock.patch.object(pa.time, "sleep"), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            with self.assertRaises(SystemExit):
                pa.command_code(argparse.Namespace(via="sms", since="10m", wait="1s", sender=None))
        self.assertFalse(json.loads(out.getvalue())["ok"])

    def test_one_failing_source_does_not_hide_the_other(self):
        def fetch(source, since, sender):
            if source == "mail":
                raise RuntimeError("imap timeout")
            return {"code": "123456", "source": "sms", "from": "", "age_seconds": 5}
        with mock.patch.object(pa, "code_source_binary", return_value="/bin/true"), \
                mock.patch.object(pa, "fetch_code", side_effect=fetch), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            pa.command_code(argparse.Namespace(via="auto", since="10m", wait=None, sender=None))
        result = json.loads(out.getvalue())
        self.assertEqual((result["code"], result["errors"]), ("123456", {"mail": "imap timeout"}))


class AutoUnlockTests(unittest.TestCase):
    """A locked vault is unlocked by the agent itself, keychain first."""

    def _ok(self, code=0):
        return pa.subprocess.CompletedProcess([], code, "", "")

    def test_already_unlocked_runs_nothing(self):
        with mock.patch.object(pa, "vault_unlocked", return_value=True), \
                mock.patch.object(pa.subprocess, "run") as run:
            pa.ensure_vault_unlocked()
        run.assert_not_called()

    def test_keychain_unlock_avoids_the_dialog(self):
        with mock.patch.object(pa, "vault_unlocked", side_effect=[False, True]), \
                mock.patch.object(pa, "rbw_binary", return_value="/x/bitwarden-use"), \
                mock.patch.object(pa.subprocess, "run", return_value=self._ok()) as run:
            pa.ensure_vault_unlocked()
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][1:], ["unlock", "--keychain"])

    def test_falls_back_to_pinentry_then_reports_still_locked(self):
        with mock.patch.object(pa, "vault_unlocked", return_value=False), \
                mock.patch.object(pa, "rbw_binary", return_value="/x/bitwarden-use"), \
                mock.patch.object(pa.subprocess, "run", return_value=self._ok(1)) as run, \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(pa.VaultError):
                pa.ensure_vault_unlocked()
        self.assertEqual(run.call_args.args[0][1:], ["unlock"])
        self.assertIs(run.call_args.kwargs["stdin"], pa.subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
