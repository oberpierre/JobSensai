"""Rechain: commit a board's detail artifact on top of its already-open PR.

Mixed into ``Publisher``, whose git/gh runners, branch naming, trailer and commit
helpers it uses. The follow-on is pushed without force, so a person's commits on
the PR branch are never overwritten.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from publisher.publisher import FollowOn

logger = logging.getLogger(__name__)

_TRIED = "Rechain tried"


class RechainMixin:
    """The rechain half of ``Publisher``, kept apart from first-time publishing."""

    def is_rechainable(self, basename: str, kind: str, detail_path: str) -> bool:
        """Whether the board's open PR lacks *detail_path* and a person pushed to it.

        A head without the loop's trailer is a person's fix to the index, which the
        detail has not yet been learned against. Anything undeterminable is False, so
        the caller skips the rechain.
        """
        branch = self.branch_for(basename, kind)
        try:
            found = self._gh(
                "pr", "list", "--head", branch, "--state", "open",
                "--json", "files,comments", "--limit", "1",
            )  # fmt: skip
            prs = json.loads(found.stdout or "[]")
            if not prs:
                return False
            if any(f["path"] == detail_path for f in prs[0].get("files", [])):
                return False
            self._fetch_branch(branch)
            head = self._git("rev-parse", f"{self.remote}/{branch}").stdout.strip()
            if any(
                head in c.get("body", "") and _TRIED in c.get("body", "")
                for c in prs[0].get("comments", [])
            ):
                return False
            message = self._git(
                "log", "-1", "--format=%B", f"{self.remote}/{branch}"
            ).stdout
        except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as exc:
            logger.error("Could not check %s for a rechain: %s", branch, exc)
            return False
        return self.trailer not in message

    def _fetch_branch(self, branch: str) -> None:
        self._git(
            "fetch",
            self.remote,
            f"+refs/heads/{branch}:refs/remotes/{self.remote}/{branch}",
        )

    def rechain(
        self,
        basename: str,
        kind: str,
        domain: str,
        work: Callable[[], tuple[bool, str, FollowOn | None, str]],
    ) -> bool:
        """Run *work* on the board's branch and commit what it learns on top of it.

        *work* returns whether the index gate passed on the branch as it stands, its
        output, which replace the report the PR body carries, and the follow-on it
        learned, or None, and why it learned none. The follow-on is pushed without
        force, so a head that moved meanwhile rejects the push rather than losing a
        person's commit, and the PR is marked ready when both gates are green. Returns
        whether a commit was pushed.
        """
        branch = self.branch_for(basename, kind)
        staged: list[str] = []
        tried = ""
        outcome = "failed before a commit was pushed"
        pushed = False
        red = False
        try:
            self._fetch_branch(branch)
            self._git("checkout", "-B", branch, f"{self.remote}/{branch}")
            tried = self._git("rev-parse", "HEAD").stdout.strip()
            index_passed, index_output, step, reason = work()
            red = not index_passed
            if step is None:
                outcome = f"nothing learned: {reason}"
                return False
            staged = step.paths
            self._commit_artifact(
                domain, step.adapter_type, step.kind, step.passed, step.paths
            )
            self._git("push", self.remote, branch)
            pushed = True
            red = red or not step.passed
            outcome = "detail committed on top, PR update failed"
            self._update_body(branch, index_passed, index_output, step)
            ready = index_passed and step.passed
            if ready:
                self._gh("pr", "ready", branch)
            outcome = (
                "detail committed on top, marked ready"
                if ready
                else "detail committed on top, a gate is red"
            )
            return True
        except (subprocess.CalledProcessError, ValueError) as exc:
            logger.error(
                "Rechain failed for %s: %s\nstdout:\n%s\nstderr:\n%s",
                branch,
                exc,
                getattr(exc, "stdout", None) or "",
                getattr(exc, "stderr", None) or "",
            )
            return pushed
        finally:
            self._restore_base_branch(staged)
            if tried:
                if red:
                    outcome += self._demote(branch)
                self._comment_attempt(branch, tried, outcome)

    def _demote(self, branch: str) -> str:
        """Put a ready PR back to draft, treating an unreadable state as ready."""
        try:
            shown = self._gh("pr", "view", branch, "--json", "isDraft")
            if json.loads(shown.stdout or "{}").get("isDraft") is True:
                return ""
        except (subprocess.CalledProcessError, ValueError, OSError):
            pass
        try:
            self._gh("pr", "ready", branch, "--undo")
        except (subprocess.CalledProcessError, OSError) as exc:
            logger.error("Could not convert %s to draft: %s", branch, exc)
            return "; conversion to draft failed"
        return "; converted to draft"

    def _comment_attempt(self, branch: str, head: str, outcome: str) -> None:
        """Record the head tried, which stops the next crawl repeating the attempt."""
        try:
            self._gh("pr", "comment", branch, "--body", f"{_TRIED} {head}: {outcome}")
        except (subprocess.CalledProcessError, OSError) as exc:
            logger.error("Could not comment on %s: %s", branch, exc)

    def _update_body(
        self, branch: str, index_passed: bool, index_output: str, step: FollowOn
    ) -> None:
        """Bring the PR body's index report up to date and add the follow-on's."""
        shown = self._gh("pr", "view", branch, "--json", "body")
        body = json.loads(shown.stdout or "{}").get("body", "")
        body = re.sub(r"\nNo detail artifact came with it:.*?\.\n", "\n", body)
        state = "passing" if index_passed else "FAILING - needs review"
        body = re.sub(
            r"Test suite: \*\*[^*]*\*\*",
            lambda _: f"Test suite: **{state}**",
            body,
            count=1,
        )
        body = re.sub(
            r"```\n.*?\n```",
            lambda _: f"```\n{index_output[-3000:]}\n```",
            body,
            count=1,
            flags=re.DOTALL,
        )
        body = (
            body.rstrip("\n")
            + "\n\n"
            + self._section(
                step.adapter_type, step.kind, step.passed, step.test_output, step.notes
            )
        )
        self._gh("pr", "edit", branch, "--body", body)
