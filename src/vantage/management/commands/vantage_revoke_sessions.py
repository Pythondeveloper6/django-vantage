"""``manage.py vantage_revoke_sessions <username>...`` — sign accounts out everywhere.

For offboarding or an incident, when nobody can reach the panel to press the button.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "End every live sign-in of the given accounts."

    def add_arguments(self, parser):
        parser.add_argument("usernames", nargs="+", help="Accounts to sign out (USERNAME_FIELD).")

    def handle(self, *args, **options):
        from vantage.staffsessions import SessionsUnsupported, revoke_user_sessions

        model = get_user_model()
        pks = []
        for name in options["usernames"]:
            try:
                pks.append(model._default_manager.get_by_natural_key(name).pk)
            except model.DoesNotExist as exc:
                raise CommandError(f"No account with the username {name!r}.") from exc
        try:
            ended = revoke_user_sessions(pks)
        except SessionsUnsupported as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Ended {ended} session(s) for {len(pks)} account(s).")
