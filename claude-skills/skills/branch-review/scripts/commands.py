"""Command runners shared by the branch-review scripts.

Every git and GitHub call in this skill goes through here, so that two rules are
applied uniformly:

  - Failures raise with the command's own stderr attached, rather than a bare
    exit status, so a bad revision or a missing pull request says why.
  - `gh` runs against the host the repository actually points at, derived from
    the origin remote. Without that, a GitHub Enterprise checkout silently talks
    to github.com and reports that the pull request does not exist.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import quote, urlsplit

GITHUB_HOST_VARIABLE = "GH_HOST"

# GitHub's own maximum page size, and a stop so that a server answering every
# page with a full one cannot spin this forever.
GITHUB_PAGE_SIZE = 100
MAX_PAGE_COUNT = 100

# The ref `gh pr checkout` tracks for a fork pull request it may not push to.
PULL_REQUEST_HEAD_REF = re.compile(r"refs/pull/(\d+)/head")
LOCAL_BRANCH_PREFIX = "refs/heads/"


@dataclass(frozen=True)
class HeadBranch:
    """A branch on GitHub that a pull request can name as its head."""

    owner: str
    branch: str


@dataclass(frozen=True)
class PullRequestHead:
    """A checkout of refs/pull/<number>/head, which names the pull request itself."""

    repository: str
    number: int


def select_text_options(input_text: str | None, preserve_newlines: bool) -> dict[str, Any]:
    """Return the subprocess.run arguments that decode the output as asked."""
    if not preserve_newlines:
        return {"text": True, "input": input_text}
    return {"input": None if input_text is None else input_text.encode("utf-8")}


def run_command(
    args: Sequence[str],
    check: bool = True,
    env: Mapping[str, str] | None = None,
    input_text: str | None = None,
    preserve_newlines: bool = False,
) -> str:
    """Run a command and return its stdout.

    Raises RuntimeError when check is true and the command fails; returns an
    empty string when check is false, so optional lookups can fall through.
    input_text, when given, is written to the command's stdin.

    Text mode turns "\r\n" and a lone "\r" into "\n". preserve_newlines
    returns the output as the command wrote it, decoded as UTF-8 with
    undecodable bytes replaced, for callers that count lines the way git does.

    An executable the operating system refuses to start counts as a failure
    rather than a crash: Claude Code on the web ships no `gh`, and an optional
    pull request lookup there must fall through instead of ending the review in
    an OSError traceback, which the callers do not catch.
    """
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            env=env,
            **select_text_options(input_text, preserve_newlines),
        )
    except OSError as error:
        if not check:
            return ""
        if isinstance(error, FileNotFoundError):
            raise RuntimeError(f"{args[0]} is not installed") from None
        raise RuntimeError(f"{args[0]} cannot be run: {error}") from None
    if completed.returncode != 0:
        if not check:
            return ""
        message = decode_output(completed.stderr).strip() or decode_output(completed.stdout).strip()
        raise RuntimeError(f"{' '.join(args)}: {message}")
    return decode_output(completed.stdout)


def decode_output(output: str | bytes) -> str:
    """Return command output as text; bytes are decoded as UTF-8, bad bytes replaced."""
    return output.decode("utf-8", errors="replace") if isinstance(output, bytes) else output


def parse_host_from_remote_url(url: str | None) -> str | None:
    """Return the hostname in a git remote URL, or None when it carries no host.

    Handles both URL forms git accepts: a real URL (`https://host/owner/repo`,
    `ssh://git@host:2222/owner/repo`) and the scp-like shorthand
    (`git@host:owner/repo`), which urlsplit cannot parse on its own. Local paths
    return None.
    """
    url = (url or "").strip()
    if not url:
        return None
    if "://" in url:
        hostname = urlsplit(url).hostname
        return hostname.lower() if hostname else None
    # scp-like shorthand: [user@]host:path. git applies this form only when the
    # first colon precedes the first slash, which keeps a local path such as
    # /srv/git:mirror/repo.git from parsing as the host "/srv/git".
    user_and_host = url.split(":", 1)[0]
    if ":" not in url or "/" in user_and_host:
        return None
    # A Windows drive letter, as git reads "C:/src/repo": a path, not a host.
    if len(user_and_host) == 1 and url[2:3] in ("/", "\\"):
        return None
    host = user_and_host.rsplit("@", 1)[-1]
    return host.lower() if host else None


@lru_cache(maxsize=None)
def detect_github_host() -> str | None:
    """Return the GitHub host the origin remote points at, or None.

    Cached for the life of the process: the remote cannot change mid-review, and
    a single post_review.py run makes several `gh` calls that would otherwise each
    spawn a git subprocess to re-read the same value.
    """
    url = run_command(["git", "remote", "get-url", "origin"], check=False).strip()
    return parse_host_from_remote_url(url)


def build_gh_environment(
    host: str | None, base_environment: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Return an environment for `gh` with GH_HOST set to host.

    An inherited GH_HOST is overridden rather than preserved: the repository
    under review is what decides which server to talk to. When no host could be
    detected the environment is left as it is, so an explicitly exported
    GH_HOST still wins over nothing at all.
    """
    environment = dict(os.environ if base_environment is None else base_environment)
    if host:
        environment[GITHUB_HOST_VARIABLE] = host
    return environment


def run_gh_command(
    args: Sequence[str],
    check: bool = True,
    input_text: str | None = None,
) -> str:
    """Run a `gh` command against the repository's own GitHub host."""
    return run_command(
        args,
        check=check,
        env=build_gh_environment(detect_github_host()),
        input_text=input_text,
    )


def parse_repository_from_remote_url(url: str | None) -> str | None:
    """Return "owner/name" for a GitHub remote URL, or None when it names none.

    Accepts the same URL forms as parse_host_from_remote_url. A URL without a
    host is a local path, whose last two segments would otherwise parse as a
    repository.
    """
    if parse_host_from_remote_url(url) is None:
        return None
    url = (url or "").strip()
    path = urlsplit(url).path if "://" in url else url.split(":", 1)[1]
    segments = [segment for segment in path.split("/") if segment]
    if len(segments) < 2:
        return None
    owner, name = segments[-2], segments[-1]
    return f"{owner}/{name[: -len('.git')] if name.endswith('.git') else name}"


@lru_cache(maxsize=None)
def detect_repository() -> str | None:
    """Return the "owner/name" the origin remote points at, or None."""
    url = run_command(["git", "remote", "get-url", "origin"], check=False).strip()
    return parse_repository_from_remote_url(url)


def parse_head_reference(
    local_branch: str,
    tracked_remote: str,
    merge_ref: str,
    remote_urls: Mapping[str, str],
) -> HeadBranch | PullRequestHead | None:
    """Return where a branch lives on GitHub, read from its branch config.

    tracked_remote and merge_ref are `branch.<name>.remote` and
    `branch.<name>.merge`, empty when unset. tracked_remote is a remote name or,
    as `gh pr checkout` writes for a fork, a URL. An unset remote and `.` (a
    branch tracking another local branch) fall back to origin and local_branch.
    Returns None when the remote names no GitHub repository.
    """
    tracks_remote = tracked_remote not in ("", ".")
    if tracks_remote:
        url = remote_urls.get(tracked_remote, tracked_remote)
        branch = merge_ref.removeprefix(LOCAL_BRANCH_PREFIX) or local_branch
    else:
        url = remote_urls.get("origin", "")
        branch = local_branch
    repository = parse_repository_from_remote_url(url)
    if repository is None:
        return None
    pull_request_match = PULL_REQUEST_HEAD_REF.fullmatch(merge_ref)
    if tracks_remote and pull_request_match:
        return PullRequestHead(repository, int(pull_request_match.group(1)))
    return HeadBranch(repository.split("/", 1)[0], branch)


def read_git_config(key: str) -> str:
    """Return a git config value, or an empty string when it is unset."""
    return run_command(["git", "config", "--get", key], check=False).strip()


@lru_cache(maxsize=None)
def detect_head_reference() -> HeadBranch | PullRequestHead | None:
    """Return where the current branch lives on GitHub.

    Reads the branch config rather than `@{upstream}`: `gh pr checkout` tracks a
    fork pull request through a ref no remote-tracking branch stores, and git
    refuses to resolve `@{upstream}` for it. Returns None on a detached HEAD or a
    remote-less checkout.
    """
    local_branch = run_command(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], check=False
    ).strip()
    if not local_branch or local_branch == "HEAD":
        return None
    return parse_head_reference(
        local_branch,
        read_git_config(f"branch.{local_branch}.remote"),
        read_git_config(f"branch.{local_branch}.merge"),
        read_remote_urls(),
    )


def select_remote_for_repository(
    remote_urls: Mapping[str, str], repository: str | None
) -> str:
    """Return the name of the remote that hosts repository.

    Falls back to origin, which is also what an unknown repository gets: every
    other caller here already treats origin as the repository under review.
    """
    if repository is None:
        return "origin"
    if parse_repository_from_remote_url(remote_urls.get("origin")) == repository:
        return "origin"
    for name, url in remote_urls.items():
        if parse_repository_from_remote_url(url) == repository:
            return name
    return "origin"


def read_remote_urls() -> dict[str, str]:
    """Return the URL of every git remote, keyed by remote name."""
    names = run_command(["git", "remote"], check=False).split()
    urls = {}
    for name in names:
        url = run_command(["git", "remote", "get-url", name], check=False).strip()
        if url:
            urls[name] = url
    return urls


def build_open_pull_request_path(repository: str, owner: str, branch: str) -> str:
    """Return the REST path listing the open pull requests for a head branch."""
    return f"repos/{repository}/pulls?state=open&head={quote(f'{owner}:{branch}')}"


def carries_review_fields(candidate: Any) -> bool:
    """Return whether a REST list entry holds every field the review reads."""
    if not isinstance(candidate, dict):
        return False
    if not isinstance(candidate.get("number"), int):
        return False
    if not isinstance(candidate.get("html_url"), str):
        return False
    base = candidate.get("base")
    if not isinstance(base, dict) or not isinstance(base.get("ref"), str):
        return False
    repository = base.get("repo")
    return isinstance(repository, dict) and isinstance(repository.get("full_name"), str)


def select_open_pull_request(output: str) -> dict[str, Any] | None:
    """Return one pull request from a REST list response, or None.

    Entries missing a field the review reads are dropped here, so a caller can
    index the result rather than repeat the same guards. GitHub can list several
    open pull requests for one head branch; the highest number is the most
    recently opened, which is the branch's current review.
    """
    if not output.strip():
        return None
    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, list):
        return None
    pull_requests = [entry for entry in payload if carries_review_fields(entry)]
    if not pull_requests:
        return None
    return max(pull_requests, key=lambda pull_request: pull_request["number"])


def query_open_pull_request(
    repository: str, owner: str, branch: str
) -> dict[str, Any] | None:
    """Return the open pull request one repository lists for a head branch."""
    output = run_gh_command(
        ["gh", "api", build_open_pull_request_path(repository, owner, branch)],
        check=False,
    )
    return select_open_pull_request(output)


def select_pull_request(output: str) -> dict[str, Any] | None:
    """Return the open pull request in a REST object response, or None.

    A closed one counts as none: refs/pull/<number>/head outlives the pull
    request, so a checkout can still name one merged since.
    """
    try:
        payload = json.loads(output) if output.strip() else None
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or not carries_review_fields(payload):
        return None
    return payload if payload.get("state") == "open" else None


def query_pull_request(repository: str, number: int) -> dict[str, Any] | None:
    """Return the pull request a repository holds under number, if it is open."""
    output = run_gh_command(
        ["gh", "api", f"repos/{repository}/pulls/{number}"], check=False
    )
    return select_pull_request(output)


def find_open_pull_request_on(repository: str) -> dict[str, Any] | None:
    """Return the open pull request repository holds for the current branch."""
    head = detect_head_reference()
    if isinstance(head, PullRequestHead):
        # The number belongs to head.repository; on another one it names an
        # unrelated pull request.
        if head.repository != repository:
            return None
        return query_pull_request(repository, head.number)
    if head is None:
        return None
    return query_open_pull_request(repository, head.owner, head.branch)


def read_parent_repository(repository: str) -> str | None:
    """Return the repository a fork was made from, or None when it is no fork."""
    parent = run_gh_command(
        ["gh", "api", f"repos/{repository}", "--jq", ".parent.full_name // empty"],
        check=False,
    ).strip()
    return parent or None


def read_open_pull_request() -> dict[str, Any] | None:
    """Return the open pull request for the current branch, or None.

    Reads the REST API rather than `gh pr view`, whose --json flag goes through
    GraphQL. Some hosted environments, Claude Code on the web among them, allow
    the REST API and refuse GraphQL.
    """
    repository = detect_repository()
    head = detect_head_reference()
    if repository is None or head is None:
        return None
    if isinstance(head, PullRequestHead):
        return query_pull_request(head.repository, head.number)
    pull_request = query_open_pull_request(repository, head.owner, head.branch)
    if pull_request is not None:
        return pull_request
    # A checkout whose origin is the fork lists no pull request of its own: the
    # pull request sits on the repository the fork was made from.
    parent = read_parent_repository(repository)
    if parent is None or parent == repository:
        return None
    return query_open_pull_request(parent, head.owner, head.branch)


def build_page_path(path: str, page: int) -> str:
    """Return a REST collection path asking for one page of GITHUB_PAGE_SIZE."""
    separator = "&" if "?" in path else "?"
    return f"{path}{separator}per_page={GITHUB_PAGE_SIZE}&page={page}"


def read_paginated_api(path: str) -> list[Any]:
    """Return every item of a REST collection, walking the pages by number.

    `gh api --paginate` follows the Link header, whose URLs name the repository
    by numeric id (repositories/{id}/...). The proxy in front of Claude Code on
    the web refuses that form, so the first page beyond the cut-off fails there.
    Asking for page N by number keeps every request on the repos/{owner}/{repo}
    path that both accept.
    """
    items: list[Any] = []
    for page in range(1, MAX_PAGE_COUNT + 1):
        output = run_gh_command(["gh", "api", build_page_path(path, page), "--jq", ".[]"])
        page_items = [json.loads(line) for line in output.splitlines() if line.strip()]
        items.extend(page_items)
        if len(page_items) < GITHUB_PAGE_SIZE:
            return items
    raise RuntimeError(f"{path}: more than {MAX_PAGE_COUNT} pages; refusing to keep asking")
