from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Tuple


@dataclass
class GitCommandResult:
    ok: bool
    returncode: int
    stdout: str = ""
    stderr: str = ""
    command: str = ""


@dataclass
class GitOperationResult:
    success: bool
    committed: bool = False
    pushed: bool = False
    commit_sha: Optional[str] = None
    summary: str = ""
    details: List[str] = None

    def __post_init__(self) -> None:
        if self.details is None:
            self.details = []


class GitService:
    """
    Git automation service:
    - stage files
    - create commit
    - optional push

    Safe defaults:
    - no commit if nothing changed
    - no push unless explicitly enabled
    """

    def __init__(
        self,
        repo_dir: str | Path = ".",
        branch: str = "main",
        default_commit_message: str = "chore: auto update content pipeline artifacts",
        enable_push: bool = False,
        remote: str = "origin",
    ) -> None:
        self.repo_dir = Path(repo_dir).resolve()
        self.branch = branch
        self.default_commit_message = default_commit_message
        self.enable_push = enable_push
        self.remote = remote

    # ---------------------------
    # Public API
    # ---------------------------

    def run_automation(
        self,
        files: Optional[Iterable[str | Path]] = None,
        commit_message: Optional[str] = None,
        push: Optional[bool] = None,
    ) -> GitOperationResult:
        """
        Execute end-to-end git automation:
        1) verify repo
        2) stage target files (or all changes if files is None)
        3) commit if staged changes exist
        4) optionally push

        Returns a structured GitOperationResult.
        """
        result = GitOperationResult(success=False)

        repo_ok, repo_reason = self.is_git_repo()
        if not repo_ok:
            result.summary = f"Not a git repository: {repo_reason}"
            result.details.append(repo_reason)
            return result

        # Stage
        stage_res = self.stage(files=files)
        result.details.append(self._format_cmd_result(stage_res))
        if not stage_res.ok:
            result.summary = "Failed to stage files"
            return result

        # Nothing to commit?
        if not self.has_staged_changes():
            result.success = True
            result.summary = "No staged changes, nothing to commit"
            return result

        # Commit
        msg = (commit_message or self.default_commit_message).strip()
        commit_res = self.commit(msg)
        result.details.append(self._format_cmd_result(commit_res))
        if not commit_res.ok:
            result.summary = "Commit failed"
            return result

        result.committed = True
        result.commit_sha = self.get_head_sha()

        # Push
        do_push = self.enable_push if push is None else bool(push)
        if do_push:
            push_res = self.push()
            result.details.append(self._format_cmd_result(push_res))
            if not push_res.ok:
                result.summary = "Committed, but push failed"
                result.success = False
                return result
            result.pushed = True

        result.success = True
        if result.pushed:
            result.summary = (
                f"Committed and pushed ({result.commit_sha or 'unknown sha'})"
            )
        else:
            result.summary = f"Committed locally ({result.commit_sha or 'unknown sha'})"
        return result

    def is_git_repo(self) -> Tuple[bool, str]:
        """
        Check whether repo_dir is inside a git work tree.
        """
        res = self._run_git(["rev-parse", "--is-inside-work-tree"])
        if not res.ok:
            return False, (
                res.stderr.strip() or res.stdout.strip() or "git check failed"
            )
        val = res.stdout.strip().lower()
        if val != "true":
            return False, f"unexpected rev-parse output: {val!r}"
        return True, "ok"

    def stage(self, files: Optional[Iterable[str | Path]] = None) -> GitCommandResult:
        """
        Stage files:
        - files=None -> `git add -A`
        - files provided -> stage each path
        """
        if files is None:
            return self._run_git(["add", "-A"])

        normalized: List[str] = []
        for f in files:
            p = Path(f)
            # Keep relative path behavior predictable.
            if p.is_absolute():
                try:
                    p = p.relative_to(self.repo_dir)
                except ValueError:
                    # Absolute path outside repo: fallback to as-is (git will reject if invalid)
                    p = Path(str(f))
            normalized.append(str(p))

        if not normalized:
            return self._run_git(["add", "-A"])

        return self._run_git(["add", *normalized])

    def has_staged_changes(self) -> bool:
        """
        Return True if index differs from HEAD.
        """
        res = self._run_git(["diff", "--cached", "--quiet"], check=False)
        # git diff --quiet:
        #   0 -> no diff
        #   1 -> has diff
        #  >1 -> error
        if res.returncode == 1:
            return True
        if res.returncode == 0:
            return False
        return False

    def commit(self, message: str) -> GitCommandResult:
        """
        Create commit with given message.
        """
        msg = message.strip() or self.default_commit_message
        return self._run_git(["commit", "-m", msg], check=False)

    def push(self) -> GitCommandResult:
        """
        Push current branch to configured remote.
        """
        return self._run_git(["push", self.remote, self.branch], check=False)

    def get_head_sha(self) -> Optional[str]:
        """
        Return HEAD short SHA, or None if unavailable.
        """
        res = self._run_git(["rev-parse", "--short", "HEAD"], check=False)
        if not res.ok:
            return None
        sha = res.stdout.strip()
        return sha or None

    def status_porcelain(self) -> str:
        """
        Return `git status --porcelain` output.
        """
        res = self._run_git(["status", "--porcelain"], check=False)
        return res.stdout if res.ok else ""

    # ---------------------------
    # Internal helpers
    # ---------------------------

    def _run_git(
        self,
        args: List[str],
        check: bool = True,
        timeout_sec: int = 30,
    ) -> GitCommandResult:
        cmd = ["git", *args]
        cmd_text = " ".join(cmd)

        try:
            proc = subprocess.run(
                cmd,
                cwd=str(self.repo_dir),
                text=True,
                capture_output=True,
                timeout=timeout_sec,
                check=False,
            )
            ok = proc.returncode == 0
            if check and not ok:
                return GitCommandResult(
                    ok=False,
                    returncode=proc.returncode,
                    stdout=proc.stdout or "",
                    stderr=proc.stderr or "",
                    command=cmd_text,
                )
            return GitCommandResult(
                ok=ok,
                returncode=proc.returncode,
                stdout=proc.stdout or "",
                stderr=proc.stderr or "",
                command=cmd_text,
            )
        except subprocess.TimeoutExpired as e:
            return GitCommandResult(
                ok=False,
                returncode=124,
                stdout=(e.stdout or "") if isinstance(e.stdout, str) else "",
                stderr=(e.stderr or "git command timed out")
                if isinstance(e.stderr, str)
                else "git command timed out",
                command=cmd_text,
            )
        except FileNotFoundError:
            return GitCommandResult(
                ok=False,
                returncode=127,
                stdout="",
                stderr="git executable not found",
                command=cmd_text,
            )
        except Exception as e:
            return GitCommandResult(
                ok=False,
                returncode=1,
                stdout="",
                stderr=str(e),
                command=cmd_text,
            )

    @staticmethod
    def _format_cmd_result(res: GitCommandResult) -> str:
        status = "OK" if res.ok else "FAIL"
        out = (res.stdout or "").strip()
        err = (res.stderr or "").strip()
        tail = ""
        if out:
            tail += f" | stdout: {out[:300]}"
        if err:
            tail += f" | stderr: {err[:300]}"
        return f"[{status}] {res.command}{tail}"
