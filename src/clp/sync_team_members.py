#!/usr/bin/env python3
# MIT License
#
# Copyright 2027 Broad Institute
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""Sync the members of a Seqera cloud team with the members of a unix group."""
import argparse
import subprocess
import sys
from typing import Any, Dict, List, Optional, Set

from util import tw_util
from util.argparse_util import HiddenArguments
from util.errors import ClpUserError, run_main

_MODULE_DOC = __doc__

EMAIL_DOMAIN = "broadinstitute.org"


def user_email(username: str) -> str:
    return f"{username}@{EMAIL_DOMAIN}"


def parse_group_members(group_entry: str) -> List[str]:
    """Return the users listed in a group entry from `getent group`, e.g. [jdoe, jroe] from
    'mygroup:*:1234:jdoe,jroe'."""
    fields = group_entry.strip().split(":")
    if len(fields) != 4:
        raise ValueError(f"not a group entry: '{group_entry}'")
    return [user for user in fields[3].split(",") if user]


class SyncTeamMembers:
    """Adds the users of a unix group to a Seqera team, and removes the team members who are not in the group."""

    prog_description = _MODULE_DOC

    def build_parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(description=self.prog_description)
        hidden = HiddenArguments()
        hidden.add_help_full_argument(parser)
        parser.add_argument(
            "--organization",
            "-o",
            required=True,
            metavar="ORGANIZATION",
            help="Name of the Seqera cloud organization of the team.",
        )
        parser.add_argument(
            "--team",
            "-t",
            required=True,
            metavar="TEAM",
            help="Name of the Seqera cloud team to sync.",
        )
        parser.add_argument(
            "--unix-group",
            "-g",
            metavar="GROUP",
            help=f"Optional. Unix group whose users should be the team members.  "
                 "Default: the team name.",
        )
        tw_util.add_verbose_argument(parser)
        tw_util.add_dry_run_argument(
            parser,
            help="Don't change the team or the organization.  Only print the tw commands that would run.",
        )
        tw_util.add_tw_executable_argument(hidden, parser.add_argument_group("tw options"))
        return parser

    def parse_args(self, argv: Optional[List[str]] = None) -> argparse.Namespace:
        args = self.build_parser().parse_args(argv)
        if args.unix_group is None:
            args.unix_group = args.team
        return args

    @staticmethod
    def list_group_users(group: str) -> List[str]:
        """Return the users listed in a unix group by `getent group`.

        A user whose primary group is the group is only listed if the group also lists them."""
        command = ["getent", "group", group]
        try:
            result = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True)
            users = parse_group_members(result.stdout)
        except (OSError, subprocess.CalledProcessError, ValueError):
            raise ClpUserError(f"Cannot list the users of the unix group '{group}' with `{" ".join(command)}`") from None
        if not users:
            raise ClpUserError(f"The unix group '{group}' does not list any users")
        return sorted(set(users))

    @staticmethod
    def list_team_members(args: argparse.Namespace) -> List[Dict[str, Any]]:
        """Return the members of the team, as listed by `tw teams members`."""
        tw_args = ["teams", "members", "--team=" + args.team, "--organization=" + args.organization]
        try:
            return tw_util.run_tw_json(args, tw_args).get("members") or []
        except subprocess.CalledProcessError:
            raise ClpUserError(
                f"Cannot list the members of the team '{args.team}' in the organization '{args.organization}'",
            ) from None

    @staticmethod
    def list_organization_emails(args: argparse.Namespace) -> Set[str]:
        """Return the lowercase email addresses of the members of the organization, as listed by `tw members`."""
        tw_args = ["members", "list", "--organization=" + args.organization]
        members = tw_util.read_pages(args, tw_args, lambda output: output.get("members") or [])
        return {member["email"].lower() for member in members if member.get("email")}

    @staticmethod
    def run_tw(args: argparse.Namespace, tw_args: List[str]) -> None:
        """Print the command if requested, and run it unless this is a dry run."""
        if args.dry_run:
            print(" ".join(tw_util.tw_command(args) + tw_args))
        else:
            # Prints the command at --verbose.
            tw_util.run_tw(args, tw_args)

    def main(self, argv: Optional[List[str]] = None) -> int:
        args = self.parse_args(argv)
        users = self.list_group_users(args.unix_group)
        team_members = self.list_team_members(args)
        organization_emails = self.list_organization_emails(args)
        team_emails = {member["email"].lower() for member in team_members if member.get("email")}
        group_emails = {user_email(user).lower() for user in users}

        to_invite = [user for user in users if user_email(user).lower() not in organization_emails]
        to_add = [user for user in users if user_email(user).lower() not in team_emails]
        to_remove = [
            member for member in team_members
            if (member.get("email") or "").lower() not in group_emails
        ]

        print(
            f"Syncing the team '{args.team}' in the organization '{args.organization}' "
            f"with the {len(users)} user(s) of the unix group '{args.unix_group}'"
            + (" (dry run)" if args.dry_run else ""),
        )
        team_options = ["--team=" + args.team, "--organization=" + args.organization]
        for user in to_invite:
            self.run_tw(args, ["members", "add", "--organization=" + args.organization, "--user=" + user_email(user)])
        for user in to_add:
            self.run_tw(args, ["teams", "members"] + team_options + ["add", "--member=" + user_email(user)])
        for member in to_remove:
            self.run_tw(args, ["teams", "members"] + team_options + ["delete", "--member=" + member["userName"]])
        invited, added, removed = ("Would invite", "add", "remove") if args.dry_run else ("Invited", "added", "removed")
        print(
            f"{invited} {len(to_invite)} user(s) to the organization, {added} {len(to_add)} to the team "
            f"and {removed} {len(to_remove)} from the team",
        )
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    return run_main(lambda: SyncTeamMembers().main(argv))


if __name__ == "__main__":
    sys.exit(main())
