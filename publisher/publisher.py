"""Publish a generated artifact to a branch and a draft/ready pull request.

Stages the paths it is given, commits them (Arlo notation whose risk marks red vs
green), pushes, and opens a PR. Draft PR when the artifact's tests are red, ready when
green. The checkout may hold other work, because each publish branches off the remote
base and commits only its own paths. Assumes ``git`` push credentials and an
authenticated ``gh`` are already configured.
"""

import json
import logging
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# Marks machine-generated commits. Reserved for the agent runner.
# GitHub attributes a co-author by matching this address, so the domain has to be one
# we hold: anyone who can register it can verify the address and claim every one of
# these commits, retroactively.
AGENT_TRAILER = "Co-Authored-By: JobSensai Agent <agent@jobsensai.oberpierre.com>"
_TRIED = "Rechain tried"


@dataclass(frozen=True)
class FollowOn:
    """A further artifact committed on the branch after the first, in the same PR."""

    adapter_type: str
    kind: str
    paths: list[str]
    passed: bool
    test_output: str
    notes: str = ""


class Publisher:
    def __init__(
        self,
        repo_root: Path,
        base_branch: str = "main",
        remote: str = "origin",
        trailer: str = AGENT_TRAILER,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.base_branch = base_branch
        self.remote = remote
        self.trailer = trailer

    def branch_for(self, basename: str, kind: str) -> str:
        """The branch one artifact publishes on."""
        return f"feature/{kind}-{basename}"

    def has_existing_pr(
        self,
        basename: str,
        kind: str,
        *,
        also: Sequence[str] = (),
        board: tuple[str, str] | None = None,
    ) -> bool | None:
        """Whether a PR was ever opened for *basename*, None when undeterminable.

        Closed PRs count. A human closing a generated adapter is a decision not to take
        it, and since generation is deterministic enough to produce the same adapter
        again, re-opening it would re-submit work that was already rejected.

        A PR on any branch of the *also* basenames, in the same kind, counts too, so a
        board published under an earlier branch name stays published.

        *board* is a (basename, path) pair whose branch counts only when one of its
        PRs carries *path*, so a board PR holding just the index leaves the detail
        artifact unpublished.

        None (GitHub unreachable, unauthenticated, rate-limited) is deliberately
        distinct from False: unknown fails open, so the caller requeues the task
        rather than dropping it. A PR found on one branch outranks an unknown on
        another.
        """
        answers = [
            self._head_has_pr(self.branch_for(name, kind)) for name in (basename, *also)
        ]
        if board is not None:
            answers.append(self._head_has_pr(self.branch_for(board[0], kind), board[1]))
        if True in answers:
            return True
        return None if None in answers else False

    def _head_has_pr(self, branch: str, path: str | None = None) -> bool | None:
        try:
            result = self._gh(
                "pr",
                "list",
                "--head",
                branch,
                "--state",
                "all",
                "--json",
                "number" if path is None else "files",
                "--limit",
                "1" if path is None else "100",
            )
        except (subprocess.CalledProcessError, OSError) as exc:
            logger.error("Could not determine PR state for %s: %s", branch, exc)
            return None
        if path is None:
            return result.stdout.strip() not in ("", "[]")
        try:
            prs = json.loads(result.stdout or "[]")
            return any(
                file["path"] == path for pr in prs for file in pr.get("files", [])
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.error("Unreadable PR files for %s: %s", branch, exc)
            return None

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
                else "detail committed on top, left a draft because a gate is red"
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

    def can_publish(self) -> bool:
        """Whether gh is authenticated well enough to open a PR."""
        try:
            self._gh("auth", "status")
        except (subprocess.CalledProcessError, OSError):
            return False
        return True

    def log_base_state(self) -> None:
        """Log the current branch and how HEAD stands against the remote base."""
        try:
            current = self._git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        except (subprocess.CalledProcessError, OSError):
            current = "unknown"
        try:
            self._fetch_base()
            counts = self._git(
                "rev-list",
                "--left-right",
                "--count",
                f"{self.remote}/{self.base_branch}...HEAD",
            ).stdout.split()
            behind, ahead = (int(count) for count in counts)
            if not behind and not ahead:
                state = "in sync"
            elif not behind:
                state = f"ahead {ahead}"
            elif not ahead:
                state = f"behind {behind}"
            else:
                state = f"ahead {ahead}, behind {behind}"
        except (subprocess.CalledProcessError, OSError, ValueError):
            state = "unknown"
        logger.info(
            "Publishing against %s/%s from branch %s, HEAD vs %s/%s: %s",
            self.remote,
            self.base_branch,
            current,
            self.remote,
            self.base_branch,
            state,
        )

    def _fetch_base(self) -> None:
        """Bring the remote-tracking base up to date, whatever refspec the clone has."""
        self._git(
            "fetch",
            self.remote,
            f"+refs/heads/{self.base_branch}:refs/remotes/{self.remote}/{self.base_branch}",
        )

    def publish(
        self,
        *,
        basename: str,
        domain: str,
        adapter_type: str,
        passed: bool,
        test_output: str,
        model_name: str,
        paths: list[str],
        kind: str,
        notes: str = "",
        then: Sequence[FollowOn] = (),
        unchained: str = "",
    ) -> str | None:
        """Branch, commit the given paths, push, and open a PR, returning its URL.

        The branch carries the artifact whose files are exactly *paths*, because a
        pathspec that matches nothing makes `git add` fail rather than no-op, and
        each artifact of *then* as a further commit. The PR is a draft when any of
        their gates is red or *unchained* is set. Returns None if
        any git/gh step fails (logged, not raised to the caller). A red commit skips
        the clone's hooks because they reject exactly the unfinished artifact a draft
        PR exists to carry. It branches off the freshly fetched remote base, so local
        commits and edits never reach the PR, and returns to the local base branch
        with its paths unstaged.
        """
        branch = self.branch_for(basename, kind)
        all_paths = [*paths, *(path for step in then for path in step.paths)]
        try:
            self._fetch_base()
            # -B resets an existing local branch: a run that died between branching and
            # pushing leaves one behind that no remote PR check can see.
            self._git("checkout", "-B", branch, f"{self.remote}/{self.base_branch}")
            self._commit_artifact(domain, adapter_type, kind, passed, paths)
            for step in then:
                self._commit_artifact(
                    domain, step.adapter_type, step.kind, step.passed, step.paths
                )
            # A remote branch with no PR is an earlier attempt whose PR never opened.
            # This commit does not descend from it, so a plain push would be rejected.
            # The recheck matters because another learner may have opened a PR since.
            existing = self.has_existing_pr(basename, kind)
            if existing is not False:
                logger.warning(
                    "Not pushing %s: GitHub %s",
                    branch,
                    "already has a PR for it"
                    if existing
                    else "could not say whether a PR exists for it",
                )
                return None
            self._git("push", "--force", "-u", self.remote, branch)
            return self._open_pr(
                branch,
                domain,
                adapter_type,
                passed,
                test_output,
                model_name,
                kind,
                notes,
                then,
                unchained,
            )
        except subprocess.CalledProcessError as exc:
            logger.error(
                "Publish failed for %s: %s\nstdout:\n%s\nstderr:\n%s",
                basename,
                exc,
                exc.stdout or "",
                exc.stderr or "",
            )
            return None
        finally:
            self._restore_base_branch(all_paths)

    def _commit_artifact(
        self, domain: str, adapter_type: str, kind: str, passed: bool, paths: list[str]
    ) -> None:
        # Risk token mirrors the gate: validated (^) when green, broken (@) when red.
        risk = "^" if passed else "@"
        subject = f"{risk} F Add a generated {adapter_type} {kind} for {domain}"
        self._git("add", "--", *paths)
        # The pathspec commits only the artifact even when something else is staged.
        commit = ["commit"] if passed else ["commit", "--no-verify"]
        self._git(*commit, "-m", subject, "-m", self.trailer, "--", *paths)

    def _restore_base_branch(self, paths: list[str]) -> None:
        """Return to the local base branch with this publish's paths unstaged."""
        try:
            self._git("checkout", self.base_branch)
        except subprocess.CalledProcessError as exc:
            logger.error(
                "Could not return the clone to %s: %s\n%s",
                self.base_branch,
                exc,
                exc.stderr or "",
            )
        # A rejected commit leaves the files staged, and a checkout carries staged
        # files along, so the operator's checkout would otherwise keep them staged.
        if not paths:
            return
        try:
            self._git("reset", "-q", "--", *paths)
        except subprocess.CalledProcessError as exc:
            logger.error(
                "Could not unstage %s: %s\n%s", " ".join(paths), exc, exc.stderr or ""
            )

    @staticmethod
    def _section(
        a_type: str, a_kind: str, a_passed: bool, a_output: str, a_notes: str
    ) -> str:
        a_state = "passing" if a_passed else "FAILING - needs review"
        a_notes_block = f"{a_notes}\n\n" if a_notes else ""
        return (
            f"Test suite for the {a_type} {a_kind}: **{a_state}**\n\n"
            f"{a_notes_block}```\n{a_output[-3000:]}\n```\n\n"
        )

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

    def _open_pr(
        self,
        branch: str,
        domain: str,
        adapter_type: str,
        passed: bool,
        test_output: str,
        model_name: str,
        kind: str,
        notes: str,
        then: Sequence[FollowOn] = (),
        unchained: str = "",
    ) -> str:
        if then:
            names = [
                f"{adapter_type} {kind}",
                *(f"{s.adapter_type} {s.kind}" for s in then),
            ]
            title = f"Add {' and '.join(names)} for {domain}"
            body = f"Auto-generated {' and '.join(names)} for `{domain}`.\n\n"
            body += f"Generated by `{model_name}`.\n\n"
            sections = [(adapter_type, kind, passed, test_output, notes)] + [
                (s.adapter_type, s.kind, s.passed, s.test_output, s.notes) for s in then
            ]
            for section in sections:
                body += self._section(*section)
            passed = passed and all(s.passed for s in then)
        else:
            title = f"Add {adapter_type} {kind} for {domain}"
            state = "passing" if passed else "FAILING - needs review"
            notes_block = f"{notes}\n\n" if notes else ""
            body = (
                f"Auto-generated {adapter_type} {kind} for `{domain}`.\n\n"
                f"Test suite: **{state}**\n\n"
                f"Generated by `{model_name}`.\n\n"
                f"{notes_block}"
                f"```\n{test_output[-3000:]}\n```\n"
            )
            if unchained:
                body += f"\nNo detail artifact came with it: {unchained}.\n"
                passed = False
        args = [
            "pr",
            "create",
            "--base",
            self.base_branch,
            "--head",
            branch,
            "--title",
            title,
            "--body",
            body,
        ]
        if not passed:
            args.append("--draft")
        return self._gh(*args).stdout.strip()

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        return self._run("git", *args)

    def _gh(self, *args: str) -> subprocess.CompletedProcess:
        return self._run("gh", *args)

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        logger.info("publisher$ %s", " ".join(args))
        return subprocess.run(
            args, cwd=str(self.repo_root), capture_output=True, text=True, check=True
        )
