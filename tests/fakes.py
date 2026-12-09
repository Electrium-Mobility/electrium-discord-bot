"""Small stand-ins for Discord servers, roles and members. Nothing here hits Discord."""

from __future__ import annotations

import types
from datetime import datetime, timedelta, timezone

import discord


class FakeRole:
    def __init__(self, name, role_id, position, permissions=None, managed=False):
        self.name = name
        self.id = role_id
        self.position = position
        self.permissions = permissions or discord.Permissions.none()
        self.managed = managed

    def __lt__(self, other):
        return self.position < other.position

    def __repr__(self):
        return f"<Role {self.name}>"


class FakeMember:
    def __init__(self, user_id, guild, roles=(), days_in_server=3):
        self.id = user_id
        self.guild = guild
        self.display_name = f"user{user_id}"
        self.roles = [guild.everyone, *roles]
        self.joined_at = datetime.now(timezone.utc) - timedelta(days=days_in_server)
        self.forbidden = False

    async def add_roles(self, role, reason=None):
        if self.forbidden:
            raise discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "no")  # type: ignore[arg-type]
        self.roles.append(role)


class FakeGuild:
    def __init__(self, guild_id=1):
        self.id = guild_id
        self.everyone = FakeRole("@everyone", 0, 0)
        self.bot_role = FakeRole("sga", 9000, 50)
        self.roles = [
            self.everyone,
            FakeRole("Bike-F25", 101, 10),
            FakeRole("Skateboard-F25", 102, 11),
            FakeRole("Marketing", 103, 12),
            FakeRole("Management", 104, 13),
            FakeRole("Team-Leads", 105, 40),
            FakeRole("coop", 106, 14),
            FakeRole("MidBike-F25", 107, 60),  # above the bot's role
            FakeRole("F25-FW-ELEC-Project", 108, 15,
                     permissions=discord.Permissions(manage_messages=True)),
            self.bot_role,
        ]
        self.me = types.SimpleNamespace(top_role=self.bot_role)
        self.members: dict[int, FakeMember] = {}

    def role(self, name):
        return next(r for r in self.roles if r.name == name)

    def add_member(self, user_id, roles=(), **kw):
        member = FakeMember(user_id, self, [self.role(r) for r in roles], **kw)
        self.members[user_id] = member
        return member

    def get_member(self, user_id):
        return self.members.get(user_id)

    async def fetch_member(self, user_id):
        return self.members.get(user_id)
