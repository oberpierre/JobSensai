import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from publisher.publisher import AGENT_TRAILER, FollowOn, Publisher

_BASENAME = "x_v1"
_BRANCH = f"feature/mapping-{_BASENAME}"
_DETAIL = "adapters/adapters/mappings/x_detail_v1.json"
_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Tester",
    "GIT_AUTHOR_EMAIL": "tester@example.test",
    "GIT_COMMITTER_NAME": "Tester",
    "GIT_COMMITTER_EMAIL": "tester@example.test",
}


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _commit(cwd: Path, name: str, message: str) -> str:
    (cwd / name).parent.mkdir(parents=True, exist_ok=True)
    (cwd / name).write_text(f"{message}\n")
    _git(cwd, "add", name)
    _git(cwd, "commit", "-q", "-m", message)
    return _git(cwd, "rev-parse", "HEAD")


_OLD_BODY = (
    "Auto-generated index mapping.\n\n"
    "Test suite: **FAILING - needs review**\n\n```\nOLD-IDX\n```\n"
    "\nNo detail artifact came with it: the one-shot run failed: boom.\n"
)


class _FakeGh:
    def __init__(
        self,
        files: list[str],
        comments: list[str] | None = None,
        is_draft: bool = False,
    ) -> None:
        self.files = files
        self.is_draft = is_draft
        self.attempts = comments or []
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str) -> subprocess.CompletedProcess:
        self.calls.append(args)
        out = ""
        if args[:2] == ("pr", "list"):
            out = json.dumps(
                [
                    {
                        "files": [{"path": p} for p in self.files],
                        "comments": [{"body": c} for c in self.attempts],
                    }
                ]
            )
        elif args[:2] == ("pr", "view"):
            out = json.dumps({"body": _OLD_BODY, "isDraft": self.is_draft})
        return subprocess.CompletedProcess([], 0, stdout=out, stderr="")

    def comments(self) -> list[str]:
        return [
            c[c.index("--body") + 1] for c in self.calls if c[:2] == ("pr", "comment")
        ]

    def edited_body(self) -> str:
        (call,) = [c for c in self.calls if c[:2] == ("pr", "edit")]
        return call[call.index("--body") + 1]

    def readied(self) -> bool:
        return any(
            call[:2] == ("pr", "ready") and "--undo" not in call for call in self.calls
        )

    def undone(self) -> bool:
        return any(c[:2] == ("pr", "ready") and "--undo" in c for c in self.calls)


class TestRechainWithRealGit(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, _GIT_ENV)
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.origin = root / "origin.git"
        self.seed = root / "seed"
        self.clone = root / "clone"
        _git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        _git(root, "clone", "-q", str(self.origin), str(self.seed))
        _git(self.seed, "checkout", "-q", "-b", "main")
        _commit(self.seed, "notes.txt", "base")
        _git(self.seed, "push", "-q", "origin", "main")
        _git(self.seed, "checkout", "-q", "-b", _BRANCH)
        _commit(self.seed, "index.json", f"loop index\n\n{AGENT_TRAILER}")
        self.reviewer = _commit(self.seed, "fix.txt", "reviewer fixes the index")
        _git(self.seed, "push", "-q", "origin", _BRANCH)
        _git(root, "clone", "-q", "-b", "main", str(self.origin), str(self.clone))
        self.publisher = Publisher(repo_root=self.clone, base_branch="main")

    def _work(self, passed: bool = True, step_passed: bool = True):
        def work():
            self.assertEqual(
                _git(self.clone, "rev-parse", "HEAD"), self.reviewer, "not on the tip"
            )
            self.assertTrue((self.clone / "fix.txt").exists())
            (self.clone / _DETAIL).parent.mkdir(parents=True, exist_ok=True)
            (self.clone / _DETAIL).write_text("{}\n")
            step = FollowOn(
                adapter_type="detail",
                kind="mapping",
                paths=[_DETAIL],
                passed=step_passed,
                test_output="DETAIL-OUT",
                notes="COMPANY-NOTE",
            )
            return passed, "NEW-IDX", step, ""

        return work

    def test_rechain_pushes_on_top_without_force(self):
        gh = _FakeGh(files=["index.json"])
        with patch.object(Publisher, "_gh", gh):
            pushed = self.publisher.rechain(
                _BASENAME, "mapping", "x.test", self._work()
            )

        self.assertTrue(pushed)
        self.assertEqual(_git(self.origin, "rev-parse", f"{_BRANCH}^"), self.reviewer)
        self.assertIn(
            _DETAIL, _git(self.origin, "show", "--name-only", _BRANCH).splitlines()
        )
        self.assertTrue(gh.readied())
        self.assertFalse(gh.undone())
        body = gh.edited_body()
        self.assertNotIn("No detail artifact", body)
        self.assertIn("Test suite: **passing**", body)
        self.assertIn("NEW-IDX", body)
        self.assertNotIn("OLD-IDX", body)
        self.assertNotIn("FAILING", body)
        self.assertIn("Test suite for the detail mapping: **passing**", body)
        self.assertIn("COMPANY-NOTE", body)
        self.assertIn("DETAIL-OUT", body)
        self.assertEqual(_git(self.clone, "rev-parse", "--abbrev-ref", "HEAD"), "main")

    def test_rechain_comments_the_head_it_tried_and_the_outcome(self):
        cases = {
            "committed": (self._work(), "ready"),
            "red": (self._work(step_passed=False), "draft"),
            "nothing": (
                lambda: (True, "", None, "one-shot run timed out"),
                "nothing learned: one-shot run timed out",
            ),
        }
        for name, (work, outcome) in cases.items():
            with self.subTest(name):
                gh = _FakeGh(files=["index.json"])
                with patch.object(Publisher, "_gh", gh):
                    self.publisher.rechain(_BASENAME, "mapping", "x.test", work)
                (comment,) = gh.comments()
                self.assertIn(self.reviewer, comment)
                self.assertIn(outcome, comment)
                if name != "red":
                    self.assertFalse(gh.undone())
                    self.assertNotIn("converted", comment)
                _git(
                    self.seed,
                    "push",
                    "-q",
                    "-f",
                    "origin",
                    f"{self.reviewer}:{_BRANCH}",
                )

    def test_a_pr_update_failing_after_the_push_still_reports_the_push(self):
        class Failing(_FakeGh):
            def __init__(self, fail: str, *a, **k):
                super().__init__(*a, **k)
                self.fail = fail

            def __call__(self, *args: str):
                if args[:2] == ("pr", "view") and self.fail == "json":
                    self.calls.append(args)
                    return subprocess.CompletedProcess([], 0, stdout="not json")
                if args[:2] == ("pr", self.fail):
                    raise subprocess.CalledProcessError(1, "gh", "", "denied")
                return super().__call__(*args)

        for fail in ("view", "json", "ready"):
            with self.subTest(fail):
                gh = Failing(fail, files=["index.json"])
                with patch.object(Publisher, "_gh", gh):
                    pushed = self.publisher.rechain(
                        _BASENAME, "mapping", "x.test", self._work()
                    )
                self.assertTrue(pushed)
                (comment,) = gh.comments()
                self.assertIn("PR update failed", comment)
                self.assertNotIn("before a commit was pushed", comment)
                _git(
                    self.seed,
                    "push",
                    "-q",
                    "-f",
                    "origin",
                    f"{self.reviewer}:{_BRANCH}",
                )

    def test_a_failing_comment_does_not_fail_the_rechain(self):
        class Failing(_FakeGh):
            def __call__(self, *args: str):
                if args[:2] == ("pr", "comment"):
                    raise subprocess.CalledProcessError(1, "gh", "", "denied")
                return super().__call__(*args)

        with patch.object(Publisher, "_gh", Failing(files=["index.json"])):
            pushed = self.publisher.rechain(
                _BASENAME, "mapping", "x.test", self._work()
            )

        self.assertTrue(pushed)

    def test_a_red_gate_commits_on_top_but_leaves_the_pr_a_draft(self):
        for passed, step_passed in ((False, True), (True, False)):
            with self.subTest(index_passed=passed, detail_passed=step_passed):
                gh = _FakeGh(files=["index.json"])
                with patch.object(Publisher, "_gh", gh):
                    pushed = self.publisher.rechain(
                        _BASENAME, "mapping", "x.test", self._work(passed, step_passed)
                    )
                self.assertTrue(pushed)
                self.assertEqual(
                    _git(self.origin, "rev-parse", f"{_BRANCH}^"), self.reviewer
                )
                self.assertFalse(gh.readied())
                _git(
                    self.seed,
                    "push",
                    "-q",
                    "-f",
                    "origin",
                    f"{self.reviewer}:{_BRANCH}",
                )

    def test_a_red_rechain_puts_a_ready_pr_back_to_draft(self):
        class Failing(_FakeGh):
            def __init__(self, fail: str, *a, **k):
                super().__init__(*a, **k)
                self.fail = fail

            def __call__(self, *args: str):
                if args[:2] == ("pr", "view") and self.fail == "json":
                    self.calls.append(args)
                    return subprocess.CompletedProcess([], 0, stdout="not json")
                if args[:2] == ("pr", "view") and self.fail == "view":
                    self.calls.append(args)
                    raise subprocess.CalledProcessError(1, "gh", "", "denied")
                if args[:2] == ("pr", "ready") and self.fail == "undo":
                    self.calls.append(args)
                    raise subprocess.CalledProcessError(1, "gh", "", "denied")
                return super().__call__(*args)

        nothing = lambda: (False, "", None, "one-shot run timed out")  # noqa: E731
        cases = {
            "red index, nothing learned": ("", nothing, False, "converted to draft"),
            "red index, detail committed": ("", self._work(False), False, "converted"),
            "red detail": (
                "",
                self._work(True, False),
                False,
                "a gate is red; converted to draft",
            ),
            "failing pr view": ("view", self._work(False), False, "converted to draft"),
            "unparseable view": (
                "json",
                self._work(False),
                False,
                "converted to draft",
            ),
            "failing undo": (
                "undo",
                self._work(False),
                False,
                "conversion to draft failed",
            ),
            "already a draft": ("", self._work(False), True, ""),
        }
        for name, (fail, work, draft, said) in cases.items():
            with self.subTest(name):
                gh = Failing(fail, files=["index.json"], is_draft=draft)
                with patch.object(Publisher, "_gh", gh):
                    self.publisher.rechain(_BASENAME, "mapping", "x.test", work)
                self.assertEqual(gh.undone(), not draft)
                (comment,) = gh.comments()
                self.assertNotIn("left a draft", comment)
                if draft:
                    self.assertNotIn("converted", comment)
                    self.assertNotIn("conversion", comment)
                else:
                    self.assertIn(said, comment)
                _git(
                    self.seed,
                    "push",
                    "-q",
                    "-f",
                    "origin",
                    f"{self.reviewer}:{_BRANCH}",
                )

    def test_a_head_that_moved_is_not_overwritten(self):
        moved = _commit(self.seed, "later.txt", "a person pushed meanwhile")
        work = self._work()

        def work_after_move():
            _git(self.seed, "push", "-q", "origin", _BRANCH)
            return work()

        with patch.object(Publisher, "_gh", _FakeGh(files=["index.json"])):
            pushed = self.publisher.rechain(
                _BASENAME, "mapping", "x.test", work_after_move
            )

        self.assertFalse(pushed)
        self.assertEqual(_git(self.origin, "rev-parse", _BRANCH), moved)

    def test_rechainable_only_for_a_head_the_loop_did_not_make(self):
        with patch.object(Publisher, "_gh", _FakeGh(files=["index.json"])):
            self.assertTrue(
                self.publisher.is_rechainable(_BASENAME, "mapping", _DETAIL)
            )
            self.assertFalse(
                self.publisher.is_rechainable(_BASENAME, "mapping", "index.json")
            )
            tried = _FakeGh(
                files=["index.json"], comments=[f"Rechain tried {self.reviewer}"]
            )
            with patch.object(Publisher, "_gh", tried):
                self.assertFalse(
                    self.publisher.is_rechainable(_BASENAME, "mapping", _DETAIL)
                )
            _commit(self.seed, "loop.txt", f"loop commit\n\n{AGENT_TRAILER}")
            _git(self.seed, "push", "-q", "origin", _BRANCH)
            self.assertFalse(
                self.publisher.is_rechainable(_BASENAME, "mapping", _DETAIL)
            )


if __name__ == "__main__":
    unittest.main()
