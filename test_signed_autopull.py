#!/usr/bin/env python3
"""
End-to-end cryptographic tests for hardened `betsy-autopull.sh`:
  1. Rejects non-SSH / PAT / Azure DevOps origin URLs by default
  2. Rejects unsigned commits pushed to master3
  3. Rejects commits signed by an untrusted / attacker SSH key
  4. Accepts & fast-forwards a commit signed by the trusted SSH signing key
  5. Accepts & fast-forwards a commit signed by the trusted GPG key (with fingerprint pinning)
  6. Rejects force-pushed / rewritten history even when signed
  7. Never contains `sudo cp` root self-overwrite of autopull or systemd units
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
AUTOPULL_SH = REPO_ROOT / "betsy-autopull.sh"


def _run(cmd: list[str], cwd: Path | None = None, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        check=check,
    )


class TestSignedAutopullSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="betsy-autopull-test-"))
        self.bare_remote = self.tmp / "origin.git"
        self.dev_repo = self.tmp / "dev"
        self.vm_repo = self.tmp / "vm"
        self.trust_dir = self.tmp / "etc_betsy"
        self.trust_dir.mkdir()

        # Generate trusted + attacker SSH signing keys
        self.trusted_ssh_key = self.tmp / "trusted_ed25519"
        self.rogue_ssh_key = self.tmp / "rogue_ed25519"
        _run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(self.trusted_ssh_key)])
        _run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(self.rogue_ssh_key)])

        trusted_pub = (self.trusted_ssh_key.with_suffix(".pub")).read_text(encoding="utf-8").strip()
        self.allowed_signers = self.trust_dir / "allowed_signers"
        self.allowed_signers.write_text(f'joe@betsy.local namespaces="git" {trusted_pub}\n', encoding="utf-8")

        # Initialize bare remote + dev clone + vm clone on master3
        _run(["git", "init", "--bare", "--initial-branch=master3", str(self.bare_remote)])
        _run(["git", "clone", str(self.bare_remote), str(self.dev_repo)])
        _run(["git", "checkout", "-b", "master3"], cwd=self.dev_repo)
        _run(["git", "config", "user.name", "Joe"], cwd=self.dev_repo)
        _run(["git", "config", "user.email", "joe@betsy.local"], cwd=self.dev_repo)

        (self.dev_repo / "app.txt").write_text("v1\n", encoding="utf-8")
        _run(["git", "add", "app.txt"], cwd=self.dev_repo)
        _run(["git", "commit", "-m", "initial"], cwd=self.dev_repo)
        _run(["git", "push", "-u", "origin", "master3"], cwd=self.dev_repo)

        _run(["git", "clone", "-b", "master3", str(self.bare_remote), str(self.vm_repo)])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_autopull(self, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env.update({
            "REPO_DIR": str(self.vm_repo),
            "BETSY_AUTOPULL_BRANCH": "master3",
            "BETSY_AUTOPULL_ONCE": "1",
            "BETSY_REQUIRE_SIGNED_COMMIT": "1",
            "BETSY_SIG_MODE": "auto",
            "BETSY_SSH_ALLOWED_SIGNERS": str(self.allowed_signers),
            "BETSY_GPG_KEYRING": str(self.trust_dir / "trusted_signers.gpg"),
            "BETSY_TRUSTED_FINGERPRINTS": str(self.trust_dir / "trusted_fingerprints.txt"),
            "BETSY_ALLOW_PAT_FETCH": "0",
            # Allow local tmp bare repo path in tests while still exercising remote regex gate
            "BETSY_ALLOWED_REMOTE_REGEX": f"^{self.bare_remote}$",
            "BETSY_SKIP_SERVICE_RESTARTS": "1",
            "BETSY_DISABLE_AUTO_PIP_UPGRADE": "1",
        })
        if extra_env:
            env.update(extra_env)
        return _run(["bash", str(AUTOPULL_SH)], env=env, check=False)

    def test_no_root_self_overwrite_in_autopull(self):
        code_lines = "\n".join(
            line for line in AUTOPULL_SH.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        )
        self.assertNotIn("sudo cp", code_lines)
        self.assertNotIn("git reset --hard", code_lines)
        self.assertNotIn("StrictHostKeyChecking=no", code_lines)

    def test_blocks_https_or_azure_devops_remote_by_default(self):
        res = self._run_autopull(extra_env={
            "BETSY_ALLOWED_REMOTE_REGEX": r"^git@github\.com:ActionLJackson/betsy(\.git)?$",
        })
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Blocked untrusted or non-SSH origin URL", res.stdout + res.stderr)

    def test_blocks_unsigned_commit_and_keeps_head_unchanged(self):
        before_sha = _run(["git", "rev-parse", "HEAD"], cwd=self.vm_repo).stdout.strip()
        (self.dev_repo / "app.txt").write_text("v2-unsigned\n", encoding="utf-8")
        _run(["git", "commit", "-am", "unsigned bad push"], cwd=self.dev_repo)
        _run(["git", "push", "origin", "master3"], cwd=self.dev_repo)

        res = self._run_autopull()
        self.assertEqual(res.returncode, 3)
        self.assertIn("UNSIGNED", res.stdout)
        after_sha = _run(["git", "rev-parse", "HEAD"], cwd=self.vm_repo).stdout.strip()
        self.assertEqual(before_sha, after_sha)

    def test_blocks_rogue_ssh_signed_commit(self):
        before_sha = _run(["git", "rev-parse", "HEAD"], cwd=self.vm_repo).stdout.strip()
        (self.dev_repo / "app.txt").write_text("v2-rogue\n", encoding="utf-8")
        _run([
            "git",
            "-c", "gpg.format=ssh",
            "-c", f"user.signingkey={self.rogue_ssh_key}",
            "commit", "-S", "-am", "rogue signed push",
        ], cwd=self.dev_repo)
        _run(["git", "push", "origin", "master3"], cwd=self.dev_repo)

        res = self._run_autopull()
        self.assertEqual(res.returncode, 3)
        self.assertIn("SECURITY-BLOCK", res.stdout)
        after_sha = _run(["git", "rev-parse", "HEAD"], cwd=self.vm_repo).stdout.strip()
        self.assertEqual(before_sha, after_sha)

    def test_accepts_trusted_ssh_signed_fast_forward_and_blocks_force_push(self):
        # 1. Legitimate trusted SSH-signed fast-forward commit succeeds
        (self.dev_repo / "app.txt").write_text("v2-trusted-ssh\n", encoding="utf-8")
        _run([
            "git",
            "-c", "gpg.format=ssh",
            "-c", f"user.signingkey={self.trusted_ssh_key}",
            "commit", "-S", "-am", "trusted ssh signed commit",
        ], cwd=self.dev_repo)
        expected_sha = _run(["git", "rev-parse", "HEAD"], cwd=self.dev_repo).stdout.strip()
        _run(["git", "push", "origin", "master3"], cwd=self.dev_repo)

        res = self._run_autopull()
        self.assertEqual(res.returncode, 0, msg=res.stdout + res.stderr)
        self.assertEqual(_run(["git", "rev-parse", "HEAD"], cwd=self.vm_repo).stdout.strip(), expected_sha)
        self.assertEqual((self.vm_repo / "app.txt").read_text(encoding="utf-8"), "v2-trusted-ssh\n")

        # 2. History rewrite / force-push is BLOCKED even if signed by trusted key!
        _run(["git", "reset", "--hard", "HEAD~1"], cwd=self.dev_repo)
        (self.dev_repo / "app.txt").write_text("v2-rewritten\n", encoding="utf-8")
        _run([
            "git",
            "-c", "gpg.format=ssh",
            "-c", f"user.signingkey={self.trusted_ssh_key}",
            "commit", "-S", "-am", "rewritten force push",
        ], cwd=self.dev_repo)
        _run(["git", "push", "--force", "origin", "master3"], cwd=self.dev_repo)

        res_ff = self._run_autopull()
        self.assertEqual(res_ff.returncode, 2)
        self.assertIn("force-push detected", res_ff.stdout)
        self.assertEqual(_run(["git", "rev-parse", "HEAD"], cwd=self.vm_repo).stdout.strip(), expected_sha)

    def test_accepts_trusted_gpg_signed_commit_and_enforces_fingerprint(self):
        if not shutil.which("gpg"):
            self.skipTest("gpg binary not installed")

        dev_gnupg = self.tmp / "dev_gnupg"
        dev_gnupg.mkdir(mode=0o700)
        gpg_env = dict(os.environ)
        gpg_env["GNUPGHOME"] = str(dev_gnupg)

        batch_spec = (
            "Key-Type: eddsa\n"
            "Key-Curve: ed25519\n"
            "Name-Real: Joe Trusted\n"
            "Name-Email: joe@betsy.local\n"
            "%no-protection\n"
            "%commit\n"
        )
        subprocess.run(["gpg", "--batch", "--gen-key"], input=batch_spec, text=True, env=gpg_env, check=True, capture_output=True)
        fpr_out = _run(["gpg", "--batch", "--with-colons", "--fingerprint"], env=gpg_env).stdout
        fprs = [line.split(":")[9] for line in fpr_out.splitlines() if line.startswith("fpr:")]
        self.assertTrue(fprs)
        primary_fpr = fprs[0]

        pub_gpg = self.trust_dir / "trusted_signers.gpg"
        pub_gpg.write_text(_run(["gpg", "--batch", "--armor", "--export", primary_fpr], env=gpg_env).stdout, encoding="utf-8")
        fpr_file = self.trust_dir / "trusted_fingerprints.txt"
        fpr_file.write_text(f"{primary_fpr}\n", encoding="utf-8")

        (self.dev_repo / "app.txt").write_text("v2-trusted-gpg\n", encoding="utf-8")
        _run([
            "git",
            "-c", "gpg.format=openpgp",
            "-c", f"user.signingkey={primary_fpr}",
            "commit", "-S", "-am", "trusted gpg commit",
        ], cwd=self.dev_repo, env=gpg_env)
        expected_sha = _run(["git", "rev-parse", "HEAD"], cwd=self.dev_repo).stdout.strip()
        _run(["git", "push", "origin", "master3"], cwd=self.dev_repo)

        # Wrong fingerprint allowlist MUST reject even though key is in keyring
        fpr_file.write_text("0000000000000000000000000000000000000000\n", encoding="utf-8")
        res_bad_fpr = self._run_autopull(extra_env={"BETSY_SIG_MODE": "gpg"})
        self.assertEqual(res_bad_fpr.returncode, 3)

        # Matching fingerprint allowlist MUST accept & fast-forward
        fpr_file.write_text(f"{primary_fpr}\n", encoding="utf-8")
        res_ok = self._run_autopull(extra_env={"BETSY_SIG_MODE": "gpg"})
        self.assertEqual(res_ok.returncode, 0, msg=res_ok.stdout + res_ok.stderr)
        self.assertEqual(_run(["git", "rev-parse", "HEAD"], cwd=self.vm_repo).stdout.strip(), expected_sha)


if __name__ == "__main__":
    unittest.main()
