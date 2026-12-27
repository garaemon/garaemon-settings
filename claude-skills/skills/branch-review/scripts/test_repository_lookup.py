"""Tests for locating the repository and its open pull request over REST.

Run with: python3 -m unittest discover -s scripts
"""

from __future__ import annotations

import unittest

from unittest import mock

import commands
from commands import (
    HeadBranch,
    PullRequestHead,
    build_open_pull_request_path,
    parse_head_reference,
    parse_repository_from_remote_url,
    read_open_pull_request,
    select_open_pull_request,
    select_pull_request,
    select_remote_for_repository,
)


def build_payload(*pull_requests: str) -> str:
    """Return a REST list response carrying the given JSON objects."""
    return f"[{', '.join(pull_requests)}]"


def build_pull_request(
    number: int, repository: str = "owner/repo", state: str = "open"
) -> str:
    """Return one complete pull request object as JSON."""
    return (
        f'{{"number": {number}, "state": "{state}", "html_url": "https://example/{number}", '
        f'"base": {{"ref": "main", "repo": {{"full_name": "{repository}"}}}}}}'
    )


class ParseRepositoryFromRemoteUrlTest(unittest.TestCase):
    """parse_repository_from_remote_url reads "owner/name" from a remote URL."""

    def test_reads_an_https_url(self) -> None:
        self.assertEqual(
            parse_repository_from_remote_url("https://github.com/owner/repo"),
            "owner/repo",
        )

    def test_strips_the_git_suffix(self) -> None:
        self.assertEqual(
            parse_repository_from_remote_url("https://github.com/owner/repo.git"),
            "owner/repo",
        )

    def test_reads_an_scp_style_ssh_url(self) -> None:
        self.assertEqual(
            parse_repository_from_remote_url("git@github.com:owner/repo.git"),
            "owner/repo",
        )

    def test_reads_an_ssh_url_with_a_port(self) -> None:
        self.assertEqual(
            parse_repository_from_remote_url(
                "ssh://git@github.example.com:2222/owner/repo.git"
            ),
            "owner/repo",
        )

    def test_ignores_a_trailing_slash(self) -> None:
        self.assertEqual(
            parse_repository_from_remote_url("https://github.com/owner/repo/"),
            "owner/repo",
        )

    def test_keeps_the_case_of_the_repository(self) -> None:
        # GitHub resolves either case, but the name is echoed into REVIEW.md,
        # so it should read the way the remote spells it.
        self.assertEqual(
            parse_repository_from_remote_url("https://github.com/Owner/RepoName"),
            "Owner/RepoName",
        )

    def test_returns_none_for_a_local_path(self) -> None:
        # Without this guard the last two path segments of /srv/git/repo.git
        # would parse as the repository "git/repo".
        self.assertIsNone(parse_repository_from_remote_url("/srv/git/repo.git"))

    def test_returns_none_when_the_path_names_no_owner(self) -> None:
        self.assertIsNone(parse_repository_from_remote_url("https://github.com/repo"))

    def test_returns_none_for_an_empty_url(self) -> None:
        self.assertIsNone(parse_repository_from_remote_url(""))


class BuildOpenPullRequestPathTest(unittest.TestCase):
    """build_open_pull_request_path builds the REST query for a head branch."""

    def test_filters_by_state_and_head(self) -> None:
        self.assertEqual(
            build_open_pull_request_path("owner/repo", "owner", "feature"),
            "repos/owner/repo/pulls?state=open&head=owner%3Afeature",
        )

    def test_keeps_slashes_in_a_branch_name(self) -> None:
        # Slashes separate nothing inside a query value, and leaving them
        # readable keeps a failing call easy to replay by hand.
        self.assertEqual(
            build_open_pull_request_path("owner/repo", "owner", "claude/fix-1"),
            "repos/owner/repo/pulls?state=open&head=owner%3Aclaude/fix-1",
        )

    def test_escapes_a_branch_name_that_would_break_the_query(self) -> None:
        self.assertEqual(
            build_open_pull_request_path("owner/repo", "owner", "fix&state=closed"),
            "repos/owner/repo/pulls?state=open&head=owner%3Afix%26state%3Dclosed",
        )

    def test_names_the_head_owner_of_a_fork(self) -> None:
        # create-pr pushes to a fork while origin stays the upstream repository,
        # so the head owner and the queried repository differ.
        self.assertEqual(
            build_open_pull_request_path("upstream/repo", "contributor", "feature"),
            "repos/upstream/repo/pulls?state=open&head=contributor%3Afeature",
        )


class ParseHeadReferenceTest(unittest.TestCase):
    """parse_head_reference reads where the branch lives from its git config."""

    REMOTES = {
        "origin": "https://github.com/owner/repo.git",
        "fork": "git@github.com:contributor/repo.git",
    }

    def parse(self, remote: str, merge: str, local_branch: str = "feature") -> object:
        """Parse the branch config of local_branch against REMOTES."""
        return parse_head_reference(local_branch, remote, merge, self.REMOTES)

    def test_reads_a_branch_tracking_origin(self) -> None:
        self.assertEqual(
            self.parse("origin", "refs/heads/feature"), HeadBranch("owner", "feature")
        )

    def test_reads_the_owner_of_the_tracked_remote(self) -> None:
        # create-pr pushes a fork branch while origin stays the upstream repository.
        self.assertEqual(
            self.parse("fork", "refs/heads/claude/fix-1"),
            HeadBranch("contributor", "claude/fix-1"),
        )

    def test_reads_the_remote_branch_rather_than_the_local_name(self) -> None:
        # `gh pr checkout` names the local branch "<owner>-<head>" when the head
        # branch is called like the default branch.
        self.assertEqual(
            self.parse("origin", "refs/heads/main", "contributor-main"),
            HeadBranch("owner", "main"),
        )

    def test_reads_a_remote_given_as_a_url(self) -> None:
        # `gh pr checkout` stores the fork's URL as branch.<name>.remote when the
        # maintainer may push to the pull request.
        self.assertEqual(
            self.parse("https://github.com/contributor/repo.git", "refs/heads/main"),
            HeadBranch("contributor", "main"),
        )

    def test_reads_a_pull_request_head_ref(self) -> None:
        # `gh pr checkout` tracks refs/pull/<number>/head on the base repository
        # when the maintainer may not push to the fork.
        self.assertEqual(
            self.parse("origin", "refs/pull/12/head"), PullRequestHead("owner/repo", 12)
        )

    def test_falls_back_to_origin_when_no_upstream_is_set(self) -> None:
        self.assertEqual(self.parse("", ""), HeadBranch("owner", "feature"))

    def test_falls_back_to_origin_for_a_local_tracking_branch(self) -> None:
        # `branch.<name>.remote = .` tracks another local branch, whose name says
        # nothing about the branch on GitHub.
        self.assertEqual(
            self.parse(".", "refs/heads/main"), HeadBranch("owner", "feature")
        )

    def test_returns_none_for_a_remote_that_names_no_repository(self) -> None:
        self.assertIsNone(self.parse("/srv/git/repo.git", "refs/heads/feature"))


def read_field(value: object, *keys: str) -> object:
    """Return the value under keys in nested JSON objects; fail when one is missing."""
    for key in keys:
        if not isinstance(value, dict):
            raise AssertionError(f"no object holds {key!r}: {value!r}")
        value = value[key]
    return value


class SelectOpenPullRequestTest(unittest.TestCase):
    """select_open_pull_request reads one pull request out of a REST response."""

    def test_returns_the_only_pull_request(self) -> None:
        payload = build_payload(build_pull_request(7))
        self.assertEqual(read_field(select_open_pull_request(payload), "number"), 7)

    def test_returns_none_for_an_empty_list(self) -> None:
        self.assertIsNone(select_open_pull_request("[]"))

    def test_returns_none_for_empty_output(self) -> None:
        # run_gh_command returns "" when the call fails and check is false.
        self.assertIsNone(select_open_pull_request(""))

    def test_returns_none_for_malformed_json(self) -> None:
        self.assertIsNone(select_open_pull_request("not json"))

    def test_returns_none_when_the_response_is_not_a_list(self) -> None:
        self.assertIsNone(select_open_pull_request('{"message": "Not Found"}'))

    def test_prefers_the_newest_pull_request(self) -> None:
        # GitHub can list more than one open pull request for a head branch;
        # the most recently opened one is the branch's current review.
        payload = build_payload(build_pull_request(3), build_pull_request(9))
        self.assertEqual(read_field(select_open_pull_request(payload), "number"), 9)

    def test_drops_a_pull_request_missing_a_field_the_review_reads(self) -> None:
        # The caller indexes html_url and base.ref, so an entry without them
        # must not be selected.
        payload = build_payload('{"number": 9}', build_pull_request(3))
        self.assertEqual(read_field(select_open_pull_request(payload), "number"), 3)

    def test_returns_none_when_every_entry_is_incomplete(self) -> None:
        self.assertIsNone(select_open_pull_request('[{"number": 9}]'))

    def test_drops_a_pull_request_that_does_not_name_its_base_repository(self) -> None:
        # list_commentable_lines reads base.repo.full_name to stay on the
        # repository that actually holds the pull request.
        payload = (
            '[{"number": 9, "html_url": "https://example/9", '
            '"base": {"ref": "main"}}]'
        )
        self.assertIsNone(select_open_pull_request(payload))

    def test_returns_none_for_a_list_of_non_objects(self) -> None:
        self.assertIsNone(select_open_pull_request("[1, 2]"))


class ReadOpenPullRequestTest(unittest.TestCase):
    """read_open_pull_request asks origin first, then the fork's parent."""

    def run_lookup(
        self,
        responses: dict[str, str],
        head: object = HeadBranch("fork", "feature"),
    ) -> tuple[object, list[str]]:
        """Run the lookup against canned `gh api` output, returning the calls."""
        calls: list[str] = []

        def fake_run_gh_command(args, check=True, input_text=None):
            # args is ["gh", "api", <path>, ...], so the path is the third item
            # whether or not the call adds a --jq filter after it.
            calls.append(args[2])
            return responses.get(args[2], "")

        with mock.patch.object(commands, "run_gh_command", fake_run_gh_command), \
                mock.patch.object(commands, "detect_repository", lambda: "fork/repo"), \
                mock.patch.object(commands, "detect_head_reference", lambda: head):
            return read_open_pull_request(), calls

    def test_returns_the_pull_request_the_origin_repository_lists(self) -> None:
        origin_path = build_open_pull_request_path("fork/repo", "fork", "feature")
        pull_request, calls = self.run_lookup(
            {origin_path: build_payload(build_pull_request(7, "fork/repo"))}
        )
        self.assertEqual(read_field(pull_request, "number"), 7)

    def test_does_not_ask_for_a_parent_when_origin_answers(self) -> None:
        # The parent lookup costs another API round trip, so it only runs when
        # the first query comes back empty.
        origin_path = build_open_pull_request_path("fork/repo", "fork", "feature")
        _, calls = self.run_lookup(
            {origin_path: build_payload(build_pull_request(7, "fork/repo"))}
        )
        self.assertEqual(calls, [origin_path])

    def test_falls_back_to_the_repository_the_fork_was_made_from(self) -> None:
        parent_path = build_open_pull_request_path("upstream/repo", "fork", "feature")
        pull_request, _ = self.run_lookup(
            {
                "repos/fork/repo": "upstream/repo\n",
                parent_path: build_payload(build_pull_request(12, "upstream/repo")),
            }
        )
        self.assertEqual(read_field(pull_request, "base", "repo", "full_name"), "upstream/repo")

    def test_returns_none_when_the_repository_is_no_fork(self) -> None:
        pull_request, calls = self.run_lookup({})
        self.assertIsNone(pull_request)
        self.assertEqual(len(calls), 2)

    def test_stops_when_the_parent_is_the_repository_itself(self) -> None:
        # Querying the same repository again would only repeat the empty answer.
        pull_request, calls = self.run_lookup({"repos/fork/repo": "fork/repo\n"})
        self.assertIsNone(pull_request)
        self.assertEqual(len(calls), 2)


    def test_reads_a_pull_request_head_by_its_number(self) -> None:
        # A fork pull request checked out by `gh pr checkout` names no head
        # branch to search for, only the pull request itself.
        pull_request, calls = self.run_lookup(
            {"repos/upstream/repo/pulls/12": build_pull_request(12, "upstream/repo")},
            head=PullRequestHead("upstream/repo", 12),
        )
        self.assertEqual(read_field(pull_request, "number"), 12)

    def test_asks_only_for_the_pull_request_head_number(self) -> None:
        _, calls = self.run_lookup({}, head=PullRequestHead("upstream/repo", 12))
        self.assertEqual(calls, ["repos/upstream/repo/pulls/12"])


class SelectPullRequestTest(unittest.TestCase):
    """select_pull_request reads one open pull request out of a REST object."""

    def test_returns_an_open_pull_request(self) -> None:
        self.assertEqual(read_field(select_pull_request(build_pull_request(12)), "number"), 12)

    def test_returns_none_for_a_closed_pull_request(self) -> None:
        # refs/pull/<number>/head outlives the pull request, so the checkout can
        # name one that was merged or closed since.
        self.assertIsNone(select_pull_request(build_pull_request(12, state="closed")))

    def test_returns_none_for_empty_output(self) -> None:
        self.assertIsNone(select_pull_request(""))

    def test_returns_none_for_malformed_json(self) -> None:
        self.assertIsNone(select_pull_request("not json"))

    def test_returns_none_for_an_incomplete_object(self) -> None:
        self.assertIsNone(select_pull_request('{"number": 12, "state": "open"}'))


class SelectRemoteForRepositoryTest(unittest.TestCase):
    """select_remote_for_repository names the remote that hosts a repository."""

    FORK_CHECKOUT = {
        "origin": "https://github.com/contributor/repo.git",
        "upstream": "git@github.com:owner/repo.git",
    }

    def test_names_the_remote_holding_the_repository(self) -> None:
        self.assertEqual(
            select_remote_for_repository(self.FORK_CHECKOUT, "owner/repo"), "upstream"
        )

    def test_prefers_origin_when_origin_holds_it(self) -> None:
        # Two remotes can point at one repository; origin is what the rest of
        # this module resolves against, so it wins.
        remotes = {"mirror": "https://github.com/owner/repo", **self.FORK_CHECKOUT}
        self.assertEqual(
            select_remote_for_repository(remotes, "contributor/repo"), "origin"
        )

    def test_falls_back_to_origin_for_an_unknown_repository(self) -> None:
        self.assertEqual(
            select_remote_for_repository(self.FORK_CHECKOUT, "someone/else"), "origin"
        )

    def test_falls_back_to_origin_without_a_repository(self) -> None:
        self.assertEqual(select_remote_for_repository(self.FORK_CHECKOUT, None), "origin")

    def test_falls_back_to_origin_without_remotes(self) -> None:
        self.assertEqual(select_remote_for_repository({}, "owner/repo"), "origin")


if __name__ == "__main__":
    unittest.main()
